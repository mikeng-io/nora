"""Census of the outbound families and where isolation admits or refuses them."""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "nora"

# Imports alone cannot establish that traffic takes a seam. The subject
# integration tests drive the dynamic HTTP clients through the actual guard.
SEAMS = {
    "aiohttp": "per-request middleware: URL-world HTTP, bound HTTP and WebSocket upgrades, "
               "admitted embedder; unbound WebSocket upgrades are refused",
    "httpx": "sync and async send seam: URL world, bound HTTP, admitted gateway",
    "httpx2": "sync and async send seam before the native transport: same policy as httpx",
    "openai": "httpx or httpx2 send seam for the model and media SDK",
    "strands": "OpenAI client send seam; MCP HTTP uses httpx, MCP stdio is refused",
    "discord": "aiohttp for direct REST and Gateway; voice sockets require isolation",
    "redis": "socket guard admits only the case's Redis Unix socket",
    "sqlalchemy": "case database DSN and socket guard for the asyncpg transport",
    "asyncpg": "the change listener's one connection to the engine's own database DSN; "
               "the socket guard as for sqlalchemy, and no subject opens the public door",
    "socket": "owned and admitted DNS/connect/send only",
    "ssl": "TLS handshakes and writes over the guarded socket",
    "urllib.request": "Life360 collector runs outside the subject; socket guard refuses egress",
    "boto3": "config's S3 endpoint or AWS region; subject uses its workdir blob store",
    "botocore": "config's S3 endpoint or AWS region; subject uses its workdir blob store",
    "urllib3": "no client: the errors that botocore lets through while an answer streams",
    "yt_dlp": "Discord music; socket and subprocess guards refuse isolation escapes",
    "opentelemetry.exporter.otlp.proto.http.trace_exporter": (
        "production OTLP is outside the subject; trials capture spans locally"
    ),
    "requests": "the trace exporter's signature on AWS; outside the subject, as the exporter",
    "sentry_sdk": "production error reporting is outside subject composition",
}

LOCAL_LIBRARIES = {
    "PIL", "alembic", "cryptography", "jsonschema", "jwt", "multidict", "mypy_boto3_s3",
    "nora", "opentelemetry", "pgvector", "prometheus_client", "pydantic", "pydantic_core",
    "pypdf", "structlog", "tomlkit", "typing_extensions", "yaml", "yarl",
}
NETWORK_STDLIB = {
    "ftplib", "http.client", "imaplib", "nntplib", "poplib", "smtplib", "socket",
    "ssl", "telnetlib", "urllib.request", "xmlrpc.client",
}
def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module
            yield from (f"{node.module}.{item.name}" for item in node.names)


def _family(module):
    for prefix in sorted(NETWORK_STDLIB | set(SEAMS), key=len, reverse=True):
        if module == prefix or module.startswith(prefix + "."):
            return prefix
    root = module.split(".", 1)[0]
    if root not in sys.stdlib_module_names | LOCAL_LIBRARIES:
        return root
    return None


def test_outbound_clients_route_through_egress():
    observed = {}
    for path in sorted(ROOT.rglob("*.py")):
        for module in _imports(ast.parse(path.read_bytes())):
            if (family := _family(module)) is not None:
                observed.setdefault(family, set()).add(str(path.relative_to(ROOT)))
    assert not (observed.keys() - SEAMS.keys()), {
        family: sorted(observed[family]) for family in observed.keys() - SEAMS.keys()
    }
    assert observed.keys() == SEAMS.keys()
