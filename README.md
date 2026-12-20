# Strata Silica · Storage GitOps

[Public downloads](https://github.com/strata-silica/storage-gitops/releases/latest) · [Install and recovery checks](docs/runtime-images.md)

**English** · [简体中文](README.zh-CN.md)

Independent Kubernetes storage with Rook and Ceph, OCI hosting with Harbor, and external storage through Rclone.

[Website](https://stsil.com/en/) · [Get started](https://strata-silica.github.io/storage-gitops/) · [Scalar](https://strata-silica.github.io/storage-gitops/api-reference/) · [Releases](https://github.com/strata-silica/storage-gitops/releases) · [GHCR](https://github.com/orgs/strata-silica/packages) · [Attestations](https://github.com/strata-silica/storage-gitops/attestations) · [Wiki](https://github.com/strata-silica/storage-gitops/wiki) · [Discussions](https://github.com/orgs/strata-silica/discussions)

<!-- gitops-status:start -->
[![Reconcile](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml?query=branch%3Amain)
<!-- gitops-status:end -->

## Customer deployments

Install on release or customer request. Scheduled checks only observe. Deployment receipts and functional checks are tracked separately.

<!-- customer-deployments:start -->
| Customer | Rook | Ceph (CSI + storage) | Harbor | Rclone CSI (optional) | Native apply | Usage |
| --- | --- | --- | --- | --- | --- | --- |
| RE8CH | [![Rook](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rook-ceph-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Ceph (CSI + storage)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-ceph-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Harbor](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-harbor-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Rclone CSI (optional)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rclone-storage-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Native apply](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-native.svg)](customers/USAGE.md) | [![Usage](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-usage.svg)](customers/USAGE.md) |
<!-- customer-deployments:end -->

[storagectl](docs/storage-api.md) · [Install](docs/standalone-storage.md) · [Release policy](docs/version-delivery.md) · [GitOps apply](docs/gitops-apply.md) · [Status](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-status.yml)

## Operate

- [Harbor administration](docs/infrastructure-interfaces.md#harbor-runtime-administration): `storagectl harbor` manages projects, members and robots directly in Harbor. It never writes Git or Kubernetes desired state.
- [Provider-managed OCI namespaces](docs/storage-api.md#provider-managed-oci-namespaces) and [offline evidence review](docs/storage-api.md#offline-evidence-review)
- [R640 storage inventory](docs/storage-inventory.md): validate a layered disk-to-dataset snapshot offline
- [Probe bindings](docs/runtime-images.md#initialize-re8ch-probe-bindings): required before customer reconcile admission
- [Storage console](https://stsil.com/console/) · [RE8CH entry](https://stsil.com/re8ch)
