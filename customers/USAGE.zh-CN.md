# 客户安装与自愿上报

[English](USAGE.md) · 简体中文

Storage GitOps 使用客户自己的 Kubernetes 身份、配置、签名密钥和 OCI 制品运行。安装和上报都不依赖 service-backend。上报默认关闭，也不是许可证校验。

本实现沿用 [pillars-infra/network-gitops](https://github.com/pillars-infra/network-gitops/tree/main/customers) 的上报协议。README 徽章、Pages 和组织主页都由同一份客户声明生成。RE8CH 是客户；Lumora Lab 是资格验证实验室。声明一个客户不等于有原生安装回执。

## 客户集群里留下什么（livehook）

客户集群里只有被动的只读授权，没有常驻进程、CronJob、新的公网监听端口，也没有供应商的 GitHub Token：

- 原生 `apply` 成功时，把 `runtime-report.json` 原子写入已有的私有状态 ConfigMap。
- 客户管理员用 `customers/access/overlays/<客户>` 授予专用上报身份：`get /version`、`list nodes`、`get` 那一个状态 ConfigMap，可选再加 `get` 那一个 CephCluster。

`customer-usage` 每 6 小时以及每次交付后用 GitHub OIDC 短期身份读取，读取前先证明写入、Secret、Pod 列表、其他 ConfigMap 和 impersonate 全部被拒绝。原始数据只在内存里压缩，产物只保留 7 天。

## 公开字段

只有这些粗粒度字段会公开：客户 ID、实际交付版本、`applied` 结果、`verification=not_inferred`、原始交付小时、Kubernetes 小版本与发行版、云厂商 scheme、CPU 架构、分桶后的节点数，以及可选的组件健康枚举。原始 UID、资源名、IP、身份映射、日志、指标、命名空间、凭据和精确事件时间都不公开。多出来的字段一律拒收。

## 新增客户

1. 在 `customers/customers.json` 加一条（只有我们负责交付时才加 `customers/reconcile.json`）。同一个 PR 里运行 `python operations/customers/readme_table.py`；两个 README 的表格与声明不一致时 CI 失败。README 只展示 `relationship: customer` 的真实客户，实验室和设计伙伴只在 Pages 上出现。新行在客户开启上报前显示 `reporting off`。徽章 URL 固定，之后状态变化只更新 Pages，不需要提交。
2. 客户把 `customers/access/overlays/example` 复制成 `customers/access/overlays/<id>`，填入上报用户名、状态记录的命名空间和名字、（可选）CephCluster，并用客户自己的管理员身份 apply。供应商从不代为 apply。
3. 按英文文档的 Enable reporting 一节配置受保护的 `release-customer-report-<id>` 环境，然后运行一次 `customer-usage`。

## 可选的组件健康

`customers/access/health` 组件只对一个指定名字的 CephCluster 授予 `get`。在上报环境里配置加密的 `CUSTOMER_CEPHCLUSTER_NAMESPACE` 和 `CUSTOMER_CEPHCLUSTER_NAME` 后，`customer-usage` 先证明 CephCluster 的 `list`、`patch` 和读取其他名字都被拒绝，再在内存里把对象压缩成两个枚举：

| 组件 | 来源 | 公开值 |
| --- | --- | --- |
| `rook-ceph` | `status.phase` | `healthy` · `degraded` · `unhealthy` · `unknown` |
| `ceph` | `status.ceph.health` | `HEALTH_OK` → healthy，`HEALTH_WARN` → degraded，`HEALTH_ERR` → unhealthy |

容量、OSD/PG 数量、mon、地址和健康消息不会离开内存。由供应商交付的客户声明 `usage.scope: health`，只授予这一个组件（见 `overlays/re8ch`），不读节点、版本或状态记录，workflow 会先证明这些读取都被拒绝。之后新鲜的健康报告会替换供应商回执徽章上交付时的健康状态，交付日期保持不变。没有供应商交付回执的客户，组件徽章使用这份报告；没有报告时显示 `no component report`。健康只是观测，不等于功能验收。

## 退出

删除只读 RBAC 绑定和 OIDC 映射即可。徽章会随新鲜期过期变为 stale，最终显示 not reporting。
