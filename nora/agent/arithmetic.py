"""Arithmetic that is actually arithmetic — the evaluator behind `calculate`."""

from __future__ import annotations

import ast
from decimal import (
    ROUND_DOWN,
    ROUND_HALF_UP,
    Decimal,
    DecimalException,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)

# ---- the bounds this module owns --------------------------------------------

# Checked BEFORE `ast.parse`. The `ast` docs warn that parsing can crash the interpreter
# outright on sufficiently nested input ("stack depth limitations in Python's AST
# compiler").
MAX_EXPRESSION_CHARS = 200

# `Pow`'s exponent, per constraint 3 above. 1000 is generous by orders of
# magnitude against what this exists for — `1.05 ** 30` is thirty years of
# compound interest, `1.15 ** 1` is a service charge — while being far below
# anything that can cost real time.
MAX_POW_EXPONENT = 1000

# Every operand AND every intermediate result must satisfy `abs(value.adjusted()) <=
# this`, i.e. sit between 1e-20 and roughly 1e21. Two jobs. (a) It is the RENDER bound:
# `f"{Decimal('1E+999998'):f}"` is a megabyte of digits, and a tool result is copied
# into the model's context. (b) It keeps every value clear of the 28-digit context
# precision, so a number is never silently re-rounded behind the answer — a total that
# would be mangled is refused instead, which is the whole point of not using floats.
MAX_MAGNITUDE_DIGITS = 20

# Above this many parts, "who eats the extra cent" has stopped being a question
# anyone is asking, and the settlement string stops being readable.
MAX_SPLIT_PARTS = 1000

_CENT = Decimal("0.01")


