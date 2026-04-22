# Review UI Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship five independent review-UI fixes: DEL-adjacent padding can now span across the NG block, FIX text editing targets the whole block, padding is adjusted by dragging timeline block edges (replacing the ±/reset buttons), the selected segment auto-syncs with the playhead during playback, and the timeline shows a persistent last-click marker.

**Architecture:** Minimal, surgical edits to the existing review stack. The only backend change is the removal of a clamping block in `segment_analyzer.py` (#1). Everything else lives in `static/review.html`, which already implements all needed plumbing (inspector, timeline rendering, padding API calls). New client-only state: edge-drag transient + `lastClickT`.

**Tech Stack:** Python 3 / Flask (server), vanilla JS + CSS in a single HTML file (client), pytest for server tests.

**Spec:** `docs/superpowers/specs/2026-04-22-review-ui-fixes-design.md`

---

## File Map

- **Modify:** `segment_analyzer.py` — remove NG forbidden-range clamp (#1)
- **Modify:** `tests/test_segments.py` — invert the forbidden-region assertion to match the new behavior
- **Modify:** `static/review.html` — all four client-side fixes (#2, #3, #4, #5)

No new files. No schema changes. No new API endpoints.

---

## Task 1: Remove NG-boundary clamp (Fix #1)

Allow OK/FIX head/tail padding to extend across adjacent NG (DEL) segments.
The adjacent OK/FIX midpoint clamp (already present) handles the only
protection we need.

**Files:**
- Modify: `segment_analyzer.py` (the forbidden-range loop, approx. lines 690–714)
- Modify: `tests/test_segments.py` (class `TestGenerateCutList`)

- [ ] **Step 1: Update the existing `test_padding_does_not_enter_forbidden_region` to assert the NEW behavior, and add a coverage case for OK↔NG↔OK midpoint clamping.**

The test currently fails if padding crosses into a NG range. After Fix #1 it should pass when padding *does* cross, stopping only at the midpoint with the next OK.

> **Implementation note:** The timing constants in the code blocks below were tightened during implementation so that the padded boundaries actually overlap (`HEAD_PADDING=0.15` / `TAIL_PADDING=0.25` are small enough that the plan's original draft spacings left a gap and the midpoint clamp never fired). The tests as committed in `tests/test_segments.py` are authoritative; the numbers here are preserved as the draft intent.

Open `tests/test_segments.py`, locate the `test_padding_does_not_enter_forbidden_region` method inside `class TestGenerateCutList` (near line 476), and replace it with:

```python
    def test_padding_crosses_ng_to_midpoint_with_next_ok(self):
        """Padding may extend across an adjacent NG range. Two OK blocks
        separated only by a NG block should clamp at the MIDPOINT between
        the two OK blocks' padded boundaries, not at the NG boundary.

        This reverses the previous rule (NG was a hard barrier). Rationale:
        NG time is just user-removed audio — padding should be free to
        borrow that silence/reverb tail; only OK/FIX neighbors need a
        midpoint split to avoid overlap.
        """
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.05, 1.3, status="NG", reason="manual"),
            make_speech(["B"], 1.4, 2.4, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        first, second = cut["segments"]
        # Both cut_ends/starts must end up at the same midpoint value
        # (they can't be exactly equal due to rounding, but within 1ms).
        assert first["cut_end"] > 1.05 + 1e-6, (
            "tail padding must now extend past NG start"
        )
        assert second["cut_start"] < 1.3 - 1e-6, (
            "head padding must now extend back past NG end"
        )
        # Midpoint clamp: the two padded boundaries meet in the middle.
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3

    def test_padding_crosses_multiple_ng_segments(self):
        """Transitive case: OK → NG → NG → OK. Padding still meets
        only at the midpoint between the two OK blocks."""
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.1, 1.4, status="NG", reason="manual"),
            make_speech(["Y"], 1.5, 1.8, status="NG", reason="manual"),
            make_speech(["B"], 1.9, 2.9, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        first, second = cut["segments"]
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3

    def test_padding_at_timeline_edges_with_ng(self):
        """NG at the very start / end of the timeline does not prevent
        OK padding. Only the existing `max(0, …)` on cut_start applies
        at t=0."""
        segs = [
            make_speech(["X"], 0.0, 0.3, status="NG", reason="manual"),
            make_speech(["A"], 0.5, 1.5, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["Y"], 1.7, 2.0, status="NG", reason="manual"),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        only = cut["segments"][0]
        # head padding extends back into the leading NG (and stays >= 0)
        assert only["cut_start"] < 0.3
        assert only["cut_start"] >= 0.0
        # tail padding extends forward into the trailing NG
        assert only["cut_end"] > 1.7
```

- [ ] **Step 2: Run the rewritten tests to confirm they FAIL against the current clamp logic.**

Run:
```bash
uv run --with pytest pytest tests/test_segments.py::TestGenerateCutList -v 2>&1 | tail -25
```

Expected: The three new tests fail (`test_padding_crosses_ng_to_midpoint_with_next_ok`, `test_padding_crosses_multiple_ng_segments`, `test_padding_at_timeline_edges_with_ng`). Other tests in `TestGenerateCutList` should be unaffected except `test_head_tail_padding`, which already fails on main — leave it; it's out of scope.

- [ ] **Step 3: Delete the NG forbidden-range clamp in `segment_analyzer.py`.**

Open `segment_analyzer.py`. Locate the block starting with the comment "Clamp OK padding so it never enters NG time ranges" (around line 690). Delete the entire block: the long comment plus the `forbidden = sorted(...)` assignment plus the `for ok in ok_segments:` loop with its two nested `for ... in forbidden` blocks. Stop just before the `def _seg_audible(s):` function (the existing OK-OK midpoint clamp at lines 681–688 STAYS).

After deletion, the surrounding region should look like:

```python
    # Ensure padding doesn't overlap between adjacent OK segments
    for i in range(1, len(ok_segments)):
        prev_end = ok_segments[i - 1]["cut_end"]
        curr_start = ok_segments[i]["cut_start"]
        if curr_start < prev_end:
            mid = (prev_end + curr_start) / 2
            ok_segments[i - 1]["cut_end"] = round(mid, 3)
            ok_segments[i]["cut_start"] = round(mid, 3)

    # Note: padding may extend across NG/SILENCE time ranges; only
    # OK/FIX neighbors clamp each other (via the midpoint split above).
    # NG time is user-removed audio, free for adjacent OK/FIX to borrow
    # as acoustic padding.

    def _seg_audible(s):
```

- [ ] **Step 4: Run the tests again to confirm they now pass.**

Run:
```bash
uv run --with pytest pytest tests/test_segments.py::TestGenerateCutList -v 2>&1 | tail -25
```

Expected: the three new tests pass. `test_head_tail_padding` is still failing (pre-existing, out of scope — do not attempt to fix in this plan).

- [ ] **Step 5: Commit.**

```bash
git add segment_analyzer.py tests/test_segments.py
git commit -m "$(cat <<'EOF'
fix(cut-list): allow OK/FIX padding to span adjacent NG ranges

Previously the NG forbidden-range loop clamped cut_start/cut_end to NG
boundaries, so when a DEL block sat next to an OK block the user could
not extend head/tail padding through it. NG time is user-removed audio
and has no acoustic meaning to preserve; only OK/FIX neighbors need to
respect each other, which the existing OK-OK midpoint clamp already
handles.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 2: FIX text-edit targets whole block (Fix #2)

The inspector's text-edit textarea currently seeds with `seg.corrections[0].fixed` (a fragment) for FIX segments. Change it to always show the full block sentence, and adjust save to use the original full sentence as the correction's `original`.

**Files:**
- Modify: `static/review.html` (two spots: `renderInspector` textarea init + `applyTextEdit`)

- [ ] **Step 1: Replace the textarea initial-text computation in `renderInspector`.**

Find the block (around lines 1512–1516):

```javascript
  // Text-edit textarea (slice UI moved to the main timeline — Alt+drag)
  if (!isSil && seg.words && seg.words.length) {
    const initialText = seg.corrections && seg.corrections.length && seg.corrections[0].fixed
      ? seg.corrections[0].fixed
      : (seg.text || seg.original_text || '');
    if (editTextDraft === '') editTextDraft = initialText;
```

Replace with:

```javascript
  // Text-edit textarea (slice UI moved to the main timeline — Alt+drag)
  if (!isSil && seg.words && seg.words.length) {
    // Always seed with the full (post-correction) sentence. For OK blocks
    // seg.text IS the original; for FIX blocks seg.text is corrected_text
    // per generate_cut_list (segment_analyzer line ~648).
    const initialText = seg.text || seg.original_text || '';
    if (editTextDraft === '') editTextDraft = initialText;
```

- [ ] **Step 2: Replace `applyTextEdit` so it diffs against the ORIGINAL full sentence.**

Find the function (around lines 1597–1620):

```javascript
async function applyTextEdit() {
  if (selectedIdx < 0) return;
  const seg = allSegments[selectedIdx];
  const original = seg.text || seg.original_text || '';
  if (editTextDraft === original) { toast('변경 없음'); return; }
  const corrections = editTextDraft.trim()
    ? [{original, fixed: editTextDraft}]
    : [];
  const resp = await fetch('/api/update-segment', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      start: seg.start,
      corrected_text: editTextDraft,
      corrections,
    }),
  });
  const r = await resp.json();
  if (r.ok) {
    editTextDraft = '';
    refreshFromCutList(r.cut_list);
    refreshUndoBtn();
    toast('텍스트 저장됨');
  } else toast('텍스트 실패: ' + (r.error||'unknown'), true);
}
```

Replace with:

```javascript
async function applyTextEdit() {
  if (selectedIdx < 0) return;
  const seg = allSegments[selectedIdx];
  // The correction's "original" must be the PRE-correction text so that
  // re-editing a FIX block still produces a single whole-sentence
  // replacement (rather than stacking corrections on top of each other).
  const original = seg.original_text || seg.text || '';
  const fixed = editTextDraft;
  // "No change" judged against what the user is currently seeing
  // (seg.text = corrected_text for FIX, raw text for OK).
  if (fixed === (seg.text || seg.original_text || '')) {
    toast('변경 없음');
    return;
  }
  const corrections = fixed.trim()
    ? [{original, fixed}]
    : [];
  const resp = await fetch('/api/update-segment', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      start: seg.start,
      corrected_text: fixed,
      corrections,
    }),
  });
  const r = await resp.json();
  if (r.ok) {
    editTextDraft = '';
    refreshFromCutList(r.cut_list);
    refreshUndoBtn();
    toast('텍스트 저장됨');
  } else toast('텍스트 실패: ' + (r.error||'unknown'), true);
}
```

- [ ] **Step 3: Manually verify.**

No automated test (UI behavior). Start the review server (see `main.py` / `autocut.py` for entry) against a project that already has FIX blocks. Confirm:

1. Select an OK block → textarea shows the full sentence (no change from before).
2. Select a FIX block → textarea shows the **full corrected sentence**, not just the corrected fragment.
3. Edit the FIX block's text and press 저장 → toast shows "텍스트 저장됨". Re-select the block → textarea still shows the edited full sentence.
4. Re-edit and save again → it doesn't stack a second nested correction; the block still reports one `corrections` entry in its segments JSON (check `main.py` output directory or the 편집본 생성 JSON export).

- [ ] **Step 4: Commit.**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
fix(review-ui): FIX block text edit targets the whole sentence

The inspector's text-edit textarea used to seed with
seg.corrections[0].fixed (just the corrected word/phrase), so editing
a FIX block lost the surrounding sentence context. Always seed with
the full (post-correction) sentence and diff the save against the
original sentence so repeated edits don't nest corrections.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 3: Drag-based padding in the timeline (Fix #3)

Replace the Inspector `−`/`+`/초기화 padding buttons with drag handles on the left/right edges of OK/FIX segment blocks.

**Files:**
- Modify: `static/review.html` — CSS, `renderTimeline`, `renderInspector`, `attachTimelineHandlers`, and a new helper `adjustPaddingDelta`.

- [ ] **Step 1: Remove the Inspector padding UI.**

Find the padding-controls block inside `renderInspector` (around lines 1481–1508):

```javascript
    // Padding controls for OK/FIX
    if (seg.cut_start != null && seg.cut_end != null) {
      // Display signed millisecond values — negative means cut_start has
      // advanced past the effective speech start (or cut_end has retreated
      // before seg.end), trimming into the word itself.
      const headMs = Math.round((effStart - seg.cut_start) * 1000);
      const tailMs = Math.round((seg.cut_end - seg.end) * 1000);
      const headExtra = Math.round((seg.head_extra || 0) * 1000);
      const tailExtra = Math.round((seg.tail_extra || 0) * 1000);
      const hasExtras = headExtra !== 0 || tailExtra !== 0;
      const fmtExtra = (ms) => ms === 0 ? '' : ` (${ms > 0 ? '+' : ''}${ms})`;
      actionsHtml += `<div class="insp-row-label">Padding (±100ms)</div>
      <div class="insp-row">
        <div class="pad-group">
          <span class="pad-side">머리</span>
          <button class="pad-btn" onclick="adjustPadding('head',-0.10)">−</button>
          <span class="pad-val">${headMs}ms${fmtExtra(headExtra)}</span>
          <button class="pad-btn" onclick="adjustPadding('head',0.10)">+</button>
        </div>
        <div class="pad-group">
          <span class="pad-side">꼬리</span>
          <button class="pad-btn" onclick="adjustPadding('tail',-0.10)">−</button>
          <span class="pad-val">${tailMs}ms${fmtExtra(tailExtra)}</span>
          <button class="pad-btn" onclick="adjustPadding('tail',0.10)">+</button>
        </div>
        <button class="btn" ${hasExtras?'':'disabled'} onclick="resetPadding()">초기화</button>
      </div>`;
    }
