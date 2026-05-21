"""Segment editing helpers for the agent-driven pipeline.

Sub-agents (Typo Fixer, Retake Remover, Subtitle Splitter) use these
helpers to make structural edits to the segments JSON without hand-writing
data manipulation logic.

Usage from a sub-agent via Bash:
    import segment_ops
    segs = segment_ops.load('path/to/segments.json')
    segment_ops.apply_typo_fix(segs, idx=3, original='컷', fixed='것')
    segment_ops.mark_ng(segs, idx=12, reason='retake')
    segment_ops.split_segment_at_word(segs, idx=30, split_at_word=10,
                                      head_status='OK', tail_status='NG',
                                      tail_reason='retake')
    segment_ops.save(segs, 'path/to/segments.json')

Index invariant: split_segment_at_word() inserts a new segment after idx,
shifting subsequent indices by +1. When performing multiple splits in
one pass, process them in DESCENDING index order to keep earlier indices
stable.
"""
import json
import sys
from typing import Optional


DEFAULT_GAP_AFTER = 0.3


def load(path: str) -> list:
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def save(segments: list, path: str) -> None:
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(segments, f, ensure_ascii=False, indent=2)


def _make_from_words(words: list, status: str = 'OK',
                     parent: Optional[dict] = None,
                     side: str = 'head') -> dict:
    text = ' '.join(w['word'] for w in words)
    seg = {
        'type': 'SPEECH',
        'start': round(words[0]['start'], 3),
        'end': round(words[-1]['end'], 3),
        'duration': round(words[-1]['end'] - words[0]['start'], 3),
        'text': text,
        'words': words,
        'status': status,
    }
    if parent is not None and status != 'NG':
        # head defaults to a same-topic gap; tail inherits parent's gap_after
        if side == 'tail':
            seg['gap_after'] = parent.get('gap_after', DEFAULT_GAP_AFTER)
        else:
            seg['gap_after'] = DEFAULT_GAP_AFTER
    return seg


def _redistribute_corrections(head_text: str, tail_text: str,
                              parent_corrections: list):
    """Distribute parent's typo corrections between head and tail.

    Returns (head_corrs, tail_corrs, head_corrected, tail_corrected).
    Cross-cutting corrections (original found on both sides) are dropped
    with a stderr warning — caller should pick a different split point.
    """
    head_corrs = []
    tail_corrs = []
    head_corrected = head_text
    tail_corrected = tail_text

    for c in parent_corrections or []:
        original = c.get('original', '')
        fixed = c.get('fixed', '')
        if not original:
            continue
        in_head = original in head_text
        in_tail = original in tail_text
        if in_head and in_tail:
            print(
                f"[segment_ops] warning: correction '{original}'->'{fixed}' "
                f"appears in both head and tail of split; dropped",
                file=sys.stderr,
            )
            continue
        if in_head:
            head_corrs.append({'original': original, 'fixed': fixed})
            head_corrected = head_corrected.replace(original, fixed, 1)
        elif in_tail:
            tail_corrs.append({'original': original, 'fixed': fixed})
            tail_corrected = tail_corrected.replace(original, fixed, 1)
        # neither side: correction is lost (parent text drifted)

    return head_corrs, tail_corrs, head_corrected, tail_corrected


def mark_ng(segments: list, idx: int, reason: str = 'retake') -> bool:
    """Mark a SPEECH segment as NG.

    Reasons: 'retake' | 'stutter' | 'junk' | 'false_start'
    Returns True if applied.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    seg['status'] = 'NG'
    seg['reason'] = reason
    # Strip OK-specific fields
    for k in ('corrected_text', 'corrections', 'gap_after'):
        seg.pop(k, None)
    return True


def apply_typo_fix(segments: list, idx: int, original: str, fixed: str) -> bool:
    """Apply a STT typo correction.

    Updates `corrected_text`, appends to `corrections`, sets status='FIX'.
    `original` must appear in the segment's current text or corrected_text.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    if seg.get('status') == 'NG':
        return False

    current = seg.get('corrected_text') or seg.get('text', '')
    if original not in current:
        return False

    seg['corrected_text'] = current.replace(original, fixed, 1)
    corrs = seg.setdefault('corrections', [])
    corrs.append({'original': original, 'fixed': fixed})
    seg['status'] = 'FIX'
    return True