class _RefusalError(Exception):
    """A refusal the model can act on, raised internally and never escaping."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


# ---- reading a literal without going through a float ------------------------

def _constant(node: ast.Constant, source: str) -> Decimal:
    """One numeric literal, exactly."""
    value = node.value
    if type(value) is int:
        return Decimal(value)
    if type(value) is float:
        text = ast.get_source_segment(source, node)
        try:
            return Decimal(text if text is not None else str(value))
        except DecimalException:
            raise _RefusalError(f"«{text or value}» is not a number I can work with.") from None
    # str, bytes, complex, bool, None, Ellipsis. `'a' * 3` is a real Python
    # expression and it is not arithmetic.
    raise _RefusalError(
        f"«{type(value).__name__}» is not a number. This only works on numbers."
    )


def _guard(value: Decimal) -> Decimal:
    """Refuse a value too large or too small to state honestly. See MAX_MAGNITUDE_DIGITS."""
    if not value.is_finite():
        raise _RefusalError("That does not come out to a finite number.")
    if value != 0 and abs(value.adjusted()) > MAX_MAGNITUDE_DIGITS:
        raise _RefusalError(
            "The numbers in that are too big or too small for me to give an exact "
            f"answer (over 1e{MAX_MAGNITUDE_DIGITS}). Work in smaller steps."
        )
    return value


# ---- the allowlist ---------------------------------------------------------- One
# branch per permitted node type; anything else falls to the `else`. This is the shape
# constraint 4 argues for, and the `else` is why `IfExp`, `Subscript`, `Lambda`,
# `ListComp`, `JoinedStr`, `Compare`, `BoolOp`, `NamedExpr` and every construct added to
# Python later are refused without being enumerated: they are not allowed.

def _binop(node: ast.BinOp, source: str) -> Decimal:
    left = _eval(node.left, source)
    right = _eval(node.right, source)
    op = type(node.op)

    if op is ast.Add:
        return left + right
    if op is ast.Sub:
        return left - right
    if op is ast.Mult:
        return left * right
    if op in (ast.Div, ast.FloorDiv, ast.Mod):
        # Checked HERE rather than caught afterwards. `decimal` signals a zero
        # divisor as `DivisionByZero` for `/` but as `InvalidOperation` for
        # `x % 0`, and `0/0` is `InvalidOperation` too — three different
        # signals for one thing the model needs told once, in a sentence.
        if right == 0:
            raise _RefusalError("That divides by zero, so there is no answer to give.")
        if op is ast.Div:
            return left / right
        # `//` and `%` on Decimal TRUNCATE toward zero, where Python's ints
        # floor: `Decimal(-9) // Decimal(2)` is -4 and `-9 // 2` is -5. Stated
        # because it is a real difference and this module is the only place it
        # is visible; not corrected, because truncation is what "how many whole
        # ones fit" means and that is the question these get asked.
        return left // right if op is ast.FloorDiv else left % right
    if op is ast.Pow:
        # Constraint 3. The bound is checked before the operation, not
        # inferred from whatever the ambient context's Emax happens to be.
        if abs(right) > MAX_POW_EXPONENT:
            raise _RefusalError(
                f"That exponent is too large (over {MAX_POW_EXPONENT}). Raising to a "
                "power that big has no answer I can give in a chat message."
            )
        return left**right
    raise _RefusalError(
        f"«{op.__name__}» is not arithmetic. I can only do + - * / // % and **."
    )


def _eval(node: ast.AST, source: str) -> Decimal:
    if isinstance(node, ast.Constant):
        return _guard(_constant(node, source))
    if isinstance(node, ast.BinOp):
        return _guard(_binop(node, source))
    if isinstance(node, ast.UnaryOp):
        op = type(node.op)
        if op is ast.UAdd:
            return _guard(+_eval(node.operand, source))
        if op is ast.USub:
            return _guard(-_eval(node.operand, source))
        # `not 1` and `~1`.
        raise _RefusalError(f"«{op.__name__}» is not arithmetic. I can only do + and - here.")
    raise _RefusalError(
        f"«{type(node).__name__}» is not arithmetic. Write plain numbers and "
        "brackets with + - * / // % and **, nothing else."
    )


# ---- the remainder, made visible --------------------------------------------

def _split(total: Decimal, parts: Decimal) -> dict | None:
    """Where the money went when a division does not come out evenly."""
    if parts != parts.to_integral_value() or not 2 <= parts <= MAX_SPLIT_PARTS:
        return None
    if total <= 0:
        return None
    # A total that is not itself a whole number of cents is not money, and the
    # cent-by-cent allocation below would not be honest about it.
    if total != total.quantize(_CENT, rounding=ROUND_HALF_UP):
        return None
    quotient = total / parts
    if quotient == quotient.quantize(_CENT, rounding=ROUND_HALF_UP):
        return None  # divides evenly to the cent; there is no remainder to show

    count = int(parts)
    each = quotient.quantize(_CENT, rounding=ROUND_DOWN)
    leftover = total - each * count
    # Exact by construction: `leftover` is a whole number of cents because
    # `total` is and `each * count` is.
    extra = int(leftover / _CENT)
    return {
        "parts": count,
        "each": _render(each),
        "leftover": _render(leftover),
        "settles_as": (
            f"{extra} * {_render(each + _CENT)} + {count - extra} * {_render(each)}"
        ),
    }


def _render(value: Decimal) -> str:
    """A Decimal as the model should read it."""
    return f"{value:f}"


# ---- the one public entry point ---------------------------------------------

def evaluate(expression: str) -> dict:
    """Evaluate one arithmetic expression exactly. NEVER raises."""
    if not isinstance(expression, str):
        # The model supplies this and a schema is a request, not a guarantee.
        return {"status": "refused", "expression": str(expression),
                "note": "Give me the calculation as text, like «(1200 + 285) / 6»."}
    if len(expression) > MAX_EXPRESSION_CHARS:
        return {
            "status": "refused", "expression": expression[:MAX_EXPRESSION_CHARS],
            "note": f"That is longer than {MAX_EXPRESSION_CHARS} characters. Work it "
                    "out in steps and calculate each one.",
        }

    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        # SyntaxError covers malformed input AND, on 3.13, embedded null
        # bytes; ValueError is what older versions raise for the latter. The
        # last two are the crash modes the `ast` docs warn about and
        # MAX_EXPRESSION_CHARS should already have prevented — caught anyway,
        # because "should already have" is not the same as "cannot".
        return {
            "status": "refused", "expression": expression,
            "note": "I could not read that as a calculation. Write it as a plain "
                    "expression like «(1200 + 285) / 6»: numbers, brackets, and "
                    "+ - * / // % ** only.",
        }

    try:
        # An EXPLICIT context, so the answer never depends on ambient state
        # some other part of the process left behind. prec=28 is the
        # documented default, restated rather than inherited; the three traps
        # are on by default and are restated for the same reason — with
        # DivisionByZero untrapped, `1/0` would quietly return `Infinity` and
        # this function would report it as a result.
        with localcontext() as ctx:
            ctx.prec = 28
            ctx.rounding = ROUND_HALF_UP
            for signal in (DivisionByZero, InvalidOperation, Overflow):
                ctx.traps[signal] = True
            value = _eval(tree.body, expression)
            split = None
            if isinstance(tree.body, ast.BinOp) and isinstance(tree.body.op, ast.Div):
                # Re-evaluated rather than threaded out of `_eval`: it keeps
                # `_eval` a plain recursion returning one Decimal, and the
                # cost is two extra walks of a tree that cannot exceed 200
                # characters. `(1350 * 1.1) / 7` therefore splits the total
                # the model actually meant, not just a literal.
                split = _split(_eval(tree.body.left, expression),
                               _eval(tree.body.right, expression))
    except _RefusalError as refusal:
        return {"status": "refused", "expression": expression, "note": refusal.note}
    except DecimalException:
        # `0 ** 0`, `(-1) ** 0.5`, an Overflow the explicit bounds did not
        # already catch. Legible, and never an exception into the turn.
        return {
            "status": "refused", "expression": expression,
            "note": "That calculation has no answer. Check the numbers and try a "
                    "simpler form of it.",
        }

    # Annotated because the values are not homogeneous: `split` is a nested
    # dict beside four strings, and an unannotated literal infers `dict[str, str]`
    # and then rejects it.
    out: dict = {"status": "ok", "expression": expression, "result": _render(value)}
    if split is not None:
        out["split"] = split
    else:
        rounded = value.quantize(_CENT, rounding=ROUND_HALF_UP)
        # `!=` compares VALUE, so `Decimal("297")` against `Decimal("297.00")`
        # is equal and no second number is added. A rounded figure appears
        # only where rounding actually changed something.
        if rounded != value:
            out["rounded_to_cents"] = _render(rounded)
    return out
# Retained citation: R-5
# Retained citation: DEC-24
# Retained citation: R-5
