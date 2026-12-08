"""Shared helpers for the offline security PoC scripts.

Every PoC is self-contained and safe: temporary directories only, fake
credentials, no network (loopback only for the Telegram webhook receiver) and
no live Telegram/Anthropic access.

Exit status convention: 0 = remediated/mitigated (attack did NOT succeed),
1 = vulnerable (attack reproduced), 2 = harness error.

Run against a source tree with ``PYTHONPATH=<tree> python <poc>.py``; the
default is the current working directory's repository (see ``run_all.sh``).
"""

import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import List

logging.disable(logging.CRITICAL)  # keep PoC output to the evidence lines

FAKE_TOKEN = "123456:POC-FAKE-TOKEN-not-a-real-credential"


def tree_root() -> Path:
    """Directory the ``src`` package is imported from."""
    import src

    return Path(src.__file__).resolve().parent.parent


def tmpdir(prefix: str = "poc-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix)).resolve()


def verdict(vulnerable: bool, detail: str, evidence: List[str] = ()) -> None:
    """Print the machine-readable verdict and exit with the matching status."""
    print("  tree:", tree_root())
    for line in evidence:
        print("  evidence:", line)
    print(f"VERDICT: {'VULNERABLE' if vulnerable else 'MITIGATED'} - {detail}")
    sys.stdout.flush()
    # Skip interpreter teardown: PTB/tornado may leave background threads.
    os._exit(1 if vulnerable else 0)
