# storage-gitops

<!-- gitops-status:start -->
[![Reconcile](https://github.com/strata-silica/storage-gitops/actions/workflows/storage-reconcile.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/storage-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml?query=branch%3Amain)

These live badges show the latest workflow result on `main`, including scheduled
and manual runs. Reconcile runs can cover a single release; a passing badge is
not proof that every release is healthy or that SSA changed an object. Open the
run for its release scope, accepted digest, comparison, apply and health results.
The [domain observation Project](https://github.com/orgs/strata-silica/projects/1) retains release-level evidence;
receipt dispatch and governance checks do not replace runtime health verification.
Private workflow badges require repository access.
<!-- gitops-status:end -->

Independent storage delivery product with RE8CH as a customer integration.

The [standalone storage entrypoint](docs/standalone-storage.md) uses a customer's
own cluster identity, OCI registry and signing key without deploying
`service-backend`. Its reproducible product package excludes customer policies
and cluster configuration. RE8CH-specific workflows remain its existing integration.

GitHub authority: `strata-silica/storage-gitops`.

This repository is in the **cutover-approved** phase and owns the bounded
data-storage release contracts. Ceph compiler and executor declarations are
also cutover-approved for the three locked Ceph releases. Mixed-domain legacy
contracts remain compatibility custody, not an expansion of product ownership. Cluster mutation
remains gated by protected Environments, exact GitHub OIDC claims and contract
allowlists.

## Invited customer deployments

Strata-silica is the supplier; RE8CH supplies bare-metal cluster resources and
invites the storage product. This is not a platform tenant or a shared product.
[Supplier boundary](contracts/supplier.json) · [Customer installation register](customers/deployments.json).

| Customer | Service | Actual supplier deployment and dated health |
| --- | --- | --- |
| RE8CH | Rook operator | [![RE8CH Rook](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rook-ceph-deployment.svg)](customers/deployments.json) |
| RE8CH | Ceph CSI | [![RE8CH CSI](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-ceph-csi-drivers-deployment.svg)](customers/deployments.json) |
| RE8CH | Ceph storage | [![RE8CH Ceph](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rook-ceph-cluster-deployment.svg)](customers/deployments.json) |
| RE8CH | Harbor | [![RE8CH Harbor](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-harbor-deployment.svg)](customers/deployments.json) |
| RE8CH | Rclone CSI (optional) | [![RE8CH Rclone](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rclone-storage-deployment.svg)](customers/deployments.json) |

Only a real supplier `applied` receipt with durable accepted digest can populate
this register. Invitations, dry-runs and source CI never become deployments.
Health is an independent dated snapshot, not continuous monitoring or consumer
acceptance. Existing legacy installations stay pending until their supplier
handoff is proven. The [opt-in usage protocol](customers/USAGE.md) and
[component qualification lab](docs/component-qualification.md) are separate.

## Intended scope

- Rook and Ceph control-plane declarations, CSI, pools, filesystems and object stores
- storage classes, snapshots, backup and recovery declarations
- bucket and object-storage provisioning controllers
- data-storage domain release contracts and reconciliation
- storage-specific Runtime Anatomy probes and profiles

Identity, billing, networking, agents, application databases and database admin
UIs belong to their respective products. Historical data-storage compatibility
releases do not broaden this supplier boundary.

Cross-domain catalog metadata and the generic Runtime Anatomy framework remain
in `re8ch/service-backend`.

See [docs/migration-inventory.md](docs/migration-inventory.md) for the staged
handoff and [governance/authority.yaml](governance/authority.yaml) for the
machine-readable ownership boundary.

GitHub-native governance is declared under `governance/github/`. Effective
repository settings must be applied with `gh api` after review and read back
from GitHub; committing the declarations alone does not enforce them.

## Independent SSA and Observe actions

Reconcile reports SSA execution and runtime observation separately. The SSA step
validates authorization and the signed accepted artifact, performs server-side
dry-run and apply, then records `outcome: applied` and `acceptedDigest`. It does
not claim a healthy runtime. The following read-only Observe step publishes a
separate observation artifact and records healthy, degraded or unknown health.
Runtime health does not fail SSA, lock the release or trigger rollback. Signature,
authorization, field ownership and API write failures remain execution failures.
Legacy `healthyDigest` is only a fallback for older accepted records; new replay
authorization uses the explicitly accepted digest without inventing health proof.

The file-management gateway and MCP service are built by `strata-silica/cloud-disk-gateway` and delivered by this repository from immutable GHCR images. RE8CH is the invited infrastructure customer. Customer accounts and data volumes remain in the customer installation.

| Service | Actual customer deployment |
|---|---|
| File management (bundled Rclone) | ![RE8CH cloud-disk](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-cloud-disk-deployment.svg) |
| File MCP | ![RE8CH cloud-disk-mcp](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-cloud-disk-mcp-deployment.svg) |

The `rclone-storage` badge covers the optional Rclone CSI installation. File management has its own bundled Rclone container and is reported by `cloud-disk`; one does not prove installation of the other.

Infrastructure API/CLI integration: [native interface guide](docs/infrastructure-interfaces.md) and [versioned descriptor](api/interfaces.json). The signed GHCR installer includes `storagectl` and the OpenAPI documents.
