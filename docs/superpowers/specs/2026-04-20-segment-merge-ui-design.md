# 세그먼트 수동 병합 기능 (리뷰 UI)

작성일: 2026-04-20

## 문제

현재 파이프라인은 `build_segments` → `split_by_sentences` → `split_for_subtitles` 순으로 세그먼트를 만들기 때문에, **편집 단위 = 자막 표시 단위 = 자막 길이(10~28자)**가 되어 있다.

이 때문에 리뷰 UI에서 다음 두 불편이 발생한다.

1. 한 문장이 2~3개의 자막 청크로 쪼개져 사용자가 STT 수정을 청크마다 해야 한다.
2. `split_by_sentences` 단계에서 "네.", "음." 같은 1단어 문장 조각이 그대로 남아 자막에 짧게 번쩍이고, 리뷰 UI에도 잔박스로 어수선하게 표시된다.

## 목표

리뷰 UI에서 **인접한 SPEECH 세그먼트 두 개를 하나로 병합**하는 수동 도구를 제공해, 사용자가 원하는 편집 단위(보통 문장)로 직접 조정할 수 있게 한다.

비목표(이번 스펙에서 다루지 않음):

- 파이프라인 단계의 자동 병합 (`merge_short_sentences`) — 수동 도구를 써본 뒤 필요 판단
- 편집 단위와 자막 단위 분리 (`split_for_subtitles`의 SRT 렌더링 단계 이관) — 장기 과제

## 데이터 모델

세그먼트 스키마는 변경 없음. 병합은 기존 필드를 결합하는 순수 변환이다.

## 동작

`segment_ops.merge_adjacent_segments(segments, idx)`:

- `segments[idx]`와 그 다음의 **가장 가까운 SPEECH 세그먼트**를 하나로 합친다.
- 사이에 SILENCE 세그먼트가 있으면 **리스트에서 제거**한다 (cut_start/cut_end가 head/tail 기준으로 재계산되어 자연스럽게 최종 영상에서 사라짐).
- 반환값: 성공 시 `True`, 거부 시 `False`.

### 병합 필드 규칙

| 필드 | 병합 방식 |
|---|---|
| `words` | head.words + tail.words (순서 유지) |
| `start` | head.start |
| `end` | tail.end |
| `duration` | tail.end - head.start |
| `text` | `head.text.rstrip() + " " + tail.text.lstrip()` — 공백/마침표 보존 |
| `corrected_text` | 동일 규칙 (head/tail 모두 존재 시) |
| `corrections` | head.corrections + tail.corrections (concat) |
| `gap_after` | tail.gap_after (병합 후 다음 세그먼트와의 gap) |
| `status` | head.status (둘 다 같은 상태여야 허용 — 아래 거부 조건 참조) |
| `suspect_word_indices` | head의 것 + [i + len(head.words) for i in tail의 것] |
| `reprocessed_word_indices` | 동일 오프셋 규칙 |
| `head_extra` | head.head_extra (시작 패딩은 head 것 유지) |
| `tail_extra` | tail.tail_extra (끝 패딩은 tail 것 유지) |
| `cut_ranges` | head.cut_ranges + tail.cut_ranges (각 range는 절대 시간이므로 concat, `_merge_cut_ranges`로 정규화) |

### 거부 조건

다음 경우 `False` 반환 후 no-op:

- `idx`가 범위 밖이거나 다음 SPEECH 세그먼트가 없음
- head 또는 tail의 `type`이 SPEECH가 아님 (SILENCE끼리 병합 금지)
- head 또는 tail의 `status`가 NG 또는 SILENCE
- head와 tail의 status가 서로 다름 (OK + FIX는 **허용**하고 결과 status는 `FIX` if corrections 있음 else `OK`)

NG 세그먼트 병합은 편집 의도가 모호해(두 실패 테이크를 합치는 의미?) 거부한다. 사용자가 NG를 OK로 토글한 뒤 병합하도록 안내.

