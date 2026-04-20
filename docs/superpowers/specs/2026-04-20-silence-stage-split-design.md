# Silence Stage Split — Design Spec

**Date:** 2026-04-20
**Status:** Approved, pending implementation plan

## 목적

묵음 처리를 AutoCut 파이프라인의 독립된 1단계(Phase 0)로 분리한다. 현재 묵음 처리는 STT 이후 word gap 휴리스틱(`segment_analyzer.build_segments`)과 렌더러 무음 합성(`video_editor`)에 흩어져 있다. 이를 **STT 이전의 acoustic 묵음 분석 단계**로 끌어올려, 산출물 `*_silence.json`을 다운스트림(STT, refine, 렌더, UI)이 공유하게 한다.

## 핵심 결정 요약

| 결정 | 선택 | 근거 |
|---|---|---|
| 데이터 분리 형태 | 메타데이터 파일 (입력 파일은 그대로) | 원본 시간축 유지, 비파괴적, 재사용/디버깅 용이 |
| 검출 시점 | STT 이전, acoustic-only | word gap 휴리스틱 의존 제거, STT 가속 가능 |
| 다운스트림 통합 | STT 가속 · refine 단순화 · 렌더 clamp · UI 표시 | (세그먼트 경계 권위는 유지 — word-gap 기반 SPEECH/SILENCE 분기 동작 불변) |
| JSON 스키마 | `{duration, params, silences}` | 최빈 소비자가 "묵음" 정보. 음성 구간은 1줄 헬퍼로 파생 |
| 호출 경로 | `/autocut-analyze`에 Phase 0 흡수 + `/autocut-silence` 단독 + `--skip-silence` 옵션 | 사용성과 독립성 동시 확보 |
| `--skip-silence` 의미 | Phase 0 완전 비활성, 모든 다운스트림 legacy fallback | 안전장치로 기능 자체를 끌 수 있음 |
| 캐시 | 기본 자동 재사용 (`*_silence.json` 존재 시 건너뜀) | 묵음 검출은 결정론적이라 안전 |
| 단독 스킬 동작 | 진단 모드 (묵음 수 · 길이 · 예상 압축률 텍스트 요약) | 단독 호출 가치 부여 |

## 아키텍처

```
[입력: .mp4 / .m4a]
        │
        ▼
┌─────────────────────────┐
│  Phase 0: 묵음 분석       │  ← NEW
│  silence_detector.py    │
└────────┬────────────────┘
         │ *_silence.json (캐시 가능)
         ▼
┌─────────────────────────┐
│  Phase 1: STT + 분할      │  silence.json 읽어:
│  autocut.py · stt_*.py  │    • STT는 음성 구간만 처리
│                         │    • refine_word_boundaries 단순화
└────────┬────────────────┘
         │ *_segments.json
         ▼
┌─────────────────────────┐
│  Phase 2: 서브에이전트    │  변경 없음 (segments.json만)
└────────┬────────────────┘
         │ *_segments.json (수정됨)
         ▼
┌─────────────────────────┐
│  Phase 3: 리뷰 + 편집본   │  silence.json 읽어:
│  review_server,         │    • UI에 묵음 오버레이
│  video_editor.py        │    • 렌더 padding을 묵음 안으로 clamp
└─────────────────────────┘
```

원칙: **silence.json은 있으면 더 좋고, 없어도 작동**. 각 Phase가 파일 존재 여부만 확인해 자연스럽게 fallback.

## Phase 0 — Silence Detector

### 모듈

신규 파일: `silence_detector.py`

### 공개 API

```python
def detect_silences(
    audio_path: str,
    *,
    threshold_db: float = -40.0,
    min_silence_dur: float = 0.5,
    padding: float = 0.05,
) -> dict
```

```python
def speech_ranges(silence_data: dict) -> list[tuple[float, float]]
def load(path: str) -> dict | None
def save(data: dict, path: str) -> None
def summarize(data: dict) -> str  # 진단 모드용 텍스트
```

### 산출 포맷

```json
{
  "duration": 1234.5,
  "params": {
    "threshold_db": -40.0,
    "min_silence_dur": 0.5,
    "padding": 0.05
  },
  "silences": [
    {"start": 5.02, "end": 7.18},
    {"start": 20.1, "end": 22.4}
  ]
}
```

- `silences`는 `start` 오름차순, 비중첩.
- `padding` 적용 후의 **안쪽 경계**를 저장 (저장된 start/end는 바로 clamp에 사용 가능).
- `silences` 빈 배열은 합법적 결과(전구간 음성).

### 알고리즘

1. 입력이 비디오면 `stt_processor.extract_audio`로 `_audio.wav` 추출 (Phase 1과 공유, 중복 추출 방지).
2. librosa/numpy로 10ms 프레임 dBFS 엔벨로프 계산 (기존 `stt_processor.refine_word_boundaries`의 envelope 코드 스타일 재사용).
3. `threshold_db` 이하 프레임의 연속 런(run) 검출.
4. `min_silence_dur` 미만 런은 드롭.
5. 각 런에 `padding`만큼 안쪽으로 수축. 수축 후 길이가 0 이하이면 드롭.
6. `{duration, params, silences}` 반환.

