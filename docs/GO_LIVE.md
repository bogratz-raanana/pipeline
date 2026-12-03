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

## 9. The iPhone on a USB cable  [you]  (Phase 2; built 2026-12-02, never tried on a real phone)
The reader (`ingest/afc_device.py`) is read-only: it lists `/DCIM`, copies a video from a byte offset, and never writes, renames or deletes anything on the phone.
1. **Apple's driver:** install the "Apple Devices" app from the Microsoft Store (it brings the USB service the library talks to). Ask before installing it on the beit midrash PC.
2. `uv sync --group phase0` (installs `pymobiledevice3`; already present on the development PC).
3. Plug the phone in, unlock it, tap **Trust** and enter its passcode. A locked or untrusted phone is only a toast ("האייפון נעול"); nothing fails.
4. **First real run:** `uv run python tools/spike_afc.py` (lists the videos and shows the iOS version), then `--copy --limit-mb 300` and again `--copy` (it must resume, not restart), and once with the phone locked. Read the report it saves.
5. In `config.toml`: `[source] device = "iphone"` (and `phone_udid` to pin one phone). `uv run shiur doctor` should say "iPhone plugged in right now: yes".
6. Restart the service when no step is running. Then record a short test video, and watch the log: connection, copy, filter.
Things only the first real run can show: that the file the phone gives is the original (not a re-encoded copy), the copy speed (a 3.6 GB lesson), what a locked phone raises, and how Live Photo clips (short `.MOV` files in `/DCIM`) look to the lesson filter (they should be rejected as "not a lesson").

## 10. Moving to another PC (the beit midrash)  [you]
**Short way (keys included):** on the old PC, `git pull`, then `powershell -ExecutionPolicy Bypass -File tools\move_out.ps1`.
It asks before each step, stops and disables the service task, and writes one file `transfer\shiur-move-<date>.pack`,
sealed with a passphrase you choose (AES-256-GCM, scrypt): config, catalog, style guide, assets, the database if you
say so, and the keys and sign-ins. Sealed, it may travel by cloud drive or email; never send the passphrase with it.
On the new PC: put the file in the project folder and run `uv run shiur unpack-setup transfer\<file>` (asks for the
passphrase; stores the keys in that PC's Credential Manager; keeps what is already there unless `--force`). Then step 6.

**Long way (no keys in the pack):**
1. **Old PC:** stop the service (`schtasks /End /TN ShiurPipeline`) and keep it stopped: two PCs must never read the same mailbox and phone.
2. **Old PC:** `uv run shiur pack-setup setup.zip` (add `--with-state` to take the database too: lessons, what it learned from your titles, the secret behind the review-page codes; without it the new PC starts empty, so give it another `[lessons] code_prefix`). Carry the zip on a USB stick, not by email: it holds addresses and titles.
3. **New PC:** install Git, `uv`, FFmpeg (full build with `ffprobe`) and Apple Devices (ask before each install), then `git clone` the repository and `uv sync --group phase0`.
4. In the project folder: `uv run shiur unpack-setup setup.zip` (it never overwrites what is there without `--force`; the database goes to the data folder only if that PC has none).
5. The keys and sign-ins do not travel (Windows Credential Manager belongs to that Windows user; use a dedicated user with a password): `uv run shiur secrets anthropic`, `shiur secrets google-client FILE`, `shiur auth youtube`, `shiur auth gmail`, `shiur auth gcloud`.
6. `uv run shiur doctor --online` until it says Ready, then section 6 (the task at logon, power settings, reboot) and section 9 (the phone).
The review page is on the web (Netlify), so it needs nothing on the new PC.

## Not built yet
`tools/build_catalog.py`.
