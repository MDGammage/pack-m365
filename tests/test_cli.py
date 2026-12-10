"""bin/m365-flow, run as a person would run it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests._fakes import SOLUTION, FakeRclone
from m365_pack import flows

TOOL = Path(__file__).resolve().parent.parent / "bin" / "m365-flow"
TAG = "Exampletagmail-11111111-2222-4333-8444-555555555555"


def run(*args):
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=os.environ.copy())


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-m365-cli-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_retry(self):
        stage = self.tmp / "stage"
        done = run("retry", TAG, "--actions", "Lookup,Write_result", "--donor-dir", str(SOLUTION), "--stage", str(stage))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("11111111-2222-4333-8444-555555555555", done.stdout)
        staged = json.loads((stage / "Workflows" / f"{TAG}.json").read_text())
        expect = flows.with_retry_policy(flows.load_donor(SOLUTION / "Workflows", f"{TAG}.json"), ["Lookup", "Write_result"])
        self.assertEqual(staged, expect)

    def test_encode_id_twice_is_refused(self):
        stage = self.tmp / "stage"
        self.assertEqual(run("encode-id", TAG, "--donor-dir", str(SOLUTION), "--stage", str(stage)).returncode, 0)
        shutil.copytree(stage, self.tmp / "again")
        again = run("encode-id", TAG, "--donor-dir", str(self.tmp / "again"), "--stage", str(self.tmp / "s2"))
        self.assertEqual(again.returncode, 1)
        self.assertIn("already sends", again.stderr)

    def test_retry_on_a_missing_action(self):
        done = run("retry", TAG, "--actions", "Nope", "--donor-dir", str(SOLUTION), "--stage", str(self.tmp / "s"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("refused", done.stderr)


class CliRemote(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRclone()

    def tearDown(self):
        self.fake.close()

    def test_folder_id_and_status(self):
        box = self.fake.remote / "Example" / "bridge"
        (box / "outbox").mkdir(parents=True)
        (box / "inbox").mkdir()
        (box / "outbox" / "op1.json").write_text("{}")
        (box / "inbox" / "result_op0.json").write_text('{"outcome": "tagged"}')
        done = run("folder-id", "remote:Example/bridge/outbox")
        self.assertEqual(done.stdout.strip(), "b!exampledrive.01ITEMOUTBOX")
        done = run("status", "remote:Example/bridge", "--clear")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("waiting in the outbox: 1", done.stdout)
        self.assertIn("tagged", done.stdout)
        self.assertEqual(list((box / "inbox").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
