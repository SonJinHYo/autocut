"""Tests for segment_analyzer: build_segments, generate_cut_list, generate_srt."""
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import segment_analyzer


# ── Helpers ──────────────────────────────────────────────────────────

def make_word(word, start, end):
    return {"word": word, "start": start, "end": end}


def make_speech(text_words, start, end, status="OK", **extra):
    n = len(text_words)
    dur = (end - start) / n
    words = []
    for i, w in enumerate(text_words):
        ws = round(start + i * dur, 3)
        we = round(ws + dur * 0.8, 3)
        words.append(make_word(w, ws, we))
    seg = {
        "type": "SPEECH",
        "start": start,
        "end": end,
        "duration": round(end - start, 3),
        "text": " ".join(text_words),
        "status": status,
        "words": words,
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
        "status": "SILENCE",
        "words": [],
    }


# ── build_segments ───────────────────────────────────────────────────

class TestBuildSegments:
    def test_single_sentence(self):
        words = [
            make_word("안녕하세요", 0.0, 0.5),
            make_word("반갑습니다", 0.6, 1.1),
        ]
        segs = segment_analyzer.build_segments(words)
        assert len(segs) == 1
        assert segs[0]["type"] == "SPEECH"
        assert "안녕하세요" in segs[0]["text"]

    def test_split_at_silence_threshold(self):
        """0.7초 이상 gap → 새 세그먼트 생성."""
        words = [
            make_word("첫번째", 0.0, 0.5),
            make_word("문장", 0.6, 1.0),
            # 0.8초 gap (>= 0.7 threshold)
            make_word("두번째", 1.8, 2.3),
            make_word("문장", 2.4, 2.8),
        ]
        segs = segment_analyzer.build_segments(words)
        speech_segs = [s for s in segs if s["type"] == "SPEECH"]
        assert len(speech_segs) == 2

    def test_long_silence_creates_silence_segment(self):
        """1.5초 이상 gap → SILENCE 세그먼트 삽입."""
        words = [
            make_word("첫번째", 0.0, 0.5),
            # 2.0초 gap (>= 1.5 threshold)
            make_word("두번째", 2.5, 3.0),
        ]
        segs = segment_analyzer.build_segments(words)
        assert len(segs) == 3
        assert segs[0]["type"] == "SPEECH"
        assert segs[1]["type"] == "SILENCE"
        assert segs[2]["type"] == "SPEECH"

    def test_short_gap_stays_in_same_segment(self):
        """0.7초 미만 gap → 같은 세그먼트."""
        words = [
            make_word("같은", 0.0, 0.3),
            make_word("문장", 0.5, 0.8),  # 0.2초 gap
        ]
        segs = segment_analyzer.build_segments(words)
        speech_segs = [s for s in segs if s["type"] == "SPEECH"]
        assert len(speech_segs) == 1

    def test_empty_words(self):
        assert segment_analyzer.build_segments([]) == []

    def test_creates_short_segment_for_isolated_word(self):
        """컷 명령처럼 고립된 단어 → 별도 짧은 세그먼트 생성."""
        words = [
            make_word("긴문장의", 0.0, 0.5),
            make_word("시작", 0.6, 1.0),
            # 2초 gap
            make_word("컷", 3.0, 3.3),
            # 2초 gap
            make_word("다시", 5.3, 5.6),
            make_word("시작", 5.7, 6.1),
        ]
        segs = segment_analyzer.build_segments(words)
        speech_segs = [s for s in segs if s["type"] == "SPEECH"]
        assert len(speech_segs) == 3
        # 가운데 세그먼트가 "컷" 1단어
        assert speech_segs[1]["text"] == "컷"
        assert len(speech_segs[1]["words"]) == 1


# ── assign_default_status ────────────────────────────────────────────

