"""Segment Analyzer - Uses Claude API for segment classification and text correction."""
import json
import re
import os
import sys

import segment_ops

# Configurable parameters
CUT_KEYWORDS = ["컷", "삭제", "리셋"]
SILENCE_THRESHOLD = 0.7       # seconds - gap between words to mark sentence boundary
LONG_SILENCE_THRESHOLD = 1.5  # seconds - gap to insert SILENCE segment
MIN_GAP_SAME_TOPIC = 0.3      # seconds - minimum gap within same topic
MIN_GAP_TOPIC_CHANGE = 0.6    # seconds - minimum gap at topic change
HEAD_PADDING = 0.15            # seconds - padding before first word of OK segment
TAIL_PADDING = 0.25            # seconds - padding after last word of OK segment
WORD_DURATION_SUSPECT_THRESHOLD = 1.5  # seconds - flag words longer than this as hidden-retake suspects

# Subtitle-length splitter parameters (web/YouTube convention)
SUBTITLE_TARGET_CHARS = 20
SUBTITLE_MIN_CHARS = 10
SUBTITLE_MAX_CHARS = 28
SUBTITLE_MAX_DURATION = 5.0


def build_segments(words: list) -> list:
    """Split word list into sentence-level segments based on gaps."""
    if not words:
        return []
    
    segments = []
    current_words = [words[0]]
    
    for i in range(1, len(words)):
        gap = words[i]["start"] - words[i - 1]["end"]
        if gap >= SILENCE_THRESHOLD:
            segments.append(_make_segment(current_words))
            # Add silence segment if gap is significant
            if gap >= LONG_SILENCE_THRESHOLD:
                segments.append({
                    "type": "SILENCE",
                    "start": round(words[i - 1]["end"], 3),
                    "end": round(words[i]["start"], 3),
                    "duration": round(gap, 3),
                    "text": "",
                    "words": [],
                })
            current_words = [words[i]]
        else:
            current_words.append(words[i])
    
    if current_words:
        segments.append(_make_segment(current_words))
    
    return segments


def _make_segment(words: list) -> dict:
    """Create a segment dict from a list of words."""
    text = " ".join(w["word"] for w in words)
    seg = {
        "type": "SPEECH",
        "start": round(words[0]["start"], 3),
        "end": round(words[-1]["end"], 3),
        "duration": round(words[-1]["end"] - words[0]["start"], 3),
        "text": text,
        "words": words,
    }
    rep_indices = [i for i, w in enumerate(words) if w.get("reprocessed")]
    if rep_indices:
        seg["reprocessed_word_indices"] = rep_indices
    return seg


_SENTENCE_END_CHARS = ('.', '?', '!', '。', '？', '！')


def split_by_sentences(segments: list) -> list:
    """Further split SPEECH segments at sentence-ending punctuation.

    STT output (mlx-whisper) includes periods/question marks at sentence
    boundaries. `build_segments()` only splits on silence gaps >= 0.7s, so
    a fluent speaker produces huge multi-sentence blobs. This pass re-splits
    each SPEECH segment at every word that ends with sentence punctuation,
    giving sentence-level granularity for retake detection and UI display.
    """
    result = []
    for seg in segments:
        if seg.get("type") != "SPEECH":
            result.append(seg)
            continue
        words = seg.get("words") or []
        if len(words) <= 1:
            result.append(seg)
            continue

        # Walk words, grouping into sentences at punctuation boundaries
        sentence_groups = []
        current = []
        for w in words:
            current.append(w)
            if w["word"].rstrip().endswith(_SENTENCE_END_CHARS):
                sentence_groups.append(current)
                current = []
        if current:
            sentence_groups.append(current)

        if len(sentence_groups) <= 1:
            result.append(seg)
            continue

        for group in sentence_groups:
            if not group:
                continue
            new_seg = _make_segment(group)
            # Inherit status and any extra fields if present
            if "status" in seg:
                new_seg["status"] = seg["status"]
            result.append(new_seg)

    return result


