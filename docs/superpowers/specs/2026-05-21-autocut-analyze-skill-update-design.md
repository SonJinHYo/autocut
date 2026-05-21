# AutoCut 스킬 업데이트 — 설계 스펙

**Date:** 2026-05-21
**Status:** Approved, pending implementation plan

## 개요

`/autocut-analyze` 파이프라인과 브라우저 리뷰 UI에 5개 변경을 적용한다.

1. 자막 생성 시 모든 문장부호 제거
2. 출력에서 묵음 유지 (묵음 압축 기능 제외)
3. 편집 페이지에서 구간 클릭 시 재생하지 않음 (재생/정지는 스페이스바 전용)
4. 단축키 변경 (맥북 전용): 줌 → `cmd+휠`, 패딩 조절 → `option+휠`
5. 신기능 `cmd+b`: 재생바 위치에서 블럭 스플릿, 자막은 양쪽에 동일 복제

영향 파일: `segment_analyzer.py` · `segment_ops.py` · `review_server.py` · `static/review.html` · `.claude/commands/autocut-analyze.md` · `tests/`

원칙: 서브에이전트 파이프라인(Phase 2)이 다루는 `segments.json`은 원본 그대로 유지하고, 표시/출력 단계(`generate_cut_list` / `generate_srt` / 리뷰 UI)에서만 정제·가공한다.

---

## 기능 1 — 자막 문장부호 전체 제거

### 목적

생성되는 자막(SRT + 리뷰 UI 표시)에서 온점·따옴표·물음표·느낌표를 포함한 **모든 문장부호**를 제거한다.

### 구현

`segment_analyzer.py`에 헬퍼 추가:

```python
import re

_SUBTITLE_PUNCT_RE = re.compile(r'[^\w\s]', re.UNICODE)

def _clean_subtitle_text(text: str) -> str:
    """자막 표시용으로 모든 문장부호를 제거한다.
    한글·영문·숫자·공백만 남기고, 연속 공백은 1칸으로 정리한다."""
    if not text:
        return text or ""
    cleaned = _SUBTITLE_PUNCT_RE.sub('', text)
    return re.sub(r'\s+', ' ', cleaned).strip()
```

- `\w`는 유니코드 모드에서 한글·영숫자를 포함하므로 `[^\w\s]`가 문장부호(`.` `,` `?` `!` `…` `"` `'` `「」` `:` `;` `~` `()` `·` 등)를 모두 제거한다.

### 적용 지점

`generate_cut_list()`의 세그먼트 entry 구성에서 자막 텍스트에만 적용:

```python
raw_caption = seg.get("subtitle") or seg.get("corrected_text") or seg["text"]
entry["text"] = _clean_subtitle_text(raw_caption)
entry["original_text"] = seg["text"]   # 원본 유지 (정제 안 함)
```

- 모든 status(OK/FIX/NG)의 entry에 동일 적용.
- `original_text` · `words` · `corrected_text` · `corrections`는 정제하지 **않는다**.
- SRT(`generate_srt`)는 `cut_list["segments"][].text`를 읽으므로 자동으로 정제된 텍스트를 받는다.
- 리뷰 UI도 `cut_list`를 읽으므로 타임라인 블럭·라이브 자막이 자동 반영된다 (리뷰 화면 = 출력 SRT, WYSIWYG).

### 파급

- 서브에이전트(Phase 2)는 정제 전 `segments.json`을 다룬다 → 문장부호가 살아있어 `split_by_sentences` / `_score_boundary`의 문장 분할·재시도 감지에 영향 없음.
- 리뷰 UI `renderCorrectedText`는 `corrections[].fixed` 부분문자열을 `entry["text"]`에서 찾아 `<ins>` 강조한다. `fixed`에 문장부호가 포함된 드문 경우 강조가 누락될 수 있으나 표시상 사소한 문제 — 허용.

---

## 기능 2 — 출력에서 묵음 유지

### 현행 동작

최종 출력은 OK/FIX 세그먼트의 `[cut_start, cut_end]` 구간만 이어붙인다(`video_editor._generate_*_direct`). 세그먼트 사이의 모든 시간(묵음 + NG)이 버려지고, 각 세그먼트의 head/tail 패딩(0.15s / 0.25s)만 숨 쉴 공간으로 남는다.

### 목표 동작

