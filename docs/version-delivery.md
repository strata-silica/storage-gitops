# Customer version delivery

Update the CLI version and customers/version.json together. Pin the preceding
published source commit. After main validation succeeds, push a stable vX.Y.Z
tag on that commit. The version action verifies the main build attestations,
publishes the same files, then dispatches customer-reconcile on main. A
published stable Release can also initiate promotion. Use the version action
on main to recover an interrupted promotion. Keep tags immutable.

For each invited cluster the signed Ceph projection remains authoritative.
Changed main-domain contracts or source directories use publish. Unchanged
services use their accepted digest. Manual customer requests without a
version replay accepted state. The installer is a client download. A CLI
change alone does not require an in-cluster client process.

A new main-domain publish checks declared readiness before acceptance.
On failure, the SSA executor attempts the preceding bundle in that release's
durable state and checks readiness again. A recovered rollout still fails
the new release. Missing history, protected objects or failed recovery
require investigation. Ceph rollback requires an approved signed runtime
digest and approval reference. No customer data rewind is performed.
Standalone application HOT CHECK records have no power to initiate rollback.

Runtime status reads workloads every six hours and after installation.
The separate usage workflow serves opted-in reporting integrations.
Subscribe to release and workflow completion events for notifications.
Webhooks carry no write credentials or independent installation authority.
