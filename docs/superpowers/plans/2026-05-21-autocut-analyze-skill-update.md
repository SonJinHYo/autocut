# AutoCut 스킬 업데이트 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/autocut-analyze` 파이프라인과 리뷰 UI에 5개 변경(자막 문장부호 제거 / 출력 묵음 유지 / 클릭 시 재생 안 함 / cmd·option+휠 단축키 / cmd+b 블럭 스플릿)을 적용한다.

**Architecture:** 서브에이전트가 다루는 `segments.json`은 원본 그대로 두고, 표시·출력 단계(`generate_cut_list` / `generate_srt` / `static/review.html`)에서만 가공한다. 묵음 보존은 인접 OK 청크의 `cut_start`를 앞 청크의 `cut_end`에 맞붙여 ffmpeg concat이 그 사이 묵음을 자연히 포함하게 만든다(`video_editor` 수정 불필요). cmd+b 분할은 `subtitle`이라는 신규 선택 필드로 표시용 자막을 분리한다.

**Tech Stack:** Python 3.12, Flask, pytest, 바닐라 JS(`static/review.html`), ffmpeg.

**Spec:** `docs/superpowers/specs/2026-05-21-autocut-analyze-skill-update-design.md`

---

## 작업 전 참고

- 테스트 실행: `uv run pytest tests/ -q`.
- **기존 베이스라인:** `tests/test_segments.py::TestGenerateCutList::test_head_tail_padding`는 현재 **이미 실패**하는 stale 테스트다(잘못된 assertion). Task 2에서 함께 고친다.
- `static/review.html`은 2048줄 단일 파일이다. 큰 블럭을 교체할 때는 **먼저 해당 범위를 Read**해 정확한 현재 문자열(공백 포함)을 확인한 뒤 Edit하라. Edit의 `old_string`이 공백 때문에 안 맞으면 주변을 Read해 맞춰라.
- 리뷰 UI 수동 검증은 리뷰 서버가 떠 있어야 한다. 기존 `*_segments.json`이 있으면 `uv run python autocut.py <원본파일> --resume`으로 리뷰 UI가 열린다. 즉시 띄울 세션이 없으면, 다음에 리뷰 UI를 열 때 해당 시각 검증을 수행한다.

## File Structure

| 파일 | 책임 | 변경 |
|---|---|---|
| `segment_analyzer.py` | STT 후 세그먼트 가공, cut_list/SRT 생성 | `_clean_subtitle_text` · `_orig_to_output_offset` 추가; `generate_cut_list` 자막 정제 + 묵음 보존; `generate_srt` 재작성 |
| `segment_ops.py` | 세그먼트 구조 편집 헬퍼 | `split_segment_at_playhead` 추가 |
| `review_server.py` | Flask 리뷰 서버 API | `/api/split-segment` 엔드포인트 추가 |
| `static/review.html` | 브라우저 리뷰 UI | 클릭 재생 제거 · 휠 단축키 재구성 · 엣지 드래그 제거 · cmd+b · SILENCE 라벨 |
| `.claude/commands/autocut-analyze.md` | 스킬 문서 | 자막 문장부호 제거 · 출력 묵음 보존 동작 명시 |
| `tests/test_segments.py` | `segment_analyzer` 테스트 | 신규 테스트 추가, stale 테스트 수정 |
| `tests/test_segment_ops.py` | `segment_ops` 테스트 | `split_segment_at_playhead` 테스트 추가 |
| `tests/test_review_server.py` | 리뷰 서버 라우트 스모크 | 신규 파일 |

---

## Task 1: 자막 문장부호 제거 + `subtitle` 우선 적용

기능 1(모든 문장부호 제거)을 구현하고, `generate_cut_list`의 자막 텍스트가 `subtitle`(Task 4에서 설정) → `corrected_text` → `text` 순으로 선택되게 한다.

**Files:**
- Modify: `segment_analyzer.py`
- Test: `tests/test_segments.py`

- [ ] **Step 1: 실패 테스트 작성**

`tests/test_segments.py` 끝에 다음 클래스를 추가한다:

```python
# ── _clean_subtitle_text / 자막 정제 ──────────────────────────────────

class TestCleanSubtitleText:
    def test_removes_sentence_punctuation(self):
        assert segment_analyzer._clean_subtitle_text("안녕하세요.") == "안녕하세요"
        assert segment_analyzer._clean_subtitle_text("정말?") == "정말"
        assert segment_analyzer._clean_subtitle_text("좋아요!") == "좋아요"

    def test_removes_quotes_and_misc(self):
        assert segment_analyzer._clean_subtitle_text('그가 "안녕"이라고') == "그가 안녕이라고"
        assert segment_analyzer._clean_subtitle_text("끝났다…") == "끝났다"
        assert segment_analyzer._clean_subtitle_text("하나, 둘, 셋") == "하나 둘 셋"

    def test_keeps_hangul_latin_digits(self):
        assert segment_analyzer._clean_subtitle_text("2025년 AI 시대") == "2025년 AI 시대"

    def test_collapses_whitespace(self):
        assert segment_analyzer._clean_subtitle_text("가  나   다") == "가 나 다"

    def test_empty_input(self):
        assert segment_analyzer._clean_subtitle_text("") == ""

    def test_cut_list_strips_punct_keeps_original(self):
        segs = [make_speech(["문장입니다."], 0.0, 1.0, status="OK",
                            corrected_text="문장입니다.", corrections=[], gap_after=0.3)]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        assert cut["segments"][0]["text"] == "문장입니다"
        assert cut["segments"][0]["original_text"] == "문장입니다."

    def test_subtitle_field_overrides_text(self):
        segs = [make_speech(["원래", "텍스트"], 0.0, 2.0, status="OK",
                            corrected_text="원래 텍스트", corrections=[],
                            gap_after=0.3, subtitle="대체 자막.")]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        assert cut["segments"][0]["text"] == "대체 자막"
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `uv run pytest tests/test_segments.py::TestCleanSubtitleText -q`
Expected: FAIL — `AttributeError: module 'segment_analyzer' has no attribute '_clean_subtitle_text'`

- [ ] **Step 3: `_clean_subtitle_text` 헬퍼 추가**

`segment_analyzer.py`에서 `def generate_cut_list(segments: list, source_file: str) -> dict:` 줄을 찾아, 그 **바로 앞**에 다음을 삽입한다:

```python
_SUBTITLE_PUNCT_RE = re.compile(r'[^\w\s]', re.UNICODE)


