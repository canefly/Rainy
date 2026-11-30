# Script sync, timestamps and VO split accuracy: causes and plan

**Status (2026-11-28):** investigated by reading the code. **Phase 1 is built** (see below); the other phases are not started. Items marked *(to prove)* are read from the code but have not been reproduced; the first test of each phase proves or kills them.

## Decisions made (owner, 2026-11-28)

1. **The .docx is read-only input; the project file (`.rainyproj`) is the single source of truth.** Editing the script, a timestamp or any other data is saved to the project file and never written to the .docx. The "Export script to .docx" idea is dropped. `save_blocks_to_docx` / `update_timecode_in_docx` stay in `parser.py` for now but nothing in the app may call them.
2. **Re-import / Refresh is a hard wall.** It wipes everything built from the script and recomputes it from the .docx. **Scope: script work only.** Wiped: cards, checked items, trims and timestamp edits, A-roll locks and the assembly, note and link checks, VO-vs-script diffs, any edits made to the script text. **Kept:** linked footage (folder + links) and the voiceover transcript + review decisions, because they do not come from the .docx.
3. Still open: decision 2 and 3 below (which domain a timestamp edit changes; whether the XML needs the conform offset).

## Decisions made, round 2 (owner, 2026-11-28)

3. **A timestamp edit changes what the card shows, and what is typed is the truth.** The editor types the number they see (a Premiere timecode when auto-conform is on and footage is linked, the script's own time otherwise). It is converted back to exact script seconds, so the edit survives the switch being turned on or off later.
4. **The auto-conform switch must reach the XML and the AI.** The AI is told whether it is on, and sees both numbers.
5. **The A-roll refiner (trimmer) follows the same logic:** it shows the same form as the cards, and anything typed or trimmed in it is the truth.

## Phase 2 status: built, XML offset NOT yet verified in Premiere

What changed (code: `timecode_engine.py` "One timecode model", `item_times.py`, `timestamp_edit_dialog.py`):

- **Exact seconds are the only stored time** (`ScriptItem.start_seconds` / `end_seconds`). The HH:MM:SS:FF text is derived (`apply_times_to_item` is the one way a card's times change). Overrides in the project file now carry `start_sec` / `end_sec`, so a reload can't drift. This fixes a real bug: the trimmer wrote frames at the file's rate, `parse_time_single` read them back as frames/30, and the XML read the same text as timeline-rate frames, so one trim could be understood three ways.
- **One resolver** (`resolve_times`, `item_times.resolve_item`) gives cards, clipboard, trimmer, MCP and XML the same numbers. Not conformed: the script's own text (e.g. `20:52`). Conformed: a Premiere timecode from exact seconds.
- **Right-click a card timestamp -> Edit timestamp.** Also right-click In / Out in the A-roll trimmer. The dialog says which form it is (Premiere timecode or script time). Bad input and Out-before-In are rejected. `TimelineCard.item_timecode_changed`, which nothing ever emitted, is replaced by `item_times_edited`.
- **Trimmer** shows In / Out / playhead in the same form as the cards, redraws when the switch is flipped, and stores exact seconds. With conform off it now shows script time (it used to show an NTSC frame-counted timecode that differed from the card).
- **MCP:** `get_workspace_status` and `get_masked_script_and_aroll` report `auto_conform_smpte` and a `timestamp_note`. Every A-roll cue has `smpte_in/out` (as the editor sees them), `script_in/out`, `conformed`, and `in_frame/out_frame` (exactly what the XML uses). Instructions (the `timestamps` guide) tell the AI never to "correct" a time the editor set.
- **XML bug found: NTSC drift.** The old exporter counted script seconds in *nominal* frames (24) while the timeline runs at 23.976. At 20:52 the clip started at frame 30048 (1253.25 s) instead of 30018 (1252.0 s): 1.25 s late, growing about 3.6 s per hour of footage.
- **ONE switch, no hidden always-on fix (decided after review).** The drift correction is part of Auto-conform, not separate from it, so the editor can always get the writer's raw numbers back:
  - **OFF:** cards, copy, trimmer, AI and XML all use the script writer's numbers exactly as written. In the XML, 20:52 is timecode 00:20:52:00 = frame 30048, as the old exporter did. No correction, no offset.
  - **ON:** everything is corrected to match Premiere: cards show Premiere timecode, and the XML converts at the true frame rate (frame 30018) and adds the footage's container start offset (`start_time`). A camera's embedded timecode is deliberately NOT added (the XML's file entries have no source-timecode element, so adding it would move clips by hours).
  - Code: `xml_exporter.item_source_frames`; the preferences caption states the same two sentences.

**To verify before release (needs Premiere, not argument):**
1. Switch ON, 23.976 footage: export an XML and check a clip at a late timestamp lands on the frame the card shows (Premiere timecode).
2. Switch OFF: the same clip should land exactly on the number the script writer wrote (e.g. script 20:52 -> Premiere timecode 00:20:52:00).
3. The offset: use a clip whose container `start_time` is not 0 (an audio pre-roll file) and check the clip lands right with the switch ON. If the offset is wrong, `xml_source_seconds` is the one place to change.
4. Trimmer: play a cut, mark In, and confirm the number shown matches the card.

Tests: `tests/test_timecode_model.py` (round trips, switch and footage, edit survives the switch, XML NTSC frames and offset, overrides keep seconds, right-click, edit dialog, trimmer, MCP on/off and edited times).

## Interlude status: XML sequence settings and real footage facts — built, NOT yet verified in Premiere

Asked for between Phase 3 and 4: Premiere often imported the XML with odd sequence settings, and a footage clip's source monitor did not span the real file.

- **Sequence is always 30 fps / 1920x1080 / square pixels / progressive / 48 kHz stereo / non-drop timecode.** `xml_exporter._sequence_head` writes all of it (rate, `timecode` NDF, frame size, `anamorphic FALSE`, `pixelaspectratio square`, `fielddominance none`, `colordepth`, audio rate and channels) for both the A-roll XML and the assembled (AI) XML. Before, pixel aspect, field order and the sequence timecode were left out, so Premiere guessed. Drop-frame is only written for NTSC 29.97/59.94.
- **Default frame rate is 30** everywhere it used to be 23.976 (XML export, MCP default, Preferences' "Fallback Sequence Framerate", the script-frame base). A rate the editor explicitly chose in Preferences still wins; the MCP `fps` argument is for an explicit request only. The Preferences list marks 30 as "Default".
- **Real file length in the XML.** Cause of the "source doesn't span the real file" bug: the A-roll XML invented each file's length as "last cut + 10 s", and the assembled XML padded the real length by 10 s past the last cut and then took the larger. Both now write the file's probed length (rounded down so it never claims a frame that isn't there). Only an unreadable file falls back to "just past the last cut". `src/core/footage_info.py` is the one place that reads a file (via the cached ffprobe).
- **Cuts past the end of a file** are trimmed to the last real frame and reported (`footage_warnings` in `trigger_xml_export`, with row and file); the AI is told to fix or report them, never export silently.
- **The AI reads the footage before it cuts.** New MCP tool `get_footage_details` (real duration, fps, resolution, audio, VFR, where each cut lands inside its file, `cut_fits`, a flat `problems` list, and the `sequence` the XML will use). Every cue in `get_masked_script_and_aroll` also carries a `footage` block, and `get_workspace_status` / `trigger_xml_export` report the `sequence`. Instructions: the `footage` guide (read the footage first, mandatory step in the `assembly` guide).
- Tests: `tests/test_xml_sequence_and_footage.py` (10).
- **To verify in Premiere:** (1) import an XML: Sequence Settings should read Timebase 30, 1920x1080, Square Pixels, No Fields, 30 fps timecode, 48000 Hz. (2) Double-click a clip, open it in the Source monitor: its length should equal the real file. (3) A clip cut near the end of its file: no offline/short media.
- Not done: the Preview File Format / Codec (QuickTime ProRes in the dialog) is not part of the XML format, so Premiere's own default applies. Files still declare the sequence's frame rate rather than their own (kept so cut frames stay consistent); if Premiere shows a rate mismatch on clips, the file `<rate>` is the thing to change.

## Phase 4 status: built (waveform candidates, `after_cut_id`, placements report); not built: loosened split, Review-tab settings, per-word tool

Plain version: the AI could only put A-roll *between* VO lines. When Whisper glued two sentences into one line there was no valid spot inside it, so a cut meant for the middle snapped to a neighbouring line's edge and the A-roll landed on the wrong clip. Now every pause inside a line is a named cut candidate the AI can pick.

- **Engine** (`src/core/vo_inner_cuts.py`, joined into `vo_assembly.cut_points`): **the audio engine finds the pauses** (decided with you: Whisper's word times are not trusted for cutting). The silence detector is re-run finely: a quiet dip of at least `candidate_gap_s` (new `DetectionSettings` field, default 0.15 s, stored in the transcript's `detection` block) inside one line becomes an `inner` cut point `c<line>-<n>`, on the quietest moment of the dip. Whisper is the **second option**: it only labels each dip with nearby words, and is the **fallback** when the audio can't be measured (candidates then say `source: "whisper"`). Dips in deleted silence are existing `gap` points.
- **Snapping fixed:** `snap_cut` now sees these points, so a lock time inside a merged line lands on the nearest pause, not another line's edge. Ties prefer a real gap, then a breath, then an inner pause.
- **MCP:** `get_vo_segments` adds `internal_cuts` to lines that have pauses inside them (small: id, a few words each side, silence, boundary). `simulate_aroll_lock` accepts `after_cut_id`; an unknown id is rejected (`rejected_locks`), the card is not locked. The `vo-clips`, `assembly` and `xml-export` guides and the tools table explain all of it.
- **Script-guided check:** the export reply has `placements` (words heard before/after each A-roll's cut) and `check_note` when a lock moved more than 1 s.
- **Per-word tool dropped (for cutting):** the planned `get_vo_words` (a timestamp for every word) was built, then removed: it is exactly the word-timestamp noise to avoid when choosing a cut. The AI gets a few labelled dips per line only. *(It came back later for a different job, timeline cues: see "Added before Phase 5: timeline cues". A cut is still never placed from word times.)*
- **The rule the AI works by (in the welcome and the `assembly` guide):** script and VO differ (rewording, freestyle, ad-libs) and the A-roll still goes where the script's point ends. Meaning, not words.
- **Not built, on purpose:** step 2 (a second, punctuation-free split pass and Review-tab settings). Candidates let the AI cut where the script cuts without changing line ids, review flags or the Review tab. Revisit if real VO files still show lines too coarse; `candidate_gap_s` is the knob.
- **Needs your real VO to tune:** 0.15 s is a starting value from the plan's 0.12-0.15 s range. Too low = many weak candidates in `internal_cuts` (payload grows); too high = misses short breaths. Try it on a real VO and check how many `internal_cuts` a typical line gets.
- Tests: `tests/test_vo_inner_cuts.py`, including a full round trip over the real MCP bridge.

## Phase 3 status: built (decisions: newer edit wins; ask only before removing cards; card edits always rewrite the script)

One rule: **whichever side you changed last wins, and the other follows.** Code: `src/core/script_sync.py`.

- **Script -> cards (Save in the script editor).** The editor's blocks go through the same item extraction as a .docx parse (`parser.extract_script_items`, split out of `parse_docx_file`). Cards are matched to the old ones by the existing reconcile, so a card keeps its id, check, trims and VO lock.
  - Timestamp text on that line **unchanged** -> the card keeps everything, including hand edits and exact (sub-frame) times.
  - Timestamp text **retyped** -> the script's new time replaces the card's, and the stored hand edit for that card is deleted (so it can't come back on reload).
  - Timestamp line **deleted** -> its card is removed. Only this case asks first ("Remove N cards?", `sync_confirm.py`); Cancel keeps the script editor open with the edits intact (`ScriptViewer.pre_save_check`).
  - **New** timestamp line (needs a link) -> a new card. New paragraphs get block ids.
  - Outline, link list, link colours (existing ones kept), note list and the script HTML are rebuilt; VO-vs-script diffs for edited or deleted paragraphs are dropped (they no longer describe the text).
- **Cards -> script.** Any card time edit (right-click Edit timestamp, or the A-roll refiner) rewrites that timestamp in its script line in the writer's own style (`6:37` stays `M:SS`, `06:37` stays `MM:SS`, needs-frames becomes `HH:MM:SS:FF`), keeps the paragraph's styling and link, and updates `item.raw_timestamp`. The viewer redraws once after a burst of trims. A card edit made **while the script editor is open** is held and written at Save unless the editor retyped that same timestamp (then the script's version is the newer one and wins).
- **Frames in a script timestamp** (`HH:MM:SS:FF`) used to be dropped by the parser. They are now read, and written, at the project's frame-rate setting (Preferences, default 23.976 -> 24).
- **Conflict visibility (original item 4) is no longer needed:** with write-back on, the script and the cards cannot disagree, so there is no "original value" to show.
- **Follow-up fixes after trying it (2026-11-30).** The rules are now in [timestamps.md](timestamps.md), which is the source of truth.
  1. A script line ending in an extra styled span (a lone non-breaking space from Word) made the write-back give up silently. `_splice_block` now accepts spans that only have extra text after the block text.
  2. Card edit written into the script on the wrong clock: the line showed the 30 fps script time while the card showed the Premiere timecode. With Auto-Conform on and footage linked, a changed side is now written exactly as the card shows it (`write_times_into_blocks(shown_in, shown_out)`); an untouched side keeps the writer's text. Rule: the editor's edit beats Auto-Conform, per side.
  3. Not fixed: text retyped by hand in the script editor is parsed as script time, not as a Premiere timecode.
  4. Tests added to `tests/test_script_sync.py` (trailing span; changed side vs untouched side). Not yet tried against your real project beyond card 22.
- Not built: a setting to turn write-back off (decision was "always").
- Tests: `tests/test_script_sync.py` (13): style round trips, link and styling kept, exact times survive a re-save, retyped time wins and its stale override is dropped, delete/add cards, plan changes nothing until applied, workspace Save, Cancel keeps the editor open, card edit while editing.

## Phase 1 status: built

- Script Save is honest: label **Save** / **Save \***, tooltip says the .docx is read-only; signal and handler renamed `save_requested` / `_on_save_requested` (`script_viewer.py`, `workspace_view.py`). Because the .docx is never written, the old "Save .docx" wording was simply wrong.
- Re-import wall (`src/ui/components/reimport_wall.py`): both wipe buttons are disabled until a checkbox is ticked, Cancel is the focused default, and the file name is shown. Two ways forward: **Wipe and re-import** (the project's linked .docx) or **Choose another .docx...** (picker). With no linked file on disk the main button opens the picker.
- Clean start: `parse_docx_file(..., fresh=True)` reconciles nothing from an earlier state; `WorkspaceView.load_document(..., reset_script_state=True)` drops script state, keeps footage and VO, and **saves the wiped state immediately** (otherwise the old project would come back on next open). `db.delete_overrides` forgets trims. A backup `<project>.before-reimport.bak` is written first (last one kept).
- Single-flight parse: a second import while one runs is refused with a notice; a progress notice ("Reading script... N%") is shown from the worker's progress signal and always cleared on finish or error. This is the fix for the "Not Responding" stacking. (Later: it became a modal window with a Cancel button and now covers projects too, see "Added before Phase 5".)
- Tests: `tests/test_reimport_wall.py` (parser reset, wall dialog, single-flight, cancel changes nothing, confirm wipes/keeps correctly, Save label).
- Known, unrelated: `tests/test_ui_integration.py::test_timeline_card_responsive_domain` fails on a clean checkout too (card width layout).

Seven reports came in. They collapse into **four root causes**.

| # | Report | Root cause |
|---|---|---|
| 1 | Button says "Save .docx" but saves to the project | A |
| 2 | Re-import / Refresh never asks refresh vs pick a new file | B |
| 3 | Clicking Refresh repeatedly stacks parses and freezes the UI | B |
| 4 | Can't right-click a card timestamp to edit; auto-conform "bumps numbers" | C |
| 5 | Editing a timestamp in the script panel doesn't change the card | A + C |
| 6 | Turning auto-conform off changes nothing for the AI / XML | C |
| 7 | A-roll sometimes lands on the wrong clip | D |

---

## A. The script text and the cards are two copies that nothing keeps in sync

- `ScriptViewer` edit mode edits `doc.blocks` (the text). The cards are `doc.items`, which are built **only inside `parse_docx_file`** (`src/core/parser.py`, `process_match`). Nothing rebuilds items from edited blocks.
- The save handler `_on_save_docx_requested` (`src/ui/views/workspace_view.py:723`) does `self.current_doc.blocks = edited_blocks` and `schedule_save()`. It never touches the .docx and never touches items. Its own comment says the `.rainyproj` is the source of truth.
- So the label "Save .docx" (`script_viewer.py:1045`, `:1409`, `:1431`, `:1544`, context menu `:2401`) is simply wrong, and a timestamp typed in the script text changes text only.
- `save_blocks_to_docx` and `update_timecode_in_docx` exist (`parser.py:1150`, `:1235`) but **are only called from tests**. The app can write a .docx; no button uses it.
- Opposite direction, same gap: trimmer edits go to a SQLite override + the card, never into the script text.
- On re-parse, a saved override **wins over the script text** (`parser.py:854`, `:999`). So even a refresh that re-reads a corrected timestamp from the .docx can silently keep the old trimmed value, with nothing showing the two disagree.

## B. Re-import is one hard-wired path with no guard

- `_on_menu_reimport_script` (`src/ui/window.py:885`): if the stored `file_path` still exists it **re-parses it immediately**; the picker only appears if the path is missing. So "pick a different .docx" is impossible while the old file exists.
- `load_docx_file` (`window.py:810`) starts a `DocxParseWorker` every call. There is no "already parsing" flag, the worker's `progress` signal is **not connected** (so no UI at all while it runs), and each finished parse runs `_on_parse_finished` -> `workspace_view.load_document` on the UI thread (rebuilds cards, starts link unfurl). N clicks = N parses and N heavy loads back to back = "Not Responding".
- Re-import calls `DocxParseWorker(file_path)` **without `previous_doc`**. `parse_docx_file` then looks the old state up by the **new file hash** (`parser.py:591`). If the .docx changed, the hash changed, so checked boxes, link checks and trim overrides (keyed by the old signature) are not found. The menu text and docstring promise they are preserved. *(to prove: change one word in a test .docx, re-import, see what survives.)*

## C. "Which timestamp is this?" has no single answer

There are three different things all called the timestamp:

| Domain | What it is | Where it lives |
|---|---|---|
| **Script** | What the writer typed: Drive player elapsed time (PTS) | `ScriptItem.raw_timestamp`, `start_timecode`/`end_timecode` (after override) |
| **Media** | Seconds into the actual file, at the file's frame rate | derived on the fly |
| **Premiere TC** | Script time + container `start_time` + embedded camera TC, at the file's fps ("conformed") | derived in `timecode_engine.conform_timestamp_for_clip` |

What actually happens today:

- Conform is a **display and clipboard feature only**. It runs in `TimelineCard.get_conformed_timecode` and `WorkspaceView._conform_timecode_for_script`, behind the `auto_conform_smpte` setting. The stored item never changes.
- **The XML exporter and the MCP never call conform.** `xml_exporter.py` (`:112`, `:192`) and `vo_engine.py:1039-1058` turn `item.start_timecode` straight into frames. The MCP cue field is named `smpte_in` and the tool description says "conformed", but it is the raw script value. Result: **toggling auto-conform cannot change what the AI or the XML sees**, which is exactly what the AI told you. It is also why the AI can't tell which one it has.
- The trimmer writes **player time into the script field**: `_commit_trim` does `item.start_timecode = format_smpte(player seconds, fps)` (`aroll_trimmer_window.py:1381`). So one field mixes a script-domain value (from the .docx) and a media-domain value (from the trimmer). If conform then adds container offset on top, a trimmed card can be shifted twice. This is the "auto conform just bumps up the numbers" feeling. *(to prove: use a clip whose container start_time is not 0, trim, toggle conform, compare the copied TC.)*
- There is **no card timestamp editor**. `TimelineCard.item_timecode_changed` (`timeline_card.py:119`) is wired through `timeline_list` to `_on_item_timecode_changed` but **nothing ever emits it**. No right-click menu exists on cards. The only place timestamps change is the trimmer's Mark In/Out.
- So "if I right-click and edit with auto-conform on, which one am I editing?" has no defined answer because the feature isn't built. It must be defined before it is built (decision 2 below).

## D. A-roll lands on the wrong clip: the AI can't see where a merged line could be cut

What already exists (good, keep it):
- Whisper runs with **word timestamps** (`vo_engine.py:807`), so per-word times are already captured. **No second transcription engine is needed.**
- Silence detection builds speech islands, and `split_segments_at_long_gaps` (`vo_islands.py:277`) splits a Whisper line where a **sentence-ending word** is followed by silence >= `split_gap_s` (0.70 s).
- `cut_points` give the AI valid spots, but only **between lines**, plus `gap` points flagged `mid_line`.

Where it breaks (matches your suspicion):
1. The split needs **both** punctuation (`_SENTENCE_END`) and a >= 0.70 s silence. Two short sentences with a 0.3 s pause, or Whisper dropping the period, stay one line.
2. Two sentences separated only by a breath inside one island stay one line. The `breath` cut point is only created **between two existing lines** (`vo_assembly.py:139`), so a merged line has none.
3. `get_vo_segments` sends `slim_segments`, which **strips `words`** (`vo_islands.py:439`). For a `mid_line` gap the AI gets a time but not which words are before/after it.
4. Locks without a valid `after_segment_id` are snapped to the nearest cut point (`snap_cut`). Inside a merged line the nearest point is a different line's edge, so the clip lands on the wrong clip. This is the symptom you saw.

Your preference (trust the silence detector over Whisper) is already the project's rule ("Whisper decides the words, the waveform decides the cuts"). The gap is just that sub-line cut candidates never reach the AI.

---

## Decisions needed from you (these change the build)

1. ~~What should "Save" do in script edit mode?~~ **Decided:** project file only, the .docx is never written (see Decisions made).
2. **Which domain does a timestamp edit change?** Recommended: you edit **what the card shows** (conformed if conform is on and footage is linked, else script time). The app converts it back to the stored script value, so the edit survives toggling conform. The card shows a small "edited" marker with a reset to the script value.
3. **Does the XML need the conform offset?** The XML stores in/out relative to the file, and Premiere applies the file's own start timecode, so raw may be correct for XML while conform is correct for typing into Premiere's source monitor. **This must be tested in Premiere, not argued:** one clip with a non-zero container start_time, export, open, compare. Phase 0 includes that experiment; the answer decides whether the XML changes at all.

## Plan

Phases are ordered so each ships alone and nothing is rebuilt on a guess. Every phase ends with tests in `tests/` and a status line here.

### Phase 1: make re-import safe (cause B, fast win) **BUILT, see "Phase 1 status". Step 3 below was replaced by the hard-wall decision: a re-import now resets instead of carrying state over.**
1. **Single-flight parse:** `_parsing` flag in `window.py`; a second request while parsing is ignored with a one-line toast. Disable the menu item and show an in-app progress state, wired to the worker's `progress` signal. Move the heavy part of `_on_parse_finished` so a second parse can never queue behind the first.
2. **Ask first:** the menu entry becomes two choices: **Refresh from linked file** (re-parse the stored path) and **Choose a different .docx...** (file picker). Hide Refresh when the stored path is gone.
3. **Keep your work across a changed file:** pass the current doc as `previous_doc` and migrate the signature (`db.migrate_document_signature`) so checks, link checks and trim overrides carry over. The reconcile logic in `parse_docx_file` already matches items by sync_id/timecode/meta; it just never receives the old state.
4. Tests: second click while parsing starts no second worker; changed-hash re-import keeps checked state and overrides; picking a new file loads that file.

### Phase 2: one timecode model (cause C, the foundation)
1. Add one function in `timecode_engine.py`, for example `resolve_item_times(item, footage_info, fps)`, returning `{script_in/out, media_in/out_sec, media_in/out_frames, premiere_tc_in/out, conformed: bool, source: "script"|"trim"}`. Cards, clipboard copy, MCP and XML **all** call it. No other place converts.
2. Stop mixing domains: store trims as an explicit `trim_in/trim_out` (media domain) next to the untouched `script_*` values, instead of overwriting `start_timecode`. Existing overrides are migrated on load.
3. Run the **Premiere experiment** (decision 3). Based on the result, either keep XML on media time (and label it) or apply the conform offset in the XML.
4. MCP: `get_masked_script_and_aroll` and `get_workspace_status` report `script_in/out`, `premiere_tc_in/out`, and `times_used_for_xml` explicitly, and the description stops calling the raw value "conformed". The auto-conform setting is documented as display and copy only, unless the experiment says otherwise.
5. Tests: same item gives the same numbers on card, clipboard, MCP and XML; toggling conform changes display and copy only (or the XML, if decision 3 says so, but then visibly).

### Phase 3: one edit path, and keep script and cards in sync (cause A + C) — BUILT, see "Phase 3 status" above
1. **Card timestamp editing:** right-click a card timestamp (and double-click) -> "Edit timestamp...", plus numeric In/Out entry in the trimmer's Edit mode. This finally gives `item_timecode_changed` an emitter. Applies decision 2. Edits write the trim override, update the card and the displayed conformed value, and mark the card "edited" with reset.
2. **Script text -> cards:** on Save in edit mode, re-derive items from the edited blocks (reuse the item extraction in `parse_docx_file` as a function over blocks, with the same reconcile), then refresh cards. Timestamps typed in the script now show on the card.
3. **Cards -> script text (optional, behind a setting):** when you trim or edit a card, offer to write the new value back into the script paragraph so the script reads what you decided. Default off.
4. **Conflict rule made visible:** if an override disagrees with the script text, the card shows both (script value in the tooltip, "edited" marker) instead of silently preferring one.
5. ~~Save button~~ done in Phase 1 (labels renamed, project-only, no .docx export).
6. Tests: script edit -> card updates; card edit -> survives conform toggle and re-import; label and tooltip tests.

### Phase 4: AI sees every possible cut inside a line (cause D) — BUILT (steps 1, 3, 4, 5, 6, 7), see "Phase 4 status" below. Step 2 (loosen the automatic split) deliberately NOT built.
Principle kept: **the silence detector produces the candidates, Whisper only labels them, the AI only picks.**
1. **Sub-line cut candidates in the engine.** For every Whisper line, find every silence (speech island boundary, or a quiet dip >= `candidate_gap_s`, around 0.12-0.15 s) that falls between two words, using the word times already in the transcript JSON. Output as `internal_cuts` on the line: `{id, after_word_index, text_before_tail, text_after_head, silence_sec, global_time, kind: gap|breath, strength}`.
2. **Loosen the automatic split, but safely.** Keep the current rule (punctuation + 0.70 s) as the default. Add a second pass that can split without punctuation when the silence is clearly a sentence boundary (long relative to that speaker's in-sentence gaps). Both settings surface in Review so you can tune them.
3. **Give the AI the data.** `get_vo_segments` adds `internal_cuts` to each line (small: a few entries per line, not the thousands of word dicts that `slim_segments` exists to avoid). New on-demand tool `get_vo_words(segment_id)` returns the words with global times and the silence after each, for the rare line that needs it.
4. **Lock by candidate, not by guess.** `simulate_aroll_lock` accepts `after_cut_id` (an `internal_cuts` id). It resolves to exact times from the waveform, validated. If the AI gives only seconds inside a merged line, the lock is **flagged** (`snapped_cuts` with distance) and, if it would have to move more than a threshold, reported instead of silently landing on a neighbour.
5. **Script-guided check:** after assembly, the export reports for each A-roll the script paragraph before/after and the VO words on each side of the chosen cut, so a wrong placement is readable ("cut after 'bubble.' before 'We then...'") rather than only a number. This is the trust part.
6. Tests with generated audio: two sentences separated by a 0.25 s pause and a breath-only join must yield cut candidates; a lock by `after_cut_id` lands exactly; a seconds-only lock inside a merged line is flagged.
7. Update `docs/vo-pipeline.md` (built-vs-not status) and the MCP instructions.

### Added before Phase 5: boot freeze and "opening" feedback — BUILT (not yet tried in the installed build)
Two things you reported just before the release, both fixed with tests (`tests/test_open_progress_and_boot.py`).

**1. The app froze for a few seconds after it started.**
- *Cause (measured):* 1 s after the window opened, Rainy built the whole Settings window on the main thread. That took about 5.9 s. Of that, ~3.6 s was the "Core Engines" tab loading the speech engine (`faster_whisper`) just to print a status badge, and ~1 s was starting ffmpeg / ffprobe a few times for version labels. ffmpeg was part of it, not the main cause.
- *Fix:* the engine, speech and hardware status is now gathered on a worker thread (`PreferencesDialog._start_status_refresh`) and the labels fill in when it is done ("Checking..." until then). `get_ffmpeg_status` / `get_ffprobe_status` remember the answer per exe (keyed on size and modified time, so a re-downloaded ffmpeg is asked again). The hardware label never waits for the encoder probe (`get_hardware_status_summary(wait=False)`). A startup worker (`MainWindow._warm_media_tool_checks`) asks ffmpeg once, off the main thread.
- *Result:* the Settings window now builds in about 0.9 s instead of 5.9 s. What is left is ~0.35 s for the MCP tab (it looks for Claude/Cursor on PATH) and normal widget building. It is still pre-built 1 s after start so Settings opens instantly; if you still feel a hitch at start, that is the next thing to trim.

**2. Opening a file gave no feedback in some cases, and you could not back out.**
- *Cause:* the "Reading script" window only covered a brand-new .docx, and it closed before the cards were built (that last stretch is the silent freeze). A .rainyproj, or a .docx that already has a saved project, loaded on the main thread with no window at all, and the drop itself blocked Explorer until it finished.
- *Fix:* one window for every way of opening something (drop, Open menu, Re-import, recents). A project is read on a worker thread (`ProjectLoadWorker`) and then built on screen. The window now stays up until the cards are built. The drop hands the file over after it has finished, so Explorer is free at once.
- *Cancel:* the window has a Cancel button. It works while the file is being read (the worker stops at its next checkpoint, and the result is thrown away). It is greyed out, with a note, for the last step (building the cards on screen), because that step cannot be stopped half way. Cancelling leaves whatever was open untouched, and clears the Re-import flags. Escape still does nothing (too easy to hit by accident).
- *Known small thing:* a cancelled script read may still have saved its parsed copy into the app's cache if it was past its last checkpoint. That cache is not your project and is overwritten on the next read.

### Added before Phase 5: "Est. Total" follows the real VO length — BUILT (not yet tried with your real VO)
- *Before:* the top bar's "Est. Total" only added up the A-roll card lengths, so importing a voiceover changed nothing.
- *Now:* once a VO is imported, "Est. Total" is the length of the whole timeline: **every VO part added up, with silence deleted and the takes/breaths you dropped in the Review tab removed** (what the silence engine keeps). It is not the raw file length. With no VO it stays the A-roll sum, and it goes back to that if the VO is removed. A tooltip on the number says which of the two you are looking at.
- *How:* `vo_assembly.trimmed_vo_seconds(transcript)` adds up the kept ranges (it skips the cut spots, which look at the audio again and are not needed for a length). `WorkspaceView.refresh_vo_length` measures it on a worker thread, so a long transcript never freezes the window, and remembers the answer per transcript file (size + modified time). It re-measures when a script is opened, when a VO is imported, and when the Footage window (with the Review tab) is closed. Until the first measurement finishes, the A-roll sum is shown.
- *Not done:* it does not update live while the Footage window is open (that window covers the screen); it updates when you close it.
- Tests: `tests/test_est_total_vo_length.py`.

### Added before Phase 5: timeline cues (stills on V2, markers) — BUILT (not yet tried in Premiere or with a real AI session)
- *The idea (yours):* the AI should be able to leave things for the editor on the timeline. A **still** says "a photo goes here" (timed, not finished: the AI never has to find the file). A **marker** is the AI raising its hand: unsure, something to do, or a note. If a still's photo is not linked, a marker goes there instead so the spot is never lost. Stills sit on **V2** because A-roll is on V1.
- *Engine* (`src/core/vo_cues.py`): `vo_words` reads Whisper's per-word times from the transcript (already stored for every VO) and puts them on the joined VO clock, flagging words that were cut (deleted silence or a dropped take). Cues are stored on the document (`vo_cues`) and in the `.rainyproj`, in **VO time**, the same clock as the A-roll locks, so a cue stays on its word when A-roll is added or moved.
- *VO time is not the sequence time.* The export slips each A-roll in between VO clips, which pushes everything after it later. So the export maps VO time to a sequence frame itself (`to_sequence_frame`, using where each VO clip actually landed). The AI never does that math; it names a word (`at_word`) and the export reply says where each cue ended up (`timeline_cues`, with `timeline_sec`).
- *In the XML:* stills are clips on a second video track (V2), in 0..duration, never overlapping (a still ends where the next starts, and stops where A-roll begins; two on the same frame leave a marker). Everything else is a **sequence marker** (point marker, `out = -1`), named "AI: add still here", "AI: not sure", "AI: to do" or "AI: note". A cue inside deleted silence sits where the voice next speaks. With no cues the XML is exactly what it was.
- *MCP:* two new tools, `get_vo_words` (words + their VO time + existing cues; narrowable by line id or text) and `set_timeline_cues` (add / remove / clear; only the AI's own cues are touched; a cut word or unknown id is refused with a reason). New guide `cues`; the `xml-export` guide and the tools table mention V2 and markers. `get_vo_words` says "for cues only": A-roll cuts still come from the waveform (`cut_points` / `internal_cuts`), never from word times (the old Phase 4 guard test now checks this instead of "the tool does not exist").
- *Accuracy:* Whisper's word times are rough (a fraction of a second). A photo named by a word starts 0.1 s early on purpose; an exact time the AI passes is used as given.
- *Not built:* no screen in Rainy shows the cues yet (they appear in Premiere, and the AI can list or remove them through the tools). No manual add/delete by the editor. Premiere's handling of XML sequence markers and of a still placed this way is **unverified**: open an export and check the markers show and the stills land on V2 at the right word.
- Tests: `tests/test_vo_cues.py` (17: words, refusals, V2 placement with A-roll pushing the frame by exactly the A-roll's length, missing photo becomes a marker, overlap rules, save/load, and a full round trip over the MCP bridge).

### Phase 5: release
Version bump, full Nuitka build, installer, test on a clean machine (the last releases showed compiled builds break things the source run hides), publish through the usual steps. Phase 1 can ship alone as a patch if you want the freeze fix out first.

## Not done / risks
- Nothing in this plan has been run; the *(to prove)* items are the first tests.
- Phase 2 touches how overrides are stored; it needs a one-way migration and a backup of the project file first.
- Phase 4's candidate threshold is a tuning question and needs your real VO files to set well.
