#!/usr/bin/env python3
"""Install the signed storage interface bundle under an explicit prefix."""
import argparse
import os
from pathlib import Path
import shutil


def install(source, prefix):
    source, prefix = Path(source).resolve(), Path(prefix).resolve()
    library = prefix / 'lib/strata-storage'
    binary = prefix / 'bin/storagectl'
    client = library / 'operations/interfaces/storagectl.py'
    if binary.is_symlink() and binary.resolve() != client.resolve():
        raise ValueError('refusing to replace an unrelated executable link')
    if binary.exists() and not binary.is_symlink():
        raise ValueError('refusing to replace an unrelated executable')
    (library / 'operations/interfaces').mkdir(parents=True, exist_ok=True)
    shutil.copytree(source / 'api', library / 'api', dirs_exist_ok=True)
    client = library / 'operations/interfaces/storagectl.py'
    shutil.copyfile(source / 'operations/interfaces/storagectl.py', client)
    client.chmod(0o755)
    binary.parent.mkdir(parents=True, exist_ok=True)
    if binary.is_symlink():
        binary.unlink()
    binary.symlink_to(os.path.relpath(client, binary.parent))
    return binary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', required=True, type=Path)
    args = parser.parse_args()
    print(install(Path(__file__).resolve().parents[2], args.prefix))