### 저장 경로

`{output_dir}/{basename}_silence.json` — STT/segments 파일과 같은 위치.

## Phase 1 통합

### 1) STT 가속

`stt_processor.py`에 추가:

```python
def run_stt_chunked(
    audio_path: str,
    speech_ranges: list[tuple[float, float]],
    *,
    model_name: str,
    language: str,
) -> dict:
    """각 speech 구간을 개별 STT → word timestamps에 구간 오프셋 가산 후 합침."""
```

`autocut.py` Step 1:

```python
silence_data = silence_detector.load(silence_path)
if silence_data and not args.skip_silence:
    speech = silence_detector.speech_ranges(silence_data)
    stt_result = run_stt_chunked(audio_path, speech, model_name=args.model, language=args.language)
else:
    stt_result = run_stt(audio_path, model_name=args.model, language=args.language)
```

- 청크 경계는 이미 묵음 내부라 단어 절단 위험 최소.
- mlx-whisper 모델은 한 번 로드 후 반복 호출 (warmup 오버헤드는 최초 1회만).

### 2) refine_word_boundaries 단순화

`stt_processor.py`에 추가:

```python
def refine_word_boundaries_from_silences(
    stt_result: dict,
    silence_data: dict,
) -> dict:
    """기존 CONTAINED/AFTER/BEFORE 분류 로직을 유지하되,
    프레임 단위 dBFS 재계산 대신 silences 배열에 이진탐색으로 처리."""
```

`autocut.py` Step 1.6:

```python
if silence_data and not args.skip_silence:
    stt_result = refine_word_boundaries_from_silences(stt_result, silence_data)
else:
    stt_result = refine_word_boundaries(stt_result, audio_path)  # 기존
```

### 3) Phase 0 자동 실행 + 캐시

`autocut.py`에 Step 0 추가 (Step 1 직전):

```python
silence_path = os.path.join(output_dir, f"{basename}_silence.json")
silence_data = None
if not args.skip_silence:
    silence_data = silence_detector.load(silence_path)
    if silence_data is None:
        # 비디오면 audio 먼저 추출 (Step 1과 공유)
        if ext_in in VIDEO_EXTS and not os.path.exists(audio_for_detect):
            extract_audio(input_path, audio_for_detect)
        silence_data = silence_detector.detect_silences(audio_for_detect)
        silence_detector.save(silence_data, silence_path)
```

## Phase 3 통합

### 1) 렌더 padding clamp

`segment_analyzer.generate_cut_list` (또는 `video_editor._expand_segment_chunks`)에서:

- OK 세그먼트의 `cut_start` / `cut_end`를 계산할 때, `HEAD_PADDING`/`TAIL_PADDING`으로 확장된 경계가 **가장 가까운 묵음 구간 안쪽**에 들어가도록 clamp.
- 묵음 구간 바깥으로 padding이 삐져나오면 묵음의 안쪽 경계까지만 확장.
- silence_data가 없으면 현행 동작(이웃 세그먼트 경계 clamp) 유지.

### 2) gap_after 실측 병기

`segment_analyzer.py`에서 cut_list 생성 시 각 OK 세그먼트에 추가 필드:

```python
seg["gap_after"] = llm_suggested_or_default  # 0.3 / 0.6 / 0.8 (현행)
seg["gap_after_actual"] = round(actual_silence_between, 3)  # silence_data 기반 실측
```

`actual_silence_between` 계산: 현재 OK 세그먼트의 `end`와 다음 OK 세그먼트의 `start` 사이 구간에서, `silences` 배열과 **교집합 길이의 합**. 둘 사이에 NG 세그먼트가 있어도 원본 시간축에서 해당 구간의 순수 묵음 총량을 재는 것.

- 렌더러는 기본적으로 `gap_after` 사용 (기존 동작 유지).
- 리뷰 UI에 "실측 사용" 토글 옵션 추가 시 `gap_after_actual`로 스위칭 가능 (기본 off).

### 3) 리뷰 UI 오버레이

- `review_server`가 silence.json을 읽어 `cut_list`에 `silence_ranges` 필드 주입.
- `static/review.html` 타임라인에 옅은 파란 띠로 묵음 오버레이.
- 기존 SILENCE 세그먼트(word-gap 기반, `var(--sil)` 회색)와 색상 구분.

## 호출 경로

### `/autocut-analyze <file>` — 기본 흐름

- Phase 0 자동 실행 (캐시 hit 시 건너뜀) → Phase 1 → 2 → 3.
- 기존 스킬 문서(`.claude/commands/autocut-analyze.md`)에 Phase 0 절 추가. Phase 1 설명에 "silence.json을 읽어 STT 가속" 문구 추가.

### `/autocut-silence <file>` — 단독

- 신규 스킬: `.claude/commands/autocut-silence.md`
- 동작: `uv run python autocut.py <file> --silence-only` 실행.
- 진단 텍스트 출력 (예시):
  ```
  묵음 분석 완료: /path/to/file_silence.json
  - 총 묵음: 47개
  - 가장 긴 묵음: 3.24s
  - 총 묵음 시간: 62.1s / 원본 1234.5s (5.0%)
  - 예상 STT 가속: ~5%
  ```

