# Customer installations and opt-in usage

English · [简体中文](USAGE.zh-CN.md)

Storage GitOps runs with customer-owned Kubernetes identity, configuration,
signing key and OCI artifacts. Neither installation nor reporting requires a
service-backend deployment. Reporting is off by default and is not a license check.

The implementation reuses the reviewed network-gitops reporting protocol from
[pillars-infra/network-gitops](https://github.com/pillars-infra/network-gitops/tree/c46d5d1bb285b6188dc955bb8508efad9059f50e/customers).
The same customer declarations drive repository badges, Pages and the Strata
Silica organization profile. RE8CH is a customer; Lumora Lab is a qualification
lab. Declaring a customer is not a native installation receipt.

A native successful `apply` atomically stores `runtime-report.json` alongside
its existing accepted state and native receipt. The version identifies the
executed delivery source, not CI HEAD. The observation hour is derived from the
original successful apply. Failed writes and fresh reads do not advance it.
Readback requires the exact operator-pinned ConfigMap UID and matching operation
and accepted artifact. Applied does not mean ready or functionally verified.

Only these coarse fields become public: customer ID, actual storage delivery
version, applied outcome, `verification=not_inferred`, original delivery hour,
Kubernetes minor/distribution, provider scheme, architectures and bucketed node
count. Raw UIDs, resource names, IPs, identity bindings, logs, metrics, namespaces,
credentials and exact event times stay private. Extra fields are rejected.

Native receipt, usage freshness and legacy scoped Actions delivery are separate:

- `native reconcile applied`: recent validated native receipt, not readiness.
- `stale`: original successful delivery/report is older than its freshness window.
- `not reporting`: reporting enabled but no valid report is available.
- `reporting off`: no customer opt-in/read identity configured.
- Legacy Ceph replay can be stale/failing/manual independently of native state.

## Enable reporting

1. The customer opts in and configures a dedicated read-only OIDC identity for
   this repository's exact main-branch `customer-usage.yml`, protected reporting
   environment and audience. Delivery identities must not be reused.
2. Bind only `get /version`, `list nodes` and `get` on the exact native state
   ConfigMap. Deny Secrets, Pod listing, other ConfigMaps, writes and impersonation.
3. Add the customer's `usage` declaration. In its protected GitHub environment,
   configure encrypted `CUSTOMER_KUBE_API_SERVER`, optional
   `CUSTOMER_KUBE_API_TLS_NAME`, `KUBE_API_CA_PEM`, `CUSTOMER_RECORD_NAMESPACE`,
   `CUSTOMER_RECORD_NAME` and `CUSTOMER_RECORD_UID`. No GitHub token is installed
   in the customer cluster. Endpoint/identity material is never public output.
4. Run `customer-usage`; it proves read/write denials, validates the native
   record, reduces raw facts in memory and retains only coarse reports for seven
   days. Pages accepts reports only from this main-branch reporting workflow.

The six-hour schedule refreshes usage, not the original delivery time. Remove
reader RBAC and the OIDC binding to opt out. Freshness expires naturally. Until
this setup is actually effective, keep reporting off; existing platform-managed
releases must not be relabeled as a new native installation.

## Add a customer

1. Add the customer to `customers/customers.json` (and `customers/reconcile.json`
   only when the supplier delivers for them). In the same pull request run
   `python operations/customers/readme_table.py`; CI fails if either README
   table differs from the declaration. Only `relationship: customer` entries appear in the README; labs and design
   partners stay on Pages. The new row shows `reporting off` until
   the customer opts in. Badge URLs are fixed, so later status changes only
   update Pages and never require a commit.
2. The customer copies `customers/access/overlays/example` to
   `customers/access/overlays/<id>`, sets their reporting username, native
   record namespace/name and (optionally) CephCluster, and applies it with
   their own administrator identity. The supplier never applies it.
3. Configure the protected `release-customer-report-<id>` environment as in
   [Enable reporting](#enable-reporting), then run `customer-usage` once.

## Optional component health

The `customers/access/health` component grants `get` on exactly one
CephCluster by name. With encrypted `CUSTOMER_CEPHCLUSTER_NAMESPACE` and
`CUSTOMER_CEPHCLUSTER_NAME` in the reporting environment, `customer-usage`
first proves `list` and `patch` of CephClusters and `get` of another name are
denied, then reduces the object in memory to two enums:

| Component | Source | Public values |
| --- | --- | --- |
| `rook-ceph` | `status.phase` | `healthy` · `degraded` · `unhealthy` · `unknown` |
| `ceph` | `status.ceph.health` | `HEALTH_OK` → healthy, `HEALTH_WARN` → degraded, `HEALTH_ERR` → unhealthy |

Capacity, OSD/PG counts, monitors, addresses and health messages never leave
memory. A supplier-delivered customer declares `usage.scope: health` and grants
only this component (see `overlays/re8ch`): no node, version or record reads,
which the workflow proves are denied. A fresh health report then replaces the
delivery-time health on its supplier receipt badges; the delivery date stays. Component badges for customers without a supplier deployment receipt
use this report; without it they read `no component report`. Health is
observation, not functional acceptance.

## Private API / fixed-command SSH transport

For a customer whose Kubernetes API is not public, `transport: ssh` reuses their
existing SSH endpoint without opening the API. The customer installs root-owned
`forced_collect.py`, `runtime_report.py`, `usage_report.py` and a root-owned binding
with the exact record UID. A separate locked OS account/key must have a forced
command with `restrict` (no PTY, forwarding or arbitrary shell). The client proves
an arbitrary command is rejected with exit 126 before asking for `collect`.

The fixed command uses an exactly bounded ServiceAccount: only the same native
record, node list and version endpoint. On the K3s lab, a fixed sudo helper mints
only that account's 10-minute TokenRequest; it accepts no arguments and grants no
other sudo capability. The short-lived read-only token stays in a private
600-mode temporary kubeconfig and is removed after collection. The customer's
existing administrator credential remains root-only. There is no resident
reporting process, CronJob, new public listener or vendor GitHub token in-cluster.

The protected reporting environment holds encrypted
`CUSTOMER_REPORT_SSH_HOST`, `CUSTOMER_REPORT_SSH_PORT`,
`CUSTOMER_REPORT_SSH_USER`, `CUSTOMER_REPORT_SSH_PRIVATE_KEY` and
`CUSTOMER_REPORT_SSH_KNOWN_HOSTS`. Pin the host key through an already trusted
channel; never disable host verification. The SSH payload has only validated
`runtime` and `usage` summaries and the access-check result; unexpected fields,
customer/version mismatches, excessive output and expanded RBAC are rejected.
Revoke that dedicated authorized key and reader RBAC to opt out.

Current usage fields describe the installed version and coarse platform scale.
They do not report storage bytes consumed, physical capacity, invoices or priced
billing. Those require separate provider measurements and reconciliation; never
infer consumed bytes from PVC requested capacity or node count.