```

Delete the entire block.

Also delete the now-unused client function `resetPadding` (around lines 1584–1595):

```javascript
async function resetPadding() {
  if (selectedIdx < 0) return;
  const seg = allSegments[selectedIdx];
  if (seg.cut_start == null) return;
  const resp = await fetch('/api/adjust-padding', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({start: seg.start, action: 'reset'}),
  });
  const r = await resp.json();
  if (r.ok) { refreshFromCutList(r.cut_list); refreshUndoBtn(); }
  else toast('초기화 실패: ' + (r.error||'unknown'), true);
}
```

(The `/api/adjust-padding action=reset` endpoint on the server stays — unused clients are fine.)

- [ ] **Step 2: Add CSS for the edge-hit zones.**

Find the `.tl-seg-cut { … }` rule (around line 321) and add a new rule immediately BEFORE it:

```css
.tl-seg-edge{
  position:absolute;top:0;bottom:0;width:6px;
  cursor:ew-resize;z-index:6;background:transparent;
}
.tl-seg-edge.left{left:0}
.tl-seg-edge.right{right:0}
.tl-seg-edge:hover{background:rgba(255,255,255,0.08)}
.tl-seg.ng .tl-seg-edge,
.tl-seg.sil .tl-seg-edge{display:none}
```

- [ ] **Step 3: Emit the edge elements when rendering OK/FIX segment blocks.**

Locate `renderTimeline` — the per-segment `div.innerHTML = …` block (around lines 1096–1101):

```javascript
    div.innerHTML = `
      <div class="tl-seg-inner">
        <div class="tl-seg-top">${pill} · ${seg.duration.toFixed(1)}s</div>
        <div class="tl-seg-text">${label}</div>
      </div>
    `;
