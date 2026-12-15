import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/interfaces'))
import verify_harbor_features as feature

class NativeSBOM(unittest.TestCase):
 def test_download_uses_completed_accessory_not_image_digest(self):
  digest='sha256:'+'b'*64;seen=[]
  def request(args,path,method='GET',body=None):
   seen.append((method,path))
   if path.endswith('/additions/sbom'):
    self.assertIn('/'+digest+'/',path)
    return b'{"spdxVersion":"SPDX-2.3","packages":[]}'
   if path.endswith('/accessories'):return b'[]'
   if path.endswith('/additions/vulnerabilities'):return b'{}'
   return json.dumps({'digest':'sha256:'+'a'*64,'scan_overview':{'native':{'scan_status':'Success','end_time':'2025-01-02T00:00:00Z'}},'sbom_overview':{'scan_status':'Success','end_time':'2025-01-02T00:00:00Z','sbom_digest':digest}}).encode()
  with tempfile.TemporaryDirectory() as temp,patch.object(feature,'request',request),patch.dict(feature.os.environ,clear=True):
   result=feature.verify({'username':'fixture','password':'fixture','registry':'https://example.invalid','project':'owned'}, {'startedAt':'2025-01-01T00:00:00Z','tag':'fixture','probeRevision':'fixture','registry':'https://example.invalid','project':'owned','repository':'owned/storage-interface-smoke','manifestDigest':'sha256:'+'a'*64},Path(temp)/'sbom.json')
  self.assertEqual(result['sbomType'],'spdxjson');self.assertEqual(result['nativeSBOM'],'completed')
  self.assertFalse(any(m=='POST' for m,p in seen))

 def test_previous_scan_does_not_pass_this_run(self):
  evidence = dict(project='owned',registry='https://example.invalid',repository='owned/storage-interface-smoke',
                  startedAt='2025-02-01T00:00:00Z',tag='run-42-2',probeRevision='run-42-2',manifestDigest='sha256:'+'a'*64)
  credential = dict(username='fixture',password='fixture',registry=evidence['registry'],project='owned')
  report = dict(scan_status='Success',end_time='2025-01-01T00:00:00Z')
  overview = dict(digest=evidence['manifestDigest'],scan_overview={'native':report},sbom_overview=report)
  with patch.object(feature,'request',return_value=json.dumps(overview).encode()) as call,patch.dict(feature.os.environ,clear=True):
   with self.assertRaisesRegex(feature.FeatureError,'outside'):
    feature.verify(credential,evidence,None)
   self.assertEqual(call.call_count,2)
   with self.assertRaisesRegex(ValueError,'target mismatch'):
    feature.verify(credential,dict(evidence,registry='https://other.invalid'),None)
   self.assertEqual(call.call_count,2)
