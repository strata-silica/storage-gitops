# Standalone storage delivery

`operations/releases/storage.py` delivers a reviewed Helm storage chart using a
customer's Kubernetes identity, OCI registry and signing key. It does not call
service-backend, the RE8CH catalog or platform APIs. The existing RE8CH workflows
remain an integration using the same bounded SSA executor; their authorization,
field managers, signed contracts and accepted state are unchanged.

The portable entrypoint is opt-in. It does not adopt an existing RE8CH release or
transfer its writer authority. Product and integration must never write the same
objects concurrently.

## Supplier artifact custody

GitOps installer packages, locked Charts and signed release bundles are published
to `ghcr.io/strata-silica`. Building, signing and publishing never requires a
customer cluster, registry, tenant or service-backend. Customer Harbor is a
storage service delivered by this product and must not be its bootstrap or
recovery dependency. Customer delivery still uses its explicit cluster binding.

## Independent product package

RE8CH is one customer integration. Product installation does not require a
platform tenant, an organization context, the RE8CH Catalog or service-backend.
Customer cluster access is an explicit kube context and Kubernetes RBAC; storage
service accounts and file/registry permissions remain product-level concerns.

Build the product package from an exact reviewed source commit:

```sh
python operations/releases/package_storage.py \
  --revision EXACT_40_CHARACTER_SOURCE_COMMIT --output strata-storage.tar.gz
```

The deterministic archive contains an explicit allowlist of delivery code,
schemas, the opt-in functional probe, dependency pins and this runbook. It excludes customer profiles,
contracts, cluster values and GitHub workflows. `product-source.json` records the
source revision and SHA-256 of each packaged file. Extract it and run the commands
below from its `strata-storage` directory. Verify the archive digest against the
trusted release evidence before use; the embedded manifest is provenance, not
an independent signature or authorization grant.

Portable execution never imports RE8CH replay or Ceph identity profiles and
never authorizes a legacy accepted-contract migration. Existing RE8CH delivery
continues using its reviewed customer policy and single writer. Moving existing
resources to the portable path requires a separate exact-state handoff; an
independent package alone does not complete customer adoption or prove health.

## Runtime and identity

Use Linux, Python 3.11+, Helm, ORAS 1.3+ and OpenSSL. Install the Python libraries
from `requirements-standalone.txt` in a virtual environment. Keep this repository's
`operations/releases` and `schemas` directories together. No backend service or
database deployment is required.

