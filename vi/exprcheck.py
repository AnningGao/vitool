"""Validation of ``Readout`` expressions and format specifiers.

Readout expressions are authored in Python (in ``plotter.py``) but *evaluated in
the browser*, by the hand-written parser in ``vi/static/expr.js``.  This module
is the Python mirror of that grammar.  Its job is to reject a bad expression at
project load time, with a message naming the offending token, rather than
letting the project author discover it when an inspector first drags a line.

The grammar (identical to ``expr.js``)::

    expr   := term (('+' | '-') term)*
    term   := unary (('*' | '/') unary)*
    unary  := '-' unary | '+' unary | power
    power  := atom ('**' unary)?          # right-associative
    atom   := NUMBER | VAR | FUNC '(' expr ')' | '(' expr ')'
    VAR    := 'x' | 'y' | 'z'
    FUNC   := 'log' | 'log10' | 'exp' | 'sqrt' | 'abs'

Anything else — attribute access, comparisons, conditionals, calls to
non-whitelisted names — is a parse error.  There is no ``eval`` and no
``new Function`` on either side.

:func:`evaluate` exists so the test suite can check both implementations against
one shared table of cases.  The running server never evaluates an expression;
that would defeat the whole point (see ``docs/adr/0001-client-owned-view-state.md``).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal, cast

__all__ = ["ExprError", "Node", "evaluate", "parse", "validate_fmt"]

FUNCTIONS: dict[str, object] = {
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sqrt": math.sqrt,
    "abs": abs,
}

# `z` is only bound inside a VGroup, where a shared redshift exists; vi.spec
# rejects an expression that uses it anywhere else.
VARIABLES = ("x", "y", "z")


class ExprError(ValueError):
    """Raised when an expression or format specifier is not valid.

    The message always names the offending token and its character offset, so a
    project author can find it in their ``plotter.py``.
    """


# --------------------------------------------------------------------------
# tokenizer
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
      (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
    | (?P<name>[A-Za-z_][A-Za-z_0-9]*)
    | (?P<op>\*\*|[-+*/()])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class _Token:
    kind: Literal["number", "name", "op", "end"]
    text: str
    pos: int


def _tokenize(src: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(src):
        if src[pos].isspace():
            pos += 1
            continue
        m = _TOKEN_RE.match(src, pos)
        if m is None:
            raise ExprError(f"unexpected character {src[pos]!r} at position {pos}")
        kind = cast(Literal["number", "name", "op"], m.lastgroup)
        tokens.append(_Token(kind, m.group(), pos))
        pos = m.end()
    tokens.append(_Token("end", "", len(src)))
    return tokens


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Node:
    """One node of a parsed expression.

    ``op`` is one of ``num``, ``var``, ``neg``, a binary operator (``+ - * / **``),
    or a whitelisted function name.  ``value`` carries the literal or variable
    name; ``args`` carries the child nodes.
    """

    op: str
    value: float | str | None = None
    args: tuple[Node, ...] = ()


class _Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        self.tokens = _tokenize(src)
        self.i = 0

    @property
    def tok(self) -> _Token:
        return self.tokens[self.i]

    def _advance(self) -> _Token:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _expect_op(self, text: str) -> None:
        if self.tok.kind != "op" or self.tok.text != text:
            raise ExprError(f"expected {text!r} at position {self.tok.pos}, found {self._what()}")
        self.i += 1

    def _what(self) -> str:
        return "end of expression" if self.tok.kind == "end" else repr(self.tok.text)

    def parse(self) -> Node:
        node = self.expr()
        if self.tok.kind != "end":
            raise ExprError(f"unexpected {self._what()} at position {self.tok.pos}")
        return node

    def expr(self) -> Node:
        node = self.term()
        while self.tok.kind == "op" and self.tok.text in ("+", "-"):
            op = self._advance().text
            node = Node(op, args=(node, self.term()))
        return node

    def term(self) -> Node:
        node = self.unary()
        while self.tok.kind == "op" and self.tok.text in ("*", "/"):
            op = self._advance().text
            node = Node(op, args=(node, self.unary()))
        return node

    def unary(self) -> Node:
        if self.tok.kind == "op" and self.tok.text in ("-", "+"):
            op = self._advance().text
            operand = self.unary()
            return operand if op == "+" else Node("neg", args=(operand,))
        return self.power()

    def power(self) -> Node:
        base = self.atom()
        if self.tok.kind == "op" and self.tok.text == "**":
            self.i += 1
            return Node("**", args=(base, self.unary()))
        return base

    def atom(self) -> Node:
        tok = self.tok
        if tok.kind == "number":
            self.i += 1
            return Node("num", value=float(tok.text))
        if tok.kind == "name":
            self.i += 1
            if tok.text in VARIABLES:
                return Node("var", value=tok.text)
            if tok.text in FUNCTIONS:
                self._expect_op("(")
                arg = self.expr()
                self._expect_op(")")
                return Node(tok.text, args=(arg,))
            allowed = ", ".join(sorted(FUNCTIONS) + list(VARIABLES))
            raise ExprError(
                f"unknown name {tok.text!r} at position {tok.pos}; allowed names are: {allowed}"
            )
        if tok.kind == "op" and tok.text == "(":
            self.i += 1
            node = self.expr()
            self._expect_op(")")
            return node
        raise ExprError(f"unexpected {self._what()} at position {tok.pos}")


def parse(expression: str) -> Node:
    """Parse ``expression`` into an AST, or raise :class:`ExprError`.

    Args:
        expression: The expression text, e.g. ``"x/1215.67 - 1"``.

    Returns:
        The root :class:`Node`.

    Raises:
        ExprError: If the expression is empty or outside the supported grammar.
    """
    if not expression.strip():
        raise ExprError("expression is empty")
    return _Parser(expression).parse()


def evaluate(
    node: Node, x: float, y: float = float("nan"), z: float = float("nan")
) -> float:
    """Evaluate a parsed expression. Test aid only — the server never calls this.

    Args:
        node: A tree returned by :func:`parse`.
        x: Value bound to the variable ``x``.
        y: Value bound to the variable ``y``.
        z: Value bound to the variable ``z``.

    Returns:
        The result as a float; ``nan`` where the maths is undefined (e.g.
        ``log`` of a negative number), matching JavaScript rather than raising.
    """
    op = node.op
    if op == "num":
        assert isinstance(node.value, float)
        return node.value
    if op == "var":
        if node.value == "x":
            return x
        return y if node.value == "y" else z
    if op == "neg":
        return -evaluate(node.args[0], x, y, z)
    if op in ("+", "-", "*", "/", "**"):
        a = evaluate(node.args[0], x, y, z)
        b = evaluate(node.args[1], x, y, z)
        try:
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                if b != 0:
                    return a / b
                # JavaScript, not Python: x/0 is +-Infinity and 0/0 is NaN.
                if a == 0 or math.isnan(a):
                    return float("nan")
                return math.copysign(math.inf, a) * math.copysign(1.0, b)
            return float(a**b)
        except (ValueError, OverflowError, ZeroDivisionError):
            return float("nan")
    arg = evaluate(node.args[0], x, y, z)
    try:
        if op == "abs":
            return abs(arg)
        if op == "log":
            return math.log(arg)
        if op == "log10":
            return math.log10(arg)
        if op == "exp":
            return math.exp(arg)
        if op == "sqrt":
            return math.sqrt(arg)
    except (ValueError, OverflowError):
        # JavaScript yields NaN/Infinity here rather than throwing; match it so
        # the two implementations agree on the shared test table.
        if op == "exp":
            return math.inf if arg > 0 else 0.0
        return float("nan")
    raise ExprError(f"unknown operator {op!r}")


# --------------------------------------------------------------------------
# format specifiers
# --------------------------------------------------------------------------

_FMT_RE = re.compile(r"^\+?(\.\d+)?[fgGeE%]$")


def validate_fmt(fmt: str) -> None:
    """Check that ``fmt`` is inside the format subset re-implemented in JavaScript.

    Supported: an optional ``+`` (always show sign), an optional ``.precision``,
    and one of the type characters ``f g G e E %``.  Python's own ``format()``
    accepts far more than this; anything the browser cannot reproduce exactly is
    rejected here so the two never disagree on a recorded number.

    Args:
        fmt: A format specifier such as ``".4g"``.

    Raises:
        ExprError: If ``fmt`` is outside the supported subset.
    """
    if not _FMT_RE.match(fmt):
        raise ExprError(
            f"unsupported format spec {fmt!r}; expected [+][.precision] followed by "
            "one of f g G e E %"
        )
