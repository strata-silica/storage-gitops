Storage interface provenance
============================

Harbor: unmodified native Swagger/OpenAPI 2.0 from goharbor/harbor v2.15.1,
api/v2.0/swagger.yaml. Upstream Apache license is included in harbor/LICENSE.

Ceph: exported from the deployed v20.2.2 Dashboard native OpenAPI controller,
normalized as documented by storagectl.ceph_schema. Native paths and endpoint
versions remain unchanged. Upstream: https://github.com/ceph/ceph/tree/v20.2.2 ;
upstream license notices: https://github.com/ceph/ceph/blob/v20.2.2/COPYING .

Rclone file API: Strata-silica cloud-disk-gateway contract v1.0.0. This is the
restricted file service, not a claim that upstream Rclone RC supplies OpenAPI.

OpenAPI validation schema: https://spec.openapis.org/oas/3.0/schema/2024-10-18
(vendored under schemas/ for offline validation).
