"""Stdlib-only client for `nora get <collection> [id]` discovered from `/v1/contract`."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, TextIO

CONTRACT_PATH = "/v1/contract"
DEFAULT_TIMEOUT_SECONDS = 10.0

EXIT_OK = 0
EXIT_NOTHING_FOUND = 1
EXIT_WRONG_USE = 2
EXIT_UNAVAILABLE = 3
EXIT_NOT_SIGNED_IN = 4


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP redirect so bearer credentials never leave the configured address."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _validated_origin(base_url: str) -> tuple[str, str] | None:
    """Return `(scheme, netloc)` for a valid http/https address, else None."""
    try:
        parsed = urllib.parse.urlsplit(base_url)
        _ = parsed.port  # raises on a port that is no number
    except ValueError:
        return None
    if any(char.isspace() for char in base_url):
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return None
    return parsed.scheme, parsed.netloc


def _same_origin_url(scheme: str, netloc: str, path: str) -> str | None:
    """Build a request URL only when `path` is a safe origin-relative path."""
    if not path.startswith("/") or path.startswith("//"):
        return None
    candidate = f"{scheme}://{netloc}{path}"
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme != scheme or parsed.netloc != netloc:
        return None
    return candidate


def _http_get_json(
    url: str,
    *,
    token: str,
    timeout_seconds: float,
) -> tuple[int | None, Any, str | None]:
    """Fetch JSON over HTTP without following redirects or using ambient proxies."""
    if not url.startswith(("http://", "https://")):
        return None, None, "unsupported scheme"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    req = urllib.request.Request(  # noqa: S310 — scheme restricted to http/https above
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read().decode("utf-8")
        except Exception:  # noqa: BLE001 — unreadable error body still reports HTTP status
            raw = ""
        if 300 <= status < 400:
            return status, None, "redirect refused"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return None, None, str(reason)

    if not raw.strip():
        return status, None, None
    try:
        return status, json.loads(raw), None
    except json.JSONDecodeError:
        return status, None, "non-JSON response"


def _discover_collection(
    contract: dict[str, Any],
    stable_name: str,
) -> tuple[str | None, str | None, list[str]]:
    """Find list and one-item path templates by `x-nora-name` in the contract document."""
    paths = contract.get("paths")
    if not isinstance(paths, dict):
        return None, None, []
    list_path: str | None = None
    item_path: str | None = None
    available: set[str] = set()
    for path, methods in paths.items():
        if not isinstance(path, str) or not isinstance(methods, dict):
            continue
        op = methods.get("get")
        if not isinstance(op, dict):
            continue
        name = op.get("x-nora-name")
        if not isinstance(name, str) or not name:
            continue
        available.add(name)
        if name != stable_name:
            continue
        kind = op.get("x-nora-kind")
        if kind == "list":
            list_path = path
        elif kind == "item":
            item_path = path
    return list_path, item_path, sorted(available)


def _format_cell(value: Any) -> str:
    """Format one field value for plain-text table output."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def format_table(payload: Any) -> str:
    """Render a page payload or single item mapping as a plain column-aligned table."""
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        rows = payload["items"]
    elif isinstance(payload, dict):
        rows = [payload]
    elif payload is None:
        return ""
    else:
        return f"{payload}\n"

    if not rows:
        return "(no items)\n"
    if not all(isinstance(row, dict) for row in rows):
        return "\n".join(_format_cell(row) for row in rows) + "\n"

    columns: list[str] = []
    for row in rows:
        for key in row:
            key_str = str(key)
            if key_str not in columns:
                columns.append(key_str)
    if not columns:
        return "(no fields)\n"

    rendered_rows = [[_format_cell(row.get(col)) for col in columns] for row in rows]
    widths = [
        max(len(col), *(len(r[idx]) for r in rendered_rows))
        for idx, col in enumerate(columns)
    ]
    lines = ["  ".join(col.ljust(widths[idx]) for idx, col in enumerate(columns)).rstrip()]
    for rendered in rendered_rows:
        lines.append(
            "  ".join(cell.ljust(widths[idx]) for idx, cell in enumerate(rendered)).rstrip(),
        )
    return "\n".join(lines) + "\n"


