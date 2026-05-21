"""Tests for segment_ops helper module used by sub-agents."""
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import segment_ops


def make_speech(text_words, start, end, status="OK", **extra):
    n = len(text_words)
    step = (end - start) / n
    words = []
    for i, w in enumerate(text_words):
        ws = round(start + i * step, 3)
        we = round(ws + step * 0.8, 3)
        words.append({"word": w, "start": ws, "end": we})
    seg = {
        "type": "SPEECH",
        "start": start,
        "end": end,
        "duration": round(end - start, 3),
        "text": " ".join(text_words),
        "words": words,
        "status": status,
    }
    seg.update(extra)
    return seg


def make_silence(start, end):
    return {
        "type": "SILENCE",
        "start": start,
        "end": end,
        "duration": round(end - start, 3),
        "text": "",
        "words": [],
        "status": "SILENCE",
    }


class TestLoadSave:
    def test_roundtrip(self):
        segs = [make_speech(["안녕하세요"], 0.0, 1.0)]
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            path = f.name
        try:
            segment_ops.save(segs, path)
            loaded = segment_ops.load(path)
            assert loaded == segs
        finally:
            os.unlink(path)

    def test_korean_preserved(self):
        segs = [make_speech(["안녕", "하세요"], 0.0, 1.0)]
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            path = f.name
        try:
            segment_ops.save(segs, path)
            with open(path) as f:
                content = f.read()
            # Should be raw Korean, not unicode-escaped
            assert "안녕" in content
        finally:
            os.unlink(path)


class TestMarkNg:
    def test_mark_ok_speech_as_ng(self):
        segs = [make_speech(["테스트"], 0.0, 1.0)]
        assert segment_ops.mark_ng(segs, 0, reason="retake") is True
        assert segs[0]["status"] == "NG"
        assert segs[0]["reason"] == "retake"

    def test_mark_strips_ok_fields(self):
        segs = [make_speech(["테스트"], 0.0, 1.0,
                            corrected_text="테스트",
                            corrections=[{"original": "테", "fixed": "태"}],
                            gap_after=0.3)]
        segment_ops.mark_ng(segs, 0)
        assert "corrected_text" not in segs[0]
        assert "corrections" not in segs[0]
        assert "gap_after" not in segs[0]

    def test_mark_silence_rejected(self):
        segs = [make_silence(0.0, 1.5)]
        assert segment_ops.mark_ng(segs, 0) is False
        assert segs[0]["status"] == "SILENCE"

    def test_invalid_index(self):
        segs = [make_speech(["테스트"], 0.0, 1.0)]
        assert segment_ops.mark_ng(segs, 5) is False
        assert segment_ops.mark_ng(segs, -1) is False


class TestApplyTypoFix:
    def test_basic_fix(self):
        segs = [make_speech(["활성활이", "중요합니다"], 0.0, 2.0)]
        assert segment_ops.apply_typo_fix(segs, 0, "활성활", "활성화") is True
        assert segs[0]["status"] == "FIX"
        assert "활성화" in segs[0]["corrected_text"]
        assert segs[0]["corrections"] == [{"original": "활성활", "fixed": "활성화"}]

    def test_fix_preserves_text(self):
        """Original text field stays unchanged; only corrected_text is modified."""
        segs = [make_speech(["활성활", "중요"], 0.0, 2.0)]
        segment_ops.apply_typo_fix(segs, 0, "활성활", "활성화")
        assert segs[0]["text"] == "활성활 중요"
        assert "활성화" in segs[0]["corrected_text"]

    def test_fix_not_in_text(self):
        segs = [make_speech(["안녕하세요"], 0.0, 1.0)]
        assert segment_ops.apply_typo_fix(segs, 0, "없는단어", "다른단어") is False
        assert segs[0]["status"] == "OK"

    def test_fix_ng_rejected(self):
        segs = [make_speech(["테스트"], 0.0, 1.0, status="NG", reason="retake")]
        assert segment_ops.apply_typo_fix(segs, 0, "테스트", "교정") is False

    def test_multiple_fixes_accumulate(self):
        segs = [make_speech(["활성활", "그러고"], 0.0, 2.0)]
        segment_ops.apply_typo_fix(segs, 0, "활성활", "활성화")
        segment_ops.apply_typo_fix(segs, 0, "그러고", "그리고")
        assert len(segs[0]["corrections"]) == 2
        assert "활성화" in segs[0]["corrected_text"]
        assert "그리고" in segs[0]["corrected_text"]


