#!/usr/bin/env python3
"""Reduce a real native installation record to a strict public declaration.

Raw record/UIDs never leave memory. Dedicated read identity, customer binding and
expected record UID are supplied by the opted-in operator, never inferred from
an Actions revision. A ready record without a native lifecycle receipt is not a
fresh reconcile result.
"""
import datetime as dt
import json
import re
import subprocess

API_VERSION = 'runtime.pillars-infra.github.io/v1'


def validate(value):
    if not isinstance(value, dict) or set(value) != {
            'apiVersion', 'customer', 'pillarsVersion', 'outcome', 'verification', 'observedHour'}:
        raise ValueError('runtime declaration fields differ from allowlist')
    if (value['apiVersion'] != API_VERSION
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', str(value['customer']))
            or not re.fullmatch(r'[0-9A-Za-z.+-]{1,40}', str(value['pillarsVersion']))
            or value['outcome'] != 'applied' or value['verification'] != 'not_inferred'):
        raise ValueError('invalid runtime declaration')
    observed = dt.datetime.strptime(value['observedHour'], '%Y-%m-%dT%H:00Z').replace(tzinfo=dt.timezone.utc)
    if observed > dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1):
        raise ValueError('runtime declaration is in the future')
    return value


def summarize(record, customer, expected_uid):
    if not expected_uid or record.get('metadata', {}).get('uid') != expected_uid:
        raise ValueError('customer installation record identity mismatch')
    data = record.get('data', {})
    state = json.loads(data.get('accepted-state.json', '{}'))
    receipt = json.loads(data.get('last-receipt.json', '{}'))
    declaration = json.loads(data.get('runtime-report.json', '{}'))
    result = receipt.get('result', {})
    if (result.get('outcome') != 'applied' or not result.get('operationId')
            or receipt.get('operationId') != result['operationId']
            or not state.get('acceptedDigest')
            or state['acceptedDigest'] != result.get('approvedDigest')):
        raise ValueError('no matching successful native receipt and accepted artifact')
    if set(declaration) != {'apiVersion', 'storageVersion', 'outcome', 'verification', 'observedHour'}:
        raise ValueError('native declaration fields differ from allowlist')
    if declaration['apiVersion'] != 'storage.gitops.pillars.dev/runtime-report/v1':
        raise ValueError('unsupported native declaration')
    finished = dt.datetime.fromisoformat(result['finishedAt'].replace('Z', '+00:00'))
    if declaration['observedHour'] != finished.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:00Z'):
        raise ValueError('native declaration does not retain the original delivery hour')
    return validate({'apiVersion': API_VERSION, 'customer': customer,
                     'pillarsVersion': declaration['storageVersion'],
                     'outcome': declaration['outcome'], 'verification': declaration['verification'],
                     'observedHour': declaration['observedHour']})


def collect(customer, expected_uid, namespace, record_name):
    result = subprocess.run(['kubectl', '--request-timeout=15s', 'get', 'configmap',
                             record_name, '-n', namespace, '-o', 'json'],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError('installation record read failed')
    return summarize(json.loads(result.stdout), customer, expected_uid)