def _clean_subtitle_text(text: str) -> str:
    """자막 표시용으로 모든 문장부호를 제거한다.

    한글·영문·숫자·공백만 남기고 연속 공백을 1칸으로 정리한다. 출력
    단계에서만 적용하므로, 서브에이전트와 effective-start 로직이 쓰는
    세그먼트 원본 텍스트의 문장부호는 그대로 보존된다.
    """
    if not text:
        return text or ""
    cleaned = _SUBTITLE_PUNCT_RE.sub('', text)
    return re.sub(r'\s+', ' ', cleaned).strip()


```

(`re`는 `segment_analyzer.py` 상단에서 이미 import되어 있다.)

- [ ] **Step 4: `generate_cut_list`의 자막 텍스트 라인 교체**

`generate_cut_list` 안의 entry 딕셔너리 구성에서 다음 줄을 찾는다:

```python
            "text": seg.get("corrected_text", seg["text"]),
```

다음으로 교체한다:

```python
            "text": _clean_subtitle_text(
                seg.get("subtitle") or seg.get("corrected_text") or seg["text"]),
```

- [ ] **Step 5: 테스트 통과 확인**

Run: `uv run pytest tests/test_segments.py::TestCleanSubtitleText -q`
Expected: PASS (7 passed)

- [ ] **Step 6: 커밋**

```bash
git add segment_analyzer.py tests/test_segments.py
git commit -m "$(cat <<'EOF'
feat: strip all punctuation from generated subtitles

자막(SRT·리뷰 UI)은 generate_cut_list에서 문장부호를 전부 제거한다.
세그먼트 원본 텍스트는 보존. subtitle 필드 우선순위도 도입.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 2: 출력 묵음 보존 — `generate_cut_list` 경계 처리

NG가 사이에 없는 인접 OK/FIX 쌍은 `cut_start[i] = cut_end[i-1]`로 맞붙여 원본 묵음을 보존한다. NG가 사이에 있으면 현행 중점 클램프를 유지한다.

**Files:**
- Modify: `segment_analyzer.py` (`generate_cut_list`)
- Test: `tests/test_segments.py`

- [ ] **Step 1: 실패 테스트 작성 + stale 테스트 수정**

`tests/test_segments.py`의 `TestGenerateCutList` 클래스 안에 다음 두 메서드를 추가한다:

```python
    def test_no_ng_between_ok_preserves_gap(self):
        """NG 없는 인접 OK 쌍 → 뒤 세그먼트 cut_start가 앞 cut_end에
        맞붙어 그 사이 묵음이 출력에 보존된다."""
        segs = [
            make_speech(["가"], 0.0, 1.0, status="OK",
                        corrected_text="가", corrections=[], gap_after=0.3),
            make_silence(1.0, 4.0),
            make_speech(["나"], 4.0, 5.0, status="OK",
                        corrected_text="나", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        first, second = cut["segments"]
        assert second["cut_start"] == first["cut_end"]

    def test_ng_between_ok_keeps_tight_clamp(self):
        """NG를 사이에 둔 OK 쌍 → 묵음 보존 안 함. 패딩이 겹치면
        중점 클램프(현행 동작)."""
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.05, 1.3, status="NG", reason="manual"),
            make_speech(["B"], 1.35, 2.35, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        first, second = cut["segments"]
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3
```

같은 클래스의 기존 `test_head_tail_padding` 메서드(현재 실패 중인 stale 테스트) **전체**를 다음으로 교체한다:

```python
    def test_head_tail_padding(self):
        """마지막 OK/FIX 세그먼트: head padding은 start 앞으로, tail
        padding은 end 뒤로 적용된다. 직전 OK와는 NG로 분리돼 있어 묵음
        보존 스냅이 아니라 현행 패딩이 그대로 남는다."""
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        second = cut["segments"][1]
        assert second["cut_end"] > second["end"]       # tail padding 적용
        assert second["cut_start"] < second["start"]   # head padding 적용
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `uv run pytest "tests/test_segments.py::TestGenerateCutList::test_no_ng_between_ok_preserves_gap" -q`
Expected: FAIL — `assert` 불일치 (`second["cut_start"]`가 아직 스냅되지 않음)

- [ ] **Step 3: NG 추적 변수 추가**

`generate_cut_list` 안에서 다음 블럭을 찾는다:

```python
    ok_segments = []
    ng_segments = []
    silence_segments = []

    for seg in segments:
