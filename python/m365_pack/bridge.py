"""The OneDrive file bridge between a product and its Power Automate flows.

A product drops an *op file* in a OneDrive folder (the flow's outbox); a flow
triggered on that folder acts, deletes the op file and writes one result file to
its inbox. rclone carries the files. This module is that transport and nothing
else: it does not know what the files mean.

- ``Rclone``: run one rclone command. Failure is a value (``None`` or
  ``False``), never an exception: no binary, a revoked token and a folder that
  does not exist yet are normal states a caller counts.
- ``Ledger``: what a product has already dropped, in a JSON file written
  atomically, so a second call does not drop the same thing twice.
- ``push`` and ``status``: drop op files in order up to a limit, stopping at the
  first failure, and read back what is waiting and what each result says.

Moved from PMA's ``utils/m365_bridge.py``, ``scripts/mail_move.py`` and
``scripts/draft_attach.py`` (see tests/reference/SOURCE_COMMIT).
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

logger = logging.getLogger(__name__)

# rclone against OneDrive is a network call; one hung call must not hold a
# caller's lock for long, and the callers stop on the first failure.
RCLONE_TIMEOUT_S = 120


@dataclass
class Rclone:
    """One rclone binary, found on PATH by name (``bin``) when it is not a path."""

    bin: str = "rclone"
    timeout: int = RCLONE_TIMEOUT_S
    label: str = "bridge"

    def path(self) -> str | None:
        """Absolute path of the rclone binary, or None when it is not on PATH."""
        return shutil.which(self.bin)

    def run(self, args: list[str]) -> subprocess.CompletedProcess | None:
        """Run one rclone command. Returns the completed process on exit 0, else
        None, logged at WARNING with the verb and the first 400 chars of stderr,
        which is where a revoked token (``invalid_grant``) shows up."""
        rclone = self.path()
        if not rclone:
            return None
        try:
            proc = subprocess.run(
                [rclone, *args], capture_output=True, text=True,
                timeout=self.timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("%s rclone %s failed: %s", self.label, args[0], exc)
            return None
        if proc.returncode != 0:
            logger.warning(
                "%s rclone %s exit %d: %s",
                self.label, args[0], proc.returncode, proc.stderr.strip()[:400],
            )
            return None
        return proc

    def ok(self, args: list[str]) -> bool:
        """``run`` reduced to success or failure."""
        return self.run(args) is not None

    def lsf(self, remote_dir: str) -> set[str] | None:
        """Names of the files directly under a remote folder, or None when the
        folder cannot be listed (no binary, dead token, folder absent). An empty
        set is a real answer: the folder exists and holds nothing."""
        proc = self.run(["lsf", "--files-only", remote_dir])
        if proc is None:
            return None
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    def cat(self, remote_file: str) -> str | None:
        proc = self.run(["cat", remote_file])
        return None if proc is None else proc.stdout


class Ledger:
    """A JSON object of what was dropped, keyed by what names it. Written to a
    temporary file and renamed, so a crash never leaves half a ledger. A missing
    or unreadable file reads as empty."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, ledger: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.path)


@dataclass
class Op:
    """One op file to drop. ``key`` names it in the ledger; ``source`` is what
    rclone copies (a local path or a remote file); ``name`` is its name in the
    outbox; ``record`` is what the ledger keeps beside the time."""

    key: str
    source: str
    name: str
    record: dict = field(default_factory=dict)


def push(ops: Iterable[Op], *, remote: str, ledger: Ledger, rclone: Rclone, limit: int,
         now: Callable[[], str], dry_run: bool = False, force: bool = False,
         after: Callable[[Op], None] | None = None) -> dict:
    """Drop each op in ``<remote>/outbox`` in order, at most ``limit`` of them.

    An op whose key is in the ledger is skipped unless ``force``. The first
    failure stops the call: the rest are counted as ``remaining``. ``after`` runs
    once per op that was tried, dropped or not (to delete a staged file)."""
    seen = ledger.load()
    stats: dict = {"pushed": [], "skipped": [], "remaining": 0, "failed": None}
    for op in ops:
        if op.key in seen and not force:
            stats["skipped"].append(op.key)
            continue
        if len(stats["pushed"]) >= limit or stats["failed"]:
            stats["remaining"] += 1
            continue
        if dry_run:
            stats["pushed"].append(op.key)
            continue
        done = rclone.run(["copyto", op.source, f"{remote}/outbox/{op.name}"])
        if after is not None:
            after(op)
        if done is None:
            stats["failed"] = {"key": op.key, "name": op.name}
            stats["remaining"] += 1
            continue
        seen[op.key] = {"pushed_at": now(), **op.record}
        ledger.save(seen)
        stats["pushed"].append(op.key)
    return stats


def status(*, remote: str, rclone: Rclone, clear: bool = False) -> dict:
    """What ``<remote>/outbox`` still holds (a failed run leaves its file there)
    and each result file in ``<remote>/inbox``, parsed. ``outcome`` is the
    result's own, ``flow_error`` for a file holding ``error``, else
    ``unreadable``. ``clear`` deletes each result file that was read."""
    waiting = sorted(rclone.lsf(f"{remote}/outbox") or ())
    results = []
    for name in sorted(rclone.lsf(f"{remote}/inbox") or ()):
        text = rclone.cat(f"{remote}/inbox/{name}")
        try:
            body = json.loads(text) if text is not None else {}
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        outcome = body.get("outcome") or ("flow_error" if "error" in body else "unreadable")
        results.append({"file": name, "outcome": outcome, "body": body})
        if clear and text is not None:
            rclone.ok(["deletefile", f"{remote}/inbox/{name}"])
    return {"waiting": waiting, "results": results}