def _handle_read_response(
    *,
    status: int | None,
    body: Any,
    err_reason: str | None,
    base_url: str,
    collection: str,
    item_id: str | None,
    as_json: bool,
    out: TextIO,
    err: TextIO,
    refused: str,
) -> int:
    """Emit stdout/stderr and map a collection read response to the CLI exit code."""
    if status == 401:
        err.write(refused)
        return EXIT_NOT_SIGNED_IN
    if status == 404:
        err.write(
            f"nothing found: {collection!r} is not available to this credential or "
            "does not exist\n",
        )
        return EXIT_NOTHING_FOUND
    if status in {200, 503} and isinstance(body, dict) and "outcome" in body:
        outcome = body.get("outcome")
        if as_json:
            out.write(json.dumps(body, indent=2) + "\n")
        if outcome == "ok":
            if not as_json:
                out.write(format_table(body.get("payload")))
            return EXIT_OK
        if outcome == "nothing_found":
            if not as_json:
                suffix = f" ({item_id!r})" if item_id is not None else ""
                err.write(f"nothing found for {collection!r}{suffix}\n")
            return EXIT_NOTHING_FOUND
        if outcome == "unavailable":
            src = body.get("from")
            failed = src.get("failed") if isinstance(src, dict) else None
            detail = f" ({', '.join(str(x) for x in failed)})" if failed else ""
            err.write(
                f"unavailable: Nora could not complete the read{detail}; "
                "check Nora's logs and retry\n",
            )
            return EXIT_UNAVAILABLE
    reason = err_reason or (f"HTTP {status}" if status is not None else "connection failed")
    err.write(
        f"unavailable: could not read {collection!r} from {base_url} ({reason}); "
        "check Nora is running and retry\n",
    )
    return EXIT_UNAVAILABLE


def run_get(
    *,
    base_url: str,
    token: str,
    collection: str,
    item_id: str | None = None,
    as_json: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    signed_in: bool = False,
) -> int:
    """Fetch `/v1/contract`, locate `collection` by stable name, read it and print the answer.
    `signed_in` says the token is this device's sign-in rather than the operator credential."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    if not token:
        err.write(
            "not signed in: NORA_OPERATOR_TOKEN is unset; set it in the environment "
            "or secret.toml and restart Nora to open the private API door\n",
        )
        return EXIT_NOT_SIGNED_IN

    origin = _validated_origin(base_url)
    if origin is None:
        err.write(
            f"wrong use: invalid API address {base_url!r}; "
            "pass an http(s)://host:port address\n",
        )
        return EXIT_WRONG_USE

    if not collection.strip():
        err.write("wrong use: pass a collection name, for example 'nora get health'\n")
        return EXIT_WRONG_USE

    if signed_in:
        err.write("using this device's sign-in\n")
        refused = (f"not signed in: the sign-in at {base_url} was refused; "
                   f"run 'nora login {base_url}'\n")
    else:
        err.write("using operator credential\n")
        refused = ("not signed in: operator credential rejected; check NORA_OPERATOR_TOKEN "
                   "matches Nora's running process\n")

    scheme, netloc = origin
    contract_url = _same_origin_url(scheme, netloc, CONTRACT_PATH)
    if contract_url is None:
        err.write("unavailable: could not construct contract URL\n")
        return EXIT_UNAVAILABLE

    status, contract_body, err_reason = _http_get_json(
        contract_url, token=token, timeout_seconds=timeout_seconds,
    )
    if status == 401:
        err.write(refused)
        return EXIT_NOT_SIGNED_IN
    if status != 200 or not isinstance(contract_body, dict):
        reason = err_reason or (f"HTTP {status}" if status is not None else "connection failed")
        err.write(
            f"unavailable: could not reach Nora at {base_url} ({reason}); "
            "check that Nora is running with NORA_OPERATOR_TOKEN set\n",
        )
        return EXIT_UNAVAILABLE

    list_path, item_path, available = _discover_collection(contract_body, collection)
    if collection not in available:
        names = ", ".join(available) if available else "none"
        err.write(f"wrong use: unknown collection {collection!r}; available: {names}\n")
        return EXIT_WRONG_USE

    if item_id is not None:
        if not item_id.strip():
            err.write("wrong use: item id must not be blank\n")
            return EXIT_WRONG_USE
        if item_path is None:
            err.write(
                f"wrong use: collection {collection!r} does not support reading one item; "
                f"run 'nora get {collection}'\n",
            )
            return EXIT_WRONG_USE
        target_path = item_path.replace("{id}", urllib.parse.quote(item_id, safe=""))
    else:
        if list_path is None:
            err.write(f"wrong use: collection {collection!r} has no list route\n")
            return EXIT_WRONG_USE
        target_path = list_path

    target_url = _same_origin_url(scheme, netloc, target_path)
    if target_url is None:
        err.write(
            "unavailable: contract document returned an unsafe path; "
            "refusing to send credential\n",
        )
        return EXIT_UNAVAILABLE

    read_status, read_body, read_err = _http_get_json(
        target_url, token=token, timeout_seconds=timeout_seconds,
    )
    return _handle_read_response(
        status=read_status,
        body=read_body,
        err_reason=read_err,
        base_url=base_url,
        collection=collection,
        item_id=item_id,
        as_json=as_json,
        out=out,
        err=err,
        refused=refused,
    )
