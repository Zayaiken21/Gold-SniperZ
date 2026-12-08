# Hosting the Gold SniperZ backend (owner setup)

This guide runs the backend on the Windows computer where MetaTrader 5 is installed, and
makes it reachable over HTTPS so the GitHub Pages dashboard can talk to it.

It covers **your own** MT5 account. Other people reach the relay from their own computers
(see the Trade page). This guide does not cover storing other people's broker logins on
your server.

## 1. Requirements

- Windows 10/11, always on, set never to sleep (Settings > System > Power).
- MetaTrader 5 installed and logged in to **your** account (demo first).
- Python 3.11 from python.org (tick "Add Python to PATH").

## 2. Install

Open PowerShell in the `backend` folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r requirements-mt5.txt
```

## 3. Configure (where the `.env` goes)

Copy the template into the `backend` folder and edit it:

```powershell
copy .env.example .env
notepad .env
```

The server reads `backend\.env` automatically. Variables you set in Windows itself take
precedence over the file. Fill in at least:

- `NT369_API_TOKEN`: at least 24 random characters. Generate one with:
  `python -c "import secrets;print(secrets.token_urlsafe(32))"`
- `NT369_CORS_ORIGINS`: `https://zayaiken21.github.io`
- `NT369_ALLOWED_LOGINS`: your MT5 account number, so the server can only trade that account.
- `NT369_ALLOW_LIVE_TRADING`: leave `false` until you have tested on a demo account.

Keep `.env` private. It is git-ignored, so it won't be pushed to GitHub.

## 4. Run

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn goldsniperz.app:get_app --factory --host 127.0.0.1 --port 8000
```

Check it: open `http://127.0.0.1:8000/api/health` in a browser. You should see `"ok": true`.

Keep the server bound to `127.0.0.1`. Only the tunnel below should reach it.

## 5. Permanent HTTPS for GitHub Pages

GitHub Pages is served over HTTPS, so the backend must be too. Use a **named** Cloudflare
Tunnel with a domain you own. Its address stays the same across restarts. (The quick
`trycloudflare.com` tunnel changes every time, so don't use it for daily work.)

You need a domain added to a free Cloudflare account (for example `yourdomain.com`).

1. In Cloudflare Zero Trust, go to **Networks > Tunnels > Create a tunnel**, choose
   **Cloudflared**, and name it `gold-sniperz`.
2. Copy the install command it shows. It contains a token. Run it in PowerShell
   (this installs `cloudflared` as a Windows service that starts with the PC):
   ```powershell
   cloudflared service install <YOUR-TUNNEL-TOKEN>
   ```
3. Under **Public hostnames**, add `api.yourdomain.com` and point it to
   `http://127.0.0.1:8000`.
4. Start the backend (step 4). Check `https://api.yourdomain.com/api/health` in a browser.

Keep the backend on `127.0.0.1`. Only the tunnel should reach it, so don't open any router ports.

**ngrok alternative:** a reserved domain (a permanent address) needs a paid ngrok plan.
Run `ngrok http 8000 --domain=your-name.ngrok.app`, and set it up as a Windows service as well.

**Keeping the address private:** the backend address is entered only in the owner's own
browser Settings. It isn't in the repository or the public site. The public health check
(`/api/health`) returns only the service name. Every owner route needs your operator token,
and every relay route needs a signed-in user or a device key.

## 6. Connect the dashboard

1. Open https://zayaiken21.github.io/Gold-SniperZ/
2. Click **Settings**, enter your tunnel address (for example `https://api.yourdomain.com`)
   and your `NT369_API_TOKEN`.
3. The status should change from DISCONNECTED to CONNECTED once MT5 is logged in on this computer.

The address is saved in the browser. The token is kept for the session only.

## 7. Keep it running

- Start the server automatically: Task Scheduler, trigger "At log on", run the command from step 4
  from the `backend` folder. Also run `cloudflared` the same way.
- Use Lock, not Sign out, so Windows keeps the MT5 window running.
- Back up `goldsniperz.sqlite3` (audit log and trade history) regularly.

## 8. Before live trading

- Test on a demo account for several weeks. Check every order in MT5 history.
- Check the audit log at `/api/audit/export` against MT5 history.
- Keep `NT369_ALLOW_LIVE_TRADING=false` unless you have decided to trade real money.
- Rotate `NT369_API_TOKEN` if it has been shared or pasted anywhere.

## Limits to know

- The dashboard is for the owner account. It is not a multi-user login.
- The Trade page lets other people send orders to **their own** MT5 through a device key.
  Their computer must be on with MT5 and the relay EA running.
- Nothing here changes the legal position of running trades for other people. Get advice before
  opening this to anyone else.
