# Timestamps: the rules (source of truth)

If the code, the AI guide or a chat answer disagrees with this page, **this page wins** and the other one is the bug.
The build history and reasoning live in [script-sync-and-timestamps-plan.md](script-sync-and-timestamps-plan.md).

## The two kinds of number

| | Who made it | What it means |
|---|---|---|
| **Writer's time** | The script writer, typed in the .docx | A PTS time read off the Google Drive player. Rough, often not frame accurate. |
| **Editor's time** | You, in the A-roll refiner (or Edit timestamp, or retyped in the script) | Read off the real video player, so it is already the exact moment you want. |

## The rules

1. **The editor's time always wins.** Whatever you set by hand is final. Nothing may "correct", round or re-conform it afterwards. This holds for In and Out **independently**: change only the Out and the In stays exactly as it was.
2. **Auto-Conform only touches the writer's untouched numbers.** It exists because the writers use the Drive player. It turns the writer's PTS time into a Premiere timecode (true frame rate, plus the file's container start offset). It never rewrites a side the editor set.
3. **The card and the player show the same number.** With Auto-Conform on and footage linked, both show the Premiere timecode. That is the number to trust.
4. **The script panel follows the card, and the newest edit wins.** A card edit is written into that line of the script. A timestamp retyped in the script replaces the card's time. Nothing keeps an "original" copy to compare against.
5. **What gets written into the script line.**
   - Auto-Conform ON with footage linked: a side you changed is written **exactly as the card shows it** (e.g. `00:14:52:00`), with no conform applied on top. A side you did not touch keeps the writer's text.
   - Otherwise (switch off, or no footage linked): the script's own clock, in the writer's style (`6:37` stays `M:SS`).
6. **Stored value:** exact script seconds (`start_seconds` / `end_seconds`) in the project file. The text is always derived from them, so an edit survives flipping the switch.
7. **The XML export uses `in_frame` / `out_frame`**, which already contain every hand edit.

## Which times count (the editor's marks)

Both are saved on the card in the project file and are off by default, so older projects load unchanged. Code: `src/core/timestamp_marks.py`.

**Built**
- **Don't use as A-roll** (card or script right-click). Left out of the Premiere XML (also when VO-locked or named in an assembly), the AI copilot's cue list and locks, the timestamp export, script-export time rewrites, counts, Est. Total, Mark All Done and the clip player's previous/next.
- **Use as timestamp** on highlighted script text holding an In-Out pair. Loose forms such as `1.23 - 1.30` are accepted. The card takes the next free number (no other card is renumbered) and the nearest link.
- Both survive script edits and reopening. A hand-made card goes when its line no longer says its time. **Re-import** clears both.

**Not built**
- A single time cannot be added; it needs an In and an Out.
- Rainy does not guess from wording such as "do not use".
- A loose form (`1.23`) is not rewritten in the script line when the card's time is edited.
- An older Rainy version ignores **Don't use as A-roll** and would export that card.

## Worked example (Star Bork, Trim 8, card 22, 10 fps footage, start offset 0.06 s)

- Writer wrote `14:53 - 15:13`.
- Editor moved the cut in the refiner. The player and card show `00:14:52:00 - 00:15:15:03`.
- Stored: 891.9 s and 915.2 s. These are the editor's cut minus the 0.06 s offset, so the XML lands on the frame the editor chose.
- Script line now reads `00:14:52:00 -00:15:15:03`, the same as the card (before the fix it read `00:14:51:27 -00:15:15:06`, the same moment on the 30 fps script clock).

## Known limits

- A timestamp **retyped by hand** in the script editor is read as script time, not as a Premiere timecode, so it can shift by the footage's start offset (0.06 s on this clip). Not an issue if you only edit through the refiner or Edit timestamp.
- Write-back fails **silently** when the timestamp can't be found in its script line. Fixed in this pass: a trailing extra span (a lone non-breaking space, added by Word) used to cause it. If a card ever changes but its script line does not, that is the first thing to check.
- Not yet verified in Premiere: the XML offset (see the plan doc's verification list).

## Script export (built)

Export → **Export Script (.docx / .md / .txt)** writes a fresh file of the script as it reads now, with your refined
timestamps. It is not a re-save of the original .docx, and has no checked/pending status or card data. Before writing,
each card's current time is re-applied to a throw-away copy of the script lines (`script_export.synced_blocks`), so a
missed write-back can't leak an old time. The project is never changed. Not carried over: embedded photos, hidden
links, page layout and colors. Code: `src/core/script_export.py`, menu in `titlebar.py` / `window.py`, tests in
`tests/test_script_export.py`.

## Where it lives in the code

- `script_sync.write_times_into_blocks` (card to script, takes `shown_in` / `shown_out`), `script_sync.plan_script_sync` (script to card).
- `workspace_view._write_blocks_for_item` picks the text to write (`item_times.resolve_item`: shown vs script).
- `timecode_engine.resolve_times`, `conform_seconds`, `apply_times_to_item` (the one way a card's times change).
- AI side: the `timestamps` guide in `instructions.md`.
- Tests: `tests/test_script_sync.py`, `tests/test_timecode_model.py`.