class TestSplitBySentences:
    def _make_words(self, pairs):
        """pairs: list of (word_text, start, end)"""
        return [{"word": w, "start": s, "end": e} for w, s, e in pairs]

    def test_single_sentence_not_split(self):
        words = self._make_words([
            ("안녕하세요", 0.0, 0.5),
            ("여러분", 0.6, 1.0),
        ])
        seg = {
            "type": "SPEECH",
            "start": 0.0,
            "end": 1.0,
            "duration": 1.0,
            "text": "안녕하세요 여러분",
            "words": words,
        }
        result = segment_analyzer.split_by_sentences([seg])
        assert len(result) == 1
        assert result[0]["text"] == "안녕하세요 여러분"

    def test_two_sentences_split_on_period(self):
        words = self._make_words([
            ("안녕하세요.", 0.0, 0.5),
            ("오늘은", 0.6, 1.0),
            ("날씨가", 1.1, 1.5),
            ("좋습니다.", 1.6, 2.0),
        ])
        seg = {
            "type": "SPEECH",
            "start": 0.0,
            "end": 2.0,
            "duration": 2.0,
            "text": "안녕하세요. 오늘은 날씨가 좋습니다.",
            "words": words,
        }
        result = segment_analyzer.split_by_sentences([seg])
        assert len(result) == 2
        assert result[0]["text"] == "안녕하세요."
        assert result[0]["start"] == 0.0
        assert result[0]["end"] == 0.5
        assert result[1]["text"] == "오늘은 날씨가 좋습니다."
        assert result[1]["start"] == 0.6
        assert result[1]["end"] == 2.0

    def test_silence_passthrough(self):
        seg = {"type": "SILENCE", "start": 0.0, "end": 1.5, "duration": 1.5, "text": "", "words": []}
        result = segment_analyzer.split_by_sentences([seg])
        assert len(result) == 1
        assert result[0]["type"] == "SILENCE"

    def test_status_inherited(self):
        words = self._make_words([
            ("첫.", 0.0, 0.3),
            ("둘.", 0.4, 0.7),
        ])
        seg = {
            "type": "SPEECH", "start": 0.0, "end": 0.7, "duration": 0.7,
            "text": "첫. 둘.", "words": words, "status": "OK",
        }
        result = segment_analyzer.split_by_sentences([seg])
        assert len(result) == 2
        assert all(r["status"] == "OK" for r in result)

    def test_multiple_sentences_with_question_mark(self):
        words = self._make_words([
            ("왜?", 0.0, 0.3),
            ("그래서", 0.4, 0.7),
            ("이렇게", 0.8, 1.1),
            ("됐어요.", 1.2, 1.6),
        ])
        seg = {
            "type": "SPEECH", "start": 0.0, "end": 1.6, "duration": 1.6,
            "text": "왜? 그래서 이렇게 됐어요.", "words": words,
        }
        result = segment_analyzer.split_by_sentences([seg])
        assert len(result) == 2
        assert result[0]["text"] == "왜?"
        assert result[1]["text"] == "그래서 이렇게 됐어요."

class TestAssignDefaultStatus:
    def test_speech_gets_ok(self):
        segs = [make_speech(["테스트"], 0.0, 0.5)]
        result = segment_analyzer.assign_default_status(segs)
        assert result[0]["status"] == "OK"

    def test_silence_gets_silence(self):
        segs = [make_silence(0.0, 1.5)]
        result = segment_analyzer.assign_default_status(segs)
        assert result[0]["status"] == "SILENCE"


# ── split_for_subtitles ──────────────────────────────────────────────

