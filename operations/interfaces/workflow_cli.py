import argparse
import json
from pathlib import Path
from types import SimpleNamespace
import workflow
from console import Bridge


def main(argv=None):
    p=argparse.ArgumentParser(description='Run a bounded file workflow; ambiguous mutations require operator resolution.')
    p.add_argument('--plan',type=Path,required=True);p.add_argument('--report',type=Path,required=True);p.add_argument('--resume',action='store_true')
    p.add_argument('--context');p.add_argument('--url',dest='rclone_url');p.add_argument('--bearer-env',dest='rclone_token_env',default='CLOUD_DISK_INTERNAL_TOKEN')
    p.add_argument('--ca-file');p.add_argument('--allow-http',action='store_true');p.add_argument('--timeout',type=int,default=3600)
    a=p.parse_args(argv)
    try:
        result=workflow.run(json.loads(a.plan.read_text()),Bridge(a).file,a.report,resume=a.resume,timeout=a.timeout)
        print(json.dumps(result));return 0
    except Exception:
        print(json.dumps({'error':'workflow failed or requires explicit operator resolution','report':str(a.report)}));return 1


if __name__=='__main__':raise SystemExit(main())