# ── Subtitle-length splitter ─────────────────────────────────────────
#
# After silence-based and sentence-based splitting, some segments remain
# too long for subtitles (a long clause with no sentence ending, e.g. the
# 24.5s blob in 진주의 진주). This splitter cuts them at linguistically
# natural 어절 boundaries while refusing to break 관형어-체언 relationships
# (the single dominant class of "wrong" break seen in practice).

# Connecting endings (연결어미) — positive signals. Checked BEFORE attributive
# suffixes so -는데/-은데/-는지 etc. are not misclassified as attributive -는.
_CONNECTING_SUFFIXES = (
    "는데", "은데", "ㄴ데",
    "는지", "은지", "ㄴ지",
    "는가", "은가", "ㄴ가",
    "는들",
    "고", "며", "으며",
    "면서", "으면서",
    "지만",
    "거든",
    "니까", "으니까",
    "으면", "면",
    "아서", "어서", "여서",
    "으므로", "므로",
    "더라도", "더니",
    "자마자",
    "려고", "려면", "으려고", "으려면",
    "도록",
    "다가",
)

# Sentence-ending verbal suffixes (종결어미) — speaker's cadence, positive.
_FINAL_SUFFIXES = ("다", "까", "죠", "네", "요", "지", "라", "냐")

# Attributive/relative endings — hard block (word modifies next 체언).
# Only checked AFTER connecting suffixes to avoid blocking -는데/-은데.
_ATTRIBUTIVE_SUFFIXES = ("는", "은", "ㄴ", "ㄹ", "을", "던")

# Standalone 관형사 / 수관형사 — hard block (word modifies next 체언).
_ATTRIBUTIVE_WORDS = frozenset([
    "이", "그", "저",
    "어느", "어떤", "무슨",
    "모든", "온", "뭇", "여러",
    "새", "헌",
    "한", "두", "세", "네", "몇",
])

# 의존명사 — hard block if NEXT word (needs preceding modifier).
_DEPENDENT_NOUNS = frozenset([
    "수", "것", "바", "데", "줄", "만", "뿐",
    "지", "채", "척", "리", "터",
    "따름", "때문", "덕분", "대로", "탓", "무렵",
])

# Case markers (subject/object/locative) — weak positive. Excludes -은/-는
# which collide with attributive endings and are too ambiguous to score.
_WEAK_CASE_MARKERS = (
    "이", "가", "을", "를",
    "에", "에서", "에게", "한테", "께",
    "로", "으로", "와", "과",
)

_TRAILING_PUNCT_RE = re.compile(r'[.,?!。？！，、:;]+$')


def _char_count(text: str) -> int:
    """Count Korean syllables + Latin alnum, excluding whitespace/punct."""
    return len(re.sub(r'[^\w가-힣]', '', text))


def _strip_trailing_punct(text: str) -> str:
    return _TRAILING_PUNCT_RE.sub('', text.strip())


def _ends_with_any(text: str, suffixes) -> bool:
    return any(text.endswith(s) for s in suffixes)


