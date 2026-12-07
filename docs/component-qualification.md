# Independent storage component qualification

The portable product uses customer Kubernetes credentials and pinned chart,
configuration, signing key and OCI storage. RE8CH integrates with this product;
its catalog, tenant identity and billing stay outside the storage engines.

## Component boundary

| Component | Product responsibility | Reused upstream contract/tool |
| --- | --- | --- |
| Storage GitOps | compile, sign, approve, apply, observe, durable results | [native installation schema](../schemas/storage-installation.schema.json) |
| Rook/Ceph | consume pinned operator/cluster charts and customer device policy | [Rook](https://rook.io/docs/rook/latest/Getting-Started/intro/), [Ceph CLI](https://docs.ceph.com/en/latest/rados/operations/control/) |
| Ceph CSI | volume, expansion, snapshot and restore integration | [Ceph CSI](https://github.com/ceph/ceph-csi), [snapshot controller](https://github.com/kubernetes-csi/external-snapshotter) |
| RGW/S3 | customer-owned object storage and versioned recovery | [Ceph S3 API](https://docs.ceph.com/en/latest/radosgw/s3/) |
| Runtime Anatomy | storage-specific profile and portable framework package; generic framework remains upstream | [framework source](https://github.com/re8ch/service-backend/tree/bcf9df953028986709e055ca2dc0b6b4986df315/clusters/re8ch/charts/runtime-anatomy), native Anatomy CRDs and CLI |
| Harbor/Trivy/SBOM | artifact delivery, actual scan completion and same-image software inventory | [Harbor](https://goharbor.io/docs/main/), [Trivy](https://trivy.dev/docs/latest/), [SBOM](https://goharbor.io/docs/main/administration/sbom-integration/) |

Reuse existing upstream MCP/CLI/native APIs where available. This repository
does not duplicate third-party API conformance suites. Integration probes still
verify real persistence, recovery and scan/SBOM results. Our own tests cover
portable delivery, storage-specific Anatomy packaging and reporting boundaries.

## Reproducible isolated lab

The profiles in [examples/standalone/components](../examples/standalone/components)
are **single-node qualification fixtures**, not production sizing defaults.
Choose the customer node explicitly; never use all-node/all-device discovery.
The lab loop device must be backed by a new bounded test file, not a system
partition or existing customer volume. Loop-backed success does not establish
physical-disk reliability, replication, HA, cross-node recovery or performance.
A dedicated raw device is still required to qualify a physical-device profile.

Install in this order: snapshot CRDs/controller; pinned Rook operator and CSI
operator; the separate CSI drivers chart; exact CephCluster/device policy;
block pool/filesystem/classes; optional RGW; then the Anatomy consumer profile.
Harbor uses its own existing local-path storage and may be suspended while
qualifying Ceph on a small host. Record the original replicas and retain PVCs.

Rook/CSI must agree on Messenger v2 endpoints and the chosen secure mode. A
Ready cluster/driver is not sufficient; mount and read actual PVCs. Do not
silence health warnings to obtain a green qualification result.

## Runtime Anatomy package

`operations/components/package_anatomy.py` consumes an exact clean source
revision and emits a deterministic Helm archive. It keeps the generic framework
in its existing owner; no backend process is deployed. The storage adapter
replaces fixed snapshot driver/namespace settings with customer values and
reports actual configured durability (`NodeLocal`, `Replicated` or `Unknown`).
Control metadata currently lives in Kubernetes status; this package does not
claim an implemented OCI manifest store merely because a scope document names
one. Observer images must be independently built and pinned by digest; the
sample Dockerfile adds strace to the pinned public Python base.

```sh
python operations/components/package_anatomy.py \
  --source /customer/clean-framework-source \
  --revision bcf9df953028986709e055ca2dc0b6b4986df315 \
  --output runtime-anatomy-storage.tgz
```

Native delivery remains bounded to one target namespace. Package the controller
with `canary.enabled=false`, then provision the explicitly labelled disposable
canary through a separate namespace-scoped installation/approved customer action.
The CLI applies Helm's default namespace only to known namespaced resources or
CRDs declared by that chart; it never rewrites an explicit namespace or guesses
an unknown custom resource scope. CRDs/bootstrap and customer data remain
separate reviewed authorities. Helm manual installation must stop writing after
native SSA adoption; preserve existing resource UIDs and release data.

## Functional evidence

The storage-owned probes create disposable named canaries. Keep raw receipts
in controlled storage and publish only sanitized conclusions in [issue #78](https://github.com/strata-silica/storage-gitops/issues/78).

- `operations/components/csi_acceptance.py`: RBD and CephFS random marker,
  new-Pod recovery, snapshot before source modification, restore original bytes,
  actual expansion, OSD replacement recovery and Delete reclamation.
- `operations/components/anatomy_acceptance.py`: commits, manifest diff,
  branch CAS rejection, capacity-blocked restore, new-PVC restore verification
  and GC DryRun. Repeated runs reset only this canary's own fixture file.
- `operations/components/anatomy_analysis_acceptance.py`: file-access evidence
  attributed to the exact Pod/container/mount, honest WindowCorrelated result,
  and Incomplete when requested object-audit evidence is absent.

Run probes explicitly with the customer's lab context. They are integration
acceptance, not scheduled production mutation. Do not run these against arbitrary
existing workloads. GC stays DryRun and Retain never means physical secure erase.

Harbor acceptance uses a real container image, not the earlier generic random
OCI blob: scan with current Trivy DB; generate/download SBOM for the same immutable
image; verify package inventory, subject relationship and persistence. A scanner
Pod being Ready, a queued scan, an empty report or absent DB is not a pass.
No high-concurrency testing is part of this qualification.

## Reuse before extending Anatomy

The broader direction is runtime-state capture, version association and analysis
orchestration. Data access, persistence and interpretation have different owners:
[Rclone](https://rclone.org/commands/) handles existing file/object transports;
[Restic](https://restic.readthedocs.io/en/stable/050_restore.html),
[Velero](https://velero.io/docs/main/file-system-backup/) and
[VolSync](https://volsync.readthedocs.io/en/stable/) are mature snapshot/backup/
replication candidates. Binary/application interpretation can consume
[REA](https://github.com/morluto/rea) or Ghidra through their existing tools;
[Volatility 3](https://github.com/volatilityfoundation/volatility3) analyzes RAM
samples; [CRIU](https://github.com/checkpoint-restore/criu) addresses a separate
checkpoint/restore problem. These are integration candidates, not installed or
qualified capabilities of this release.

Preserve native semantics: S3 object versions, filesystem paths, raw block
ranges and a process's live address space are not interchangeable. Memory may be
part of captured runtime state, but a readable dump does not prove process
restorability. Anatomy should bind the exact subject/data version, operation,
analyzer version and resulting evidence while delegating actual I/O and analysis
to mature engines. Cross-domain binary/memory framework changes belong in the
generic framework's own product boundary; Storage GitOps consumes its storage
adapters and profiles.
