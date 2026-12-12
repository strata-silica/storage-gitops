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
   return json.dumps({'scan_overview':{'native':{'scan_status':'Success'}},'sbom_overview':{'scan_status':'Success','sbom_digest':digest}}).encode()
  with tempfile.TemporaryDirectory() as temp,patch.object(feature,'request',request),patch.dict(feature.os.environ,clear=False):
   result=feature.verify({'username':'fixture','password':'fixture','registry':'https://example.invalid','project':'owned'}, {'project':'owned','repository':'owned/storage-interface-smoke','manifestDigest':'sha256:'+'a'*64},Path(temp)/'sbom.json')
  self.assertEqual(result['sbomType'],'spdxjson');self.assertEqual(result['nativeSBOM'],'completed')
  self.assertFalse(any(m=='POST' for m,p in seen))
