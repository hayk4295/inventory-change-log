import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from inventory import compare, history, read_snapshot, record

ROOT = Path(__file__).resolve().parent
A = ROOT / "before.csv"
B = ROOT / "after.csv"


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "history.db"

    def sample(self, name, data):
        path = self.root / name
        path.write_text(data, encoding="utf-8")
        return path

    def snapshot(self, path):
        return read_snapshot(path, "asset_id")

    def test_compare_detects_add_remove_change_without_values(self):
        delta = compare(self.snapshot(A), self.snapshot(B))
        self.assertEqual(delta["added"], ["L-003"])
        self.assertEqual(delta["removed"], ["L-002"])
        self.assertEqual(delta["changed"], [{"id":"L-001","fields":["status"]}])

    def test_row_and_column_order_do_not_change_comparison(self):
        p = self.sample("reordered.csv", "owner,asset_id,status\nReception,L-002,ready\nHelpdesk,L-001,ready\n")
        self.assertFalse(compare(self.snapshot(A), self.snapshot(p))["has_changes"])

    def test_columns_and_missing_values_are_separate(self):
        p = self.sample("new-column.csv", "asset_id,owner,status,note\nL-001,Helpdesk,ready,\n")
        delta = compare(self.snapshot(A), self.snapshot(p), show_values=True)
        self.assertEqual(delta["columns_added"], ["note"])
        self.assertEqual(delta["changed"][0]["before"], {"note":None})
        self.assertEqual(delta["changed"][0]["after"], {"note":""})

    def test_duplicate_and_incomplete_row_are_rejected(self):
        for bad in ("asset_id,x\n1,a\n1,b\n", "asset_id,x\n1\n", "asset_id,x,x\n1,2,3\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.snapshot(self.sample("bad.csv", bad))

    def test_history_persists_and_does_not_record_identical_snapshot(self):
        self.assertTrue(record(self.db,"office","asset_id",self.snapshot(A))["baseline_created"])
        self.assertTrue(record(self.db,"office","asset_id",self.snapshot(B))["recorded"])
        self.assertFalse(record(self.db,"office","asset_id",self.snapshot(B))["recorded"])
        self.assertTrue(record(self.db,"lab","asset_id",self.snapshot(B))["baseline_created"])
        journal = history(self.db, "office", 10)
        self.assertEqual(len(journal), 2)
        self.assertEqual(journal[0]["removed"], ["L-002"])
        self.assertEqual(len(history(self.db, "lab", 1)), 1)

    def test_cli_record_then_history(self):
        app = [sys.executable, str(ROOT / "inventory.py")]
        output = subprocess.run(app + ["record",str(A),"--db",str(self.db)],
                                capture_output=True,text=True,timeout=10)
        self.assertEqual(output.returncode, 0, output.stderr)
        event = json.loads(output.stdout)["event_id"]
        output = subprocess.run(app + ["history","--db",str(self.db)],
                                capture_output=True,text=True,timeout=10)
        self.assertEqual(output.returncode, 0, output.stderr)
        self.assertEqual(json.loads(output.stdout)[0]["event_id"], event)
