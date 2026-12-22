"""Publish the exact native documents and a checksum-locked Scalar renderer."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request

ROOT=Path(__file__).resolve().parents[2]


def renderer(destination, source=None):
    lock=json.loads((ROOT/'api/scalar.lock.json').read_text())
    data=Path(source).read_bytes() if source else urllib.request.urlopen(lock['url'],timeout=60).read(16*1024*1024)
    if len(data)!=lock['bytes'] or hashlib.sha256(data).hexdigest()!=lock['sha256']:
        raise ValueError('Scalar renderer differs from reviewed lock')
    destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(data)


def publish(site, bundle=None):
    if __package__:
        from .agent_policy import index
    else:
        from agent_policy import index
    site=Path(site)
    shutil.copytree(ROOT/'api',site/'api',dirs_exist_ok=True)
    shutil.copyfile(ROOT/'schemas/storage-migration.schema.json',site/'api/console/storage-migration.schema.json')
    (site/'api/agent.json').write_text(json.dumps(index(),separators=(',',':'))+'\n')
    renderer(site/'assets/scalar.js',bundle)
    shutil.copyfile(ROOT/'api/SCALAR-LICENSE.txt',site/'assets/SCALAR-LICENSE.txt')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--site',default=str(ROOT/'site'));p.add_argument('--bundle');p.add_argument('--renderer-only');a=p.parse_args()
    if a.renderer_only:renderer(a.renderer_only,a.bundle)
    else:publish(a.site,a.bundle)
