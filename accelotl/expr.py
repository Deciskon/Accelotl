"""Parameters and arithmetic expressions of the .acc language.

Values may reference parameters as `$name` or `${name}`; the reference is replaced by
the parameter's text before evaluation (as in G4beamline). Numeric values are then
evaluated by a small, safe arithmetic evaluator (no Python eval):

  numbers, + - * / ** ^ (power) %, parentheses, unary minus,
  constants pi, e and unit factors (base units mm, MeV, ns, tesla),
  functions sqrt exp log log10 abs min max floor ceil round hypot,
  sin cos tan asin acos atan atan2 (radians) and sind cosd tand asind acosd atand atan2d (degrees).

Angles in attributes (rotations, phi ranges) are plain numbers in degrees; there are
deliberately no `deg`/`rad` constants, so an angle cannot be converted twice.
"""
import ast
import math
import re

_D = math.pi / 180.0

FUNCTIONS = {
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "log10": math.log10,
    "abs": abs, "min": min, "max": max, "floor": math.floor, "ceil": math.ceil,
    "round": round, "hypot": math.hypot,
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2,
    "sind": lambda x: math.sin(x * _D), "cosd": lambda x: math.cos(x * _D), "tand": lambda x: math.tan(x * _D),
    "asind": lambda x: math.asin(x) / _D, "acosd": lambda x: math.acos(x) / _D,
    "atand": lambda x: math.atan(x) / _D, "atan2d": lambda y, x: math.atan2(y, x) / _D,
}
CONSTANTS = {
    "pi": math.pi, "e": math.e,
    # lengths (base mm)
    "nm": 1e-6, "um": 1e-3, "mm": 1.0, "cm": 10.0, "m": 1000.0, "km": 1e6, "inch": 25.4,
    # energy / momentum (base MeV, MeV/c)
    "eV": 1e-6, "keV": 1e-3, "MeV": 1.0, "GeV": 1e3,
    # time (base ns)
    "ps": 1e-3, "ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9,
    # field (base tesla)
    "T": 1.0, "tesla": 1.0, "gauss": 1e-4,
}

_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


class ExprError(ValueError):
    pass


def fmt(x):
    """Shortest text that reads back as exactly the same float."""
    x = float(x)
    if x == 0:
        return "0"
    if x.is_integer() and abs(x) < 1e15:
        return str(int(x))
    return repr(x)


def substitute(text, params):
    """Replace $name / ${name} by the parameter's text."""
    def repl(m):
        name = m.group(1) or m.group(2)
        if name not in params:
            raise ExprError(f"unknown parameter ${name}")
        return params[name]
    for _ in range(20):   # parameters may reference parameters
        new = _REF.sub(repl, text)
        if new == text:
            return new
        text = new
    raise ExprError("parameter references nest too deeply (a cycle?)")


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _eval(node.operand)
        return v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left), _eval(node.right)
        op = node.op
        if isinstance(op, ast.Add): return a + b
        if isinstance(op, ast.Sub): return a - b
        if isinstance(op, ast.Mult): return a * b
        if isinstance(op, ast.Div):
            if b == 0: raise ExprError("division by zero")
            return a / b
        if isinstance(op, (ast.Pow, ast.BitXor)): return a ** b
        if isinstance(op, ast.Mod): return a % b
        raise ExprError("operator not allowed")
    if isinstance(node, ast.Name):
        if node.id in CONSTANTS:
            return CONSTANTS[node.id]
        raise ExprError(f"unknown name '{node.id}' (parameters need a $)")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        f = FUNCTIONS.get(node.func.id)
        if f is None:
            raise ExprError(f"unknown function '{node.func.id}'")
        try:
            return float(f(*[_eval(a) for a in node.args]))
        except (TypeError, ValueError) as e:
            raise ExprError(f"{node.func.id}(): {e}") from None
    raise ExprError("not an arithmetic expression")


def evaluate(text, params):
    """A number from an expression (after $parameter substitution)."""
    src = substitute(text, params).strip()
    if not src:
        raise ExprError("empty value")
    try:
        tree = ast.parse(src.replace("^", "**"), mode="eval")
    except SyntaxError:
        raise ExprError(f"cannot parse '{src}'") from None
    v = _eval(tree)
    if not math.isfinite(v):
        raise ExprError(f"'{src}' is not finite")
    return v


def split_top(text, sep=","):
    """Split at separators outside parentheses."""
    out, depth, cur = [], 0, []
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == sep and depth == 0:
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [s.strip() for s in out]


def vector(text, params, n=None):
    """A comma-separated list of expressions."""
    parts = [p for p in split_top(substitute(text, params))]
    if any(p == "" for p in parts):
        raise ExprError(f"empty component in '{text}'")
    vals = [evaluate(p, {}) for p in parts]
    if n is not None and len(vals) != n:
        raise ExprError(f"expected {n} comma-separated values, got {len(vals)}")
    return vals


_ROT = re.compile(r"^([XYZxyz])\s*\((.*)\)$", re.S)


def rotation_ops(text, params):
    """'X(a),Y(b),...' (degrees) -> [('X', a), ('Y', b), ...]; '' or '0' -> []."""
    s = substitute(text, params).strip()
    if s in ("", "0", "none"):
        return []
    ops = []
    for item in split_top(s):
        m = _ROT.match(item)
        if not m:
            raise ExprError(f"rotation item '{item}' is not X(angle), Y(angle) or Z(angle)")
        ops.append((m.group(1).upper(), evaluate(m.group(2), {})))
    return ops


def evaluate_param(text, params):
    """A parameter's stored text: the number if it evaluates, else the substituted string. A bare name stays text even
    if it is also a constant (`param u=cm`, `param p=e`), so it works as a name (units=$u); in a number it still
    evaluates where it is used (length=$L with L=cm is 10)."""
    s = substitute(text, params)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s.strip()):
        return s.strip()
    try:
        return fmt(evaluate(s, {}))
    except ExprError:
        return s
