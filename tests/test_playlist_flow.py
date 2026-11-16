"""The owner chooses the title; the playlist is worked out from it, confirmed, and remembered."""

from email import message_from_bytes, policy as email_policy

from shiur.mail import compose as C
from test_reply_flow import entry, raw, ready
from test_reply_flow import run as _run

PLAYLISTS = {"PL-GEMARA": "שיעורי גמרא", "PL-HALACHA": "שיעורי הלכה"}
ADDR = C.Addresses("bot@x.invalid", "owner@x.invalid")


def run(ctx, lesson, _body, *, mid, answer):
    """A reply whose text really contains the words the AI quotes (the policy checks that)."""
    body = ". ".join(e["quote"] for e in answer["items"].values())
    return _run(ctx, lesson, body, mid=mid, answer=answer)


def without_playlist(ctx, lesson):
    """What a skipped transcription leaves: placeholder titles and no playlist offered."""
    offered = dict(ctx.db.get_lesson(lesson.id).data["offered"])
    offered.update(playlist_id=None, playlists=PLAYLISTS, playlist_hints={"PL-HALACHA": ["הלכות שבת"]})
    ctx.db.set_lesson_data(lesson.code, {"offered": offered})
    return ctx.db.get_lesson(lesson.id)


def custom_title(title):
    return raw({"title": entry("change", f"כותרת משלי: {title}", value=title)})


