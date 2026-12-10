"""Writes chart commands for the MT5 EA (GoldSniperZ_Chart.mq5).

The EA runs inside your own MT5 terminal and reads one plain-text file from the terminal's
Common\\Files folder. Each command is key=value lines, so the EA needs no JSON parser.
This module only writes that file. It never sends orders and never holds broker logins.
"""
from __future__ import annotations

import os
import tempfile
import time
import uuid
from pathlib import Path


def default_common_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files"


class ChartBridge:
    """One command file per MT5 login, so several terminals on this PC never read each other's commands."""

    def __init__(self, common_dir: Path | None = None, login: str | None = None):
        self.common_dir = Path(common_dir) if common_dir else default_common_dir()
        self.login = (login or os.environ.get("NT369_CHART_LOGIN") or "default").strip()

    @property
    def path(self) -> Path:
        return self.common_dir / f"goldsniperz_chart_{self.login}.txt"

    def write(self, command: dict) -> dict:
        """Write one command atomically so the EA never reads a half-written file."""
        lines = [f"{k}={v}" for k, v in command.items() if v is not None]
        body = "\n".join(lines) + "\n"
        self.common_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.common_dir), prefix=".gsz_", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        # On Windows the replace fails while MT5 has the command file open for reading. Retry
        # briefly; MT5 reads it every couple of seconds, so the write gets through.
        last_error: OSError | None = None
        for _ in range(30):
            try:
                os.replace(tmp, self.path)
                return {"path": str(self.path), "id": command.get("id")}
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.1)
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise last_error

    @property
    def status_path(self) -> Path:
        return self.common_dir / f"goldsniperz_status_{self.login}.txt"

    def read_status(self) -> dict | None:
        """What the EA last reported: the pair its chart is on, and the result of its last command."""
        try:
            text = self.status_path.read_text(encoding="utf-8")
            age = time.time() - self.status_path.stat().st_mtime
        except OSError:
            return None
        out = {"age_seconds": round(age, 1)}
        for line in text.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                out[key.strip()] = value.strip()
        return out

    def switch(self, symbol: str, timeframe: str = "M15") -> dict:
        return self.write({"id": uuid.uuid4().hex[:12], "action": "switch", "symbol": symbol,
                           "timeframe": timeframe, "written": int(time.time())})

    def markup(self, symbol: str, levels: dict, enabled: bool, text: str | None = None,
               timeframe: str = "M15") -> dict:
        """Draw the setup on the chart, or clear the drawings when markup is off."""
        cmd = {"id": uuid.uuid4().hex[:12], "action": "markup" if enabled else "clear", "symbol": symbol,
               "timeframe": timeframe, "written": int(time.time())}
        if enabled:
            for name, price in levels.items():
                cmd[f"level_{name}"] = f"{float(price):.5f}"
            if text:
                cmd["text"] = text.replace("\n", " | ")[:400]
        return self.write(cmd)
