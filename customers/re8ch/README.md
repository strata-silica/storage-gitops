RE8CH invites Strata-silica through its existing exact OIDC infrastructure binding. The infrastructure administrator applies invitation.yaml once; it grants exact-name get/patch/update only and precreates only the Harbor accepted-state ConfigMap. It grants no Secrets, logs, token creation or workload creation. Ordinary delivery stays in bounded cloud SSA.

Harbor installation adopts ten existing controllers with replicas=1 and a supplier installation label. requireExisting binds existing object UIDs; prune is disabled. It retains customer Pod templates, images, configuration, accounts and volumes. This proves real controller adoption, not a fresh installation or push/pull functional acceptance. Full imported product configuration remains under clusters/re8ch/components/harbor.


Native supplier publication uses the dedicated strata-silica:storage-publisher:re8ch group, mapped only from the exact supplier workflow identity. Its three invitation Roles grant only the product installation resources; the customer backend data-storage group remains separate. Historical compatibility contracts cannot be published by the supplier workflow.

### Private workload input fixture (#234)

The customer owns `workload-inputs/bootstrap.yaml`. Submit it through the customer bounded SSA path after verifying that the claim name is unused, cephfs-r640 has Retain, and the DNS01 issuer is ready. Require a fresh PVC UID, a completed Job, no running seed Pod and a Ready Certificate before attaching. The single-use Job reproduces the synthetic source from Git and refuses a nonempty volume. Preserve both Job and PVC on detach.

Render the supplier chart with release name `workload-inputs`, namespace `storage-fabric` and `workload-inputs/values.yaml`. Keep the four resulting objects under reviewed exact-name delivery. Route `workload-inputs-reader.service.re8ch.com` only in private DNS to the resulting ClusterIP. No public ingress, storage Secret privileges or grants are part of the fixture. Verify both consumers with separate expiring grants for version `v1`, 23 bytes, SHA256 `110e9b0ab4a39db1613cd7dff205c240a4ed55467e5b4f021a775ca2437bfa35`. Revoke both grants and verify denial before detaching.
