# Storage supplier custody

Strata-silica owns the storage product; RE8CH owns the customer infrastructure and
retained data. The [supplier declaration](../contracts/supplier.json) defines the
service boundary and exact source import. Customer bindings live under
`clusters/re8ch`; the portable installer has no RE8CH runtime dependency.

## Product and integration

- Supplier compiler, Chart custody, signing, installer publication and release
  artifacts use `ghcr.io/strata-silica`, without a customer cluster or Harbor.
- RE8CH is an invited installation using its own API trust, bounded executor
  identity, exact contracts, immutable digests and durable state.
- Rook/Ceph/CSI, Harbor and Rclone storage are supplier services. Imported Harbor
  and Rclone source is custody evidence; it is not proof of a completed rollout.
- Existing resource UIDs, field managers, accepted history and retained volumes
  survive an in-place handoff. There is never a second writer for the same object.
- Historical data-storage contracts for database tools, application databases and
  agent services remain compatibility custody; they do not define this product
  and do not contribute to its success status. Their owning suppliers retain
  responsibility for explicit handoff.

## Customer evidence

[Customer deployment register](../customers/deployments.json) records actual
supplier execution separately for each service and dates health observations.
The collector accepts only an `applied` result matching durable state readback
from the supplier's reviewed main-branch workflow. Dry-run, invitation and CI
success cannot populate a deployment. Runtime experiments and handoff evidence
belong in the product Issue, not this contract map.
