//+------------------------------------------------------------------+
//| GoldSniperZ_Relay.mq5                                            |
//| Runs in the user's own MetaTrader 5 and places orders that the   |
//| user sent from the Gold SniperZ website. Login stays in MT5.     |
//|                                                                  |
//| SETUP (one time, on the computer that runs MT5)                  |
//|  1. Copy this file to MQL5/Experts and compile it in MetaEditor. |
//|  2. Tools > Options > Expert Advisors:                           |
//|       - tick "Allow algorithmic trading"                         |
//|       - tick "Allow WebRequest for listed URL" and add the       |
//|         server address (for example https://your-server.example) |
//|  3. Create a device key on the Trade page and paste it into the  |
//|     DeviceKey input. Attach the EA to any chart.                 |
//|                                                                  |
//| SAFETY                                                           |
//|  - Refuses any order above MaxLots, outside the symbol's volume  |
//|    limits, with a spread above MaxSpreadPoints, with stops too   |
//|    close to price, or without enough free margin.                |
//|  - Never sends an order twice. If the outcome is unclear (timeout |
//|    or lost connection) it reports UNKNOWN and the user checks    |
//|    MT5 history.                                                  |
//|  - Your broker login is never sent anywhere. Only order results. |
//|                                                                  |
//| NOT TESTED in the build sandbox: compile and try on a DEMO       |
//| account first.                                                   |
//+------------------------------------------------------------------+
#property strict
#property version "1.00"

#include <Trade/Trade.mqh>

input string ServerUrl        = "https://your-server.example.com";
input string DeviceKey        = "";
input int    PollSeconds      = 2;
input double MaxLots          = 0.10;   // device-side cap, independent of the website
input int    MaxSpreadPoints  = 60;
input int    DeviationPoints  = 20;
input ulong  MagicNumber      = 369369;

CTrade trade;

//--- tiny helpers -------------------------------------------------------
string Trim(const string s)
{
   string t = s;
   StringTrimLeft(t);
   StringTrimRight(t);
   return t;
}

// Keep report text short and free of quotes, so the JSON we build stays valid.
string SafeText(const string s)
{
   string t = s;
   StringReplace(t, "\"", "'");
   StringReplace(t, "\\", "/");
   StringReplace(t, "\n", " ");
   StringReplace(t, "\r", " ");
   if(StringLen(t) > 180) t = StringSubstr(t, 0, 180);
   return t;
}

//--- reporting ----------------------------------------------------------
bool Report(const string orderId, const string status, const long ticket, const double fill, const string message)
{
   string json = "{\"order_id\":\"" + orderId + "\",\"status\":\"" + status + "\"";
   if(ticket > 0) json += ",\"ticket\":" + IntegerToString(ticket);
   if(fill > 0)   json += ",\"fill_price\":" + DoubleToString(fill, _Digits);
   json += ",\"message\":\"" + SafeText(message) + "\"}";

   uchar body[];
   int len = StringToCharArray(json, body, 0, WHOLE_ARRAY, CP_UTF8);
   ArrayResize(body, len - 1);                 // drop the terminating zero byte

   uchar reply[];
   string replyHeaders;
   string headers = "Authorization: Bearer " + DeviceKey + "\r\nContent-Type: application/json\r\n";

   // The report is idempotent on the server, so a few retries are safe.
   for(int attempt = 0; attempt < 3; attempt++)
   {
      int code = WebRequest("POST", ServerUrl + "/api/relay/device/result", headers, 8000, body, reply, replyHeaders);
      if(code == 200) return true;
      Sleep(1000);
   }
   Print("GoldSniperZ: could not report order ", orderId, " (", status, "). Check MT5 history.");
   return false;
}

//--- parsing key=value lines from the server ----------------------------
bool ParseOrder(const string body, string &id, string &symbol, string &side,
                double &volume, double &sl, double &tp)
{
   string lines[];
   int n = StringSplit(body, '\n', lines);
   id = ""; symbol = ""; side = ""; volume = 0; sl = 0; tp = 0;
   for(int i = 0; i < n; i++)
   {
      string line = Trim(lines[i]);
      int eq = StringFind(line, "=");
      if(eq <= 0) continue;
      string key = StringSubstr(line, 0, eq);
      string val = StringSubstr(line, eq + 1);
      if(key == "id")          id = val;
      else if(key == "symbol") symbol = val;
      else if(key == "side")   side = val;
      else if(key == "volume") volume = StringToDouble(val);
      else if(key == "stop_loss")   sl = StringToDouble(val);
      else if(key == "take_profit") tp = StringToDouble(val);
   }
   return (StringLen(id) == 32 && StringLen(symbol) >= 3 && (side == "BUY" || side == "SELL")
           && volume > 0 && sl > 0 && tp > 0);
}