class TestSplitSegmentAtWord:
    def test_basic_split(self):
        segs = [make_speech(["첫", "둘", "셋", "넷"], 0.0, 4.0)]
        assert segment_ops.split_segment_at_word(segs, 0, 2) is True
        assert len(segs) == 2
        assert segs[0]["text"] == "첫 둘"
        assert segs[1]["text"] == "셋 넷"
        assert len(segs[0]["words"]) == 2
        assert len(segs[1]["words"]) == 2

    def test_split_head_ng_tail_ok(self):
        segs = [make_speech(["안녕", "안녕하세요", "여러분"], 0.0, 3.0)]
        segment_ops.split_segment_at_word(
            segs, 0, split_at_word=1,
            head_status="NG", tail_status="OK",
            head_reason="stutter"
        )
        assert segs[0]["status"] == "NG"
        assert segs[0]["reason"] == "stutter"
        assert segs[1]["status"] == "OK"
        assert segs[0]["text"] == "안녕"
        assert segs[1]["text"] == "안녕하세요 여러분"

    def test_split_head_ok_tail_ng(self):
        """Simulate [30]/[31] suffix retake case."""
        words_text = ["예술업에", "종사하는", "사람은", "예술적", "가치가", "높게"]
        segs = [make_speech(words_text, 0.0, 6.0)]
        # Split at word 3 ("예술적") — head is context, tail is the retake
        segment_ops.split_segment_at_word(
            segs, 0, split_at_word=3,
            head_status="OK", tail_status="NG",
            tail_reason="retake"
        )
        assert segs[0]["status"] == "OK"
        assert segs[1]["status"] == "NG"
        assert segs[1]["reason"] == "retake"
        assert "예술적" in segs[1]["text"]
        assert "예술적" not in segs[0]["text"]

    def test_split_preserves_timing(self):
        words = [
            {"word": "A", "start": 0.0, "end": 1.0},
            {"word": "B", "start": 1.5, "end": 2.5},
            {"word": "C", "start": 3.0, "end": 4.0},
        ]
        segs = [{
            "type": "SPEECH",
            "start": 0.0,
            "end": 4.0,
            "duration": 4.0,
            "text": "A B C",
            "words": words,
            "status": "OK",
        }]
        segment_ops.split_segment_at_word(segs, 0, 1)
        assert segs[0]["start"] == 0.0
        assert segs[0]["end"] == 1.0
        assert segs[1]["start"] == 1.5
        assert segs[1]["end"] == 4.0

    def test_split_invalid_indices(self):
        segs = [make_speech(["하나", "둘"], 0.0, 2.0)]
        # 0 and >= len are invalid
        assert segment_ops.split_segment_at_word(segs, 0, 0) is False
        assert segment_ops.split_segment_at_word(segs, 0, 2) is False
        assert segment_ops.split_segment_at_word(segs, 0, 99) is False

    def test_split_silence_rejected(self):
        segs = [make_silence(0.0, 2.0)]
        assert segment_ops.split_segment_at_word(segs, 0, 1) is False

    def test_split_propagates_correction_to_head(self):
        """Parent's correction whose `original` lives in head should follow head."""
        segs = [make_speech(["석총루", "에서", "농계의", "이야기를"], 0.0, 4.0,
                            corrected_text="촉석루 에서 농계의 이야기를",
                            corrections=[{"original": "석총루", "fixed": "촉석루"}],
                            gap_after=0.6)]
        # Split between 석총루/에서 and 농계의/이야기를
        segment_ops.split_segment_at_word(segs, 0, 2,
                                          head_status="OK", tail_status="OK")
        assert segs[0]["text"] == "석총루 에서"
        assert segs[1]["text"] == "농계의 이야기를"
        # head inherited the 석총루→촉석루 correction
        assert segs[0]["status"] == "FIX"
        assert segs[0]["corrected_text"] == "촉석루 에서"
        assert segs[0]["corrections"] == [{"original": "석총루", "fixed": "촉석루"}]
        # tail had no relevant correction
        assert segs[1]["status"] == "OK"
        assert "corrected_text" not in segs[1]
        assert "corrections" not in segs[1]

    def test_split_propagates_correction_to_tail(self):
        segs = [make_speech(["여기", "근처", "농계", "동상"], 0.0, 4.0,
                            corrected_text="여기 근처 논개 동상",
                            corrections=[{"original": "농계", "fixed": "논개"}],
                            gap_after=0.6)]
        segment_ops.split_segment_at_word(segs, 0, 2,
                                          head_status="OK", tail_status="OK")
        assert segs[0]["status"] == "OK"
        assert "corrections" not in segs[0]
        assert segs[1]["status"] == "FIX"
        assert segs[1]["corrected_text"] == "논개 동상"
        assert segs[1]["corrections"] == [{"original": "농계", "fixed": "논개"}]

    def test_split_inherits_gap_after_to_tail(self):
        segs = [make_speech(["A", "B", "C", "D"], 0.0, 4.0, gap_after=0.6)]
        segment_ops.split_segment_at_word(segs, 0, 2)
        assert segs[0]["gap_after"] == 0.3  # head gets default same-topic
        assert segs[1]["gap_after"] == 0.6  # tail inherits parent

    def test_split_downgrades_fix_to_ok_when_no_correction_falls(self):
        """Parent is FIX with one correction, but split puts the correction
        entirely on one side. The other side should downgrade FIX→OK."""
        segs = [make_speech(["석총루", "에서", "조용한", "장소"], 0.0, 4.0,
                            corrected_text="촉석루 에서 조용한 장소",
                            corrections=[{"original": "석총루", "fixed": "촉석루"}])]
        # Both sides explicitly FIX — split should downgrade tail
        segment_ops.split_segment_at_word(segs, 0, 2,
                                          head_status="FIX", tail_status="FIX")
        assert segs[0]["status"] == "FIX"
        assert segs[1]["status"] == "OK"

    def test_split_ng_side_ignores_corrections(self):
        segs = [make_speech(["A", "B", "C", "D"], 0.0, 4.0,
                            corrected_text="A B C D",
                            corrections=[{"original": "A", "fixed": "Aa"}],
                            gap_after=0.6)]
        segment_ops.split_segment_at_word(segs, 0, 2,
                                          head_status="NG", tail_status="OK",
                                          head_reason="stutter")
        assert segs[0]["status"] == "NG"
        # NG side strips OK-only fields
        assert "corrected_text" not in segs[0]
        assert "corrections" not in segs[0]
        assert "gap_after" not in segs[0]
        assert segs[1]["status"] == "OK"

    def test_split_cross_cutting_correction_dropped(self):
        """If `original` is found in both sides, drop with warning."""
        segs = [make_speech(["A", "B", "A", "C"], 0.0, 4.0,
                            corrected_text="A B A C",
                            corrections=[{"original": "A", "fixed": "Z"}])]
        segment_ops.split_segment_at_word(segs, 0, 2,
                                          head_status="OK", tail_status="OK")
        # Neither side gets the correction (ambiguous)
        assert "corrections" not in segs[0]
        assert "corrections" not in segs[1]

    def test_descending_order_keeps_indices_stable(self):
        """When performing multiple splits, descending order preserves index validity."""
        segs = [
            make_speech(["A", "B", "C", "D"], 0.0, 4.0),
            make_speech(["E", "F", "G", "H"], 5.0, 9.0),
            make_speech(["I", "J", "K", "L"], 10.0, 14.0),
        ]
        # Split segs[2] and segs[0] in descending order
        assert segment_ops.split_segment_at_word(segs, 2, 2) is True
        assert segment_ops.split_segment_at_word(segs, 0, 2) is True
        # segs[0]=A B, segs[1]=C D, segs[2]=E F G H, segs[3]=I J, segs[4]=K L
        assert len(segs) == 5
        assert segs[0]["text"] == "A B"
        assert segs[1]["text"] == "C D"
        assert segs[2]["text"] == "E F G H"
        assert segs[3]["text"] == "I J"
        assert segs[4]["text"] == "K L"


