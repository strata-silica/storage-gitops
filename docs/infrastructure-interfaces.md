# Infrastructure storage interfaces

Strata-silica owns these contracts. A customer installation is not a platform tenant.
The machine-readable entry point is [api/interfaces.json](../api/interfaces.json).
The client and schemas ship in the signed GHCR storage installer. Pull its
immutable digest with Flux, verify its signature, and extract the included
`strata-storage.tar.gz`. Install with:

```sh
python strata-storage/operations/interfaces/install.py --prefix "$HOME/.local"
storagectl --help
storagectl harbor schema > harbor-swagger.yaml
storagectl ceph schema > ceph-openapi.json
storagectl rclone schema > rclone-openapi.json
```

Python 3 is
sufficient for HTTP calls. Kubernetes calls additionally use the infrastructure
caller's existing `kubectl` and explicit context. No kubeconfig, passwords or
keys are shipped. There is no new resident gateway or shared platform adapter.

## Harbor

The complete Harbor 2.15.1 Swagger/OpenAPI 2.0 specification is pinned at
[api/harbor/swagger.yaml](../api/harbor/swagger.yaml), with its upstream digest
in the interface catalog. Preserve its native operation IDs when generating SDKs.
API management is `/api/v2.0`; artifact bytes use OCI Distribution `/v2/`.
Use Docker, Podman or ORAS for registry push/pull, not a management-API upload.
Use a project-scoped native robot account for automation. Inject credentials
through the approved credential system; the client accepts environment variable
*names*, not passwords in argv, and does not implement interactive browser login.

```sh
python operations/interfaces/storagectl.py harbor schema > harbor-swagger.yaml
python operations/interfaces/storagectl.py harbor --url "$HARBOR_ORIGIN" \
  --user-env HARBOR_ROBOT_USER --password-env HARBOR_ROBOT_PASSWORD GET /projects
python operations/interfaces/storagectl.py harbor --url "$HARBOR_ORIGIN" \
  --user-env HARBOR_ROBOT_USER --password-env HARBOR_ROBOT_PASSWORD \
  --body-file project.json POST /projects
```

Parameters and query strings follow the pinned upstream specification. Harbor
repository names containing slashes must be URL-encoded as required by the
upstream endpoint. API credentials do not automatically authenticate Docker.
The upstream Harbor CLI is `goharbor/harbor-cli` v0.0.28; `storagectl` provides
noninteractive JSON HTTP access independently of its local login/config prompts.

## Rook and Ceph

Rook's native management API is Kubernetes `ceph.rook.io/v1`; its schema comes
from the actual customer's API server, rather than an invented REST facade.
Use reviewed supplier GitOps and bounded cloud SSA for desired-state writes.
The CLI reads Rook resources and schema using the caller's Kubernetes RBAC.

```sh
python operations/interfaces/storagectl.py rook --context "$KUBE_CONTEXT" schema > rook-openapi.json
python operations/interfaces/storagectl.py rook --context "$KUBE_CONTEXT" get cephclusters.ceph.rook.io
python operations/interfaces/storagectl.py ceph-cli --context "$KUBE_CONTEXT" -- status --format json
```

Native Ceph CLI execution uses the already-installed `rook-ceph-tools` toolbox.
The native Rook plugin is also available upstream as `kubectl rook-ceph`.
Ceph Dashboard is enabled with HTTPS in this installation. Its own API owns
Ceph account/JWT authorization, with explicit versioned Accept headers.

```sh
python operations/interfaces/storagectl.py ceph --context "$KUBE_CONTEXT" schema > ceph-openapi.json
python operations/interfaces/storagectl.py ceph --url "$CEPH_DASHBOARD_ORIGIN" \
  --ca-file "$CEPH_TRUSTED_CA" --bearer-env CEPH_API_TOKEN GET /api/health/full
```

Schema discovery uses the authenticated toolbox Pod (`--toolbox-deployment` selects it). Native CephX
service discovery selects the Dashboard endpoint; its public certificate is
retrieved through the same native Ceph identity. TLS verifies that certificate
and additionally pins the exact peer leaf. No private key is exported. This
avoids relying on API-server-to-Pod Service proxy connectivity. The exported
Ceph schema removes installation-specific Swagger host metadata and normalizes
media schemas to OpenAPI 3. Direct HTTPS calls still verify the configured CA
and hostname. Native Pod execution is an operator capability (`pods/exec`),
not an end-user file-service permission.
Do not grant toolbox execution merely to allow ordinary volume/file consumers.

## Rclone file API and CLI

The private file-service endpoint publishes `/openapi.json`; the same version
is shipped at [api/rclone/openapi.json](../api/rclone/openapi.json). It documents
all 13 existing file operations, async job polling and single-use transfers.
It preserves the existing bearer authorization, path checks and audit trail.
Raw Rclone RC and storage provider credentials are not exposed to customers.