def _score_boundary(prev_word: dict, next_word: dict, gap: float):
    """Score a split point between two words. Returns None if hard-blocked.

    Precedence:
      1. Hard blocks: 관형사, 의존명사 next, attributive endings.
      2. Connecting endings are checked BEFORE attributive endings so that
         -는데/-은데/-ㄴ데 etc. are positive even though they end in -는/-은.
    """
    prev_raw = prev_word.get('word', '') or ''
    next_raw = next_word.get('word', '') or ''
    prev = _strip_trailing_punct(prev_raw)
    next_stripped = _strip_trailing_punct(next_raw)

    if not prev or not next_stripped:
        return 0.0

    # Hard block: standalone 관형사 / 수관형사 before 체언.
    if prev in _ATTRIBUTIVE_WORDS:
        return None
    # Hard block: next word is 의존명사.
    if next_stripped in _DEPENDENT_NOUNS:
        return None

    gap_bonus = 0.3 if gap >= 0.3 else 0.0

    # Connecting endings win over attributive -는/-은 (handles -는데/-은데/...)
    if _ends_with_any(prev, _CONNECTING_SUFFIXES):
        base = 1.0
        if prev_raw.rstrip().endswith(('.', '?', '!', '。', '？', '！')):
            base = 1.5
        return base + gap_bonus

    # Attributive ending: hard block (relative clause → noun).
    if _ends_with_any(prev, _ATTRIBUTIVE_SUFFIXES):
        return None

    # Sentence-final punctuation present in the word text.
    if prev_raw.rstrip().endswith(('.', '?', '!', '。', '？', '！')):
        return 1.5 + gap_bonus
    if prev_raw.rstrip().endswith((',', '，', ':', ';')):
        return 1.0 + gap_bonus

    # Verbal endings without punctuation (speaker's cadence).
    if _ends_with_any(prev, _FINAL_SUFFIXES):
        return 0.8 + gap_bonus

    # Case markers (weak).
    if _ends_with_any(prev, _WEAK_CASE_MARKERS):
        return 0.3 + gap_bonus

    # Pause alone.
    if gap >= 0.5:
        return 0.4
    if gap >= 0.3:
        return 0.2

    return 0.0


def _find_best_split(seg: dict,
                     target_chars: int,
                     min_chars: int,
                     max_chars: int):
    """Return the best word index at which to split, or None if no valid cut."""
    words = seg.get('words') or []
    n = len(words)
    if n < 2:
        return None

    # Precompute cumulative char counts so head/tail lengths are O(1).
    cum = [0] * (n + 1)
    for i, w in enumerate(words):
        cum[i + 1] = cum[i] + _char_count(w.get('word', ''))
    total_chars = cum[n]

    best = None  # (score, -distance_to_target, split_idx)
    for i in range(1, n):
        head_chars = cum[i]
        tail_chars = total_chars - cum[i]
        if head_chars < min_chars or tail_chars < min_chars:
            continue

        gap = max(0.0, words[i].get('start', 0) - words[i - 1].get('end', 0))
        score = _score_boundary(words[i - 1], words[i], gap)
        if score is None:
            continue

        distance = abs(head_chars - target_chars)
        penalty = 0.05 * distance
        adjusted = score - penalty

        # Prefer head close to target; strong preference when head is in-range.
        in_range_bonus = 0.2 if head_chars <= max_chars else 0.0
        adjusted += in_range_bonus

        key = (adjusted, -distance, -i)
        if best is None or key > best[0]:
            best = (key, i)

    return best[1] if best else None


def split_for_subtitles(segments: list,
                        target_chars: int = SUBTITLE_TARGET_CHARS,
                        min_chars: int = SUBTITLE_MIN_CHARS,
                        max_chars: int = SUBTITLE_MAX_CHARS,
                        max_duration: float = SUBTITLE_MAX_DURATION) -> list:
    """Break long SPEECH segments at 어절 boundaries for subtitle display.

    Runs after `build_segments` and `split_by_sentences`. Splits are made
    via `segment_ops.split_segment_at_word` so that status, gap_after, and
    corrections redistribution follow the same rules as the rest of the
    pipeline. Mutates and returns `segments`.
    """
    i = 0
    while i < len(segments):
        seg = segments[i]
        if seg.get('type') != 'SPEECH':
            i += 1
            continue

        chars = _char_count(seg.get('text', ''))
        duration = float(seg.get('duration', seg.get('end', 0) - seg.get('start', 0)))
        if chars <= max_chars and duration <= max_duration:
            i += 1
            continue

        split_at = _find_best_split(seg, target_chars, min_chars, max_chars)
        if split_at is None:
            print(f"[Analyzer] warning: could not split long segment "
                  f"[{i}] ({chars} chars, {duration:.1f}s): "
                  f"{seg.get('text', '')[:60]}...",
                  file=sys.stderr)
            i += 1
            continue

        status = seg.get('status', 'OK')
        ok = segment_ops.split_segment_at_word(
            segments, i, split_at,
            head_status=status, tail_status=status,
        )
        if not ok:
            # Defensive: split helper refused (shouldn't happen given guard).
            i += 1
            continue
        # Don't increment i — re-check the head in case it's still too long.
    return segments


