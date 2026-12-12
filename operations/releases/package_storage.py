#!/usr/bin/env python3
"""Create a deterministic product archive from committed, allowlisted files."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

MANIFEST = 'operations/releases/standalone-files.json'


def package(source, revision, output):
    source, output = Path(source).resolve(), Path(output)
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('an exact source commit is required')

    def committed(path):
        return subprocess.check_output(['git', '-C', str(source), 'show', revision + ':' + path])

    manifest = committed(MANIFEST)
    paths = json.loads(manifest)
    if (not isinstance(paths, list) or not paths
            or any(not isinstance(p, str) or p.startswith('/') or '..' in p.split('/') for p in paths)
            or len(set(paths)) != len(paths) or MANIFEST in paths):
        raise ValueError('invalid product file allowlist')
    files = {path: committed(path) for path in paths}
    files[MANIFEST] = manifest
    files['product-source.json'] = (json.dumps({
        'repository': 'https://github.com/strata-silica/storage-gitops',
        'revision': revision,
        'files': {path: 'sha256:' + hashlib.sha256(data).hexdigest()
                  for path, data in sorted(files.items())},
    }, sort_keys=True, indent=2) + '\n').encode()
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode='wb', filename='', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.PAX_FORMAT) as tar:
            for path, data in sorted(files.items()):
                item = tarfile.TarInfo('strata-storage/' + path)
                item.size, item.mode, item.mtime = len(data), 0o644, 0
                tar.addfile(item, io.BytesIO(data))
    payload = archive.getvalue()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(payload)
    return {'revision': revision, 'digest': 'sha256:' + hashlib.sha256(payload).hexdigest(),
            'files': len(files)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--revision', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(package(args.source, args.revision, args.output), sort_keys=True))


if __name__ == '__main__':
    main()
