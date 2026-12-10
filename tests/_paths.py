import logging
logging.getLogger().addHandler(logging.NullHandler())  # the bridge logs the failures the tests cause on purpose
"""Puts the pack's python/ and the reference excerpts on the path for the tests."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "python"), os.path.join(HERE, "reference")):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True
