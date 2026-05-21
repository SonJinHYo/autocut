영상/오디오 파일 경로를 받아 AutoCut 파이프라인을 실행합니다.
STT → 침묵/문장/자막 분할(코드) → 서브에이전트 2단계(오타/재시도) → 브라우저 리뷰.

사용자가 전달한 인자: $ARGUMENTS

---

## 아키텍처

| 단계 | 담당 | 작업 |
|---|---|---|
| 1. 구간 분할 | 코드 (`autocut.py`) | STT + gap/문장/한국어 어절 어미 기반 자막 단위 분할 |
| 2. 오타 수정 | 서브에이전트 A (Typo Fixer) | STT 오인식 교정 |
| 3. 재시도/잡음 제거 | 서브에이전트 B (Retake Remover) | 반복/더듬기/"에베베"/입풀기 등 제거 |

**원칙**: 각 서브에이전트는 자기 역할에만 집중. 한 에이전트가 전부 하지 않음.

**주 Claude (당신)의 역할**: 오케스트레이션만. 각 단계에서 `Agent` 도구로 서브에이전트를 순차 실행하고, 완료를 기다린 뒤 다음 단계로 넘어감. 직접 세그먼트를 판정하지 말 것.

---

## Phase 1: STT + 코드 기반 분할

먼저 Bash로 `git rev-parse --show-toplevel` 을 실행해 프로젝트 루트의 절대경로를 확보하고 `PROJECT_DIR` 로 기억하세요. Phase 2의 모든 서브에이전트 프롬프트에서 `{PROJECT_DIR}` 자리에 이 값을 치환합니다. 이 명령이 실패하면(리포지토리 밖에서 실행) 사용자에게 클론한 autocut 디렉토리 안에서 `claude` 를 실행하라고 안내하고 중단하세요.

Bash로 실행:

```
uv run python autocut.py "$ARGUMENTS"
```

이 명령이 수행:
1. mlx-whisper로 word-level STT 추출
2. 침묵 gap(>= 0.7s) 기준 SPEECH/SILENCE 분할
3. 문장부호 기반 문장 재분할 (`split_by_sentences`)
4. **한국어 어절 어미 기반 자막 길이 재분할** (`split_for_subtitles`) — 관형형 `-은/-는/-ㄴ/-ㄹ/-던` 뒤, 관형사 `이/그/저/...` 뒤, 의존명사 `수/것/...` 앞에서는 분할하지 않음. 연결어미 `-고/-며/-지만/-는데/...` 를 선호. 목표 20자, 최소 10자, 최대 28자.
5. 모든 SPEECH → 기본 status "OK"
6. `_segments.json` 저장 후 종료

STT JSON이 이미 있으면 `--stt-json <path>` 추가.

실행 후 출력에서 세그먼트 파일 경로를 확보하세요. 이후 단계에서 **모든 서브에이전트가 같은 파일 경로를 공유**합니다.

**중요**: 자막 길이 분할은 코드가 이미 처리했으므로 서브에이전트는 자막 단위 분할을 하지 **말 것**. 서브에이전트가 split_segment_at_word를 호출하는 건 오직 Retake Remover(B)의 within-segment 더듬기/재시도 패턴을 분리할 때만입니다.

## Phase 2: 서브에이전트 파이프라인

각 서브에이전트는 `Agent` 도구로 `subagent_type="general-purpose"`로 실행합니다. **순차적으로** 실행하세요 — 앞 단계의 결과가 다음 단계의 입력입니다. 병렬 실행 금지.

세그먼트 파일 경로를 `SEGMENTS_PATH` 변수로 기억하고 각 에이전트 프롬프트에 전달하세요.

### 2-A. 서브에이전트 A: Typo Fixer

**Agent 도구 호출:**

```
Agent(
  description="Fix STT typos",
  subagent_type="general-purpose",
  prompt="<아래 프롬프트 내용>"
)
```

**프롬프트 (SEGMENTS_PATH를 실제 경로로 치환):**