def test_a_title_the_owner_wrote_gets_a_playlist_suggested_from_the_title(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    ctx.db.record_title_choice("old-1", "הלכות שבת: מלאכת בורר", "PL-HALACHA")
    ctx.db.record_title_choice("old-2", "פרק א בגמרא", "PL-GEMARA")

    result, _ = run(ctx, lesson, "כותרת משלי: הלכות שבת: מלאכת הוצאה", mid="<r1@mail>",
                    answer=custom_title("הלכות שבת: מלאכת הוצאה"))
    assert result.status == "applied"
    playlist_id, confidence, similar = result.suggestion
    assert playlist_id == "PL-HALACHA" and confidence > 0 and similar == ("הלכות שבת: מלאכת בורר",)

    after = ctx.db.get_lesson(lesson.id)
    assert after.chosen_title == "הלכות שבת: מלאכת הוצאה"
    assert after.playlist_id is None  # only suggested: it is not the playlist until the owner confirms
    assert "playlist" not in after.data["approved"]
    assert after.data["offered"]["playlist_id"] == "PL-HALACHA"
    assert after.data["playlist_suggestion"]["playlist_id"] == "PL-HALACHA"


def test_the_confirmation_email_tells_the_owner_what_was_suggested_and_why(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    ctx.db.record_title_choice("old-1", "הלכות שבת: מלאכת בורר", "PL-HALACHA")
    result, _ = run(ctx, lesson, "x", mid="<r1@mail>", answer=custom_title("הלכות שבת: מלאכת הוצאה"))
    msg = C.compose_confirmation(lesson.code, "ש", result, ADDR, reply_message_id="<r1@mail>", playlists=PLAYLISTS)
    text = message_from_bytes(msg.as_bytes(), policy=email_policy.default).get_body(("plain",)).get_content()
    assert "שיעורי הלכה" in text and "הלכות שבת: מלאכת בורר" in text and "פלייליסט בסדר" in text


def test_confirming_the_suggestion_sets_the_playlist_and_teaches_the_system(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    run(ctx, lesson, "x", mid="<r1@mail>", answer=custom_title("הלכות שבת: מלאכת הוצאה"))
    assert ("הלכות שבת: מלאכת הוצאה", "PL-HALACHA") not in ctx.db.title_history()  # not yet: unconfirmed

    result, _ = run(ctx, lesson, "פלייליסט בסדר", mid="<r2@mail>",
                    answer=raw({"playlist": entry("approve", "פלייליסט בסדר")}))
    assert result.status == "applied"
    assert ctx.db.get_lesson(lesson.id).playlist_id == "PL-HALACHA"
    assert ("הלכות שבת: מלאכת הוצאה", "PL-HALACHA") in ctx.db.title_history()  # now it has learned


def test_naming_a_different_playlist_is_what_gets_learned(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    ctx.db.record_title_choice("old-1", "הלכות שבת: מלאכת בורר", "PL-HALACHA")
    run(ctx, lesson, "x", mid="<r1@mail>", answer=custom_title("הלכות שבת: מלאכת הוצאה"))
    run(ctx, lesson, "פלייליסט: שיעורי גמרא", mid="<r2@mail>",
        answer=raw({"playlist": entry("change", "פלייליסט: שיעורי גמרא", value="שיעורי גמרא")}))
    assert ctx.db.get_lesson(lesson.id).playlist_id == "PL-GEMARA"
    assert ("הלכות שבת: מלאכת הוצאה", "PL-GEMARA") in ctx.db.title_history()  # the owner's word beats the guess


def test_an_unrelated_title_gets_no_suggestion_and_no_guess(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    ctx.db.record_title_choice("old-1", "הלכות שבת: מלאכת בורר", "PL-HALACHA")
    result, _ = run(ctx, lesson, "x", mid="<r1@mail>", answer=custom_title("חנוכה ומסירות נפש"))
    assert result.status == "applied" and result.suggestion is None
    assert ctx.db.get_lesson(lesson.id).data["offered"]["playlist_id"] is None


def test_it_never_overrides_a_playlist_that_was_already_offered(ctx):
    lesson, _ = ready(ctx)  # the fake offer already suggests PL-GEMARA
    ctx.db.record_title_choice("old-1", "הלכות שבת: מלאכת בורר", "PL-HALACHA")
    result, _ = run(ctx, lesson, "x", mid="<r1@mail>", answer=custom_title("הלכות שבת: מלאכת הוצאה"))
    assert result.suggestion is None
    assert ctx.db.get_lesson(lesson.id).data["offered"]["playlist_id"] == "PL-GEMARA"


def test_choosing_one_of_the_offered_titles_makes_no_suggestion(ctx):
    lesson, _ = ready(ctx)
    without_playlist(ctx, lesson)
    result, _ = run(ctx, lesson, "x", mid="<r1@mail>",
                    answer=raw({"title": entry("approve", "Title 2", choice=2)}))
    assert result.suggestion is None


def test_nothing_is_learned_until_both_title_and_playlist_are_confirmed(ctx):
    lesson, _ = ready(ctx)
    before = list(ctx.db.title_history())
    run(ctx, lesson, "x", mid="<r1@mail>", answer=raw({"title": entry("approve", "Title 2", choice=2)}))
    assert ctx.db.title_history() == before
    run(ctx, lesson, "x", mid="<r2@mail>", answer=raw({"playlist": entry("approve", "Playlist OK")}))
    assert ("כותרת שנייה", "PL-GEMARA") in ctx.db.title_history()


def test_a_reply_processed_twice_does_not_learn_twice(ctx):
    lesson, _ = ready(ctx)
    answer = raw({"title": entry("approve", "Title 2", choice=2), "playlist": entry("approve", "Playlist OK")})
    run(ctx, lesson, "x", mid="<r1@mail>", answer=answer)
    run(ctx, lesson, "x", mid="<r1@mail>", answer=answer)  # the same email again
    assert ctx.db.title_history().count(("כותרת שנייה", "PL-GEMARA")) == 1


def test_a_later_choice_for_the_same_lesson_replaces_the_earlier_one(ctx):
    ctx.db.record_title_choice("BM-1", "כותרת ישנה", "PL-HALACHA")
    ctx.db.record_title_choice("BM-1", "כותרת חדשה", "PL-GEMARA")
    assert ctx.db.title_history() == [("כותרת חדשה", "PL-GEMARA")]
    assert ctx.db.title_history_counts() == {"PL-GEMARA": 1}


def test_learn_command_teaches_from_a_list_of_past_titles(tmp_path, capsys):
    import json

    from shiur import cli
    from shiur.db import Database
    from shiur.metadata.playlist_learning import predict_playlist

    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "rabbis": [], "series": [],
        "playlists": [{"id": "PL-GEMARA", "name": "שיעורי גמרא"}, {"id": "PL-HALACHA", "name": "שיעורי הלכה"}],
    }), encoding="utf-8")
    titles = tmp_path / "titles.txt"
    titles.write_text(
        "\ufeffהלכות שבת: מלאכת בורר\tשיעורי הלכה\n"
        "הלכות שבת: מלאכת כותב\tPL-HALACHA\n"      # the id works too
        "מסכת ברכות דף ג\tשיעורי גמרא\n"
        "\n"
        "משהו בלי פלייליסט מוכר\tאין כזה\n"
        "שורה בלי טאב\n",
        encoding="utf-8",
    )
    args = ["--data-dir", str(tmp_path / "d"), "learn", str(titles), "--catalog", str(catalog)]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Learned from 3 title(s)." in out and "Skipped 2 line(s)" in out
    assert "שיעורי הלכה: 2" in out and "שיעורי גמרא: 1" in out

    assert cli.main(args) == 0  # again: the same lines, nothing duplicated
    capsys.readouterr()
    db = Database(tmp_path / "d" / "state.db")
    assert len(db.title_history()) == 3
    guess = predict_playlist("הלכות שבת: מלאכת הוצאה", db.title_history(),
                             {"PL-GEMARA": "שיעורי גמרא", "PL-HALACHA": "שיעורי הלכה"})
    assert guess.playlist_id == "PL-HALACHA"  # what it learned changes what it suggests
    db.close()

    assert cli.main(["--data-dir", str(tmp_path / "d"), "learn", "--catalog", str(catalog)]) == 0  # just show
    assert "שיעורי הלכה: 2" in capsys.readouterr().out
