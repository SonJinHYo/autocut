"""Review Server - Flask server for browser-based cut review UI."""
import copy
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from flask import Flask, render_template_string, jsonify, request, send_file

import segment_analyzer
import segment_ops
from video_editor import VIDEO_EXTS

app = Flask(__name__)

HISTORY_MAX = 50

# Global state.
# `flat_segments` is the source of truth for edits; `cut_list` is re-derived
# from it after every mutation. `history` is a stack of deepcopy snapshots
# of flat_segments taken just before each mutation, enabling undo.
STATE = {
    "cut_list": None,
    "flat_segments": None,
    "history": [],
    "source_path": None,
    "audio_path": None,
    "video_path": None,
    "proxy_status": {"ready": False, "progress": 0.0, "error": None},
    "output_dir": None,
    "segments_path": None,
    "confirmed": False,
}


def _push_history():
    """Snapshot flat_segments before a mutation. Call from any mutating API."""
    flat = STATE.get("flat_segments")
    if flat is None:
        return
    STATE["history"].append(copy.deepcopy(flat))
    if len(STATE["history"]) > HISTORY_MAX:
        STATE["history"] = STATE["history"][-HISTORY_MAX:]


def _persist_segments():
    """Write flat_segments back to the on-disk segments JSON if we know
    where it lives. Keeps in-UI edits (NG toggles, excises, padding extras)
    durable across server restarts and --resume cycles."""
    path = STATE.get("segments_path")
    flat = STATE.get("flat_segments")
    if path and flat is not None:
        try:
            segment_ops.save(flat, path)
        except OSError as e:
            print(f"[Server] warning: failed to persist segments: {e}")


def _rederive_cut_list() -> dict:
    """Regenerate cut_list from STATE['flat_segments'] and store it.
    Also persists flat_segments to disk so UI edits survive restarts."""
    flat = STATE.get("flat_segments")
    source_name = os.path.basename(STATE.get("source_path") or "")
    cut_list = segment_analyzer.generate_cut_list(flat or [], source_name)
    STATE["cut_list"] = cut_list
    _persist_segments()
    return cut_list


def _find_segment_by_start(start: float, tolerance: float = 0.005):
    """Locate a SPEECH segment in flat_segments by its start time.

    Returns (index, segment) or (None, None).
    """
    flat = STATE.get("flat_segments") or []
    for i, s in enumerate(flat):
        if s.get("type") != "SPEECH":
            continue
        if abs(s.get("start", -1) - start) < tolerance:
            return i, s
    return None, None

HTML_PATH = os.path.join(os.path.dirname(__file__), "static", "review.html")

MEDIA_MIMETYPES = {
    ".m4a": ("audio/mp4", "audio"),
    ".mp3": ("audio/mpeg", "audio"),
    ".wav": ("audio/wav", "audio"),
    ".aac": ("audio/aac", "audio"),
    ".ogg": ("audio/ogg", "audio"),
    ".mp4": ("video/mp4", "video"),
    ".m4v": ("video/mp4", "video"),
    ".mov": ("video/quicktime", "video"),
    ".mkv": ("video/x-matroska", "video"),
    ".webm": ("video/webm", "video"),
}


def _detect_media(path: str):
    ext = os.path.splitext(path)[1].lower()
    return MEDIA_MIMETYPES.get(ext, ("application/octet-stream", "audio"))


@app.route("/")
def index():
    with open(HTML_PATH, "r", encoding="utf-8") as f:
        html = f.read()
    return html


@app.route("/prototype")
def prototype():
    proto_path = os.path.join(os.path.dirname(__file__), "static", "prototype.html")
    with open(proto_path, "r", encoding="utf-8") as f:
        return f.read()


@app.route("/api/cut-list")
def get_cut_list():
    return jsonify(STATE["cut_list"])


@app.route("/api/audio")
def serve_audio():
    # Prefer the lightweight extracted audio (16kHz mono WAV) when the
    # source is a video. Falls back to source_path for pure-audio inputs.
    path = STATE.get("audio_path") or STATE["source_path"]
    mt, _ = _detect_media(path)
    # conditional=True enables HTTP Range requests
    return send_file(path, mimetype=mt, conditional=True)


@app.route("/api/media-info")
def media_info():
    mt, kind = _detect_media(STATE["source_path"])
    ext = os.path.splitext(STATE["source_path"])[1].lower()
    return jsonify({"kind": kind, "mimetype": mt, "ext": ext})