```sh
python operations/interfaces/storagectl.py rclone --context "$KUBE_CONTEXT" schema > rclone-openapi.json
python operations/interfaces/storagectl.py rclone --url "$PRIVATE_FILE_SERVICE_ORIGIN" \
  --allow-http --bearer-env CLOUD_DISK_INTERNAL_TOKEN \
  --body-file request.json POST /internal/call
python operations/interfaces/storagectl.py rclone-cli --context "$KUBE_CONTEXT" -- version
```

An approved private HTTP service may explicitly opt in with `--allow-http`.
Set STORAGE_RCLONE_NAMESPACE and STORAGE_RCLONE_DEPLOYMENT for an external deployment. Network access and
credentials must both be delegated to the infrastructure consumer. The client
does not open a public route, bypass RBAC or broaden network policy. An
authorized operator can instead use `--context` without `--url`: the request
executes inside the existing gateway Pod using its already-injected credential,
which never leaves that process. This operator transport requires `pods/exec`;
ordinary consumers should use their delegated private endpoint and credential. For a list
request, use `{"operation":"list","remote":"APPROVED_REMOTE","path":""}`.
For copying, poll `{"operation":"job","jobId":"RETURNED_ID"}` until success
or failure; acceptance is not completion. Mutations require the native caller's
authority. Sync additionally requires explicit `deleteDestination: true`.

`rclone-cli` invokes the version-matched binary in the existing Rclone container;
it does not export its configuration. This is separate from optional Rclone CSI.

## Automation behavior

HTTP output is the native JSON response; nonzero exit means local, TLS,
transport or HTTP failure. Empty 204 bodies are successful. Credentials are
never forwarded across redirects and error bodies are not echoed. HTTPS is
verified by default. Set finite `--timeout` values. API responses themselves
can contain customer data or one-time credentials: route them to an approved
consumer/credential system, not CI logs. No HA work is part of this interface.

The interface descriptor describes native service contracts; it is not an AI
Catalog registration, a new Catalog authority, or a credential grant.

For operators with an existing Kubernetes delegation, Ceph API calls may also
use `--context` plus an injected `--bearer-env` JWT. Service discovery and exact
public-certificate pinning occur inside the toolbox; the JWT travels on stdin,
not argv. Native Ceph API user/role checks still apply. The Dashboard
initialization password is not an automation identity. Harbor automation must
use the current scoped robot binding rather than the initialization password.

## RE8CH infrastructure automation

The installation's own private `strata-infrastructure` Harbor project has a
project-scoped native robot. Its non-secret binding is recorded in
[customers/re8ch/interfaces.json](../customers/re8ch/interfaces.json). The opaque
`github-environment://` reference names a GitHub Environment Secret, not a
platform tenant/Catalog credential. It is a JSON object containing `registry`,
`project`, `username`, `password`, `robotID` and `expiresAt`. Inject only the
scoped `HARBOR_INFRA_ROBOT` into approved infrastructure jobs. The separate
`HARBOR_ADMIN_RECOVERY` is a break-glass credential; never inject it into a
consumer job. OIDC remains the human login mode.

The robot grants repository push/pull/list and artifact read in this project.
It cannot administer system configuration or grant itself access elsewhere.
It expires after 90 days; replace it through native robot management and update
the write-only credential binding before the recorded expiry. Do not copy
plaintext credentials into Git, Issues, chat, logs or command arguments.

Run the existing **Storage interface smoke** workflow on `main`, or from the
signed archive with an already-injected scoped JSON credential:

```sh
gh workflow run storage-interface-smoke.yml --repo strata-silica/storage-gitops --ref main
python operations/interfaces/verify_harbor.py --credential-env HARBOR_INFRA_ROBOT --tag YOUR_UNIQUE_SMOKE_TAG
```

The probe exercises the same HTTP client as `storagectl`, pushes a tiny synthetic
OCI image, pulls its manifest by digest and checks config-blob bytes. It also
checks anonymous pull denial and denial of system configuration access. It
retains the small owned smoke artifact and publishes only credential-free
verification evidence. A successful API request alone does not prove OCI push,
pull, integrity or Kubernetes node download health.

## Interactive standard and advanced use

See [Storage API standard and advanced use](storage-api.md) for Scalar, complete native provider coverage, local console, Rclone workflows and supplier-owned customer reconcile.

## Harbor runtime administration

Install the operator client once. Start `storagectl console` for authenticated
loopback Scalar or use `storagectl harbor` directly. Both use the same runtime
implementation. Account and membership changes call Harbor directly. They do
not dispatch GitHub Actions, write Git or update Kubernetes desired state.

Inject STORAGE_HARBOR_URL (an HTTPS origin), STORAGE_HARBOR_USER and
STORAGE_HARBOR_PASSWORD into the trusted operator process through its managed
credential service. Never expose them to the browser or to a consumer.
The normal native provider bridge keeps its separate caller identity.
Run `storagectl harbor account login` to check RE8CH Harbor OIDC discovery
and obtain the login and password self-service links. It prints no session or
redirect parameters. Discovery cannot prove personal login or a password change.
Complete first sign-in at Harbor through Biziops. Local account creation and
deletion require database authentication.

