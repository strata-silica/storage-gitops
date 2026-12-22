from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest import TestCase, mock

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from operations.public_control import server as s


class CatalogRead(TestCase):
    def test_rejects_untrusted_mounted_wheel(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            s.mount_catalog_dependency(root)
            (root / "pyjwt-2.15.1-py3-none-any.whl").write_bytes(b"invalid")
            with self.assertRaises(RuntimeError):
                s.mount_catalog_dependency(root)

    @mock.patch.object(s, "ORG", "re8ch")
    def test_catalog_binding(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        public.update(kid="unit", alg="RS256", use="sig")
        now = int(time.time())
        claims = dict(
            iss=s.CATALOG_ISSUER,
            sub="user",
            aud=s.CATALOG_AUDIENCE,
            iat=now,
            exp=now + 60,
            jti="one",
            active_org_ref="re8ch",
            owner_org_ref="strata",
            binding_ref="binding://unit",
            tool_ref="tool://storage",
            scopes=[s.CATALOG_SCOPE],
        )
        with (
            TemporaryDirectory() as temp,
            mock.patch.object(s, "ROOT", Path(temp)),
            s.Server(("127.0.0.1", 0), s.Handler) as srv,
        ):
            srv.routes = [("GET", None, "storage_volume_list")]
            thread = Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:

                def read(path=s.CATALOG_PATH, **overrides):
                    token = jwt.encode(
                        {**claims, **overrides},
                        key,
                        algorithm="RS256",
                        headers={"kid": "unit"},
                    )
                    c = HTTPConnection(*srv.server_address, timeout=3)
                    c.request("GET", path, headers={"Authorization": "Bearer " + token})
                    r = c.getresponse()
                    result = r.status, json.loads(r.read())
                    c.close()
                    return result

                spec = read("/catalog/openapi.json")[1]
                self.assertEqual(
                    spec["paths"][s.CATALOG_PATH]["get"]["x-re8ch-scopes"],
                    [s.CATALOG_SCOPE],
                )
                self.assertEqual(read()[0], 503)
                path = Path(temp) / "catalog-binding.json"
                path.write_text(
                    json.dumps(
                        dict(
                            activeOrgRef="re8ch",
                            ownerOrgRef="strata",
                            bindingRef="binding://unit",
                            toolRef="tool://storage",
                            jwks={"keys": [public]},
                        )
                    )
                )
                self.assertEqual(read(), (200, {"interfaces": ["volume"]}))
                for wrong in [
                    dict(aud="https://other.example"),
                    dict(iss="unknown"),
                    dict(exp=now - 1),
                    dict(exp=now + 500),
                ]:
                    self.assertEqual(read(**wrong)[0], 401)
                for field in [
                    "active_org_ref",
                    "owner_org_ref",
                    "tool_ref",
                    "binding_ref",
                    "scopes",
                ]:
                    self.assertEqual(read(**{field: "invalid"})[0], 403)
                self.assertEqual(read(s.CATALOG_PATH + "?foo=bar")[0], 400)
                path.unlink()
                self.assertEqual(read()[0], 503)
            finally:
                srv.shutdown()
                thread.join()
