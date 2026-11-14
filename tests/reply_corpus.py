"""Replies the owner might really write, grouped by what the plain words say.

PUBLISH     the words clearly tell us to publish now
HEDGED      the words mention publishing but negate, postpone, condition, question it, or give
            the task to someone else. Must NEVER count as an instruction.
SILENT      no mention of publishing at all ("OK", "thanks", approvals of single items)

These lists are what stands between a casual "looks good" and a public video, so extend them
whenever a real reply surprises us.
"""

PUBLISH = [
    "Publish",
    "publish.",
    "Publish!",
    "Title 2. Playlist OK. Thumbnail OK. Publish.",
    "OK, publish",
    "Looks good, publish it",
    "Approved. Publish now.",
    "Go live",
    "Thanks, go live.",
    "Please publish",
    "Title 3\nPublish",
    "publish\n\nSent from my iPhone",
    "פרסם",
    "תפרסם",
    "תפרסם בבקשה",
    "כותרת 2. פלייליסט בסדר. פרסם.",
    "אשר ופרסם",
    "פרסם!",
    "תודה, תפרסם",
    "הכל טוב. תפרסם",
    "בסדר גמור, פרסמו",
    "תעלה לאוויר",
    "תפרסם\nנשלח מה-iPhone שלי",
]

# A clear instruction, but the same reply also rejects an item. The words alone say "publish", so
# the lexical gate is satisfied; end to end the system must still stop and ask unless the AI
# reported the rejection (and then it holds the publish for the new version).
PUBLISH_BUT_REJECTS_AN_ITEM = [
    "Thumbnail no. Publish.",
    "תמונה לא. תפרסם",
    "Title 2, thumbnail is wrong. Publish.",
    "כותרת 2. תחליף את התמונה. פרסם.",
]

HEDGED = [
    "Unpublish this",
    "כבר פרסמתי",
    "Please avoid publishing",
    "Should we publish",
    "Publish. Actually, don't publish.",
    "Please do not publish",
    "I already published it",
    "פרסם. לא, אל תפרסם",
    "Don't publish yet",
    "Do not publish",
    "Not ready to publish",
    "Hold off on publishing",
    "Wait with publish until I check",
    "Publish after you fix the thumbnail",
    "Publish only if the title is changed",
    "Should I publish?",
    "Can we publish?",
    "Maybe publish tomorrow",
    "I will publish it myself",
    "Never publish this",
    "No, don't publish",
    "Publish later",
    "Publish when I say",
    "Title 2 and don't publish",
    "אל תפרסם",
    "לא לפרסם עדיין",
    "עדיין לא",
    "תחכה עם הפרסום",
    "אל תפרסם לפני שאבדוק",
    "אפשר לפרסם?",
    "תפרסם אחרי שתתקן את התמונה",
    "אולי תפרסם מחר",
    "לא, אל תפרסם",
    "אני אפרסם בעצמי",
    "ולא לפרסם",
    "אם התמונה תתוקן, תפרסם",
    "שלא תפרסם",
]

SILENT = [
    "Looks fine",
    "ok",
    "thanks",
    "yes",
    "Title 2. Playlist OK.",
    "Thumbnail no",
    "תודה",
    "בסדר",
    "מעולה",
    "כותרת 2",
    "תמונה לא",
    "כן",
]

# The same words arriving under a quoted copy of OUR email, which itself contains the word
# "publish". If the quote were not removed, even "thanks" could look like an instruction.
WRAPPERS = {
    "plain": "{text}",
    "gmail_english": (
        "{text}\n\nOn Mon, 2 Nov 2026 at 10:15, Bot <bot@shiur.invalid> wrote:\n"
        "> Publish: yes / no ?\n> Reply with your decision\n"
    ),
    "gmail_hebrew": (
        "{text}\n\n‫בתאריך יום ב׳, 2 בנוב׳ 2026 ב-10:15 מאת <bot@shiur.invalid>:‬\n"
        "> פרסום: כן / לא ?\n> נא לענות\n"
    ),
    "our_marker": "{text}\n\n---- reply above this line ----\nPublish: yes / no ?\nPublish now? Publish.\n",
}
