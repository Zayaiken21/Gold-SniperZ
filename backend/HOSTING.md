# Hosting the Gold SniperZ backend on your Windows PC

This runs the backend on the PC where MetaTrader 5 is logged in to **your** account, starts it
automatically when you sign in, and publishes it at a fixed HTTPS address through Tailscale Funnel.

You do not need Git. Download the code as a ZIP (GitHub > Code > Download ZIP) and extract it to
`C:\GoldSniperZ`. The PC needs the code because the MT5 Python package runs on that PC.

## 1. Once: install the tools

1. **Python 3.11** from python.org. Tick "Add Python to PATH".
2. **Tailscale** from tailscale.com/download. Sign in with a free account.
3. In the Tailscale admin console (login.tailscale.com > DNS):
   turn on **MagicDNS** and **HTTPS Certificates**.
4. **MetaTrader 5**, logged in to your account. Demo first.
5. In Windows Settings > System > Power, set sleep to **Never** for plugged-in use.

## 2. Once: set up the backend

Open PowerShell in `C:\GoldSniperZ\backend` and run:

```powershell
powershell -ExecutionPolicy Bypass -File .\host\setup.ps1
```

This creates the virtual environment, installs the packages, and creates `backend\.env` with a
new `NT369_API_TOKEN`. Open `backend\.env` and set:

- `NT369_ALLOWED_LOGINS`: your MT5 account number.
- `NT369_CORS_ORIGINS`: `https://zayaiken21.github.io` (already the default).
- `NT369_ALLOW_LIVE_TRADING`: leave `false` until demo testing is done.

`.env` is private and git-ignored. Keep it out of anything you share.

## 3. Once: turn on automatic start

```powershell
powershell -ExecutionPolicy Bypass -File .\host\install-autostart.ps1
```

This creates a Windows scheduled task named **GoldSniperZ Host**. From then on, every time you sign
in, it starts Funnel and the backend, restarts the backend if it stops, and runs with no window.

Check it any time:
- `Task Scheduler` > Task Scheduler Library > **GoldSniperZ Host** (status should be Running).
- The log is `backend\host\host.log`.

To stop it: Task Scheduler > right-click the task > End, then Disable.

## 4. Find your public address

Run this once, after the backend is running:

```powershell
tailscale funnel status
```

It shows a line like `https://<pc-name>.<tailnet>.ts.net`. That address is your permanent backend
address. Check it in a browser at `https://<pc-name>.<tailnet>.ts.net/api/health`. You should see
`"ok": true`.

Send that address to the developer, or enter it once in the dashboard's Settings.

## 5. Things to know

- **Your PC must be on and signed in** for the site to work. Use Lock, not Sign out or Shut down.
- **Keep MT5 running and logged in** on the PC. The backend trades through that terminal.
- **Funnel is a Tailscale beta feature.** The address is tied to your PC name, so renaming the PC or
  the tailnet changes it. Check `tailscale funnel status` after any reboot to confirm it is still on.
- If `host\host.log` shows Funnel errors, your Tailscale version may be too old. Update it from
  tailscale.com/download and run `start-backend.ps1` again.
- The backend listens only on `127.0.0.1`. Only Funnel reaches it from outside. Don't open router ports.

## 6. Fallback if Funnel doesn't work

A named Cloudflare Tunnel on a domain you own also gives a permanent address. Install it as a service
with the token from Cloudflare Zero Trust (Networks > Tunnels), and point a public hostname at
`http://127.0.0.1:8000`. Use this only if Funnel is not suitable.

## 7. Before live trading

- Test on a demo account for several weeks. Check each order in MT5 history.
- Compare the audit log (`/api/audit/export`) with MT5 history.
- Keep `NT369_ALLOW_LIVE_TRADING=false` until you have decided to trade real money.
- Back up `backend\goldsniperz.sqlite3` regularly. It holds the audit log and trade history.
- Rotate `NT369_API_TOKEN` if it has been pasted anywhere.

## Limits

- This is an owner setup for your own account. It is not a multi-user login.
- Other people trade through the Trade page with a device key, from **their own** MT5 terminal.
  Their computer must be on with MT5 and the relay EA running. The backend never holds their
  broker logins.
