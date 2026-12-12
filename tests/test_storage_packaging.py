import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('package_storage', ROOT/'operations/releases/package_storage.py')
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class StoragePackagingTests(unittest.TestCase):
    def test_committed_package_runs_standalone_suite_without_customer_integration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'source'
            paths = json.loads((ROOT/packager.MANIFEST).read_text()) + [packager.MANIFEST]
            for name in paths:
                destination = source/name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT/name, destination)
            def git(*args):
                return subprocess.check_output(['git', '-C', str(source), *args], text=True).strip()
            git('init', '-q')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                '-c', 'commit.gpgsign=false', 'commit', '-qm', 'isolated product fixture')
            revision = git('rev-parse', 'HEAD')
            one, two = root/'one.tgz', root/'two.tgz'
            first = packager.package(source, revision, one)
            # Packaging must read the exact revision rather than mutable workspace files.
            (source/'operations/releases/storage.py').write_text('unreviewed content')
            self.assertEqual(first, packager.package(source, revision, two))
            self.assertEqual(one.read_bytes(), two.read_bytes())
            with self.assertRaisesRegex(ValueError, 'exact source commit'):
                packager.package(source, 'main', root/'branch.tgz')
            with tarfile.open(one) as archive:
                self.assertEqual(set(archive.getnames()),
                                 {'strata-storage/' + name for name in paths + ['product-source.json']})
                archive.extractall(root/'unpacked', filter='data')
            product = root/'unpacked/strata-storage'
            provenance = json.loads((product/'product-source.json').read_text())
            self.assertEqual(provenance['revision'], revision)
            self.assertFalse((product/'clusters').exists())
            self.assertFalse((product/'contracts').exists())
            self.assertFalse((product/'operations/releases/main_domain_profile.py').exists())
            self.assertFalse((product/'operations/releases/ceph_execution_profile.py').exists())
            # Reuse functional trust, target, concurrency and apply tests against ONLY
            # the extracted product. The fixture module supplies no customer policies.
            fixtures = root/'fixtures'
            fixtures.mkdir()
            for name in ('test_storage_standalone.py', 'test_apply_observe.py'):
                shutil.copyfile(ROOT/'operations/releases'/name, fixtures/name)
            env = {**os.environ, 'PYTHONPATH': str(product/'operations/releases'),
                   'EXECUTOR_AUDIENCE': 'irrelevant-customer-integration'}
            result = subprocess.run([sys.executable, '-m', 'unittest', 'test_storage_standalone'],
                                    cwd=fixtures, env=env, text=True, capture_output=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = subprocess.run([sys.executable, str(product/'operations/releases/storage.py'), '--help'],
                                    cwd=root, env=env, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([sys.executable, str(product/'operations/releases/storage_probe.py'), '--help'],
                                    cwd=root, env=env, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            probe = 'import storage; print(storage.product_version())'
            version = subprocess.check_output([sys.executable, '-c', probe], cwd=root, env=env, text=True).strip()
            original = subprocess.check_output([sys.executable, '-c', probe], cwd=root,
                env={**env, 'PYTHONPATH': str(ROOT/'operations/releases')}, text=True).strip()
            self.assertEqual(version, original)
