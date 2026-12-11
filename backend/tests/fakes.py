"""Test doubles. These exist ONLY inside the test suite; the running server always
uses MT5Adapter. They let the safety rules be exercised without a broker."""
from __future__ import annotations

from goldsniperz.mt5_adapter import CONNECTED, DISCONNECTED, Quote
from goldsniperz.risk import SymbolSpec
from goldsniperz.strategy import Candle

GOLD = SymbolSpec(
    name="XAUUSD", digits=2, point=0.01, tick_size=0.01, tick_value=1.0,
    profit_currency="USD", contract_size=100.0, volume_min=0.01, volume_max=50.0,
    volume_step=0.01, stops_level_points=10,
)


class FakeAdapter:
    def select_symbol(self, symbol):
        self.selected = getattr(self, 'selected', []) + [symbol]
        return True

    def __init__(self, now: int, connected: bool = True):
        self.now = now
        self.status = CONNECTED if connected else DISCONNECTED
        self.error = None if connected else "terminal offline"
        self.latency_ms = 3.0 if connected else None
        self.server = "Demo-Server"
        self.login = 5051234
        self.currency = "USD"
        self.equity = 10_000.0
        self.balance = 10_000.0
        self.margin = 0.0
        self.free_margin = 10_000.0
        self.trade_allowed = True
        self.spec = GOLD
        self.bid = 2000.00
        self.ask = 2000.30
        self.quote_time = now
        self.margin_per_lot = 2000.0
        self.open_positions: list[dict] = []
        self.deals: list[dict] = []
        self.candle_map: dict[str, list[Candle]] = {}
        self.send_calls: list[dict] = []
        self.demo: bool = True
        self.close_calls: list[dict] = []
        self.next_ticket = 900_000
        self.send_result: dict | None = None
        self.close_result: dict | None = None
        self.fail_send_with: Exception | None = None
        self.position_after_send = True

    @property
    def connected(self) -> bool:
        return self.status == CONNECTED

    def heartbeat(self):
        return self.status

    def account_info(self):
        if not self.connected:
            return None
        return {"login": self.login, "server": self.server, "currency": self.currency,
                "balance": self.balance, "equity": self.equity, "margin": self.margin,
                "free_margin": self.free_margin, "margin_level": None, "profit": 0.0,
                "trade_allowed": self.trade_allowed, "leverage": 100}

    def symbol_spec(self, symbol):
        return self.spec if self.connected and symbol == self.spec.name else None

    def quote(self, symbol):
        if not self.connected or symbol != self.spec.name:
            return None
        return Quote(bid=self.bid, ask=self.ask, time=self.quote_time)

    def candles(self, symbol, timeframe, count=200):
        return self.candle_map.get(timeframe, []) if self.connected else []

    def order_calc_margin(self, side, symbol, volume, price):
        return volume * self.margin_per_lot if self.connected else None

    def positions(self):
        return list(self.open_positions) if self.connected else []

    magic = 369369

    def is_demo(self):
        return self.connected and self.demo

    def position_by_ticket(self, ticket):
        for p in self.open_positions:
            if p["ticket"] == ticket:
                return p
        return None

    def orders(self):
        return []

    def deals_since(self, since, until):
        return list(self.deals) if self.connected else []

    def send_market_order(self, side, symbol, volume, sl, tp, deviation, comment):
        self.send_calls.append({"side": side, "symbol": symbol, "volume": volume, "sl": sl, "tp": tp})
        if self.fail_send_with is not None:
            raise self.fail_send_with
        if self.send_result is not None:
            result = dict(self.send_result)
        else:
            self.next_ticket += 1
            result = {"accepted": True, "retcode": 10009, "comment": "Done", "order": self.next_ticket,
                      "deal": self.next_ticket, "price": self.ask if side == "BUY" else self.bid,
                      "volume": volume, "stage": "order_send"}
        if result.get("accepted") and self.position_after_send:
            self.open_positions.append({
                "ticket": result["order"], "symbol": symbol, "side": side, "volume": volume,
                "price_open": result["price"], "price_current": result["price"], "sl": sl, "tp": tp,
                "profit": 0.0, "swap": 0.0, "magic": 369369, "time": self.now,
            })
        return result

    def close_position(self, ticket, symbol, side, volume, deviation):
        self.close_calls.append({"ticket": ticket, "volume": volume})
        pos = self.position_by_ticket(ticket)
        if self.close_result is not None:
            return dict(self.close_result)
        if pos is not None:
            self.open_positions.remove(pos)
        return {"accepted": True, "retcode": 10009, "comment": "Done", "price": self.bid,
                "volume": volume, "order": ticket, "stage": "order_send"}

    def modify_stop(self, ticket, symbol, sl, tp):
        self.modify_calls = getattr(self, "modify_calls", []) + [{"ticket": ticket, "sl": sl}]
        pos = self.position_by_ticket(ticket)
        if pos is None:
            return {"accepted": False, "comment": "no position"}
        pos["sl"] = sl
        return {"accepted": True, "retcode": 10009, "comment": "Done", "stage": "order_send"}

    def find_opened_position(self, order_ticket, symbol):
        for p in self.open_positions:
            if p["ticket"] == order_ticket:
                return p
        return None


def bullish_structure() -> list[Candle]:
    """Small synthetic series: swing low, swing high, pullback, breakout with a 3-bar FVG."""
    base = 1_700_000_000
    raw = [
        (2000, 2002, 1998, 2001), (2001, 2003, 1999, 2000), (2000, 2001, 1996, 1997),
        (1997, 1999, 1995, 1998), (1998, 2004, 1997, 2003), (2003, 2008, 2002, 2007),
        (2007, 2009, 2005, 2006), (2006, 2007, 2003, 2004), (2004, 2005, 2001, 2002),
        (2002, 2003, 2000, 2001), (2001, 2006, 2001, 2005), (2005, 2012, 2006, 2011),
        (2011, 2013, 2010, 2012),
    ]
    return [Candle(base + i * 900, o, h, l, c) for i, (o, h, l, c) in enumerate(raw)]


LONG_CLOSES = [2000, 1990, 1980, 1990, 2000, 2010, 2000, 1995, 2003, 2011, 2019, 2025, 2020, 2010, 2003, 2000]


def path_candles(closes, start=1_700_000_000, step=900) -> list[Candle]:
    """Build candles from a list of closes. Wicks are asymmetric so swing extremes are unique."""
    out, prev = [], closes[0]
    for i, close in enumerate(closes):
        open_ = prev if i else close
        if close >= open_:
            high, low = close + 0.3, open_ - 0.1
        else:
            high, low = open_ + 0.1, close - 0.3
        out.append(Candle(start + i * step, open_, high, low, close))
        prev = close
    return out


def long_setup_candles() -> dict:
    """Break of structure, FVG, pullback into discount, higher-timeframe and prior-day confirmation."""
    m15 = path_candles(LONG_CLOSES)
    h4 = path_candles(LONG_CLOSES, step=14400)
    d1 = [Candle(1, 1985, 1990, 1980, 1988), Candle(2, 1988, 2002, 1987, 2000)]
    return {"M15": m15, "H4": h4, "D1": d1}