def _normalize_token(tok: str) -> str:
    """Strip punctuation, keep Hangul/alnum."""
    return re.sub(r'[^\w가-힣]', '', tok)


def _token_list(s: str) -> list:
    return [_normalize_token(t) for t in s.split() if _normalize_token(t)]


def compute_effective_start(seg: dict):
    """Find the effective playback start after retake-prefix removal.

    Scans `corrections` for an entry whose `original` is a token-prefix of the
    segment's raw `text` and whose `fixed` is a suffix of `original`. The count
    of removed head tokens maps 1:1 to the words array, giving the exact start
    time of the post-retake content.

    Returns (effective_start_seconds, effective_word_index). Falls back to
    seg["start"], 0 when no trimming applies.
    """
    words = seg.get("words") or []
    if not words or seg.get("type") != "SPEECH":
        return seg.get("start", 0.0), 0

    raw_tokens = _token_list(seg.get("text", ""))
    for c in seg.get("corrections") or []:
        orig = _token_list(c.get("original", ""))
        fixed = _token_list(c.get("fixed", ""))
        if not orig or len(orig) <= len(fixed):
            continue
        if raw_tokens[:len(orig)] != orig:
            continue
        if fixed and orig[-len(fixed):] != fixed:
            continue
        removed = len(orig) - len(fixed)
        if 0 < removed < len(words):
            return words[removed]["start"], removed

    # Defensive fallback: if corrected_text is shorter than words and tail aligns,
    # trust the length delta as head trim count.
    corr_tokens = _token_list(seg.get("corrected_text", seg.get("text", "")))
    if 0 < len(corr_tokens) < len(words):
        tail_n = min(5, len(corr_tokens))
        w_tail = [_normalize_token(w["word"]) for w in words[-tail_n:]]
        if w_tail == corr_tokens[-tail_n:]:
            removed = len(words) - len(corr_tokens)
            if 0 < removed < len(words):
                return words[removed]["start"], removed

    return seg.get("start", 0.0), 0


def mark_duration_outliers(segments: list,
                           threshold: float = WORD_DURATION_SUSPECT_THRESHOLD) -> int:
    """Flag words whose duration exceeds `threshold` seconds.

    These are typically "hidden retakes": mlx-whisper sometimes absorbs a
    false start ("예... 예술가") into a single output word, leaving the
    duration anomalously long while the text looks clean. Marking these in
    the data lets the review UI highlight them for human inspection without
    auto-cutting.

    Mutates each SPEECH segment in place:
      word['suspect'] = True, word['suspect_reason'] = 'duration_outlier'
      seg['suspect_word_indices'] = [i, ...]

    Returns the total number of words marked across all segments.
    """
    total = 0
    for seg in segments:
        if seg.get("type") != "SPEECH":
            continue
        words = seg.get("words") or []
        suspect_indices = []
        for i, w in enumerate(words):
            dur = w.get("end", 0) - w.get("start", 0)
            if dur >= threshold:
                w["suspect"] = True
                w["suspect_reason"] = "duration_outlier"
                suspect_indices.append(i)
        if suspect_indices:
            seg["suspect_word_indices"] = suspect_indices
            total += len(suspect_indices)
    return total