```

Immediately AFTER the `div.innerHTML = …` assignment, add:

```javascript
    if (!isNg && !isSil && seg.cut_start != null && seg.cut_end != null) {
      const leftEdge = document.createElement('div');
      leftEdge.className = 'tl-seg-edge left';
      leftEdge.dataset.edge = 'head';
      leftEdge.dataset.idx = i;
      div.appendChild(leftEdge);
      const rightEdge = document.createElement('div');
      rightEdge.className = 'tl-seg-edge right';
      rightEdge.dataset.edge = 'tail';
      rightEdge.dataset.idx = i;
      div.appendChild(rightEdge);
    }
```

- [ ] **Step 4: Add a module-level edge-drag state variable and a helper to POST a padding delta.**

Find the "Global state" section in `static/review.html` (around line 564). Append to it:

```javascript
// Edge-drag transient state: set on pointerdown on a .tl-seg-edge,
// cleared on pointerup/cancel. Held at module scope so pointermove
// (captured by the viewport) can reach it.
let edgeDragState = null;
```

Then below `adjustPadding` (around line 1582), add a sibling helper:

```javascript
async function adjustPaddingDelta(segStart, side, delta) {
  // Wrapper that posts a signed delta without touching selectedIdx;
  // used by the timeline edge-drag handler which has its own target idx.
  const resp = await fetch('/api/adjust-padding', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({start: segStart, action: 'adjust', side, delta}),
  });
  const r = await resp.json();
  if (r.ok) { refreshFromCutList(r.cut_list); refreshUndoBtn(); }
  else toast('Padding 실패: ' + (r.error||'unknown'), true);
}
```

- [ ] **Step 5: Branch `pointerdown` in the timeline handler to detect edge drags.**

Find `attachTimelineHandlers` (around line 1225). The current `pointerdown` handler is:

```javascript
  vp.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    panStart = {
      x: e.clientX, y: e.clientY,
      scroll0: scrollPx(),
      moved: false,
      target: e.target,
      pointerId: e.pointerId,
    };
    try { vp.setPointerCapture(e.pointerId); } catch (_) {}
    markUserInteraction(1500);
  });