class TestExciseWordRange:
    def test_case_a_front(self):
        """word_start=0, word_end<n → split, head=NG."""
        segs = [make_speech(["A", "B", "C", "D", "E"], 0.0, 5.0)]
        ops = segment_ops.excise_word_range(segs, 0, 0, 2, reason="manual")
        assert ops == 1
        assert len(segs) == 2
        assert segs[0]["status"] == "NG"
        assert segs[0]["reason"] == "manual"
        assert segs[0]["text"] == "A B"
        assert segs[1]["status"] == "OK"
        assert segs[1]["text"] == "C D E"

    def test_case_b_back(self):
        """word_start>0, word_end=n → split, tail=NG."""
        segs = [make_speech(["A", "B", "C", "D", "E"], 0.0, 5.0)]
        ops = segment_ops.excise_word_range(segs, 0, 3, 5, reason="manual")
        assert ops == 1
        assert len(segs) == 2
        assert segs[0]["status"] == "OK"
        assert segs[0]["text"] == "A B C"
        assert segs[1]["status"] == "NG"
        assert segs[1]["text"] == "D E"

    def test_case_c_middle(self):
        """0<word_start<word_end<n → two splits, middle=NG."""
        segs = [make_speech(["A", "B", "C", "D", "E"], 0.0, 5.0)]
        ops = segment_ops.excise_word_range(segs, 0, 1, 3, reason="manual")
        assert ops == 2
        assert len(segs) == 3
        assert segs[0]["status"] == "OK"
        assert segs[0]["text"] == "A"
        assert segs[1]["status"] == "NG"
        assert segs[1]["text"] == "B C"
        assert segs[1]["reason"] == "manual"
        assert segs[2]["status"] == "OK"
        assert segs[2]["text"] == "D E"

    def test_case_d_full(self):
        """word_start=0, word_end=n → entire segment NG, no split."""
        segs = [make_speech(["A", "B", "C"], 0.0, 3.0)]
        ops = segment_ops.excise_word_range(segs, 0, 0, 3, reason="manual")
        assert ops == 0
        assert len(segs) == 1
        assert segs[0]["status"] == "NG"
        assert segs[0]["reason"] == "manual"

    def test_invalid_range(self):
        segs = [make_speech(["A", "B"], 0.0, 2.0)]
        assert segment_ops.excise_word_range(segs, 0, 1, 1) == 0  # empty
        assert segment_ops.excise_word_range(segs, 0, 2, 3) == 0  # out of range
        assert segment_ops.excise_word_range(segs, 0, -1, 1) == 0
        # Segment unchanged
        assert len(segs) == 1
        assert segs[0]["status"] == "OK"

    def test_silence_rejected(self):
        segs = [make_silence(0.0, 2.0)]
        assert segment_ops.excise_word_range(segs, 0, 0, 1) == 0


