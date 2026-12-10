"""bridge: rclone as a value-returning seam, the ledger, and push/status, against a fake rclone."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests._fakes import FakeRclone, install_pma_stubs
from m365_pack import bridge, ops

REMOTE = "remote:Example/bridge/moves"


class Transport(unittest.TestCase):
    """Rclone gives what PMA's utils/m365_bridge gives, call for call."""

    def setUp(self):
        self.fake = FakeRclone()
        install_pma_stubs(self.fake.tmp)
        import pma_m365_bridge
        self.ref = pma_m365_bridge
        (self.fake.remote / "Example" / "box").mkdir(parents=True)
        (self.fake.remote / "Example" / "box" / "a.json").write_text("{}")
        (self.fake.remote / "Example" / "box" / "sub").mkdir()
        self.rc = bridge.Rclone()

    def tearDown(self):
        self.fake.close()

    def test_lsf(self):
        self.assertEqual(self.rc.lsf("remote:Example/box"), {"a.json"})
        self.assertEqual(self.rc.lsf("remote:Example/box"), self.ref.rclone_lsf("remote:Example/box"))
        self.assertIsNone(self.rc.lsf("remote:Example/none"))
        self.assertIsNone(self.ref.rclone_lsf("remote:Example/none"))
        (self.fake.remote / "Example" / "empty").mkdir()
        self.assertEqual(self.rc.lsf("remote:Example/empty"), set())

    def test_failure_is_a_value(self):
        self.fake.fail("lsf")
        with self.assertLogs("m365_pack.bridge", "WARNING") as logs:
            self.assertIsNone(self.rc.run(["lsf", "remote:Example/box"]))
        self.assertIn("invalid_grant", logs.output[0])
        self.assertFalse(self.rc.ok(["lsf", "remote:Example/box"]))
        self.assertFalse(self.ref.rclone_ok(["lsf", "remote:Example/box"]))

    def test_no_binary(self):
        rc = bridge.Rclone(bin="rclone-not-installed")
        self.assertIsNone(rc.path())
        self.assertIsNone(rc.run(["lsf", "remote:Example/box"]))
        self.assertIsNone(rc.lsf("remote:Example/box"))

    def test_cat(self):
        self.assertEqual(self.rc.cat("remote:Example/box/a.json"), "{}")


class Ledgers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-m365-ledger-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_round_trip_and_bad_file(self):
        ledger = bridge.Ledger(self.tmp / "x" / "ledger.json")
        self.assertEqual(ledger.load(), {})
        ledger.save({"b": {"n": 1}, "a": {}})
        self.assertEqual(ledger.load(), {"a": {}, "b": {"n": 1}})
        self.assertEqual(ledger.path.read_text(), '{\n "a": {},\n "b": {\n  "n": 1\n }\n}\n')
        self.assertFalse(ledger.path.with_suffix(".tmp").exists())
        ledger.path.write_text("not json")
        self.assertEqual(ledger.load(), {})


