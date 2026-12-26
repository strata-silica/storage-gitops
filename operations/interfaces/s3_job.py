"""Render one sandboxed Job for a pre-bound service account. Does not apply it."""

import json

from s3_reader import provider_name, wif_audience

IMAGE = "docker.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f"
BOOT = """
import hashlib, pathlib, urllib.request
url = "https://rolesanywhere.amazonaws.com/releases/1.8.7/X86_64/Linux/Amzn2023/aws_signing_helper"
with urllib.request.urlopen(url,timeout=60) as response:
    binary = response.read(64000000)
if hashlib.sha256(binary).hexdigest() != "f11193c03ec71aec6f0f7523b734ba8d439f7c85dc09fa77011ea5e67ae33061":
    raise SystemExit("unexpected signing helper")
p = pathlib.Path("/tmp/helper")
p.write_bytes(binary)
p.chmod(0o500)
"""


def job(binding, phase, code, identity):
    name = provider_name(binding, phase)
    identities = []
    if phase != "tenant-revoked":
        volume = (
            wif_volume(binding)
            if name == "gcs"
            else secret_volume("identity", identity)
        )
        identities.append(volume)
    return sandbox(
        binding,
        phase,
        code,
        f"strata-{name}-reader",
        "/code/s3_reader.py",
        identities,
        sdk=bool(identities) and name != "gcs",
        signing_helper=name == "s3",
    )


def secret_volume(name, identity):
    if not identity:
        raise ValueError("missing credential reference")
    return dict(name=name, secret=dict(secretName=identity, defaultMode=0o440))


def wif_volume(binding):
    token = dict(
        audience="https:" + wif_audience(binding),
        path="token",
        expirationSeconds=600,
    )
    return dict(
        name="identity",
        projected=dict(defaultMode=0o440, sources=[dict(serviceAccountToken=token)]),
    )


def sandbox(
    binding, phase, code, label, script, identities, *, sdk, signing_helper=False
):
    labels = {
        "app.kubernetes.io/name": label,
        "tenancy.re8ch.com/tenant": binding["tenant"],
    }
    mounts = [
        dict(name="code", mountPath="/code", readOnly=True),
        dict(name="scratch", mountPath="/tmp"),
    ]
    volumes = [
        dict(name="code", configMap=dict(name=code)),
        dict(name="scratch", emptyDir=dict(sizeLimit="256Mi")),
    ]
    init = []
    security = dict(
        allowPrivilegeEscalation=False,
        readOnlyRootFilesystem=True,
        capabilities=dict(drop=["ALL"]),
    )
    resources = dict(
        requests=dict(cpu="50m", memory="96Mi"), limits=dict(cpu="500m", memory="384Mi")
    )
    for volume in identities:
        volumes.append(volume)
        name = volume["name"]
        mounts.append(dict(name=name, mountPath="/" + name, readOnly=True))
    if sdk:
        install = "python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: -r /code/s3-reader.lock --target /tmp/sdk"
        if signing_helper:
            install += " && python - <<'PYTHON'\n" + BOOT + "\nPYTHON"
        init = [
            dict(
                name="dependencies",
                image=IMAGE,
                resources=resources,
                securityContext=security,
                volumeMounts=mounts[:2],
                command=["sh", "-ec"],
                args=[install],
            )
        ]
    app = dict(
        name="consumer",
        image=IMAGE,
        resources=resources,
        securityContext=security,
        command=["python", "-Bu", script],
        volumeMounts=mounts,
        env=[
            dict(name="BINDING", value=json.dumps(binding)),
            dict(name="PHASE", value=phase),
            dict(name="PYTHONPATH", value="/tmp/sdk"),
            dict(name="HOME", value="/tmp"),
        ],
    )
    pod = dict(
        serviceAccountName=binding["account"],
        automountServiceAccountToken=True,
        restartPolicy="Never",
        nodeSelector={"kubernetes.io/arch": "amd64"},
        securityContext=dict(
            runAsNonRoot=True,
            runAsUser=10001,
            runAsGroup=10001,
            fsGroup=10001,
            seccompProfile=dict(type="RuntimeDefault"),
        ),
        containers=[app],
        initContainers=init,
        volumes=volumes,
    )
    return dict(
        apiVersion="batch/v1",
        kind="Job",
        metadata=dict(
            name=binding["name"] + "-" + phase,
            namespace=binding["namespace"],
            labels=labels,
        ),
        spec=dict(
            backoffLimit=0,
            activeDeadlineSeconds=420,
            ttlSecondsAfterFinished=1800,
            template=dict(metadata=dict(labels=labels), spec=pod),
        ),
    )
