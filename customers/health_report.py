#!/usr/bin/env python3
"""Reduce one named CephCluster to coarse public component health.

The customer grants `get` on exactly one CephCluster by resourceName. The raw
object (capacity, OSD/PG counts, mons, addresses, messages) stays in memory;
only an enum per component and the observation hour are emitted.

Reported (allowlist, enforced by validate()):
  components.rook-ceph  from status.phase       Ready/Connected -> healthy
  components.ceph       from status.ceph.health HEALTH_OK/WARN/ERR
  observedHour          truncated to the hour
"""
import datetime as dt
import json
import re
import subprocess

API_VERSION = 'health.storage.strata-silica.com/v1'
STATES = {'healthy', 'degraded', 'unhealthy', 'unknown'}
COMPONENTS = {'rook-ceph', 'ceph'}
CEPH = {'HEALTH_OK': 'healthy', 'HEALTH_WARN': 'degraded', 'HEALTH_ERR': 'unhealthy'}
PHASE = {'Ready': 'healthy', 'Connected': 'healthy', 'Progressing': 'degraded',
         'Updating': 'degraded', 'Connecting': 'degraded',
         'Failure': 'unhealthy', 'Error': 'unhealthy'}


def validate(value):
    if not isinstance(value, dict) or set(value) != {'apiVersion', 'customer', 'components', 'observedHour'}:
        raise ValueError('health declaration fields differ from allowlist')
    components = value['components']
    if (value['apiVersion'] != API_VERSION
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', str(value['customer']))
            or not isinstance(components, dict) or not components
            or not set(components) <= COMPONENTS
            or not set(components.values()) <= STATES):
        raise ValueError('invalid health declaration')
    observed = dt.datetime.strptime(value['observedHour'], '%Y-%m-%dT%H:00Z').replace(tzinfo=dt.timezone.utc)
    if observed > dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1):
        raise ValueError('health declaration is in the future')
    return value


def summarize(cluster, customer, now):
    if cluster.get('kind') != 'CephCluster':
        raise ValueError('not a CephCluster')
    status = cluster.get('status') or {}
    return validate({
        'apiVersion': API_VERSION, 'customer': customer,
        'components': {'rook-ceph': PHASE.get(status.get('phase'), 'unknown'),
                       'ceph': CEPH.get((status.get('ceph') or {}).get('health'), 'unknown')},
        'observedHour': now.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:00Z')})


def collect(customer, namespace, name):
    result = subprocess.run(['kubectl', '--request-timeout=15s', 'get', 'cephclusters.ceph.rook.io',
                             name, '-n', namespace, '-o', 'json'],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('CephCluster read failed')
    return summarize(json.loads(result.stdout), customer, dt.datetime.now(dt.timezone.utc))