def assign_default_status(segments: list) -> list:
    """Assign default status to segments (SPEECH → OK, SILENCE → SILENCE).

    NG detection is handled by the agent (Claude Code) in Phase 2,
    which can semantically identify cut signals and failed takes
    regardless of STT accuracy.
    """
    result = []
    for seg in segments:
        seg_copy = dict(seg)
        if seg["type"] == "SILENCE":
            seg_copy["status"] = "SILENCE"
        else:
            seg_copy["status"] = "OK"
        result.append(seg_copy)
    return result


def save_segments(segments: list, output_path: str):
    """Save segments to JSON for Claude Code skill processing."""
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(segments, f, ensure_ascii=False, indent=2)
    print(f"[Analyzer] Saved {len(segments)} segments to {output_path}")


def load_segments(input_path: str) -> list:
    """Load segments from JSON (after Claude Code skill processing)."""
    with open(input_path, "r", encoding="utf-8") as f:
        return json.load(f)


def analyze_with_claude(segments: list, api_key: str = None) -> list:
    """
    Use Claude API to:
    1. Fix STT misrecognition errors based on context
    2. Assign appropriate gap durations between segments
    """
    api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    
    if not api_key:
        print("[Analyzer] No ANTHROPIC_API_KEY found. Skipping Claude analysis.")
        return _fallback_analysis(segments)
    
    # Build the prompt with segment data
    speech_segments = [s for s in segments if s["type"] == "SPEECH"]
    if not speech_segments:
        return segments

    segment_texts = []
    for i, seg in enumerate(segments):
        if seg["type"] == "SPEECH":
            word_count = len(seg.get("words", []))
            segment_texts.append(
                f'[{i}] ({seg["start"]:.1f}s~{seg["end"]:.1f}s, {word_count}words) "{seg["text"]}"'
            )
        elif seg["type"] == "SILENCE":
            segment_texts.append(
                f'[{i}] ({seg["start"]:.1f}s~{seg["end"]:.1f}s) [SILENCE {seg["duration"]:.1f}s]'
            )

    prompt = f"""You are a Korean STT post-processor. Below are all segments (SPEECH + SILENCE) from a script-reading recording.

Context: The speaker reads from a script. When they make a mistake, they simply re-read the line. Segments have already been split at sentence boundaries (periods), so each is usually ~1 sentence. There are NO cut signals, NO keywords.

**Editing rules:**
1. Remove silence (handled automatically)
2. Fix STT typos
3. **Keep only the LAST attempt** of any repeated content — if the speaker said the same thing multiple times, the last is the correct one.

Tasks:

1. **Retake Detection (NG) — keep last attempt only**

   **Pattern A — Cross-segment duplicate**: Two or more consecutive SPEECH segments (SILENCE between them allowed) contain identical or very similar content. Mark ALL EARLIER attempts as NG; keep only the LAST.
   Example:
     [23] "처음에는 영화를 찍기 위함이었을 수도 있습니다."
     [24] SILENCE
     [25] "처음에는 영화를 찍기 위함이었을 수도 있습니다."
     → [23] is NG (reason: "retake"), [25] remains OK

   Another example (progressive refinement — earlier is a prefix of later):
     [47] "이 영화의 가장 큰 매력은"
     [48] "이 영화의 가장 큰 매력은 캐릭터들의 입체적인 감정 표현입니다."
     → [47] is NG, [48] OK

   **Pattern B — Within-segment stutter**: Same word/phrase repeated inside ONE segment. Keep as OK/FIX, record the removal in `corrections`, and place the first occurrence in `original` + remaining suffix in `fixed`.
   Example: "안녕 안녕하세요 여러분" → corrected_text "안녕하세요 여러분"
   IMPORTANT: `original` must be a token-prefix of the segment's raw `text`, and `fixed` must be a suffix of `original`.

   **Pattern C — Self-correction**: Mid-sentence change with "아니", "아니라" etc. Remove the discarded part in corrected_text.
   Example: "10시에 아니 11시에 만났어요" → "11시에 만났어요"

   **Principles:**
   - The LAST attempt is the correct one — mark earlier ones as NG.
   - Only flag clear retakes — when in doubt, keep as OK.
   - Rhetorical repetition ("정말, 정말 좋았어요") is NOT a retake.

2. **STT Correction** (OK segments only):
   - Fix misrecognition based on context (e.g., "활성활" → "활성화")
   - Track all corrections in the corrections array.

3. **Gap Assignment** (OK segments only):
   - gap_after: Same topic 0.3 / Topic transition 0.6 / Section change 0.8

Segments:
{chr(10).join(segment_texts)}

Respond in JSON only. No markdown fences. Format:
[
  {{"index": 0, "status": "OK", "corrected_text": "...", "gap_after": 0.3, "corrections": [{{"original": "...", "fixed": "..."}}]}},
  {{"index": 5, "status": "NG", "reason": "retake"}},
  ...
]

Rules:
- Include ALL SPEECH segments in the response (both OK and NG).
- For NG segments: only index, status, reason needed.
- For OK/FIX with corrections: include the change in `corrections`.
- For OK with no corrections: set corrected_text to original text, corrections to empty array.
- Do NOT include SILENCE segments in the response.
Respond ONLY with the JSON array, nothing else."""

    try:
        import urllib.request
        
        body = json.dumps({
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": prompt}],
        }).encode()
        
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        
        text_content = ""
        for block in data.get("content", []):
            if block.get("type") == "text":
                text_content += block["text"]
        
        # Parse JSON response
        text_content = text_content.strip()
        if text_content.startswith("```"):
            text_content = re.sub(r"^```\w*\n?", "", text_content)
            text_content = re.sub(r"\n?```$", "", text_content)
        
        corrections = json.loads(text_content)
        return _apply_corrections(segments, corrections)
        
    except Exception as e:
        print(f"[Analyzer] Claude API error: {e}. Using fallback analysis.")
        return _fallback_analysis(segments)


