# MCP tools and their skill

**The rule: every tool the MCP server offers is explained to the AI.** The MCP server is only a list of functions; the instructions are what tell the AI what this software is for, when to call each function, and what its answer means. A tool without that is an API nobody knows how to use.

## How the AI is taught: a short welcome plus guides on demand

AI apps show a server's instructions when they connect, and some **cut long text off**. So the instructions are split by use case:

| Layer | What it is | How the AI gets it |
|---|---|---|
| **Tool descriptions + input schemas** | The endpoint reference. Never truncated. | `tools/list`, always |
| **The welcome** | Short overview: who the AI is, what to offer first, the **non-negotiables**, the tool list, and the index of guides. Capped at 4,500 characters by a test. | Sent when the AI app connects (`initialize`), and attached to `get_workspace_status` as `sop_instructions` |
| **Guides** (one per use case) | The real rules: `assembly`, `footage`, `vo-clips`, `timestamps`, `xml-export`, `vo-audit`, `search`, `media-health` | The AI calls the **`get_guide`** tool with a topic *before* starting that use case. No topic lists them. |
| **The whole file** | Welcome + every guide | MCP resource `knot://instructions/vo-assembly` |

`get_guide` is answered by the server itself, so it works even when no Rainy window is open.

## Where things live

| What | File | Edit it? |
|---|---|---|
| The tools themselves (name, description, inputs) | `src/core/mcp_server.py` (`MCP_TOOLS`) | Yes |
| What each tool does in the app | `src/ui/views/workspace_view.py` (`handle_mcp_gui_command`) | Yes |
| **The instructions: welcome + guides, in one file** | `src/core/instructions.md` | **Yes, this is the one to edit** |
| The skill file for AI agents working inside this repo | `.agents/skills/knot-vo-assembly/SKILL.md` | No, generated (the whole file) |
| The copy bundled inside the app (used when `instructions.md` is missing) | `_FALLBACK_INSTRUCTIONS` in `mcp_server.py` | No, generated |
| One-line summary shown in Settings → MCP activity | `src/core/mcp_activity.py` (`summarize`) | Yes |

End users never see the `.agents` folder: what reaches their AI app is the tool list, the welcome, and `get_guide`. The skill file only serves AI agents working in this repo.

### The file format

`instructions.md` starts with the welcome. Each guide begins with a marker line (an HTML comment, invisible when the markdown is rendered):

```
<!-- guide:footage | before locking or exporting: reading the real files -->
# Guide: ...
```

The text after `guide:` is the topic, the text after `|` is the "read it when" line shown in the guide index. A guide runs to the next marker.

## When you add, change or remove a tool, or add a use case

1. Edit the tool in `mcp_server.py` and its handler in `workspace_view.py`.
2. Edit `src/core/instructions.md` **in the same change**:
   - a row in the welcome's **Tools** table (one line);
   - the guide where the AI is told **when to call it** and what its answer means (a new use case gets a new guide marker plus a row in the welcome's guide table);
   - anything that must hold for *every* task goes in **Non-negotiables**, but keep the welcome short.
3. Run `python scripts/sync_mcp_skill.py` to regenerate the skill file and the bundled copy.
4. Add a line to `summarize()` in `mcp_activity.py` if the tool should read nicely in the activity list.
5. Run `tests/test_mcp_skill_coverage.py`. It fails when:
   - the Tools table and `MCP_TOOLS` differ, or a tool is never explained in a guide;
   - the instructions name a tool that doesn't exist, or point to a guide that doesn't exist;
   - the guide index and the guide markers differ, or a guide is nearly empty;
   - the welcome is longer than 4,500 characters;
   - `get_guide` doesn't serve every guide, or `initialize` sends more than the welcome;
   - the skill file or the bundled copy differs from `instructions.md`.

Releasing: users only get new tools and instructions in a new build (`instructions.md` is bundled with the app). An AI app may need to reconnect to see a new tool.

## Current tools

`get_guide`, `get_workspace_status`, `get_masked_script_and_aroll`, `get_footage_details`, `get_vo_segments`, `get_vo_words`, `apply_script_vo_highlight`, `simulate_aroll_lock`, `trigger_xml_export`. `get_footage_details` makes the AI read the footage (real length, frame rate, size, where each cut lands) before it chooses a path or a cut; see the `footage` guide.