def adjust_padding(segments: list, idx: int, side: str, delta: float) -> bool:
    """Adjust head or tail padding extra by delta seconds.

    side: 'head' or 'tail'
    delta: float seconds (positive to extend, negative to shrink)

    Extras are UNCLAMPED on the lower end — they can go arbitrarily
    negative to trim into the actual word content (cut_start > eff_start
    or cut_end < seg.end). Safety net: cut_start < cut_end must hold,
    which segment_analyzer's neighbor clamping still enforces downstream.
    A soft cap of -(seg.duration) prevents degenerate cases where the
    trim would zero out the segment entirely.

    Only OK/FIX SPEECH segments accept the change.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    if seg.get('status') not in ('OK', 'FIX'):
        return False
    if side not in ('head', 'tail'):
        return False
    key = f'{side}_extra'
    seg_dur = max(0.1, float(seg.get('end', 0)) - float(seg.get('start', 0)))
    min_val = -(seg_dur - 0.05)
    new_val = max(min_val, seg.get(key, 0) + float(delta))
    if abs(new_val) <= 1e-6:
        seg.pop(key, None)
    else:
        seg[key] = round(new_val, 3)
    return True


def reset_padding(segments: list, idx: int) -> bool:
    """Clear both head_extra and tail_extra on a SPEECH segment."""
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    if seg.get('status') not in ('OK', 'FIX'):
        return False
    seg.pop('head_extra', None)
    seg.pop('tail_extra', None)
    return True


def split_segment_at_word(segments: list, idx: int, split_at_word: int,
                          head_status: str = 'OK',
                          tail_status: str = 'OK',
                          head_reason: Optional[str] = None,
                          tail_reason: Optional[str] = None) -> bool:
    """Split a SPEECH segment at a word index.

    head = words[:split_at_word]  → replaces segments[idx]
    tail = words[split_at_word:]  → inserted at segments[idx+1]

    Parent's `corrections`/`corrected_text` are redistributed: each correction
    is reapplied to the side whose text contains the `original`. Parent's
    `gap_after` is inherited by the tail; head gets a same-topic default.

    Subsequent indices shift by +1. Returns True if split successful.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    words = seg.get('words') or []
    if split_at_word <= 0 or split_at_word >= len(words):
        return False

    head_words = words[:split_at_word]
    tail_words = words[split_at_word:]

    head_seg = _make_from_words(head_words, head_status, parent=seg, side='head')
    if head_reason:
        head_seg['reason'] = head_reason

    tail_seg = _make_from_words(tail_words, tail_status, parent=seg, side='tail')
    if tail_reason:
        tail_seg['reason'] = tail_reason

    parent_corrections = seg.get('corrections') or []
    if parent_corrections:
        head_corrs, tail_corrs, head_corrected, tail_corrected = (
            _redistribute_corrections(head_seg['text'], tail_seg['text'],
                                      parent_corrections)
        )

        if head_status != 'NG':
            if head_corrs:
                head_seg['corrections'] = head_corrs
                head_seg['corrected_text'] = head_corrected
                head_seg['status'] = 'FIX'
            elif head_status == 'FIX':
                # No corrections fell on this side — downgrade
                head_seg['status'] = 'OK'

        if tail_status != 'NG':
            if tail_corrs:
                tail_seg['corrections'] = tail_corrs
                tail_seg['corrected_text'] = tail_corrected
                tail_seg['status'] = 'FIX'
            elif tail_status == 'FIX':
                tail_seg['status'] = 'OK'

    segments[idx] = head_seg
    segments.insert(idx + 1, tail_seg)
    return True


def split_segment_at_playhead(segments: list, idx: int, t: float) -> bool:
    """segments[idx]를 시각 t에 가장 가까운 단어 경계에서 분할한다.

    양쪽 절반 모두 부모 블럭의 자막 전체를 `subtitle` 필드로 갖는다.
    cmd+b 블레이드가 타이밍/오디오 편집용이고 화면 자막은 끊기지
    않게 하기 위함이다. OK/FIX이고 단어가 2개 이상인 세그먼트만
    분할 가능하다.

    split_segment_at_word와 동일하게 이후 인덱스가 +1 밀린다.
    성공 시 True를 반환한다.
    """
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return False
    if seg.get('status') not in ('OK', 'FIX'):
        return False
    words = seg.get('words') or []
    if len(words) < 2:
        return False

    # 단어 경계(인덱스 1..n-1) 중 중점 시각이 t에 가장 가까운 것
    boundaries = [
        ((words[i - 1]['end'] + words[i]['start']) / 2.0, i)
        for i in range(1, len(words))
    ]
    _, split_at = min(boundaries, key=lambda b: abs(b[0] - t))

    caption = (seg.get('subtitle') or seg.get('corrected_text')
               or seg.get('text', ''))
    status = seg['status']

    if not split_segment_at_word(segments, idx, split_at,
                                 head_status=status, tail_status=status):
        return False

    segments[idx]['subtitle'] = caption
    segments[idx + 1]['subtitle'] = caption
    return True


