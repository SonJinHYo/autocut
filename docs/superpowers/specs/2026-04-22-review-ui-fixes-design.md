# Review UI Fixes — Design Spec

**Date:** 2026-04-22
**Scope:** Five independent fixes/enhancements to the browser-based review UI
(`static/review.html`, `review_server.py`, `segment_analyzer.py`,
`segment_ops.py`).

---

## 1. Goals

Ship these five changes in a single plan:

1. **DEL-block padding bug** — head/tail padding of an OK/FIX block adjacent to
   a DEL (NG) block cannot extend into the DEL time range. Fix so padding can
   span the DEL block entirely, stopping only at the next OK/FIX boundary.
2. **FIX text-edit scope bug** — the inspector's text-edit textarea targets
   only the corrected fragment, not the full block sentence. Fix so it always
   shows and saves the whole block text.
3. **Drag-based padding** — replace the Inspector's `−`/`+` padding buttons
   with drag handles on the left/right edges of OK/FIX blocks in the timeline.
4. **Playhead-synced selection** — the segment under the playhead becomes the
   selected segment automatically while playing.
5. **Last-click marker** — the timeline retains a visible marker at the
   user's most recent click position, distinct from the playhead.

Non-goals: anything touching export, STT, or the non-review code paths. No
refactoring beyond what these fixes require.

---

## 2. Current State (Reference)

Key existing behavior the design builds on:

- **`segment_analyzer.generate_cut_list`** (lines 640–714): computes
  `cut_start` / `cut_end` from `eff_start − HEAD_PADDING − head_extra` and
  `seg.end + TAIL_PADDING + tail_extra`. Post-processing clamps:
  1. Adjacent OK/FIX: split at midpoint (lines 681–688).
  2. Any NG range: `cut_start`/`cut_end` clipped to the NG boundary
     (lines 697–714). **This clamp is the source of bug #1.**
- **`segment_ops.adjust_padding`**: applies a delta to `head_extra`/`tail_extra`,
  floor `−(seg_dur − 0.05)`. Allows negative values (trim-into-word).
- **`static/review.html`**:
  - Inspector textarea initial text for FIX blocks comes from
    `seg.corrections[0].fixed` — the corrected fragment. **Bug #2.**
  - Padding adjusted through `−`/`+` buttons calling `/api/adjust-padding`.
  - Timeline `pointerdown` → pan (drag) OR seek + select (click).
  - `currentPlayingIdx` tracked in `syncCurrentPlaying()` but no visual effect
    on segment blocks (today the playhead line is the only "where we are" cue).
  - No persistent click marker.

---

## 3. Design

### 3.1 DEL-block padding (Fix #1)

**File:** `segment_analyzer.py`

Delete the forbidden-range clamping block (approx. lines 697–714). Rationale:

- The adjacent-OK/FIX clamp (lines 681–688) already iterates `ok_segments`
  (OK + FIX only — NG segments never appear in this list). That loop protects
  any two OK/FIX neighbors even when one or more NG segments sit between them
  in the timeline. So after dropping the NG clamp, padding may grow across
  NG time ranges, but will still be bisected mid-way before it crosses into
  the *next* OK/FIX.
- `head_extra`/`tail_extra` can already go negative (trim-into-word) and that
  behavior is preserved.

Update the surrounding comment to reflect the new rule:
*"Padding may extend across NG/SILENCE time ranges; only OK/FIX blocks clamp
each other at the midpoint."*

No new API surface. Existing `/api/adjust-padding` payload unchanged.

### 3.2 FIX text-edit targets whole block (Fix #2)

**File:** `static/review.html` — `renderInspector` (textarea init) and
`applyTextEdit`.

Two edits:

1. **Textarea initial value**: always use `seg.text || seg.original_text` — the
   full (post-correction) sentence. Drop the `seg.corrections[0].fixed` branch.
   Works uniformly for OK and FIX blocks.
2. **`applyTextEdit` save path**: compute corrections against the *original*
   full sentence, not the currently-displayed one:
   - `original = seg.original_text || seg.text`
   - `fixed = editTextDraft`
   - "No change" guard: `editTextDraft === seg.text`
   - `corrections = fixed.trim() ? [{original, fixed}] : []`

Server logic in `/api/update-segment` stays unchanged — it already writes
`corrected_text` + sets status to FIX/OK as appropriate.

### 3.3 Drag-based padding (Fix #3)

**Files:** `static/review.html` (both removal of existing UI and new drag
behavior).

**Remove:** the `Padding (±100ms)` row in the Inspector (approx. lines
1482–1508 in `renderInspector`). Also drop the `머리`/`꼬리` pad-btn HTML and
the `resetPadding` button.

**Preserve:** `adjustPadding` JS function — it backs the drag handler. Also
remove `resetPadding` from the client since no UI affordance calls it anymore
(`/api/adjust-padding action=reset` stays on the server for any future use).
The `M` / `Del` keyboard shortcuts and all other Inspector actions are
untouched.

**Drag interaction:**

- OK/FIX segment blocks get two edge-hit zones (invisible, 6px wide each):
  one on the left edge, one on the right. Implemented as child `<div>`s with
  class `.tl-seg-edge.left` / `.tl-seg-edge.right`, `cursor: ew-resize`,
  `pointer-events: auto`, z-index above the block interior.
