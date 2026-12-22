import unittest

from scripts.storage_inventory import inventory


def snapshot():
    rows = []
    for kind, parents in [
        ("disk", []), ("raid", ["disk"]), ("partition", ["raid"]),
        ("lvm", ["partition"]), ("root", ["lvm"]), ("runtime", ["partition"]),
        ("ceph", ["lvm"]), ("cube-loop", ["root"]), ("cache", ["runtime"]),
        ("database", ["ceph"]), ("retained", ["cube-loop"]),
    ]:
        rows.append(dict(id=kind, kind=kind, parents=parents, capacityBytes=100,
                         availableBytes=25, reserveBytes=25, owner="tenant",
                         monitor="sample-alert", costCenter="team", recoveryAuthority="operator"))
    rows[0]["medium"] = "hdd"
    return rows


class InventoryTest(unittest.TestCase):
    def test_separate_layers_and_independent_pressure(self):
        rows = snapshot()
        rows.insert(1, dict(rows[0], id="second", medium="ssd"))
        rows[2]["parents"].append("second")
        rows[0]["availableBytes"] = None
        rows[-1]["availableBytes"] = 0
        result = inventory(rows)
        self.assertEqual(result["capacityByKindBytes"]["disk"], 200)
        self.assertEqual(result["capacityByKindBytes"]["raid"], 100)
        self.assertEqual(result["belowReserve"], ["retained"])
        self.assertEqual(result["unknownAvailability"], ["disk"])
        self.assertEqual(result["headroomBytes"]["retained"], -25)

    def test_incomplete_duplicate_or_cyclic(self):
        rows = snapshot()
        for invalid in (rows[:-1], rows + rows[-1:], list(reversed(rows))):
            with self.assertRaises(ValueError):
                inventory(invalid)
        for parents in (["missing"], ["disk"], ["cube-loop", "cube-loop"], ["retained"]):
            rows[-1]["parents"] = parents
            with self.assertRaises(ValueError):
                inventory(rows)

    def test_no_private_paths_actions_or_invalid_budgets(self):
        for change in (dict(path="/example"), dict(adopt=True), dict(availableBytes=True),
                       dict(reserveBytes=-1), dict(capacityBytes=10), dict(owner=""),
                       dict(recoveryAuthority="/private"), dict(costCenter=""), dict(monitor="")):
            rows = snapshot()
            rows[-1].update(change)
            with self.assertRaises(ValueError):
                inventory(rows)
