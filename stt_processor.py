"""STT Processor - Whisper wrapper with mlx-whisper fallback for Apple Silicon."""
import copy
import json
import subprocess
import sys
import os
import tempfile


def extract_audio(video_path: str, audio_path: str) -> str:
    """Extract audio from video file using FFmpeg."""
    cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
        audio_path
    ]
    subprocess.run(cmd, capture_output=True, check=True)
    return audio_path


def run_stt(audio_path: str, model_name: str = "base", language: str = "ko") -> dict:
    """
    Run Whisper STT with word-level timestamps.
    Tries mlx-whisper first (Apple Silicon), falls back to openai-whisper.
    """
    # Try mlx-whisper first (Mac Apple Silicon)
    try:
        import mlx_whisper
        print(f"[STT] Using mlx-whisper with model: {model_name}")
        
        mlx_model_map = {
            "base": "mlx-community/whisper-base-mlx",
            "small": "mlx-community/whisper-small-mlx",
            "medium": "mlx-community/whisper-medium-mlx",
            "large-v3": "mlx-community/whisper-large-v3-mlx",
            "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
        }
        repo = mlx_model_map.get(model_name, model_name)
        
        result = mlx_whisper.transcribe(
            audio_path,
            path_or_hf_repo=repo,
            word_timestamps=True,
            language=language,
        )
        return _normalize_result(result)
    except ImportError:
        pass

    # Fallback to openai-whisper
    try:
        import whisper
        print(f"[STT] Using openai-whisper with model: {model_name}")
        model = whisper.load_model(model_name)
        result = model.transcribe(
            audio_path,
            word_timestamps=True,
            language=language,
        )
        return _normalize_result(result)
    except ImportError:
        raise RuntimeError("No whisper implementation found. Install mlx-whisper or openai-whisper.")


def _normalize_result(result: dict) -> dict:
    """Normalize whisper output to a consistent format."""
    words = []
    for segment in result.get("segments", []):
        for w in segment.get("words", []):
            words.append({
                "word": w.get("word", "").strip(),
                "start": round(w.get("start", 0), 3),
                "end": round(w.get("end", 0), 3),
            })
    
    return {
        "text": result.get("text", ""),
        "language": result.get("language", "ko"),
        "words": words,
    }


def reprocess_suspect_words(
    result: dict,
    audio_path: str,
    model_name: str = "base",
    language: str = "ko",
    threshold: float = 1.5,
    max_iterations: int = 3,
) -> dict:
    """Re-run STT on words whose duration exceeds threshold.

    mlx-whisper sometimes absorbs a false start (e.g. "예... 예술가") into a
    single output word, leaving its duration anomalously long while the text
    looks clean. This function detects those words, extracts their audio
    slice, re-runs STT on just that clip, and splices the finer result back
    in — iterating until no outliers remain or max_iterations is reached.

    Returns a new result dict (original is not mutated).
    """
    words = copy.deepcopy(result["words"])
    n_before = len(words)

    for iteration in range(1, max_iterations + 1):
        suspects = [
            i for i, w in enumerate(words)
            if w["end"] - w["start"] >= threshold
        ]

        if not suspects:
            print(f"[Reprocess] iter {iteration}: no suspects, done.")
            break

        print(f"[Reprocess] iter {iteration}: {len(suspects)} suspect(s) found")
        replaced_count = 0

        for i in reversed(suspects):
            w = words[i]
            clip_start = w["start"]
            clip_end = w["end"]
            duration = clip_end - clip_start

            print(f"[Reprocess]   [{i}] \"{w['word']}\" {duration:.2f}s "
                  f"({clip_start}~{clip_end})")

            # Guard against degenerate timestamps
            if duration < 0.05:
                print(f"[Reprocess]     duration too short, skipping")
                continue

            tmp_file = tempfile.NamedTemporaryFile(
                delete=False, prefix="autocut_reprocess_", suffix=".wav"
            )
            tmp_path = tmp_file.name
            tmp_file.close()

            try:
                cmd = [
                    "ffmpeg", "-y",
                    "-i", audio_path,
                    "-ss", str(clip_start),
                    "-t", str(duration),
                    "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                    tmp_path,
                ]
                subprocess.run(cmd, capture_output=True, check=True)

                sub_result = run_stt(tmp_path, model_name=model_name, language=language)
                new_words = sub_result.get("words", [])
            except subprocess.CalledProcessError as e:
                print(f"[Reprocess]     ffmpeg failed, skipping: {e}")
                continue
            except Exception as e:
                print(f"[Reprocess]     STT failed, skipping: {e}")
                continue
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)

            if not new_words:
                print(f"[Reprocess]     no words returned, skipping")
                continue

            if len(new_words) == 1:
                new_dur = new_words[0]["end"] - new_words[0]["start"]
                if new_dur >= threshold:
                    print(f"[Reprocess]     still 1 word at {new_dur:.2f}s, "
                          f"no improvement, skipping")
                    continue

            # Apply clip offset and clamp to clip boundaries
            corrected = []
            for nw in new_words:
                corrected.append({
                    "word": nw["word"],
                    "start": round(
                        max(clip_start, min(nw["start"] + clip_start, clip_end)), 3
                    ),
                    "end": round(
                        max(clip_start, min(nw["end"] + clip_start, clip_end)), 3
                    ),
                    "reprocessed": True,
                })

            words = words[:i] + corrected + words[i + 1:]
            replaced_count += 1
            print(f"[Reprocess]     replaced with {len(corrected)} words: "
                  f"{[nw['word'] for nw in corrected]}")

        if replaced_count == 0:
            print(f"[Reprocess] iter {iteration}: 0 replacements, done.")
            break

        print(f"[Reprocess] iter {iteration}: {replaced_count} replaced")

    print(f"[Reprocess] Complete: {n_before} → {len(words)} words")
    return {
        "text": result["text"],
        "language": result["language"],
        "words": words,
    }