### `/autocut-analyze <file> --skip-silence`

- Phase 0 비활성, silence.json 생성 안 함.
- Phase 1/3는 silence.json 부재로 자동 fallback → 완전한 legacy 동작.

### `autocut.py` CLI 변경사항

- 새 옵션: `--skip-silence`, `--silence-only`, `--silence-json <path>`(명시 캐시 경로).
- 기존 `--resume`와 상호작용: resume 모드에서도 silence.json을 찾아 Phase 3에서 활용.

## 파일 구조 변경

**신규**
- `silence_detector.py`
- `.claude/commands/autocut-silence.md`
- `tests/test_silence_detector.py`
- `tests/test_run_stt_chunked.py`
- `tests/test_refine_from_silences.py`
- `docs/superpowers/specs/2026-04-20-silence-stage-split-design.md` (본 문서)

**수정**
- `autocut.py` — Step 0 추가, `--skip-silence` / `--silence-only` / `--silence-json` 옵션
- `stt_processor.py` — `run_stt_chunked`, `refine_word_boundaries_from_silences` 추가
- `segment_analyzer.py` — `gap_after_actual` 필드 주입 (cut_list 생성 시)
- `video_editor.py` — silence-aware padding clamp
- `review_server.py` — cut_list에 `silence_ranges` 주입
- `static/review.html` — 묵음 오버레이 렌더링
- `.claude/commands/autocut-analyze.md` — Phase 0 설명 추가, Phase 1 설명 보강

## 에러 처리 / Fallback

| 상황 | 동작 |
|---|---|
| silence.json 없음 | 모든 다운스트림이 현행 동작 (legacy) |
| silence.json 깨짐 (JSON parse 실패) | 경고 로그 + 없는 것처럼 처리 (legacy fallback). 깨진 파일은 건드리지 않음. |
| silences 빈 배열 | 합법. 음성 구간 = 전체. STT 청킹은 단일 청크 = 원본 그대로. |
| dBFS 분석 실패 (파일 손상 등) | Phase 0만 실패 보고하고 파일 생성하지 않음. Phase 1 이후는 legacy fallback. 파이프라인 중단 없음. |
| padding 적용 후 silence가 0 길이 | 해당 silence 드롭. |
| Phase 1 청킹 중 빈 청크 / 지나치게 짧은 청크(<100ms) | 드롭. |

## 테스트 전략

### 단위
- `tests/test_silence_detector.py`
  - 합성 오디오: 사인파 + 정적 묵음 삽입 → 검출 위치/개수 정확도.
  - 경계값: `threshold_db`, `min_silence_dur`, `padding` 파라미터가 결과에 미치는 영향.
  - 묵음 0개 / 전체 묵음 / 첫 frame부터 묵음 / 마지막 frame까지 묵음 edge case.
  - `speech_ranges()` 역산 정확도.
  - `load()`의 파일 없음 / 깨진 JSON 처리.
- `tests/test_run_stt_chunked.py`
  - mock STT 함수로 청킹 입력 검증 (각 청크가 올바른 offset으로 호출되는지).
  - word timestamps에 offset이 정확히 가산되는지.
  - 빈 speech ranges / 단일 청크 / 다중 청크.
- `tests/test_refine_from_silences.py`
  - 기존 `test_stt_processor`의 CONTAINED/AFTER/BEFORE 케이스를 silence-data 기반 구현으로 재실행.
  - 이진탐색 경계 케이스 (첫/마지막 silence).

### 통합
- `tests/test_video_editor.py`에 silence-aware clamp 케이스 추가.
  - OK 세그먼트 양 끝 padding이 묵음 안에 수렴하는지.
  - silence_data 없을 때 기존 clamp 동작 유지.
- E2E smoke: 짧은 샘플 오디오에 대해 `--skip-silence` on/off 두 파이프라인이 모두 완주하고 결과 비교.

## 마이그레이션 / 호환성

- 기존 `*_segments.json` / `*_cuts.json` 스키마 변경 없음.
- `seg["gap_after_actual"]` 필드는 추가만 (기존 코드가 이 필드를 안 읽으면 무해).
- `cut_list["silence_ranges"]`도 추가만.
- 기존 사용자 `--resume` 흐름 영향 없음 (silence.json 부재 시 legacy fallback).

## YAGNI — 제외한 것

- **build_segments 경계 권위 이동 (Q3-B)**: 세그먼트 분기는 계속 word gap 기반. silence.json은 보조 정보로만 사용. (변경이 크고 기존 테스트에 광범위한 영향)
- **실측 gap_after 기본 활성화**: 당장은 필드만 추가하고 렌더링 기본 동작은 유지. 사용자가 리뷰 UI에서 토글해야 반영. (현행 LLM 기반 표준화 gap이 의도된 동작)
- **병렬 STT 청킹**: mlx-whisper 모델은 단일 인스턴스 순차 호출. 병렬화 최적화는 향후 과제.

## 다음 단계

이 스펙이 승인되면 `writing-plans` 스킬로 구현 계획을 작성한다.