```

다음으로 교체한다:

```python
    ok_segments = []
    ng_segments = []
    silence_segments = []

    # ok_segments[i] 앞에(직전 OK 이후) NG가 있었는지 기록
    ok_ng_before = []
    ng_since_last_ok = False

    for seg in segments:
```

- [ ] **Step 4: OK 분기에 추적 기록 추가**

`generate_cut_list` 안에서 다음을 찾는다:

```python
            entry["cut_ranges"] = seg.get("cut_ranges", [])
            ok_segments.append(entry)
        elif seg["status"] == "NG":
```

다음으로 교체한다:

```python
            entry["cut_ranges"] = seg.get("cut_ranges", [])
            ok_segments.append(entry)
            ok_ng_before.append(ng_since_last_ok)
            ng_since_last_ok = False
        elif seg["status"] == "NG":
```

- [ ] **Step 5: NG 분기에 추적 기록 추가**

`generate_cut_list` 안에서 다음을 찾는다:

```python
            ng_segments.append(entry)
        elif seg["status"] == "SILENCE":
```

다음으로 교체한다:

```python
            ng_segments.append(entry)
            ng_since_last_ok = True
        elif seg["status"] == "SILENCE":
```

- [ ] **Step 6: 경계 클램프 루프 교체**

`generate_cut_list` 안에서 다음 블럭 전체를 찾는다:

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
```

다음으로 교체한다:

```python
    # 인접 OK/FIX 세그먼트 경계 처리:
    #  • 사이에 NG 없음 → 원본 묵음 보존: 뒤 세그먼트 cut_start를 앞
    #    cut_end에 맞붙여 두 렌더 청크가 abut → concat 시 묵음 포함.
    #  • 사이에 NG 있음 → NG 데드에어 제거. 패딩이 겹치면 중점 클램프.
    for i in range(1, len(ok_segments)):
        if not ok_ng_before[i]:
            ok_segments[i]["cut_start"] = ok_segments[i - 1]["cut_end"]
        else:
            prev_end = ok_segments[i - 1]["cut_end"]
            curr_start = ok_segments[i]["cut_start"]
            if curr_start < prev_end:
                mid = (prev_end + curr_start) / 2
                ok_segments[i - 1]["cut_end"] = round(mid, 3)
                ok_segments[i]["cut_start"] = round(mid, 3)
```

- [ ] **Step 7: 테스트 통과 확인**

Run: `uv run pytest tests/test_segments.py -q`
Expected: PASS — 신규 2개 통과, `test_head_tail_padding` 통과, 기존 `test_padding_crosses_*` 통과. 전체 0 failed.

- [ ] **Step 8: 커밋**

