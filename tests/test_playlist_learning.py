from shiur.metadata.playlist_learning import predict_playlist, tokens

PLAYLISTS = {"H": "הלכה", "G": "גמרא", "P": "פרשת שבוע", "M": "מוסר"}
HINTS = {"G": ["מסכת ברכות"], "H": ["הלכות שבת"]}
HISTORY = [
    ("הלכות שבת פרק ראשון", "H"), ("הלכות שבת: מלאכת בורר", "H"), ("הלכות תפילה בציבור", "H"),
    ("מסכת ברכות דף ג", "G"), ("מסכת ברכות דף ד: מי שמתו מוטל לפניו", "G"), ("מסכת סוכה דף ט", "G"),
    ("פרשת וישלח: יעקב ועשיו", "P"), ("פרשת וירא - אברהם והמלאכים", "P"),
    ("בחינת מוסיף והולך", "M"),
]


def predict(title, history=HISTORY, **kw):
    return predict_playlist(title, history, PLAYLISTS, HINTS, **kw)


def test_hebrew_words_are_normalised():
    assert tokens("הַלָּכוֹת שַׁבָּת") == tokens("הלכות שבת")  # vowel marks do not matter
    assert tokens("צה\"ל") == tokens("צהל")  # quotes do not matter
    assert "הרב" not in tokens("הרב כהן") and "של" not in tokens("דבר של תורה")
    assert tokens("הברכות") == tokens("ברכות")  # the article ה is dropped


def test_a_title_like_earlier_ones_gets_their_playlist():
    for title, expected in [
        ("הלכות שבת: הוצאה מרשות לרשות", "H"),
        ("מסכת ברכות דף ה", "G"),
        ("פרשת תולדות: יצחק ורבקה", "P"),
        ("בחינת מוסיף והולך בחנוכה", "M"),
    ]:
        p = predict(title)
        assert (p.playlist_id, p.reason) == (expected, "ok"), (title, p)


def test_it_explains_itself_with_the_earlier_titles_it_relied_on():
    p = predict("הלכות שבת: הוצאה")
    assert p.similar and all(pid == "H" for _t, pid, _s in p.similar)
    assert p.similar[0][0].startswith("הלכות שבת")


def test_series_and_playlist_names_work_before_any_history():
    assert predict("מסכת ברכות דף ז", history=[]).playlist_id == "G"  # the series name alone
    assert predict("שיעור בגמרא", history=[]).playlist_id == "G"  # the playlist's own name


def test_unknown_subject_gives_no_suggestion_instead_of_a_guess():
    p = predict("תכנון פיננסי לעסקים קטנים")
    assert (p.playlist_id, p.reason) == (None, "no_evidence")
    assert predict("").playlist_id is None and predict("!!! 123").playlist_id is None


def test_a_tie_between_playlists_gives_no_suggestion():
    history = [("שבת בבית המדרש", "H"), ("שבת בבית המדרש", "G")]
    p = predict_playlist("שבת בבית המדרש", history, {"H": "x", "G": "y"})
    assert (p.playlist_id, p.reason) == (None, "ambiguous")


def test_it_only_ever_chooses_from_the_closed_list():
    history = HISTORY + [("הלכות מיוחדות", "DELETED")]
    p = predict("הלכות מיוחדות", history=history)
    assert p.playlist_id in (None, "H", "G", "P", "M") and p.playlist_id != "DELETED"
    assert predict_playlist("כלום", HISTORY, {}).reason == "no_playlists"


def test_it_learns_a_new_subject_from_one_example():
    assert predict("דיני אבלות: קריעה").playlist_id is None
    learned = HISTORY + [("דיני אבלות: שבעה", "H")]
    p = predict("דיני אבלות: קריעה", history=learned)
    assert (p.playlist_id, p.reason) == ("H", "ok")


def test_more_examples_make_it_more_confident():
    few = predict("מסכת ברכות דף ה", history=[("מסכת ברכות דף ג", "G")])
    many = predict("מסכת ברכות דף ה", history=HISTORY)
    assert few.playlist_id == many.playlist_id == "G" and many.confidence >= few.confidence


def test_related_word_forms_still_match():
    # "ברכה" in the title, "ברכות" in the history: the shared root is noticed (it is listed as similar),
    # but one related word alone is weak evidence, so it does not make a suggestion by itself
    p = predict_playlist("ברכה על פירות", [("מסכת ברכות פרק שישי", "G"), ("הלכות שבת", "H")], PLAYLISTS)
    assert p.similar and p.similar[0][1] == "G" and p.playlist_id in (None, "G")
    # two related words together are enough
    p = predict_playlist("ברכה והברכות על פירות", [("ברכות הנהנין: ברכה על פירות", "G"), ("הלכות שבת", "H")], PLAYLISTS)
    assert p.playlist_id == "G"


def test_self_check_measures_how_well_past_titles_would_have_been_guessed():
    from shiur.metadata.playlist_learning import evaluate

    result = evaluate(HISTORY, PLAYLISTS, HINTS)
    assert result.total == len(HISTORY) == result.right + result.wrong + result.none
    assert result.wrong == 0 and result.right >= 4  # on this tidy sample it is right whenever it speaks
    assert result.precision == 1.0
    assert evaluate([], PLAYLISTS).precision == 0.0
    # a confusing history is reported as confusing: titles identical but in different playlists
    messy = [("שבת בבית המדרש", "H"), ("שבת בבית המדרש", "G")] * 3
    assert evaluate(messy, {"H": "x", "G": "y"}).right <= 2
