"""Cutting a long recording at pauses (the pure parts; FFmpeg itself is tried by hand)."""

import pytest

from shiur.transcribe.silence import parse_silences, plan_pieces

LOG = """\
[silencedetect @ 000001] silence_start: 12.5
[silencedetect @ 000001] silence_end: 13.7 | silence_duration: 1.2
[silencedetect @ 000001] silence_start: 40
[silencedetect @ 000001] silence_end: 41.5 | silence_duration: 1.5
[silencedetect @ 000001] silence_start: 99.0
"""


def test_the_silencedetect_log_becomes_pairs_and_an_open_pause_runs_to_the_end():
    assert parse_silences(LOG, 100.0) == [(12.5, 13.7), (40.0, 41.5), (99.0, 100.0)]
    assert parse_silences("", 10.0) == []


def test_pieces_cover_everything_and_cut_in_a_pause_below_the_limit():
    pieces = plan_pieces(100.0, [(40.0, 42.0), (88.0, 90.0)], max_s=50.0)
    assert pieces == [(0.0, 41.0), (41.0, 89.0), (89.0, 100.0)]  # the middle of the pause nearest below the limit
    assert pieces[0][0] == 0.0 and pieces[-1][1] == 100.0
    assert all(b - a <= 50.0 for a, b in pieces)
    assert all(pieces[i][1] == pieces[i + 1][0] for i in range(len(pieces) - 1))  # no gap, no overlap


def test_without_a_pause_in_reach_the_cut_is_hard_at_the_limit():
    assert plan_pieces(130.0, [(5.0, 6.0)], max_s=50.0, window_s=10.0) == [(0.0, 50.0), (50.0, 100.0), (100.0, 130.0)]


def test_a_short_recording_is_one_piece():
    assert plan_pieces(30.0, [(10.0, 11.0)], max_s=50.0) == [(0.0, 30.0)]


def test_every_piece_respects_the_limit_on_a_long_lesson():
    silences = [(i * 37.0, i * 37.0 + 0.8) for i in range(1, 80)]
    pieces = plan_pieces(2900.0, silences, max_s=900.0)
    assert all(b - a <= 900.0 for a, b in pieces) and len(pieces) >= 4


def test_a_limit_of_zero_is_refused():
    with pytest.raises(ValueError):
        plan_pieces(10.0, [], max_s=0)
