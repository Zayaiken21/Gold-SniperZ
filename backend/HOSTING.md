# Running Gold SniperZ on your PC

The PC runs the backend. The backend also serves the dashboard, so one address does both.

- **Code:** the GitHub repo. Every time the backend starts, it pulls the latest code from GitHub. To change
  anything, push to the repo, then restart the task. No file copying.
- **On the PC, only these are not from GitHub:** `backend\.env` (your settings and token), `backend\.venv`
  (Python packages) and `backend\goldsniperz.sqlite3` (your trade history). Git never touches them.
- **Address:** `https://desktop-8gvrf5u.tail1bfa51.ts.net` opens the dashboard on the PC, your phone and any browser.

## One-time setup (move the PC copy to a git clone)

1. Install **Git for Windows** (git-scm.com). Keep the default options.
2. Stop the task: Task Scheduler, **GoldSniperZ Host**, **End**.
3. Back up your settings. Copy `C:\GoldSniperZ\backend\.env` and `C:\GoldSniperZ\backend\goldsniperz.sqlite3`
   to a folder outside the project, for example your Desktop.
4. Rename the old folder: `C:\GoldSniperZ` to `C:\GoldSniperZ-old`.
5. In PowerShell:
   ```
   git clone https://github.com/Zayaiken21/Gold-SniperZ.git C:\GoldSniperZ
   ```
   If GitHub asks you to sign in, sign in with your GitHub account. The repo must be reachable from the PC.
6. Put your settings back:
   ```
   Copy-Item C:\Users\Isaiah\Desktop\.env C:\GoldSniperZ\backend\.env
   Copy-Item C:\Users\Isaiah\Desktop\goldsniperz.sqlite3 C:\GoldSniperZ\backend\goldsniperz.sqlite3
   ```
   Use the paths you backed up to, if they differ.
7. Create the Python environment in the new folder:
   ```
   cd C:\GoldSniperZ\backend
   powershell -ExecutionPolicy Bypass -File .\host\setup.ps1
   ```
   It does not overwrite your `.env`.
8. Task Scheduler: **GoldSniperZ Host**, **Run**. The log `backend\host\host.log` should show `git pull` and
   `backend: starting`.

After this step, the old folder is no longer used. Delete `C:\GoldSniperZ-old` once the dashboard works.

## Day to day

- **Change the code:** push to the GitHub repo. Then in Task Scheduler, **GoldSniperZ Host**, **End**, then **Run**.
  The next start pulls the change.
- **Check what ran:** `backend\host\host.log`. The `git pull` line shows the update result.
- **If the pull fails:** the log says why. The backend still starts with the code already on the PC.
  Usually this means the PC has a local edit to a tracked file. Tell the repo owner.
- **Live trading:** still needs your click on each order. The PC does not place live trades on its own.

## Safety

- The dashboard is served from the repo's `docs` folder only. `.env` and the database are not reachable from the browser.
- Your token is the only key. Keep it in `.env` and in the browser you trust. Never put it in the repo.
