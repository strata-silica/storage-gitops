"""One customer row; detailed dated receipts stay in the deployment registry."""
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
COLUMNS=[('Rook','rook-ceph'),('Ceph (CSI + storage)','ceph'),('Harbor','harbor'),
         ('Files (Rclone)','cloud-disk'),('File MCP','cloud-disk-mcp'),('Rclone CSI (optional)','rclone-storage')]


def table(data):
    rows=['<!-- customer-deployments:start -->',
          '| Customer | '+' | '.join(c[0] for c in COLUMNS)+' |',
          '| '+' | '.join(['---']*(len(COLUMNS)+1))+' |']
    for c in data['customers']:
        name=c['name'].replace('|','\\|').replace('\n',' ')
        cells=[name]
        for title,service in COLUMNS:
            url='https://strata-silica.github.io/storage-gitops/customer-status/'+c['id']+'-'+service+'-deployment.svg'
            cells.append('[!['+title+']('+url+')](customers/deployments.json)')
        rows.append('| '+' | '.join(cells)+' |')
    return '\n'.join(rows+['<!-- customer-deployments:end -->'])


if __name__=='__main__':
    p=ROOT/'README.md';s=p.read_text();a=s.index('<!-- customer-deployments:start -->');b=s.index('<!-- customer-deployments:end -->',a)+len('<!-- customer-deployments:end -->')
    p.write_text(s[:a]+table(json.loads((ROOT/'customers/deployments.json').read_text()))+s[b:])
