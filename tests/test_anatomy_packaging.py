import importlib.util
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('package_anatomy', ROOT/'operations/components/package_anatomy.py')
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class AnatomyPackagingTests(unittest.TestCase):
    def test_reproducible_customer_package_keeps_upstream_clean_and_truthful_durability(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chart = root/'source/clusters/re8ch/charts/runtime-anatomy'
            (chart/'templates').mkdir(parents=True)
            (chart/'files').mkdir()
            (chart/'Chart.yaml').write_text('apiVersion: v2\nname: runtime-anatomy\nversion: 0.2.0\n')
            (chart/'values.yaml').write_text('controller: {enabled: true}\n')
            (chart/'templates/controller.yaml').write_text('            - name: VOLUME_SNAPSHOT_CLASS\n')
            (chart/'templates/snapshot-class.yaml').write_text('fixed upstream fixture')
            (chart/'files/controller.py').write_text('import os\nx = {"durability": "Replicated"}\n')
            source = root/'source'
            def git(*args):
                return subprocess.check_output(['git', '-C', str(source), *args], text=True).strip()
            git('init', '-q')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
            revision = git('rev-parse', 'HEAD')
            one, two = root/'one.tgz', root/'two.tgz'
            self.assertEqual(packager.package(source, revision, one), packager.package(source, revision, two))
            self.assertEqual(one.read_bytes(), two.read_bytes())
            self.assertFalse(git('status', '--porcelain'))
            with tarfile.open(one) as archive:
                text = archive.extractfile('runtime-anatomy-storage/files/controller.py').read().decode()
                self.assertIn('BACKEND_DURABILITY', text)
                self.assertNotIn('"durability": "Replicated"', text)
                values = archive.extractfile('runtime-anatomy-storage/values.yaml').read().decode()
                self.assertNotIn('registry.re8ch.com', values)
            (chart/'files/controller.py').write_text('unreviewed changes')
            with self.assertRaisesRegex(ValueError, 'uncommitted'):
                packager.package(source, revision, root/'dirty.tgz')
            with self.assertRaisesRegex(ValueError, 'revision mismatch'):
                packager.package(source, '0'*40, root/'wrong.tgz')