The node runtime must permit processes to signal their peers within a container.
Ubuntu 26.04 hosts with stacked AppArmor labels can hit
[containerd #14485](https://github.com/containerd/containerd/issues/14485), causing
PostgreSQL checkpoint/authentication failures and Go signal denials. Use a runtime
or policy carrying the [exact stacked-peer fix](https://github.com/containerd/containerd/pull/14487)
while retaining enforcement. Host runtime repair belongs to customer environment
bootstrap, outside the storage executor's resource authority.

Use an existing customer kube context, including its normal exec credential
plugin if applicable. The API URL and kube-system namespace UID are checked
against the reviewed installation before delivery. Credentials stay in the
customer's environment; neither kubeconfig nor private keys enter a bundle.

The customer bootstraps the target namespace, registry and installation identity.
The installer needs the chart's resource permissions plus get/create/patch on its
namespace's state ConfigMap and Lease. Runtime provisioner permissions are
separately defined by the chart. A local storage controller can require broad
node and volume permissions; an unprivileged application identity is insufficient
to install it.

## Prepare, review, build and publish

Download a pinned chart archive from its upstream source and inspect its values.
The repository example `examples/standalone/local-path-values.yaml` (not part of
the product package) is an explicit single-node profile;
replace its node and path with reviewed customer settings. It defaults to Retain
and never changes the cluster's default StorageClass.

The following commands assume `chart.tgz`, reviewed `values.yaml`, a trusted
`customer-public.pem`, a local `customer-signing.pem`, an existing `customer`
context, namespace `storage-system`, and an authenticated customer OCI registry.
Signing-key files are not product inputs committed to Git.

```sh
python operations/releases/storage.py init \
  --chart chart.tgz --values values.yaml \
  --release customer-storage --namespace storage-system \
  --cluster customer-production --context customer \
  --public-key customer-public.pem \
  --artifact-repository oci://registry.customer.example/storage/customer-storage \
  --output installation.json

# Review installation.json: exact target, resource/name allowlists, inventory,
# stable field manager, values/chart hashes, repository and trusted public key.
python operations/releases/storage.py build \
  --installation installation.json --chart chart.tgz --output bundle

python operations/releases/storage.py publish \
  --installation installation.json --directory /absolute/path/to/bundle \
  --signing-key /absolute/path/to/customer-signing.pem --tag reviewed-v1
```

`init` proposes intent without cluster writes and refuses to overwrite an existing
installation. Chart objects must declare exact namespaces; images must use
immutable digests. Values stay under the installation directory and are
digest-checked at build time. Secret objects are forbidden in signed bundles;
keep credentials out of values and ConfigMaps too.

Publishing signs the immutable archive with the customer key and pushes it with
ORAS. Record the returned OCI manifest digest. Tags are publishing conveniences,
not deployment authority. The default transport is HTTPS; `--plain-http` is an
explicit opt-in for a loopback-only laboratory registry.

## Plan, apply and observe

```sh
python operations/releases/storage.py plan \
  --installation installation.json --context customer \
  --reference oci://registry.customer.example/storage/customer-storage@sha256:EXACT_MANIFEST_DIGEST \
  --public-key customer-public.pem --output plan.json

# Review plan.json's desired objects and server-side admission result.
# Use the exact planDigest returned above. Plans expire after twenty minutes.
python operations/releases/storage.py apply \
  --installation installation.json --context customer \
  --reference oci://registry.customer.example/storage/customer-storage@sha256:EXACT_MANIFEST_DIGEST \
  --public-key customer-public.pem --plan plan.json \
  --approve sha256:EXACT_PLAN_DIGEST --output receipt.json

python operations/releases/storage.py observe \
  --installation installation.json --context customer \
  --reference oci://registry.customer.example/storage/customer-storage@sha256:EXACT_MANIFEST_DIGEST \
  --public-key customer-public.pem --output observation.json

python operations/releases/storage.py status \
  --installation installation.json --context customer --output status.json
```

`plan` performs reads and server-side dry-runs only. `apply` rechecks the signed
archive, exact approval, expiry, cluster identity, namespace, artifact repository
and accepted-state version before obtaining the per-release Lease. It uses SSA
without force-conflicts. A changed accepted record or replaced ConfigMap requires
a fresh plan. Object UID/resourceVersion/generation and operation ID are retained
in the receipt and namespace ConfigMap, readable by a new CLI process with
`status`. Raw K8s errors and credentials are not printed by the public entrypoint.

Apply completion is not a health claim. `observe` checks the declared runtime
readiness independently and returns live resource identities; it explicitly says
that functional probes have not run. Internal accepted-state/result formats and
audit annotations retain their compatible delivery.re8ch.com names. They are wire
formats, not a network or backend dependency.

Repeat delivery by planning the same immutable artifact again. Do not rebuild or
republish it. Updates use revised values and an intentionally reviewed new
installation/bundle, with the previous accepted digest bound by the new plan.

Storage pruning, force takeovers and automatic rollback are disabled. An
interrupted or failed writer retains its Lease. Before an operator clears that
Lease, fence the old process, inspect its exact plan, signed artifact, live
inventory and durable receipt, then use a UID/resourceVersion-bound recovery.
There is deliberately no timeout-based lock stealing.

## Real local-volume acceptance

`storage_probe.py` is an opt-in scratch test for a Delete local-path profile. Run
it on the actual storage node, using a pinned POSIX image:

```sh
python operations/releases/storage_probe.py \
  --context customer --storage-class storage-local-test \
  --image docker.io/library/busybox@sha256:9db7b59979c38555a39def84a31fb98b5296952f9e3afd4f6f11f05b07adfab0 \
  --local-lab-root /explicit/scratch/storage/root --output functional-probe.json
```

The probe creates unique namespaces, a quota, a small PVC and a marker workload.
It writes a random marker and syncs it, scales to zero and confirms no old Pod
remains, then creates a VERIFY_ONLY Pod without the original marker input. It
verifies the original SHA and new Pod UID before testing reclamation. Delete must
remove the PVC/PV and helper-managed directory; Retain must leave a Released PV
and the original data. After proving Retain, the probe explicitly removes only
its own scratch data, PV and fixture StorageClass. Namespaces are deleted.
Failures retain scratch resources for diagnosis and are reported as failures.

The local-path profile is same-node storage. Requested PVC capacity and API quota
are not physical disk limits. The upstream chart sets allowVolumeExpansion=true;
the probe separately reports whether a size request actually changes PVC capacity
within its observation window. That declaration alone is not expansion evidence.
Snapshots, backup and failover are not established by this probe. File removal is
not secure erasure. Ceph/RBD/CephFS, cross-node
remount, node failure and data recovery need separate profiles, hardware and
functional acceptance; CSI readiness alone does not establish them.

Runtime experiments and results belong in the product Issue/Project, not this
runbook. The initial independence experiment is tracked by storage-gitops #76.

## Optional RE8CH workload attachment reader

Run the installed command as a dedicated unprivileged service behind private
network policy. For direct HTTPS, invoke `storagectl workload-inputs serve
--host 0.0.0.0 --port 9271 --root /attachments --tls-cert /tls/tls.crt
--tls-key /tls/tls.key`. With a colocated TLS proxy, omit host and certificate
options to listen on loopback. Keep request headers and bodies out of logs.
Allow outbound HTTPS to `auth.re8ch.com` for workload decisions.

Mount an existing object attachment read-only at
`/attachments/<tenant>/<32 lowercase hex digits from the provider binding>`.
Use a dedicated listable directory with one regular file per immutable version.
Each directory lookup checks up to 1024 entries and requires an exact case match. Keep the
mount tree controlled by the installer and keep CSI credentials with the driver.
The reader never creates or deletes objects. Revoke grants before detaching.

POST the exact JSON scope for `/auth/v1/workload-input-decision` to
`/v1/workload-inputs/read` with the projected service account bearer and
Content-Type application/json. The reader accepts only file and config grants.
Supply a relative target, the source binding, an immutable version, a lowercase
SHA-256 hex digest and a byte count between 1 and 1048576. Build grants also
bind the Git URL and Dockerfile. Both phases bind the tenant, workload, revision
and template digest. The reader checks authority before and after reading and
returns only the verified bytes as application/octet-stream. Recheck the digest
at the consumer. Supply secrets separately through the runtime secret binding.

The signed installer contains an opt-in Helm chart in
`operations/interfaces/workload_reader`. Package this directory with Helm and
use the existing reviewed storage delivery process. The default render is empty.
Set `enabled` to true, `tlsSecret` to an existing certificate for the internal
Service DNS name, `bindings` to records with tenant, bindingID and claimName,
and `consumers` to namespace and name pairs for authorized pods. Each claim
must be dedicated to one binding and readable by UID 65532. The chart creates
a ClusterIP named `<release>-reader` with port 443, ingress NetworkPolicy,
immutable program ConfigMap and non-root Deployment. It does not create or
modify PVCs or TLS material. Renew the certificate with a reviewed restart.
Verify CNI enforcement, consumer trust and real authorization before promotion.

The optional chart pins the Python image separately from the storage
appliance recovery inventory. Before enabling this integration verify the
pinned public manifest and pull from the intended node class.
