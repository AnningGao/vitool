"""The expression grammar, from the Python side.

``tests/js/test_expr.mjs`` runs the same table through ``vi/static/expr.js``.
Both must agree, which is the only thing keeping two hand-written parsers of one
grammar from drifting apart.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from vi.exprcheck import ExprError, evaluate, parse, validate_fmt

CASES: dict[str, Any] = json.loads((Path(__file__).parent / "expr_cases.json").read_text())


@pytest.mark.parametrize("case", CASES["valid"], ids=lambda c: c["expr"])
def test_valid_expressions_evaluate(case: dict[str, Any]) -> None:
    got = evaluate(parse(case["expr"]), case["x"], case["y"], case.get("z", float("nan")))
    assert math.isclose(got, case["expect"], rel_tol=1e-12, abs_tol=1e-12)


@pytest.mark.parametrize("source", CASES["invalid"], ids=repr)
def test_invalid_expressions_are_rejected(source: str) -> None:
    with pytest.raises(ExprError):
        parse(source)


def test_error_message_names_the_offending_token() -> None:
    with pytest.raises(ExprError, match=r"unknown name 'sin' at position 0"):
        parse("sin(x)")


@pytest.mark.parametrize("case", CASES["format"], ids=lambda c: f"{c['value']}{c['fmt']}")
def test_format_table_matches_python(case: dict[str, Any]) -> None:
    # The JS formatter is checked against these same strings, so this assertion
    # is what pins it to Python's behaviour rather than to my expectations of it.
    assert format(case["value"], case["fmt"]) == case["expect"]
    validate_fmt(case["fmt"])


@pytest.mark.parametrize("fmt", CASES["bad_format"], ids=repr)
def test_unsupported_format_specs_are_rejected(fmt: str) -> None:
    with pytest.raises(ExprError):
        validate_fmt(fmt)


def test_power_is_right_associative_like_python() -> None:
    assert evaluate(parse("2**3**2"), 0.0) == 2**3**2


def test_unary_minus_binds_looser_than_power_like_python() -> None:
    assert evaluate(parse("-x**2"), 3.0) == -(3.0**2)