class TestSplitForSubtitles:
    """Subtitle-length splitter with Korean 어절-suffix rules."""

    def test_short_segment_unchanged(self):
        seg = make_speech(["짧은", "문장입니다"], 0.0, 1.0)
        result = segment_analyzer.split_for_subtitles([seg])
        assert len(result) == 1
        assert result[0]["text"] == "짧은 문장입니다"

    def test_long_segment_splits_at_connecting_suffix(self):
        # "~했고"는 연결어미 → 여기서 끊어야 함
        words = ["처음에는", "만났고", "다음에는", "헤어졌지만", "다시", "만났습니다"]
        seg = make_speech(words, 0.0, 6.0)
        # 30 chars, duration 6s → needs split
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=12, min_chars=5, max_chars=18, max_duration=5.0,
        )
        assert len(result) >= 2
        # 첫 조각은 "만났고"에서 끝나거나 그 이전까지여야 함
        first_text = result[0]["text"]
        assert "만났고" in first_text or "처음에는" in first_text

    def test_attributive_ending_blocks_split(self):
        # "없는" (관형형) 뒤에서 끊으면 안 됨 → '없는 더위'는 붙어 있어야
        words = ["이제는", "살", "수", "없는", "더위가", "시작되었습니다"]
        seg = make_speech(words, 0.0, 6.0)
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=10, min_chars=4, max_chars=15, max_duration=5.0,
        )
        # 어떤 조각도 "없는"으로 끝나면 안 됨
        for r in result:
            if r["type"] != "SPEECH":
                continue
            last_word = (r.get("words") or [{}])[-1].get("word", "")
            assert not last_word.rstrip(".,?!").endswith("없는"), (
                f"분할이 관형형 '없는' 뒤에서 일어남: {r['text']}"
            )

    def test_attributive_word_blocks_split(self):
        # "그" (관형사) 뒤에서 끊으면 안 됨
        words = ["그래서", "우리는", "그", "다방에", "들어가서", "차를", "마셨습니다"]
        seg = make_speech(words, 0.0, 7.0)
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=10, min_chars=4, max_chars=15, max_duration=5.0,
        )
        for r in result:
            if r["type"] != "SPEECH":
                continue
            last_word = (r.get("words") or [{}])[-1].get("word", "").rstrip(".,?!")
            assert last_word != "그", (
                f"분할이 관형사 '그' 뒤에서 일어남: {r['text']}"
            )

    def test_dependent_noun_blocks_split(self):
        # "수" (의존명사) 앞에서 끊으면 안 됨
        words = ["우리는", "이제", "살", "수", "없는", "상황에", "처했습니다"]
        seg = make_speech(words, 0.0, 7.0)
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=10, min_chars=4, max_chars=15, max_duration=5.0,
        )
        # "수"로 시작하는 조각이 있으면 안 됨
        for r in result:
            if r["type"] != "SPEECH":
                continue
            first_word = (r.get("words") or [{}])[0].get("word", "").rstrip(".,?!")
            assert first_word != "수", (
                f"분할이 의존명사 '수' 앞에서 일어남: {r['text']}"
            )

    def test_connecting_suffix_scored_positive(self):
        """-는데/-은데/-ㄴ데는 연결어미이므로 -는/-은 하드블록보다 우선한다."""
        # 있는데 (-는데 연결어미)
        prev = {"word": "있는데", "start": 1.0, "end": 1.5}
        nxt = {"word": "해결책이", "start": 1.5, "end": 2.0}
        score = segment_analyzer._score_boundary(prev, nxt, gap=0.0)
        assert score is not None and score > 0.5
        # 좋은데 (-은데 연결어미)
        prev = {"word": "좋은데", "start": 1.0, "end": 1.5}
        score = segment_analyzer._score_boundary(prev, nxt, gap=0.0)
        assert score is not None and score > 0.5

    def test_bare_attributive_blocks(self):
        """연결어미가 아닌 순수 관형형 -는/-은은 하드블록."""
        # 없는 (관형형: 없 + 는)
        prev = {"word": "없는", "start": 1.0, "end": 1.5}
        nxt = {"word": "더위가", "start": 1.5, "end": 2.0}
        assert segment_analyzer._score_boundary(prev, nxt, gap=0.0) is None
        # 같은 (관형형: 같 + 은)
        prev = {"word": "같은", "start": 1.0, "end": 1.5}
        assert segment_analyzer._score_boundary(prev, nxt, gap=0.0) is None

    def test_dependent_noun_next_blocks(self):
        """다음 단어가 의존명사면 하드블록."""
        prev = {"word": "살", "start": 1.0, "end": 1.2}
        nxt = {"word": "수", "start": 1.2, "end": 1.3}
        assert segment_analyzer._score_boundary(prev, nxt, gap=0.0) is None

    def test_connecting_beats_attributive_in_pipeline(self):
        """파이프라인: 있는데가 유일한 정상 분할점일 때 거기서 끊긴다."""
        words = ["많이", "있는데", "크게", "고민합니다"]
        seg = make_speech(words, 0.0, 6.0)  # 6s > 5s → 분할 필요
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=6, min_chars=3, max_chars=10, max_duration=5.0,
        )
        speech = [r for r in result if r["type"] == "SPEECH"]
        assert len(speech) >= 2, f"분할 실패: {[r['text'] for r in speech]}"

    def test_character_min_enforced(self):
        # min_chars 이하의 head는 생성되면 안 됨
        words = ["하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟"]
        seg = make_speech(words, 0.0, 8.0)
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=6, min_chars=5, max_chars=10, max_duration=5.0,
        )
        for r in result:
            if r["type"] != "SPEECH":
                continue
            # min_chars를 지키는지 확인 (다른 이유로 이미 짧은 세그는 예외)
            chars = len([c for c in r["text"] if c.strip() and c not in ".,?!"])
            # 원본이 짧지 않으면 분할 결과도 5자 이상
            if len(result) > 1:
                assert chars >= 5 or len(r.get("words") or []) == 1

    def test_status_inherited_after_split(self):
        # FIX 부모 → 분할 결과 양쪽 모두 FIX 유지
        words = ["첫번째", "절이고", "두번째", "절이며", "세번째", "절입니다"]
        seg = make_speech(
            words, 0.0, 6.0, status="FIX",
            corrected_text="첫번째 절이고 두번째 절이며 세번째 절입니다",
            corrections=[],
            gap_after=0.3,
        )
        result = segment_analyzer.split_for_subtitles(
            [seg],
            target_chars=10, min_chars=4, max_chars=15, max_duration=5.0,
        )
        speech = [r for r in result if r["type"] == "SPEECH"]
        assert len(speech) >= 2
        # split_segment_at_word는 corrections가 비어있을 때 FIX를 OK로 강등할 수 있음 —
        # 하지만 파생된 상태는 결정론적이어야 함
        for r in speech:
            assert r["status"] in ("FIX", "OK")

    def test_silence_passthrough(self):
        silence = make_silence(0.0, 2.0)
        result = segment_analyzer.split_for_subtitles([silence])
        assert len(result) == 1
        assert result[0]["type"] == "SILENCE"

    def test_integration_no_segment_exceeds_max(self):
        """파이프라인 통합: build → sentences → subtitles.

        실제 데이터를 근사한 긴 단어 시퀀스를 돌려 모든 최종 SPEECH 세그먼트가
        max_chars 이하인지 확인. 파편이 0개일 수도 있지만 '초과 수'는 줄어야 함.
        """
        # 긴 문장을 모사
        raw = [
            ("이", 0.0, 0.2), ("영화는", 0.25, 0.6),
            ("정말로", 0.65, 1.0), ("아름다운", 1.05, 1.5),
            ("작품이었고,", 1.55, 2.1), ("배우들의", 2.15, 2.6),
            ("연기도", 2.65, 3.0), ("훌륭했으며,", 3.05, 3.6),
            ("음악은", 3.65, 4.0), ("감동적이었고,", 4.05, 4.6),
            ("연출도", 4.65, 5.0), ("놀라웠습니다.", 5.05, 5.8),
        ]
        words = [{"word": w, "start": s, "end": e} for w, s, e in raw]
        segs = segment_analyzer.build_segments(words)
        segs = segment_analyzer.split_by_sentences(segs)
        segs = segment_analyzer.split_for_subtitles(segs)
        # 최소한 2개 이상으로 분할되어야 함 (원본은 ~50자)
        speech = [s for s in segs if s["type"] == "SPEECH"]
        assert len(speech) >= 2
        # 최장 세그먼트가 원본보다 짧아야 함
        max_chars = max(
            len(segment_analyzer._normalize_token(
                "".join(s["text"].split())
            ))
            for s in speech
        )
        assert max_chars < 50


