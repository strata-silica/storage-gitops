#!/usr/bin/env python3
"""Install the signed storage interface bundle under an explicit prefix."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil


def install(source, prefix, scalar_bundle=None):
    source, prefix = Path(source).resolve(), Path(prefix).resolve()
    library = prefix / 'lib/strata-storage'
    binary = prefix / 'bin/storagectl'
    client = library / 'operations/interfaces/storagectl.py'
    if binary.is_symlink() and binary.resolve() != client.resolve():
        raise ValueError('refusing to replace an unrelated executable link')
    if binary.exists() and not binary.is_symlink():
        raise ValueError('refusing to replace an unrelated executable')
    bundle=Path(scalar_bundle) if scalar_bundle else source.parent/'scalar.js'
    bundle_data=None
    if bundle.exists():
        bundle_data=bundle.read_bytes()
        lock=json.loads((source/'api/scalar.lock.json').read_text())
        if hashlib.sha256(bundle_data).hexdigest()!=lock['sha256']:
            raise ValueError('Scalar bundle differs from reviewed lock')
    (library / 'operations/interfaces').mkdir(parents=True, exist_ok=True)
    shutil.copytree(source / 'api', library / 'api', dirs_exist_ok=True)
    shutil.copytree(source/'operations/interfaces',library/'operations/interfaces',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__'))
    for item in ("scripts/storage_inventory.py", "scripts/storage_migration.py",
                 "schemas/storage-migration.schema.json"):
        (library/item).parent.mkdir(exist_ok=True)
        shutil.copyfile(source/item, library/item)
    images = library / 'operations/images'
    images.mkdir(exist_ok=True)
    shutil.copyfile(source/'operations/images/lock.json', images/'lock.json')
    if bundle_data:
        (library/'assets').mkdir(exist_ok=True)
        (library/'assets/scalar.js').write_bytes(bundle_data)
    client = library / 'operations/interfaces/storagectl.py'
    client.chmod(0o755)
    binary.parent.mkdir(parents=True, exist_ok=True)
    if binary.is_symlink():
        binary.unlink()
    binary.symlink_to(os.path.relpath(client, binary.parent))
    return binary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', required=True, type=Path)
    parser.add_argument('--scalar-bundle',type=Path)
    args = parser.parse_args()
    print(install(Path(__file__).resolve().parents[2], args.prefix,args.scalar_bundle))
