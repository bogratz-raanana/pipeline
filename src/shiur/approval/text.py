"""Plain-text tools for reading a reply: cut the quoted original away and detect a clear
"publish" instruction without relying on any AI.

Everything here is deliberately CAUTIOUS. When a sentence hedges, negates, asks a question,
talks about the past, or hands the task to someone else, it is not an instruction. A wrongly held
publish costs one clarification email; a wrongly accepted one puts a video in front of the public.
"""

from __future__ import annotations

import re
import unicodedata


def _clean(text: str) -> str:
    """Make text comparable: fold look-alike forms (full-width letters and so on) and drop the
    invisible characters that would otherwise split a word: direction marks that Hebrew mail
    clients add around names and dates, zero-width spaces and joiners, soft hyphens, and
    combining marks such as Hebrew vowel points (so "לֹא" is still "לא")."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Cf", "Mn"))


# A line our own emails contain; everything below it is the quoted original.
REPLY_MARKERS = ("---- reply above this line ----", "---- נא להשיב מעל שורה זו ----")

_QUOTE_HEADER = re.compile(
    r"(wrote|כתב|כתבה)\s*:\s*$"  # "On Mon, ... Bot <bot@x> wrote:"  /  "... כתב:"
    r"|^בתאריך .+:$"  # Hebrew Gmail: "בתאריך יום ב׳ ... מאת ...:"
    r"|^-{2,}\s*original message\s*-{2,}$"
    r"|^-{3,}\s*(forwarded message|הודעה שהועברה|הודעה מועברת)\s*-{3,}$"
    r"|^begin forwarded message\s*:?$"
    r"|^_{5,}$",
    re.IGNORECASE,
)
# Outlook-style header block: "From: ..." followed within three lines by Sent/To/Subject/Date.
_HEADER_START = re.compile(r"^(from|מאת)\s*:", re.IGNORECASE)
_HEADER_FOLLOW = re.compile(r"^(sent|date|to|cc|subject|נשלח|תאריך|אל|נושא)\s*:", re.IGNORECASE)

# Any mention of publishing at all (broad, includes "unpublish", "published", "פרסמתי", "פרסום").
PUBLISH_RE = re.compile(r"publish|go\s*live|פרסמ|פרסו?ם|לאוויר", re.IGNORECASE)

# Only an imperative counts as an instruction: "publish", "go live", "פרסם", "תפרסם", "פרסמו",
# "ופרסם", "תעלה לאוויר". Word boundaries exclude "unpublish", "republish", "publishing",
# "published", "פרסמתי" (I published), "אפרסם" (I will publish), "פורסם" (was published).
INSTRUCTION_RE = re.compile(
    r"(?<![a-z])(?:publish|go\s*live)(?![a-z])"
    # פרסם (final mem) or פרסמו; NOT פרסמתי (I published), which would need a different ending.
    r"|(?<![א-ת])ו?ת?פרס(?:ם|מו)(?![א-ת])"
    r"|(?<![א-ת])ת?על[הו]\s+לאוויר(?![א-ת])",
    re.IGNORECASE,
)

# Words that turn "publish" into something other than an instruction to do it now: negation,
# postponement, conditions, questions, modal wishes, the past, or someone else doing it.
_BLOCK_EN = frozenset(
    "not don't dont don’t do does did never no hold wait until unless if maybe perhaps after before yet "
    "later once when cancel stop without tomorrow myself i'll i’ll will won't wont should shall can could "
    "would may might whether how what why who avoid skip prevent already have has had was were been going "
    "gonna want need ought undo revert retract rollback".split()
)
_BLOCK_HE = frozenset(
    "לא אל בלי עדיין טרם אולי אם אחרי לפני עד בינתיים המתן המתינו חכה חכו תחכה בטל בטלו עצור מחר בעצמי "
    "אפרסם האם אפשר כדאי צריך מותר הימנע נמנע כבר רוצה תוכל יכול מה למה איך מתי מי".split()
)

# Words that say a particular item is NOT accepted ("Thumbnail no", "תמונה לא", "replace the title").
_NEGATIVE_EN = frozenset(
    "no not don't dont don’t nope never wrong bad redo replace change different another new fix worse ugly "
    "remove instead without poor blurry dark".split()
)
_NEGATIVE_HE = frozenset(
    "לא אל שגוי רע החלף תחליף שנה תשנה אחר אחרת חדש חדשה תתקן תקן במקום גרוע מכוער בלי טעות".split()
)

# How each item is named in a reply (substring match, so Hebrew prefixes such as ו and ה still work).
ITEM_WORDS = {
    "title": ("title", "כותרת", "כותרות"),
    "playlist": ("playlist", "פלייליסט", "פליליסט"),
    "thumbnail": ("thumbnail", "thumb", "image", "picture", "photo", "תמונ", "תצלום"),
    "description": ("description", "תיאור", "תאור"),
    "shorts": ("short", "שורט"),
    "trim": ("trim", "cut", "חיתוך", "חתיכ"),
}

_SENTENCE_SPLIT = re.compile(r"([.!?؟\n;]+)")
# Clauses end at punctuation, at "and"/"but", and before a Hebrew "and" attached to an item name
# ("כותרת 2 ותמונה לא": the ו of ותמונה starts a new clause).
_CLAUSE_SPLIT = re.compile(
    r"[.,;!?؟\n]+|\band\b|\bbut\b|\bאבל\b"
    r"|\s+(?=ו(?:כותר|פלייליס|פליליס|תמונ|תצלום|תיאור|תאור|שורט|חיתוך|חתיכ))",
    re.IGNORECASE,
)
_WORD = re.compile(r"[\w'’׳״]+")
# "title 2", "titles 2 or 3", "כותרת 2 ו-3", "option 1/2": the keyword plus the whole list of numbers.
_TITLE_NUMBER = re.compile(
    r"(?:titles?|options?|כותרת|כותרות|אפשרות|אפשרויות)\s*(?:number|no\.?|#|מספר)?\s*"
    r"(\d(?:\s*(?:or|and|/|,|-|\+|או|ו-?)\s*\d)*)",
    re.IGNORECASE,
)
# A small whole number standing on its own (not part of a time, a date or a longer number).
_LONE_NUMBER = re.compile(r"(?<![\w:./-])(\d{1,2})(?![\w:./-]|\d)")

_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK", "HEBREW", "ARABIC")


def _plain(line: str) -> str:
    return _clean(line).strip()


def normalize(text: str) -> str:
    """For comparing quotes with the reply: no direction marks, one space, lower case."""
    return re.sub(r"\s+", " ", _clean(text)).strip().lower()


def strip_quoted(body: str) -> str:
    """Keep only what the person newly wrote. Everything from the first quote header, forwarded
    message separator, Outlook header block, or our own 'reply above this line' marker is dropped,
    and so is every line quoted with '>'."""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []
    for index, line in enumerate(lines):
        plain = _plain(line)
        lowered = plain.lower()
        if any(marker in lowered for marker in REPLY_MARKERS):
            break
        if _QUOTE_HEADER.search(plain):
            break
        if _HEADER_START.match(plain) and any(_HEADER_FOLLOW.match(_plain(nxt)) for nxt in lines[index + 1 : index + 4]):
            break
        if plain.startswith(">") or lowered.startswith("&gt;"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def sentences(text: str) -> list[tuple[str, str]]:
    """(sentence, terminator) pairs; the terminator tells questions from statements."""
    parts = _SENTENCE_SPLIT.split(text)
    out = []
    for i in range(0, len(parts), 2):
        sentence = parts[i].strip()
        if sentence:
            out.append((sentence, parts[i + 1] if i + 1 < len(parts) else ""))
    return out


def _words(sentence: str) -> list[str]:
    return _WORD.findall(_clean(sentence).lower())


def _has_word(words: list[str], english: frozenset[str], hebrew: frozenset[str]) -> bool:
    for w in words:
        if w in english or w in hebrew:
            return True
        # Hebrew one-letter prefixes: ולא, שלא, ואם, שאם ...
        if len(w) > 2 and w[0] in "וש" and w[1:] in hebrew:
            return True
    return False


def has_mixed_script_word(text: str) -> bool:
    """A single word mixing alphabets (a Cyrillic 'о' inside "don't") may be disguising its
    meaning, so the whole reply is treated as unclear."""
    for word in _words(text):
        scripts = set()
        for ch in word:
            if ch.isalpha():
                name = unicodedata.name(ch, "")
                scripts.update(s for s in _SCRIPTS if name.startswith(s))
        if len(scripts) > 1:
            return True
    return False


def contains_publish_instruction(text: str) -> bool:
    """True only if the reply clearly tells us to publish and nothing in it says otherwise.

    EVERY sentence that mentions publishing must be a clean imperative (not a question, not
    negated, postponed, conditional, in the past, or about someone else), and at least one must
    be present. So "Publish. Actually, don't publish." is not an instruction."""
    if has_mixed_script_word(text):
        return False
    found = False
    for sentence, terminator in sentences(text):
        cleaned = _clean(sentence)
        if not PUBLISH_RE.search(cleaned):
            continue
        if "?" in terminator or "؟" in terminator or sentence.endswith("?"):
            return False
        if not INSTRUCTION_RE.search(cleaned) or _has_word(_words(sentence), _BLOCK_EN, _BLOCK_HE):
            return False
        found = True
    return found


def mentions_publishing(text: str) -> bool:
    return bool(PUBLISH_RE.search(_clean(text)))


def quote_mentions_item(quote: str, item: str) -> bool:
    """Does the quoted evidence actually name the item it is claimed to be about?"""
    cleaned = _clean(quote).lower()
    return any(word in cleaned for word in ITEM_WORDS[item])


def negative_item_mentions(text: str) -> set[str]:
    """Items the words themselves say are NOT accepted ("Thumbnail no", "תמונה לא"), found
    without the AI so that an AI that forgets a rejection cannot hide it."""
    negative: set[str] = set()
    for clause in _CLAUSE_SPLIT.split(text):
        cleaned = _clean(clause).lower()
        hits = [item for item, words in ITEM_WORDS.items() if any(w in cleaned for w in words)]
        if hits and _has_word(_WORD.findall(cleaned), _NEGATIVE_EN, _NEGATIVE_HE):
            negative.update(hits)
    return negative


def explicit_title_numbers(text: str) -> set[int]:
    """Every number the person wrote next to the word title/option (including lists such as
    "2 or 3"), for cross-checking the AI's choice."""
    found: set[int] = set()
    for group in _TITLE_NUMBER.findall(_clean(text)):
        found.update(int(n) for n in re.findall(r"\d", group))
    return found


def lone_numbers(text: str) -> set[int]:
    """Small numbers standing alone anywhere in the reply ("Title 2. Chapter 3 is wrong")."""
    return {int(n) for n in _LONE_NUMBER.findall(_clean(text))}
