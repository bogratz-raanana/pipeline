"""The channel's way of writing titles and descriptions, sent to the AI with every request.

`STYLE_GUIDE.md` holds the rules and real examples. Until the live channel is read (Phase 14) it
is built from a pasted list of past titles, one per line: the guide then has the owner's real
titles as examples, and the AI imitates them.
"""

from __future__ import annotations

from pathlib import Path

DEFAULT_RULES = """\
- Write in natural, polished Hebrew, the way the channel's owner writes. No hype, no clickbait, no emoji.
- A title says what the lesson is about, concretely (the topic, the source or the question), in one line.
- Imitate the length, punctuation and wording of the example titles below.
- The description opens with two or three sentences on what the lesson covers, then stops. No hashtags, no links, no repeated title.
"""


def build_style_guide(titles: list[str], rules: str = DEFAULT_RULES) -> str:
    clean = [" ".join(t.split()) for t in titles if t.strip()]
    if not clean:
        raise ValueError("a style guide needs at least one example title")
    avg = sum(len(t) for t in clean) / len(clean)
    examples = "\n".join(f"- {t}" for t in clean)
    return (
        f"# Style guide\n\n## Rules\n{rules}\n"
        f"## Real titles from the channel ({len(clean)}; average length {avg:.0f} characters)\n{examples}\n"
    )


def load_style_guide(path: Path | None) -> str:
    """The guide's text, or the default rules alone when the file does not exist yet."""
    if path is not None and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8")
    return f"# Style guide\n\n## Rules\n{DEFAULT_RULES}"
