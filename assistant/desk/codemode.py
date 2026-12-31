"""Opt-in Code Mode for the desk: a small restricted Python tool runner.

Enabled only when the owner sets config.json ``"code_mode": true`` (or
CERYS_CODE_MODE=1). Imported lazily only on execute calls; zero startup cost.

Security model (a Python batch tool, not a general JS/OS sandbox):
  * parsed AST is whitelisted — no imports, attributes, lambdas, functions,
    classes, with/try/raise/delete/async/yield, or names starting with "_";
  * only a small safe builtin set + call_tool/call_tools/to_json/from_json;
  * range() is bounded and sys.settrace caps lines/time; tool calls capped;
  * every nested call goes back through the session Safety layer and
    confirmation path (plan mode/read-only attachments/hard floor apply);
  * nested execute/ask_user/subagent tools are refused (no recursion/UI traps).
"""

from __future__ import annotations

import ast
import json
import sys
import time

MAX_CODE_CHARS = 8000
MAX_TOOL_CALLS = 50
MAX_LINE_EVENTS = 120_000
TIMEOUT_S = 20.0
MAX_RANGE_ITERS = 20_000
MAX_WORKERS = 8
MAX_RESULT_CHARS = 12_000

_FORBIDDEN_NAMES = {
    "eval", "exec", "compile", "open", "__import__", "globals", "locals",
    "vars", "dir", "getattr", "setattr", "delattr", "input", "breakpoint",
    "exit", "quit", "help", "type", "object", "super", "memoryview",
    "bytearray", "bytes",
}

_ALLOWED_NODES = {
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.If,
    ast.Break, ast.Continue, ast.Pass, ast.Constant, ast.Name, ast.Load,
    ast.Store, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Subscript,
    ast.Slice, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Call, ast.keyword, ast.ListComp, ast.DictComp, ast.SetComp,
    ast.GeneratorExp, ast.comprehension, ast.JoinedStr, ast.FormattedValue,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Is, ast.IsNot, ast.And, ast.Or, ast.Not, ast.UAdd, ast.USub,
    ast.Invert,
}


class _Validator(ast.NodeVisitor):
    def generic_visit(self, node):
        if type(node) not in _ALLOWED_NODES:
            raise ValueError(f"syntax not allowed in execute: {type(node).__name__}")
        super().generic_visit(node)

    def visit_Name(self, node):
        if node.id.startswith("_") or node.id in _FORBIDDEN_NAMES:
            raise ValueError(f"name not allowed in execute: {node.id!r}")

    def visit_Call(self, node):
        if not isinstance(node.func, ast.Name):
            raise ValueError("only direct function calls are allowed in execute")
        for kw in node.keywords:
            if kw.arg is None:
                raise ValueError("**kwargs is not allowed in execute")
        self.generic_visit(node)


class _BoundOps(ast.NodeTransformer):
    """Replace unbounded operators with checked helpers (runs after validation)."""
    _NAMES = {ast.Pow: "_cerys_pow", ast.LShift: "_cerys_lshift", ast.RShift: "_cerys_rshift", ast.Mult: "_cerys_mult"}

    def visit_BinOp(self, node):
        self.generic_visit(node)
        name = self._NAMES.get(type(node.op))
        if not name:
            return node
        call = ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=[node.left, node.right], keywords=[])
        return ast.copy_location(call, node)


def _validate_tree(tree) -> None:
    _Validator().visit(tree)
    tree.body = [_BoundOps().visit(stmt) for stmt in tree.body]
    ast.fix_missing_locations(tree)


_BIT_CAP = 8192
_SEQ_CAP = 200_000


def _cerys_pow(a, b):
    if isinstance(a, int) and isinstance(b, int):
        if b >= 0 and abs(a) > 1 and b * max(1, abs(a).bit_length()) > _BIT_CAP:
            raise OverflowError("exponent too large in execute")
        if b < 0 and not a:
            raise ZeroDivisionError("0 cannot be raised to a negative power")
        return a ** b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if abs(b) > 10_000:
            raise OverflowError("exponent too large in execute")
        return a ** b
    raise TypeError("unsupported operands for **")


def _cerys_lshift(a, b):
    if not isinstance(a, int) or not isinstance(b, int) or b < 0:
        raise TypeError("shift needs non-negative integers")
    if b > _BIT_CAP or abs(a).bit_length() + b > _BIT_CAP:
        raise OverflowError("shift too large in execute")
    return a << b


def _cerys_rshift(a, b):
    if not isinstance(a, int) or not isinstance(b, int) or b < 0:
        raise TypeError("shift needs non-negative integers")
    if b > _BIT_CAP:
        raise OverflowError("shift too large in execute")
    return a >> b


def _cerys_mult(a, b):
    if isinstance(a, int) and isinstance(b, int):
        if abs(a).bit_length() + abs(b).bit_length() > _BIT_CAP:
            raise OverflowError("number too large in execute")
        return a * b
    if isinstance(a, (str, bytes, list, tuple, dict, set)) and isinstance(b, int):
        if abs(b) * max(1, len(a)) > _SEQ_CAP:
            raise OverflowError("repeated value too large in execute")
        return a * b
    if isinstance(b, (str, bytes, list, tuple, dict, set)) and isinstance(a, int):
        if abs(a) * max(1, len(b)) > _SEQ_CAP:
            raise OverflowError("repeated value too large in execute")
        return b * a
    return a * b


