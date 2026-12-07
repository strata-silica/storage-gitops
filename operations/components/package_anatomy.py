#!/usr/bin/env python3
"""Package the existing Anatomy framework with a customer-owned storage profile.

The framework remains upstream. Packaging requires an exact source revision and
does not contact RE8CH, copy credentials or install anything in a cluster.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile

import yaml


SNAPSHOT = '''apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotClass
metadata:
  name: {{ .Values.canary.volumeSnapshotClassName }}
driver: {{ .Values.snapshotBackend.driver }}
deletionPolicy: {{ .Values.snapshotBackend.deletionPolicy }}
parameters:
  clusterID: {{ .Values.snapshotBackend.clusterID }}
  csi.storage.k8s.io/snapshotter-secret-name: {{ .Values.snapshotBackend.secretName }}
  csi.storage.k8s.io/snapshotter-secret-namespace: {{ .Values.snapshotBackend.namespace }}
'''


def package(source, revision, output):
    source = Path(source).resolve()
    actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    chart_path = 'clusters/re8ch/charts/runtime-anatomy'
    if actual != revision:
        raise ValueError('upstream revision mismatch')
    dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--', chart_path], text=True)
    if dirty:
        raise ValueError('upstream chart has uncommitted changes')
    members = subprocess.check_output(['git', '-C', str(source), 'ls-tree', '-r', '--name-only', revision, chart_path], text=True).splitlines()
    files = {}
    for member in members:
        relative = Path(member).relative_to(chart_path).as_posix()
        files[relative] = subprocess.check_output(['git', '-C', str(source), 'show', revision+':'+member])
    # The storage adapter owns this portability patch, not the generic framework.
    files['templates/snapshot-class.yaml'] = SNAPSHOT.encode()
    controller = files['files/controller.py'].decode()
    if controller.count('"durability": "Replicated"') != 1:
        raise ValueError('upstream durability contract changed; review portability patch')
    controller = controller.replace('"durability": "Replicated"',
                                    '"durability": os.getenv("BACKEND_DURABILITY", "Unknown")')
    controller = controller.replace(', "storage.re8ch.com/replicated-approved": "true"', '')
    files['files/controller.py'] = controller.encode()
    template = files['templates/controller.yaml'].decode()
    anchor = '            - name: VOLUME_SNAPSHOT_CLASS\n'
    if template.count(anchor) != 1:
        raise ValueError('upstream controller environment changed')
    template = template.replace(anchor, '            - name: BACKEND_DURABILITY\n'
                                '              value: {{ .Values.snapshotBackend.durability | default "Unknown" | quote }}\n'+anchor)
    files['templates/controller.yaml'] = template.encode()
    values = yaml.safe_load(files['values.yaml'])
    values.update(scope={'name': 'customer-runtime', 'lifecycle': 'Canary',
                         'manifestStore': {'type': 'KubernetesStatus', 'immutableByDigest': True}},
                  storage={'backends': []}, stateClasses=[],
                  images={'policy': {'requireDigest': True}, 'catalog': []},
                  integrations={'kubernetes': {'enabled': True}},
                  observer={'enabled': False}, canary={'enabled': False,
                    'namespace': 'runtime-anatomy-canary', 'size': '64Mi',
                    'storageClassName': '', 'volumeSnapshotClassName': 'anatomy-snapshot'},
                  snapshotBackend={'driver': '', 'clusterID': '', 'namespace': '',
                    'secretName': '', 'deletionPolicy': 'Retain', 'durability': 'Unknown'})
    files['values.yaml'] = yaml.safe_dump(values, sort_keys=False).encode()
    metadata = yaml.safe_load(files['Chart.yaml'])
    metadata['name'] = 'runtime-anatomy-storage'
    metadata['version'] = '0.2.0-standalone.1'
    metadata['annotations'] = {'storage.gitops.pillars.dev/upstream-revision': revision}
    files['Chart.yaml'] = yaml.safe_dump(metadata, sort_keys=False).encode()
    witness = {'repository': 're8ch/service-backend', 'sourceRevision': revision,
               'runtimeDependency': 'Kubernetes API only; service-backend is not deployed',
               'patch': 'customer snapshot backend and neutral defaults',
               'packagedFiles': {p: hashlib.sha256(b).hexdigest() for p, b in sorted(files.items())}}
    files['standalone-provenance.json'] = json.dumps(witness, sort_keys=True, indent=2).encode()
    import gzip
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('wb') as stream, gzip.GzipFile(fileobj=stream, mode='wb', mtime=0, filename='') as gz, tarfile.open(fileobj=gz, mode='w') as archive:
        for name, body in sorted(files.items()):
            entry = tarfile.TarInfo('runtime-anatomy-storage/'+name)
            entry.size = len(body)
            entry.mode = 0o644
            archive.addfile(entry, io.BytesIO(body))
    return {'chartDigest': 'sha256:'+hashlib.sha256(output.read_bytes()).hexdigest(),
            'sourceRevision': revision}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    print(json.dumps(package(a.source, a.revision, a.output)))