```bash
git add segment_analyzer.py tests/test_segments.py
git commit -m "$(cat <<'EOF'
feat: preserve original silence between OK segments in output

NG 없는 인접 OK/FIX 쌍은 cut_start를 앞 cut_end에 맞붙여 원본 묵음을
출력에 보존한다. NG 사이 둔 쌍은 현행 중점 클램프 유지.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 3: `generate_srt` 재작성 — 보존 묵음 반영 타임라인

출력 타임라인이 보존 묵음만큼 길어지므로, `gap_after` 누적 대신 실제 청크 길이 기준으로 자막 시각을 계산한다. 자막 표시 구간은 발화 구간(`effective_start`~`end`)에 한정한다.

**Files:**
- Modify: `segment_analyzer.py` (`generate_srt`, `_orig_to_output_offset` 추가)
- Test: `tests/test_segments.py`

- [ ] **Step 1: 실패 테스트 작성**

`tests/test_segments.py`의 `TestGenerateSrt` 클래스 안에 다음 메서드를 추가한다:

```python
    def test_srt_timeline_includes_preserved_silence(self):
        """NG 없는 두 OK 사이 묵음이 보존되므로, 두 번째 자막의 시작
        시각이 (1s 발화 + 3s 묵음) 뒤로 밀려 4초쯤에 온다."""
        segs = [
            make_speech(["가"], 0.0, 1.0, status="OK",
                        corrected_text="가", corrections=[], gap_after=0.3),
            make_silence(1.0, 4.0),
            make_speech(["나"], 4.0, 5.0, status="OK",
                        corrected_text="나", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        with tempfile.NamedTemporaryFile(suffix=".srt", delete=False, mode="w") as f:
            srt_path = f.name
        try:
            segment_analyzer.generate_srt(cut, srt_path)
            with open(srt_path) as f:
                content = f.read()
        finally:
            os.unlink(srt_path)
        time_lines = [l for l in content.splitlines() if "-->" in l]
        assert len(time_lines) == 2
        second_start = time_lines[1].split(" --> ")[0]
        assert second_start.startswith("00:00:04")
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `uv run pytest "tests/test_segments.py::TestGenerateSrt::test_srt_timeline_includes_preserved_silence" -q`
Expected: FAIL — 현행 `generate_srt`는 `gap_after`만 더하므로 두 번째 자막 시작이 약 1.6초로 나옴

- [ ] **Step 3: 현재 `generate_srt` 확인**

Run: `Read segment_analyzer.py` (offset 728, limit 40) — `def generate_srt(...)`부터 `def _format_srt_time` 직전까지의 정확한 현재 코드를 확보한다.

- [ ] **Step 4: `_orig_to_output_offset` 추가 + `generate_srt` 교체**

Step 3에서 확인한 `generate_srt` 함수 **전체**(`def generate_srt(`부터 `print(f"[SRT] Saved ...")` 줄까지)를 다음으로 교체한다:

```python
def _orig_to_output_offset(cut_start: float, cut_end: float,
                           cut_ranges: list, t: float) -> float:
    """원본 시각 t를 한 세그먼트 청크의 렌더 출력 타임라인으로 매핑한다.

    [cut_start, t] 안에서 cut_ranges로 잘려나가지 않고 남는 오디오의
    총 길이를 돌려준다.
    """
    t = min(max(t, cut_start), cut_end)
    kept = 0.0
    for s, e in segment_ops.expand_cut_range_chunks(cut_start, cut_end, cut_ranges):
        if t >= e:
            kept += e - s
        elif t > s:
            kept += t - s
    return kept


def generate_srt(cut_list: dict, output_path: str):
    """렌더 출력 타임라인에 맞춘 SRT 자막 파일을 생성한다.

    출력은 OK/FIX 세그먼트 사이의 원본 묵음을 보존하므로, 타임라인은
    각 청크의 실제(cut_ranges 제거 후) 길이만큼 전진한다. 각 자막은
    발화 구간(effective_start~end)에만 표시되어, 보존된 묵음 동안
    자막이 늘어붙지 않는다.
    """
    segments = cut_list["segments"]
    if not segments:
        return

    current_time = 0.0
    srt_entries = []

    for seg in segments:
        cs = seg["cut_start"]
        ce = seg["cut_end"]
        crs = seg.get("cut_ranges") or []
        net = sum(e - s for s, e in
                  segment_ops.expand_cut_range_chunks(cs, ce, crs))
        eff = seg.get("effective_start", seg["start"])
        cap_start = current_time + _orig_to_output_offset(cs, ce, crs, eff)
        cap_end = current_time + _orig_to_output_offset(cs, ce, crs, seg["end"])
        text = seg["text"]
        if text.strip() and cap_end > cap_start:
            srt_entries.append({
                "index": len(srt_entries) + 1,
                "start": cap_start,
                "end": cap_end,
                "text": text,
            })
        current_time += net

    with open(output_path, "w", encoding="utf-8") as f:
        for entry in srt_entries:
            f.write(f"{entry['index']}\n")
            f.write(f"{_format_srt_time(entry['start'])} --> "
                    f"{_format_srt_time(entry['end'])}\n")
            f.write(f"{entry['text']}\n\n")

    print(f"[SRT] Saved {len(srt_entries)} subtitle entries to {output_path}")
```

(`segment_ops`는 `segment_analyzer.py` 상단에서 이미 import되어 있다.)

- [ ] **Step 5: 테스트 통과 확인**

Run: `uv run pytest tests/test_segments.py -q`
Expected: PASS — 신규 테스트 통과, 기존 `test_srt_output` / `test_ng_excluded_from_srt` 통과. 전체 0 failed.

- [ ] **Step 6: 커밋**

```bash
git add segment_analyzer.py tests/test_segments.py
git commit -m "$(cat <<'EOF'
feat: rebuild SRT timeline to reflect preserved silence

generate_srt가 gap_after 누적 대신 실제 청크 길이로 타임라인을
계산한다. 자막은 발화 구간에만 표시.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 4: `split_segment_at_playhead` — cmd+b 분할 코어

재생바 시각에 가장 가까운 단어 경계에서 OK/FIX 세그먼트를 분할하고, 양쪽 절반에 부모 자막 전체를 `subtitle` 필드로 복제한다.

**Files:**
- Modify: `segment_ops.py`
- Test: `tests/test_segment_ops.py`

- [ ] **Step 1: 실패 테스트 작성**

`tests/test_segment_ops.py` 끝에 다음 클래스를 추가한다:

```python
class TestSplitSegmentAtPlayhead:
    def test_splits_into_two(self):
        segs = [make_speech(["가", "나", "다", "라"], 0.0, 4.0, status="OK")]
        ok = segment_ops.split_segment_at_playhead(segs, 0, 2.4)
        assert ok is True
        assert len(segs) == 2

    def test_both_halves_get_full_caption(self):
        segs = [make_speech(["안녕", "하세요", "여러분"], 0.0, 3.0,
                            status="OK", corrected_text="안녕하세요 여러분")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["subtitle"] == "안녕하세요 여러분"
        assert segs[1]["subtitle"] == "안녕하세요 여러분"

    def test_caption_falls_back_to_text(self):
        segs = [make_speech(["하나", "둘", "셋"], 0.0, 3.0, status="OK")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["subtitle"] == "하나 둘 셋"
        assert segs[1]["subtitle"] == "하나 둘 셋"

    def test_rejects_single_word_segment(self):
        segs = [make_speech(["혼자"], 0.0, 1.0, status="OK")]
        assert segment_ops.split_segment_at_playhead(segs, 0, 0.5) is False
        assert len(segs) == 1

    def test_rejects_ng_segment(self):
        segs = [make_speech(["가", "나"], 0.0, 2.0, status="NG", reason="retake")]
        assert segment_ops.split_segment_at_playhead(segs, 0, 1.0) is False

    def test_rejects_silence(self):
        segs = [{"type": "SILENCE", "start": 0.0, "end": 2.0, "duration": 2.0,
                 "text": "", "words": [], "status": "SILENCE"}]
        assert segment_ops.split_segment_at_playhead(segs, 0, 1.0) is False

    def test_preserves_status(self):
        segs = [make_speech(["가", "나", "다"], 0.0, 3.0, status="OK")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["status"] in ("OK", "FIX")
        assert segs[1]["status"] in ("OK", "FIX")

    def test_rejects_bad_index(self):
        segs = [make_speech(["가", "나"], 0.0, 2.0, status="OK")]
        assert segment_ops.split_segment_at_playhead(segs, 5, 1.0) is False
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `uv run pytest tests/test_segment_ops.py::TestSplitSegmentAtPlayhead -q`
Expected: FAIL — `AttributeError: module 'segment_ops' has no attribute 'split_segment_at_playhead'`

- [ ] **Step 3: `split_segment_at_playhead` 구현**

`segment_ops.py`에서 `def merge_adjacent_segments(segments: list, head_idx: int) -> bool:` 줄을 찾아, 그 **바로 앞**에 다음을 삽입한다:

```python
def split_segment_at_playhead(segments: list, idx: int, t: float) -> bool:
    """segments[idx]를 시각 t에 가장 가까운 단어 경계에서 분할한다.

    양쪽 절반 모두 부모 블럭의 자막 전체를 `subtitle` 필드로 갖는다.
    cmd+b 블레이드가 타이밍/오디오 편집용이고 화면 자막은 끊기지
    않게 하기 위함이다. OK/FIX이고 단어가 2개 이상인 세그먼트만
    분할 가능하다.

    split_segment_at_word와 동일하게 이후 인덱스가 +1 밀린다.
    성공 시 True를 반환한다.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    if seg.get('status') not in ('OK', 'FIX'):
        return False
    words = seg.get('words') or []
    if len(words) < 2:
        return False

    # 단어 경계(인덱스 1..n-1) 중 중점 시각이 t에 가장 가까운 것
    boundaries = [
        ((words[i - 1]['end'] + words[i]['start']) / 2.0, i)
        for i in range(1, len(words))
    ]
    _, split_at = min(boundaries, key=lambda b: abs(b[0] - t))

    caption = (seg.get('subtitle') or seg.get('corrected_text')
               or seg.get('text', ''))
    status = seg.get('status', 'OK')

    if not split_segment_at_word(segments, idx, split_at,
                                 head_status=status, tail_status=status):
        return False

    segments[idx]['subtitle'] = caption
    segments[idx + 1]['subtitle'] = caption
    return True


```

- [ ] **Step 4: 테스트 통과 확인**

Run: `uv run pytest tests/test_segment_ops.py::TestSplitSegmentAtPlayhead -q`
Expected: PASS (8 passed)

- [ ] **Step 5: 전체 세그먼트 테스트 회귀 확인**

Run: `uv run pytest tests/test_segment_ops.py -q`
Expected: PASS — 0 failed

- [ ] **Step 6: 커밋**

```bash
git add segment_ops.py tests/test_segment_ops.py
git commit -m "$(cat <<'EOF'
feat: add split_segment_at_playhead for cmd+b blade

재생바 시각에 가장 가까운 단어 경계로 분할하고, 양쪽 절반에
부모 자막 전체를 subtitle 필드로 복제한다.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 5: `/api/split-segment` 엔드포인트

리뷰 UI의 cmd+b가 호출할 서버 API를 추가한다.

**Files:**
- Modify: `review_server.py`
- Test: `tests/test_review_server.py` (신규)

- [ ] **Step 1: 실패 테스트 작성**

`tests/test_review_server.py`를 새로 만든다:

```python
"""Smoke tests for review_server route registration."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import review_server


def test_split_segment_route_registered():
    rules = {r.rule for r in review_server.app.url_map.iter_rules()}
    assert "/api/split-segment" in rules
```

- [ ] **Step 2: 테스트 실패 확인**

Run: `uv run pytest tests/test_review_server.py -q`
Expected: FAIL — `assert '/api/split-segment' in rules`

- [ ] **Step 3: 엔드포인트 구현**

`review_server.py`에서 `@app.route("/api/adjust-padding", methods=["POST"])` 줄을 찾아, 그 **바로 앞**에 다음을 삽입한다:

```python
@app.route("/api/split-segment", methods=["POST"])
def split_segment_api():
    """재생바 시각 t에서 SPEECH 세그먼트를 분할한다.

    Payload: { "start": <float head seg start>, "t": <float playhead sec> }
    양쪽 절반은 부모 자막 전체를 subtitle 필드로 갖는다.
    """
    data = request.json or {}
    seg_start = data.get("start")
    t = data.get("t")

    if STATE.get("flat_segments") is None:
        return jsonify({"ok": False, "error": "No segments loaded"}), 400
    if seg_start is None or t is None:
        return jsonify({"ok": False, "error": "Missing start/t"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"ok": False, "error": "Segment not found"}), 404

    _push_history()
    ok = segment_ops.split_segment_at_playhead(
        STATE["flat_segments"], idx, float(t))
    if not ok:
        # 변이 없음 → 유령 undo 항목 방지
        if STATE["history"]:
            STATE["history"].pop()
        return jsonify({"ok": False, "error": "Split rejected"}), 400

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


```

(`segment_ops`는 `review_server.py` 상단에서 이미 import되어 있다.)

- [ ] **Step 4: 테스트 통과 확인**

Run: `uv run pytest tests/test_review_server.py -q`
Expected: PASS (1 passed)

- [ ] **Step 5: 커밋**

```bash
git add review_server.py tests/test_review_server.py
git commit -m "$(cat <<'EOF'
feat: add /api/split-segment endpoint for cmd+b

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 6: 리뷰 UI — 휠 단축키 재구성 + 엣지 드래그 제거

`cmd+휠`=줌, `option+휠`=패딩 조절, 그냥 휠=패닝. 엣지 클릭+드래그 패딩 조절을 제거한다.

**Files:**
- Modify: `static/review.html`

- [ ] **Step 1: `attachTimelineHandlers` 함수 확인**

Run: `Read static/review.html` (offset 1309, limit 210) — `function attachTimelineHandlers()`부터 닫는 `}`(`vp.addEventListener('pointercancel', onPointerEnd);` 다음 줄)까지의 정확한 현재 코드를 확보한다.

- [ ] **Step 2: `attachTimelineHandlers` 함수 전체 교체**

Step 1에서 확인한 `attachTimelineHandlers` 함수 **전체**를 다음으로 교체한다:

```javascript
function attachTimelineHandlers() {
  const vp = document.getElementById('tl-viewport');

  // 휠: cmd → 줌(커서 기준), option → 세그먼트 패딩, 그 외 → 가로 패닝.
  vp.addEventListener('wheel', (e) => {
    e.preventDefault();
    markUserInteraction(1200);
    if (e.metaKey) {
      zoomAtClientX(e.clientX, Math.exp(-e.deltaY * 0.0015));
      return;
    }
    if (e.altKey) {
      handlePaddingWheel(e);
      return;
    }
    setScrollPx(scrollPx() + (e.deltaX || e.deltaY));
  }, { passive: false });

  // 포인터: 드래그 → 패닝, 클릭 → 탐색 + 커서 아래 세그먼트 선택.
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

  const onPointerEnd = (e) => {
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
      lastClickT = clickT;
      updateClickMarker();

      const segEl = ps.target.closest('.tl-seg');
      if (segEl) {
        const idx = parseInt(segEl.dataset.idx, 10);
        if (idx !== selectedIdx) {
          selectSegment(idx);
        }
      }
    }
  };
  vp.addEventListener('pointerup', onPointerEnd);
  vp.addEventListener('pointercancel', onPointerEnd);
}
```

(클릭 경로의 `player.play()`는 Task 7에서 제거한다. 이 단계에서는 그대로 둔다.)

- [ ] **Step 3: `handlePaddingWheel` / `previewPadDelta` / `commitPaddingWheel` 추가**

`static/review.html`에서 `function zoomAtClientX(clientX, factor) {` 줄을 찾아, 그 **바로 앞**에 다음을 삽입한다:

```javascript
// ── option+휠 패딩 조절 ──────────────────────────────────────────────
let paddingWheelState = null;   // { segIdx, segStart, side, accumDelta, commitTimer }
const PADDING_WHEEL_STEP = 0.0009;   // 휠 delta 1단위당 패딩 초

function handlePaddingWheel(e) {
  const segEl = e.target.closest && e.target.closest('.tl-seg');
  if (!segEl) return;
  const segIdx = parseInt(segEl.dataset.idx, 10);
  const seg = allSegments[segIdx];
  if (!seg) return;
  const status = statusOf(seg);
  if (status !== 'OK' && status !== 'FIX') return;

  // 커서 x가 세그먼트 왼쪽 절반이면 head, 오른쪽이면 tail.
  const rect = segEl.getBoundingClientRect();
  const side = (e.clientX < rect.left + rect.width / 2) ? 'head' : 'tail';

  // 대상 세그먼트/side가 바뀌면 누적값을 커밋하고 새로 시작.
  if (!paddingWheelState ||
      paddingWheelState.segIdx !== segIdx ||
      paddingWheelState.side !== side) {
    if (paddingWheelState && paddingWheelState.commitTimer) {
      clearTimeout(paddingWheelState.commitTimer);
      commitPaddingWheel();
    }
    paddingWheelState = {
      segIdx, segStart: seg.start, side, accumDelta: 0, commitTimer: 0,
    };
  }
  // 휠 위(deltaY<0) → 패딩 확장(+), 아래 → 축소(−).
  paddingWheelState.accumDelta += -e.deltaY * PADDING_WHEEL_STEP;
  previewPadDelta(segIdx, side, paddingWheelState.accumDelta);

  if (paddingWheelState.commitTimer) clearTimeout(paddingWheelState.commitTimer);
  paddingWheelState.commitTimer = setTimeout(commitPaddingWheel, 200);
}

function commitPaddingWheel() {
  const st = paddingWheelState;
  paddingWheelState = null;
  if (!st || Math.abs(st.accumDelta) < 1e-4) return;
  adjustPadding(st.segStart, st.side, st.accumDelta);
}

// 패딩 박스 DOM을 누적 delta만큼 미리보기로 갱신. 서버 커밋 후
// refreshFromCutList 재렌더가 이 임시 변경을 덮어쓴다.
function previewPadDelta(segIdx, side, delta) {
  const seg = allSegments[segIdx];
  if (!seg || seg.cut_start == null || seg.cut_end == null) return;
  if (side === 'head') {
    const newCutStart = seg.cut_start - delta;
    const headPad = document.querySelector(
      `.tl-pad.head[data-idx="${segIdx}"],.tl-pad-trim.head[data-idx="${segIdx}"]`);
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
    const newCutEnd = seg.cut_end + delta;
    const tailPad = document.querySelector(
      `.tl-pad.tail[data-idx="${segIdx}"],.tl-pad-trim.tail[data-idx="${segIdx}"]`);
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

```

- [ ] **Step 4: `edgeDragState` 선언 제거**

Run: `Read static/review.html` (offset 597, limit 7) — `let panStart` 부터 `let edgeDragState = null;`까지 확인한다.

`edgeDragState`에 대한 주석 블럭과 `let edgeDragState = null;` 선언 줄을 삭제한다. `let panStart = null;` 줄은 남긴다. (`edgeDragState`는 Step 2 이후 더 이상 참조되지 않는다.)

- [ ] **Step 5: 문법 확인**

Run: `node --check static/review.html 2>&1 || python3 -c "print('node 미설치 시: 브라우저 콘솔에서 확인')"`
Expected: `node --check`는 HTML 파일에 직접 쓸 수 없다 — 대신 다음으로 확인: 리뷰 UI를 열어 브라우저 콘솔에 SyntaxError가 없는지 본다. (또는 `<script>` 본문만 떼어 `node --check`.)

- [ ] **Step 6: 수동 검증**

리뷰 UI를 열고 타임라인에서 확인한다:
- `cmd + 두 손가락 스크롤` → 타임라인 줌. 브라우저 페이지 줌은 안 일어남.
- `option + 두 손가락 스크롤` (세그먼트 위) → 패딩 박스가 라이브로 변하고, 멈추면 ~0.2초 뒤 반영됨. 커서가 세그먼트 왼쪽이면 head, 오른쪽이면 tail.
- 그냥 두 손가락 스크롤 → 타임라인 가로 패닝.
- 세그먼트 엣지를 클릭+드래그해도 패딩이 안 변함(엣지 드래그 제거됨).

- [ ] **Step 7: 커밋**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): cmd+wheel zoom, option+wheel padding, plain wheel pan

엣지 클릭+드래그 패딩 조절 제거, option+휠로 대체.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 7: 리뷰 UI — 구간 클릭 시 재생 안 함

클릭은 탐색·선택만 하고 재생을 시작하지 않는다. 재생/정지는 스페이스바 전용.

**Files:**
- Modify: `static/review.html`

- [ ] **Step 1: 클릭 경로의 자동 재생 제거**

Task 6 이후 `static/review.html`에는 다음 3줄 블럭이 **한 곳**만 남아 있다(`onPointerEnd` 안):

```javascript
      player.currentTime = clickT;
      if (player.paused) { player.play().catch(()=>{}); }
      lastClickT = clickT;
```

다음으로 교체한다:

```javascript
      player.currentTime = clickT;
      lastClickT = clickT;
```

- [ ] **Step 2: 수동 검증**

리뷰 UI에서 확인한다:
- 일시정지 상태에서 타임라인 구간 클릭 → 재생바만 그 지점으로 이동, 재생 시작 안 함.
- 스페이스바 → 재생/정지 토글.
- 재생 중 구간 클릭 → 재생 유지된 채 위치만 이동.

- [ ] **Step 3: 커밋**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): click only seeks, never starts playback

재생/정지는 스페이스바 전용.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 8: 리뷰 UI — cmd+b 블럭 스플릿

재생바가 들어있는 OK/FIX 블럭을 `cmd+b`로 분할한다.

**Files:**
- Modify: `static/review.html`

- [ ] **Step 1: `handleSplitAtPlayhead` 함수 추가**

`static/review.html`에서 `async function handleUndo() {` 줄을 찾아, 그 **바로 앞**에 다음을 삽입한다:

```javascript
async function handleSplitAtPlayhead() {
  if (!player) return;
  const t = player.currentTime;
  let target = null;
  for (const s of allSegments) {
    if (s.start <= t && t < s.end) { target = s; break; }
  }
  if (!target) { toast('재생바가 블럭 위에 없습니다'); return; }
  const status = statusOf(target);
  if (status !== 'OK' && status !== 'FIX') {
    toast('OK/FIX 블럭만 분할할 수 있습니다');
    return;
  }
  const resp = await fetch('/api/split-segment', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({start: target.start, t}),
  });
  const r = await resp.json();
  if (r.ok) {
    refreshFromCutList(r.cut_list);
    refreshUndoBtn();
    // 분할 후 재생바 위치의 블럭(= tail 절반)을 선택
    for (let i = 0; i < allSegments.length; i++) {
      const s = allSegments[i];
      if (s.start <= t && t < s.end) { selectSegment(i); break; }
    }
    toast('블럭 분할됨');
  } else {
    toast('분할 실패: ' + (r.error || 'unknown'), true);
  }
}

```

- [ ] **Step 2: `onKeyDown`에 cmd+b 분기 추가**

`static/review.html`의 `onKeyDown` 함수에서 다음 줄을 찾는다:

```javascript
    case 'KeyZ':
      if (e.metaKey || e.ctrlKey) { e.preventDefault(); handleUndo(); }
      return;
```

그 **바로 앞**에 다음을 삽입한다:

```javascript
    case 'KeyB':
      if (e.metaKey) { e.preventDefault(); handleSplitAtPlayhead(); }
      return;
```

- [ ] **Step 3: 수동 검증**

리뷰 UI에서 확인한다:
- OK/FIX 블럭 위에 재생바를 두고 `cmd+b` → 블럭이 둘로 쪼개지고 "블럭 분할됨" 토스트.
- 분할된 두 블럭 모두 동일한 자막 전체를 표시(타임라인 라벨·인스펙터).
- NG/SILENCE 블럭 위에서 `cmd+b` → "OK/FIX 블럭만 분할할 수 있습니다" 토스트, 분할 안 됨.
- 블럭 사이 빈 곳에서 `cmd+b` → "재생바가 블럭 위에 없습니다" 토스트.
- 인스펙터 텍스트 입력란에 포커스된 상태에서 `cmd+b` → 분할 안 일어남(텍스트 입력 우선).
- 분할 후 `cmd+z`(undo) → 원래 한 블럭으로 복원.

- [ ] **Step 4: 커밋**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): cmd+b splits the block at the playhead

양쪽 절반에 원본 자막 전체 복제.

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 9: 리뷰 UI — SILENCE 라벨 문구

묵음이 더 이상 압축되지 않으므로 인스펙터 라벨을 고친다.

**Files:**
- Modify: `static/review.html`

- [ ] **Step 1: SILENCE 인스펙터 라벨 교체**

`static/review.html`에서 다음 줄을 찾는다:

```javascript
    textHtml = `<span style="color:var(--fg3)">silence ${seg.duration.toFixed(1)}s (→ 0.3s compressed)</span>`;
```

다음으로 교체한다:

```javascript
    textHtml = `<span style="color:var(--fg3)">silence ${seg.duration.toFixed(1)}s (유지됨)</span>`;
```

- [ ] **Step 2: 수동 검증**

리뷰 UI에서 SILENCE(회색) 블럭을 선택 → 인스펙터에 `silence X.Xs (유지됨)`으로 표시되는지 확인.

- [ ] **Step 3: 커밋**

```bash
git add static/review.html
git commit -m "$(cat <<'EOF'
feat(review-ui): SILENCE label reflects preserved (not compressed) silence

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## Task 10: 스킬 문서 갱신

`/autocut-analyze` 스킬 문서에 자막 문장부호 제거·출력 묵음 보존 동작을 명시한다.

**Files:**
- Modify: `.claude/commands/autocut-analyze.md`

- [ ] **Step 1: 주의 사항에 항목 추가**

`.claude/commands/autocut-analyze.md`에서 다음 줄을 찾는다:

```markdown
- **`{SEGMENTS_PATH}`**: Phase 1 출력에서 확인한 세그먼트 파일의 절대 경로.
```

다음으로 교체한다:

```markdown
- **`{SEGMENTS_PATH}`**: Phase 1 출력에서 확인한 세그먼트 파일의 절대 경로.
- **자막 문장부호**: 최종 자막(SRT·리뷰 UI)은 `generate_cut_list` 단계에서 모든 문장부호가 제거됩니다. 서브에이전트는 정제 전 `segments.json`을 다루므로 문장부호를 **보존**해야 합니다 — 문장 분할·재시도 감지의 신호입니다. text에서 문장부호를 임의로 지우지 마세요.
- **출력 묵음**: 최종 출력은 NG(재시도)만 제거하고, OK 세그먼트 사이의 원본 묵음/포즈는 원본 길이로 **보존**합니다. 묵음 압축은 하지 않습니다.
```

- [ ] **Step 2: 검증**

Run: `grep -n "자막 문장부호\|출력 묵음" .claude/commands/autocut-analyze.md`
Expected: 두 줄이 출력됨.

- [ ] **Step 3: 커밋**

```bash
git add .claude/commands/autocut-analyze.md
git commit -m "$(cat <<'EOF'
docs(skill): note subtitle punctuation removal and silence preservation

Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>
EOF
)"
```

---

## 최종 검증

- [ ] **전체 테스트 통과**

Run: `uv run pytest tests/ -q`
Expected: 전체 PASS, 0 failed.

- [ ] **리뷰 UI 통합 점검**

리뷰 UI를 열어 5개 기능을 한 번에 확인한다:
1. 자막에 문장부호 없음 (타임라인 라벨·라이브 자막).
2. SILENCE 블럭 라벨 `(유지됨)`.
3. 구간 클릭 시 재생 안 함, 스페이스바로 재생/정지.
4. `cmd+휠` 줌 / `option+휠` 패딩 / 그냥 휠 패닝.
5. `cmd+b` 분할 후 양쪽 블럭 동일 자막.

- [ ] **편집본 출력 점검 (선택)**

실제 샘플로 `uv run python autocut.py <파일> --resume` → "편집본 생성" → 출력 오디오에서 OK 문장 사이 묵음이 보존되고, 생성된 `.srt`의 자막 시각이 오디오와 동기되는지 확인.

---

## Self-Review 결과

**Spec coverage:** 스펙 5개 기능 모두 매핑됨 — 기능1=Task1, 기능2=Task2+3+9, 기능3=Task7, 기능4=Task6, 기능5=Task1(읽기측)+4+5+8. 스킬 문서=Task10.

**Placeholder scan:** TBD/TODO 없음. 모든 코드 스텝에 완전한 코드 포함.

**Type consistency:** `_clean_subtitle_text`·`_orig_to_output_offset`·`split_segment_at_playhead`·`handlePaddingWheel`·`previewPadDelta`·`commitPaddingWheel`·`handleSplitAtPlayhead`·`/api/split-segment`·`subtitle` 필드명이 정의·사용처에서 일치. `subtitle` 필드는 Task1(읽기)·Task4(쓰기)에서 일관.
