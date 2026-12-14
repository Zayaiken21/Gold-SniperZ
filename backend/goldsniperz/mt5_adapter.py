"""MetaTrader 5 adapter wrapping the official `MetaTrader5` Python package.

* The package is imported lazily. It only exists on Windows, so on other systems
  the adapter reports ERROR with a clear reason instead of crashing.
* Connection state is only CONNECTED after initialize() succeeds AND account_info()
  returns data. Nothing here fabricates quotes, candles or account figures.
* Every method returns None or an empty list when the terminal is unavailable.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from .risk import SymbolSpec
from .strategy import Candle

log = logging.getLogger("goldsniperz.mt5")

CONNECTED = "CONNECTED"
DISCONNECTED = "DISCONNECTED"
RECONNECTING = "RECONNECTING"
ERROR = "ERROR"

TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
RETCODE_DONE = 10009


@dataclass
class Quote:
    bid: float
    ask: float
    time: int


class MT5Adapter:
    def __init__(self, settings, module=None):
        """`module` lets tests inject an object with the same attributes as MetaTrader5."""
        self._settings = settings
        self._mt5 = module
        self._lock = threading.RLock()
        self.status = DISCONNECTED
        self.error: str | None = None
        self.latency_ms: float | None = None
        self.server: str | None = None
        self._magic = 369369

    # ----------------------------------------------------------------- lifecycle
    def _load(self):
        if self._mt5 is None:
            try:
                import MetaTrader5 as mt5  # noqa: WPS433 (lazy by design)
            except ImportError:
                self.status = ERROR
                self.error = "MetaTrader5 package is not installed (it requires Windows and a running MT5 terminal)."
                return None
            self._mt5 = mt5
        return self._mt5

    def connect(self) -> bool:
        with self._lock:
            mt5 = self._load()
            if mt5 is None:
                return False
            s = self._settings
            kwargs = {}
            if s.mt5_path:
                kwargs["path"] = s.mt5_path
            if s.mt5_login and s.mt5_password and s.mt5_server:
                kwargs.update(login=s.mt5_login, password=s.mt5_password, server=s.mt5_server)
            ok = mt5.initialize(**kwargs)
            if not ok:
                self.status = ERROR
                self.error = f"initialize() failed: {mt5.last_error()}"
                return False
            info = mt5.account_info()
            if info is None:
                mt5.shutdown()
                self.status = ERROR
                self.error = f"account_info() returned nothing: {mt5.last_error()}"
                return False
            self.status = CONNECTED
            self.error = None
            self.server = getattr(info, "server", None)
            return True

    def disconnect(self) -> None:
        with self._lock:
            if self._mt5 is not None:
                try:
                    self._mt5.shutdown()
                except Exception:  # pragma: no cover - defensive
                    pass
            self.status = DISCONNECTED
            self.latency_ms = None

    def heartbeat(self) -> str:
        """Verify the terminal is still live; attempt one reconnect if not."""
        with self._lock:
            mt5 = self._load()
            if mt5 is None:
                return self.status
            started = time.perf_counter()
            term = mt5.terminal_info()
            self.latency_ms = (time.perf_counter() - started) * 1000.0
            if term is not None and mt5.account_info() is not None:
                if self.status != CONNECTED:
                    self.status = CONNECTED
                    self.error = None
                return self.status
            previous = self.status
            self.status = RECONNECTING if previous == CONNECTED else self.status
            self.error = f"Terminal unresponsive: {mt5.last_error()}"
            self.latency_ms = None
            if self.connect():
                return CONNECTED
            self.status = ERROR if self.status != DISCONNECTED else DISCONNECTED
            return self.status

    @property
    def connected(self) -> bool:
        return self.status == CONNECTED

    @property
    def magic(self) -> int:
        return self._magic

    def is_demo(self) -> bool:
        """True only when MT5 is logged into a demo account. PAPER orders are sent only then."""
        if not self.connected:
            return False
        info = self._mt5.account_info()
        return info is not None and info.trade_mode == self._mt5.ACCOUNT_TRADE_MODE_DEMO

    # --------------------------------------------------------------- market data
    def account_info(self) -> dict | None:
        if not self.connected:
            return None
        info = self._mt5.account_info()
        if info is None:
            return None
        return {
            "login": info.login,
            "server": info.server,
            "currency": info.currency,
            "balance": info.balance,
            "equity": info.equity,
            "margin": info.margin,
            "free_margin": info.margin_free,
            "margin_level": info.margin_level if info.margin else None,
            "profit": info.profit,
            "trade_allowed": bool(info.trade_allowed) and bool(self._terminal_trade_allowed()),
            "leverage": info.leverage,
        }

    def _terminal_trade_allowed(self) -> bool:
        term = self._mt5.terminal_info()
        return bool(term and term.trade_allowed)

    def symbol_spec(self, symbol: str) -> SymbolSpec | None:
        if not self.connected:
            return None
        info = self._mt5.symbol_info(symbol)
        if info is None:
            return None
        if not info.visible:
            self._mt5.symbol_select(symbol, True)
        return SymbolSpec(
            name=info.name,
            digits=info.digits,
            point=info.point,
            tick_size=info.trade_tick_size,
            tick_value=info.trade_tick_value_profit or info.trade_tick_value,
            profit_currency=info.currency_profit,
            contract_size=info.trade_contract_size,
            volume_min=info.volume_min,
            volume_max=info.volume_max,
            volume_step=info.volume_step,
            stops_level_points=info.trade_stops_level,
        )

    def select_symbol(self, symbol: str) -> bool:
        """Add the pair to MT5 Market Watch so the terminal streams its live prices."""
        if not self.connected:
            return False
        try:
            return bool(self._mt5.symbol_select(symbol, True))
        except Exception:
            # Market Watch is a convenience for the terminal. A failure here must never stop the scanner.
            return False

    def quote(self, symbol: str) -> Quote | None:
        if not self.connected:
            return None
        self._mt5.symbol_select(symbol, True)  # live ticks only flow for symbols in Market Watch
        tick = self._mt5.symbol_info_tick(symbol)
        if tick is None or tick.ask <= 0 or tick.bid <= 0:
            return None
        return Quote(bid=tick.bid, ask=tick.ask, time=int(tick.time))

    def candles(self, symbol: str, timeframe: str, count: int = 200) -> list[Candle]:
        if not self.connected or timeframe not in TIMEFRAMES:
            return []
        tf = getattr(self._mt5, f"TIMEFRAME_{timeframe}")
        rates = self._mt5.copy_rates_from_pos(symbol, tf, 0, count)
        if rates is None:
            return []
        return [
            Candle(int(r["time"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
            for r in rates
        ]

    def order_calc_margin(self, side: str, symbol: str, volume: float, price: float) -> float | None:
        if not self.connected:
            return None
        order_type = self._mt5.ORDER_TYPE_BUY if side == "BUY" else self._mt5.ORDER_TYPE_SELL
        return self._mt5.order_calc_margin(order_type, symbol, volume, price)

    # ------------------------------------------------------------ positions etc.
    @staticmethod
    def _position_dict(p) -> dict:
        return {
            "ticket": p.ticket,
            "symbol": p.symbol,
            "side": "BUY" if p.type == 0 else "SELL",
            "volume": p.volume,
            "price_open": p.price_open,
            "price_current": p.price_current,
            "sl": p.sl,
            "tp": p.tp,
            "profit": p.profit,
            "swap": p.swap,
            "magic": p.magic,
            "time": int(p.time),
        }

    def positions(self) -> list[dict]:
        if not self.connected:
            return []
        return [self._position_dict(p) for p in (self._mt5.positions_get() or [])]

    def position_by_ticket(self, ticket: int) -> dict | None:
        if not self.connected:
            return None
        found = self._mt5.positions_get(ticket=ticket)
        return self._position_dict(found[0]) if found else None

    def orders(self) -> list[dict]:
        if not self.connected:
            return []
        out = []
        for o in self._mt5.orders_get() or []:
            out.append({
                "ticket": o.ticket,
                "symbol": o.symbol,
                "side": "BUY" if o.type in (2, 4, 6) else "SELL",
                "volume": o.volume_current,
                "price": o.price_open,
                "sl": o.sl,
                "tp": o.tp,
            })
        return out

    def deals_since(self, since_ts: float, until_ts: float) -> list[dict]:
        if not self.connected:
            return []
        deals = self._mt5.history_deals_get(int(since_ts), int(until_ts)) or []
        return [
            {
                "ticket": d.ticket,
                "order": d.order,
                "position_id": d.position_id,
                "symbol": d.symbol,
                "type": d.type,
                "volume": d.volume,
                "price": d.price,
                "profit": d.profit,
                "commission": d.commission,
                "swap": d.swap,
                "time": int(d.time),
                "entry": d.entry,
            }
            for d in deals
        ]

    # ----------------------------------------------------------------- trading
    def send_market_order(self, side: str, symbol: str, volume: float, sl: float, tp: float,
                          deviation: int, comment: str) -> dict:
        """Open a market position. Returns the broker result; raises on transport failure."""
        mt5 = self._mt5
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError("No tick available; order not sent.")
        price = tick.ask if side == "BUY" else tick.bid
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": volume,
            "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": deviation,
            "magic": self._magic,
            "comment": comment[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(symbol),
        }
        return self._send(request)

    def close_position(self, ticket: int, symbol: str, side: str, volume: float, deviation: int) -> dict:
        mt5 = self._mt5
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError("No tick available; close not sent.")
        # Closing a BUY sells at bid, closing a SELL buys at ask.
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": ticket,
            "symbol": symbol,
            "volume": volume,
            "type": mt5.ORDER_TYPE_SELL if side == "BUY" else mt5.ORDER_TYPE_BUY,
            "price": tick.bid if side == "BUY" else tick.ask,
            "deviation": deviation,
            "magic": self._magic,
            "comment": "GoldSniperZ close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._filling_mode(symbol),
        }
        return self._send(request)

    def modify_stop(self, ticket: int, symbol: str, sl: float, tp: float) -> dict:
        """Move the stop-loss (keeping the take-profit) of a position this agent opened."""
        mt5 = self._mt5
        request = {"action": mt5.TRADE_ACTION_SLTP, "position": ticket, "symbol": symbol,
                   "sl": sl, "tp": tp, "magic": self._magic}
        return self._send(request)

    def _filling_mode(self, symbol: str) -> int:
        """Pick a fill mode the broker accepts for this symbol (IOC, then FOK, then RETURN)."""
        mt5 = self._mt5
        info = mt5.symbol_info(symbol)
        mask = getattr(info, "filling_mode", None)
        if mask is None:
            return mt5.ORDER_FILLING_RETURN
        if mask & 2:  # SYMBOL_FILLING_IOC
            return mt5.ORDER_FILLING_IOC
        if mask & 1:  # SYMBOL_FILLING_FOK
            return mt5.ORDER_FILLING_FOK
        return mt5.ORDER_FILLING_RETURN

    RETCODE_INVALID_FILL = 10030

    def _send(self, request: dict) -> dict:
        mt5 = self._mt5
        check = mt5.order_check(request)
        # The broker can refuse a fill mode its symbol info claims to support. Try the others in turn.
        if check is not None and check.retcode == self.RETCODE_INVALID_FILL:
            for mode in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
                if mode == request.get("type_filling"):
                    continue
                request = {**request, "type_filling": mode}
                check = mt5.order_check(request)
                if check is not None and check.retcode in (0, RETCODE_DONE):
                    break
        if check is None or check.retcode not in (0, RETCODE_DONE):
            comment = getattr(check, "comment", None) if check is not None else mt5.last_error()
            return {"accepted": False, "retcode": getattr(check, "retcode", None), "comment": comment,
                    "order": None, "price": None, "volume": None, "stage": "order_check"}
        result = mt5.order_send(request)
        if result is None:
            return {"accepted": False, "retcode": None, "comment": str(mt5.last_error()),
                    "order": None, "price": None, "volume": None, "stage": "order_send"}
        return {
            "accepted": result.retcode == RETCODE_DONE,
            "retcode": result.retcode,
            "comment": result.comment,
            "order": result.order,
            "deal": result.deal,
            "price": result.price,
            "volume": result.volume,
            "stage": "order_send",
        }

    def find_opened_position(self, order_ticket: int, symbol: str) -> dict | None:
        """Locate the position created by an order. The broker, not the request, is the source of truth."""
        for p in self.positions():
            if p["symbol"] == symbol and (p["ticket"] == order_ticket):
                return p
        for p in self.positions():
            if p["symbol"] == symbol and p["magic"] == self._magic and p["time"] >= int(time.time()) - 120:
                return p
        return None