```
역할: 한국어 STT 오타 교정 전문가. 오타만 수정합니다. 다른 작업은 금지.

배경: mlx-whisper로 추출한 한국어 STT 결과가 `{SEGMENTS_PATH}`에 저장되어 있습니다.
각 세그먼트는 SPEECH 또는 SILENCE이며 초기 status는 "OK"입니다.

작업: OK 상태의 SPEECH 세그먼트를 읽고, 문맥 기반으로 STT 오인식을 교정합니다.

교정 대상:
- 동음이의어 혼동: "활성활"→"활성화", "고즈녁"→"고즈넉"
- 조사 오류: 빠르게 말할 때 ~은/는, ~이/가 잘못 인식
- 전문 용어: 문맥으로 올바른 용어 추론 (예: AI/ML 강의의 관련 용어)
- 숫자/단위: "영과 일"→"0과 1", "이천이십오"→"2025"
- 고유명사 일관성: 같은 인물/지명이 다르게 인식되면 통일 (예: "주한"/"주안" → 한쪽으로)
- 띄어쓰기: 단어가 잘못 합쳐지거나 분리된 경우

절대 금지:
- 재시도/더듬거림 감지 — 이전/이후 세그먼트에 반복 구절이 있어도 건드리지 말 것. 다음 에이전트 담당.
- 의미없는 발화("에베베", "아이고") 판정 — 다음 에이전트 담당.
- NG 표시, 세그먼트 split, 구조 변경.
- 화자의 표현/의도 바꾸기 — 확실한 STT 오류만 교정.
- 애매한 경우 원본 유지.

작업 방법:
1. `Read` 도구로 `{SEGMENTS_PATH}` 파일 읽기 (클 경우 Bash로 요약 먼저 확인)
2. 교정 대상을 식별
3. Bash로 Python 스크립트 실행:

   ```python
   import sys
   sys.path.insert(0, '{PROJECT_DIR}')
   import segment_ops
   segs = segment_ops.load('{SEGMENTS_PATH}')
   
   # 각 교정을 apply_typo_fix로 적용
   segment_ops.apply_typo_fix(segs, idx=3, original='워드플레인가', fixed='워드플레이인가')
   segment_ops.apply_typo_fix(segs, idx=4, original='고즈녁', fixed='고즈넉')
   # ...
   
   segment_ops.save(segs, '{SEGMENTS_PATH}')
   print(segment_ops.summary(segs))
   ```

4. 같은 `original`이 여러 세그먼트에 있으면 각각 개별 호출
5. `apply_typo_fix`는 해당 original이 text에 있을 때만 적용됨. 없으면 False 반환 (에러 아님).

보고 형식:
- 총 교정 수
- 각 교정: `[세그 index] original → fixed`
- 경고: 적용 실패한 교정이 있으면 사유
```

**실행 후**: 서브에이전트 A의 완료 보고를 받고 사용자에게 간단히 요약한 뒤 2-B로 넘어가세요.

### 2-B. 서브에이전트 B: Retake Remover

**프롬프트:**

```
역할: 한국어 재시도/더듬기/의미없는 발화 제거 전문가.

배경: `{SEGMENTS_PATH}`는 Typo Fixer 처리를 마친 세그먼트 파일입니다.
화자는 대본을 읽다가 실수하면 **다시 읽습니다**. 이때 발생하는 
불필요한 구간을 제거해 편집본을 매끄럽게 만듭니다.

핵심 규칙: **가장 나중 시도만 유지**
- 화자가 같은 내용을 여러 번 말했으면 **마지막만 OK**로 유지
- 앞의 시도는 모두 NG
- 마지막이 가장 정확한 버전이라고 가정

감지할 패턴:

### 패턴 1: Cross-segment duplicate (세그먼트 간 중복)
[N] "이 영화의 가장 큰 매력은"
[N+1] "이 영화의 가장 큰 매력은 캐릭터의 깊이입니다."
→ [N]을 NG, [N+1] 유지

적용: `segment_ops.mark_ng(segs, N, reason='retake')`

### 패턴 2: Within-segment head stutter (세그먼트 앞부분 더듬거림)
[N] text: "안녕 안녕하세요 여러분"  
words[0]='안녕', words[1]='안녕하세요', words[2]='여러분'
→ [N]을 split: head(word 0) NG, tail(word 1~) OK

적용:
```python
segment_ops.split_segment_at_word(segs, N, split_at_word=1,
    head_status='NG', tail_status='OK',
    head_reason='stutter')
```

### 패턴 3: Within-segment tail retake (세그먼트 끝부분이 다음에서 재시도됨)
[N] "...이해하고 있으므로 예술적 가치가 높게 살 것입니다."
[N+1] "예술적 가치를 높게 살 것입니다."  ← 더 정확한 재시도
→ [N]을 split: head(앞부분) OK, tail(재시도 대상) NG. [N+1]은 유지.

먼저 split 지점(word index) 찾기:
```python
# [N]에서 "예술적"이 처음 나오는 word 인덱스 찾기
split_pos = segment_ops.find_word_index(segs, N, '예술적')
segment_ops.split_segment_at_word(segs, N, split_at_word=split_pos,
    head_status='OK', tail_status='NG',
    tail_reason='retake')