For personal commands set `STORAGE_HARBOR_CALLER=personal` and
`STORAGE_HARBOR_URL=https://registry.re8ch.com`. Supply `HARBOR_PERSONAL_USER`
and the personal `HARBOR_CLI_SECRET` using a protected process environment.
Never pass the Biziops password. The client verifies the current non-admin
Harbor identity before project, member and robot operations. It cannot fall
back to operator credentials. Harbor enforces the caller's actual project
permissions. Verify access separately as the recipient after sharing.
Set `STORAGE_HARBOR_TRACE=1` for method, target, caller type and HTTP status
on stderr. These records omit credentials and response bodies.
A robot's repository listing does not prove artifact read, OCI push or pull.

The operator sets STORAGE_HARBOR_SINKS outside Git. Each alias maps to
`registry` (exact HTTPS origin), `project`, `plan` (pull, build-push, build-tools or account)
and `directory` (dedicated absolute, non-symlink, owner-only directory outside
any checkout). Account destinations use an empty project. Credential delivery
atomically writes a mode 0600 Docker config.json or account.json. A Docker
configuration contains reversible credential material. Use a private runtime
mount or a credential manager import directory and never archive it.
A pull sink used for verification also specifies the allowed `repository` and `signer`, the exact GitHub
Actions workflow certificate identity ending in @refs/heads/main.

    storagectl harbor project list
    storagectl harbor account list
    storagectl harbor member list --project example
    storagectl harbor robot list --project example --page 1
    storagectl harbor robot create --project example --name reader --plan pull --days 30 --sink runtime
    storagectl harbor access audit --project example --page 1

Use `storagectl harbor robot --help` for rotation, disabling, enabling and
deletion. Rotation changes the provider credential before local delivery.
After an ambiguous failure, inspect the provider and destination before any
retry. Creating a new robot never overwrites an existing delivery file.
A project push credential authorizes the project. Never hand it to a consumer
requiring one-workflow, one-repository or one-digest scope.

Run `storagectl harbor access verify --project PROJECT --repository REPOSITORY
--digest DIGEST --sink runtime` after publication. A private artifact must
return its exact manifest with the pull identity. The same identity must be
denied an upload initiation. Cosign verifies the configured signer and crane
downloads the Linux amd64 image into temporary storage. Results are stored
in HOT CHECK history. This check does not change the running workload or
establish CRI admission on another machine.

The corresponding POST operations live under `/v1/harbor/access/` in the
console OpenAPI document. No request accepts a raw credential, destination
path or administrative origin.

### Disabled robot cleanup

Use the operator CLI locally. Keep the reviewed JSON batch outside Git and
send it on stdin to `storagectl harbor robot cleanup`. Supply the HTTPS
`registry`, private `project`, exact robot description in `owner`, a nonempty
`protected` array of active binding IDs for this owner and a `disabled` array
of up to 100 distinct IDs. Exclude all referenced and suspended IDs and check
consumer inventory and audit retention before preparing each batch.

Preview only reads state. After review, repeat with the same bytes and
`--apply-sha256` followed by the preview checksum. Pause competing writers
during cleanup because the final read and delete are separate Harbor requests.
The command stops at drift or an ambiguous response. Re-preview after any
interruption. Missing IDs are counted separately from verified deletions.

### Direct Harbor API

Use a customer's HTTPS origin with its native Harbor identity. The exported
OpenAPI 2.0 JSON contains the API description and server address only.
Import it in an API client and configure the caller there. The bundled
operation catalog describes the pinned schema. The server version, project
membership and configured authentication mode determine availability.

    storagectl harbor openapi --url https://registry.example.org > harbor.json
    storagectl harbor operations repository
    storagectl harbor describe listProjects
    storagectl harbor call getHealth --url https://registry.example.org
    storagectl harbor call listProjects --url https://registry.example.org --query page=1 --user-env HARBOR_USER --password-env HARBOR_PASSWORD
    storagectl harbor call getRepository --url https://registry.example.org --param project_name=demo --param repository_name=team/app --user-env HARBOR_USER --password-env HARBOR_PASSWORD

Supply raw path values. Use repeated --query for distinct query keys,
--header-env for native headers, and --body-file - for JSON from stdin.
Named writes require --confirm. Create and rotate robots with the private
delivery commands above. Treat authenticated responses as private. Registry
manifest and layer transfers use the OCI client and its own login.

The opt-in Harbor `build-tools` plan extends `build-push` with SBOM creation
and reading, tag creation, listing and deletion, and project log listing.
Use a separate matching sink. This grants tag removal and log visibility
across the selected project. It grants no artifact deletion or global audit
access. Existing robots retain their current grants.
