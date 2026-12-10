#!/usr/bin/env python3
"""A stand-in for rclone in the tests. ``remote:path`` is ``$FAKE_RCLONE_ROOT/path``.

It knows the verbs the pack uses: lsjson --dirs-only, lsf [--files-only], copyto,
cat and deletefile. Each call is appended to ``$FAKE_RCLONE_LOG``. A verb named in
``$FAKE_RCLONE_FAIL`` exits 1 with an rclone-like message.
"""
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(os.environ["FAKE_RCLONE_ROOT"])


def local(arg: str) -> Path:
    if ":" in arg and not arg.startswith("/"):
        return ROOT / arg.split(":", 1)[1].strip("/")
    return Path(arg)


def main(argv):
    with open(os.environ["FAKE_RCLONE_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    verb, args = argv[0], [a for a in argv[1:] if not a.startswith("--")]
    if verb in os.environ.get("FAKE_RCLONE_FAIL", "").split(","):
        sys.stderr.write("Failed to %s: invalid_grant\n" % verb)
        return 1
    if verb == "lsjson":
        folder = local(args[0])
        if not folder.is_dir():
            sys.stderr.write("directory not found\n")
            return 3
        out = [{"Name": p.name, "IsDir": True, "ID": "b!exampledrive#01ITEM" + p.name.upper()}
               for p in sorted(folder.iterdir()) if p.is_dir()]
        print(json.dumps(out))
        return 0
    if verb == "lsf":
        folder = local(args[0])
        if not folder.is_dir():
            sys.stderr.write("directory not found\n")
            return 3
        for p in sorted(folder.iterdir()):
            if p.is_file():
                print(p.name)
        return 0
    if verb == "copyto":
        dest = local(args[1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local(args[0]), dest)
        return 0
    if verb == "cat":
        sys.stdout.write(local(args[0]).read_text(encoding="utf-8"))
        return 0
    if verb == "deletefile":
        local(args[0]).unlink()
        return 0
    sys.stderr.write("unknown verb %s\n" % verb)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
