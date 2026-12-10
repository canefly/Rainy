# Which script links count as footage

## The flow

1. The parser collects **every hyperlink** in the script, plus links attached to timestamped clips.
2. That list is saved with the project (`links`).
3. Footage & Media makes one row per link and looks for its file in the footage folder.

So an article used only as a reference starts out as a "missing file". Rainy does not guess what a link is for; the editor decides.

## Built

- **Not footage** (Footage & Media, Relink tab, right-click a row). Ctrl+click or Shift+click marks several. Marked links leave the counts, **Copy missing links**, the export warning and file matching. They show under the **Not footage** filter, where **Count as footage** brings them back. Saved per project as `non_footage_links`.
- **Locate in script** (right-click a Source Links card or a Footage & Media row). Opens the Ctrl+F bar with a link tag, with the same count and arrows. It matches where a hyperlink points, so a link hidden behind words is found.
- **Direct file links** (`.../photo.jpg?w=683`) are named after the file, not "site.com Page", so a downloaded copy links by name.

## Not built

- Source Links does not show which links are marked Not footage, and cannot mark them.
- A clip card whose link is marked Not footage is exported as before.
- No automatic guessing of reference links.