def merge_adjacent_segments(segments: list, head_idx: int) -> bool:
    """Merge segments[head_idx] with the next SPEECH segment.

    SILENCE segments between them are removed. NG segments between block
    the merge. Both head and the resolved tail must be SPEECH with
    status OK or FIX. Returns True on success.

    Mutates `segments` in place: head is replaced by the merged segment,
    tail and any intervening SILENCE are removed.
    """
    if head_idx < 0 or head_idx >= len(segments):
        return False
    head = segments[head_idx]
    if head.get('type') != 'SPEECH':
        return False
    if head.get('status') not in ('OK', 'FIX'):
        return False

    # Scan forward for tail SPEECH, tracking SILENCE to drop
    silence_indices = []
    tail_idx = None
    for j in range(head_idx + 1, len(segments)):
        s = segments[j]
        t = s.get('type')
        if t == 'SILENCE':
            silence_indices.append(j)
            continue
        if t == 'SPEECH':
            if s.get('status') not in ('OK', 'FIX'):
                return False
            tail_idx = j
            break
        return False
    if tail_idx is None:
        return False

    tail = segments[tail_idx]

    # Combine words
    merged_words = (head.get('words') or []) + (tail.get('words') or [])
    if not merged_words:
        return False

    # Base fields
    merged = {
        'type': 'SPEECH',
        'start': head['start'],
        'end': tail['end'],
        'duration': round(tail['end'] - head['start'], 3),
        'words': merged_words,
    }

    head_text = (head.get('text') or '').rstrip()
    tail_text = (tail.get('text') or '').lstrip()
    merged['text'] = (head_text + ' ' + tail_text).strip()

    # Status: FIX if either side is FIX, else OK
    head_corrs = head.get('corrections') or []
    tail_corrs = tail.get('corrections') or []
    combined_corrs = list(head_corrs) + list(tail_corrs)

    if head.get('status') == 'FIX' or tail.get('status') == 'FIX' or combined_corrs:
        merged['status'] = 'FIX'
        merged['corrections'] = combined_corrs
        head_corrected = (head.get('corrected_text') or head.get('text') or '').rstrip()
        tail_corrected = (tail.get('corrected_text') or tail.get('text') or '').lstrip()
        merged['corrected_text'] = (head_corrected + ' ' + tail_corrected).strip()
    else:
        merged['status'] = 'OK'

    # gap_after: from tail (what comes after the merged unit)
    if 'gap_after' in tail:
        merged['gap_after'] = tail['gap_after']
    elif 'gap_after' in head:
        merged['gap_after'] = head['gap_after']

    # Padding extras: head's head_extra, tail's tail_extra
    if head.get('head_extra'):
        merged['head_extra'] = head['head_extra']
    if tail.get('tail_extra'):
        merged['tail_extra'] = tail['tail_extra']

    # cut_ranges: concat + normalize. Absolute times, no offset needed.
    head_ranges = head.get('cut_ranges') or []
    tail_ranges = tail.get('cut_ranges') or []
    if head_ranges or tail_ranges:
        merged['cut_ranges'] = _merge_cut_ranges(head_ranges + tail_ranges)

    # Word-index fields: shift tail indices by len(head.words)
    head_word_count = len(head.get('words') or [])
    for field in ('suspect_word_indices', 'reprocessed_word_indices'):
        head_idx_list = head.get(field) or []
        tail_idx_list = tail.get(field) or []
        if head_idx_list or tail_idx_list:
            merged[field] = list(head_idx_list) + [
                i + head_word_count for i in tail_idx_list
            ]

    # Replace head, delete tail and any intervening SILENCE (descending order)
    segments[head_idx] = merged
    for j in sorted(silence_indices + [tail_idx], reverse=True):
        del segments[j]
    return True


def _merge_cut_ranges(ranges: list) -> list:
    """Sort and merge overlapping/adjacent cut ranges."""
    if not ranges:
        return []
    sorted_r = sorted(([float(a), float(b)] for a, b in ranges), key=lambda r: r[0])
    merged = [sorted_r[0]]
    for cur in sorted_r[1:]:
        last = merged[-1]
        if cur[0] <= last[1] + 1e-4:
            last[1] = max(last[1], cur[1])
        else:
            merged.append(cur)
    return [[round(a, 3), round(b, 3)] for a, b in merged]