class PushAndStatus(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRclone()
        self.settings = install_pma_stubs(self.fake.tmp)
        self.staging = self.fake.tmp / "staging"
        self.staging.mkdir()
        self.ledger = bridge.Ledger(self.fake.tmp / "moves" / "ledger.json")
        self.rc = bridge.Rclone()

    def tearDown(self):
        self.fake.close()

    def op(self, n):
        mid = f"<m{n}@example.org>"
        name = ops.message_op_name("move", mid, f"2026010{n}T000000000000")
        path = self.staging / name
        path.write_text(ops.message_op_body("example-move/v1", mid, "2026-01-02T03:04:05Z"))
        return bridge.Op(key=mid, source=str(path), name=name, record={"op": name})

    def push(self, ops_, **kw):
        kw.setdefault("limit", 10)
        return bridge.push(ops_, remote=REMOTE, ledger=self.ledger, rclone=self.rc,
                           now=lambda: "2026-01-02 03:04:05", **kw)

    def outbox(self):
        box = self.fake.remote / "Example" / "bridge" / "moves" / "outbox"
        return sorted(p.name for p in box.iterdir()) if box.is_dir() else []

    def test_drops_in_order_up_to_the_limit(self):
        stats = self.push([self.op(1), self.op(2), self.op(3)], limit=2)
        self.assertEqual(stats["pushed"], ["<m1@example.org>", "<m2@example.org>"])
        self.assertEqual(stats["remaining"], 1)
        self.assertEqual(len(self.outbox()), 2)
        self.assertEqual(sorted(self.ledger.load()), ["<m1@example.org>", "<m2@example.org>"])
        self.assertEqual(self.ledger.load()["<m1@example.org>"]["pushed_at"], "2026-01-02 03:04:05")

    def test_skips_what_the_ledger_has(self):
        self.push([self.op(1)])
        stats = self.push([self.op(1), self.op(2)])
        self.assertEqual(stats["skipped"], ["<m1@example.org>"])
        self.assertEqual(stats["pushed"], ["<m2@example.org>"])
        self.assertEqual(self.push([self.op(1)], force=True)["pushed"], ["<m1@example.org>"])

    def test_dry_run_drops_nothing(self):
        stats = self.push([self.op(1)], dry_run=True)
        self.assertEqual(stats["pushed"], ["<m1@example.org>"])
        self.assertEqual(self.outbox(), [])
        self.assertEqual(self.ledger.load(), {})

    def test_stops_at_the_first_failure(self):
        self.fake.fail("copyto")
        tried = []
        stats = self.push([self.op(1), self.op(2)], after=lambda op: tried.append(op.key))
        self.assertEqual(stats["failed"]["key"], "<m1@example.org>")
        self.assertEqual(stats["remaining"], 2)
        self.assertEqual(tried, ["<m1@example.org>"])
        self.assertEqual(self.ledger.load(), {})

    def test_same_files_as_pma_mail_move(self):
        """The op file the pack drops is byte for byte the one PMA's mail_move drops."""
        import pma_mail_move as ref
        mid = "<a+b#c@example.org>"
        ref.push([mid])
        theirs = {p.name: p.read_bytes() for p in (self.fake.remote / "Example/bridge/moves/outbox").iterdir()}
        shutil.rmtree(self.fake.remote / "Example/bridge/moves/outbox")
        stamp = "20260102T030405678901"
        name = ops.message_op_name("move", mid, stamp)
        path = self.staging / name
        path.write_text(ops.message_op_body(ref.SCHEMA, mid, "2026-01-02T03:04:05Z"), encoding="utf-8")
        self.push([bridge.Op(key=mid, source=str(path), name=name)])
        mine = {p.name: p.read_bytes() for p in (self.fake.remote / "Example/bridge/moves/outbox").iterdir()}
        self.assertEqual(mine, theirs)

    def test_status_reads_results(self):
        inbox = self.fake.remote / "Example" / "bridge" / "moves" / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "result_a.json").write_text(json.dumps({"outcome": "moved", "message_id": "<a@x>"}))
        (inbox / "flowerr_b.json").write_text(json.dumps({"error": {"file": "b"}}))
        (inbox / "c.json").write_text("garbled")
        self.push([self.op(1)])
        report = bridge.status(remote=REMOTE, rclone=self.rc)
        self.assertEqual(len(report["waiting"]), 1)
        self.assertEqual([(r["file"], r["outcome"]) for r in report["results"]],
                         [("c.json", "unreadable"), ("flowerr_b.json", "flow_error"), ("result_a.json", "moved")])
        import pma_mail_move as ref
        theirs = ref.status()
        self.assertEqual(sorted(theirs["waiting"]), report["waiting"])
        self.assertEqual(sorted((r["file"], r["outcome"]) for r in theirs["results"]),
                         [(r["file"], r["outcome"]) for r in report["results"]])
        bridge.status(remote=REMOTE, rclone=self.rc, clear=True)
        self.assertEqual(list(inbox.iterdir()), [])

    def test_status_of_an_absent_bridge(self):
        self.assertEqual(bridge.status(remote="remote:Nowhere", rclone=self.rc), {"waiting": [], "results": []})


if __name__ == "__main__":
    unittest.main()
