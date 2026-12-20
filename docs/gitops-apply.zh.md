# GitOps apply 流程

[English](gitops-apply.md) · **简体中文**

本文说明一次变更如何从 `main` 到达客户集群，以及每一步留下哪些证据。所有集群写入都经过受保护的 GitHub Environment 和有界 SSA executor，没有人工 `kubectl apply` 路径。

## 角色与权威

| 对象 | 权威 | 位置 |
| --- | --- | --- |
| 期望状态 | GitHub `main`（签名提交 + PR） | 本仓库 |
| 运行状态 | Kubernetes | 客户集群 |
| 写入者 | `ceph-static-release.yml`、`storage-static-release.yml` | 受保护 Environment |
| 客户与组件清单 | [`customers/reconcile.json`](../customers/reconcile.json) | 本仓库 |
| 交付授权 | [`governance/authority.yaml`](../governance/authority.yaml) | 本仓库 |
| Environment 规则 | [`governance/github/environments.yaml`](../governance/github/environments.yaml) | 本仓库 |

一个资源只能有一个写入者。`customerDomainFallback: forbidden` 表示客户域不会回退到其它写入路径。

## 发布到客户的标准链路

```text
PR 合并到 main
  └─ validate.yml            构建 strata-storage.tar.gz 并签发 attestation
在当前 main 上推送稳定 tag vX.Y.Z
  └─ version.yml
       ├─ promote            校验 tag = main、attestation、CLI 版本号，发布 Release 资产
       ├─ public-check       cold-storage.yml：隔离环境冷启动与恢复
       └─ deliver            标记 latest，派发 customer-reconcile.yml
            └─ customer-reconcile.yml
                 ├─ plan       按 customers/reconcile.json 生成矩阵
                 ├─ admission  customer-image-check.yml：节点拉取签名镜像
                 └─ reconcile  逐个调用写入者并等待结果（max-parallel: 1）
                      ├─ ceph-static-release.yml     rook-ceph / ceph-csi-drivers / rook-ceph-cluster
                      └─ storage-static-release.yml  main-data-storage-harbor
customer-status.yml          安装完成后及每 6 小时只读巡检
```

1. **版本号**：同时更新 CLI 版本与 [`customers/version.json`](../customers/version.json)，见 [版本交付](version-delivery.md)。tag 不可变，不要移动或重建。
2. **防陈旧派发**：每个写入工作流都接受 `expected_revision`，与运行时的 `GITHUB_SHA` 不一致即拒绝执行。
3. **准入先于写入**：镜像拉取门禁失败时，不会获取写入锁，详见 [运行时镜像](runtime-images.md)。门禁需要客户批准的探针绑定（executor Environment 中的 `STORAGE_PROBE_TARGETS` 与 `STORAGE_PROBE_AUTH`）。绑定缺失时准入以 `target_binding_missing` 失败，不写入任何内容。首次绑定用 [`bind_customer_probes.py`](runtime-images.md#initialize-re8ch-probe-bindings) 完成。
4. **串行**：并发组 `storage-invited-install` 与 `ceph-runtime-operations` 都不会取消进行中的运行。

## 手动操作入口

只在 `main` 上派发。下列命令只负责触发工作流，真正的写入仍在受保护 Environment 中执行。

| 目的 | 命令 |
| --- | --- |
| 按已接受状态重放某客户全部组件 | `gh workflow run customer-reconcile.yml --ref main -f customer=re8ch` |
| 投递某个已发布版本 | `gh workflow run customer-reconcile.yml --ref main -f customer=all -f version=vX.Y.Z -f revision=<main SHA>` |
| 恢复中断的版本推广 | `gh workflow run version.yml --ref main -f version=vX.Y.Z` |
| Ceph 组件只读观察 | `gh workflow run ceph-static-release.yml --ref main -f release=rook-ceph -f action=observe -f execute=false` |
| Ceph 组件 SSA 准入预检（不写入） | `gh workflow run ceph-static-release.yml --ref main -f release=rook-ceph -f action=reconcile -f execute=false` |
| Harbor 只读状态 | `gh workflow run storage-static-release.yml --ref main -f contract=contracts/releases/main-domain/main-data-storage-harbor.yaml -f status_only=true` |
| 受监督的 RE8CH Harbor 检查 | `gh workflow run harbor-operator-check.yml --ref main -f mode=readiness` |

`storage-static-release.yml` 的 `mode`：

- `publish`：编译、签名并发布新的 bundle，再按需执行。
- `reconcile`：重放已接受 digest，可用 `expected_accepted_digest` 作为前置条件。
- `reset`：用已认证的 `reuse_digest` 与 `reuse_source_commit` 清除阻塞。

`harbor-operator-check.yml` 默认 `readiness`。其它模式（如 `membership-readiness`、`probe`、`generate-sbom`、`lifecycle`、`cleanup-fixture`）通过运维绑定只作用于临时测试对象或指定 digest，不改 Kubernetes 期望状态。

`ceph-static-release.yml` 的 `action` 还包括 `force-reconcile`、`suspend`、`resume`、`reset` 和 `rollback`。`rollback` 必须同时提供 `approved_digest` 与 `approval_ref`。不会回退客户数据。

## 失败与恢复

- 新的 main-domain publish 在接受前检查就绪状态。失败时 executor 尝试该发布持久状态中的上一个 bundle 并再次检查；即使恢复成功，新发布仍记为失败。
- 缺失历史、受保护对象或恢复失败需要人工调查，不会自动强制接管。
- HOT CHECK 历史记录（[storage-gitops-hotcheck](https://github.com/strata-silica/storage-gitops-hotcheck)）不能触发回滚，也不能作为发布门禁。

## 证据分层

| 证据 | 说明 | 不代表 |
| --- | --- | --- |
| Release + attestation | 某次源码构建的确切产物 | 已安装 |
| 安装回执（deployment receipt） | 客户集群实际应用的 bundle digest | 工作负载健康 |
| 运行状态（customer-status） | 观测时刻的工作负载就绪情况 | 业务功能可用 |
| 功能验收（smoke / HOT CHECK） | 某次实测的业务结果 | 之后仍然可用 |

README 中的客户部署表由 `operations/customers/readme_table.py` 从 [`customers/customers.json`](../customers/customers.json) 生成，只列 `relationship: customer` 的客户。每一列对应一层证据，不能互相替代。

## GitOps 之外的运行时管理

`storagectl harbor` 直接调用 Harbor 管理账号、成员和机器人，不派发工作流、不写 Git，也不改 Kubernetes 期望状态，因此不属于本流程。见 [Harbor 运行时管理](infrastructure-interfaces.md#harbor-runtime-administration)（英文）。

## 独立客户

不经过 RE8CH 集成的客户使用 `operations/releases/storage.py` 的 `init → build → publish → plan → apply → observe`，以客户自己的 kube context、OCI 仓库和签名密钥完成交付。`plan` 只做读取与服务端 dry-run；`apply` 需要精确的 `--approve sha256:<planDigest>`，计划 20 分钟后过期。详见 [独立部署](standalone-storage.md)。

## 相关文档

[版本交付](version-delivery.md) · [运行时镜像与准入](runtime-images.md) · [独立部署](standalone-storage.md) · [组件资格](component-qualification.md) · [Wiki](https://github.com/strata-silica/storage-gitops/wiki) · [Discussions](https://github.com/orgs/strata-silica/discussions)