def excise_time_range(segments: list, idx: int,
                      t_start: float, t_end: float,
                      reason: str = 'manual') -> int:
    """Add a cut range to segments[idx].

    The segment's text, words, status, and corrected_text are NOT modified.
    Only the `cut_ranges` field accumulates the user's edits, and downstream
    consumers (generate_cut_list / video_editor) skip those time intervals
    when producing the final output. This preserves subtitles exactly while
    cutting only the time the user selected.

    Returns 1 on success, 0 if the range is invalid.
    """
    if idx < 0 or idx >= len(segments):
        return 0
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return 0
    if t_end <= t_start + 1e-4:
        return 0

    seg_start = seg.get('start', 0.0)
    seg_end = seg.get('end', 0.0)
    t_start = max(t_start, seg_start)
    t_end = min(t_end, seg_end)
    if t_end <= t_start + 1e-4:
        return 0

    existing = seg.get('cut_ranges') or []
    existing.append([round(t_start, 3), round(t_end, 3)])
    seg['cut_ranges'] = _merge_cut_ranges(existing)
    if reason:
        seg.setdefault('cut_reasons', []).append(reason)
    return 1


def clear_cut_ranges(segments: list, idx: int) -> bool:
    """Remove all cut ranges from segments[idx]. Returns True if changed."""
    if idx < 0 or idx >= len(segments):
        return False
    seg = segments[idx]
    if not seg.get('cut_ranges'):
        return False
    seg.pop('cut_ranges', None)
    seg.pop('cut_reasons', None)
    return True


def expand_cut_range_chunks(start: float, end: float,
                            cut_ranges: list) -> list:
    """Return [start, end] sub-chunks with cut_ranges removed.

    Used by both the preview player (frontend mirror) and ffmpeg builder.
    """
    if not cut_ranges:
        return [(round(start, 3), round(end, 3))]
    merged = _merge_cut_ranges(cut_ranges)
    chunks = []
    cursor = start
    for cr_s, cr_e in merged:
        cs = max(cr_s, start)
        ce = min(cr_e, end)
        if ce <= cursor:
            continue
        if cs > cursor + 1e-4:
            chunks.append((round(cursor, 3), round(cs, 3)))
        cursor = max(cursor, ce)
    if cursor < end - 1e-4:
        chunks.append((round(cursor, 3), round(end, 3)))
    return chunks


def excise_word_range(segments: list, idx: int,
                      word_start: int, word_end: int,
                      reason: str = 'manual') -> int:
    """Mark word range [word_start, word_end) of segments[idx] as NG.

    Dispatches to mark_ng / split_segment_at_word based on the position of
    the range within the segment:

      Case A — front (word_start=0, word_end<n): one split, head=NG
      Case B — back  (word_start>0, word_end=n): one split, tail=NG
      Case C — middle (0<word_start<word_end<n): two splits (back then front),
                                                  middle piece becomes NG
      Case D — full  (word_start=0, word_end=n): mark_ng on the whole segment

    Returns the number of split operations performed (0 for case D).
    """
    if idx < 0 or idx >= len(segments):
        return 0
    seg = segments[idx]
    if seg.get('type') != 'SPEECH':
        return 0
    words = seg.get('words') or []
    n = len(words)
    if word_start < 0 or word_end > n or word_start >= word_end:
        return 0

    # Case D: full segment
    if word_start == 0 and word_end == n:
        mark_ng(segments, idx, reason=reason)
        return 0

    # Case A: front prefix
    if word_start == 0:
        split_segment_at_word(segments, idx, word_end,
                              head_status='NG', tail_status='OK',
                              head_reason=reason)
        return 1

    # Case B: back suffix
    if word_end == n:
        split_segment_at_word(segments, idx, word_start,
                              head_status='OK', tail_status='NG',
                              tail_reason=reason)
        return 1

    # Case C: middle slice — split tail first so word_start stays valid
    split_segment_at_word(segments, idx, word_end,
                          head_status='OK', tail_status='OK')
    split_segment_at_word(segments, idx, word_start,
                          head_status='OK', tail_status='NG',
                          tail_reason=reason)
    return 2


def find_word_index(segments: list, idx: int, target_text: str,
                    start_at: int = 0) -> int:
    """Find the first word in segments[idx] whose text contains target_text.

    Search starts at `start_at` to support repeated matches. Returns the
    word index, or -1 if not found.
    """
    if idx < 0 or idx >= len(segments):
        return -1
    words = segments[idx].get('words') or []
    for i in range(start_at, len(words)):
        if target_text in words[i].get('word', ''):
            return i
    return -1


def summary(segments: list) -> dict:
    """Return counts of each status (for sub-agent reporting)."""
    counts = {'OK': 0, 'FIX': 0, 'NG': 0, 'SILENCE': 0, 'OTHER': 0}
    for s in segments:
        status = s.get('status', 'OTHER')
        if status in counts:
            counts[status] += 1
        else:
            counts['OTHER'] += 1
    counts['TOTAL'] = len(segments)
    return counts