def refine_word_boundaries(
    result: dict,
    audio_path: str,
    min_sep_dur: float = 0.12,
    look_back: float = 0.05,
    look_fwd: float = 0.50,
    max_shift: float = 1.50,
    rel_thresh_db: float = 22.0,
    abs_floor_db: float = -55.0,
    safety_margin: float = 0.02,
) -> dict:
    """Re-align Whisper word-end timestamps to acoustic silences.

    Whisper frequently under-shoots word-end timestamps, especially before
    a following stop consonant (ㄷ/ㅌ/ㅂ/ㅍ/ㄱ/ㅋ) whose silent closure
    phase fools the model into ending the word early. The plosive release
    + vowel then get absorbed into the next word's range, and downstream
    cut_end padding clamping excises the real final syllable.

    Example of the classic case ("들었습니다" before "그래서"):
        [들었습니]·70ms closure·[다]·real silence·[그래서]
    Whisper: "들었습니다".end ≈ inside the closure, "다" burst absorbed
    into "그래서".start. Fix: extend "들었습니다".end to just past the real
    silence onset.

    Algorithm (per adjacent word pair):
      1. Build a search window around w_cur.end that extends forward into
         or past w_nxt.start by `look_fwd` seconds.
      2. Compute a 10 ms dBFS envelope and an adaptive silence threshold
         `max(local_max - rel_thresh_db, abs_floor_db)`.
      3. Find contiguous silence runs ≥ `min_sep_dur` long.
      4. Classify w_cur.end against those runs:
           CONTAINED  — boundary already inside a valid silence → SKIP
                        (Whisper was close enough; don't move it)
           AFTER      — a silence run starts AFTER boundary  → Whisper
                        under-shot; move w_cur.end to silence_start +
                        safety_margin (captures all speech tail)
           BEFORE     — silence run is entirely BEFORE boundary → Whisper
                        over-shot; move w_cur.end to silence_end - margin
      5. Apply `max_shift` cap and the cur_mid/nxt_mid clamps (never
         move past either word's midpoint).

    Update is **asymmetric**: only `w_cur["end"]` is modified. `w_nxt["start"]`
    is left untouched so that pre-existing word gaps (silence between
    sentences) are preserved — downstream `build_segments` still sees the
    natural gap and splits segments accordingly.
    """
    import math
    import struct

    words = result.get("words") or []
    if len(words) < 2:
        return result

    # Decode audio to PCM16 mono 16kHz once.
    try:
        proc = subprocess.run(
            ["ffmpeg", "-v", "quiet", "-y", "-i", audio_path,
             "-f", "s16le", "-acodec", "pcm_s16le",
             "-ar", "16000", "-ac", "1", "-"],
            capture_output=True, check=True,
        )
    except (subprocess.CalledProcessError, OSError) as e:
        print(f"[Refine] ffmpeg decode failed, skipping refinement: {e}",
              file=sys.stderr)
        return result

    raw = proc.stdout
    n_samples = len(raw) // 2
    if n_samples < 16:
        return result
    samples = struct.unpack(f"<{n_samples}h", raw)
    sr = 16000
    hop = 160  # 10 ms
    n_frames = n_samples // hop

    # Precompute RMS envelope in dBFS.
    rms_db = [0.0] * n_frames
    for k in range(n_frames):
        base = k * hop
        acc = 0
        for j in range(hop):
            v = samples[base + j]
            acc += v * v
        mean = acc / hop
        rms = math.sqrt(mean) / 32768.0
        rms_db[k] = 20.0 * math.log10(rms + 1e-9)

    def t_to_f(t: float) -> int:
        f = int(t * sr / hop)
        return max(0, min(n_frames - 1, f))

    def f_to_t(f: int) -> float:
        return f * hop / sr

    refined = [dict(w) for w in words]
    changed = 0
    total_shift = 0.0

    for i in range(len(refined) - 1):
        w_cur = refined[i]
        w_nxt = refined[i + 1]
        old_end = float(w_cur["end"])
        old_start = float(w_nxt["start"])

        t0 = max(0.0, old_end - look_back)
        t1 = min(f_to_t(n_frames - 1), old_start + look_fwd)
        if t1 <= t0 + 0.02:
            continue

        f0 = t_to_f(t0)
        f1 = t_to_f(t1)
        if f1 - f0 < 3:
            continue

        window = rms_db[f0:f1 + 1]
        max_db = max(window)
        silence_thresh = max(max_db - rel_thresh_db, abs_floor_db)

        # Find contiguous silence runs within the window (local frame indices).
        runs = []
        cs = -1
        for k, db in enumerate(window):
            if db <= silence_thresh:
                if cs < 0:
                    cs = k
            else:
                if cs >= 0:
                    runs.append((cs, k))
                    cs = -1
        if cs >= 0:
            runs.append((cs, len(window)))

        # Filter by minimum duration.
        min_frames = int(round(min_sep_dur * sr / hop))
        valid = [(s, e) for s, e in runs if (e - s) >= min_frames]
        if not valid:
            continue

        # Convert current boundary to a local window frame index.
        cur_boundary_f = t_to_f(old_end) - f0

        # Case classification against silence runs.
        case = None
        chosen = None
        for s, e in valid:
            if s <= cur_boundary_f < e:
                chosen = (s, e)
                case = "contained"
                break
        if chosen is None:
            after = [(s, e) for s, e in valid if s > cur_boundary_f]
            if after:
                chosen = after[0]
                case = "after"
            else:
                # Only runs entirely BEFORE the boundary — Whisper overshot.
                chosen = valid[-1]
                case = "before"

        if case == "contained":
            # Whisper's boundary is already inside a valid silence run.
            # Leave it alone — moving it only adds noise.
            continue
        elif case == "after":
            # Whisper under-shot: place boundary just past the onset of the
            # silence so w_cur captures all speech up to the real gap.
            new_boundary = f_to_t(f0 + chosen[0]) + safety_margin
        else:  # before
            # Whisper over-shot into w_nxt's speech. Pull boundary back to
            # just before the silence's trailing edge.
            new_boundary = f_to_t(f0 + chosen[1]) - safety_margin

        shift = new_boundary - old_end
        if abs(shift) < 0.02:
            continue
        if abs(shift) > max_shift:
            continue

        # Clamp boundary to within (cur_mid, nxt_mid) so we never take more
        # than half of either word.
        cur_mid = (float(w_cur["start"]) + old_end) / 2.0
        nxt_mid = (old_start + float(w_nxt["end"])) / 2.0
        if new_boundary <= cur_mid + 0.01 or new_boundary >= nxt_mid - 0.01:
            continue

        # Asymmetric update: only extend/shrink w_cur.end. Keep w_nxt.start
        # unchanged so that pre-existing word gaps (and downstream segment
        # splits driven by those gaps) are preserved.
        w_cur["end"] = round(new_boundary, 3)
        changed += 1
        total_shift += abs(shift)

    if changed:
        avg = total_shift / changed
        print(f"[Refine] Adjusted {changed}/{len(refined) - 1} word boundaries "
              f"(avg shift {avg * 1000:.0f} ms)")
    else:
        print(f"[Refine] No word boundaries needed adjustment.")

    return {
        "text": result.get("text", ""),
        "language": result.get("language", "ko"),
        "words": refined,
    }


def save_stt_result(result: dict, output_path: str):
    """Save STT result to JSON file."""
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[STT] Saved to {output_path} ({len(result['words'])} words)")