def _apply_corrections(segments: list, corrections: list) -> list:
    """Apply Claude's corrections to segments."""
    correction_map = {c["index"]: c for c in corrections}

    for i, seg in enumerate(segments):
        if i in correction_map:
            c = correction_map[i]
            if c.get("status") == "NG":
                seg["status"] = "NG"
                seg["reason"] = c.get("reason", "cut_signal")
            else:
                seg["corrected_text"] = c.get("corrected_text", seg["text"])
                seg["gap_after"] = c.get("gap_after", MIN_GAP_SAME_TOPIC)
                seg["corrections"] = c.get("corrections", [])
                if seg["corrections"]:
                    seg["status"] = "FIX"
                else:
                    seg["status"] = "OK"
        elif seg.get("type") == "SPEECH" and seg.get("status") != "NG":
            seg["status"] = "OK"
            seg["corrected_text"] = seg["text"]
            seg["gap_after"] = MIN_GAP_SAME_TOPIC
            seg["corrections"] = []

    return segments


def _fallback_analysis(segments: list) -> list:
    """Fallback when Claude API is not available."""
    for seg in segments:
        if seg["status"] == "OK":
            seg["corrected_text"] = seg["text"]
            seg["gap_after"] = MIN_GAP_SAME_TOPIC
            seg["corrections"] = []
    return segments


_SUBTITLE_PUNCT_RE = re.compile(r'[^\w\s]', re.UNICODE)
_WHITESPACE_RE = re.compile(r'\s+')


def _clean_subtitle_text(text: str) -> str:
    """자막 표시용으로 모든 문장부호를 제거한다.

    한글·영문·숫자·공백만 남기고 연속 공백을 1칸으로 정리한다. 출력
    단계에서만 적용하므로, 서브에이전트와 effective-start 로직이 쓰는
    세그먼트 원본 텍스트의 문장부호는 그대로 보존된다.
    """
    if not text:
        return text or ""
    cleaned = _SUBTITLE_PUNCT_RE.sub('', text)
    return _WHITESPACE_RE.sub(' ', cleaned).strip()


