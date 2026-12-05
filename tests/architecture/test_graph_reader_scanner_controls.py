"""Check the graph reader scan against synthetic SQL boundaries."""

import ast
from collections import Counter

import pytest

from tests.architecture.graph_reader_scan import Site, _guarded_builders, _scan, _summaries
from tests.architecture.test_graph_query_reader_allowlist import _require_equal, _require_shrink


def test_graph_reader_controls():
    source = """
from nora.infra.sql.schema import MESSAGES as ITEM
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
import sqlalchemy as sa

def direct():
    return sa.select(CLAIM.c.id)

def joined():
    c = CLAIM.alias("candidate")
    return sa.select(c.c.id).join(EDGE, c.c.id == EDGE.c.src_id)

def strings():
    query = "SELECT id " + "FROM messages"
    return sa.text(query)

def dynamic(table):
    return sa.text(f"SELECT id FROM {table}")

def quoted_dynamic(table):
    return sa.text(f'SELECT id FROM "{table}"')

def unpacked():
    head, edge = CLAIM, EDGE
    return sa.select(head.c.id).join(edge, head.c.id == edge.c.src_id)

def helper():
    candidate = direct().subquery()
    return sa.select(candidate.c.id)

def routed(name):
    table = METADATA.tables[name]
    return sa.select(table.c.unit, table.c.graph_id)

def mixed_legacy():
    return sa.select(METADATA.tables.get("claim").c.id)

def allowed_non_graph():
    return sa.select(sa.func.pg_backend_pid())

def lock_intention(conn, unit, key):
    return conn.execute(sa.update(INTENTION).where(INTENTION.c.unit == unit,
       INTENTION.c.id == key).values(state="ended"))
"""
    tree = ast.parse(source)
    detected = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert {site.symbol for site in detected} == {
        "direct",
        "joined",
        "strings",
        "dynamic",
        "quoted_dynamic",
        "unpacked",
        "helper",
        "routed",
        "mixed_legacy",
    }

    repeated = source.replace(
        "return sa.select(CLAIM.c.id)",
        "sa.select(CLAIM.c.content)\n    return sa.select(CLAIM.c.id)",
    )
    tree = ast.parse(repeated)
    added = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert sum((added - detected).values()) == 1
    with pytest.raises(AssertionError):
        _require_equal(added, detected)
    with pytest.raises(AssertionError):
        _require_equal(detected, added)
    with pytest.raises(AssertionError):
        _require_shrink(added, detected)


def test_graph_reader_controls_follow_an_exported_builder():
    provider = ast.parse("""
from nora.infra.sql.schema import MESSAGES
from sqlalchemy import select

def guarded_messages():
    return select(MESSAGES).where(graph_visible(MESSAGES))

def guarded_pair():
    first = select(MESSAGES).where(graph_visible(MESSAGES))
    return first, first.where(MESSAGES.c.is_nora == 0)
""")
    consumer = ast.parse("""
from test.provider import guarded_messages as transcript, guarded_pair
from nora.infra.sql.schema import MESSAGES as RAW_MESSAGES

async def wrapped(conn):
    return await conn.execute(transcript())

async def bound(conn):
    statement = transcript()
    return await conn.execute(statement)

async def unpacked(conn):
    select, second = guarded_pair()
    return await conn.execute(select.limit(1)), await conn.execute(second)

async def rebound(conn, alternative):
    statement = transcript()
    if alternative:
        statement = alternative
    return await conn.execute(statement)

async def literal_read(conn):
    return await conn.execute("sElEcT id FrOm mEsSaGeS")

def routed(table: sa.Table):
    clauses = [graph_visible(table)]
    return sa.select(table).where(*clauses)

def derived():
    visible = transcript().cte()
    return sa.select(visible.c.id)

def mixed():
    visible = transcript().cte()
    return sa.select(visible.c.id, RAW_MESSAGES.c.id)

""")
    resolved = _summaries("test.provider", provider, set())
    guarded: Counter[Site] = Counter()
    resolved |= _summaries("test.provider", provider, resolved)
    builders = _guarded_builders("test.provider", provider, resolved)
    sites = _scan("test.consumer", consumer, resolved, guarded=guarded, guarded_builders=builders)
    assert {site.symbol for site in sites} == {
        "bound", "derived", "literal_read", "mixed", "rebound", "routed", "unpacked", "wrapped",
    }
    assert {site.symbol for site in guarded} == {
        "bound", "derived", "routed", "unpacked", "wrapped",
    }