## API

기존 mutation API 패턴(`/api/split`, `/api/excise_time_range` 등)을 따름.

**`POST /api/merge`**

Request:
```json
{ "idx": 3 }
```

Response (성공):
```json
{ "ok": true, "cut_list": { ... } }
```

Response (실패):
```json
{ "ok": false, "error": "cannot merge: next segment is NG" }
```

서버 구현:

1. `_push_history()` — undo 지원
2. `segment_ops.merge_adjacent_segments(STATE["flat_segments"], idx)` 호출
3. 성공 시 `_persist_segments()`로 segments.json 갱신
4. `segment_analyzer.generate_cut_list()` 재계산 후 반환

## UI

리뷰 화면의 각 SPEECH 세그먼트 박스에 **"↑ 앞과 합치기"** 버튼을 추가한다.

- 위치: 기존 NG 토글/split 버튼 옆
- 동작: 클릭 시 `POST /api/merge`를 `idx = 현재 세그먼트 인덱스 - 1`로 호출 (현재 박스와 바로 앞 SPEECH를 합침)
- 비활성 조건:
  - 앞에 SPEECH 세그먼트가 없음 (파일 첫 SPEECH)
  - 앞 세그먼트가 NG
  - 현재 세그먼트가 NG
- 성공 응답 후 기존 refresh 로직(`render()` 또는 동등물)으로 UI 갱신. Undo 버튼으로 되돌릴 수 있어야 함.

드래그, 다중 선택, 사이 공간 호버 같은 고급 UX는 이번 스펙에서 제외.

## 엣지 케이스

- **head에 `corrected_text` 있고 tail에는 없음** (또는 반대): 없는 쪽은 `text`로 대체해 결합.
- **tail에 cut_ranges가 있음**: `_merge_cut_ranges`는 이미 정렬/머지 처리. 절대 시간이라 오프셋 보정 불필요.
- **`cut_reasons`는 병합 시 제거됨(by design)**: coalescing 후 range↔reason 1:1 매핑이 깨지므로 carry하지 않는다. 현재 `cut_reasons`를 읽는 소비자는 없으므로 관찰 가능한 회귀 없음.
- **병합 후 duration이 `SUBTITLE_MAX_DURATION`(5s)를 초과**: SRT 생성 시 `split_for_subtitles`가 자막용으로 쪼갬 — 세그먼트 자체는 길어도 무방.
- **병합 후 `_char_count` 초과**: 위와 동일 (SRT 단계에서 처리).
- **undo 후 재-undo**: 기존 history 스택 로직 그대로. 병합 전 스냅샷을 복원하면 원래 두 세그먼트로 돌아옴.

## 테스트

`tests/test_segment_ops.py`에 다음 케이스 추가:

1. 두 OK SPEECH 병합 — 필드가 예상대로 결합되는지
2. OK + FIX 병합 — corrections 합쳐지고 status = FIX
3. NG 인접 — False 반환, 리스트 불변
4. 사이 SILENCE 제거 확인
5. `cut_ranges` 있는 두 세그먼트 병합 — 결과가 정규화되는지
6. `head_extra`/`tail_extra` 보존 확인
7. `suspect_word_indices` 오프셋 보정 확인

API 엔드포인트는 기존 review_server 테스트가 없어 보이므로 스펙에서 제외 (수동 QA).

## 구현 범위

- `segment_ops.py`: `merge_adjacent_segments` 추가
- `review_server.py`: `/api/merge` 엔드포인트 추가
- `static/review.html`: 세그먼트 박스에 "↑ 앞과 합치기" 버튼 추가, 클릭 핸들러 연결
- `tests/test_segment_ops.py`: 위 7개 테스트 케이스 추가

## 호환성

- 기존 저장된 segments.json과 완전 호환 (스키마 변경 없음)
- `--resume` 영향 없음
- Claude 에이전트 프롬프트 영향 없음 (병합은 에이전트 분석 이후 사용자가 수행)
