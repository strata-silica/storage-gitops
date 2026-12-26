# Storage API standard and advanced use

The [versioned standard](../api/standard.json) indexes complete, fingerprinted provider schemas and first-party control interfaces. [Scalar](https://strata-silica.github.io/storage-gitops/api-reference/) runs a pinned, self-hosted renderer with no hosted proxy, telemetry or saved authentication. Select your installation server and supply your own native credential. Public reference access does not grant customer access.

## Plan storage from a service declaration

Run `storagectl plan --file service.json` or pipe UTF-8 JSON to `storagectl plan`.

```json
{
  "serviceRef": "acme/search.v1",
  "requires": [
    {"name": "uploads", "protocol": "s3"},
    {"name": "assets", "protocol": "posix", "shared": true},
    {"name": "cache", "protocol": "block", "capacity": "8Gi"},
    {"name": "images", "protocol": "oci"}
  ]
}
```

The Catalog service reference is opaque metadata. A slash in it never becomes
a resource name or provider path. Declare only consumed dependencies. An empty list produces no storage operations.
The planner maps S3 to a bucket, POSIX to a filesystem share, block to a volume
and OCI to a private registry project. Each name is a logical dependency within
the service. Duplicate names, unsupported protocols, shared block access and
fields such as ports or existing targets fail the whole plan.

Planning is offline. `requiresBinding` lists arguments for the authenticated
project to resolve, including the physical name and any placement or owner.
Capacity uses bytes or Ki, Mi, Gi, Ti units. A volume accepts size directly.
When `requiresQuotaBinding` is true, the project must enforce the requested
quota separately before provisioning. No existing resources are adopted.
The plan grants no access, executes no writes and records no charges.

## Native provider coverage

Harbor retains all 203 operations from the upstream 2.15.1 schema, including projects, quotas, robot accounts, replication, retention, immutable tags, scanners, vulnerability reports, SBOM reports, signatures/accessories, audit logs and administration. A schema describes capabilities; the caller's native role determines which operations succeed. `storagectl harbor request` preserves native method, path, query and JSON body. Use `--header-env HEADER=ENV_NAME` for native custom headers without putting values in shell arguments. Basic robot credentials come from the documented environment variables. Do not store credentials in a workflow plan or repository.

A scan is asynchronous: POST the artifact's `/scan` endpoint with `scan_type` equal to `vulnerability` or `sbom`, then poll the corresponding overview to native Success. Download `/additions/vulnerabilities` from the image only after completion. For SBOM, use `sbom_overview.sbom_digest` as the artifact reference for `/additions/sbom`; the image digest is not the SBOM accessory digest. Signing is an OCI/cosign operation, not an invented Harbor signing REST endpoint: sign the immutable registry digest, verify the signature identity and issuer, and attach/verify the native SBOM as an attestation. The supplier smoke workflow performs this sequence on its own private synthetic repository and publishes sanitized evidence. Harbor accessories list the resulting registry artifacts; a tag or HTTP 202 is not completion evidence.

The published Rook schema is exported from the actual v1.20.3 API, retaining all 54 schemas. It covers pools, filesystems, subvolumes, object stores/users/realms/zones, mirroring, NFS, snapshots, bucket notifications/topics and advanced cluster storage configuration. `storagectl rook get <resource>.ceph.rook.io` reads native resources under the explicit operator context. Desired-state writes belong in the supplier's reviewed customer overlay and release contract, then the bounded cloud SSA executor. The browser bridge deliberately does not perform Rook writes. Storage topology and resilience settings remain installation-specific; publishing these APIs does not request or establish Ceph HA.

Ceph preserves the native Dashboard API, including pools, filesystems, RBD, snapshots, RGW, health and task operations. Use the installation's own Dashboard token and trusted TLS. The operator-context bridge consumes the already configured native producer credential internally and verifies the exact Dashboard certificate. It never publishes that credential or opens the Kubernetes API to guests.

## Provider-managed OCI namespaces

The provider runs `storagectl harbor project ensure --binding UUID --repository NAME`
only after authorizing the consumer and resolving its immutable resource binding.
Use the server-owned binding UUID, never a shared tariff ID or a tenant-supplied
project. Keep the Harbor administrator binding in the isolated provider process.
Do not share its environment with the console or consumer processes.

The command verifies the administrator and the private project owner, and returns
the project and repository path components. The first manifest push creates the
repository. The service must authorize each operation against the same binding
and enforce metering. A successful project check alone grants no consumer access.

## Local interactive console

Install the signed storagectl release, then run `storagectl console --help`. Example:

```sh
storagectl console --context customer-a --harbor-url https://registry.example.com
```

Open the private, one-use launch URL printed in your terminal. It grants only your loopback browser session; do not share it. The server binds 127.0.0.1 on a random port, requires an exact Host and same Origin, and uses a per-port HttpOnly SameSite Strict cookie. Native requests retain paths, methods, query, content types and caller authorization. Rook is read-only; private Ceph and file APIs can use the explicit operator context. Each customer console has an independent port/session. Set provider URLs explicitly to use external installations. The public Harbor installation allows browser requests only from the exact supplier documentation origin and requires explicit visitor authorization, without ambient cookies. A private installation must opt in to its own CORS policy or use the local console.

## Rclone orchestration

The file API supports native storage objects plus asynchronous copy/sync jobs. `storagectl workflow --plan PLAN.json --report REPORT.json --context CUSTOMER` runs a client-side dependency graph with at most 64 steps, bounded concurrency and native job polling. The plan uses the file API operation names and arguments, `needs` dependencies, and `$from` references to a dependency result via JSON pointer. No extra cluster daemon or polling controller is installed. See [workflow format](../operations/interfaces/workflow.py) and the console OpenAPI for exact fields.

The console also exposes typed native Rclone copy, copyto, move, moveto, sync, check, cryptcheck and bisync using preconfigured remote names. Include/exclude filters, bandwidth limits, transfers, checkers, retries, dry runs and verification options remain explicit. Destructive operations require `allowDelete`. Bisync requires a durable workdir ID under the mounted workspace; resync is explicit. Configuration editing and arbitrary shell commands are not delegated. Rclone always uses the installed config file rather than a shell-dependent default.

Workflow reports are private, atomically written and contain operation/job IDs, states and result hashes, not file contents, signed URLs or credentials. Execution uses a process lock (Linux/macOS). `--resume` polls a known native job or skips an already completed step; missing jobs, expired native history, lost transport and interrupted mutation outcomes become unknown. Resolve unknown outcomes against native state before starting replacement work. Never blindly retry a sync or move. Reports cannot reconstruct nonpersisted outputs for a later dependency; resume fails safely in that case.

## Customer reconcile and evidence

`customers/reconcile.json` binds each invited customer to its exact clusterRef and approved supplier release contracts. The supplier-owned `customer-reconcile.yml` validates this binding, dispatches the existing protected publisher workflows, and waits for their actual conclusions. All runtime writes still use bounded cloud SSA. The legacy storage reconcile entrypoint only dispatches the supplier publisher and binds the expected accepted digest; it has no Kubernetes credential or OIDC grant.

RE8CH is an invited bare-metal customer. Its domain reconcile cannot select supplier storage namespaces or renamed supplier contracts. Customer infrastructure grants narrowly scoped object access at invitation; the supplier owns internal desired state and ongoing reconcile. A second customer adds an independent invitation, cluster binding and contracts; changing a label on the RE8CH contract is rejected. No second installation is claimed until it actually exists.

README renders one row per customer. Ceph combines CSI and storage evidence conservatively: both must exist and the worst/oldest relevant result bounds the badge. Public receipts show the customer name, immutable revision/digest, actual deployment outcome and dated health. Dispatch, authorization and configuration alone never render a healthy deployment.

## Customer operations in storagectl 1.2

The [Storage API](../api/console/openapi.json) runs inside the authenticated local console. Select **Strata Storage API** in Scalar. CLI and HTTP use the same handlers. Each request uses the configured provider account or the explicitly chosen Kubernetes operator context. Use a separate console per customer. These operations never dispatch GitHub workflows or write Kubernetes objects. GitOps maintains the installed services. Keep customer data and resource requests outside installation declarations.

```sh
storagectl registry health --harbor-url "$REGISTRY"
storagectl artifact inspect --harbor-url "$REGISTRY" --project team --repository models/demo --reference v1
storagectl pool list --namespace rook-ceph --context "$CONTEXT"
storagectl volume create --ceph-url "$DASHBOARD" --pool data --name cache --size 32Gi
storagectl task list --ceph-url "$DASHBOARD"
storagectl volume inspect --ceph-url "$DASHBOARD" --pool data --name cache
storagectl snapshot create --ceph-url "$DASHBOARD" --pool data --name cache --snapshot before-update
storagectl filesystem create-share --ceph-url "$DASHBOARD" --filesystem shared --name datasets
storagectl bucket create --ceph-url "$DASHBOARD" --name training-data --owner team
storagectl transfer plan --context "$CONTEXT" --source cephfs:datasets --destination archive:datasets-v1
storagectl transfer backup --context "$CONTEXT" --source cephfs:datasets --destination archive:datasets-v1
storagectl transfer restore --context "$CONTEXT" --source archive:datasets-v1 --destination cephfs:restored
```

Run each operation separately. Inspect submitted work before dependent commands. Ceph writes conservatively return submitted. Check the task and resource, including clone completion. A volume is an RBD image in an existing pool. A share is a subvolume of an existing CephFS. Neither attaches a workload. Sizes accept bytes or binary Ki, Mi, Gi, Ti. Volume pages contain up to 100 entries, starting at --offset 0. Use the existing scoped Dashboard bearer and Harbor robot environment bindings. Rook inventory requires read access. Transfers require exec access to the installation's Rclone container and preconfigured remotes.

Use distinct non-overlapping remote directories, including across aliases. Plan runs copy in dry-run mode. Backup, copy and restore use the same immutable copy followed by a one-way download check. Existing unrelated destination files remain. A failed command can leave partial output. Inspect both sides before retrying. Use a fresh versioned directory for each backup. Quiesce writers or use consistent snapshots for live data. Empty directories, permissions, retention, application cutover and database consistency are outside this file-content check.

## Production HOT CHECK

Use an authorized account on the actual installation. Each invocation writes a random strata-hot object. A pass requires initial absence, creation, first read, update, changed readback, deletion and confirmed absence. Preserve JSON and the exact target context as evidence. Investigate unknown or pending cleanup before another run. A failed create can have ambiguous effects. The client never automatically removes an object after a failed create.

```sh
storagectl doctor --hot-check --service rbd --context "$CONTEXT" --pool "$POOL"
storagectl doctor --hot-check --service cephfs --context "$CONTEXT"
storagectl doctor --hot-check --service rclone --context "$CONTEXT" --remote "$REMOTE"
storagectl doctor --hot-check --service rgw --s3-url "$HTTPS_S3_ENDPOINT"
storagectl doctor --hot-check --service harbor --harbor-url "$REGISTRY" --project-id "$PROJECT_ID"
```

RBD creates a 4 MiB image and expands it to 8 MiB. CephFS uses the gateway cephfs remote. Rclone uses a named configured remote. Both overwrite a unique file. RGW requires boto3, an HTTPS endpoint, a private S3 principal with bucket and object CRUD, and no default object retention. Harbor checks project label CRUD using HARBOR_ROBOT_USER and HARBOR_ROBOT_PASSWORD. OCI transfers and supply chain verification run separately in the supplier smoke workflow.

For actual OCI CRUD use `storagectl doctor --hot-check --service artifact --harbor-url "$REGISTRY" --project "$PROJECT"`. Run this in the supplier smoke project with repository list/pull/push and artifact read/delete. The check pushes two uniquely labelled manifests to one random tag in storage-interface-smoke, checks both digest and tag reads, deletes only those two digests and confirms both digests and the tag are absent. The supervised Harbor operator job also exercises project label CRUD. It removes its temporary project robot after the checks.

## External bucket and byte buffer checks

Use an existing S3-compatible bucket with permission to create, replace, read and delete probe objects. The installer does not create external buckets. Select either a configured bucket alias or an S3 remote plus an explicit bucket. Check retention and versioning first. Absence is verified in the current namespace, without purging historic versions or delete markers.

```sh
storagectl doctor --hot-check --service bucket --context "$CONTEXT" --remote "$BUCKET_ALIAS"
storagectl doctor --hot-check --service bucket --context "$CONTEXT" --remote "$S3_REMOTE" --bucket "$BUCKET"
storagectl doctor --hot-check --service ram
storagectl doctor --hot-check --service vram --gpu-index 0
```

The bucket check verifies the resolved S3 backend, writes two binary versions of a random object, reads both, restores each to a new file on the cephfs remote, compares bytes and records SHA-256. It removes the probe and restored files. A failed or unknown cleanup requires checking both the reported name with suffix .bin and its .restore mirror.

Run the buffer command on the target machine. It accepts one JSON object per line and returns one response per line. A session owns its allocations until delete or EOF. RAM uses zeroed byte arrays. GPU mode requires an OpenCL GPU and its driver on the host. It never falls back to CPU. Device allocations are released through OpenCL. The driver controls physical page reuse. A unified-memory device shares physical RAM.

```sh
storagectl buffer --device opencl:0 <<'JSON'
{"op":"create","name":"a","size":4096}
{"op":"write","name":"a","offset":16,"base64_data":"YWJj"}
{"op":"read","name":"a","offset":16,"size":3}
{"op":"copy","source":"a","name":"b"}
{"op":"sha256","name":"b"}
{"op":"list"}
{"op":"delete","name":"a"}
{"op":"delete","name":"b"}
JSON
```

Use --device ram for CPU memory. Size and offset are in bytes. Per session the limit is 128 buffers totalling 64 MiB, with 1 MiB per read or write. Operations accept only session-local names. Other processes, arbitrary addresses and shared device handles are outside the interface.

### Running application grants

Use the [app contract](../api/app/openapi.json) on the operator host.
Start `storagectl app serve` with an explicit context, namespace, Pod,
container, driver, private new admin file and one --allow per operation.
The loopback listener pins one container lifetime. The operator needs Pod
read access and either pods/proxy for ComfyUI on 8188 or pods/exec for
Redis with redis-cli already configured. Keep these permissions and the
admin file outside the agent account.

Use `storagectl app grant` with --admin-file, a fresh --access-file,
one --scope per delegated action and --ttl in seconds. Only the latest
grant is active. Deliver only its private file to the agent on the same
host. Use `storagectl app inspect` or `storagectl app hot-check` with
--access-file. Revoke with `storagectl app revoke --admin-file PATH`.
The operator session lasts at most one hour. Expiration and revocation
deny subsequent requests. Allow in-flight work to finish cleanup.
Remove expired files. The public reference cannot call this local broker
from a browser.

Redis checks create a unique expiring key, verify contents and allocation
growth, then conditionally delete it. Purge requests allocator cleanup
and may leave RSS unchanged. ComfyUI checks require hot-check and reclaim,
an idle cold GPU and an exclusive workload window. Queue checks cannot
prevent concurrent submissions. Reclaim unloads models and clears caches
for the whole application. The fixed image jobs measure PyTorch reserved
bytes and delete their own history. Inspect the application after a timeout.

### HOT CHECK history

Run `storagectl history` on the executing host, optionally with --service
or --id. The broker stores application checks on the operator host.
Records live under `$XDG_STATE_HOME/strata-storage/hotcheck` (default
`~/.local/state/strata-storage/hotcheck`). Protect this directory and its
local HMAC key. Successful checks require verified cleanup and a valid
local receipt. This proves integrity only within that operator's trust
boundary. Failures and interruptions remain visible. Retain records until
the operator archives or removes them. Following the
[biziops HOT CHECK model](https://github.com/biziops/hotcheck), every
state-changing test runs again even when matching evidence exists.

[Runtime images and CRI admission](runtime-images.md)

### Offline evidence review

Run from the source checkout with the same private HOT CHECK history and explicit run IDs.

```sh
python3 operations/interfaces/protocol_evidence.py \
  --bucket "$BUCKET_RUN" --artifact "$OCI_RUN" --cephfs "$CEPHFS_RUN" \
  --rclone "$RCLONE_RUN" --csi csi-acceptance.json
```

Exit zero requires four authenticated HOT CHECK receipts with ordered CRUD and cleanup, including both S3 to CephFS copy receipts, a structurally complete CSI lab report for RBD and CephFS, and the Rclone binary HTTP PUT/GET schema. The unsigned lab file must come from a trusted run of operations/components/csi_acceptance.py. Missing or invalid evidence exits nonzero. Output omits identifiers and paths.

Review target hashes, revisions and times separately. Receipts can span installations and dates. This historical review never authorizes reuse or establishes current health. HTTP remains untested until a consumer uploads and retrieves matching bytes with scoped capabilities and confirms cleanup independently.

## Agent task submission and migration review

Read the [machine-readable operation index](https://strata-silica.github.io/storage-gitops/api/agent.json).
Resolve each schema relative to the index, verify its SHA-256 and use the JSON pointer.
The authenticated operator console accepts only IDs in the POST /v1/tasks operationId enum.
Use one private state directory per operator and provider context. No credential belongs in a task body.

Start the installed client with `storagectl console --prices /path/to/rules.json` or omit
the option for default prices. Use the one-time local launch URL and same-origin session.
A trusted JSON price file can contain e.g. `{"storage_migration_review":{"success":2,"query":0}}`.
Admission freezes the effective rules and version. Credits are integers. Reserve, failure,
cancelled and query default to zero, success to one, refundPercent to 100 and billChildren
to false. Local quotes do not debit a ledger or grant access.

Submit POST /v1/tasks with Content-Type application/json and a unique Idempotency-Key.
For `storage_migration_review` pass [the migration request](../schemas/storage-migration.schema.json)
as parameters. The caller chooses the target. dryRun=true computes expected headroom and
minimum duration. dryRun=false checks a supplied receipt against that same pre-copy inventory.
Neither mode copies, deletes or verifies a live device. Use opaque resource aliases.
Poll the returned statusURL. On a lost response, repeat the same key and body. A changed
body conflicts. An unknown mutation requires native readback before further action.

## Catalog discovery

Publish only the OpenAPI 3.1 document at `/catalog/openapi.json` to the
Catalog. The operation `strata_capabilities` takes no parameters and reports
interface families, without resource inventory or operator status. The existing
manager-only `/v1/capabilities` retains its UserHub authorization.

Build the public-control image with `operations/public_control/requirements-catalog.txt`.
Bind `https://strata-storage.service.re8ch.com` to the installation through
Pillars. Mount a read-only `catalog-binding.json` alongside `server.py` only
after approval. Set `activeOrgRef` to the installation's STORAGE_ORG, copy
`ownerOrgRef`, `toolRef` and `bindingRef` from the approved binding, and set
`jwks` to the invocation issuer's public JSON Web Key Set. Update the public
keys with each issuer rotation. Never include a private key or session token.

The endpoint accepts a signed RS256 invocation token with this installation's
audience, exact binding and only `storage:capabilities:read` for at most five
minutes. Missing configuration returns HTTP 503. Removing the binding file
disables delegated reads without changing manager access.

For existing isolated installations with cryptography already installed, use
the same read-only volume as the Bifurcate collector. Download the reviewed
wheel at packaging time with
`python -m pip download --only-binary :all: --no-deps -r operations/public_control/requirements-catalog.txt`.
Mount `pyjwt-2.15.1-py3-none-any.whl` as binary data alongside `server.py`.
Startup checks its pinned SHA-256 before adding it to the Python path. No
runtime package download is required.

Request HTTPS audience `strata-storage.service.re8ch.com` through the
installation's public service owner. Declare GET paths
`/catalog/openapi.json` and `/v1/catalog/capabilities` to Service
`re8ch-default/strata-storage`, port 8080, without redirects or rewrites.
The existing apps domain is not the token audience.

## Compare an existing AWS object with a grant snapshot

Use `storagectl plan --attach-only snapshot.json --file service.json` for an
offline comparison. The service requires a named object dependency without a quota
and an `attachments` map keyed by dependency name. Each entry specifies tenant,
principal, provider, providerAccount, literal resource, positive integer epoch
and operation. The supported subset is shown below.

| Provider | Protocol | Account | Resource | Operation |
|---|---|---|---|---|
| aws | s3 | 12 digits | `arn:aws:s3:::bucket/key` | s3:GetObject |
| gcp | gcs | project ID | `gs://bucket/key` | storage.objects.get |
| cloudflare | s3 | 32 lowercase hex digits | `r2://bucket/key` | s3:GetObject |
| azure | blob | storage account | `https://account.blob.core.windows.net/container/key` | Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read |

Resource strings are comparison identifiers. Obtain ownership independently
from the provider. Matching a storage account name alone cannot establish an
Azure tenant. A matching read action does not establish the full effective
permissions of a provider credential. AWS, R2 and GCS have Pod readers here.
The pilot accepts
simple bucket names without dots and keys with alphanumeric, dot, dash,
underscore and slash characters. The independent snapshot has the same
serviceRef and a grants map with identical scope, active set to true and
operations containing only the corresponding read action in place of operation.
The CLI also accepts the live binding's grant JSON directly. A top-level
`expiresAt` must be in the future with an explicit timezone when supplied.
The Pod always requires it. Both paths reject duplicate fields at any depth.

The snapshot is an input to comparison. It cannot authenticate a caller or
prove freshness. Obtain the current grant from its authority at use time.
No credentials, provider calls, detach writes or provisioning actions are
produced. Discarding the match leaves the object intact. Activation still
requires current authorization, verified transport and a consumer read using
the expected bucket owner.

## Live namespace binding for the single-object pilot

The optional s3_job renderer uses a dedicated service account. A tenant
administrator binds that account to get one immutable ConfigMap by name.
Strata reads it with the Pod identity, checks the expected account UID,
namespace, binding UID, tenant label, grant expiry and exact scope, then
rechecks the grant before accepting bytes. An independently scoped IAM Roles
Anywhere certificate allows only the fixture read. Use a short expiry and
keep the signing key in the write-only Secret broker. Never put it in the
binding or job specification.

The read phase requires a matching digest. For aws-revoked remove the IAM
permission and require AccessDenied on the same key. For tenant-revoked
remove the RoleBinding and require Kubernetes 403 without mounting identity
material. Remove the binding ConfigMap only after revoking both permissions.
Verify the original object independently. No storage resource is provisioned
or deleted by this adapter. This does not register a tenant catalog class.


For R2 specify `provider=cloudflare`, the 32-character account ID as
`owner`, a literal `bucket` and `key`, expected `size` (1–1024 bytes) and
SHA-256 hex `digest`. Restrict [temporary credentials](https://developers.cloudflare.com/r2/api/s3/temporary-credentials/)
to the object and mount only `accessKeyId`, `secretAccessKey` and
`sessionToken` from the Secret broker. Keep the parent credential outside
the workload. The reader pins the account in the global R2 S3 TLS host and
uses path-style signing. It does not use AWS STS or ExpectedBucketOwner.

A rejected unsigned HEAD with a Cloudflare trace header proves transport
only. After a successful read, revoke the provider identity independently
and run `r2-revoked` with the same Secret and live grant. Require GetObject
[401 Unauthorized](https://developers.cloudflare.com/r2/api/error-codes/)
or 403 with AccessDenied, InvalidAccessKeyId or InvalidToken. Observe the
provider-side revocation and credential lifetime independently, since an
HTTP error alone cannot prove why access ended. Follow the same
`tenant-revoked`, detach and retention checks as the AWS pilot.

For GCS use `provider=gcp`, the bucket project ID as `owner`, literal
`bucket` and `key`, `size` (1–1024 bytes), SHA-256 hex `digest` and the full
`//iam.googleapis.com/projects/NUMBER/locations/global/workloadIdentityPools/POOL/providers/PROVIDER`
as `audience`. Verify bucket ownership independently and restrict the pool
provider to the expected cluster issuer, service account subject and UID.
Grant the federated principal direct, time-limited access to only the exact
object. The projected Kubernetes JWT uses the HTTPS form of the audience
and is exchanged via [Google STS](https://docs.cloud.google.com/iam/docs/reference/sts/rest/v1/TopLevel/token)
for a read-only storage token. No provider Secret or SDK is mounted.
The default STS endpoint is global. For a [regional exchange](https://docs.cloud.google.com/iam/docs/best-practices-for-using-workload-identity-federation)
set `stsRegion` to `africa-south1`, `europe-west1` or `asia-east1`.
The host is pinned and never falls back to a different region. The provider
audience and GCS download endpoint are unchanged.

After a successful read, remove the object grant while keeping WIF active.
Run `gcs-revoked` and require a successful exchange followed by a forbidden
403 on the same GCS media request. For a non-JSON media denial, require
a GCS upload trace header plus a JSON 403 forbidden from the same object's
metadata API using the same access token. Verify the IAM policy independently.
Then follow the same tenant denial, detach and retention checks. Removing
namespace RBAC alone cannot invalidate a Google token or disable the pool.

## Bounded object relay

The optional `relay.py` adapter accepts only a versioned GCS favicon to
R2, then the identical R2 key to S3 in eu-north-1. Both staging keys use
`pilot/strata-250/<32 lowercase hex digits>/favicon.svg`. Each leg needs its
own service account, immutable ConfigMap and exact-name GET Role. A tenant
administrator reviews and issues the serialized `relay.grant(spec)` under
`data.grant`. Pin its UID in the Job after creation. Verify provider account
ownership and transfer costs independently before authorizing either leg.

The grant names both endpoints, source generation for GCS, tenant, principal,
epoch, expiry, operations and expected SHA-256 for exactly 227 bytes. Issue
separate short-lived credentials for each role. Copy and replay require
source read and destination create. Verification requires destination read
only. Credentials never belong in the spec or grant.

Run `copy` once, `verify` independently, `replay` against the confirmed existing
object and `verify` again.
Every write is a single [conditional PUT on R2](https://developers.cloudflare.com/r2/api/s3/api/)
or [S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)
with `If-None-Match: *`. Replay requires 412 PreconditionFailed and reads the
source again. It is a real create attempt if the key disappears, so preserve
the destination until all tests finish. No overwrite retry, list, sync,
delete or rollback is performed. Revoke provider grants independently of
namespace RBAC. A failed post-write recheck does not undo a committed write.
