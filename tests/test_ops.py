"""ops: op file names and bodies, held equal to PMA's mail_move and draft_attach."""
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests._fakes import install_pma_stubs
from m365_pack import ops

install_pma_stubs(Path(tempfile.mkdtemp(prefix="pack-m365-ops-")))  # nothing is written there
import pma_draft_attach as ref_attach  # noqa: E402
import pma_mail_move as ref_move  # noqa: E402

GOOD = ["<abc@example.org>", "<a+b#c&d%e@mail.example.com>", "<CA+x=y@example.org>"]
BAD = ["abc@example.org", "<abc>", "<a b@example.org>", "", "<a@b> <c@d>", None]


class MessageOps(unittest.TestCase):
    def test_check_message_id(self):
        for mid in GOOD:
            self.assertEqual(ops.check_message_id(mid), ref_move.check_message_id(mid))
        for mid in BAD:
            for fn in (ops.check_message_id, ref_move.check_message_id):
                with self.assertRaises(ValueError):
                    fn(mid)

    def test_name_and_body(self):
        for mid in GOOD:
            self.assertEqual(ops.message_op_name("move", mid, "20260102T030405000001"),
                             ref_move.op_name(mid, "20260102T030405000001"))
            self.assertEqual(ops.message_op_body(ref_move.SCHEMA, mid, "2026-01-02T03:04:05Z"),
                             ref_move.op_body(mid, "2026-01-02T03:04:05Z"))

    def test_name_hides_the_id(self):
        name = ops.message_op_name("tag", "<secret-local@example.org>", "s")
        self.assertNotIn("secret", name)
        self.assertRegex(name, r"^tag_[0-9a-f]{16}_s\.json$")


class AttachOps(unittest.TestCase):
    def test_same_as_source(self):
        for to, f in [("someone@example.org", "quotes/RFQ 12.pdf"), ("a.b@example.com", "X.PDF")]:
            self.assertEqual(ops.attach_op_name(to, f), ref_attach.op_name(to, f))
        self.assertEqual(ops.SEPARATOR, ref_attach.SEPARATOR)

    def test_refused_as_source_refuses(self):
        for to, f in [("two words@example.org", "a.pdf"), ("a@b", "a.docx"), ("a@b", "x~~y.pdf"),
                      ('a@b', 'say "hi".pdf'), ("a~b@example.org", "a.pdf"), ("nobody", "a.pdf")]:
            for fn in (ops.attach_op_name, ref_attach.op_name):
                with self.assertRaises(ValueError, msg=(to, f)):
                    fn(to, f)

    def test_other_suffix(self):
        self.assertEqual(ops.attach_op_name("a@b", "sheet.xlsx", suffix=".xlsx"), "a@b~~sheet.xlsx")


if __name__ == "__main__":
    unittest.main()
