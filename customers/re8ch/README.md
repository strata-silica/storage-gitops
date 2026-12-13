RE8CH invites Strata-silica through its existing exact OIDC infrastructure binding. The infrastructure administrator applies invitation.yaml once; it grants exact-name get/patch/update only and precreates only the Harbor accepted-state ConfigMap. It grants no Secrets, logs, token creation or workload creation. Ordinary delivery stays in bounded cloud SSA.

Harbor installation adopts ten existing controllers with replicas=1 and a supplier installation label. requireExisting binds existing object UIDs; prune is disabled. It retains customer Pod templates, images, configuration, accounts and volumes. This proves real controller adoption, not a fresh installation or push/pull functional acceptance. Full imported product configuration remains under clusters/re8ch/components/harbor.


Native supplier publication uses the dedicated strata-silica:storage-publisher:re8ch group, mapped only from the exact supplier workflow identity. Its three invitation Roles grant only the product installation resources; the customer backend data-storage group remains separate. Historical compatibility contracts cannot be published by the supplier workflow.