//--- the actual trade ----------------------------------------------------
void ExecuteOrder(const string id, const string symbol, const string side,
                  const double volume, const double sl, const double tp)
{
   if(volume > MaxLots)
   {
      Report(id, "REJECTED", 0, 0, "Volume above this computer's MaxLots");
      return;
   }
   if(!SymbolSelect(symbol, true))
   {
      Report(id, "REJECTED", 0, 0, "Symbol not available in this MT5");
      return;
   }

   double vmin = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX);
   double vstp = SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP);
   if(volume < vmin || volume > vmax || vstp <= 0 || MathAbs(MathRound(volume / vstp) * vstp - volume) > 1e-8)
   {
      Report(id, "REJECTED", 0, 0, "Volume not allowed by the broker for this symbol");
      return;
   }

   long spread = SymbolInfoInteger(symbol, SYMBOL_SPREAD);
   if(spread > MaxSpreadPoints)
   {
      Report(id, "REJECTED", 0, 0, "Spread too wide for this computer's limit");
      return;
   }

   double point = SymbolInfoDouble(symbol, SYMBOL_POINT);
   double stopLevel = (double)SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL) * point;
   double ask = SymbolInfoDouble(symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(symbol, SYMBOL_BID);
   bool isBuy = (side == "BUY");
   double price = isBuy ? ask : bid;

   if(isBuy && (sl >= price - stopLevel || tp <= price + stopLevel))
   {
      Report(id, "REJECTED", 0, 0, "Stops too close to price or on the wrong side");
      return;
   }
   if(!isBuy && (sl <= price + stopLevel || tp >= price - stopLevel))
   {
      Report(id, "REJECTED", 0, 0, "Stops too close to price or on the wrong side");
      return;
   }

   double need = 0;
   if(!OrderCalcMargin(isBuy ? ORDER_TYPE_BUY : ORDER_TYPE_SELL, symbol, volume, price, need)
      || need > AccountInfoDouble(ACCOUNT_MARGIN_FREE))
   {
      Report(id, "REJECTED", 0, 0, "Not enough free margin for this order");
      return;
   }

   trade.SetExpertMagicNumber(MagicNumber);
   trade.SetDeviationInPoints(DeviationPoints);
   bool sent = isBuy ? trade.Buy(volume, symbol, 0.0, sl, tp, "GoldSniperZ")
                     : trade.Sell(volume, symbol, 0.0, sl, tp, "GoldSniperZ");

   uint rc = trade.ResultRetcode();
   if(sent && (rc == TRADE_RETCODE_DONE || rc == TRADE_RETCODE_PLACED))
   {
      Report(id, "EXECUTED", (long)trade.ResultOrder(), trade.ResultPrice(), "Filled");
      return;
   }
   // Timeouts and lost connections: the broker may or may not have filled it.
   if(rc == TRADE_RETCODE_TIMEOUT || rc == TRADE_RETCODE_CONNECTION || rc == 0)
   {
      Report(id, "UNKNOWN", 0, 0, "Outcome not confirmed. Check MT5 history before sending again");
      return;
   }
   Report(id, "REJECTED", 0, 0, "Broker code " + IntegerToString((int)rc) + ": " + trade.ResultRetcodeDescription());
}

//--- polling -------------------------------------------------------------
void PollOnce()
{
   if(StringLen(DeviceKey) < 20) return;

   uchar post[];
   uchar result[];
   string resultHeaders;
   string headers = "Authorization: Bearer " + DeviceKey + "\r\n";
   int code = WebRequest("GET", ServerUrl + "/api/relay/device/next?format=kv", headers, 5000, post, result, resultHeaders);
   if(code == -1)
   {
      Print("GoldSniperZ: WebRequest blocked. Add ", ServerUrl, " in Tools > Options > Expert Advisors.");
      return;
   }
   if(code != 200) return;

   string body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   if(StringFind(body, "NONE") == 0 || StringLen(body) == 0) return;

   string id, symbol, side;
   double volume, sl, tp;
   if(!ParseOrder(body, id, symbol, side, volume, sl, tp))
   {
      Print("GoldSniperZ: received an order we could not read; ignoring it.");
      return;
   }
   ExecuteOrder(id, symbol, side, volume, sl, tp);
}

//--- MT5 entry points -----------------------------------------------------
int OnInit()
{
   if(StringLen(DeviceKey) < 20)
   {
      Print("GoldSniperZ: paste your DeviceKey from the Trade page into the inputs.");
      return INIT_PARAMETERS_INCORRECT;
   }
   EventSetTimer(MathMax(1, PollSeconds));
   Print("GoldSniperZ relay started. Polling ", ServerUrl);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTimer()
{
   PollOnce();
}