@app.route("/api/audio-segment")
def serve_audio_segment():
    """Serve a specific segment of the audio."""
    start = float(request.args.get("start", 0))
    end = float(request.args.get("end", 0))
    duration = end - start
    
    if duration <= 0:
        return "Invalid range", 400
    
    import tempfile, subprocess
    tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
    tmp.close()
    
    cmd = [
        "ffmpeg", "-y",
        "-i", STATE["source_path"],
        "-ss", str(start), "-t", str(duration),
        "-acodec", "libmp3lame", "-b:a", "128k",
        tmp.name,
    ]
    subprocess.run(cmd, capture_output=True)
    return send_file(tmp.name, mimetype="audio/mpeg")


@app.route("/api/update-segment", methods=["POST"])
def update_segment():
    """Update a segment's status, text, or corrections.

    Mutates STATE['flat_segments'] and re-derives cut_list. Returns the new
    cut_list so the client can refresh.
    """
    data = request.json or {}
    seg_start = data.get("start")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if seg_start is None:
        return jsonify({"error": "Missing 'start'"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]
    new_status = data.get("status")

    if new_status == "NG":
        segment_ops.mark_ng(flat, idx, reason=data.get("reason", "manual"))
    else:
        # Text and correction edits
        if "corrected_text" in data:
            seg["corrected_text"] = data["corrected_text"]
        if "corrections" in data:
            seg["corrections"] = data["corrections"]
            if data["corrections"]:
                seg["status"] = "FIX"
            elif seg.get("status") == "FIX":
                seg["status"] = "OK"
                seg.pop("corrected_text", None)
        if "text" in data:
            seg["text"] = data["text"]
        if new_status in ("OK", "FIX"):
            seg["status"] = new_status

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/preview-chunks", methods=["POST"])
def preview_chunks_api():
    """Render multiple [start, end] time chunks of the source media as a
    single mp3 via ffmpeg filter_complex, and stream it back. Used by the
    "잘린 결과 미리듣기" button to play an edit preview with byte-accurate
    cuts (no browser seek jitter, no keyframe rounding).
    """
    data = request.json or {}
    raw = data.get("chunks") or []
    source = STATE.get("source_path")
    if not source:
        return jsonify({"error": "No source loaded"}), 400

    chunks = []
    for c in raw:
        if not isinstance(c, (list, tuple)) or len(c) != 2:
            continue
        try:
            a, b = float(c[0]), float(c[1])
        except (TypeError, ValueError):
            continue
        if b > a + 0.005:
            chunks.append((a, b))
    if not chunks:
        return jsonify({"error": "Empty chunk list"}), 400

    import tempfile, subprocess
    tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
    tmp.close()

    filter_parts = []
    inputs = []
    for i, (a, b) in enumerate(chunks):
        filter_parts.append(
            f"[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]"
        )
        inputs.append(f"[a{i}]")

    if len(chunks) > 1:
        concat = "".join(inputs) + f"concat=n={len(chunks)}:v=0:a=1[outa]"
        full_filter = ";".join(filter_parts) + ";" + concat
        out_label = "[outa]"
    else:
        full_filter = filter_parts[0]
        out_label = "[a0]"

    cmd = [
        "ffmpeg", "-y",
        "-i", source,
        "-filter_complex", full_filter,
        "-map", out_label,
        "-acodec", "libmp3lame", "-b:a", "192k",
        tmp.name,
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0:
        return jsonify({
            "error": "ffmpeg failed",
            "stderr": result.stderr.decode("utf-8", "ignore")[-400:],
        }), 500

    return send_file(tmp.name, mimetype="audio/mpeg")


@app.route("/api/excise-time-range", methods=["POST"])
def excise_time_range_api():
    """Mark an arbitrary [t_start, t_end] time range of a segment as NG.

    Sub-word precision: word edges falling on the cut boundary are split.
    """
    data = request.json or {}
    seg_start = data.get("start")
    t_start = data.get("t_start")
    t_end = data.get("t_end")
    reason = data.get("reason", "manual")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if seg_start is None or t_start is None or t_end is None:
        return jsonify({"error": "Missing required fields"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]
    segment_ops.excise_time_range(flat, idx, float(t_start), float(t_end),
                                  reason=reason)

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/excise-global-range", methods=["POST"])
def excise_global_range_api():
    """Mark an arbitrary time range [t_start, t_end] as NG across every
    SPEECH segment it intersects. Used by the timeline's free-slice drag
    so the user can cut across segment boundaries in a single gesture.

    Skips SILENCE and already-NG segments. Processes intersected segments
    from highest index to lowest so per-segment splits don't shift the
    indices we've yet to touch. A single history snapshot covers the whole
    batch, so Undo reverses the full drag in one click.
    """
    data = request.json or {}
    t_start = data.get("t_start")
    t_end = data.get("t_end")
    reason = data.get("reason", "manual")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if t_start is None or t_end is None:
        return jsonify({"error": "Missing t_start/t_end"}), 400
    t_start = float(t_start)
    t_end = float(t_end)
    if t_end - t_start < 0.01:
        return jsonify({"error": "Range too short"}), 400

    flat = STATE["flat_segments"]
    targets = []
    for i, s in enumerate(flat):
        if s.get("type") != "SPEECH":
            continue
        if s.get("status") == "NG":
            continue
        s_start = s.get("start", 0.0)
        s_end = s.get("end", 0.0)
        if s_end <= t_start or s_start >= t_end:
            continue
        cs = max(s_start, t_start)
        ce = min(s_end, t_end)
        if ce - cs < 0.01:
            continue
        targets.append((i, cs, ce))

    if not targets:
        return jsonify({"ok": False, "error": "No speech in range"}), 400

    _push_history()
    targets.sort(key=lambda t: -t[0])
    for idx, cs, ce in targets:
        try:
            segment_ops.excise_time_range(flat, idx, cs, ce, reason=reason)
        except (IndexError, ValueError) as e:
            print(f"[excise-global] skipped idx={idx}: {e}")

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list,
                    "affected": len(targets)})


@app.route("/api/excise-word-range", methods=["POST"])
def excise_word_range_api():
    """Mark a word range [word_start, word_end) of a segment as NG.

    Internally splits the segment so the cut is encoded as one or more NG
    sub-segments. Re-derives cut_list and returns it.
    """
    data = request.json or {}
    seg_start = data.get("start")
    word_start = data.get("word_start")
    word_end = data.get("word_end")
    reason = data.get("reason", "manual")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if seg_start is None or word_start is None or word_end is None:
        return jsonify({"error": "Missing required fields"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]
    segment_ops.excise_word_range(flat, idx, int(word_start), int(word_end),
                                  reason=reason)

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/merge", methods=["POST"])
def merge_api():
    """Merge the SPEECH segment starting at `start` with the next SPEECH.

    Payload: { "start": <float seconds of head segment> }
    SILENCE segments between the head and the next SPEECH are dropped;
    a NG segment between them (or as head/tail) blocks the merge.
    """
    data = request.json or {}
    seg_start = data.get("start")

    if STATE.get("flat_segments") is None:
        return jsonify({"ok": False, "error": "No segments loaded"}), 400
    if seg_start is None:
        return jsonify({"ok": False, "error": "Missing 'start'"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"ok": False, "error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]
    try:
        ok = segment_ops.merge_adjacent_segments(flat, idx)
    except Exception:
        # merge_adjacent_segments mutates only at the very end; any exception
        # here happens before mutation, so the snapshot is a duplicate of the
        # current state. Pop to avoid a phantom undo entry, then propagate.
        if STATE["history"]:
            STATE["history"].pop()
        raise
    if not ok:
        # Rejection path: helper returned without mutating.
        if STATE["history"]:
            STATE["history"].pop()
        return jsonify({"ok": False, "error": "Merge rejected"}), 400

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/split-segment", methods=["POST"])
def split_segment_api():
    """재생바 시각 t에서 SPEECH 세그먼트를 분할한다.

    Payload: { "start": <float head seg start>, "t": <float playhead sec> }
    양쪽 절반은 부모 자막 전체를 subtitle 필드로 갖는다.
    """
    data = request.json or {}
    seg_start = data.get("start")
    t = data.get("t")

    if STATE.get("flat_segments") is None:
        return jsonify({"ok": False, "error": "No segments loaded"}), 400
    if seg_start is None or t is None:
        return jsonify({"ok": False, "error": "Missing start/t"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"ok": False, "error": "Segment not found"}), 404

    _push_history()
    ok = segment_ops.split_segment_at_playhead(
        STATE["flat_segments"], idx, float(t))
    if not ok:
        # 변이 없음 → 유령 undo 항목 방지
        if STATE["history"]:
            STATE["history"].pop()
        return jsonify({"ok": False, "error": "Split rejected"}), 400

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/adjust-padding", methods=["POST"])
def adjust_padding_api():
    """Adjust or reset per-segment head/tail padding extras.

    action='adjust': requires side ('head'|'tail') and delta (seconds).
                     Clamped to >= 0 (can't go below global default).
    action='reset':  clears both head_extra and tail_extra.
    """
    data = request.json or {}
    seg_start = data.get("start")
    action = data.get("action")

    if STATE.get("flat_segments") is None:
        return jsonify({"error": "No segments loaded"}), 400
    if seg_start is None or action not in ("adjust", "reset"):
        return jsonify({"error": "Missing or invalid fields"}), 400

    idx, seg = _find_segment_by_start(float(seg_start))
    if seg is None:
        return jsonify({"error": "Segment not found"}), 404

    _push_history()
    flat = STATE["flat_segments"]

    if action == "adjust":
        side = data.get("side")
        delta = data.get("delta")
        if side not in ("head", "tail") or delta is None:
            return jsonify({"error": "adjust requires side and delta"}), 400
        ok = segment_ops.adjust_padding(flat, idx, side, float(delta))
    else:
        ok = segment_ops.reset_padding(flat, idx)

    if not ok:
        return jsonify({"error": "Padding adjustment rejected"}), 400

    new_cut_list = _rederive_cut_list()
    return jsonify({"ok": True, "cut_list": new_cut_list})


@app.route("/api/undo", methods=["POST"])
def undo():
    """Pop the last snapshot from history and restore flat_segments."""
    if not STATE.get("history"):
        return jsonify({"ok": False, "error": "Nothing to undo"}), 400
    STATE["flat_segments"] = STATE["history"].pop()
    new_cut_list = _rederive_cut_list()
    return jsonify({
        "ok": True,
        "cut_list": new_cut_list,
        "history_depth": len(STATE["history"]),
    })


@app.route("/api/history-status")
def history_status():
    return jsonify({"depth": len(STATE.get("history") or [])})


@app.route("/api/confirm", methods=["POST"])
def confirm():
    """User confirmed the cut list. Save and signal to generate."""
    # Re-derive once more to make sure cut_list reflects the latest flat_segments
    if STATE.get("flat_segments") is not None:
        _rederive_cut_list()

    out_path = os.path.join(STATE["output_dir"], "final_cuts.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(STATE["cut_list"], f, ensure_ascii=False, indent=2)

    STATE["confirmed"] = True
    print(f"\n[Server] Cut list confirmed. Saved to {out_path}")

    return jsonify({"ok": True, "path": out_path})


@app.route("/api/status")
def status():
    return jsonify({"confirmed": STATE["confirmed"]})


@app.route("/api/video")
def serve_video():
    """Serve the H.264 preview proxy (generated in background). Range-enabled."""
    vp = STATE.get("video_path")
    if not vp or not os.path.exists(vp):
        return "Proxy not ready", 404
    return send_file(vp, mimetype="video/mp4", conditional=True)


@app.route("/api/video-status")
def video_status_api():
    return jsonify(STATE.get("proxy_status") or {"ready": False, "progress": 0.0})


def _probe_duration(path: str) -> float:
    """Return source duration in seconds via ffprobe. 0 on failure."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, check=True,
        )
        return float(out.stdout.strip() or 0)
    except (subprocess.CalledProcessError, ValueError, OSError):
        return 0.0


_PROGRESS_RE = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")


def _run_ffmpeg_with_progress(cmd: list, total_duration: float) -> int:
    """Run ffmpeg, parse stderr 'time=' lines, update STATE['proxy_status'].
    Returns ffmpeg's exit code."""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, bufsize=1,
    )
    status_obj = STATE["proxy_status"]
    assert proc.stderr is not None
    for line in proc.stderr:
        m = _PROGRESS_RE.search(line)
        if m and total_duration > 0:
            h, mm, s = m.groups()
            done = int(h) * 3600 + int(mm) * 60 + float(s)
            status_obj["progress"] = min(1.0, done / total_duration)
    return proc.wait()


def _ensure_proxy(source_path: str, output_dir: str):
    """Generate (or reuse) an H.264 720p preview proxy next to output_dir.
    Updates STATE['video_path'] and STATE['proxy_status'] in-place. Designed
    to run on a background thread — all errors are captured into the status
    object, not raised."""
    status_obj = STATE["proxy_status"]
    try:
        basename = os.path.splitext(os.path.basename(source_path))[0]
        proxy_path = os.path.join(output_dir, f"{basename}_proxy.mp4")

        if (os.path.exists(proxy_path)
                and os.path.getmtime(proxy_path) >= os.path.getmtime(source_path)):
            STATE["video_path"] = proxy_path
            status_obj["progress"] = 1.0
            status_obj["ready"] = True
            print(f"[Proxy] Reusing cached proxy: {proxy_path}")
            return

        print(f"[Proxy] Generating preview proxy: {proxy_path}")
        total = _probe_duration(source_path)

        # Try VideoToolbox first (Apple Silicon — ~10-15s for 1.3GB 4K HEVC).
        # DJI and other camera MP4s embed a secondary mjpeg thumbnail/attached
        # image stream. `-map 0:v:0` explicitly selects the FIRST video stream
        # (the real HEVC footage), otherwise ffmpeg can pick the thumbnail and
        # produce a 1-2 second proxy.
        vt_cmd = [
            "ffmpeg", "-y",
            "-hwaccel", "videotoolbox",
            "-i", source_path,
            "-map", "0:v:0",
            "-vf", "scale=-2:720",
            "-c:v", "h264_videotoolbox",
            "-b:v", "2M",
            "-an",
            "-movflags", "+faststart",
            proxy_path,
        ]
        rc = _run_ffmpeg_with_progress(vt_cmd, total)
        if rc != 0:
            print("[Proxy] VideoToolbox failed, falling back to libx264")
            status_obj["progress"] = 0.0
            x264_cmd = [
                "ffmpeg", "-y",
                "-i", source_path,
                "-map", "0:v:0",
                "-vf", "scale=-2:720",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "28",
                "-an",
                "-movflags", "+faststart",
                proxy_path,
            ]
            rc = _run_ffmpeg_with_progress(x264_cmd, total)

        if rc != 0:
            status_obj["error"] = "ffmpeg failed (both videotoolbox and libx264)"
            print(f"[Proxy] ERROR: {status_obj['error']}")
            return

        STATE["video_path"] = proxy_path
        status_obj["progress"] = 1.0
        status_obj["ready"] = True
        print(f"[Proxy] Ready: {proxy_path}")
    except Exception as e:
        status_obj["error"] = str(e)
        print(f"[Proxy] ERROR: {e}")


def _kick_off_proxy_if_video():
    """If source is a video, start proxy generation on a background thread."""
    src = STATE.get("source_path")
    out_dir = STATE.get("output_dir")
    if not src or not out_dir:
        return
    ext = os.path.splitext(src)[1].lower()
    if ext not in VIDEO_EXTS:
        return
    # Reset status in case of re-run
    STATE["proxy_status"] = {"ready": False, "progress": 0.0, "error": None}
    STATE["video_path"] = None
    threading.Thread(
        target=_ensure_proxy, args=(src, out_dir), daemon=True,
    ).start()


def run_server(cut_list: dict, source_path: str, output_dir: str, port: int = 8080):
    """Start the review server and open browser."""
    STATE["cut_list"] = cut_list
    STATE["source_path"] = os.path.abspath(source_path)
    STATE["output_dir"] = output_dir
    STATE["confirmed"] = False

    _kick_off_proxy_if_video()

    url = f"http://localhost:{port}"
    print(f"\n{'='*50}")
    print(f"  Review UI: {url}")
    print(f"  Waiting for confirmation...")
    print(f"{'='*50}\n")
    
    # Open browser after short delay
    def open_browser():
        import time
        time.sleep(1)
        webbrowser.open(url)
    
    threading.Thread(target=open_browser, daemon=True).start()
    
    # Run server
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


def wait_for_confirmation(port: int = 8080, poll_interval: float = 1.0) -> dict:
    """
    Run server and block until user confirms.
    Returns the confirmed cut list.
    """
    import time

    _kick_off_proxy_if_video()

    server_thread = threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False),
        daemon=True,
    )
    server_thread.start()
    
    url = f"http://localhost:{port}"
    print(f"\n{'='*50}")
    print(f"  Review UI: {url}")
    print(f"  Press Ctrl+C to skip review")
    print(f"{'='*50}\n")
    
    # Open browser
    def open_browser():
        time.sleep(1)
        webbrowser.open(url)
    threading.Thread(target=open_browser, daemon=True).start()
    
    # Wait for confirmation
    try:
        while not STATE["confirmed"]:
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        print("\n[Server] Review skipped by user.")
    
    return STATE["cut_list"]
