"""Arithmetic without eval(): the expression is parsed to an AST and only numbers,
arithmetic operators and a fixed set of math functions are evaluated. Exponents and
intermediate sizes are bounded so inputs like 9**9**9 cannot exhaust CPU or memory."""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from typing import Any

from pydantic import Field

from vero.agent.tools.base import ToolArgs, ToolContext, ToolError, ToolSpec

MAX_EXPR = 300
MAX_POW = 1000
MAX_ABS = 1e100
MAX_NODES = 200

_BIN: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_FUNCS: dict[str, Callable[..., float]] = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,  # log(x) natural, log(x, base)
    "log10": math.log10,
    "log2": math.log2,
    "ln": math.log,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "min": min,
    "max": max,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _check(v: Any) -> Any:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ToolError("Result is not a number")
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        raise ToolError("Result is not a finite number")
    if abs(v) > MAX_ABS:
        raise ToolError("Number too large")
    return v


def _eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and not isinstance(node.value, bool)
    ):
        return _check(node.value)
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_POW:
            raise ToolError("Exponent too large")
        try:
            return _check(_BIN[type(node.op)](left, right))
        except (ZeroDivisionError, OverflowError, ValueError) as exc:
            raise ToolError(f"Math error: {exc}") from exc
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _check(_UNARY[type(node.op)](_eval(node.operand)))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
        and 1 <= len(node.args) <= 4
    ):
        args = [_eval(a) for a in node.args]
        try:
            return _check(_FUNCS[node.func.id](*args))
        except (ValueError, OverflowError, TypeError) as exc:
            raise ToolError(f"Math error: {exc}") from exc
    raise ToolError("Only numbers, + - * / // % **, parentheses and math functions are allowed")


def calculate(expression: str) -> int | float:
    expr = expression.strip().replace("^", "**")
    if not expr or len(expr) > MAX_EXPR:
        raise ToolError(f"Expression must be 1-{MAX_EXPR} characters")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ToolError("Could not parse the expression") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ToolError("Expression is too complex")
    result: int | float = _eval(tree)
    if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
        return int(result)
    return result


class CalcArgs(ToolArgs):
    expression: str = Field(
        min_length=1,
        max_length=MAX_EXPR,
        description="Arithmetic expression, e.g. '(3.5 + 2) * sqrt(16) / 7'. "
        "Functions: sqrt, sin, cos, tan, log, ln, log10, exp, abs, round, min, max; "
        "constants: pi, e.",
    )


async def _run(ctx: ToolContext, args: CalcArgs) -> str:
    result = calculate(args.expression)
    return (
        f"{args.expression} = {result:.12g}"
        if isinstance(result, float)
        else (f"{args.expression} = {result}")
    )


CALCULATOR = ToolSpec(
    name="calculator",
    description="Evaluate an arithmetic expression exactly. Use it instead of mental math.",
    args=CalcArgs,
    risk="safe",
    handler=_run,
    untrusted_output=False,
)