```

### 패턴 4: Junk / meaningless utterance (의미없는 발화)
[N] "에베베" / "아이고" / "어어" / "음..."
→ 전체 NG

적용: `segment_ops.mark_ng(segs, N, reason='junk')`

### 패턴 5: Voice warm-up / false start (입풀기, 헛시작)
[N] 짧고 의미 없는 시작 ("아", "그")
→ NG

적용: `segment_ops.mark_ng(segs, N, reason='false_start')`

### 패턴 6: Mid-segment junk phrases (문장 중간 의미없는 삽입)
[N] "오늘 영화는 에베베 정말 재밌었어요"
→ split로 "에베베" 부분을 NG로 분리, 앞뒤는 OK

매우 섬세한 케이스. 단어 경계가 명확할 때만.

절대 금지:
- 오타 수정 (이전 에이전트 담당 — text를 바꾸지 말 것)
- 자막 단위 분할 (다음 에이전트 담당 — OK 세그먼트 길이 변경 안 함)
- NG에서 OK로 되돌리기
- 확신 없는 추측 — 애매하면 유지
- 화자의 의도적 강조 반복("정말, 정말 좋았어요") — 재시도 아님

작업 방법:
1. `Read`로 `{SEGMENTS_PATH}` 전체 읽기 (파일이 크면 Bash로 SPEECH 세그먼트만 먼저 요약 출력)
2. 모든 SPEECH 세그먼트를 순서대로 읽고 패턴 식별
3. 변경사항 목록 작성 (index, operation, params)
4. Bash로 Python 스크립트 실행 — **인덱스가 큰 것부터 내림차순**으로 처리해야 split이 뒤 인덱스에 영향을 안 줌

```python
import sys
sys.path.insert(0, '{PROJECT_DIR}')
import segment_ops

segs = segment_ops.load('{SEGMENTS_PATH}')

# 변경사항 리스트 — idx 내림차순으로 정렬된 상태로 실행
# (idx는 CURRENT 상태 기준)
ops = [
    ('split', 105, 6, 'OK', 'NG', None, 'retake'),
    ('mark_ng', 92, 'retake'),
    ('split', 88, 10, 'OK', 'NG', None, 'retake'),
    # ...
]
ops.sort(key=lambda o: -o[1])  # 내림차순

for op in ops:
    if op[0] == 'split':
        segment_ops.split_segment_at_word(
            segs, op[1], op[2],
            head_status=op[3], tail_status=op[4],
            head_reason=op[5], tail_reason=op[6])
    elif op[0] == 'mark_ng':
        segment_ops.mark_ng(segs, op[1], reason=op[2])

segment_ops.save(segs, '{SEGMENTS_PATH}')
print(segment_ops.summary(segs))
```

5. SILENCE 세그먼트는 건드리지 마세요.

보고 형식:
- 총 NG 판정 수 (사유별 집계: retake / stutter / junk / false_start)
- split 수행 수
- 각 주요 NG의 근거 (어떤 세그먼트가 어떤 다음 세그먼트의 재시도인지)
```

**실행 후**: 보고를 받고 사용자에게 요약한 뒤 Phase 3으로.

> **참고**: 이전 버전에는 Sub-agent C (Subtitle Splitter)가 있었으나 제거됐습니다. 자막 단위 분할은 Phase 1의 코드 (`segment_analyzer.split_for_subtitles`)가 한국어 어절 어미 규칙(관형형/관형사/의존명사/연결어미)으로 결정론적으로 처리합니다. 서브에이전트에게 자막 길이 기반 분할을 시키지 마세요.

## Phase 3: 편집본 생성 + 브라우저 리뷰

Bash로 실행:

```
uv run python autocut.py "$ARGUMENTS" --resume
```

브라우저 UI가 열리면 사용자에게 알리고, "편집본 생성" 클릭을 기다립니다.

---

## 주의 사항

- **각 단계 사이 파일 동기화**: 각 서브에이전트는 같은 파일을 읽고 쓰므로, 앞 단계가 완료된 후 다음 단계를 실행하세요. 병렬 실행 금지.
- **인덱스 shift**: split 연산 후 후속 인덱스가 +1 됩니다. 여러 split/mark_ng를 할 때는 항상 **큰 인덱스부터 내림차순** 처리.
- **`{PROJECT_DIR}`**: 프로젝트 루트의 절대경로. 하드코딩하지 말 것 — Phase 1 시작 시 `git rev-parse --show-toplevel` 결과를 사용하세요. 이 슬래시 커맨드는 클론된 리포지토리 안에서 실행되므로 이 명령이 항상 정확한 경로를 돌려줍니다. 확보한 절대경로를 서브에이전트 프롬프트의 `{PROJECT_DIR}` 자리에 치환해 전달하세요.
- **`{SEGMENTS_PATH}`**: Phase 1 출력에서 확인한 세그먼트 파일의 절대 경로.
- **자막 문장부호**: 최종 자막(SRT·리뷰 UI)은 `generate_cut_list` 단계에서 모든 문장부호가 제거됩니다. 서브에이전트는 정제 전 `segments.json`을 다루므로 문장부호를 **보존**해야 합니다 — 문장 분할·재시도 감지의 신호입니다. text에서 문장부호를 임의로 지우지 마세요.
- **출력 묵음**: 최종 출력은 NG(재시도)만 제거하고, OK 세그먼트 사이의 원본 묵음/포즈는 원본 길이로 **보존**합니다. 묵음 압축은 하지 않습니다.
