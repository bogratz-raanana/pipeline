import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("compare_transcripts", Path(__file__).parent.parent / "tools" / "compare_transcripts.py")
cmp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmp)


def transcript(engine, text, gap=1.0):
    return {"engine": engine, "model": "m", "language": "he", "duration": 600.0, "segments": [
        {"start": 1.0, "end": 3.0, "text": text, "words": [
            {"start": 1.0, "end": 2.0, "word": "a"}, {"start": 2.0 + gap, "end": 3.0 + gap, "word": "b"}]},
        {"start": 400.0, "end": 401.0, "text": "late", "words": []}]}


def test_terms_pauses_and_the_opening_minutes_are_compared():
    a, b = transcript("local", "הרב מיטלמן אמר", gap=0.1), transcript("google", "הרב מיטלמן ומיטלמן", gap=1.0)
    assert cmp.pauses(a) == 0 and cmp.pauses(b) == 1
    assert cmp.term_counts(cmp.full_text(a), ["מיטלמן", "שואקה"]) == {"מיטלמן": 1, "שואקה": 0}
    assert cmp.term_counts(cmp.full_text(b), ["מיטלמן"]) == {"מיטלמן": 2}
    assert cmp.first_minutes(a, 3) == "הרב מיטלמן אמר" and "late" in cmp.first_minutes(a, 10)
    assert cmp.glossary("הרב מיטלמן, הרב שואקה; בית הלוי.") == ["הרב מיטלמן", "הרב שואקה", "בית הלוי"]


def test_the_report_has_every_part():
    lines = cmp.report(transcript("local", "x"), transcript("google", "y"), ["x"], 3, 0.016)
    text = "\n".join(lines)
    assert "engine local" in text and "engine google" in text and "total: 1 / 0" in text
    assert "cost at 0.016 per minute: 0.16" in text and "the first 3 minutes, B" in text
