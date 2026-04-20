# Segment Merge UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 리뷰 UI에서 인접한 SPEECH 세그먼트를 문장 단위로 수동 병합할 수 있는 기능을 추가한다.

**Architecture:** `segment_ops.merge_adjacent_segments(segments, head_idx)` 순수 함수를 구현해 두 SPEECH를 결합하고 사이의 SILENCE를 제거한다. Flask `/api/merge` 엔드포인트가 이를 호출하고 `cut_list`를 재생성한다. `static/review.html`에 각 OK/FIX 세그먼트 옆에 "↑ 합치기" 버튼을 붙여 앞 SPEECH와 병합하게 한다.

**Tech Stack:** Python 3, Flask, pytest, vanilla JS/HTML

---

## File Structure

- **Modify:** `segment_ops.py` — `merge_adjacent_segments` 함수 추가 (위치: `split_segment_at_word` 바로 뒤, `_merge_cut_ranges` 위). `_merge_cut_ranges`가 이미 존재하므로 그대로 재사용.
- **Modify:** `review_server.py` — `/api/merge` POST 엔드포인트 추가 (기존 `excise_time_range_api` 패턴 복제).
- **Modify:** `static/review.html` — 세그먼트 렌더링 루프에 "↑ 합치기" 버튼 추가, `handleMerge(i)` 핸들러 추가.
- **Modify:** `tests/test_segment_ops.py` — `TestMergeAdjacent` 클래스 추가 (기존 `TestMarkNg` 등의 스타일 복제).

---

## Task 1: merge_adjacent_segments 스켈레톤 + OK+OK 해피 패스

**Files:**
- Modify: `segment_ops.py` (add function near line 247, after `split_segment_at_word`)
- Test: `tests/test_segment_ops.py` (add `TestMergeAdjacent` class at end)

- [ ] **Step 1: Write the failing test**

Append to `tests/test_segment_ops.py`:

```python
class TestMergeAdjacent:
    def test_merge_two_ok_speech_adjacent(self):
        segs = [
            make_speech(["안녕하세요"], 0.0, 1.0),
            make_speech(["반갑습니다"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["type"] == "SPEECH"
        assert merged["status"] == "OK"
        assert merged["start"] == 0.0
        assert merged["end"] == 2.0
        assert merged["duration"] == 2.0
        assert merged["text"] == "안녕하세요 반갑습니다"
        assert len(merged["words"]) == 2
        assert merged["words"][0]["word"] == "안녕하세요"
        assert merged["words"][1]["word"] == "반갑습니다"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: FAIL with `AttributeError: module 'segment_ops' has no attribute 'merge_adjacent_segments'`

- [ ] **Step 3: Write minimal implementation**

Insert into `segment_ops.py` just after `split_segment_at_word` (before `_merge_cut_ranges`):

```python
def merge_adjacent_segments(segments: list, head_idx: int) -> bool:
    """Merge segments[head_idx] with the next SPEECH segment.

    SILENCE segments between them are removed. NG segments between block
    the merge. Both head and the resolved tail must be SPEECH with
    status OK or FIX. Returns True on success.

    Mutates `segments` in place: head is replaced by the merged segment,
    tail and any intervening SILENCE are removed.
    """
    if head_idx < 0 or head_idx >= len(segments):
        return False
    head = segments[head_idx]
    if head.get('type') != 'SPEECH':
        return False
    if head.get('status') not in ('OK', 'FIX'):
        return False

    # Scan forward for tail SPEECH, tracking SILENCE to drop
    silence_indices = []
    tail_idx = None
    for j in range(head_idx + 1, len(segments)):
        s = segments[j]
        t = s.get('type')
        if t == 'SILENCE':
            silence_indices.append(j)
            continue
        if t == 'SPEECH':
            if s.get('status') not in ('OK', 'FIX'):
                return False
            tail_idx = j
            break
        return False
    if tail_idx is None:
        return False

    tail = segments[tail_idx]

    # Combine words
    merged_words = (head.get('words') or []) + (tail.get('words') or [])
    if not merged_words:
        return False

    # Base fields
    merged = {
        'type': 'SPEECH',
        'start': head['start'],
        'end': tail['end'],
        'duration': round(tail['end'] - head['start'], 3),
        'words': merged_words,
    }

    head_text = (head.get('text') or '').rstrip()
    tail_text = (tail.get('text') or '').lstrip()
    merged['text'] = (head_text + ' ' + tail_text).strip()

    # Status: FIX if either side is FIX, else OK
    if head.get('status') == 'FIX' or tail.get('status') == 'FIX':
        merged['status'] = 'FIX'
    else:
        merged['status'] = 'OK'

    # Replace head, delete tail and any intervening SILENCE (descending order)
    segments[head_idx] = merged
    for j in sorted(silence_indices + [tail_idx], reverse=True):
        del segments[j]
    return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS (1 test)

