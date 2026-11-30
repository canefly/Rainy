"""Every tool the MCP server offers must be explained to the AI: an API it can call but doesn't understand is useless.

How the AI is taught (src/core/instructions.md is the one source):
  * the WELCOME (everything before the first guide marker) is sent when the AI app connects. It is short on purpose:
    AI apps cut long server instructions off. It holds the overview, the non-negotiables, the tool list and the guide index.
  * the GUIDES (one per use case) are returned on demand by the `get_guide` tool.

The rule (docs/mcp-tools-and-skill.md): whenever a tool is added, changed or removed in src/core/mcp_server.py, update
instructions.md in the same change (a row in the Tools table, and the guide that says when to call it and what the
answer means), then run `python scripts/sync_mcp_skill.py`. These tests are the enforcement."""
import json
import os
import re

from src.core import mcp_server
from src.core.mcp_server import handle_mcp_request, split_instructions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTRUCTIONS = os.path.join(ROOT, "src", "core", "instructions.md")
SKILL = os.path.join(ROOT, ".agents", "skills", "knot-vo-assembly", "SKILL.md")
WELCOME_MAX_CHARS = 4500          # AI apps truncate server instructions; one long welcome hides the rules at the end
TOOL_NAME = re.compile(r"`((?:get|apply|simulate|trigger|set)_[a-z_]+)`")
TABLE_ROW = re.compile(r"^\|\s*`([a-z_-]+)`\s*\|")


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read().replace("\r\n", "\n")


def _parts():
    welcome, guides = split_instructions(_read(INSTRUCTIONS))
    return welcome, guides


def _section_rows(text, heading):
    """Names in the first column of the table under `## heading`."""
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line[3:].strip().lower().startswith(heading)
            continue
        m = TABLE_ROW.match(line)
        if inside and m:
            out.append(m.group(1))
    return out


def _call(name, args, rid=1):
    resp = handle_mcp_request({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})
    return resp["result"]["isError"], json.loads(resp["result"]["content"][0]["text"])


# -- the copies are exact ---------------------------------------------------------------------------------------------
def test_the_skill_is_an_exact_copy_of_the_instructions():
    """Edit instructions.md, then run `python scripts/sync_mcp_skill.py`."""
    skill = _read(SKILL)
    assert skill.startswith("---\nname: knot-vo-assembly\n")
    body = skill.split("\n---\n", 1)[1].lstrip("\n")
    assert body == _read(INSTRUCTIONS), "SKILL.md is out of date: run python scripts/sync_mcp_skill.py"


def test_the_built_in_fallback_is_an_exact_copy_of_the_instructions():
    assert mcp_server._FALLBACK_INSTRUCTIONS.replace("\r\n", "\n") == _read(INSTRUCTIONS), \
        "mcp_server.py fallback is out of date: run python scripts/sync_mcp_skill.py"


# -- every tool is explained ------------------------------------------------------------------------------------------
def test_the_tools_table_lists_exactly_the_mcp_tools():
    """A tool missing from the table is invisible to the AI; a stale row sends it to call something that isn't there."""
    welcome, _ = _parts()
    assert set(_section_rows(welcome, "tools")) == {t["name"] for t in mcp_server.MCP_TOOLS}


def test_every_tool_has_a_description_and_is_explained_where_it_is_used():
    welcome, guides = _parts()
    prose = "\n".join(l for l in ([welcome] + [g["text"] for g in guides.values()])
                      for l in l.splitlines() if not TABLE_ROW.match(l))
    for tool in mcp_server.MCP_TOOLS:
        name = tool["name"]
        assert tool.get("description", "").strip(), f"{name} has no description"
        assert name in prose, f"{name} is in the tool table but no guide says WHEN to call it or what its answer means"


def test_the_instructions_only_name_tools_that_exist():
    welcome, guides = _parts()
    text = "\n".join([welcome] + [g["text"] for g in guides.values()])
    real = {t["name"] for t in mcp_server.MCP_TOOLS}
    assert set(TOOL_NAME.findall(text)) <= real, set(TOOL_NAME.findall(text)) - real


# -- the welcome and the guides ---------------------------------------------------------------------------------------
def test_the_welcome_is_short_enough_not_to_be_cut_off_and_points_to_the_guides():
    welcome, _ = _parts()
    assert len(welcome) <= WELCOME_MAX_CHARS, f"welcome is {len(welcome)} chars: move detail into a guide"
    assert "get_guide" in welcome and "Non-negotiables" in welcome


def test_the_guide_index_matches_the_guides_and_every_cross_reference_is_real():
    welcome, guides = _parts()
    assert guides, "no guides found: check the <!-- guide:topic | when --> markers"
    assert set(_section_rows(welcome, "guides")) == set(guides)
    for topic, g in guides.items():
        assert len(g["text"]) > 300, f"guide {topic} is nearly empty"
    text = "\n".join([welcome] + [g["text"] for g in guides.values()])
    for ref in re.findall(r"guide `([a-z0-9-]+)`", text) + re.findall(r"get_guide '([a-z0-9-]+)'", text):
        assert ref in guides, f"a guide refers to topic '{ref}' which does not exist"


def test_get_guide_serves_every_guide_and_the_server_only_welcomes_with_the_overview():
    welcome, guides = _parts()
    err, listing = _call("get_guide", {})
    assert not err and {g["topic"] for g in listing["guides"]} == set(guides)
    for topic, g in guides.items():
        err, reply = _call("get_guide", {"topic": topic})
        assert not err and reply["guide"].strip() == g["text"].strip() and reply["read_it_when"] == g["when"]
    err, bad = _call("get_guide", {"topic": "nonsense"})
    assert err and bad["guides"], "an unknown topic must answer with the valid ones"

    init = handle_mcp_request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})
    assert init["result"]["instructions"].strip() == welcome.strip()        # connect sends the overview only
    assert "get_guide" in {t["name"] for t in handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]}


# -- the rule is written down -----------------------------------------------------------------------------------------
def test_the_rule_is_documented_where_a_developer_will_look():
    doc = _read(os.path.join(ROOT, "docs", "mcp-tools-and-skill.md"))
    assert "sync_mcp_skill.py" in doc and "test_mcp_skill_coverage" in doc and "get_guide" in doc
    assert "mcp-tools-and-skill.md" in _read(os.path.join(ROOT, "docs", "README.md"))
    assert "sync_mcp_skill.py" in _read(os.path.join(ROOT, ".agents", "rules", "workspace-rules.md"))