```

Replace with:

```javascript
  vp.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    // Edge-drag has priority over pan/seek when pointerdown hits an
    // .tl-seg-edge. We still setPointerCapture so we get subsequent
    // pointermove/up even if the cursor leaves the element.
    const edgeEl = e.target.closest && e.target.closest('.tl-seg-edge');
    if (edgeEl) {
      const segIdx = parseInt(edgeEl.dataset.idx, 10);
      const seg = allSegments[segIdx];
      if (seg && seg.cut_start != null && seg.cut_end != null) {
        edgeDragState = {
          segIdx,
          segStart: seg.start,
          side: edgeEl.dataset.edge,  // 'head' | 'tail'
          startX: e.clientX,
          origCutStart: seg.cut_start,
          origCutEnd: seg.cut_end,
          segEnd: seg.end,
          segDur: seg.end - seg.start,
          moved: false,
          pointerId: e.pointerId,
          liveDelta: 0,
        };
        try { vp.setPointerCapture(e.pointerId); } catch (_) {}
        markUserInteraction(1500);
        return;
      }
    }
    panStart = {
      x: e.clientX, y: e.clientY,
      scroll0: scrollPx(),
      moved: false,
      target: e.target,
      pointerId: e.pointerId,
    };
    try { vp.setPointerCapture(e.pointerId); } catch (_) {}
    markUserInteraction(1500);
  });
