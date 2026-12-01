"""Every REST route and MCP tool has a state in docs/external-api.md (#425)."""

import asyncio
import os
import re
from pathlib import Path

os.environ.setdefault("ADMIN_PASSWORD", "test-password")

DOC = Path(__file__).resolve().parent.parent / "docs" / "external-api.md"
# Served pages and files, not an API.
NOT_API = {"/", "/<>", "/dist/<>", "/ui/<>"}


def _section() -> str:
    text = DOC.read_text(encoding="utf-8")
    return text[text.index("## Stability in 1.0") : text.index("## The `/mcp` routes")]


def _normalize(path: str) -> str:
    return re.sub(r"<[^>]*>", "<>", path)


def test_every_rest_route_has_a_state():
    from main import app

    listed = {
        _normalize(token.split(" ")[-1])
        for token in re.findall(r"`([^`]+)`", _section())
    }
    prefixes = [t[:-1] for t in listed if t.endswith("/*")]

    missing = set()
    for rule in app.url_map.iter_rules():
        path = _normalize(rule.rule)
        if path in NOT_API or path in listed:
            continue
        if any(path.startswith(p) for p in prefixes):
            continue
        # "/api/agents (all methods)" covers /api/agents/<id> too.
        if any(path.startswith(t + "/") for t in listed):
            continue
        missing.add(rule.rule)
    assert not missing


def test_every_mcp_tool_has_a_state():
    from mcp_service import main  # noqa: F401  (imports the tool modules)
    from mcp_service.core import mcp

    section = _section()
    tools = section[section.index("### MCP tools") :]
    names = {tool.name for tool in asyncio.run(mcp.list_tools())}
    assert {n for n in names if f"`{n}`" not in tools} == set()
