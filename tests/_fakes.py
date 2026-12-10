"""Fixtures shared by the tests: a fake rclone on PATH, and stand-ins for the PMA
modules the reference copies import (``config.settings``, ``utils.dates``)."""
import json
import os
import shutil
import sys
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path

from tests import _paths  # noqa: F401

HERE = Path(__file__).resolve().parent
SOLUTION = HERE / "fixtures" / "solution"
FIXED_NOW = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=timezone.utc)


# One settings object for the whole run: a reference copy binds it once, at import,
# and each test points it at its own folders.
SETTINGS = types.SimpleNamespace()


def install_pma_stubs(root: Path) -> types.SimpleNamespace:
    """Give the reference copies the PMA modules they import, pointed at ``root``."""
    settings = SETTINGS
    settings.__dict__.update(
        RCLONE_BIN="rclone",
        MAIL_MOVE_REMOTE_ROOT="remote:Example/bridge/moves",
        MAIL_MOVE_LOCAL_ROOT=str(root / "pma-moves"),
        MAIL_MOVE_PUSH_LIMIT=10,
        DRAFT_ATTACH_REMOTE_ROOT="remote:Example/bridge/drafts",
        DRAFT_ATTACH_LOCAL_ROOT=str(root / "pma-drafts"),
        DRAFT_ATTACH_PUSH_LIMIT=10,
    )
    config = types.ModuleType("config")
    config.settings = settings
    dates = types.ModuleType("utils.dates")
    dates.utcnow = lambda: FIXED_NOW.replace(tzinfo=None)
    dates.utcnow_iso = lambda: FIXED_NOW.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    utils = types.ModuleType("utils")
    utils.dates = dates
    sys.modules.update({"config": config, "config.settings": settings,
                        "utils": utils, "utils.dates": dates})
    return settings


class FakeRclone:
    """rclone on PATH for the life of a test, its remote a temporary folder."""

    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="pack-m365-"))
        self.remote = self.tmp / "remote"
        self.remote.mkdir()
        self.bindir = self.tmp / "bin"
        self.bindir.mkdir()
        shutil.copy(HERE / "fake_rclone.py", self.bindir / "rclone")
        (self.bindir / "rclone").chmod(0o755)
        self.log = self.tmp / "rclone.log"
        self.log.touch()
        self._saved = {k: os.environ.get(k) for k in
                       ("PATH", "FAKE_RCLONE_ROOT", "FAKE_RCLONE_LOG", "FAKE_RCLONE_FAIL")}
        os.environ["PATH"] = f"{self.bindir}{os.pathsep}{os.environ.get('PATH', '')}"
        os.environ["FAKE_RCLONE_ROOT"] = str(self.remote)
        os.environ["FAKE_RCLONE_LOG"] = str(self.log)
        os.environ.pop("FAKE_RCLONE_FAIL", None)

    def fail(self, *verbs: str) -> None:
        os.environ["FAKE_RCLONE_FAIL"] = ",".join(verbs)

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def close(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)
