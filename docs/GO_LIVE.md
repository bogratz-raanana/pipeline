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

## Not built yet
The iPhone reader (`ingest/afc_device.py`; needs the Phase 0 spike on the real phone and the Apple Devices app), and `tools/build_catalog.py`.