```

- [ ] **Step 6: Branch `pointermove` to update the live drag visually.**

Find the `pointermove` handler just below (around line 1258). Replace:

```javascript
  vp.addEventListener('pointermove', (e) => {
    if (!panStart) return;
    const dx = e.clientX - panStart.x;
    const dy = e.clientY - panStart.y;
    if (!panStart.moved && (Math.abs(dx) > 3 || Math.abs(dy) > 3)) {
      panStart.moved = true;
      vp.classList.add('panning');
    }
    if (panStart.moved) {
      setScrollPx(panStart.scroll0 - dx);
    }
  });
```

With:

```javascript
  vp.addEventListener('pointermove', (e) => {
    if (edgeDragState) {
      const dx = e.clientX - edgeDragState.startX;
      if (!edgeDragState.moved && Math.abs(dx) > 3) {
        edgeDragState.moved = true;
      }
      if (!edgeDragState.moved) return;
      // dx>0 means drag right. For the HEAD edge, dragging right shrinks
      // padding (head_extra smaller); for the TAIL edge, dragging right
      // grows padding (tail_extra larger). Expressed as a delta to the
      // existing head_extra/tail_extra:
      //   head_extra delta = -dx / pxPerSec
      //   tail_extra delta = +dx / pxPerSec
      const dt = dx / pxPerSec;
      const seg = allSegments[edgeDragState.segIdx];
      if (!seg) return;
      const minExtra = -(edgeDragState.segDur - 0.05);
      let delta;
      if (edgeDragState.side === 'head') {
        const origExtra = seg.head_extra || 0;
        delta = -dt;
        const newExtra = Math.max(minExtra, origExtra + delta);
        delta = newExtra - origExtra;
      } else {
        const origExtra = seg.tail_extra || 0;
        delta = dt;
        const newExtra = Math.max(minExtra, origExtra + delta);
        delta = newExtra - origExtra;
      }
      edgeDragState.liveDelta = delta;

      // Visually move the head/tail padding box to preview the result.
      // The server-truth refresh on pointerup will overwrite these
      // ad-hoc DOM changes. The pad elements are tagged with data-idx
      // in Step 7 so we can look them up by segment index.
      const segEl = document.querySelector(`.tl-seg[data-idx="${edgeDragState.segIdx}"]`);
      if (segEl) {
        if (edgeDragState.side === 'head') {
          const newCutStart = edgeDragState.origCutStart - delta;
          const headPad = document.querySelector(
            `.tl-pad.head[data-idx="${edgeDragState.segIdx}"],` +
            `.tl-pad-trim.head[data-idx="${edgeDragState.segIdx}"]`
          );
          if (headPad) {
            const headDelta = seg.start - newCutStart;
            if (headDelta > 1e-3) {
              headPad.className = 'tl-pad head';
              headPad.style.left = (newCutStart * pxPerSec) + 'px';
              headPad.style.width = (headDelta * pxPerSec) + 'px';
            } else if (headDelta < -1e-3) {
              headPad.className = 'tl-pad-trim head';
              headPad.style.left = (seg.start * pxPerSec) + 'px';
              headPad.style.width = ((-headDelta) * pxPerSec) + 'px';
            } else {
              headPad.style.width = '0px';
            }
          }
        } else {
          const newCutEnd = edgeDragState.origCutEnd + delta;
          const tailPad = document.querySelector(
            `.tl-pad.tail[data-idx="${edgeDragState.segIdx}"],` +
            `.tl-pad-trim.tail[data-idx="${edgeDragState.segIdx}"]`
          );
          if (tailPad) {
            const tailDelta = newCutEnd - seg.end;
            if (tailDelta > 1e-3) {
              tailPad.className = 'tl-pad tail';
              tailPad.style.left = (seg.end * pxPerSec) + 'px';
              tailPad.style.width = (tailDelta * pxPerSec) + 'px';
            } else if (tailDelta < -1e-3) {
              tailPad.className = 'tl-pad-trim tail';
              tailPad.style.left = (newCutEnd * pxPerSec) + 'px';
              tailPad.style.width = ((-tailDelta) * pxPerSec) + 'px';
            } else {
              tailPad.style.width = '0px';
            }
          }
        }
      }
      return;
    }
    if (!panStart) return;
    const dx = e.clientX - panStart.x;
    const dy = e.clientY - panStart.y;
    if (!panStart.moved && (Math.abs(dx) > 3 || Math.abs(dy) > 3)) {
      panStart.moved = true;
      vp.classList.add('panning');
    }
    if (panStart.moved) {
      setScrollPx(panStart.scroll0 - dx);
    }
  });
