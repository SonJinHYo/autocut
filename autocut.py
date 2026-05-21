#!/usr/bin/env python3
"""
AutoCut - Automated video editing pipeline.

Usage:
  python autocut.py <input_file> [options]

Options:
  --model MODEL       Whisper model (default: large-v3-turbo)
  --language LANG     Language code (default: ko)
  --keywords KW       Comma-separated cut keywords (default: 컷,삭제,리셋)
  --port PORT         Review UI port (default: 8080)
  --skip-review       Skip browser review, generate directly
  --output-dir DIR    Output directory (default: same as input)
  --resume            Resume after /autocut-analyze skill (skip steps 1-4)
  --use-api           Use Claude API directly instead of Claude Code skill
"""
import argparse
import json
import os
import sys
import time


def main():
    parser = argparse.ArgumentParser(description="AutoCut - Automated video editing pipeline")
    parser.add_argument("input", help="Input audio/video file path")
    parser.add_argument("--model", default="large-v3-turbo", help="Whisper model name")
    parser.add_argument("--language", default="ko", help="Language code")
    parser.add_argument("--keywords", default="컷,삭제,리셋", help="Cut signal keywords")
    parser.add_argument("--port", type=int, default=8080, help="Review UI port")
    parser.add_argument("--skip-review", action="store_true", help="Skip browser review")
    parser.add_argument("--output-dir", default=None, help="Output directory")
    parser.add_argument("--stt-json", default=None, help="Pre-existing STT result JSON (skip STT step)")
    parser.add_argument("--resume", action="store_true", help="Resume after /autocut-analyze skill")
    parser.add_argument("--use-api", action="store_true", help="Use Claude API instead of Claude Code skill")
    parser.add_argument("--no-agent", action="store_true",
                        help="Skip sub-agents; run end-to-end with code-only splitting")
    args = parser.parse_args()

    input_path = os.path.abspath(args.input)
    if not os.path.exists(input_path):
        print(f"Error: File not found: {input_path}")
        sys.exit(1)

    # Setup output directory
    output_dir = args.output_dir or os.path.dirname(input_path)
    os.makedirs(output_dir, exist_ok=True)

    from video_editor import VIDEO_EXTS

    basename = os.path.splitext(os.path.basename(input_path))[0]
    ext_in = os.path.splitext(input_path)[1].lower()
    out_ext = ".mp4" if ext_in in VIDEO_EXTS else ".m4a"
    stt_path = os.path.join(output_dir, f"{basename}_stt.json")
    segments_path = os.path.join(output_dir, f"{basename}_segments.json")
    cutlist_path = os.path.join(output_dir, f"{basename}_cuts.json")
    srt_path = os.path.join(output_dir, f"{basename}.srt")
    output_path = os.path.join(output_dir, f"{basename}_edited{out_ext}")

    import segment_analyzer

    # ===== Resume mode: skip steps 1-4 =====
    if args.resume:
        if not os.path.exists(segments_path):
            print(f"Error: Segments file not found: {segments_path}")
            print(f"   Run autocut.py without --resume first.")
            sys.exit(1)

        print(f"[Resume] Loading corrected segments from {segments_path}")
        segments = segment_analyzer.load_segments(segments_path)

        fix_count = sum(1 for s in segments if s.get("status") == "FIX")
        ok_count = sum(1 for s in segments if s.get("status") in ("OK", "FIX"))
        print(f"   {ok_count} OK segments, {fix_count} text corrections")

        # Re-flag duration outliers (may not exist in segments saved before this feature)
        suspect_total = segment_analyzer.mark_duration_outliers(segments)
        if suspect_total:
            print(f"   {suspect_total} suspect words flagged "
                  f"(>= {segment_analyzer.WORD_DURATION_SUSPECT_THRESHOLD:.1f}s)")
    else:
        # Update keywords
        segment_analyzer.CUT_KEYWORDS = [k.strip() for k in args.keywords.split(",")]
        print(f"[AutoCut] Cut keywords: {segment_analyzer.CUT_KEYWORDS}")

        # ===== Step 1: STT =====
        if args.stt_json and os.path.exists(args.stt_json):
            print(f"\n[Step 1/4] Loading pre-existing STT: {args.stt_json}")
            with open(args.stt_json, "r", encoding="utf-8") as f:
                stt_result = json.load(f)
        else:
            print(f"\n[Step 1/4] Running STT on {input_path}...")
            from stt_processor import (
                extract_audio, run_stt, save_stt_result,
                reprocess_suspect_words, refine_word_boundaries,
            )

            if ext_in in VIDEO_EXTS:
                audio_path = os.path.join(output_dir, f"{basename}_audio.wav")
                extract_audio(input_path, audio_path)
            else:
                audio_path = input_path

            stt_result = run_stt(audio_path, model_name=args.model, language=args.language)

            # ── Step 1.5: Reprocess duration-outlier words ──────────────
            print(f"\n[Step 1.5] Reprocessing duration-outlier words (>= 1.5s)...")
            stt_result = reprocess_suspect_words(
                stt_result, audio_path,
                model_name=args.model, language=args.language,
            )
            # ────────────────────────────────────────────────────────────

            # ── Step 1.6: Acoustic word-boundary refinement ─────────────
            # Whisper undershoots word ends before stop-consonant onsets
            # (ㄷ/ㅌ/ㅂ/ㅍ/ㄱ/ㅋ), causing the burst+vowel of syllables like
            # "다" in "들었습니다" to get absorbed into the next word. This
            # pass snaps each boundary to the nearest acoustic silence.
            print(f"\n[Step 1.6] Refining word boundaries via acoustic silences...")
            stt_result = refine_word_boundaries(stt_result, audio_path)
            # ────────────────────────────────────────────────────────────

            save_stt_result(stt_result, stt_path)

        print(f"   {len(stt_result['words'])} words extracted")

        # ===== Step 2: Build segments (silence → sentence → subtitle-length) =====
        print(f"\n[Step 2/3] Building segments...")
        segments = segment_analyzer.build_segments(stt_result["words"])
        segments = segment_analyzer.split_by_sentences(segments)
        segments = segment_analyzer.split_for_subtitles(segments)
        segments = segment_analyzer.assign_default_status(segments)

        speech_count = sum(1 for s in segments if s["type"] == "SPEECH")
        silence_count = sum(1 for s in segments if s["type"] == "SILENCE")
        print(f"   {len(segments)} segments "
              f"({speech_count} speech, {silence_count} silence)")

        import re as _re
        def _chars(t):
            return len(_re.sub(r'[^\w가-힣]', '', t))
        char_stats = sorted(_chars(s["text"]) for s in segments if s["type"] == "SPEECH")
        if char_stats:
            median = char_stats[len(char_stats) // 2]
            longest = char_stats[-1]
            shortest = char_stats[0]
            over_max = sum(1 for c in char_stats if c > segment_analyzer.SUBTITLE_MAX_CHARS)
            print(f"   chars: min={shortest}, median={median}, max={longest}, "
                  f"over-max={over_max}")

        # Flag word-duration outliers (hidden-retake suspects)
        suspect_total = segment_analyzer.mark_duration_outliers(segments)
        if suspect_total:
            print(f"   {suspect_total} suspect words flagged "
                  f"(>= {segment_analyzer.WORD_DURATION_SUSPECT_THRESHOLD:.1f}s — possible hidden retakes)")

        print(f"   (semantic processing — typo/retake/subtitle-split — done by sub-agents)")

        # ===== Step 3: Analysis (agent, API, or code-only) =====
        if args.use_api:
            print(f"\n[Step 3/3] Analyzing with Claude API (NG detection + text correction + gaps)...")
            segments = segment_analyzer.analyze_with_claude(segments)

            ng_count = sum(1 for s in segments if s.get("status") == "NG")
            fix_count = sum(1 for s in segments if s.get("status") == "FIX")
            ok_count = sum(1 for s in segments if s.get("status") in ("OK", "FIX"))
            print(f"   OK: {ok_count}, NG: {ng_count}, FIX: {fix_count}")
        elif args.no_agent:
            print(f"\n[Step 3/3] No-agent mode: code-only splitting, default OK status.")
            ok_count = sum(1 for s in segments if s.get("status") == "OK")
            print(f"   OK: {ok_count}, no retake detection (user reviews in browser)")
        else:
            # Save segments for Claude Code skill processing
            segment_analyzer.save_segments(segments, segments_path)
            print(f"\n[Step 3/3] Segments saved for Claude Code skill.")
            print(f"   File: {segments_path}")
            sys.exit(0)

    # ===== Generate outputs =====
    print(f"\n[Output] Generating cut list and subtitles...")
    cut_list = segment_analyzer.generate_cut_list(segments, os.path.basename(input_path))

    with open(cutlist_path, "w", encoding="utf-8") as f:
        json.dump(cut_list, f, ensure_ascii=False, indent=2)
    print(f"   Cut list: {cutlist_path}")

    segment_analyzer.generate_srt(cut_list, srt_path)

    # Print summary
    s = cut_list["summary"]
    print(f"\n{'='*50}")
    print(f"  Summary")
    print(f"  Original:  {s['original_duration']:.1f}s")
    print(f"  Estimated: {s['estimated_duration']:.1f}s")
    print(f"  Removed:   {s['ng_segments']} NG segments")
    print(f"  Corrected: {s['text_corrections']} text fixes")
    print(f"{'='*50}")

    # ===== Browser review =====
    if not args.skip_review:
        print(f"\n[Review] Starting browser review UI...")
        from review_server import STATE, wait_for_confirmation

        if ext_in in VIDEO_EXTS:
            audio_for_review = os.path.join(output_dir, f"{basename}_audio.wav")
            if not os.path.exists(audio_for_review):
                from stt_processor import extract_audio
                print(f"   Extracting audio for review UI: {audio_for_review}")
                extract_audio(input_path, audio_for_review)
        else:
            audio_for_review = input_path

        STATE["cut_list"] = cut_list
        STATE["flat_segments"] = segments
        STATE["source_path"] = input_path
        STATE["audio_path"] = audio_for_review
        STATE["output_dir"] = output_dir
        STATE["segments_path"] = segments_path

        cut_list = wait_for_confirmation(port=args.port)

        final_cuts_path = os.path.join(output_dir, "final_cuts.json")
        if os.path.exists(final_cuts_path):
            with open(final_cuts_path, "r", encoding="utf-8") as f:
                cut_list = json.load(f)

    # ===== Generate final output =====
    print(f"\n[Output] Generating edited file...")
    from video_editor import generate_edited_video_direct

    try:
        generate_edited_video_direct(cut_list, input_path, output_path)
        print(f"   Output: {output_path}")
    except Exception as e:
        print(f"   Error generating output: {e}")
        print(f"   You can manually process using: {cutlist_path}")

    segment_analyzer.generate_srt(cut_list, srt_path)
    print(f"   Subtitles: {srt_path}")

    print(f"\n[AutoCut] Done!")


if __name__ == "__main__":
    main()
