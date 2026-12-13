#!/usr/bin/env bash
# Only the disposable GitHub hosted runner may create this runtime.
set -euo pipefail
[[ "$RUNNER_ENVIRONMENT" == github-hosted && "$GITHUB_REF" == refs/heads/main ]]
export PYTHONPATH="$PWD/operations/interfaces"
d=$(mktemp -d "$RUNNER_TEMP/cold.XXXXXX")
sock="$d/cri.sock"
daemon=
cleanup() {
  if [[ -n "$daemon" ]]; then sudo kill "$daemon" || true; fi
  docker rm -f outage-registry >/dev/null 2>&1 || true
}
trap cleanup EXIT
registry=$(python -c 'from image_gate import resolve;print(resolve("goharbor/registry-photon:v2.15.1"))')
file=$(python -c 'from image_gate import resolve;print(resolve("docker.io/rclone/rclone:1.75.1"))')
cat > "$d/config.yml" <<'CFG'
version: 0.1
storage:
  filesystem:
    rootdirectory: /tmp/registry
http:
  addr: :5000
CFG
docker run -d --name outage-registry -p 127.0.0.1:15000:5000 -v "$d/config.yml:/etc/registry/config.yml:ro" --entrypoint /usr/bin/registry_DO_NOT_USE_GC "$registry" serve /etc/registry/config.yml
curl -fsS --retry 12 --retry-connrefused http://127.0.0.1:15000/v2/
docker stop outage-registry
if curl -fsS --max-time 5 http://127.0.0.1:15000/v2/ 2>/dev/null; then exit 1; fi
echo 'Harbor registry confirmed offline'
node=kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed
cid=$(docker create "$node")
docker cp "$cid:/usr/local/bin/crictl" "$d/crictl" || docker cp "$cid:/usr/bin/crictl" "$d/crictl"
docker rm "$cid"
# Separate daemon, socket, snapshotter state and content directory for every job.
umask 077
cat > "$d/containerd.toml" <<CFG
version = 2
root = "$d/root"
state = "$d/state"
[grpc]
  address = "$sock"
[plugins."io.containerd.grpc.v1.cri".registry.configs."ghcr.io".auth]
  username = "$GITHUB_ACTOR"
  password = "$GH_TOKEN"
CFG
unset GH_TOKEN
sudo bash -c 'echo $$ > "$1/pid"; exec containerd --config "$1/containerd.toml"' _ "$d" >"$d/log" 2>&1 &
for _ in {1..30}; do [[ -S "$sock" ]] && break; sleep 1; done
daemon=$(cat "$d/pid")
runtime_ctr() { sudo ctr --address "$sock" -n k8s.io "$@"; }
runtime_ctr content ls -q >"$d/before"
test ! -s "$d/before"
echo 'Empty CRI content store verified'
sudo "$d/crictl" --runtime-endpoint "unix://$sock" --timeout 30s version | grep -i containerd
cat > "$d/pull.py" <<'PY'
from image_gate import *
import concurrent.futures
import os
socket=os.environ["SOCKET"]
cli=["sudo",os.path.join(os.path.dirname(socket),"crictl"),"--runtime-endpoint","unix://"+socket,"--timeout","600s"]
refs=[ORIGIN+"@"+d for d in sorted(set(inventory().values()))]
with concurrent.futures.ThreadPoolExecutor(3) as workers:
    results=list(workers.map(lambda ref:probe(ref,cli),refs))
report=dict(phase=os.environ["PHASE"],empty=True,registryOffline=True,images=dict(zip(refs,results)))
Path("cold.json").write_text(json.dumps(report,indent=2))
print(json.dumps(report))
if set(results)!={"passed"}:sys.exit(1)
PY
SOCKET="$sock" python "$d/pull.py"
python operations/images/check_adapter.py "$d"
runtime_ctr run -d --net-host --mount "type=bind,src=$d/config.yml,dst=/etc/registry/config.yml,options=rbind:ro" "$registry" registry-test /usr/bin/registry_DO_NOT_USE_GC serve /etc/registry/config.yml
curl -fsS --retry 12 --retry-connrefused http://127.0.0.1:5000/v2/
docker tag "$registry" 127.0.0.1:5000/check/registry:test
docker push 127.0.0.1:5000/check/registry:test >/dev/null
curl -fsS -H 'Accept: application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.manifest.v1+json' http://127.0.0.1:5000/v2/check/registry/manifests/test | jq -e '.schemaVersion == 2 and (.layers|length > 0)' >/dev/null
runtime_ctr tasks kill registry-test
mkdir -p "$d/data"
mount="type=bind,src=$d/data,dst=/data,options=rbind:rw"
if [[ "$PHASE" == bootstrap ]]; then
  head -c 65536 /dev/urandom > "$d/data/input"
  runtime_ctr run --rm --mount "$mount" "$file" write /usr/local/bin/rclone copyto /data/input /data/saved
  cmp "$d/data/input" "$d/data/saved"
  cp "$d/data/saved" saved
  sha256sum saved > saved.sha256
else
  sha256sum -c saved.sha256
  cp saved "$d/data/saved"
  runtime_ctr run --rm --mount "$mount" "$file" restore /usr/local/bin/rclone copyto /data/saved /data/restored
  cmp saved "$d/data/restored"
fi
runtime_ctr run -d --net-host --mount "$mount" "$file" current /usr/local/bin/rclone serve http /data --addr 127.0.0.1:18080
check() {
  curl --retry 6 --retry-connrefused -fsS http://127.0.0.1:18080/saved -o "$d/result"
  cmp saved "$d/result"
}
check
old=$(runtime_ctr tasks ls | awk '$1=="current"{print $2}')
test -n "$old"
SOCKET="$sock" python - <<'PY'
from image_gate import *
import os
sock=os.environ["SOCKET"]
result=probe(ORIGIN+"@sha256:"+"0"*64,["sudo",os.path.dirname(sock)+"/crictl","--runtime-endpoint","unix://"+sock])
print("negative pull:",result)
if result!="not_found":sys.exit(1)
PY
check
test "$(runtime_ctr tasks ls | awk '$1=="current"{print $2}')" = "$old"
runtime_ctr tasks kill current
jq '.adapterVerified=true | .registryRoundtrip=true | .fileRoundtrip=true | .rejectedCandidate="not_found" | .servingPidUnchanged=true' cold.json > checked.json
mv checked.json cold.json
echo 'Readback, failed candidate rejection and unchanged serving PID verified'
