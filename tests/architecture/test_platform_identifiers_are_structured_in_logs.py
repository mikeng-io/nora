"""Platform identifiers travel as attributes so the collector can hash them.

This guard checks names only. The collector masks supported identifier shapes carried by aliases.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_LEVELS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
_LOGGERS = {"log", "logger", "logging"}
_IDENTIFIER = re.compile(
    r"(?:^|_)(?:(?:conversation|chat|room|thread|sender|user|account|member|peer|"
    r"author|channel|guild|actor|recipient|target|participant|message)_id"
    r"|(?:thread|user)_fbid|jid|igid|fbid|username|phone(?:_number)?)$"
)
_ID_OWNERS = {"channel", "guild", "user"}


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _identifier(node: ast.AST) -> bool:
    if _IDENTIFIER.search(_name(node)):
        return True
    if isinstance(node, ast.Attribute):
        return node.attr == "id" and _name(node.value) in _ID_OWNERS
    if isinstance(node, ast.Subscript):
        return bool(_IDENTIFIER.search(_name(node.slice)))
    if isinstance(node, ast.Call) and len(node.args) >= 2 and _name(node.func) == "getattr":
        owner, attr = node.args[:2]
        return _name(attr) == "id" and _name(owner) in _ID_OWNERS
    return False


def test_platform_identifiers_stay_out_of_log_message_arguments():
    offenders = []
    for path in sorted((ROOT / "nora").rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text())):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            func = call.func
            if func.attr not in _LEVELS:
                continue
            logger = _name(func.value).lstrip("_")
            if logger not in _LOGGERS and not (
                isinstance(func.value, ast.Call) and _name(func.value.func) == "getLogger"
            ):
                continue
            message = [*call.args[int(func.attr == "log"):],
                       *(kw.value for kw in call.keywords if kw.arg == "msg")]
            for arg in message:
                # Literal text may describe which identifier is being recorded.
                if any(_identifier(node) for node in ast.walk(arg)
                       if not isinstance(node, ast.Constant)):
                    offenders.append(f"{path.relative_to(ROOT)}:{call.lineno}: {ast.unparse(arg)}")
    assert offenders == [], "\n".join(offenders)
