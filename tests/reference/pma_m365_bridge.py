"""Code of PMA's utils/m365_bridge.py, with its comments and docstrings left out (see SOURCE_COMMIT)."""
from __future__ import annotations
import logging
import shutil
import subprocess
from config import settings
logger = logging.getLogger(__name__)
RCLONE_TIMEOUT_S = 120

def rclone_bin() -> str | None:
    return shutil.which(settings.RCLONE_BIN)

def run_rclone(args: list[str], *, label: str='bridge') -> subprocess.CompletedProcess | None:
    rclone = rclone_bin()
    if not rclone:
        return None
    try:
        proc = subprocess.run([rclone, *args], capture_output=True, text=True, timeout=RCLONE_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning('%s rclone %s failed: %s', label, args[0], exc)
        return None
    if proc.returncode != 0:
        logger.warning('%s rclone %s exit %d: %s', label, args[0], proc.returncode, proc.stderr.strip()[:400])
        return None
    return proc

def rclone_ok(args: list[str], *, label: str='bridge') -> bool:
    return run_rclone(args, label=label) is not None

def rclone_lsf(remote_dir: str, *, label: str='bridge') -> set[str] | None:
    proc = run_rclone(['lsf', '--files-only', remote_dir], label=label)
    if proc is None:
        return None
    return {line.strip() for line in proc.stdout.splitlines() if line.strip()}
