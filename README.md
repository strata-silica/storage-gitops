# Strata Silica · Storage GitOps

[Public downloads](https://github.com/strata-silica/storage-gitops/releases/latest) · [Install and recovery checks](docs/runtime-images.md)

**English** · [简体中文](README.zh-CN.md)

Independent Kubernetes storage with Rook and Ceph, OCI hosting with Harbor, and external storage through Rclone.

[Get started](https://strata-silica.github.io/storage-gitops/) · [Scalar](https://strata-silica.github.io/storage-gitops/api-reference/) · [Releases](https://github.com/strata-silica/storage-gitops/releases) · [GHCR](https://github.com/orgs/strata-silica/packages) · [Attestations](https://github.com/strata-silica/storage-gitops/attestations) · [Wiki](https://github.com/strata-silica/storage-gitops/wiki) · [Discussions](https://github.com/strata-silica/storage-gitops/discussions)

<!-- gitops-status:start -->
[![Reconcile](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml?query=branch%3Amain)
<!-- gitops-status:end -->

## Customer deployments

Install on release or customer request. Scheduled checks only observe. Deployment receipts and functional checks are tracked separately.

<!-- customer-deployments:start -->
| Customer | Rook | Ceph (CSI + storage) | Harbor | Files (Rclone) | File MCP | Rclone CSI (optional) |
| --- | --- | --- | --- | --- | --- | --- |
| RE8CH | [![Rook](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rook-ceph-deployment.svg)](customers/deployments.json) | [![Ceph (CSI + storage)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-ceph-deployment.svg)](customers/deployments.json) | [![Harbor](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-harbor-deployment.svg)](customers/deployments.json) | [![Files (Rclone)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-cloud-disk-deployment.svg)](customers/deployments.json) | [![File MCP](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-cloud-disk-mcp-deployment.svg)](customers/deployments.json) | [![Rclone CSI (optional)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rclone-storage-deployment.svg)](customers/deployments.json) |
<!-- customer-deployments:end -->

[storagectl](docs/storage-api.md) · [Install](docs/standalone-storage.md) · [Release policy](docs/version-delivery.md) · [Status](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-status.yml)
