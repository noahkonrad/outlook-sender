# NSS Outlook Desk — temporary GitHub Pages dashboard

This package has two parts:

- `outlook-dashboard/` — static website files to upload to your GitHub Pages repository.
- `bot-bridge/` — a small local API service that runs on the same PC as your existing Discord bot.

The GitHub page does **not** connect directly to Discord. It calls the authenticated local bridge through an HTTPS Cloudflare Tunnel. The bridge uses your existing Base44 server registry to find eligible servers and posts a distinct `NSS OUTLOOK` embed to each server's configured notification channel.

## Important separation

The bridge uses its own `outlooks.db`. It does not read from or write to the existing NWS warning pending queue, acknowledgement route, or delivery database. Do not merge this into the warning worker.

## 1. Publish the website

1. Copy the contents of `outlook-dashboard/` into a folder in your website GitHub repository, for example `outlook-dashboard/`.
2. Commit and push the files.
3. Enable GitHub Pages for the repository if it is not already enabled.
4. Open the published `outlook-dashboard/index.html`.

GitHub Pages is public hosting. `noindex` is not access control. Do not put API keys, Discord tokens, or the dashboard access key in the HTML or GitHub repository.

## 2. Install the bridge beside your existing bot

1. Copy `outlook_service.py` and `requirements-outlook.txt` into:
   `C:\Users\noahk\OneDrive\Documents\NoahStormScanBot`
2. Open that folder's existing `.env` file. Do not replace it.
3. Add this line to `.env`:
   `NSS_OUTLOOK_DASHBOARD_TOKEN=PASTE_A_NEW_RANDOM_SECRET_HERE`
4. Generate a random secret in Command Prompt:
   `py -c "import secrets; print(secrets.token_urlsafe(32))"`
   Copy the output into the `.env` value. Never put it in GitHub.
5. Install dependencies using the same Python environment as your bot:
   `py -m pip install -r requirements-outlook.txt`
6. Run the safe self-test:
   `py outlook_service.py --self-test`
7. Start the bridge:
   `py outlook_service.py`

The bridge binds to `127.0.0.1` only. It does not replace or restart your existing bot.

## 3. Expose the bridge securely

Install `cloudflared` on the bot PC, then start a Quick Tunnel in a second Command Prompt:

`cloudflared tunnel --url http://127.0.0.1:8765`

Cloudflare prints a temporary `https://....trycloudflare.com` URL. Keep both the bridge and tunnel running. Quick Tunnel URLs can change when restarted.

Edit `outlook-dashboard/index.html` and replace `REPLACE_WITH_YOUR_HTTPS_TUNNEL_URL` in `API_BASE` with the current URL (no trailing slash). Push the updated HTML to GitHub Pages.

The service allows the published origin `https://noah-s-weather-alerting-team.github.io`. If your GitHub Pages hostname differs, update `ALLOWED_ORIGINS` in `outlook_service.py` to the exact origin, then restart the bridge.

## 4. Use it

1. Open the published Outlook Desk.
2. Enter the dashboard access key from `.env`.
3. Confirm Base44 and Discord show online and the eligible server count is correct.
4. Fill out the Outlook and select **Review before issuing**.
5. Check the complete preview, then select **Confirm and issue to all servers**.

No `@everyone` mention is sent. The embed is clearly labelled `NSS OUTLOOK` and says it is an independent Outlook, not an official ECCC watch or warning.

## Current known blocker

The Base44 API test in the existing bot previously returned HTTP 401 Unauthorized. This bridge uses the existing Base44 API URL/key and `list_servers` action, so it will not be able to find servers until that authentication issue is fixed. A successful self-test only checks local validation; it does not prove Base44 or Discord delivery works.

Do not issue a real Outlook until the dashboard shows Base44 online, Discord online, and the expected eligible server count. Test with a clearly labelled internal test Outlook only after those checks pass.

## Existing warning pipeline

This is an add-on service. It does not edit `main.py`, `base44_api.py`, the existing warning worker, the warning delivery database, or the NWS pending/acknowledgement flow. Keep it separate.
