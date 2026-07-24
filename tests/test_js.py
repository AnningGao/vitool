"""Run the JavaScript test scripts under pytest, when Node is available.

The browser code is not incidental — the expression evaluator and the readout
interpolation decide what number an inspector records. Running these from
pytest means one command covers both languages; they remain runnable on their
own with ``node tests/js/test_expr.mjs``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
SCRIPTS = sorted(p.name for p in (Path(__file__).parent / "js").glob("test_*.mjs"))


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
