#!/usr/bin/env bash
# AutoCut 설치 스크립트 (macOS Apple Silicon 전용)
#
# 사용법:
#   git clone https://github.com/SonJinHYo/autocut.git
#   cd autocut
#   bash setup.sh
#
# 이 스크립트가 하는 일:
#   1. macOS Apple Silicon 환경 확인
#   2. Xcode Command Line Tools / Homebrew / ffmpeg 설치
#   3. uv + Python 3.12 + 프로젝트 의존성 설치 (uv sync)
#   4. Claude Code CLI 설치 (없을 경우, best-effort)
#
# 글로벌 ~/.claude 설정(스킬/플러그인/메모리)은 건드리지 않습니다.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

log()  { printf '\033[1;34m[AutoCut]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[경고]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[에러]\033[0m %s\n' "$*" >&2; }

# --- 1. 환경 확인 --------------------------------------------------------
if [[ "$(uname -s)" != "Darwin" ]]; then
  err "macOS 전용입니다."
  exit 1
fi
if [[ "$(uname -m)" != "arm64" ]]; then
  err "Apple Silicon (arm64)이 필요합니다. mlx-whisper는 Intel Mac을 지원하지 않습니다."
  exit 1
fi
log "macOS Apple Silicon 확인 완료."

# --- 2. Xcode Command Line Tools ----------------------------------------
if ! xcode-select -p >/dev/null 2>&1; then
  log "Xcode Command Line Tools 설치 중... (GUI 팝업이 뜨면 '설치' 클릭)"
  xcode-select --install || true
  until xcode-select -p >/dev/null 2>&1; do
    sleep 5
    log "  ...Xcode CLT 설치 대기"
  done
fi
log "Xcode CLT: $(xcode-select -p)"

# --- 3. Homebrew --------------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  log "Homebrew 설치 중..."
  NONINTERACTIVE=1 /bin/bash -c \
    "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi
if [[ -x /opt/homebrew/bin/brew ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
elif [[ -x /usr/local/bin/brew ]]; then
  eval "$(/usr/local/bin/brew shellenv)"
fi
command -v brew >/dev/null 2>&1 || { err "Homebrew 설치 실패"; exit 1; }
log "Homebrew: $(brew --version | head -1)"

# --- 4. ffmpeg ----------------------------------------------------------
if ! command -v ffmpeg >/dev/null 2>&1; then
  log "ffmpeg 설치 중..."
  brew install ffmpeg
fi
log "ffmpeg: $(ffmpeg -version | head -1 | awk '{print $1, $2, $3}')"

# --- 5. uv + Python 3.12 + 의존성 ---------------------------------------
if ! command -v uv >/dev/null 2>&1; then
  log "uv 설치 중..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || {
  err "uv 설치 실패. 새 터미널을 열고 'bash setup.sh' 를 다시 실행해 주세요."
  exit 1
}
log "uv: $(uv --version)"

log "Python 3.12 + 프로젝트 의존성 설치 중 (uv sync)..."
uv sync
log "의존성 설치 완료."

# --- 6. Claude Code CLI (best-effort) -----------------------------------
# 자동 설치 실패가 setup 전체를 중단시키지 않도록 모든 경로를 best-effort 로 둠.
if command -v claude >/dev/null 2>&1; then
  log "Claude Code 감지됨: $(claude --version 2>/dev/null || echo installed)"
else
  log "Claude Code CLI 설치 중..."
  if curl -fsSL https://claude.ai/install.sh 2>/dev/null | bash; then
    export PATH="$HOME/.local/bin:$PATH"
    log "Claude Code 설치 완료 (native installer)."
  elif brew install --cask claude-code; then
    log "Claude Code 설치 완료 (Homebrew)."
  else
    warn "Claude Code CLI 자동 설치 실패 — 아래 명령으로 수동 설치하세요:"
    warn "    curl -fsSL https://claude.ai/install.sh | bash"
    warn "  또는  brew install --cask claude-code"
  fi
fi

# --- 7. 완료 안내 -------------------------------------------------------
cat <<'EOF'

────────────────────────────────────────────────────────
 ✅ 설치 완료!

 1) 이 디렉토리에서 Claude Code 실행:

      claude

    ('claude: command not found' 가 나오면 새 터미널을 연 뒤
     이 디렉토리로 돌아와 다시 실행하세요. 최초 1회 로그인 안내를 따르세요.)

 2) Claude Code 안에서 스킬 사용:

      /autocut-analyze /path/to/video.mp4

    STT → 분할 → 서브에이전트 분석 → 브라우저 검수까지 자동 진행됩니다.

 스킬 없이 직접 실행:

      uv run python autocut.py /path/to/video.mp4

 Claude API 키 (선택 — 텍스트 교정 기능):

      export ANTHROPIC_API_KEY=sk-ant-...
────────────────────────────────────────────────────────
EOF
