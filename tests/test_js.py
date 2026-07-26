"""Run the JavaScript test scripts under pytest, when Node is available.

The browser code is not incidental — the expression evaluator and the readout
interpolation decide what number an inspector records. Running these from
pytest means one command covers both languages; they remain runnable on their
own with ``node tests/js/test_expr.mjs``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
SCRIPTS = sorted(p.name for p in (Path(__file__).parent / "js").glob("test_*.mjs"))


def test_the_heartbeat_interval_fits_inside_the_lease_grace() -> None:
    """A constant in the browser and a default in Python have to agree.

    Nothing links them, and getting it wrong is invisible until an inspector
    loses a batch they were working on. The page must get several pings into the
    grace window even when the tab is in the background, where browsers throttle
    timers to roughly one a minute.
    """
    from vi.config import BatchConfig

    source = (Path(__file__).parents[1] / "vi" / "static" / "app.js").read_text()
    match = re.search(r"const PING_MS = (\d+);", source)
    assert match is not None, "PING_MS is gone or renamed; this check is now blind"
    ping_seconds = int(match.group(1)) / 1000

    grace = BatchConfig().lease_grace_seconds
    assert ping_seconds * 3 <= grace, f"a {ping_seconds}s ping is too slow for a {grace}s grace"
    assert grace > 60, "a backgrounded tab pings about once a minute at best"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("script", SCRIPTS)
def test_javascript_suite(script: str) -> None:
    assert NODE is not None
    result = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / script)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