- **NG가 사이에 없는 인접 OK/FIX 쌍** → 원본 묵음을 그대로 유지 (화자의 자연스러운 호흡/포즈 보존).
- **NG를 사이에 둔 쌍** → 현행대로 NG 데드에어 제거 (앞뒤 패딩만 남김).

### 접근법 비교

| 접근법 | 내용 | 평가 |
|---|---|---|
| **A (채택)** | `generate_cut_list`에서 NG 없는 인접 OK 쌍에 대해 `cut_start[i] = cut_end[i-1]`로 스냅. 두 청크가 맞붙어 ffmpeg concat 시 그 사이 묵음이 자연히 포함됨. | `video_editor` 수정 불필요. 모든 길이의 gap을 일관 처리. 최소 변경. |
| B | SILENCE 세그먼트를 출력 청크로 포함 | 0.7~1.5s 짧은 gap 누락. 순서/병합 복잡. |
| C | 원본 타임라인 전체에서 NG만 도려내기 | `video_editor` 청크 모델 재작성 필요. NG 인접 데드에어 처리 복잡. |

→ **A 채택.**

### 구현 — `generate_cut_list`

OK/FIX 세그먼트마다 직전 OK 이후 NG가 있었는지 추적한다:

```python
ok_segments = []
ok_ng_before = []          # ok_segments[i] 앞에 NG가 있었으면 True
ng_since_last_ok = False

for seg in segments:
    ...
    if seg["status"] in ("OK", "FIX"):
        ...
        ok_segments.append(entry)
        ok_ng_before.append(ng_since_last_ok)
        ng_since_last_ok = False
    elif seg["status"] == "NG":
        ...
        ng_since_last_ok = True
    elif seg["status"] == "SILENCE":
        ...
```

기존 인접 패딩 클램프 루프(현재 681–688행)를 다음으로 대체한다:

```python
for i in range(1, len(ok_segments)):
    if not ok_ng_before[i]:
        # NG 없음 → 원본 묵음 보존: 두 청크를 맞붙임
        ok_segments[i]["cut_start"] = ok_segments[i - 1]["cut_end"]
    else:
        # NG 사이에 있음 → 현행 동작: 패딩 겹침만 중점 분할
        prev_end = ok_segments[i - 1]["cut_end"]
        curr_start = ok_segments[i]["cut_start"]
        if curr_start < prev_end:
            mid = (prev_end + curr_start) / 2
            ok_segments[i - 1]["cut_end"] = round(mid, 3)
            ok_segments[i]["cut_start"] = round(mid, 3)
```

- 맞붙은 청크 `[cs[i-1], ce[i-1]]` + `[ce[i-1], ce[i]]`는 concat 시 연속 오디오가 되어 그 사이 원본 묵음이 출력에 포함된다.
- `video_editor`는 이미 `[cut_start, cut_end]` 청크를 concat하므로 **수정 불필요**.
- 첫 OK의 `cut_start`, 마지막 OK의 `cut_end`는 현행 패딩 유지.

### 구현 — `generate_srt`

출력 타임라인이 묵음만큼 길어지므로 `gap_after` 누적 방식을 버리고 실제 청크 길이 기준으로 재계산한다. 자막 표시 구간은 발화 구간(`effective_start`~`end`)에 한정해 긴 묵음 동안 자막이 늘어붙지 않게 한다.

```python
def _orig_to_output_offset(cut_start, cut_end, cut_ranges, t):
    """원본 시각 t가 출력 청크 안에서 갖는 누적 오프셋(cut_ranges 제외)."""
    t = min(max(t, cut_start), cut_end)
    kept = 0.0
    for s, e in segment_ops.expand_cut_range_chunks(cut_start, cut_end, cut_ranges):
        if t >= e:
            kept += e - s
        elif t > s:
            kept += t - s
    return kept
```

```python
current_time = 0.0
for seg in segments:
    cs, ce = seg["cut_start"], seg["cut_end"]
    crs = seg.get("cut_ranges") or []
    net = sum(e - s for s, e in segment_ops.expand_cut_range_chunks(cs, ce, crs))
    eff = seg.get("effective_start", seg["start"])
    cap_start = current_time + _orig_to_output_offset(cs, ce, crs, eff)
    cap_end   = current_time + _orig_to_output_offset(cs, ce, crs, seg["end"])
    text = seg["text"]
    if text.strip():
        srt_entries.append({"index": len(srt_entries) + 1,
                            "start": cap_start, "end": cap_end, "text": text})
    current_time += net
```

