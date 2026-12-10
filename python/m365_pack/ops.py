"""The names and bodies of op files the bridge's flows read.

A flow triggered on a OneDrive folder sees an op file's name and its body. Both
are checked here before anything is dropped, for the same reasons the flow
refuses them, so a bad op is refused on the product's side and never reaches
Microsoft.

Moved from PMA's ``scripts/mail_move.py`` and ``scripts/draft_attach.py`` (see
tests/reference/SOURCE_COMMIT).
"""

from __future__ import annotations

import hashlib
import json
import os
import re

# A Message-ID as the header carries it: one <local@domain>, no space.
_MESSAGE_ID = re.compile(r"^<[^\s<>]+@[^\s<>]+>$")
# A single plain address, with nothing that could break out of a file name or JSON.
_ADDRESS = re.compile(r"^[^\s@~\"]+@[^\s@~\"]+$")
SEPARATOR = "~~"


def check_message_id(message_id: str) -> str:
    """A Message-ID as the header carries it: one ``<local@domain>``, no space."""
    if not _MESSAGE_ID.match(message_id or ""):
        raise ValueError(f"not a Message-ID (expected <local@domain>): {message_id!r}")
    return message_id


def message_op_name(prefix: str, message_id: str, stamp: str) -> str:
    """``<prefix>_<sha1(message_id)[:16]>_<stamp>.json``: names one message's op
    without carrying the Message-ID itself in the file name."""
    digest = hashlib.sha1(check_message_id(message_id).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}_{stamp}.json"


def message_op_body(schema: str, message_id: str, queued_at: str) -> str:
    """The body a message op carries: its schema tag, the Message-ID, when it was queued."""
    return json.dumps({"schema": schema, "message_id": check_message_id(message_id),
                       "queued_at": queued_at}, indent=1) + "\n"


def attach_op_name(to: str, filename: str, *, suffix: str = ".pdf") -> str:
    """``<address>~~<file name>``: an op whose name is the flow's whole input.

    Refused for the same reasons the flow refuses it: one separator, the one
    file type the flow takes, and no quote to break out of the attachment's JSON."""
    if not _ADDRESS.match(to):
        raise ValueError(f"not a single plain address: {to!r}")
    base = os.path.basename(filename)
    if not base.lower().endswith(suffix):
        raise ValueError(f"only {suffix} files: {base!r}")
    if SEPARATOR in base or '"' in base:
        raise ValueError(f"a name with {SEPARATOR!r} or a quote cannot be an op name: {base!r}")
    return f"{to}{SEPARATOR}{base}"
