# GO LIVE — Phase 14 checklist

Do the steps in order. `uv run shiur doctor` at any point shows what is still missing (it sends nothing and shows no secret).
Steps marked **[you]** can only be done by you (accounts, passwords); everything else is a command.

## 1. Accounts and keys  [you]
1. **Anthropic:** console.anthropic.com → API keys → create a key; set a **monthly spend limit**.
2. **Bot Gmail account:** create a new Gmail address for the system; turn on 2-step verification.
3. **Google Cloud project** (signed in as any account you control):
   - enable **YouTube Data API v3** and **Gmail API**;
   - OAuth consent screen: type **External**, scopes `youtube.upload`, `youtube.force-ssl`, `gmail.send`, `gmail.readonly`, `gmail.modify`;
     add the channel account and the bot account as test users, then set the publishing status to **In production** (do not submit for verification);
   - Credentials → Create OAuth client ID → **Desktop app** → download the JSON (`client_secret_....json`).
4. Confirm the YouTube channel is phone-verified (custom thumbnails need it).

## 2. Store the keys  (nothing is written to a file; Windows Credential Manager)
```
uv add anthropic                              # the Claude library (not installed until now)
uv run shiur secrets anthropic                # paste the key (not shown)
uv run shiur secrets google-client C:\path\client_secret_....json
uv run shiur auth youtube                     # browser: sign in as the CHANNEL account
uv run shiur auth gmail                       # browser: sign in as the BOT Gmail account
uv run shiur secrets status
```
Expect an "unverified app" warning once per account: Advanced → continue.

## 3. Configure  (`config.toml`, copy from `config.example.toml`)
- `[mail]`: `sender` = the bot address, `to` = your address (the only one whose replies are obeyed), `message_id_domain` = `gmail.com`, `trusted_authserv = "mx.google.com"`.
- `[source] device_folder`: until the iPhone reader exists, a folder that plays the phone. `catalog_path`, `style_guide_path`.
- `[edit] intro_path`, `outro_path`, `logo_path` and the logo position.
- Then `uv run shiur doctor` until it says "Ready".

## 4. Channel data
```
uv run python tools\build_style_guide.py ...  # see its header
uv run shiur learn PAST_TITLES.txt --catalog catalog.json --check   # teaches the playlist guess and measures it
```
`catalog.json` (rabbis, series, playlists) is written once by hand or from the channel, then reviewed by you. `tools/build_catalog.py` does not exist yet.

## 5. Things to confirm on the first real run  (they cannot be known without the accounts)
- Gmail keeps the `Message-ID` header we send (the once-only send and `has()` rely on it).
- The first `Authentication-Results` header of a received mail is the one Google added (reply authentication).
- A private upload really is private; a custom thumbnail is accepted; the playlist add works.
- A reply "Title 1, publish" from your address is applied; the same text from another address is ignored.

## 6. Windows
`tools\install_task.ps1` (the service starts at logon), power settings per `PLAN.md` section 5 item 11, reboot, check `shiur status`.
Start the service by hand first: `uv run shiur service --production` and watch the log in `<data folder>\logs`.

## 7. Three supervised lessons
Film a short test lesson, plug the phone in (or drop the file in the folder), watch it arrive, read the approval email, reply, check the video on YouTube. Do it three times, once with a rejected title, once with a rejected cut. The pipeline deletes nothing.

## 8. Cloud transcription with Google Speech-to-Text  [you]  (optional; Phase 16)
Everything works with the local engine; do this only to use `engine = "google"`. Use the SAME Google Cloud project as YouTube and Gmail.
1. **Billing:** connect a billing account to the project (Billing, Link a billing account).
2. **APIs:** enable "Cloud Speech-to-Text API" and "Cloud Storage" (APIs & Services, Library).
3. **Bucket:** Cloud Storage, Create. Name it (for example `shiur-stt-<random>`), location type **Multi-region, `eu`** (to match `location = "eu"`), class Standard, access "Uniform", **block public access**.
4. **Lifecycle rule** (bucket, Lifecycle, Add a rule): action Delete object, condition Age 1 day. The pipeline deletes each file itself right after use; this is the safety net.
5. **Budget alert:** Billing, Budgets & alerts, Create budget, for example $10 a month with alerts at 50%, 90% and 100%. An alert does not stop spending; it only tells you.
6. **Sign-in:** OAuth consent screen, Audience: if it says "Testing", every Google sign-in (YouTube, Gmail, this one) expires after 7 days; "In production" avoids that (an "unverified app" warning is normal for a personal app). Data access: add the scope `.../auth/cloud-platform`.
7. `uv run shiur auth gcloud` (a browser opens: sign in as the account that owns the project).
8. In `config.toml`: `[transcribe] engine = "google"` and fill in `[transcribe.google]` (`project_id`, `bucket`).
9. `uv run shiur doctor --online` must show the bucket and "Google Speech-to-Text ... answered" (one second of silence, a fraction of a cent).
10. Restart the service (`Stop-ScheduledTask` / `Start-ScheduledTask` for `ShiurPipeline`) when no step is running.
To compare the two engines on one lesson: `uv run shiur transcribe "<video>" --engine local` and `--engine google`, then `uv run python tools/compare_transcripts.py <local.json> <google.json>`.
Note: Hebrew in chirp_3 is Preview (Google may change it); a lesson is sent to Google as audio only, and each piece is deleted from the bucket after use.

## Not built yet
The iPhone reader (`ingest/afc_device.py`; needs the Phase 0 spike on the real phone and the Apple Devices app), and `tools/build_catalog.py`.
