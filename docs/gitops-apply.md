# GitOps apply flow

**English** · [简体中文](gitops-apply.zh.md)

How a change travels from `main` to a customer cluster, and what evidence each step leaves. Every cluster write goes through a protected GitHub Environment and the bounded SSA executor. There is no manual `kubectl apply` path.

## Roles and authority

| Object | Authority | Location |
| --- | --- | --- |
| Desired state | GitHub `main` (signed commits and PRs) | this repository |
| Runtime state | Kubernetes | customer cluster |
| Writers | `ceph-static-release.yml`, `storage-static-release.yml` | protected Environments |
| Customers and components | [`customers/reconcile.json`](../customers/reconcile.json) | this repository |
| Delivery authority | [`governance/authority.yaml`](../governance/authority.yaml) | this repository |
| Environment rules | [`governance/github/environments.yaml`](../governance/github/environments.yaml) | this repository |

One resource has one writer. `customerDomainFallback: forbidden` means a customer domain never falls back to another write path.

## Standard release path

```text
PR merged to main
  └─ validate.yml            builds strata-storage.tar.gz and attests it
stable tag vX.Y.Z pushed on current main
  └─ version.yml
       ├─ promote            tag = main, attestations, CLI version; publish Release assets
       ├─ public-check       cold-storage.yml: isolated cold install and recovery
       └─ deliver            mark latest, dispatch customer-reconcile.yml
            └─ customer-reconcile.yml
                 ├─ plan       matrix from customers/reconcile.json
                 ├─ admission  customer-image-check.yml: signed image pulls on nodes
                 └─ reconcile  call each writer and wait (max-parallel: 1)
                      ├─ ceph-static-release.yml     rook-ceph / ceph-csi-drivers / rook-ceph-cluster
                      └─ storage-static-release.yml  main-data-storage-harbor
customer-status.yml          read-only check after install and every 6 hours
```

1. **Version**: update the CLI version and [`customers/version.json`](../customers/version.json) together. See [version delivery](version-delivery.md). Tags are immutable.
2. **Stale dispatch guard**: every writer accepts `expected_revision` and refuses to run when it differs from `GITHUB_SHA`.
3. **Admission before write**: a failed image pull gate stops delivery before the writer lock. See [runtime images](runtime-images.md). The gate needs customer-approved probe bindings (`STORAGE_PROBE_TARGETS` and `STORAGE_PROBE_AUTH`) in the executor Environments. Until they exist, admission fails with `target_binding_missing` and nothing is written. Initialize them once with [`bind_customer_probes.py`](runtime-images.md#initialize-re8ch-probe-bindings).
4. **Serialized**: concurrency groups `storage-invited-install` and `ceph-runtime-operations` never cancel a running job.

## Manual entry points

Dispatch on `main` only. These commands only trigger workflows; writes still run in protected Environments.

| Goal | Command |
| --- | --- |
| Replay accepted state for one customer | `gh workflow run customer-reconcile.yml --ref main -f customer=re8ch` |
| Deliver a published version | `gh workflow run customer-reconcile.yml --ref main -f customer=all -f version=vX.Y.Z -f revision=<main SHA>` |
| Recover an interrupted promotion | `gh workflow run version.yml --ref main -f version=vX.Y.Z` |
| Observe a Ceph release (read-only) | `gh workflow run ceph-static-release.yml --ref main -f release=rook-ceph -f action=observe -f execute=false` |
| Ceph SSA admission check (no write) | `gh workflow run ceph-static-release.yml --ref main -f release=rook-ceph -f action=reconcile -f execute=false` |
| Harbor status only | `gh workflow run storage-static-release.yml --ref main -f contract=contracts/releases/main-domain/main-data-storage-harbor.yaml -f status_only=true` |
| Supervised RE8CH Harbor check | `gh workflow run harbor-operator-check.yml --ref main -f mode=readiness` |

`storage-static-release.yml` modes: `publish` compiles, signs and publishes a new bundle; `reconcile` replays the accepted digest, optionally pinned by `expected_accepted_digest`; `reset` clears a block with a certified `reuse_digest` and `reuse_source_commit`.

`harbor-operator-check.yml` defaults to `readiness`. Other modes (for example `membership-readiness`, `probe`, `generate-sbom`, `lifecycle`, `cleanup-fixture`) act on disposable fixtures or exact digests through the operator binding. They never change Kubernetes desired state.

`ceph-static-release.yml` also supports `force-reconcile`, `suspend`, `resume`, `reset` and `rollback`. `rollback` requires both `approved_digest` and `approval_ref`. Customer data is never rewound.

## Failure and recovery

- A new main-domain publish checks readiness before acceptance. On failure the executor tries the preceding bundle from durable state and checks again. A recovered rollout still fails the new release.
- Missing history, protected objects or failed recovery require investigation. Nothing is force-adopted automatically.
- HOT CHECK history in [storage-gitops-hotcheck](https://github.com/strata-silica/storage-gitops-hotcheck) cannot start a rollback and is never a release gate.

## Evidence layers

| Evidence | Shows | Does not show |
| --- | --- | --- |
| Release + attestation | exact build of a source revision | installation |
| Deployment receipt | bundle digest applied to a customer cluster | workload health |
| Runtime status (customer-status) | workload readiness at observation time | application function |
| Functional checks (smoke / HOT CHECK) | result of one real test | later availability |

The customer table in the README is generated from [`customers/customers.json`](../customers/customers.json) by `operations/customers/readme_table.py` and only lists `relationship: customer`. Each column is a separate layer.

## Runtime administration outside GitOps

`storagectl harbor` changes Harbor accounts, members and robots by calling Harbor directly. It does not dispatch workflows, write Git or touch Kubernetes desired state, so it is not part of this flow. See [Harbor runtime administration](infrastructure-interfaces.md#harbor-runtime-administration).

## Standalone customers

Customers outside the RE8CH integration use `operations/releases/storage.py` (`init → build → publish → plan → apply → observe`) with their own kube context, OCI registry and signing key. `plan` only reads and runs server-side dry-runs. `apply` requires the exact `--approve sha256:<planDigest>`; plans expire after 20 minutes. See [standalone storage](standalone-storage.md).

## Related

[Version delivery](version-delivery.md) · [Runtime images](runtime-images.md) · [Standalone storage](standalone-storage.md) · [Component qualification](component-qualification.md) · [Wiki](https://github.com/strata-silica/storage-gitops/wiki) · [Discussions](https://github.com/orgs/strata-silica/discussions)
