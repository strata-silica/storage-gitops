# Strata Silica · Storage GitOps

[直接下载安装包](https://github.com/strata-silica/storage-gitops/releases/latest) · [安装和恢复验证](docs/runtime-images.md)

[English](README.md) · **简体中文**

独立部署的 Kubernetes 存储服务。Rook 与 Ceph 管理集群存储，Harbor 托管镜像，Rclone 连接外部存储。

[产品官网](https://stsil.com/zh-CN/) · [开始使用](https://strata-silica.github.io/storage-gitops/zh/) · [Scalar](https://strata-silica.github.io/storage-gitops/api-reference/) · [Releases](https://github.com/strata-silica/storage-gitops/releases) · [GHCR](https://github.com/orgs/strata-silica/packages) · [Attestations](https://github.com/strata-silica/storage-gitops/attestations) · [Wiki](https://github.com/strata-silica/storage-gitops/wiki) · [Discussions](https://github.com/orgs/strata-silica/discussions)

<!-- gitops-status:start -->
[![Reconcile](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml?query=branch%3Amain)
[![Contract validation](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/strata-silica/storage-gitops/actions/workflows/validate.yml?query=branch%3Amain)
<!-- gitops-status:end -->

## 客户部署

仅在发布或收到客户请求后安装。定时巡检只读取状态。部署记录和功能验收分别展示。

<!-- customer-deployments:start -->
| Customer | Rook | Ceph (CSI + storage) | Harbor | Rclone CSI (optional) | Native apply | Usage |
| --- | --- | --- | --- | --- | --- | --- |
| RE8CH | [![Rook](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rook-ceph-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Ceph (CSI + storage)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-ceph-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Harbor](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-harbor-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Rclone CSI (optional)](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-rclone-storage-deployment.svg)](https://strata-silica.github.io/storage-gitops/#customers) | [![Native apply](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-native.svg)](customers/USAGE.md) | [![Usage](https://strata-silica.github.io/storage-gitops/customer-status/re8ch-usage.svg)](customers/USAGE.md) |
<!-- customer-deployments:end -->

[storagectl](docs/storage-api.md) · [安装](docs/standalone-storage.md) · [发布策略](docs/version-delivery.md) · [GitOps apply 流程](docs/gitops-apply.zh.md) · [状态巡检](https://github.com/strata-silica/storage-gitops/actions/workflows/customer-status.yml)

## 日常运维

- [Harbor 管理](docs/infrastructure-interfaces.md#harbor-runtime-administration)：`storagectl harbor` 直接在 Harbor 里管理项目、成员和机器人账号，不写 Git，也不改 Kubernetes 期望状态。
- [提供方托管的 OCI 命名空间](docs/storage-api.md#provider-managed-oci-namespaces) 与 [离线证据复核](docs/storage-api.md#offline-evidence-review)
- [R640 存储盘点](docs/storage-inventory.md)：离线校验从物理盘到数据集的分层快照
- [探针绑定](docs/runtime-images.md#initialize-re8ch-probe-bindings)：客户 reconcile 准入前必须完成
- [存储控制台](https://stsil.com/console/) · [RE8CH 入口](https://stsil.com/re8ch)

以上运维文档目前只有英文版。

[长期产品建设与外部接入验收指标](docs/hybrid-acceptance.zh.md)
