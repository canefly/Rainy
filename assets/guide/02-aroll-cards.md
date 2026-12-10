id: aroll-cards
title: A-roll cards
part: 1
part_title: The basics
order: 2

Each A-roll becomes a card on the right of the workspace, in order.

| On the card | What it does |
|---|---|
| Round box at the left | Tick it when you have finished that cue |
| Number and label chip | The cue's row number and its show label, for example **S10E20** (Season 10, Episode 20) |
| **▶** (Play clip on loop) | Opens the clip player and plays the cut on a loop. **Needs the footage to be linked** |
| Start time, **DUR**, end time | The cut's In point, its length and its Out point. **Click a time to copy it** for Premiere Pro |

**Times are conformed for you.** Once your footage is linked, Rainy automatically converts each time to the exact frame (HH:MM:SS:FF) of your clip, so what you copy is what Premiere expects. This is on by default (**Settings, Timecode Conforming Engine, Auto-Conform to SMPTE Timecode**). Without linked footage, the cards show the raw times from the script and the player cannot play the clip. To link your footage: [Link your footage](guide:link-footage).

**Fix a wrong cut precisely.** Press **▶** to open the clip player, then **Edit**. Now you can move the cut exactly where it should be:

| Do this | Keys |
|---|---|
| Set the In point at the playhead | **I** |
| Set the Out point at the playhead | **O** |
| Step one frame back or forward | **←** and **→** |
| Play or pause | **Space** |
| Undo the last change | **Ctrl+Z** |
| Go back to the script writer's original times | **R** |
| Move to the previous or next card | **↑ / P** and **↓ / N** |
| Apply the change and go back to looping | **Edit** button, **Ctrl+S**, **E** or **Esc** |

The timeline strip under the video shows the cut as brackets that you can see and adjust, with zoom, so a wrong cut is easy to spot and fix. The card updates by itself when you apply.

**You decide what counts.** Writers sometimes type a time you must not use, or Rainy misses one.

| Do this | What happens |
|---|---|
| Right-click a card (not on its times), or the time in the script, **Don't use as A-roll** | The card is greyed and struck through. It is left out of the export and the counts. **Use as A-roll again** undoes it |
| Highlight an In and Out in the script (for example `1:23 - 1:30`), right-click, **Use as timestamp** | A new card appears there with the next free number |
| Right-click a card you added | **Change source link** or **Remove timestamp** |

A new card takes the nearest link in the script as its footage, so check it. **Re-import** of the script clears these choices.

Handy: **Edit, Mark All Items Done** ticks everything, and **Edit, Reset All Checklists** clears it.

Next: [Editor Notes](guide:editor-notes)
