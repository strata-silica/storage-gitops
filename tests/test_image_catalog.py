from unittest import TestCase, mock
from uuid import uuid4
from operations.public_control import images, server


class Images(TestCase):
    def setUp(self):
        self.client = mock.Mock()
        self.obj = dict(
            metadata=dict(name="re8ch-build-registry", generation=3, uid=str(uuid4())),
            spec=dict(
                tenantRef="re8ch",
                serviceClass="registry.harbor.v1",
                parameters=dict(project="re8ch"),
                lifecycle="Requested",
            ),
            status=dict(
                phase="Ready",
                observedGeneration=3,
                access=dict(
                    credentialVerified=True,
                    project="re8ch",
                    robotCredentialRef="opaque",
                ),
            ),
        )
        self.client.call.side_effect = [
            dict(tenantRef="re8ch", instances=[self.obj]),
            dict(
                tenant="re8ch",
                project="re8ch",
                repositories=[dict(name="re8ch/one"), dict(name="other/two")],
            ),
        ]

    def test_organization(self):
        x = images.lookup(self.client, None, "s", dict(project=["re8ch"]), False)
        self.assertEqual(x[1]["result"]["repositories"], ["re8ch/one"])
        self.assertEqual(x[1]["result"]["queryChargeAtoms"], "0")
        self.assertNotIn("opaque", str(x))

    def test_failed_instance(self):
        self.obj["status"].update(phase="Failed", reason="unauthorized")
        self.assertEqual(
            images.lookup(self.client, None, "s", dict(project=["re8ch"]), False)[1][
                "error"
            ],
            "registry_unauthorized",
        )
        self.assertEqual(self.client.call.call_count, 1)

    def test_bad_query(self):
        for q in [
            dict(project=["admin"]),
            dict(project=["re8ch"], credential_ref=["bad"]),
            dict(project=["re8ch", "re8ch"]),
        ]:
            self.assertEqual(images.lookup(self.client, None, "s", q, False)[0], 400)
        self.client.connect.assert_not_called()

    @mock.patch.object(server, "ORG", "re8ch")
    @mock.patch.object(server, "read")
    def test_membership(self, read):
        subject = str(uuid4())
        for org in ["re8ch", "admin"]:
            read.side_effect = [
                dict(identity=dict(subject=subject)),
                dict(
                    userId=subject,
                    activeTenantRef=org,
                    memberships=[
                        dict(tenantRef="re8ch", status="active", role="viewer")
                    ],
                ),
            ]
            self.assertEqual(
                server.identity("Bearer " + "x" * 20, member=True),
                subject if org == "re8ch" else False,
            )