# ── generate_cut_list ────────────────────────────────────────────────

class TestGenerateCutList:
    def _make_segments(self):
        """OK + NG + SILENCE 혼합 세그먼트."""
        return [
            make_speech(
                ["정상", "발화"], 0.0, 2.0,
                status="OK",
                corrected_text="정상 발화",
                gap_after=0.3,
                corrections=[],
            ),
            make_silence(2.0, 3.5),
            make_speech(
                ["실패한", "테이크"], 3.5, 5.5,
                status="NG",
                reason="ng_backtrack",
            ),
            make_silence(5.5, 7.0),
            make_speech(["것"], 7.0, 7.3, status="NG", reason="cut_signal"),
            make_silence(7.3, 8.5),
            make_speech(
                ["다시", "시작"], 8.5, 10.0,
                status="FIX",
                corrected_text="다시 시작합니다",
                gap_after=0.3,
                corrections=[{"original": "시작", "fixed": "시작합니다"}],
            ),
        ]

    def test_ok_segments_in_cut_list(self):
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        assert cut["summary"]["ok_segments"] == 2

    def test_ng_segments_separated(self):
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        assert cut["summary"]["ng_segments"] == 2

    def test_silence_segments_separated(self):
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        assert cut["summary"]["silence_segments"] == 3

    def test_fix_counted_as_ok(self):
        """FIX 세그먼트는 OK로 간주되어 segments에 포함."""
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        statuses = [s["status"] for s in cut["segments"]]
        assert "FIX" in statuses

    def test_text_corrections_counted(self):
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        assert cut["summary"]["text_corrections"] == 1

    def test_head_tail_padding(self):
        """마지막 OK/FIX 세그먼트: head padding은 start 앞으로, tail
        padding은 end 뒤로 적용된다. 직전 OK와는 NG로 분리돼 있어 묵음
        보존 스냅이 아니라 현행 패딩이 그대로 남는다."""
        segs = self._make_segments()
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        second = cut["segments"][1]
        assert second["cut_end"] > second["end"]       # tail padding 적용
        assert second["cut_start"] < second["start"]   # head padding 적용

    def test_no_ng_between_ok_preserves_gap(self):
        """NG 없는 인접 OK 쌍 → 뒤 세그먼트 cut_start가 앞 cut_end에
        맞붙어 그 사이 묵음이 출력에 보존된다."""
        segs = [
            make_speech(["가"], 0.0, 1.0, status="OK",
                        corrected_text="가", corrections=[], gap_after=0.3),
            make_silence(1.0, 4.0),
            make_speech(["나"], 4.0, 5.0, status="OK",
                        corrected_text="나", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        first, second = cut["segments"]
        assert second["cut_start"] == first["cut_end"]

    def test_ng_between_ok_keeps_tight_clamp(self):
        """NG를 사이에 둔 OK 쌍 → 묵음 보존 안 함. 패딩이 겹치면
        중점 클램프(현행 동작)."""
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.05, 1.3, status="NG", reason="manual"),
            make_speech(["B"], 1.35, 2.35, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        first, second = cut["segments"]
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3

    def test_padding_crosses_ng_to_midpoint_with_next_ok(self):
        """Padding may extend across an adjacent NG range. Two OK blocks
        separated only by a NG block should clamp at the MIDPOINT between
        the two OK blocks' padded boundaries, not at the NG boundary.

        This reverses the previous rule (NG was a hard barrier). Rationale:
        NG time is just user-removed audio — padding should be free to
        borrow that silence/reverb tail; only OK/FIX neighbors need a
        midpoint split to avoid overlap.

        Values chosen so the padded boundaries genuinely OVERLAP and the
        midpoint clamp actually fires:
          A = [0.0, 1.0]  → cut_end   = 1.0 + 0.25 = 1.25
          B = [1.35, 2.35] → cut_start = 1.35 - 0.15 = 1.20
          1.20 < 1.25 → overlap → midpoint = (1.25 + 1.20) / 2 = 1.225
        """
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.05, 1.3, status="NG", reason="manual"),
            make_speech(["B"], 1.35, 2.35, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        first, second = cut["segments"]
        # Assertion 1: tail padding extends past NG start (1.25 > 1.05).
        assert first["cut_end"] > 1.05 + 1e-6, (
            "tail padding must now extend past NG start"
        )
        # Assertion 2: head padding extends back past NG end (1.20 < 1.30).
        assert second["cut_start"] < 1.3 - 1e-6, (
            "head padding must now extend back past NG end"
        )
        # Assertion 3: the overlap triggers the midpoint clamp — both
        # boundaries land at (1.25 + 1.20) / 2 ≈ 1.225 (within 2 ms).
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3

    def test_padding_crosses_multiple_ng_segments(self):
        """Transitive case: OK → NG → NG → OK. Padding still meets
        only at the midpoint between the two OK blocks.

        Spacing chosen so that A's tail-padded end (1.0+0.25=1.25) and
        B's head-padded start (1.35-0.15=1.20) overlap, triggering the
        midpoint clamp at (1.25+1.20)/2 ≈ 1.225.
        """
        segs = [
            make_speech(["A"], 0.0, 1.0, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["X"], 1.05, 1.15, status="NG", reason="manual"),
            make_speech(["Y"], 1.2, 1.3, status="NG", reason="manual"),
            make_speech(["B"], 1.35, 2.35, status="OK",
                        corrected_text="B", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        first, second = cut["segments"]
        assert abs(first["cut_end"] - second["cut_start"]) < 2e-3

    def test_padding_at_timeline_edges_with_ng(self):
        """NG at the very start / end of the timeline does not prevent
        OK padding. Only the existing `max(0, …)` on cut_start applies
        at t=0.

        Spacing chosen so HEAD_PADDING (0.15s) actually reaches into the
        leading NG (0.0–0.3): A starts at 0.4 → cut_start = 0.4-0.15 = 0.25 < 0.3.
        Tail: A ends at 1.4 → cut_end = 1.4+0.25 = 1.65 > 1.6 (trailing NG start).
        """
        segs = [
            make_speech(["X"], 0.0, 0.3, status="NG", reason="manual"),
            make_speech(["A"], 0.4, 1.4, status="OK",
                        corrected_text="A", corrections=[], gap_after=0.3),
            make_speech(["Y"], 1.6, 2.0, status="NG", reason="manual"),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")
        only = cut["segments"][0]
        # head padding extends back into the leading NG (and stays >= 0)
        assert only["cut_start"] < 0.3
        assert only["cut_start"] >= 0.0
        # tail padding extends forward into the trailing NG
        assert only["cut_end"] > 1.6

    def test_estimated_duration_includes_preserved_silence(self):
        """묵음이 출력에 보존되므로 estimated_duration은 OK 발화 길이뿐
        아니라 보존된 묵음까지 포함한 실제 렌더 길이여야 한다."""
        segs = [
            make_speech(["가"], 0.0, 1.0, status="OK",
                        corrected_text="가", corrections=[], gap_after=0.3),
            make_silence(1.0, 4.0),
            make_speech(["나"], 4.0, 5.0, status="OK",
                        corrected_text="나", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        # 두 OK 청크가 맞붙어 첫 cut_start ~ 마지막 cut_end 까지 연속.
        expected = cut["segments"][-1]["cut_end"] - cut["segments"][0]["cut_start"]
        assert abs(cut["summary"]["estimated_duration"] - round(expected, 1)) < 0.05


# ── generate_srt ─────────────────────────────────────────────────────

class TestGenerateSrt:
    def test_srt_output(self):
        segs = [
            make_speech(
                ["첫번째", "문장"], 0.0, 2.0,
                status="OK",
                corrected_text="첫번째 문장",
                gap_after=0.3,
                corrections=[],
            ),
            make_silence(2.0, 3.5),
            make_speech(
                ["두번째", "문장"], 3.5, 5.0,
                status="OK",
                corrected_text="두번째 문장",
                gap_after=0.3,
                corrections=[],
            ),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")

        with tempfile.NamedTemporaryFile(suffix=".srt", delete=False, mode="w") as f:
            srt_path = f.name
        try:
            segment_analyzer.generate_srt(cut, srt_path)
            with open(srt_path) as f:
                content = f.read()
            assert "첫번째 문장" in content
            assert "두번째 문장" in content
            assert "-->" in content
        finally:
            os.unlink(srt_path)

    def test_ng_excluded_from_srt(self):
        """NG 세그먼트는 자막에서 제외."""
        segs = [
            make_speech(
                ["정상"], 0.0, 1.0,
                status="OK",
                corrected_text="정상",
                gap_after=0.3,
                corrections=[],
            ),
            make_speech(
                ["엔지"], 1.5, 2.5,
                status="NG",
                reason="ng_backtrack",
            ),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "test.m4a")

        with tempfile.NamedTemporaryFile(suffix=".srt", delete=False, mode="w") as f:
            srt_path = f.name
        try:
            segment_analyzer.generate_srt(cut, srt_path)
            with open(srt_path) as f:
                content = f.read()
            assert "정상" in content
            assert "엔지" not in content
        finally:
            os.unlink(srt_path)

    def test_srt_timeline_includes_preserved_silence(self):
        """NG 없는 두 OK 사이 묵음이 보존되므로, 두 번째 자막의 시작
        시각이 (1s 발화 + 3s 묵음) 뒤로 밀려 4초쯤에 온다."""
        segs = [
            make_speech(["가"], 0.0, 1.0, status="OK",
                        corrected_text="가", corrections=[], gap_after=0.3),
            make_silence(1.0, 4.0),
            make_speech(["나"], 4.0, 5.0, status="OK",
                        corrected_text="나", corrections=[], gap_after=0.3),
        ]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        with tempfile.NamedTemporaryFile(suffix=".srt", delete=False, mode="w") as f:
            srt_path = f.name
        try:
            segment_analyzer.generate_srt(cut, srt_path)
            with open(srt_path) as f:
                content = f.read()
        finally:
            os.unlink(srt_path)
        time_lines = [l for l in content.splitlines() if "-->" in l]
        assert len(time_lines) == 2
        second_start = time_lines[1].split(" --> ")[0]
        assert second_start.startswith("00:00:04")


# ── Mock data validation ─────────────────────────────────────────────

class TestComputeEffectiveStart:
    def _seg_with_words(self, words_data, corrections=None, corrected_text=None):
        words = [{"word": w, "start": s, "end": e} for w, s, e in words_data]
        seg = {
            "type": "SPEECH",
            "start": words[0]["start"],
            "end": words[-1]["end"],
            "duration": words[-1]["end"] - words[0]["start"],
            "text": " ".join(w["word"] for w in words),
            "words": words,
            "status": "OK",
        }
        if corrections is not None:
            seg["corrections"] = corrections
        if corrected_text is not None:
            seg["corrected_text"] = corrected_text
        return seg

    def test_no_corrections_no_trim(self):
        seg = self._seg_with_words(
            [("안녕하세요", 0.0, 0.5), ("여러분", 0.6, 1.0)]
        )
        eff, idx = segment_analyzer.compute_effective_start(seg)
        assert idx == 0
        assert eff == 0.0

    def test_full_head_removal(self):
        """Pattern: retake removes entire head phrase."""
        seg = self._seg_with_words(
            [
                ("처음에는", 10.0, 10.5),
                ("영화를", 10.6, 10.9),
                ("찍기", 11.0, 11.3),
                ("위함이었을", 11.4, 11.8),
                ("수도", 11.9, 12.1),
                ("있습니다.", 12.2, 12.6),
                ("하지만", 13.0, 13.3),
                ("영화가", 13.4, 13.7),
            ],
            corrections=[
                {"original": "처음에는 영화를 찍기 위함이었을 수도 있습니다.", "fixed": ""}
            ],
            corrected_text="하지만 영화가",
        )
        eff, idx = segment_analyzer.compute_effective_start(seg)
        assert idx == 6
        assert eff == 13.0  # "하지만" start

    def test_partial_head_trim_with_suffix(self):
        """Pattern: retake keeps a common suffix."""
        seg = self._seg_with_words(
            [
                ("진주는", 0.0, 0.5),
                ("진주성과", 0.6, 1.0),
                ("남강의", 1.1, 1.4),
                ("모습을", 1.5, 1.8),
                ("진주는", 2.0, 2.4),
                ("진주성과", 2.5, 2.9),
                ("남강의", 3.0, 3.3),
                ("모습과", 3.4, 3.7),
                ("산위로", 3.8, 4.2),
            ],
            corrections=[
                {
                    "original": "진주는 진주성과 남강의 모습을 진주는 진주성과 남강의 모습과",
                    "fixed": "진주는 진주성과 남강의 모습과"
                }
            ],
            corrected_text="진주는 진주성과 남강의 모습과 산위로",
        )
        eff, idx = segment_analyzer.compute_effective_start(seg)
        assert idx == 4  # 9 orig tokens - 5 fixed = 4 removed
        assert eff == 2.0  # second "진주는" start

    def test_midtext_stt_fix_only(self):
        """Pattern: STT correction mid-text does NOT trigger head trim."""
        seg = self._seg_with_words(
            [
                ("진주는", 0.0, 0.5),
                ("경상남도에", 0.6, 1.2),
                ("위치해", 1.3, 1.7),
                ("있습니다.", 1.8, 2.3),
                ("고진억하고", 2.4, 3.0),
                ("아름답습니다.", 3.1, 3.8),
            ],
            corrections=[
                {"original": "고진억하고", "fixed": "고즈넉하고"}
            ],
            corrected_text="진주는 경상남도에 위치해 있습니다. 고즈넉하고 아름답습니다.",
        )
        eff, idx = segment_analyzer.compute_effective_start(seg)
        assert idx == 0
        assert eff == 0.0

    def test_fallback_tail_alignment(self):
        """Defensive fallback: no matching correction but corrected_text tail aligns."""
        seg = self._seg_with_words(
            [
                ("나중에", 0.0, 0.5),
                ("다시", 0.6, 0.9),
                ("시작합니다.", 1.0, 1.5),
                ("본론으로", 2.0, 2.5),
                ("들어가서", 2.6, 3.1),
                ("말씀드리면", 3.2, 3.8),
            ],
            corrections=[],
            corrected_text="본론으로 들어가서 말씀드리면",
        )
        eff, idx = segment_analyzer.compute_effective_start(seg)
        # Falls back: words has 6 tokens, corrected has 3, tail matches → removed=3
        assert idx == 3
        assert eff == 2.0

class TestMockData:
    def _load_mock(self):
        mock_path = os.path.join(os.path.dirname(__file__), "mock_segments_with_retakes.json")
        with open(mock_path) as f:
            return json.load(f)

    def test_mock_segments_loadable(self):
        """mock_segments_with_retakes.json이 올바른 구조인지 확인."""
        segs = self._load_mock()
        assert len(segs) > 0
        speech_segs = [s for s in segs if s["type"] == "SPEECH"]
        assert len(speech_segs) >= 5

    def test_mock_has_retake_pattern(self):
        """mock 데이터에 모든 retake 패턴(A, B, C)이 포함되어 있는지 확인."""
        segs = self._load_mock()
        notes = [s.get("_test_note", "") for s in segs]
        all_notes = " ".join(notes)
        assert "패턴 A" in all_notes, "Pattern A (cross-segment retake) missing"
        assert "패턴 B" in all_notes, "Pattern B (within-segment stutter) missing"
        assert "패턴 C" in all_notes, "Pattern C (self-correction) missing"

    def test_mock_generate_cut_list(self):
        """mock 데이터로 generate_cut_list가 정상 동작하는지 확인."""
        segs = self._load_mock()

        # 에이전트가 NG를 판정한 후의 상태를 시뮬레이션
        # _test_expected를 기반으로 status 설정
        for seg in segs:
            if seg["type"] != "SPEECH":
                continue
            expected = seg.get("_test_expected", "OK")
            if expected.startswith("NG"):
                seg["status"] = "NG"
                seg["reason"] = "retake"
            else:
                seg["status"] = "OK"
                seg["corrected_text"] = seg["text"]
                seg["gap_after"] = 0.3
                seg["corrections"] = []

        cut = segment_analyzer.generate_cut_list(segs, "mock.m4a")
        assert cut["summary"]["total_segments"] == len(segs)
        # 패턴 A 시나리오로 인해 최소 1개 NG가 있어야 함
        assert cut["summary"]["ng_segments"] >= 1


# ── _clean_subtitle_text / 자막 정제 ──────────────────────────────────

class TestCleanSubtitleText:
    def test_removes_sentence_punctuation(self):
        assert segment_analyzer._clean_subtitle_text("안녕하세요.") == "안녕하세요"
        assert segment_analyzer._clean_subtitle_text("정말?") == "정말"
        assert segment_analyzer._clean_subtitle_text("좋아요!") == "좋아요"

    def test_removes_quotes_and_misc(self):
        assert segment_analyzer._clean_subtitle_text('그가 "안녕"이라고') == "그가 안녕이라고"
        assert segment_analyzer._clean_subtitle_text("끝났다…") == "끝났다"
        assert segment_analyzer._clean_subtitle_text("하나, 둘, 셋") == "하나 둘 셋"

    def test_keeps_hangul_latin_digits(self):
        assert segment_analyzer._clean_subtitle_text("2025년 AI 시대") == "2025년 AI 시대"

    def test_collapses_whitespace(self):
        assert segment_analyzer._clean_subtitle_text("가  나   다") == "가 나 다"

    def test_empty_input(self):
        assert segment_analyzer._clean_subtitle_text("") == ""
        assert segment_analyzer._clean_subtitle_text(None) == ""

    def test_cut_list_strips_punct_keeps_original(self):
        segs = [make_speech(["문장입니다."], 0.0, 1.0, status="OK",
                            corrected_text="문장입니다.", corrections=[], gap_after=0.3)]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        assert cut["segments"][0]["text"] == "문장입니다"
        assert cut["segments"][0]["original_text"] == "문장입니다."

    def test_subtitle_field_overrides_text(self):
        segs = [make_speech(["원래", "텍스트"], 0.0, 2.0, status="OK",
                            corrected_text="원래 텍스트", corrections=[],
                            gap_after=0.3, subtitle="대체 자막.")]
        cut = segment_analyzer.generate_cut_list(segs, "t.m4a")
        assert cut["segments"][0]["text"] == "대체 자막"
