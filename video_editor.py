"""Video Editor - FFmpeg operations for final output generation."""
import json
import os
import subprocess
import tempfile

import segment_ops


VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def _is_video(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in VIDEO_EXTS


def _expand_segment_chunks(seg: dict):
    """Expand a cut_list segment into one or more (start, end) sub-chunks
    by removing the segment's `cut_ranges` from [cut_start, cut_end].

    Returns a list of (start, end) tuples ready for ffmpeg atrim/trim.
    """
    cs = seg["cut_start"]
    ce = seg["cut_end"]
    cuts = seg.get("cut_ranges") or []
    return segment_ops.expand_cut_range_chunks(cs, ce, cuts)


def generate_edited_video(cut_list: dict, source_path: str, output_path: str):
    """Generate the final edited video from cut list."""
    segments = cut_list["segments"]
    if not segments:
        print("[Editor] No segments to process.")
        return
    
    # Create temp directory for segment files
    tmpdir = tempfile.mkdtemp(prefix="autocut_")
    concat_list_path = os.path.join(tmpdir, "concat.txt")
    
    try:
        segment_files = []
        
        for i, seg in enumerate(segments):
            seg_path = os.path.join(tmpdir, f"seg_{i:04d}.m4a")
            
            # Extract segment with head/tail padding
            start = seg["cut_start"]
            duration = seg["cut_end"] - seg["cut_start"]
            
            cmd = [
                "ffmpeg", "-y",
                "-i", source_path,
                "-ss", str(start),
                "-t", str(duration),
                "-acodec", "copy",
                seg_path,
            ]
            subprocess.run(cmd, capture_output=True, check=True)
            segment_files.append(seg_path)
            
            # Generate silence gap after this segment (except last)
            if i < len(segments) - 1:
                gap = seg.get("gap_after", 0.3)
                if gap > 0:
                    silence_path = os.path.join(tmpdir, f"gap_{i:04d}.m4a")
                    cmd = [
                        "ffmpeg", "-y",
                        "-f", "lavfi",
                        "-i", f"anullsrc=r=44100:cl=mono",
                        "-t", str(gap),
                        "-acodec", "aac",
                        "-b:a", "128k",
                        silence_path,
                    ]
                    subprocess.run(cmd, capture_output=True, check=True)
                    segment_files.append(silence_path)
        
        # Write concat list
        with open(concat_list_path, "w") as f:
            for seg_file in segment_files:
                f.write(f"file '{seg_file}'\n")
        
        # Concat all segments with audio crossfade
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", concat_list_path,
            "-acodec", "aac", "-b:a", "192k",
            output_path,
        ]
        subprocess.run(cmd, capture_output=True, check=True)
        
        # Get output duration
        probe = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", output_path],
            capture_output=True, text=True
        )
        duration = float(json.loads(probe.stdout)["format"]["duration"])
        print(f"[Editor] Output: {output_path} ({duration:.1f}s)")
        
    finally:
        # Cleanup temp files
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def generate_edited_video_direct(cut_list: dict, source_path: str, output_path: str):
    """Dispatch to video or audio-only filter_complex pipeline based on source."""
    if _is_video(source_path):
        _generate_video_direct(cut_list, source_path, output_path)
    else:
        _generate_audio_only_direct(cut_list, source_path, output_path)


def _generate_audio_only_direct(cut_list: dict, source_path: str, output_path: str):
    raw_segments = [s for s in cut_list["segments"] if s["cut_end"] > s["cut_start"]]
    if not raw_segments:
        return

    # Expand each segment by its cut_ranges, producing one or more sub-chunks.
    chunks = []
    for seg in raw_segments:
        for start, end in _expand_segment_chunks(seg):
            if end - start > 0.005:
                chunks.append((start, end))
    if not chunks:
        return

    filter_parts = []
    inputs = []
    for i, (start, end) in enumerate(chunks):
        filter_parts.append(f"[0:a]atrim={start}:{end},asetpts=PTS-STARTPTS[a{i}]")
        inputs.append(f"[a{i}]")

    concat_filter = "".join(inputs) + f"concat=n={len(chunks)}:v=0:a=1[outa]"
    full_filter = ";".join(filter_parts) + ";" + concat_filter

    cmd = [
        "ffmpeg", "-y",
        "-i", source_path,
        "-filter_complex", full_filter,
        "-map", "[outa]",
        "-acodec", "aac", "-b:a", "192k",
        output_path,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[Editor] FFmpeg error: {result.stderr[-2000:]}")
        raise RuntimeError("FFmpeg failed")

    print(f"[Editor] Output: {output_path}")


def _generate_video_direct(cut_list: dict, source_path: str, output_path: str):
    raw_segments = [s for s in cut_list["segments"] if s["cut_end"] > s["cut_start"]]
    if not raw_segments:
        return

    chunks = []
    for seg in raw_segments:
        for start, end in _expand_segment_chunks(seg):
            if end - start > 0.005:
                chunks.append((start, end))
    if not chunks:
        return

    filter_parts = []
    inputs = []  # interleaved [v0][a0][v1][a1]... for concat
    for i, (start, end) in enumerate(chunks):
        filter_parts.append(f"[0:v]trim={start}:{end},setpts=PTS-STARTPTS[v{i}]")
        filter_parts.append(f"[0:a]atrim={start}:{end},asetpts=PTS-STARTPTS[a{i}]")
        inputs.append(f"[v{i}][a{i}]")

    concat_filter = "".join(inputs) + f"concat=n={len(chunks)}:v=1:a=1[outv][outa]"
    full_filter = ";".join(filter_parts) + ";" + concat_filter

    cmd = [
        "ffmpeg", "-y",
        "-i", source_path,
        "-filter_complex", full_filter,
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-vsync", "cfr",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        output_path,
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"[Editor] FFmpeg error: {result.stderr[-2000:]}")
        raise RuntimeError("FFmpeg failed")

    print(f"[Editor] Output: {output_path}")