```

- [ ] **Step 7: Tag `.tl-pad` / `.tl-pad-trim` elements with the segment index so the live-drag lookup from Step 6 can find them.**

Back in `renderTimeline` (around lines 1139–1172), locate the four spots where `.tl-pad.head`, `.tl-pad-trim.head`, `.tl-pad.tail`, `.tl-pad-trim.tail` elements are created. For each, add `ph.dataset.idx = i;` or `pt.dataset.idx = i;` right after the `className` assignment. For example:

```javascript
      if (headDelta > 1e-3) {
        const ph = document.createElement('div');
        ph.className = 'tl-pad head';
        ph.dataset.idx = i;          // ← add
        const padW = headDelta * pxPerSec;
```

Repeat for the other three pad types (`'tl-pad-trim head'`, `'tl-pad tail'`, `'tl-pad-trim tail'`).

Also ensure a pad element exists even when it is currently 0-width so the Step 6 live drag can find and grow it. Right after the `if (!isNg && !isSil && seg.cut_start != null && seg.cut_end != null) {` block header, add a fallback that creates zero-width pads for sides that had no delta:

```javascript
    if (!isNg && !isSil && seg.cut_start != null && seg.cut_end != null) {
      const ensureZeroPad = (side) => {
        const d = document.createElement('div');
        d.className = 'tl-pad ' + side;
        d.dataset.idx = i;
        d.style.width = '0px';
        d.style.left = (side === 'head'
          ? seg.start * pxPerSec
          : seg.end * pxPerSec) + 'px';
        track.appendChild(d);
      };
      // Head: positive padding = dashed extension before seg.start.
```

Then at the END of the outer `if (!isNg && !isSil && …)` block (after the tail branch), add:

```javascript
      // If head or tail had no visible pad element yet, create an empty
      // one so the live edge-drag handler has a stable element to mutate.
      if (!track.querySelector(`.tl-pad.head[data-idx="${i}"],` +
                               `.tl-pad-trim.head[data-idx="${i}"]`)) {
        ensureZeroPad('head');
      }
      if (!track.querySelector(`.tl-pad.tail[data-idx="${i}"],` +
                               `.tl-pad-trim.tail[data-idx="${i}"]`)) {
        ensureZeroPad('tail');
      }
    }
```

- [ ] **Step 8: Handle `pointerup` / `pointercancel` for edge drag.**

Still in `attachTimelineHandlers`, find the existing `onPointerEnd` handler (around line 1271). Replace with:

```javascript
  const onPointerEnd = (e) => {
    if (edgeDragState) {
      const st = edgeDragState;
      edgeDragState = null;
      try { vp.releasePointerCapture(st.pointerId); } catch (_) {}
      if (st.moved && Math.abs(st.liveDelta) > 1e-4) {
        // Commit to the server. refreshFromCutList re-renders and
        // overrides our in-flight visual tweaks.
        adjustPaddingDelta(st.segStart, st.side, st.liveDelta);
      } else {
        // No commit — the user clicked the edge but didn't drag past
        // the threshold. Treat as a normal click on the underlying seg.
        const rect = vp.getBoundingClientRect();
        const clickX = st.startX - rect.left + scrollPx();
        const clickT = Math.max(0, Math.min(totalDuration, clickX / pxPerSec));
        player.currentTime = clickT;
        if (player.paused) { player.play().catch(()=>{}); }
        selectSegment(st.segIdx);
      }
      return;
    }
    if (!panStart) return;
    const ps = panStart;
    panStart = null;
    vp.classList.remove('panning');
    try { vp.releasePointerCapture(ps.pointerId); } catch (_) {}

    if (!ps.moved) {
      const rect = vp.getBoundingClientRect();
      const clickX = ps.x - rect.left + scrollPx();
      const clickT = Math.max(0, Math.min(totalDuration, clickX / pxPerSec));
      player.currentTime = clickT;
      if (player.paused) { player.play().catch(()=>{}); }

      const segEl = ps.target.closest('.tl-seg');
      if (segEl) {
        const idx = parseInt(segEl.dataset.idx, 10);
        if (idx !== selectedIdx) {
          selectSegment(idx);
        }
      }
    }
  };
```

Task 5 will layer the `lastClickT` marker updates onto this handler — keep the handler purely about pan/seek/edge-drag for now.

- [ ] **Step 9: Manually verify the drag behavior.**

No automated test. Start the review server and confirm:

1. Hovering near the left or right edge of an OK/FIX block shows the `ew-resize` cursor.
2. Dragging the left edge left → `.tl-pad.head` grows as expected; release → server padding applied, timeline re-renders with the new value.
3. Dragging the left edge right past `seg.start` → switches to `.tl-pad-trim.head` (red hatched trim-into-word).
4. Same for the right edge.
5. A single click on the edge without dragging (< 3px movement) still seeks + selects the block.
6. NG/SIL blocks have no edge handles and drag-panning still works when starting outside any block.
7. Inspector no longer has any padding buttons.

- [ ] **Step 10: Commit.**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): drag timeline block edges to adjust head/tail padding

The ±/초기화 padding buttons in the inspector are removed in favor of
dragging the left/right edges of OK/FIX blocks directly on the timeline.
Click without drag still seeks + selects. NG/SILENCE blocks get no
edge handles.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 4: Playhead-synced selection (Fix #4)

Update `syncCurrentPlaying()` so that during playback the selected segment follows the playhead.

**Files:**
- Modify: `static/review.html` (`syncCurrentPlaying`)

- [ ] **Step 1: Replace `syncCurrentPlaying`.**

Find the function (around line 928):

```javascript
function syncCurrentPlaying() {
  // Currently-playing index is tracked for state only — no visual highlight
  // on the segment block (the playhead line is the sole "where we are" cue).
  const t = player.currentTime;
  currentPlayingIdx = findPlayingIdx(t);
}
```

Replace with:

```javascript
function syncCurrentPlaying() {
  // While playing, the selected segment follows the playhead.
  // While paused, the user's explicit click selection wins.
  const t = player.currentTime;
  const prev = currentPlayingIdx;
  currentPlayingIdx = findPlayingIdx(t);
  if (player.paused) return;
  if (currentPlayingIdx < 0) return;    // playhead is in a NG/SIL gap — keep selection
  if (currentPlayingIdx === prev) return;
  if (currentPlayingIdx === selectedIdx) return;
  // Use selectSegment so visual highlight + inspector both refresh.
  selectSegment(currentPlayingIdx);
}
```

- [ ] **Step 2: Manually verify.**

Start the review server, hit play, and confirm:

1. While playing, the block under the playhead gets the blue `.selected` border and the inspector updates.
2. Pausing mid-playback leaves the selected block as-is.
3. Clicking a different block while paused selects it; resuming playback → selection jumps to the playing block on the next block transition.
4. NG/SILENCE stretches in edited-mode are skipped, so selection hops directly to the next OK.
5. In original-playback mode (edit toggle off), when the playhead enters an NG block the selection stays on the last OK rather than clearing.

- [ ] **Step 3: Commit.**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): selected segment follows the playhead while playing

syncCurrentPlaying now invokes selectSegment when currentPlayingIdx
changes during playback. Paused state preserves the user's click
selection.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 5: Last-click marker (Fix #5)

Persist a visible vertical marker on the timeline at the user's most recent click position, distinct from the playhead.

**Files:**
- Modify: `static/review.html` — CSS, global state, DOM, handlers (`onPointerEnd`, `renderTimeline`, `updateClickMarker`).

- [ ] **Step 1: Add CSS for the marker.**

Find the `.tl-playhead { … }` rule (around line 337). Add this rule immediately after it:

```css
.tl-click-marker{
  position:absolute;top:0;bottom:0;width:2px;
  background:transparent;z-index:9;pointer-events:none;
  border-left:2px dashed #35d3d6;
  box-shadow:0 0 6px rgba(53,211,214,0.55);
}
.tl-click-marker.hidden{display:none}
```

- [ ] **Step 2: Add module state + create the DOM element.**

Add near the `let userInteractingUntil = 0;` line (Global state section, around line 910 or in the earlier block):

```javascript
let lastClickT = null;
```

In `init()` (around line 589), after the `document.getElementById('tl-content')` references are available but before `renderTimeline()` runs, or simply at the top of `renderTimeline` — insert the element if it doesn't exist yet. To minimize intrusion: add it once at the end of `init()` just before `zoomToFit()`:

```javascript
  // Create last-click marker DOM (hidden until the first click).
  const clickMarker = document.createElement('div');
  clickMarker.id = 'tl-click-marker';
  clickMarker.className = 'tl-click-marker hidden';
  document.getElementById('tl-content').appendChild(clickMarker);
```

- [ ] **Step 3: Add `updateClickMarker()` and wire it to render + zoom.**

Append next to `updatePlayheadOnly()` (around line 901):

```javascript
function updateClickMarker() {
  const m = document.getElementById('tl-click-marker');
  if (!m) return;
  if (lastClickT == null) {
    m.classList.add('hidden');
    return;
  }
  m.classList.remove('hidden');
  m.style.left = (lastClickT * pxPerSec) + 'px';
}
```

Call it at the end of `renderTimeline()` (add a line right below `updatePlayheadOnly();` around line 1178):

```javascript
  // Position playhead
  updatePlayheadOnly();
  updateClickMarker();     // ← add
```

And at the end of `zoomAtClientX()` (around line 1314, after `setScrollPx(newScroll);`):

```javascript
  setScrollPx(newScroll);
  updateClickMarker();     // ← add
```

- [ ] **Step 4: Set `lastClickT` on timeline clicks.**

In `attachTimelineHandlers`, inside `onPointerEnd`'s non-drag click branch (around line 1279 — look for `if (!ps.moved) {` then `const clickT = …`), add the marker update:

```javascript
    if (!ps.moved) {
      const rect = vp.getBoundingClientRect();
      const clickX = ps.x - rect.left + scrollPx();
      const clickT = Math.max(0, Math.min(totalDuration, clickX / pxPerSec));
      player.currentTime = clickT;
      if (player.paused) { player.play().catch(()=>{}); }
      lastClickT = clickT;
      updateClickMarker();

      const segEl = ps.target.closest('.tl-seg');
      if (segEl) {
        ...
      }
    }
```

If Task 3 Step 8 was committed already, also add the same two lines inside the edge-drag "no-commit click fallback" branch (the `else` path where `st.moved` is false), so clicks on the edge hit-zone also update the marker:

```javascript
      } else {
        // No commit — treat as a normal click on the underlying seg.
        const rect = vp.getBoundingClientRect();
        const clickX = st.startX - rect.left + scrollPx();
        const clickT = Math.max(0, Math.min(totalDuration, clickX / pxPerSec));
        player.currentTime = clickT;
        if (player.paused) { player.play().catch(()=>{}); }
        lastClickT = clickT;
        updateClickMarker();
        selectSegment(st.segIdx);
      }
```

- [ ] **Step 5: Manually verify.**

Start the review server and confirm:

1. Initial load: no marker visible.
2. Click anywhere on the timeline: a dashed cyan vertical line appears at the click point; the white playhead starts moving (playback) while the cyan marker stays put.
3. Click a different point: marker moves to new point.
4. Zoom in/out, pan → marker stays at the same time (not at the same pixel).
5. Pressing ←/→ (keyboard seek) or scrubbing the mini-map does **not** move the marker.

- [ ] **Step 6: Commit.**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): persistent last-click marker on the timeline

Clicking the timeline now leaves a dashed cyan vertical marker at the
clicked time. Distinct from the white solid playhead, stays put through
zoom/pan/playback. Mini-map scrubbing and keyboard seeks do not update
the marker — only explicit timeline clicks.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Final Verification

After all five tasks are committed:

- [ ] Run `uv run --with pytest pytest tests/test_segments.py -v 2>&1 | tail -30` — new tests pass; pre-existing `test_head_tail_padding` still fails (out of scope).
- [ ] Start the review server on a real project and walk through each of the five features end-to-end:
  1. Pad across a DEL block.
  2. Edit a FIX block's text.
  3. Drag block edges to tune padding.
  4. Play and watch selection follow the playhead.
  5. Click various points and confirm the cyan marker stays.
- [ ] `git log --oneline -6` should show five feature commits stacked on top of the spec commit.