- [ ] **Step 5: Commit**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "feat(segment_ops): add merge_adjacent_segments base case"
```

---

## Task 2: 거부 조건 (invalid idx, NG, SILENCE, no next SPEECH)

**Files:**
- Test: `tests/test_segment_ops.py` (extend `TestMergeAdjacent`)
- Modify: `segment_ops.py` (already handles these, add assertions if missing)

- [ ] **Step 1: Write the failing tests**

Append to `TestMergeAdjacent` in `tests/test_segment_ops.py`:

```python
    def test_invalid_index(self):
        segs = [make_speech(["가"], 0.0, 1.0), make_speech(["나"], 1.0, 2.0)]
        assert segment_ops.merge_adjacent_segments(segs, -1) is False
        assert segment_ops.merge_adjacent_segments(segs, 5) is False
        assert len(segs) == 2  # unchanged

    def test_no_next_speech(self):
        segs = [make_speech(["혼자"], 0.0, 1.0)]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 1

    def test_reject_head_ng(self):
        segs = [
            make_speech(["실패"], 0.0, 1.0, status="NG", reason="retake"),
            make_speech(["성공"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_head_silence(self):
        segs = [make_silence(0.0, 1.0), make_speech(["가"], 1.0, 2.0)]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_tail_ng(self):
        segs = [
            make_speech(["가"], 0.0, 1.0),
            make_speech(["나"], 1.0, 2.0, status="NG", reason="retake"),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_ng_between_head_and_tail(self):
        segs = [
            make_speech(["가"], 0.0, 1.0),
            make_speech(["실패"], 1.0, 1.5, status="NG", reason="retake"),
            make_speech(["나"], 1.5, 2.5),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 3
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS (6 new tests — implementation already covers these paths)

If any fail, fix the implementation's guard conditions and re-run.

- [ ] **Step 3: Commit**

```bash
git add tests/test_segment_ops.py
git commit -m "test(segment_ops): cover merge rejection conditions"
```

---

## Task 3: 사이 SILENCE 제거

**Files:**
- Test: `tests/test_segment_ops.py` (extend `TestMergeAdjacent`)

- [ ] **Step 1: Write the failing test**

Append to `TestMergeAdjacent`:

```python
    def test_merge_skips_silence_between(self):
        segs = [
            make_speech(["앞"], 0.0, 1.0),
            make_silence(1.0, 1.8),
            make_speech(["뒤"], 1.8, 2.5),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["start"] == 0.0
        assert merged["end"] == 2.5
        assert merged["text"] == "앞 뒤"
        assert [w["word"] for w in merged["words"]] == ["앞", "뒤"]

    def test_merge_skips_multiple_silences(self):
        segs = [
            make_speech(["하나"], 0.0, 1.0),
            make_silence(1.0, 1.5),
            make_silence(1.5, 2.0),  # degenerate but possible
            make_speech(["둘"], 2.0, 3.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        assert segs[0]["text"] == "하나 둘"
```

- [ ] **Step 2: Run tests**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS (implementation already handles this via `silence_indices` list)

- [ ] **Step 3: Commit**

```bash
git add tests/test_segment_ops.py
git commit -m "test(segment_ops): verify SILENCE removal on merge"
```

---

## Task 4: FIX 상태와 corrections 결합

**Files:**
- Modify: `segment_ops.py`
- Test: `tests/test_segment_ops.py`

- [ ] **Step 1: Write the failing tests**

Append to `TestMergeAdjacent`:

```python
    def test_merge_ok_and_fix_combines_corrections(self):
        segs = [
            make_speech(["안녕"], 0.0, 1.0),
            make_speech(["반갑습니다"], 1.0, 2.0, status="FIX",
                        corrected_text="반갑습니다",
                        corrections=[{"original": "반", "fixed": "밥"}]),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["status"] == "FIX"
        assert merged["corrections"] == [{"original": "반", "fixed": "밥"}]
        assert merged["corrected_text"] == "안녕 반갑습니다"

    def test_merge_two_fix_concats_corrections(self):
        segs = [
            make_speech(["가나"], 0.0, 1.0, status="FIX",
                        corrected_text="가나",
                        corrections=[{"original": "가", "fixed": "각"}]),
            make_speech(["다라"], 1.0, 2.0, status="FIX",
                        corrected_text="다라",
                        corrections=[{"original": "다", "fixed": "닥"}]),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["status"] == "FIX"
        assert merged["corrections"] == [
            {"original": "가", "fixed": "각"},
            {"original": "다", "fixed": "닥"},
        ]
        assert merged["corrected_text"] == "가나 다라"

    def test_merge_two_ok_has_no_corrections_fields(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        merged = segs[0]
        assert "corrections" not in merged or merged["corrections"] == []
        assert "corrected_text" not in merged
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: FAIL on the FIX-related cases (current impl sets status but doesn't merge `corrections` / `corrected_text`).

- [ ] **Step 3: Extend implementation**

In `segment_ops.py`, inside `merge_adjacent_segments`, replace the block that sets `merged['status']` with:

```python
    # Status: FIX if either side is FIX, else OK
    head_corrs = head.get('corrections') or []
    tail_corrs = tail.get('corrections') or []
    combined_corrs = list(head_corrs) + list(tail_corrs)

    if head.get('status') == 'FIX' or tail.get('status') == 'FIX' or combined_corrs:
        merged['status'] = 'FIX'
        merged['corrections'] = combined_corrs
        head_corrected = (head.get('corrected_text') or head.get('text') or '').rstrip()
        tail_corrected = (tail.get('corrected_text') or tail.get('text') or '').lstrip()
        merged['corrected_text'] = (head_corrected + ' ' + tail_corrected).strip()
    else:
        merged['status'] = 'OK'
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS (all tests so far)

- [ ] **Step 5: Commit**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "feat(segment_ops): combine FIX corrections on merge"
```

---

## Task 5: gap_after, head_extra, tail_extra 보존

**Files:**
- Modify: `segment_ops.py`
- Test: `tests/test_segment_ops.py`

- [ ] **Step 1: Write the failing tests**

Append to `TestMergeAdjacent`:

```python
    def test_merge_inherits_tail_gap_after(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, gap_after=0.3),
            make_speech(["B"], 1.0, 2.0, gap_after=0.8),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert segs[0]["gap_after"] == 0.8

    def test_merge_preserves_head_extra_and_tail_extra(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, head_extra=0.1, tail_extra=0.05),
            make_speech(["B"], 1.0, 2.0, head_extra=0.2, tail_extra=0.15),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        assert merged["head_extra"] == 0.1   # head의 값 유지
        assert merged["tail_extra"] == 0.15  # tail의 값 유지

    def test_merge_omits_extras_when_both_sides_lack_them(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        assert "head_extra" not in merged
        assert "tail_extra" not in merged
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: FAIL (current impl does not carry gap_after or extras).

- [ ] **Step 3: Extend implementation**

In `segment_ops.py`, after the corrections block inside `merge_adjacent_segments`, add:

```python
    # gap_after: from tail (what comes after the merged unit)
    if 'gap_after' in tail:
        merged['gap_after'] = tail['gap_after']
    elif 'gap_after' in head:
        merged['gap_after'] = head['gap_after']

    # Padding extras: head's head_extra, tail's tail_extra
    if head.get('head_extra'):
        merged['head_extra'] = head['head_extra']
    if tail.get('tail_extra'):
        merged['tail_extra'] = tail['tail_extra']
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "feat(segment_ops): preserve gap_after and padding extras on merge"
```

---

## Task 6: cut_ranges 결합 + 정규화

**Files:**
- Modify: `segment_ops.py`
- Test: `tests/test_segment_ops.py`

- [ ] **Step 1: Write the failing tests**

Append to `TestMergeAdjacent`:

```python
    def test_merge_concatenates_cut_ranges(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, cut_ranges=[[0.2, 0.4]]),
            make_speech(["B"], 1.0, 2.0, cut_ranges=[[1.2, 1.5]]),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert segs[0]["cut_ranges"] == [[0.2, 0.4], [1.2, 1.5]]

    def test_merge_normalizes_adjacent_cut_ranges(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, cut_ranges=[[0.8, 1.0]]),
            make_speech(["B"], 1.0, 2.0, cut_ranges=[[1.0, 1.3]]),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        # _merge_cut_ranges collapses touching ranges
        assert segs[0]["cut_ranges"] == [[0.8, 1.3]]

    def test_merge_omits_cut_ranges_when_none(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert "cut_ranges" not in segs[0]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: FAIL on cut_ranges cases.

- [ ] **Step 3: Extend implementation**

In `segment_ops.py`, after the gap/extras block inside `merge_adjacent_segments`, add:

```python
    # cut_ranges: concat + normalize. Absolute times, no offset needed.
    head_ranges = head.get('cut_ranges') or []
    tail_ranges = tail.get('cut_ranges') or []
    if head_ranges or tail_ranges:
        merged['cut_ranges'] = _merge_cut_ranges(head_ranges + tail_ranges)
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "feat(segment_ops): concat and normalize cut_ranges on merge"
```

---

## Task 7: suspect_word_indices / reprocessed_word_indices 오프셋 보정

**Files:**
- Modify: `segment_ops.py`
- Test: `tests/test_segment_ops.py`

- [ ] **Step 1: Write the failing test**

Append to `TestMergeAdjacent`:

```python
    def test_merge_offsets_suspect_and_reprocessed_indices(self):
        head = make_speech(["A", "B"], 0.0, 1.0,
                           suspect_word_indices=[1],
                           reprocessed_word_indices=[0])
        tail = make_speech(["C", "D"], 1.0, 2.0,
                           suspect_word_indices=[0],
                           reprocessed_word_indices=[1])
        segs = [head, tail]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        # head has 2 words, so tail's indices shift by +2
        assert merged["suspect_word_indices"] == [1, 2]
        assert merged["reprocessed_word_indices"] == [0, 3]

    def test_merge_omits_index_fields_when_absent(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert "suspect_word_indices" not in segs[0]
        assert "reprocessed_word_indices" not in segs[0]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: FAIL on the offset case.

- [ ] **Step 3: Extend implementation**

In `segment_ops.py`, after the cut_ranges block inside `merge_adjacent_segments`, add:

```python
    # Word-index fields: shift tail indices by len(head.words)
    head_word_count = len(head.get('words') or [])
    for field in ('suspect_word_indices', 'reprocessed_word_indices'):
        head_idx_list = head.get(field) or []
        tail_idx_list = tail.get(field) or []
        if head_idx_list or tail_idx_list:
            merged[field] = list(head_idx_list) + [
                i + head_word_count for i in tail_idx_list
            ]
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_segment_ops.py::TestMergeAdjacent -v`
Expected: PASS

- [ ] **Step 5: Run the full test suite**

Run: `pytest tests/ -v`
Expected: all tests PASS (no regressions).

- [ ] **Step 6: Commit**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "feat(segment_ops): offset word-index fields on merge"
```

---

## Task 8: /api/merge 엔드포인트

**Files:**
- Modify: `review_server.py` (add endpoint after `excise_word_range_api`, around line 334)

- [ ] **Step 1: Add the endpoint**

Insert into `review_server.py` after the closing of `excise_word_range_api` (around line 335, before `@app.route("/api/adjust-padding", ...)`):

```python
@app.route("/api/merge", methods=["POST"])
def merge_api():
    """Merge the SPEECH segment starting at `start` with the next SPEECH.

    Payload: { "start": <float seconds of head segment> }
    SILENCE segments between the head and the next SPEECH are dropped;
    a NG segment between them (or as head/tail) blocks the merge.
    """
    data = request.json or {}
    seg_start = data.get("start")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if seg_start is None:
        return jsonify({"error": "Missing 'start'"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]
    ok = segment_ops.merge_adjacent_segments(flat, idx)
    if not ok:
        # Roll back the history push since we didn't mutate
        if STATE["history"]:
            STATE["history"].pop()
        return jsonify({"ok": False, "error": "Merge rejected"}), 400

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})
```

- [ ] **Step 2: Manual smoke test — happy path**

Start the server against a known segments file (run from project root):

```bash
python -c "
import json, review_server
from review_server import STATE, app
# Build a tiny test state
STATE['flat_segments'] = [
    {'type': 'SPEECH', 'start': 0.0, 'end': 1.0, 'duration': 1.0,
     'text': '앞', 'words': [{'word': '앞', 'start': 0.0, 'end': 1.0}],
     'status': 'OK'},
    {'type': 'SPEECH', 'start': 1.0, 'end': 2.0, 'duration': 1.0,
     'text': '뒤', 'words': [{'word': '뒤', 'start': 1.0, 'end': 2.0}],
     'status': 'OK'},
]
STATE['source_path'] = 'test.m4a'
with app.test_client() as c:
    r = c.post('/api/merge', json={'start': 0.0})
    print('status:', r.status_code)
    print('body keys:', list(r.get_json().keys()))
    print('remaining segments:', len(STATE['flat_segments']))
    print('merged text:', STATE['flat_segments'][0]['text'])
"
```

Expected output:
```
status: 200
body keys: ['cut_list', 'ok']
remaining segments: 1
merged text: 앞 뒤
```

- [ ] **Step 3: Manual smoke test — rejection path**

```bash
python -c "
import review_server
from review_server import STATE, app
STATE['flat_segments'] = [
    {'type': 'SPEECH', 'start': 0.0, 'end': 1.0, 'duration': 1.0,
     'text': '혼자', 'words': [{'word': '혼자', 'start': 0.0, 'end': 1.0}],
     'status': 'OK'},
]
STATE['source_path'] = 'test.m4a'
with app.test_client() as c:
    r = c.post('/api/merge', json={'start': 0.0})
    print('status:', r.status_code)
    print('body:', r.get_json())
    print('history len:', len(STATE['history']))
"
```

Expected: `status: 400`, `body: {'error': 'Merge rejected', 'ok': False}`, `history len: 0` (rollback worked).

- [ ] **Step 4: Commit**

```bash
git add review_server.py
git commit -m "feat(review_server): add /api/merge endpoint"
```

---

## Task 9: UI 버튼 "↑ 합치기"

**Files:**
- Modify: `static/review.html`

- [ ] **Step 1: Add the button to the segment action row**

Open `static/review.html` and locate the action-building block (around lines 872-886). Insert a merge button right before the OK/DEL toggle. Find:

```javascript
    if (isNg) {
      actions += `<button class="seg-btn seg-btn-ok" onclick="event.stopPropagation();toggleStatus(${i},'OK')">OK</button>`;
    } else if (!isSil) {
      actions += `<button class="seg-btn seg-btn-ng" onclick="event.stopPropagation();toggleStatus(${i},'NG')">DEL</button>`;
    }
```

Replace with:

```javascript
    if (isNg) {
      actions += `<button class="seg-btn seg-btn-ok" onclick="event.stopPropagation();toggleStatus(${i},'OK')">OK</button>`;
    } else if (!isSil) {
      // Merge button: absorb this OK/FIX row into the previous OK/FIX row.
      // Scan backward in the rendered list (allSegments) — skip SILENCE rows
      // (server drops them), block on NG rows. Disabled when no predecessor.
      let prevMergeableIdx = -1;
      for (let j = i - 1; j >= 0; j--) {
        const prev = allSegments[j];
        const prevStatus = prev.status || (prev._type === 'ng' ? 'NG' : prev._type === 'sil' ? 'SILENCE' : 'OK');
        if (prevStatus === 'SILENCE') continue;
        if (prevStatus === 'NG') { prevMergeableIdx = -1; break; }
        prevMergeableIdx = j;
        break;
      }
      const canMerge = prevMergeableIdx >= 0;
      actions += `<button class="seg-btn seg-btn-merge" ${canMerge ? '' : 'disabled'} title="앞 문장과 합치기" onclick="event.stopPropagation();handleMerge(${prevMergeableIdx})">↑ 합치기</button>`;
      actions += `<button class="seg-btn seg-btn-ng" onclick="event.stopPropagation();toggleStatus(${i},'NG')">DEL</button>`;
    }
```

IMPORTANT: The button receives the HEAD's index (the resolved previous OK/FIX row in `allSegments`), not the tail's. `handleMerge` must look up the same list.

- [ ] **Step 2: Add the `handleMerge` handler**

Add this function in `static/review.html` just before `handleUndo` (around line 1820). It reuses the module-scoped `allSegments` (same scope as `cutList`) and the same `refreshFromCutList` / `refreshUndoBtn` helpers that `handleUndo` uses:

```javascript
async function handleMerge(headIdx) {
  // headIdx points into allSegments at the OK/FIX row to merge the caller
  // into. The render loop already resolves which predecessor is mergeable
  // (skipping SILENCE, blocking on NG), so here we just send its start.
  if (headIdx < 0) return;
  const all = allSegments || [];
  const headSeg = all[headIdx];
  if (!headSeg || headSeg.start == null) return;
  const resp = await fetch('/api/merge', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({start: headSeg.start}),
  });
  const data = await resp.json();
  if (!data.ok) {
    alert('합치기 실패: ' + (data.error || 'unknown'));
    return;
  }
  closeEditor();
  refreshFromCutList(data.cut_list);
  refreshUndoBtn();
}
```

- [ ] **Step 3: Add minimal styling for the button**

Locate the `.seg-btn` CSS block (search for `.seg-btn{` near the top of the `<style>` section). Add after the existing button class rules:

```css
.seg-btn-merge{background:var(--bg2,#2a2a2a);color:var(--fg,#ddd)}
.seg-btn-merge:hover:not(:disabled){background:var(--bg3,#3a3a3a)}
```

(If the file uses different CSS variable names, match them — these are fallbacks.)

- [ ] **Step 4: Manual browser smoke test**

1. Run the full pipeline on a short clip, or use `--resume` on existing segments:
   ```bash
   python autocut.py <some_short_audio.m4a>
   ```
2. When the review UI opens at `http://localhost:8080`, click "↑ 합치기" on the second OK/FIX segment in the list.
3. Expected: the two segments become one row; text is concatenated; undo (`↶ 되돌리기`) returns to two rows.
4. Click "↑ 합치기" on the first segment: button should be disabled (no previous).
5. Undo once more if needed, confirm UI matches initial state.

- [ ] **Step 5: Commit**

```bash
git add static/review.html
git commit -m "feat(review-ui): add segment merge button"
```

---

## Final verification

- [ ] **Step 1: Full test run**

Run: `pytest tests/ -v`
Expected: all tests PASS.

- [ ] **Step 2: End-to-end manual QA**

Run autocut on a real recording with at least one short ("네.") segment. In the review UI:
1. Merge the short segment into the previous one. Confirm text reads naturally.
2. Confirm the merged segment's audio playback covers both parts without gap.
3. Generate the final output. Confirm SRT contains the merged text as one entry (or auto-split chunks with correct timing).

- [ ] **Step 3: Final commit if any tweaks were needed**

```bash
git status
# If nothing changed, you're done. Otherwise:
git add -A
git commit -m "fix: polish merge UX from E2E test"
```