def generate_cut_list(segments: list, source_file: str) -> dict:
    """Generate the final cut list JSON."""
    ok_segments = []
    ng_segments = []
    silence_segments = []

    # ok_segments[i] 앞에(직전 OK 이후) NG가 있었는지 기록
    ok_ng_before = []
    ng_since_last_ok = False

    for seg in segments:
        entry = {
            "start": seg["start"],
            "end": seg["end"],
            "duration": seg["duration"],
            "status": seg["status"],
            "text": _clean_subtitle_text(
                seg.get("subtitle") or seg.get("corrected_text") or seg["text"]),
            "original_text": seg["text"],
            "words": seg.get("words", []),
            "suspect_word_indices": seg.get("suspect_word_indices", []),
            "reprocessed_word_indices": seg.get("reprocessed_word_indices", []),
        }

        if seg["status"] in ("OK", "FIX"):
            eff_start, eff_idx = compute_effective_start(seg)
            entry["effective_start"] = round(eff_start, 3)
            entry["effective_start_word_index"] = eff_idx
            entry["gap_after"] = seg.get("gap_after", MIN_GAP_SAME_TOPIC)
            entry["corrections"] = seg.get("corrections", [])
            # Apply head/tail padding (global defaults + per-segment extras).
            # Extras are user-tunable via the review UI and persist in the
            # segments JSON; neighbor clamping below still applies.
            head_extra = seg.get("head_extra", 0)
            tail_extra = seg.get("tail_extra", 0)
            entry["cut_start"] = round(max(0, eff_start - HEAD_PADDING - head_extra), 3)
            entry["cut_end"] = round(seg["end"] + TAIL_PADDING + tail_extra, 3)
            entry["head_extra"] = head_extra
            entry["tail_extra"] = tail_extra
            entry["cut_ranges"] = seg.get("cut_ranges", [])
            ok_segments.append(entry)
            ok_ng_before.append(ng_since_last_ok)
            ng_since_last_ok = False
        elif seg["status"] == "NG":
            entry["reason"] = seg.get("reason", "")
            # Preserve gap_after/corrections so a re-toggle to OK keeps state
            entry["gap_after"] = seg.get("gap_after", MIN_GAP_SAME_TOPIC)
            entry["corrections"] = seg.get("corrections", [])
            ng_segments.append(entry)
            ng_since_last_ok = True
        elif seg["status"] == "SILENCE":
            silence_segments.append(entry)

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

    def _seg_audible(s):
        d = s.get("duration", 0)
        for cr_s, cr_e in (s.get("cut_ranges") or []):
            d -= max(0.0, cr_e - cr_s)
        return max(0.0, d)

    total_ok = sum(_seg_audible(s) for s in ok_segments)
    total_gaps = sum(s.get("gap_after", 0.3) for s in ok_segments[:-1]) if len(ok_segments) > 1 else 0

    suspect_words_total = sum(
        len(seg.get("suspect_word_indices", []))
        for seg in segments
        if seg.get("type") == "SPEECH"
    )

    return {
        "source": source_file,
        "summary": {
            "total_segments": len(segments),
            "ok_segments": len(ok_segments),
            "ng_segments": len(ng_segments),
            "silence_segments": len(silence_segments),
            "original_duration": round(segments[-1]["end"], 1) if segments else 0,
            "estimated_duration": round(total_ok + total_gaps, 1),
            "text_corrections": sum(1 for s in ok_segments if s.get("corrections")),
            "suspect_words": suspect_words_total,
        },
        "segments": ok_segments,
        "ng_segments": ng_segments,
        "silence_segments": silence_segments,
    }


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


def _format_srt_time(seconds: float) -> str:
    """Format seconds to SRT timestamp: HH:MM:SS,mmm"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