- `current_time`은 보존된 묵음을 포함한 실제 출력 길이만큼 누적 → 자막이 오디오와 동기.
- NG로 gap이 버려진 경계도 `current_time`이 보존 오디오만 누적하므로 동일 공식으로 처리됨.

### 리뷰 UI (`static/review.html`)

- SILENCE 블럭 인스펙터 라벨(현재 1666행) `silence X.Xs (→ 0.3s compressed)` → `silence X.Xs` 로 변경 (더 이상 압축되지 않음).
- 재생 엔진(`playbackIdxCache` / `maybeSkipNg` / `isInsideOkStrict`)은 `cut_start`/`cut_end` 기반이라, 맞붙은 OK 청크는 자동으로 연속 재생된다 → **별도 수정 불필요**.
- 단일 세그먼트 재생(`buildSegmentPlayChunks`)도 `cut_start`/`cut_end` 기반 — 보존된 선행 묵음이 함께 재생되나 무해. 변경 없음.
- 구현 시 전체 편집본 미리듣기 청크 빌더가 `cut_start`/`cut_end`를 쓰는지만 확인 (쓰면 변경 불필요).

### 미구현 Phase 0 스펙

`docs/superpowers/specs/2026-04-20-silence-stage-split-design.md`(Silence Detector, 미구현)는 이번 변경에서 **건드리지 않는다**. 단, 그 스펙의 "Phase 3 통합 → 렌더 padding clamp / gap_after_actual" 절은 출력 묵음 처리와 맞물리므로, 향후 구현 시 본 스펙과의 정합을 재검토해야 한다.

---

## 기능 3 — 구간 클릭 시 재생하지 않음

### 목적

타임라인 구간을 클릭하면 즉시 재생되던 동작을 제거한다. 재생/정지는 스페이스바로만 제어한다.

### 구현 (`static/review.html`)

클릭 경로 2곳에서 `if (player.paused) { player.play().catch(()=>{}); }` 제거:

- `pointerup` 메인 클릭 경로 (현재 1501–1502행).
- 엣지-드래그 폴백 클릭 경로 (현재 1483–1484행) — 단, 엣지 드래그는 기능 4에서 제거되므로 해당 폴백 자체가 사라진다.

클릭 시 유지 동작: 탐색(`player.currentTime = clickT`) · `lastClickT` 갱신 · `updateClickMarker()` · `selectSegment()`.

- 재생 중 클릭 → 재생 상태 변화 없음, 위치만 이동.
- 스페이스바 토글 핸들러(현재 1971–1974행)는 그대로 유지.

---

## 기능 4 — 단축키 변경 (맥북 전용)

### 목적

타임라인 줌과 패딩 조절을 명시적 모디파이어 + 휠 제스처로 옮긴다. 맥북 트랙패드만 고려 (`metaKey`=cmd, `altKey`=option).

| 입력 | 동작 | 기존 |
|---|---|---|
| `cmd + 휠` | 타임라인 줌 (커서 기준) | 그냥 휠 |
| `option + 휠` | 커서가 올려진 세그먼트의 head/tail 패딩 조절 | 엣지 클릭+드래그 |
| 그냥 휠 / 2-finger | 타임라인 가로 패닝 | 그냥 휠=줌, shift=패닝 |

### 구현 — 휠 핸들러 재구성 (`attachTimelineHandlers`)

```javascript
vp.addEventListener('wheel', (e) => {
  e.preventDefault();              // cmd+휠의 브라우저 페이지 줌 차단
  markUserInteraction(1200);
  if (e.metaKey) {                 // cmd+휠 → 줌
    zoomAtClientX(e.clientX, Math.exp(-e.deltaY * 0.0015));
    return;
  }
  if (e.altKey) {                  // option+휠 → 패딩 조절
    handlePaddingWheel(e);
    return;
  }
  setScrollPx(scrollPx() + (e.deltaX || e.deltaY));   // 그냥 휠 → 패닝
}, { passive: false });
```

### 구현 — `handlePaddingWheel(e)`

