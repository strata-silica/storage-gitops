"""Render the README customer table from the single customer declaration.

Badge URLs are fixed per customer and component, so runtime changes only touch
Pages endpoints. The README changes only when the customer list changes, which
happens in the same reviewed pull request as `customers/customers.json`.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT/'customers/customers.json'
INVITED = ROOT/'customers/deployments.json'
READMES = (ROOT/'README.md', ROOT/'README.zh-CN.md')
START, END = '<!-- customer-deployments:start -->', '<!-- customer-deployments:end -->'
STATUS_PAGE = 'https://strata-silica.github.io/storage-gitops/#customers'
# (column title, badge component, declared products that enable the column)
COMPONENTS = [('Rook', 'rook-ceph', {'rook-ceph'}),
              ('Ceph (CSI + storage)', 'ceph', {'ceph-csi'}),
              ('Harbor', 'harbor', {'harbor', 'data-storage'}),
              ('Rclone CSI (optional)', 'rclone-storage', {'rclone-storage'})]
REPORTS = [('Native apply', 'native', 'customers/USAGE.md'),
           ('Usage', 'usage', 'customers/USAGE.md')]


def _cell(title, url, link):
    return f'[![{title}]({url})]({link})'


def invited(path=INVITED):
    """Services a customer invited for supplier delivery, receipt or not."""
    services = {}
    for customer in json.loads(path.read_text())['customers']:
        for service in customer['services']:
            services.setdefault(customer['id'], set()).add(
                'ceph' if service in {'ceph-csi-drivers', 'rook-ceph-cluster'} else service)
    return services


def enabled(customer, invitations):
    """Badge components shown for a customer: declared products plus invitations."""
    products = set(customer['products'])
    return {component for _, component, enabling in COMPONENTS if products & enabling} | \
        invitations.get(customer['id'], set())


def table(registry, invitations):
    base = registry['publicStatusBase']
    titles = [c[0] for c in COMPONENTS] + [r[0] for r in REPORTS]
    rows = [START, '| Customer | '+' | '.join(titles)+' |',
            '| '+' | '.join(['---']*(len(titles)+1))+' |']
    for customer in registry['customers']:
        if customer.get('relationship') != 'customer':
            continue  # README lists real customers only; labs and partners stay on Pages
        cid, shown = customer['id'], enabled(customer, invitations)
        cells = [customer['name'].replace('|', '\\|').replace('\n', ' ')]
        for title, component, _ in COMPONENTS:
            cells.append(_cell(title, f'{base}/{cid}-{component}-deployment.svg', STATUS_PAGE)
                         if component in shown else '—')
        for title, kind, link in REPORTS:
            cells.append(_cell(title, f'{base}/{cid}-{kind}.svg', link))
        rows.append('| '+' | '.join(cells)+' |')
    return '\n'.join(rows+[END])


def rendered(text, registry, invitations):
    a = text.index(START)
    b = text.index(END, a)+len(END)
    return text[:a]+table(registry, invitations)+text[b:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='fail if a README is out of date')
    args = parser.parse_args()
    registry, invitations = json.loads(REGISTRY.read_text()), invited()
    stale = []
    for path in READMES:
        text = path.read_text()
        new = rendered(text, registry, invitations)
        if new != text:
            stale.append(path.name)
            if not args.check:
                path.write_text(new)
    if args.check and stale:
        sys.exit('customer table is stale in '+', '.join(stale)+
                 '; run python operations/customers/readme_table.py')


if __name__ == '__main__':
    main()
