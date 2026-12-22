import hashlib
import json
import unittest
from operations.interfaces.agent_policy import ROOT, index, quote, settlement


class AgentPolicy(unittest.TestCase):
    def test_discovery(self):
        docs = index()["documents"]
        self.assertEqual(len(docs["harbor"]["operations"]), 203)
        for doc in docs.values():
            raw = (ROOT / "api" / doc["schema"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), doc["sha256"])
            spec = json.loads(raw)
            for operation in doc["operations"]:
                obj = spec
                for part in operation["pointer"].split("/")[1:]:
                    obj = obj[part.replace("~1", "/").replace("~0", "~")]
                self.assertEqual(obj.get("operationId"), operation["operationId"])

    def test_frozen(self):
        rates = {"copy": {"reserve": 10, "success": 8, "failure": 2, "query": 1}}
        frozen = quote("copy", rates)
        rates["copy"]["success"] = 20
        self.assertNotEqual(quote("copy", rates)["version"], frozen["version"])
        def intent(event, **extra):
            return settlement(frozen, "binding", "task", event, **extra)
        self.assertEqual(intent("success")["refund"], 2)
        self.assertEqual(intent("failure")["refund"], 8)
        self.assertEqual(intent("success")["eventId"], intent("failure")["eventId"])
        self.assertEqual(intent("success"), intent("success"))
        self.assertEqual(intent("success", child=True)["total"], 0)
        self.assertEqual(intent("query", query_id="one")["total"], 1)
        self.assertNotEqual(intent("query", query_id="one")["eventId"],
                            intent("query", query_id="two")["eventId"])
        self.assertEqual(quote("other", rates)["rules"]["success"], 1)
        with self.assertRaises(ValueError):
            intent("query")
        frozen["rules"]["failure"] = 4
        with self.assertRaises(ValueError):
            intent("failure")

    def test_bad_rules(self):
        for rule in [{"reserve": -1}, {"success": True}, {"unknown": 0},
                     {"refundPercent": 101}, {"billChildren": 1}]:
            with self.assertRaises(ValueError):
                quote("copy", {"copy": rule})