class TestExciseTimeRange:
    def _five_words(self):
        words = []
        for i in range(5):
            words.append({"word": f"w{i}", "start": float(i), "end": float(i) + 0.8})
        return [{
            "type": "SPEECH",
            "start": 0.0, "end": 4.8, "duration": 4.8,
            "text": "w0 w1 w2 w3 w4",
            "words": words,
            "status": "OK",
        }]

    def test_adds_cut_range_without_modifying_text(self):
        segs = self._five_words()
        original_text = segs[0]["text"]
        original_words = list(segs[0]["words"])
        ret = segment_ops.excise_time_range(segs, 0, 1.2, 1.6, reason="manual")
        assert ret == 1
        # text and words preserved exactly
        assert segs[0]["text"] == original_text
        assert segs[0]["words"] == original_words
        assert segs[0]["status"] == "OK"
        assert segs[0]["cut_ranges"] == [[1.2, 1.6]]
        # No new segments are inserted — segment is intact
        assert len(segs) == 1

    def test_multiple_cuts_merge_when_adjacent(self):
        segs = self._five_words()
        segment_ops.excise_time_range(segs, 0, 1.0, 1.5)
        segment_ops.excise_time_range(segs, 0, 1.4, 2.0)
        assert segs[0]["cut_ranges"] == [[1.0, 2.0]]

    def test_multiple_cuts_kept_separate(self):
        segs = self._five_words()
        segment_ops.excise_time_range(segs, 0, 0.5, 1.0)
        segment_ops.excise_time_range(segs, 0, 3.0, 3.5)
        assert segs[0]["cut_ranges"] == [[0.5, 1.0], [3.0, 3.5]]

    def test_cut_clamped_to_segment_bounds(self):
        segs = self._five_words()
        # Caller passes [-1, 2.0] — front is clamped to seg_start (0.0)
        segment_ops.excise_time_range(segs, 0, -1.0, 2.0)
        assert segs[0]["cut_ranges"] == [[0.0, 2.0]]
        # Tail clamp
        segment_ops.excise_time_range(segs, 0, 4.0, 10.0)
        assert segs[0]["cut_ranges"] == [[0.0, 2.0], [4.0, 4.8]]

    def test_invalid_range(self):
        segs = self._five_words()
        assert segment_ops.excise_time_range(segs, 0, 2.0, 2.0) == 0
        assert segment_ops.excise_time_range(segs, 0, 2.0, 1.5) == 0
        assert "cut_ranges" not in segs[0]

    def test_silence_rejected(self):
        segs = [make_silence(0.0, 2.0)]
        assert segment_ops.excise_time_range(segs, 0, 0.5, 1.5) == 0


