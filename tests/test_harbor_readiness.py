import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
from harbor_operator_check import customer_readiness


class Readiness(unittest.TestCase):
    def test_private_and_scoped(self):
        def robot(namespace, actions, expires=-1):
            return dict(level="project", disable=False, expires_at=expires, permissions=[
                dict(kind="project", namespace=namespace, access=[
                    dict(resource="repository", action=a,effect="allow") for a in actions])])

        rows = [robot("other", ["pull", "push"]), robot("re8ch", ["pull", "push"], 1),
                robot("re8ch", ["pull"])]
        data = {"projects/re8ch": dict(name="re8ch", project_id=7, metadata=dict(public="false")),
                "robots?page=1&page_size=100": rows,
                "projects/re8ch/auditlog-exts?page=1&page_size=100": []}
        result = customer_readiness(data.__getitem__)
        self.assertTrue(result["pullOnly"])
        self.assertFalse(result["buildPush"])
        rows.append(robot("re8ch", ["pull", "push"]))
        result = customer_readiness(data.__getitem__)
        self.assertTrue(result["buildPush"])
        self.assertFalse(result["tenantBuildPlan"])
        data["projects/re8ch"]["metadata"]["public"] = "true"
        with self.assertRaises(RuntimeError):
            customer_readiness(data.__getitem__)

    def test_single_robot_does_not_borrow_a_neighbor_grant(self):
        row = dict(id=8, level="project", disable=False, expires_at=4102444800,
                   description="RE8CH tenant-owned robot for fixture", permissions=[
                       dict(kind="project", namespace="re8ch", access=[
                           dict(resource="artifact", action="list", effect="allow")])])
        responses = {"projects/re8ch": dict(name="re8ch", metadata=dict(public=False)),
                     "robots/7": row, "projects/re8ch/auditlog-exts?page=1&page_size=100": []}
        self.assertNotIn("artifactList", customer_readiness(responses.__getitem__, 7))
        row["id"] = 7
        self.assertTrue(customer_readiness(responses.__getitem__, 7)["artifactList"])
        entry = row["permissions"][0]["access"][0]
        del entry["effect"]
        self.assertTrue(customer_readiness(responses.__getitem__, 7)["artifactList"])
        entry["effect"] = ""
        self.assertTrue(customer_readiness(responses.__getitem__, 7)["artifactList"])
        for effect in ("deny", "unknown", None):
            entry["effect"] = effect
            self.assertNotIn("artifactList", customer_readiness(responses.__getitem__, 7))

    def test_diagnostics_separate_missing_effect_from_absent_rule(self):
        from harbor_operator_check import scope_evidence
        import json
        row = dict(id=4, name="sensitive", level="project", disable=False, secret="sensitive",
                   expires_at=999999, permissions=[dict(namespace="re8ch",kind="project",access=[
                       dict(resource="repository", action="pull"),
                       dict(resource="repository", action="push", effect="deny")])])
        observed = scope_evidence(row, 4, 0)
        self.assertNotIn("sensitive", json.dumps(observed))
        self.assertEqual(observed["missingEffect"], 1)
        self.assertEqual(observed["denied"], 1)
        self.assertIn("artifact:list", observed["missingRules"])
        self.assertNotIn("repository:pull", observed["missingRules"])
        self.assertFalse(observed["explicitlyAllowed"]["repository:push"])
        self.assertNotIn("explicitlyAllowed", scope_evidence(row, 5, 0))

    def test_bound_migration_only(self):
        from harbor_operator_check import BUILD_ACCESS, repair_build
        old = BUILD_ACCESS - {("accessory","list"), ("artifact-addition","read"),
                              ("artifact","list"), ("project","read")}
        row = dict(id=216021, name="fixture", level="project", disable=False, expires_at=4102444800,
                   description="RE8CH tenant-owned robot for 53164f9c-b019-4dde-84fa-85eafde6a42f",
                   permissions=[dict(kind="project", namespace="re8ch", access=[
                       dict(resource=r, action=a) for r,a in old])])
        writes = []
        def request(method, path, status, body=None):
            if path == "projects/re8ch":
                return dict(name="re8ch", metadata=dict(public=False))
            if method == "PUT":
                writes.append(body)
                row.update(body)
            return dict(row)
        with self.assertRaises(RuntimeError):
            repair_build(request, "2")
        entry = row["permissions"][0]["access"][0]
        entry["effect"] = "deny"
        with self.assertRaises(RuntimeError):
            repair_build(request, "216021")
        del entry["effect"]
        for _ in range(2):
            repair_build(request, "216021")
        self.assertEqual(len(writes), 1)
        self.assertNotIn("secret", writes[0])
        self.assertEqual(len(writes[0]["permissions"][0]["access"]), 10)

    def test_issue_only_fresh_service_robot(self):
        from harbor_operator_check import issue_service
        calls = []
        def request(method, path, status, body=None):
            calls.append((method, path, body))
            if method == "GET":
                return dict(name="image")
            if method == "POST":
                return dict(id=78, name="robot$image+re8ch-tenant-pull-v1")
        with self.assertRaises(RuntimeError):
            issue_service(request, "issue-pull", "")
        self.assertEqual(calls, [])
        issue_service(request, "issue-pull", "a" * 32)
        self.assertEqual(calls[2][:2], ("PATCH", "robots/78"))
        self.assertEqual(calls[1][2]["permissions"][0]["access"],
                         [dict(resource="repository", action="pull", effect="allow")])

    def test_workload_identity_scope_and_rollback(self):
        import time
        from harbor_operator_check import issue_service, WORKLOAD_UID
        for fault in ("missing", "public", "push", "other", "description", "expired", "patch", None):
            with self.subTest(fault=fault):
                calls, row = [], {}

                def request(method, path, status, body=None):
                    calls.append((method, path))
                    if path == "projects/re8ch":
                        return dict(name="re8ch", metadata={"public": "true" if fault == "public" else "false"})
                    if method == "POST":
                        self.assertEqual(path, "robots")
                        self.assertEqual(body["description"], "RE8CH tenant-owned robot for " + WORKLOAD_UID)
                        self.assertEqual(body["permissions"], [dict(kind="project", namespace="re8ch",
                            access=[dict(resource="repository", action=a, effect="allow") for a in ("list", "pull")])])
                        row.update(body, id=78, disable=False, expires_at=int(time.time()) + 90 * 86400)
                        row["name"] = "robot$re8ch+" + body["name"]
                        return dict(row)
                    self.assertEqual(path, "robots/78")
                    if method == "GET":
                        if fault == "push":
                            row["permissions"][0]["access"].append(dict(resource="repository", action="push"))
                        if fault == "other":
                            row["permissions"][0]["namespace"] = "other"
                        if fault == "description":
                            row["description"] = "other"
                        if fault == "expired":
                            row["expires_at"] = 1
                        return row
                    if method == "PATCH" and fault == "patch":
                        raise RuntimeError("failed")

                if fault:
                    with self.assertRaises(RuntimeError):
                        issue_service(request, "issue-workload-pull", "" if fault == "missing" else "b" * 32)
                    if fault in ("missing", "public"):
                        self.assertLessEqual(len(calls), 1)
                    else:
                        self.assertEqual(calls[-1], ("DELETE", "robots/78"))
                    if fault != "patch":
                        self.assertNotIn(("PATCH", "robots/78"), calls)
                else:
                    issue_service(request, "issue-workload-pull", "b" * 32)
                    self.assertEqual(calls[-1], ("PATCH", "robots/78"))

    def test_observer_resume_rejects_another_id(self):
        from harbor_operator_check import issue_service
        def request(method, path, status, body=None):
            self.assertEqual(method, "GET")
            return dict(name="re8ch", id=8)
        with self.assertRaises(RuntimeError):
            issue_service(request, "issue-observer", "a" * 32)

    def test_sbom_requires_digest_and_reuses_complete_native_report(self):
        from harbor_operator_check import generate_sbom
        digest = "sha256:" + "a"*64
        def request(method, path, status):
            self.assertEqual(method, "GET")
            return dict(digest=digest, sbom_overview=dict(scan_status="Success", sbom_digest="sha256:"+"b"*64))
        generate_sbom(request, digest)
        for wrong in ("latest", "../", "sha256:"+"c"*64):
            with self.assertRaises(RuntimeError):
                generate_sbom(request, wrong)

    def test_index_sbom_requires_all_runnable_children(self):
        from harbor_operator_check import generate_sbom
        top, child, report = ["sha256:"+c*64 for c in "abc"]
        refs = [dict(child_digest=child, platform=dict(os="linux",architecture="amd64")),
                dict(platform=dict(os="unknown",architecture="unknown"))]
        def read(method, path, status):
            if top in path:
                return dict(digest=top, media_type="application/vnd.oci.image.index.v1+json",
                            references=refs, sbom_overview=dict(scan_status="Success"))
            self.assertIn(child, path)
            return dict(digest=child, sbom_overview=dict(scan_status="Success", sbom_digest=report))
        generate_sbom(read, top)
        report = None
        with self.assertRaises(RuntimeError):
            generate_sbom(read, top)
        refs.pop(0)
        with self.assertRaises(RuntimeError):
            generate_sbom(read, top)

    def test_cleanup_rejects_foreign_digests(self):
        from harbor_lifecycle import cleanup_fixture
        with self.assertRaises(RuntimeError):
            cleanup_fixture(lambda *a: self.fail("called registry"), "sha256:" + "a"*64)

    def test_retirement_requires_exact_synthetic_identity(self):
        from harbor_lifecycle import retire_identities
        def request(method, path, status):
            self.assertEqual(method, "GET")
            if path.startswith("projects?"):
                return []
            return dict(user_id=22, email="other@example.invalid", username="other@example.invalid", sysadmin_flag=False)
        with self.assertRaises(RuntimeError):
            retire_identities(request)


class MembershipReadiness(unittest.TestCase):
    def test_read_only_redacted(self):
        from harbor_operator_check import membership_readiness

        def request(method, path, status):
            self.assertEqual((method, status), ("GET", 200))
            if path == "projects/31":
                return dict(project_id=31, name="re8ch", metadata=dict(public="false"))
            if path == "users/19":
                return dict(user_id=19)
            if "permissions" in path:
                return [dict(resource="member", action="create")]
            return []

        self.assertEqual(membership_readiness(request), dict(
            subjectVisible=False, explicitCreate=True, memberOnFirstPage=False))
        with self.assertRaises(RuntimeError):
            membership_readiness(lambda *_: {})