def _safe_range(*args):
    try:
        r = range(*args)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc
    if len(r) > MAX_RANGE_ITERS:
        raise RuntimeError(f"range too large in execute (max {MAX_RANGE_ITERS} iterations)")
    return r


def _to_json_action(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _format_result(value) -> str:
    if value is None:
        return "(no result)"
    if isinstance(value, str):
        out = value
    else:
        try:
            out = json.dumps(value, ensure_ascii=False, sort_keys=False)
        except (TypeError, ValueError):
            out = str(value)
    if len(out) > MAX_RESULT_CHARS:
        out = out[:MAX_RESULT_CHARS] + "\n[...result truncated]"
    return out


def _normalize_call(item) -> tuple[str, dict]:
    if isinstance(item, dict):
        name = item.get("tool") or item.get("name")
        args = item.get("args", item.get("arguments", {}))
    elif isinstance(item, (list, tuple)) and len(item) == 2:
        name, args = item
    else:
        raise ValueError("each call must be {'tool': name, 'args': {...}} or [name, args]")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("tool name must be a non-empty string")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("tool args must be an object")
    return name.strip(), dict(args)


def run(code: str, invoke, parallel_safe=None) -> str:
    """Run restricted Python calling ``invoke(name, args, allow_confirm=...)``."""
    code = str(code or "")
    if not code.strip():
        return "Error: empty code"
    if len(code) > MAX_CODE_CHARS:
        return f"Error: code too long (max {MAX_CODE_CHARS} chars)"
    try:
        tree = ast.parse(code, "<execute>", "exec")
        _validate_tree(tree)
    except SyntaxError as exc:
        return f"Error: SyntaxError: {exc.msg} (line {exc.lineno})"
    except ValueError as exc:
        return f"Error: {exc}"

    counter = {"calls": 0}
    deadline = time.monotonic() + TIMEOUT_S

    def _count_calls(n: int) -> None:
        counter["calls"] += n
        if counter["calls"] > MAX_TOOL_CALLS:
            raise RuntimeError(f"too many tool calls in execute (max {MAX_TOOL_CALLS})")

    def call_tool(name, args=None):
        name, args = _normalize_call({"tool": name, "args": args})
        _count_calls(1)
        return str(invoke(name, args, allow_confirm=True))

    def call_tools(calls, max_workers=4):
        if not isinstance(calls, (list, tuple)):
            raise ValueError("call_tools expects a list of calls")
        normalized = [_normalize_call(item) for item in calls]
        _count_calls(len(normalized))
        if not normalized:
            return []
        try:
            workers = int(max_workers)
        except (TypeError, ValueError):
            workers = 4
        workers = max(1, min(MAX_WORKERS, workers))
        all_safe = parallel_safe is not None and all(
            parallel_safe(name, args) for name, args in normalized)
        if len(normalized) == 1 or workers <= 1 or not all_safe:
            return [str(invoke(name, args, allow_confirm=True))
                    for name, args in normalized]
        from concurrent.futures import ThreadPoolExecutor

        def one(name, args):
            try:
                return str(invoke(name, args, allow_confirm=False))
            except Exception as exc:
                return f"Tool error: {exc}"

        with ThreadPoolExecutor(max_workers=min(workers, len(normalized)),
                                thread_name_prefix="codemode") as pool:
            futures = [pool.submit(one, name, args) for name, args in normalized]
            return [str(f.result()) for f in futures]

    safe_builtins = {
        "len": len, "str": str, "int": int, "float": float, "bool": bool,
        "list": list, "dict": dict, "tuple": tuple, "set": set,
        "sorted": sorted, "min": min, "max": max, "sum": sum, "abs": abs,
        "round": round, "enumerate": enumerate, "zip": zip, "reversed": reversed,
        "range": _safe_range,
        "to_json": _to_json_action,
        "from_json": lambda text: json.loads(text),
        "_cerys_pow": _cerys_pow,
        "_cerys_lshift": _cerys_lshift,
        "_cerys_rshift": _cerys_rshift,
        "_cerys_mult": _cerys_mult,
    }
    env = {
        "__builtins__": safe_builtins,
        "call_tool": call_tool,
        "call_tools": call_tools,
        "result": None,
    }

    last_expr = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last_expr = tree.body.pop()
    line_count = [0]

    def tracer(frame, event, arg):
        if frame.f_code.co_filename != "<execute>":
            return None
        if event == "line":
            line_count[0] += 1
            if line_count[0] > MAX_LINE_EVENTS:
                raise RuntimeError("execute script exceeded its step limit")
            if line_count[0] % 512 == 0 and time.monotonic() > deadline:
                raise TimeoutError(f"execute script exceeded {TIMEOUT_S:.0f}s")
        return tracer

    previous_trace = sys.gettrace()
    sys.settrace(tracer)
    try:
        if tree.body:
            exec(compile(tree, "<execute>", "exec"), env, env)
        value = env.get("result")
        if last_expr is not None:
            expr_tree = ast.Expression(last_expr.value)
            expr_tree = ast.fix_missing_locations(expr_tree)
            last_value = eval(compile(expr_tree, "<execute>", "eval"), env, env)
            if last_value is not None:
                value = last_value
        return _format_result(value)
    except Exception as exc:
        return f"Error: {type(exc).__name__}: {exc}"
    finally:
        sys.settrace(previous_trace)