class TestExpandCutRangeChunks:
    def test_no_cuts(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0, [])
        assert chunks == [(0.0, 5.0)]

    def test_middle_cut(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0, [[2.0, 3.0]])
        assert chunks == [(0.0, 2.0), (3.0, 5.0)]

    def test_front_cut(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0, [[0.0, 1.5]])
        assert chunks == [(1.5, 5.0)]

    def test_back_cut(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0, [[4.0, 5.0]])
        assert chunks == [(0.0, 4.0)]

    def test_multiple_cuts(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0,
                                                     [[1.0, 1.5], [3.0, 3.5]])
        assert chunks == [(0.0, 1.0), (1.5, 3.0), (3.5, 5.0)]

    def test_overlapping_cuts_are_merged(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0,
                                                     [[1.0, 2.5], [2.0, 3.0]])
        assert chunks == [(0.0, 1.0), (3.0, 5.0)]

    def test_full_cut(self):
        chunks = segment_ops.expand_cut_range_chunks(0.0, 5.0, [[0.0, 5.0]])
        assert chunks == []


class TestClearCutRanges:
    def test_clear(self):
        segs = [{
            "type": "SPEECH", "start": 0, "end": 5,
            "duration": 5, "text": "x", "words": [], "status": "OK",
            "cut_ranges": [[1, 2]],
        }]
        assert segment_ops.clear_cut_ranges(segs, 0) is True
        assert "cut_ranges" not in segs[0]
        assert segment_ops.clear_cut_ranges(segs, 0) is False


class TestFindWordIndex:
    def test_find_simple(self):
        segs = [make_speech(["안녕", "여러분", "반갑", "습니다"], 0.0, 4.0)]
        assert segment_ops.find_word_index(segs, 0, "반갑") == 2

    def test_find_not_found(self):
        segs = [make_speech(["안녕", "여러분"], 0.0, 2.0)]
        assert segment_ops.find_word_index(segs, 0, "없음") == -1

    def test_find_start_at(self):
        """Skip earlier occurrences using start_at."""
        segs = [make_speech(["반복", "중간", "반복", "끝"], 0.0, 4.0)]
        assert segment_ops.find_word_index(segs, 0, "반복") == 0
        assert segment_ops.find_word_index(segs, 0, "반복", start_at=1) == 2


class TestSummary:
    def test_mixed_statuses(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK"),
            make_speech(["B"], 1.0, 2.0, status="FIX"),
            make_speech(["C"], 2.0, 3.0, status="NG"),
            make_silence(3.0, 4.0),
            make_speech(["D"], 4.0, 5.0, status="OK"),
        ]
        s = segment_ops.summary(segs)
        assert s["OK"] == 2
        assert s["FIX"] == 1
        assert s["NG"] == 1
        assert s["SILENCE"] == 1
        assert s["TOTAL"] == 5


