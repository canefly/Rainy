"""Regenerates the two copies of the MCP instructions from their one source.

    src/core/instructions.md                       THE source. Edit this one.
    .agents/skills/knot-vo-assembly/SKILL.md       the skill the AI app loads (front matter + the exact same text)
    src/core/mcp_server.py _FALLBACK_INSTRUCTIONS  the copy that ships inside the app when instructions.md is missing

Run after editing instructions.md:   python scripts/sync_mcp_skill.py
tests/test_mcp_skill_coverage.py fails when a copy is out of date or when an MCP tool has no skill coverage.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "src", "core", "instructions.md")
SKILL = os.path.join(ROOT, ".agents", "skills", "knot-vo-assembly", "SKILL.md")
SERVER = os.path.join(ROOT, "src", "core", "mcp_server.py")

CR, LF = chr(13), chr(10)

FRONT_MATTER = (
    "---\n"
    "name: knot-vo-assembly\n"
    "description: Operating guide and Standard Operating Procedure (SOP) for the Rainy Studio Copilot MCP Bridge "
    "(knot-tool). Governs every tool the bridge offers: reading the footage, binding the voiceover to the script, "
    "locking A-roll cards, timestamps and the Auto-Conform switch, and exporting the Premiere Pro XML. Generated from "
    "src/core/instructions.md; do not edit by hand.\n"
    "---\n\n"
)


def read(path: str) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read().replace(CR + LF, LF)


def write(path: str, text: str) -> None:
    """Writes `text` (LF) keeping the line-ending style the file already has (this repo's files are CRLF)."""
    crlf = True
    if os.path.exists(path):
        with open(path, "rb") as f:
            crlf = (CR + LF).encode() in f.read()
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace(LF, CR + LF) if crlf else text)


def skill_text(source: str) -> str:
    return FRONT_MATTER + source


def main() -> int:
    source = read(SOURCE)
    if '"""' in source:
        print("instructions.md must not contain triple quotes (it is embedded in mcp_server.py)", file=sys.stderr)
        return 1
    write(SKILL, skill_text(source))

    server = read(SERVER)
    pattern = re.compile(r'(_FALLBACK_INSTRUCTIONS = r""")(.*?)(""")', re.S)
    if not pattern.search(server):
        print("could not find _FALLBACK_INSTRUCTIONS in mcp_server.py", file=sys.stderr)
        return 1
    server = pattern.sub(lambda m: m.group(1) + source + m.group(3), server, count=1)
    write(SERVER, server)
    print("synced SKILL.md and the fallback instructions from instructions.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