- NG / SILENCE blocks do not get edge zones.
- `attachTimelineHandlers` `pointerdown` gains a pre-check: if the event
  target (or its ancestor within the block) has `.tl-seg-edge`, enter
  **edge-drag mode** instead of creating a `panStart`.
  - Edge-drag state: `{ segIdx, side: 'head'|'tail', startX, startPx, origHeadExtra, origTailExtra, moved, pointerId }`.
  - 3px move threshold before drag "commits" (mirrors existing pan threshold).
    If the pointer releases before the threshold is crossed, edge-drag is
    abandoned and the event falls through to the block's normal click path
    (seek + select). That keeps the edge pixels usable as a seek target, not
    a dead zone.
  - `pointermove` (after threshold): recompute `head_extra`/`tail_extra`
    from dx (seconds = `dx / pxPerSec`), respecting the existing
    `−(seg_dur−0.05)` floor. Apply live to a local copy and visually update
    the block's `left`/`width` plus the associated `.tl-pad`/`.tl-pad-trim`
    overlay — no server roundtrip mid-drag.
  - `pointerup`: send the net delta (new − original) to
    `POST /api/adjust-padding` with `action=adjust` and the appropriate
    `side`; on success `refreshFromCutList` re-renders from authoritative
    server state.
  - `pointercancel`: revert local visual state (no server call).
- The existing pan/seek path (non-edge pointerdown) is unchanged.

**Why delta vs. absolute:** server API already supports deltas. Absolute
would require a new endpoint or carrying `HEAD_PADDING`/`TAIL_PADDING` to
the client. Delta also composes cleanly if we later batch multiple edits.

### 3.4 Playhead-synced selection (Fix #4)

**File:** `static/review.html` — `syncCurrentPlaying`.

- While `!player.paused`: when `currentPlayingIdx` changes, call
  `selectSegment(currentPlayingIdx)` to update `selectedIdx`, visual
  highlight, and Inspector.
- While paused: do not auto-change selection. The user's explicit click
  selection wins. (Clicking the timeline while playing also seeks + starts
  playback; the next playhead-sync tick then reselects from the new
  position, which is the natural outcome.)
- `findPlayingIdx` returns `-1` inside NG/SILENCE — in that case, **keep the
  previously-selected block** rather than clearing. Avoids the inspector
  blinking while the playhead crosses a brief DEL.
- `editTextDraft` guard: selection changes wipe `editTextDraft` today (via
  `selectSegment`). That behavior is preserved, but since textarea edits
  happen almost exclusively while paused, the playhead-sync case rarely hits
  an active draft. Accepted tradeoff.

### 3.5 Last-click marker (Fix #5)

**File:** `static/review.html`.

- New module-level state: `let lastClickT = null;`
- New DOM element inside `.tl-content`, sibling of `.tl-playhead`:
  `<div class="tl-click-marker" id="tl-click-marker" style="display:none"></div>`
  styled as a 2px **dashed cyan** vertical line (distinct from the white solid
  playhead) with a light glow.
- `onPointerEnd` click branch sets `lastClickT = clickT` and calls
  `updateClickMarker()`.
- `updateClickMarker()` positions the element at `lastClickT * pxPerSec` and
  shows it (unless `lastClickT == null`).
- `renderTimeline` and `zoomAtClientX` call `updateClickMarker()` at the end
  so the marker survives zoom/pan.
- Marker position is **not** affected by playback, seeks from keyboard,
  or mini-map clicks — only by timeline clicks. (Mini-map seek is pure scrub,
  not a "click-to-mark" action.)

---

## 4. Data / State Summary

No schema changes to `flat_segments` or `cut_list`. No new API endpoints.
New client-only state: `lastClickT`, edge-drag transient state. DOM additions:
`.tl-seg-edge` (×2 per OK/FIX block) and `.tl-click-marker` (×1 global).

---

## 5. Testing Plan

Automated unit coverage where the change is server-side:

- `tests/test_segments.py` (or new adjacent test file):
  - `generate_cut_list` with a fixture of `OK, NG, OK`: padding on both OK
    blocks extends across the NG range up to the midpoint between them.
  - `OK, NG, OK, NG, OK`: transitive case — same rule with two NGs.
  - Edge case: NG at the very start / end of the timeline (head of first OK,
    tail of last OK) — no clamp at timeline boundary other than the
    existing `max(0, …)` on `cut_start`.
  - Regression: `OK, OK` adjacency still bisects at midpoint.

Manual UI verification (no automation):

- Load a project with DEL blocks adjacent to OK — confirm padding can be
  dragged past the DEL boundary.
- Edit a FIX block's text: textarea shows the full sentence; editing a word
  and saving produces a correction reflecting the full before/after.
- Drag both edges of an OK block in the timeline; verify live feedback,
  snap to server truth on release, and that clicking the edge without
  dragging still seeks.
- Play the timeline — selection follows playhead through OK/FIX blocks,
  pause keeps current selection, click-select overrides during pause.
- Click at various points of the timeline — marker stays put across zoom,
  pan, play, and keyboard seek.

---

## 6. Risks / Open Questions

- **FIX text save regressions** — current `applyTextEdit` already looks
  correct for full-text, but the textarea was seeded with a fragment, so
  users who relied on "edit just the fix" will notice the change. This is
  the intended behavior change, not a regression.
- **Edge-drag vs. click ambiguity** — the 3px threshold mirrors the pan
  threshold. If the user intends a seek at the precise edge pixel, they'll
  need to click slightly inside. Acceptable; the edges are visually dim
  anyway (inside the block's own width).
- **Playhead-sync during NG skip in edited mode** — the playhead jumps over
  NG ranges; `currentPlayingIdx` transitions between two OK blocks with no
  `-1` intermediate. Selection follows correctly.
