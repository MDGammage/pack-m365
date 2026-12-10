"""flows: donor reading, staging and in-place edits, held equal to PMA's flow_gen on a made-up solution."""
import copy
import filecmp
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests._fakes import SOLUTION, FakeRclone
from m365_pack import flows
import pma_flow_gen as ref

TAG = "Exampletagmail-11111111-2222-4333-8444-555555555555"
BEAT = "Exampleheartbeat-66666666-7777-4888-8999-AAAAAAAAAAAA"
WORKFLOWS = SOLUTION / "Workflows"


def donor(stem=TAG):
    return flows.load_donor(WORKFLOWS, f"{stem}.json")


def tree(path: Path) -> dict:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


class SameAsSource(unittest.TestCase):
    """Every function the pack took gives what PMA's gives."""

    def test_load_donor(self):
        ref_donor = json.loads((WORKFLOWS / f"{TAG}.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(donor(), ref_donor)

    def test_reading(self):
        d = donor()
        for name in ("Lookup", "Write_result", "Compose_missing", "When_a_file_is_created", "Delete_op"):
            self.assertEqual(flows.donor_action(d, name), ref.donor_action(d, name), name)
        for name in ("Lookup", "Write_result", "Delete_op"):
            self.assertEqual(flows.host_of_action(d, name), ref.host_of_action(d, name), name)
        for kind in ("ParseJson", "If", "Compose"):
            self.assertEqual(flows.action_of(d, kind), ref.action_of(d, kind), kind)
        self.assertEqual(flows.connection_refs_from_donor(d), ref.connection_refs_from_donor(d))

    def test_misses(self):
        d = donor()
        for fn in (flows.donor_action, ref.donor_action):
            with self.assertRaises(KeyError):
                fn(d, "No_such_action")
        for fn in (flows.host_of_action, ref.host_of_action):
            with self.assertRaises(KeyError):
                fn(d, "Parse_JSON")
        for fn in (flows.action_of, ref.action_of):
            with self.assertRaises(KeyError):
                fn(d, "Foreach")

    def test_workflow_ids(self):
        for name in ("Example tag mail", "PMA reply owed", "x"):
            self.assertEqual(flows.workflow_id_for(name), ref.workflow_id_for(name))

    def test_uri_encoding(self):
        raw = flows.donor_action(donor(), "Lookup")["inputs"]["parameters"]["Uri"]
        plus = raw.replace(flows.DONOR_URI_ID, flows._PLUS_ONLY_URI_ID)
        for uri in (raw, plus, flows.encode_lookup_uri(raw)):
            self.assertEqual(flows.encode_lookup_uri(uri), ref.encode_lookup_uri(uri))
        for fn in (flows.encode_lookup_uri, ref.encode_lookup_uri):
            with self.assertRaises(ValueError):
                fn("https://graph.microsoft.com/v1.0/me/messages")
        self.assertEqual(flows.URI_SAFE_ID, ref.URI_SAFE_ID)

    def test_retry_policy(self):
        wf = donor()
        self.assertEqual(flows.with_retry_policy(wf, ["Lookup", "Write_result"]),
                         ref.with_retry_policy(wf, ["Lookup", "Write_result"]))
        self.assertEqual(flows.OUTAGE_RETRY_POLICY, ref.OUTAGE_RETRY_POLICY)
        for fn in (flows.with_retry_policy, ref.with_retry_policy):
            with self.assertRaises(ValueError):
                fn(wf, ["Compose_missing"])
            with self.assertRaises(ValueError):
                fn(wf, ["Nothing"])

    def test_encoded_message_id(self):
        wf = donor()
        self.assertEqual(flows.with_encoded_message_id(wf), ref.with_encoded_message_id(wf))
        done = flows.with_encoded_message_id(wf)
        for fn in (flows.with_encoded_message_id, ref.with_encoded_message_id):
            with self.assertRaises(ValueError):
                fn(done)
            with self.assertRaises(ValueError):
                fn(wf, "Delete_op")

    def test_connection_refs_collected(self):
        tag, beat = donor(), donor(BEAT)
        for cls in (flows.ConnectionRefs, ref.ConnectionRefs):
            refs = cls()
            refs.take(tag, flows.donor_action(tag, "Lookup"))
            refs.take(beat, flows.donor_action(beat, "Post_message_in_a_chat_or_channel"))
            self.assertEqual(sorted(refs.table()), ["shared_office365", "shared_teams"])
            with self.assertRaises(ValueError):   # the two donors bind OneDrive to different connections
                refs.take(tag, flows.donor_action(tag, "Write_result"))
                refs.take(beat, flows.donor_action(beat, "Write_heartbeat"))

    def test_folder_label(self):
        self.assertEqual(flows.folder_label("remote:A/bridge/x/outbox/"), ref._folder_label("remote:A/bridge/x/outbox/"))
        self.assertEqual(flows.folder_label("remote:A/bridge/x/outbox"), "/A/bridge/x/outbox")


class Staging(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-m365-stage-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def flow(self):
        d = donor()
        refs = flows.ConnectionRefs()
        lookup = refs.take(d, flows.donor_action(d, "Lookup"))
        definition = copy.deepcopy(d["properties"]["definition"])
        definition["actions"] = {"Lookup": lookup}
        return {"name": "Example new flow", "connection_references": refs.table(), "definition": definition}

    def test_stage_solution_same_as_source(self):
        for only_new in (False, True):
            for activated in (False, True):
                mine, theirs = self.tmp / f"m{only_new}{activated}", self.tmp / f"r{only_new}{activated}"
                a = flows.stage_solution(self.flow(), mine, donor_dir=SOLUTION, only_new=only_new, activated=activated)
                b = ref.stage_solution(self.flow(), theirs, donor_dir=SOLUTION, only_new=only_new, activated=activated)
                self.assertEqual(a, b)
                self.assertEqual(tree(mine), tree(theirs))

    def test_only_new_carries_only_the_flow(self):
        info = flows.stage_solution(self.flow(), self.tmp / "s", donor_dir=SOLUTION, only_new=True)
        names = sorted(p.name for p in (self.tmp / "s" / "Workflows").iterdir())
        self.assertEqual(names, [f"{info['stem']}.json", f"{info['stem']}.json.data.xml"])
        self.assertEqual(info["connection_references_kept"], ["ex_sharedoffice365_aaaa1"])
        solution = (self.tmp / "s" / "Other" / "Solution.xml").read_text()
        self.assertEqual(solution.count("<RootComponent "), 1)
        self.assertIn(info["workflow_id"], solution)
        self.assertIn("<StateCode>0</StateCode>", (self.tmp / "s" / "Workflows" / f"{info['stem']}.json.data.xml").read_text())

    def test_the_donor_tree_is_never_written(self):
        before = tree(SOLUTION)
        flows.stage_solution(self.flow(), self.tmp / "s", donor_dir=SOLUTION, only_new=True)
        flows.stage_in_place(flows.with_retry_policy(donor(), ["Lookup"]), TAG, self.tmp / "p", donor_dir=SOLUTION)
        self.assertEqual(tree(SOLUTION), before)

    def test_stage_in_place_same_as_source(self):
        wf = flows.with_retry_policy(donor(), ["Lookup"])
        a = flows.stage_in_place(wf, TAG, self.tmp / "m", donor_dir=SOLUTION)
        b = ref.stage_in_place(wf, TAG, self.tmp / "r", donor_dir=SOLUTION)
        self.assertEqual(a, b)
        self.assertEqual(tree(self.tmp / "m"), tree(self.tmp / "r"))
        self.assertEqual(a["workflow_id"], "11111111-2222-4333-8444-555555555555")
        self.assertEqual(a["state_code"], 1)
        self.assertEqual(a["connection_references_kept"],
                         ["ex_sharedoffice365_aaaa1", "ex_sharedonedriveforbusiness_bbbb2"])

    def test_stage_in_place_refuses(self):
        with self.assertRaises(ValueError):
            flows.stage_in_place(donor(), "Nothing-0000", self.tmp / "x", donor_dir=SOLUTION)
        wf = donor()
        wf["properties"]["connectionReferences"]["shared_sharepointonline"] = {
            "connection": {"connectionReferenceLogicalName": "ex_not_declared"}, "api": {"name": "shared_sharepointonline"}}
        with self.assertRaises(ValueError):
            flows.stage_in_place(wf, TAG, self.tmp / "y", donor_dir=SOLUTION)


class FolderId(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRclone()
        (self.fake.remote / "Example" / "bridge" / "outbox").mkdir(parents=True)

    def tearDown(self):
        self.fake.close()

    def test_resolves_like_source(self):
        mine = flows.resolve_folder_id("remote:Example/bridge/outbox")
        self.assertEqual(mine, "b!exampledrive.01ITEMOUTBOX")
        self.assertEqual(mine, ref.resolve_folder_id("remote:Example/bridge/outbox"))

    def test_absent_folder(self):
        for fn in (flows.resolve_folder_id, ref.resolve_folder_id):
            with self.assertRaises(ValueError):
                fn("remote:Example/bridge/nothing")

    def test_named_binary(self):
        (self.fake.bindir / "rclone").rename(self.fake.bindir / "rclone-x")
        self.assertEqual(flows.resolve_folder_id("remote:Example/bridge/outbox", rclone="rclone-x"),
                         "b!exampledrive.01ITEMOUTBOX")


if __name__ == "__main__":
    unittest.main()
