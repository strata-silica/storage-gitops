# Runtime images and deployment admission

The supplier [inventory](../operations/images/lock.json) covers approved workloads, bootstrap jobs, init containers, the Rook CSI image set, Rclone CSI sidecars and recovery tools. Strata-silica owns download availability and diagnosis. Source, release files, installer, runtime images and verification material must be public without a GitHub login. If a file cannot be published, record the specific content, reason and remediation in the release issue and block promotion. Keep customer data, private configuration and credentials out of product builds.

Run `python3 operations/images/public_client.py --version v1.4.0` with Python 3.12, curl, Flux and crane on Linux amd64 to exercise a temporary install and upgrade. The check compares source and release files, checks the OCI installer against the release, downloads all pinned images and only switches the temporary CLI on success. Use GitHub Releases for older installers through v1.3.0 because their OCI archives omitted the package. Daily checks test the latest release. Promotion and customer dispatch require both clean installation and recovery.

1. Storage runtime images verifies upstream manifests and signs the locked inventory with GitHub attestations. This proves the exact publisher references selected by Storage. It does not assert publisher signatures. No third-party copies are pushed.
2. Run Isolated storage cold recovery. A disposable Harbor registry is stopped before each new containerd content store starts. The two jobs transfer only a random file and checksum. They test CRI pulls, the registry API, Rclone recovery and continuity after an invalid digest. This does not reconstruct a full Ceph cluster or the Harbor control plane.
3. Check direct access to Docker Hub, Quay, GHCR and registry.k8s.io independently of hosted Harbor. No customer credentials are needed for public images.
4. Install the verified CLI on each eligible node. Run `storagectl images serve --target ALIAS --k3s` behind the customer's authenticated TLS gateway. Omit --k3s for a configured crictl. The service binds loopback port 9270. The customer supplies STORAGE_PROBE_AUTH from protected configuration. Only POST /v1/storage/images/pull accepts a challenge for the installed lock, fixed alias and pinned origin. No caller-supplied image, shell or socket is supported.
5. Bind STORAGE_PROBE_TARGETS as a non-public Environment variable mapping all eligible aliases to dedicated HTTPS origins, and STORAGE_PROBE_AUTH as a matching Environment secret. Keep these bindings per customer in release-reconciler-data-storage, release-executor-ceph-infra and release-executor-data-storage. Reachability, trust and node coverage are customer prerequisites. Missing or incomplete evidence blocks delivery before writer acquisition. Updating the customer CLI lock precedes promotion.
6. The existing Ceph promotion flow must sign newly rendered chart bundles. A new package does not alter previously accepted bundles. Review any externally managed workload separately before migration.

Use `storagectl images list --group core` for Harbor, Rook, Ceph, CSI, Rclone and the BusyBox init helper. `--group extensions` lists CSI Addons and Rclone CSI with its own registrar and liveness probe. Shared dependencies stay in core. Default verification covers both groups. Normal operation can use `--phase normal --mirror cache.example.org` with paths prefixed by the upstream host. Bootstrap and recovery contact publishers directly.

Preflight evidence contains a revision, lock hash, hashed target labels and per-digest results. A live pull can use local layers. Only the separate empty-store jobs test cold transfer. A successful pull proves availability on the observed node at that instant. No historical check grants deployment.

Rclone consumers may set STORAGE_RCLONE_NAMESPACE and STORAGE_RCLONE_DEPLOYMENT (defaults storage-rclone and rclone) or configure an external API endpoint. Storage does not deploy the consuming application.

## Initialize RE8CH probe bindings

Use a clean checkout of the supplier's reviewed main branch. Supply the complete
customer-approved HTTPS origin map in `STORAGE_PROBE_TARGETS` and the matching
adapter credential in `STORAGE_PROBE_AUTH` through a protected process environment.
Do not paste either value into a command or issue. Check the aliases against
the eligible customer node inventory before running the probe.

Run `python3 operations/interfaces/bind_customer_probes.py` to exercise real CRI
pulls on all supplied adapters. Add `--apply` only for initial provisioning.
It repeats the checks, checks for existing bindings, then initializes both
executor environments before admission. GitHub writes are separate operations.
If interrupted, inspect binding names and repair partial provisioning through
the customer credential process. The command does not rotate existing secrets.
Run the independent Customer runtime pull gate before dispatching reconciliation.
