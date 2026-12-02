# The review page

A static page (`index.html`, `page.js`, `logic.js`, no libraries, no outside requests) that the
approval email links to. It shows the lesson, lets the owner decide item by item, and hands the
decisions back as a ready-made reply email.

## How it works

- The email's link is `<page url>#z.<payload>`. The payload (title suggestions, playlists, description,
  Shorts, trim, a one-time code) is JSON, raw-deflated, base64url (`src/shiur/review/payload.py`).
  Everything after `#` stays in the browser: the server that hosts the page never sees a lesson.
- The page writes the reply in the plain Hebrew the system already reads (`כותרת 2. פלייליסט בסדר. פרסם.`),
  plus a last line `קוד אישור: <32 hex>`, and opens it as a `mailto:` message. The owner presses send.
- A mail started from a link is not a threaded reply, so the system accepts it by that code instead
  (`reply_token_in` / `pre_checks` in `src/shiur/approval/policy.py`). The sender must still be the owner's
  address and the mail must still pass DMARC. The code is derived from a secret kept on the PC, differs per
  email version, and an older version's code is refused.
- Publishing is never implied: the reply contains `פרסם.` only when the owner switches "לפרסם עכשיו" on.

## Security notes (independent review 2026-12-02)

- The code only ties a reply to its email; it is not a credential. Every reply still needs the owner's address
  and a DMARC pass, checked before the code. A code is accepted only on a NEW mail (no In-Reply-To), only
  when exactly one code is in the new text, and only if it is the code of the LATEST approval email (an email
  sent without a link counts as "no valid code", so an older page reply is refused).
- Everything from the link is put on the page as text; the video link is limited to youtube.com / youtu.be;
  the page refuses a link whose code, recipient or subject is not well formed (a crafted link cannot add
  recipients or headers). Not prevented: a crafted link can still name another single recipient, which is why
  the address is shown right above the send button. Without the real, current code such a mail does nothing.
- `_headers` (Netlify) adds `frame-ancestors 'none'`, `X-Frame-Options: DENY`, a CSP header and no-referrer.
  Choices are remembered per link in this browser only, and "publish" is never remembered.

## Hosting it

Any static host works (GitHub Pages, Netlify, Cloudflare Pages). Upload this folder as it is, then put the
address in `config.toml`:

    [mail]
    review_page_url = "https://<host>/review/"

Without that line the email has no link and works as before. The page holds no secrets and no lesson data,
so it can be public. The files must be served as they are (`script-src 'self'` in the page's policy).

## Trying it locally

    cd web/review && python -m http.server 8765
    # open http://127.0.0.1:8765/index.html#<fragment of a real link>

`node --test` is not used; the page's logic is tested from `tests/test_review_page.py` (needs Node).