class TestMergeAdjacent:
    def test_merge_two_ok_speech_adjacent(self):
        segs = [
            make_speech(["안녕하세요"], 0.0, 1.0),
            make_speech(["반갑습니다"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["type"] == "SPEECH"
        assert merged["status"] == "OK"
        assert merged["start"] == 0.0
        assert merged["end"] == 2.0
        assert merged["duration"] == 2.0
        assert merged["text"] == "안녕하세요 반갑습니다"
        assert len(merged["words"]) == 2
        assert merged["words"][0]["word"] == "안녕하세요"
        assert merged["words"][1]["word"] == "반갑습니다"

    def test_invalid_index(self):
        segs = [make_speech(["가"], 0.0, 1.0), make_speech(["나"], 1.0, 2.0)]
        assert segment_ops.merge_adjacent_segments(segs, -1) is False
        assert segment_ops.merge_adjacent_segments(segs, 5) is False
        assert len(segs) == 2  # unchanged

    def test_no_next_speech(self):
        segs = [make_speech(["혼자"], 0.0, 1.0)]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 1

    def test_reject_head_ng(self):
        segs = [
            make_speech(["실패"], 0.0, 1.0, status="NG", reason="retake"),
            make_speech(["성공"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_head_silence(self):
        segs = [make_silence(0.0, 1.0), make_speech(["가"], 1.0, 2.0)]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_tail_ng(self):
        segs = [
            make_speech(["가"], 0.0, 1.0),
            make_speech(["나"], 1.0, 2.0, status="NG", reason="retake"),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 2

    def test_reject_ng_between_head_and_tail(self):
        segs = [
            make_speech(["가"], 0.0, 1.0),
            make_speech(["실패"], 1.0, 1.5, status="NG", reason="retake"),
            make_speech(["나"], 1.5, 2.5),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is False
        assert len(segs) == 3

    def test_merge_skips_silence_between(self):
        segs = [
            make_speech(["앞"], 0.0, 1.0),
            make_silence(1.0, 1.8),
            make_speech(["뒤"], 1.8, 2.5),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["start"] == 0.0
        assert merged["end"] == 2.5
        assert merged["text"] == "앞 뒤"
        assert [w["word"] for w in merged["words"]] == ["앞", "뒤"]

    def test_merge_skips_multiple_silences(self):
        segs = [
            make_speech(["하나"], 0.0, 1.0),
            make_silence(1.0, 1.5),
            make_silence(1.5, 2.0),  # degenerate but possible
            make_speech(["둘"], 2.0, 3.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        assert segs[0]["text"] == "하나 둘"

    def test_merge_ok_and_fix_combines_corrections(self):
        segs = [
            make_speech(["안녕"], 0.0, 1.0),
            make_speech(["반갑습니다"], 1.0, 2.0, status="FIX",
                        corrected_text="반갑습니다",
                        corrections=[{"original": "반", "fixed": "밥"}]),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["status"] == "FIX"
        assert merged["corrections"] == [{"original": "반", "fixed": "밥"}]
        assert merged["corrected_text"] == "안녕 반갑습니다"

    def test_merge_two_fix_concats_corrections(self):
        segs = [
            make_speech(["가나"], 0.0, 1.0, status="FIX",
                        corrected_text="가나",
                        corrections=[{"original": "가", "fixed": "각"}]),
            make_speech(["다라"], 1.0, 2.0, status="FIX",
                        corrected_text="다라",
                        corrections=[{"original": "다", "fixed": "닥"}]),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        assert len(segs) == 1
        merged = segs[0]
        assert merged["status"] == "FIX"
        assert merged["corrections"] == [
            {"original": "가", "fixed": "각"},
            {"original": "다", "fixed": "닥"},
        ]
        assert merged["corrected_text"] == "가나 다라"

    def test_merge_two_ok_has_no_corrections_fields(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        assert segment_ops.merge_adjacent_segments(segs, 0) is True
        merged = segs[0]
        assert "corrections" not in merged or merged["corrections"] == []
        assert "corrected_text" not in merged

    def test_merge_inherits_tail_gap_after(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, gap_after=0.3),
            make_speech(["B"], 1.0, 2.0, gap_after=0.8),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert segs[0]["gap_after"] == 0.8

    def test_merge_preserves_head_extra_and_tail_extra(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, head_extra=0.1, tail_extra=0.05),
            make_speech(["B"], 1.0, 2.0, head_extra=0.2, tail_extra=0.15),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        assert merged["head_extra"] == 0.1   # head의 값 유지
        assert merged["tail_extra"] == 0.15  # tail의 값 유지

    def test_merge_omits_extras_when_both_sides_lack_them(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        assert "head_extra" not in merged
        assert "tail_extra" not in merged

    def test_merge_concatenates_cut_ranges(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, cut_ranges=[[0.2, 0.4]]),
            make_speech(["B"], 1.0, 2.0, cut_ranges=[[1.2, 1.5]]),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert segs[0]["cut_ranges"] == [[0.2, 0.4], [1.2, 1.5]]

    def test_merge_normalizes_adjacent_cut_ranges(self):
        segs = [
            make_speech(["A"], 0.0, 1.0, cut_ranges=[[0.8, 1.0]]),
            make_speech(["B"], 1.0, 2.0, cut_ranges=[[1.0, 1.3]]),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        # _merge_cut_ranges collapses touching ranges
        assert segs[0]["cut_ranges"] == [[0.8, 1.3]]

    def test_merge_omits_cut_ranges_when_none(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert "cut_ranges" not in segs[0]

    def test_merge_offsets_suspect_and_reprocessed_indices(self):
        head = make_speech(["A", "B"], 0.0, 1.0,
                           suspect_word_indices=[1],
                           reprocessed_word_indices=[0])
        tail = make_speech(["C", "D"], 1.0, 2.0,
                           suspect_word_indices=[0],
                           reprocessed_word_indices=[1])
        segs = [head, tail]
        segment_ops.merge_adjacent_segments(segs, 0)
        merged = segs[0]
        # head has 2 words, so tail's indices shift by +2
        assert merged["suspect_word_indices"] == [1, 2]
        assert merged["reprocessed_word_indices"] == [0, 3]

    def test_merge_omits_index_fields_when_absent(self):
        segs = [
            make_speech(["A"], 0.0, 1.0),
            make_speech(["B"], 1.0, 2.0),
        ]
        segment_ops.merge_adjacent_segments(segs, 0)
        assert "suspect_word_indices" not in segs[0]
        assert "reprocessed_word_indices" not in segs[0]


class TestSplitSegmentAtPlayhead:
    def test_splits_into_two(self):
        segs = [make_speech(["가", "나", "다", "라"], 0.0, 4.0, status="OK")]
        ok = segment_ops.split_segment_at_playhead(segs, 0, 2.4)
        assert ok is True
        assert len(segs) == 2

    def test_both_halves_get_full_caption(self):
        segs = [make_speech(["안녕", "하세요", "여러분"], 0.0, 3.0,
                            status="OK", corrected_text="안녕하세요 여러분")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["subtitle"] == "안녕하세요 여러분"
        assert segs[1]["subtitle"] == "안녕하세요 여러분"

    def test_caption_falls_back_to_text(self):
        segs = [make_speech(["하나", "둘", "셋"], 0.0, 3.0, status="OK")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["subtitle"] == "하나 둘 셋"
        assert segs[1]["subtitle"] == "하나 둘 셋"

    def test_rejects_single_word_segment(self):
        segs = [make_speech(["혼자"], 0.0, 1.0, status="OK")]
        assert segment_ops.split_segment_at_playhead(segs, 0, 0.5) is False
        assert len(segs) == 1

    def test_rejects_ng_segment(self):
        segs = [make_speech(["가", "나"], 0.0, 2.0, status="NG", reason="retake")]
        assert segment_ops.split_segment_at_playhead(segs, 0, 1.0) is False

    def test_rejects_silence(self):
        segs = [{"type": "SILENCE", "start": 0.0, "end": 2.0, "duration": 2.0,
                 "text": "", "words": [], "status": "SILENCE"}]
        assert segment_ops.split_segment_at_playhead(segs, 0, 1.0) is False

    def test_preserves_status(self):
        """OK 부모를 corrections 없이 분할하면 양쪽 절반 모두 OK."""
        segs = [make_speech(["가", "나", "다"], 0.0, 3.0, status="OK")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert segs[0]["status"] == "OK"
        assert segs[1]["status"] == "OK"

    def test_rejects_bad_index(self):
        segs = [make_speech(["가", "나"], 0.0, 2.0, status="OK")]
        assert segment_ops.split_segment_at_playhead(segs, 5, 1.0) is False

    def test_uses_existing_subtitle_over_corrected_text(self):
        """부모에 이미 subtitle이 있으면 corrected_text보다 우선."""
        segs = [make_speech(["A", "B"], 0.0, 2.0, status="OK",
                            corrected_text="other", subtitle="override")]
        segment_ops.split_segment_at_playhead(segs, 0, 1.0)
        assert segs[0]["subtitle"] == "override"
        assert segs[1]["subtitle"] == "override"

    def test_accepts_fix_segment(self):
        """FIX 세그먼트도 분할 가능하다."""
        segs = [make_speech(["가", "나", "다"], 0.0, 3.0, status="FIX",
                            corrected_text="가 나 다")]
        ok = segment_ops.split_segment_at_playhead(segs, 0, 1.5)
        assert ok is True
        assert len(segs) == 2
        assert segs[0]["subtitle"] == "가 나 다"
        assert segs[1]["subtitle"] == "가 나 다"
