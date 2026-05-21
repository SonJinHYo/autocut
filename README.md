# AutoCut - 영상 편집 자동화 파이프라인

대본을 읽다 발생한 재시도(retake)를 자동으로 감지해 제거하고, STT 오인식을 교정하며, 브라우저 기반 검수 UI를 제공합니다.

## 설치 (macOS Apple Silicon)

```bash
git clone https://github.com/SonJinHYo/autocut.git
cd autocut
bash setup.sh
```

`setup.sh` 가 자동으로 처리합니다:

- Xcode Command Line Tools · Homebrew · ffmpeg
- uv + Python 3.12 + 프로젝트 의존성 (`uv sync`)
- Claude Code CLI (설치돼 있지 않을 경우)

> macOS Apple Silicon 전용입니다 — `mlx-whisper` 요구사항. Intel Mac은 지원하지 않습니다.

## 촬영 규칙

- 컷 신호나 특정 침묵 패턴이 **필요 없습니다**
- 더듬거리거나 잘못 말했으면 그냥 **다시 읽으면** 됩니다
- AI가 텍스트 내용을 보고 실패한 시도를 자동으로 가려냅니다
  - 세그먼트 간 재시작 (앞 세그먼트 NG)
  - 세그먼트 내 더듬거림 (corrected_text에서 제거)
  - 부분 재시작 / 자기 교정 (corrected_text에서 제거)

## 사용법

### Claude Code 스킬 (권장)

클론한 디렉토리에서 Claude Code를 실행한 뒤 슬래시 커맨드를 사용합니다:

```bash
claude
```

Claude Code 안에서:

```
/autocut-analyze /path/to/video.mp4
```

STT → 분할 → 서브에이전트 분석(오타 교정 / 재시도 제거) → 브라우저 검수까지 자동으로 오케스트레이션됩니다.

### 직접 실행

```bash
# 기본 사용
uv run python autocut.py /path/to/video.mp4

# 옵션
uv run python autocut.py input.m4a \
  --model large-v3-turbo \       # Whisper 모델 (default: large-v3-turbo)
  --language ko \                 # 언어 (default: ko)
  --keywords "컷,삭제" \          # 커스텀 키워드
  --port 8080 \                   # 리뷰 UI 포트
  --output-dir ./output           # 출력 디렉토리
```

## 파이프라인

1. **mlx-whisper STT** → word-level timestamps 추출
2. **세그먼트 분할** → 침묵 기반 문장 단위 분할
3. **에이전트 분석** → NG 판정 (컷 신호 + 실패 테이크 감지) + STT 오인식 교정 + 간격 할당
4. **브라우저 검수** → localhost:8080에서 타임라인 확인/수정
5. **FFmpeg 출력** → 1차 편집본 + SRT 자막

## Claude API 연동 (선택)

텍스트 교정 기능을 사용하려면:

```bash
export ANTHROPIC_API_KEY=your-key-here
```

없어도 기본 파이프라인은 정상 동작합니다.

## 출력물

- `{basename}_edited.m4a` — 1차 편집본
- `{basename}.srt` — SRT 자막 (편집본 타임라인 기준)
- `{basename}_cuts.json` — 컷 리스트 (복구/수정 가능)
- `{basename}_stt.json` — STT 원본 결과