- `e.target.closest('.tl-seg')`로 커서 아래 세그먼트를 찾는다. 없으면 무시.
- 세그먼트가 OK/FIX가 아니면 무시.
- head/tail 판정: 세그먼트 박스 기준 커서 x가 **왼쪽 절반 → head, 오른쪽 절반 → tail**.
- `delta = -e.deltaY * STEP` (STEP는 부드러운 한 제스처가 ~0.05–0.2s 움직이도록 보정, 예: 0.0008).
- 휠 위(deltaY<0) = 패딩 확장(+), 아래 = 축소(−).
- 라이브 미리보기: 기존 엣지-드래그의 pad DOM 갱신 로직을 재사용 가능한 함수로 추출해 사용.
- 디바운스 커밋: 휠 누적 delta를 들고 있다가 ~200ms 동안 휠 이벤트가 없으면 `adjustPadding(segStart, side, accumDelta)` 1회 호출 → `/api/adjust-padding`.

### 엣지 드래그 제거

`pointerdown`/`pointermove`/`pointerup`의 `edgeDragState` 분기(현재 1334–1356 / 1369–1448 / 1462–1490행)를 모두 제거한다. `pointerdown`은 패닝 시작 + (`pointerup`) 클릭-탐색-선택만 담당한다. `.tl-seg-edge` DOM/CSS는 정리 차원에서 제거 가능 (구현 단계 판단).

---

## 기능 5 — `cmd+b` 재생바 위치 블럭 스플릿

### 목적

재생바가 들어있는 블럭을 재생바 지점에서 둘로 나눈다. 자막은 양쪽 블럭에 원본 전체를 복제한다.

### 데이터 모델 — `subtitle` 필드 신설

세그먼트에 선택적 `subtitle` 필드를 추가한다 = "표시용 자막 오버라이드". 일반 세그먼트엔 없으며, `cmd+b`로 분할된 두 절반에만 설정된다.

- `generate_cut_list`: `entry["text"] = _clean_subtitle_text(subtitle or corrected_text or text)` (기능 1 참조).
- `corrected_text`를 덮어쓰지 않으므로 FIX 상태·교정 하이라이트·`compute_effective_start` 로직이 깨지지 않는다.

대안(양쪽 절반의 `corrected_text`를 직접 덮어쓰기)은 OK 세그먼트를 FIX로 오인식시키고 교정 의미를 오염시키므로 기각.

### 구현 — `segment_ops.split_segment_at_playhead`

```python
def split_segment_at_playhead(segments, idx, t):
    """segments[idx]를 재생바 시각 t에 가장 가까운 단어 경계에서 분할한다.
    양쪽 절반 모두 부모 블럭의 자막 전체를 subtitle 필드로 갖는다."""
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

    # t에 가장 가까운 단어 경계(인덱스 1..n-1)
    boundaries = [((words[i-1]['end'] + words[i]['start']) / 2, i)
                  for i in range(1, len(words))]
    _, w = min(boundaries, key=lambda b: abs(b[0] - t))

    caption = seg.get('subtitle') or seg.get('corrected_text') or seg.get('text', '')
    status = seg.get('status', 'OK')

    if not split_segment_at_word(segments, idx, w,
                                 head_status=status, tail_status=status):
        return False
    segments[idx]['subtitle'] = caption
    segments[idx + 1]['subtitle'] = caption
    return True
```

- 가장 가까운 단어 경계로 스냅 → 단어가 양쪽으로 깔끔히 나뉜다. 단어 1개뿐인 블럭은 분할 불가(`False`).
- `split_segment_at_word`가 status·gap_after·corrections 재분배를 처리.

### 구현 — 서버 API `/api/split-segment`

```python
@app.route("/api/split-segment", methods=["POST"])
def split_segment_api():
    data = request.json or {}
    seg_start, t = data.get("start"), data.get("t")
    if STATE.get("flat_segments") is None:
        return jsonify({"ok": False, "error": "No segments loaded"}), 400
    if seg_start is None or t is None:
        return jsonify({"ok": False, "error": "Missing start/t"}), 400
    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"ok": False, "error": "Segment not found"}), 404
    _push_history()
    if not segment_ops.split_segment_at_playhead(STATE["flat_segments"], idx, float(t)):
        if STATE["history"]:
            STATE["history"].pop()         # 변이 없음 → 유령 undo 방지
        return jsonify({"ok": False, "error": "Split rejected"}), 400
    return jsonify({"ok": True, "cut_list": _rederive_cut_list()})
```

### 구현 — 리뷰 UI (`static/review.html`)

`onKeyDown`에 분기 추가:

```javascript
case 'KeyB':
  if (e.metaKey) { e.preventDefault(); handleSplitAtPlayhead(); }
  return;
```

`handleSplitAtPlayhead()`:

- `player.currentTime`이 원본 시각 `[start, end)`에 들어가는 세그먼트를 `allSegments`에서 찾는다.
- 없거나 OK/FIX가 아니면(NG/SILENCE/블럭 밖) 토스트 안내 후 종료 — 예: "재생바가 편집 가능한 블럭 위에 없습니다".
- 찾으면 `/api/split-segment {start, t}` POST → 응답의 `cut_list`로 갱신·재렌더.
- 분할 후 재생바 위치(= 분할 지점 = tail 절반의 시작)에 해당하는 세그먼트를 선택.

`onKeyDown`은 `INPUT`/`TEXTAREA` 대상일 때 조기 반환하므로 인스펙터 자막 편집 중에는 `cmd+b`가 분할을 트리거하지 않는다.

---

## 파일 구조 변경

**수정**

- `segment_analyzer.py` — `_clean_subtitle_text` 추가; `generate_cut_list`에 자막 정제·`subtitle` 우선·NG-aware gap 보존; `generate_srt` 타임라인 재계산.
- `segment_ops.py` — `split_segment_at_playhead` 추가.
- `review_server.py` — `/api/split-segment` 엔드포인트 추가.
- `static/review.html` — 클릭 재생 제거; 휠 핸들러 재구성(cmd 줌 / option 패딩 / 그냥 패닝); 엣지 드래그 제거; `cmd+b` 키 핸들러 + `handleSplitAtPlayhead`; SILENCE 라벨 문구.
- `.claude/commands/autocut-analyze.md` — 출력 묵음 보존·자막 문장부호 제거 동작을 문서에 반영. 서브에이전트는 문장부호를 보존해야 함을 재확인.

**테스트**

- `tests/test_segment_ops.py` — `split_segment_at_playhead` 케이스 추가.
- 분석기 테스트(기존 파일 확장 또는 신규) — `_clean_subtitle_text`, `generate_cut_list` gap 보존(`cut_start` 스냅), `generate_srt` 묵음 포함 타임라인.

## 데이터 모델 / 호환성

- `subtitle` 필드는 **추가만** — 기존 세그먼트에 없으면 현행대로 `corrected_text`/`text` 사용.
- `cut_list["segments"][].text`가 문장부호 없는 자막으로 바뀜 — 소비자(SRT·리뷰 UI) 모두 정상.
- `generate_srt`가 `gap_after`를 더 이상 사용하지 않음 — `gap_after` 필드는 데이터에 남겨 둠(무해, 하위 호환).
- 기존 `*_segments.json` / `*_cuts.json` 스키마 변경 없음 (`subtitle`만 선택 추가).

## 에러 처리 / 엣지 케이스

| 상황 | 동작 |
|---|---|
| `cmd+b` 시 재생바가 블럭 밖 / NG / SILENCE | 토스트 안내, 분할 안 함 |
| `cmd+b` 대상 블럭의 단어가 1개뿐 | `split_segment_at_playhead`가 `False` → API 400 → 토스트 |
| `option+휠` 시 커서 아래 세그먼트 없음 / OK·FIX 아님 | 무시 |
| 자막 정제 후 빈 문자열 | `generate_srt`의 `text.strip()` 가드로 해당 entry 생략 |
| NG 없는 인접 OK 쌍의 패딩이 겹치는 짧은 gap | `cut_start[i] = cut_end[i-1]` 스냅이 겹침 없이 처리 |
| 분할 API에서 변이 실패 | history 스냅샷 pop으로 유령 undo 항목 방지 |

## 테스트 전략

- **단위** — `_clean_subtitle_text`(문장부호 종류별·연속 공백·빈 입력); `split_segment_at_playhead`(가장 가까운 경계 선택, 단어 1개 거부, NG/SILENCE 거부, `subtitle` 양쪽 복제, status 보존).
- **통합** — `generate_cut_list`: NG 없는 인접 OK 쌍에서 `cut_start[i] == cut_end[i-1]` 확인; NG 사이 둔 쌍은 현행 클램프 유지. `generate_srt`: 보존 묵음이 자막 시각에 반영되는지, 자막 표시 구간이 발화 구간에 한정되는지.
- **수동** — 리뷰 UI: 클릭 시 재생 안 됨 / 스페이스바 토글 / `cmd+휠` 줌 / `option+휠` 패딩 / `cmd+b` 분할 후 양쪽 자막 동일 표시.

## 다음 단계

이 스펙이 승인되면 `writing-plans` 스킬로 구현 계획을 작성한다.
