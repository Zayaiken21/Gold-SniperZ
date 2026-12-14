//+------------------------------------------------------------------+
//| GoldSniperZ_Chart.mq5                                            |
//| Runs in YOUR MT5 terminal. Reads one command file written by the |
//| GoldSniperZ backend and switches the chart / draws the setup.    |
//| It never places orders and never sees any broker password.       |
//+------------------------------------------------------------------+
#property strict
#property description "GoldSniperZ chart controller: switches pairs and draws the scanner's levels."

input string CommandFile   = "goldsniperz_chart_default.txt"; // set to goldsniperz_chart_<your login>.txt
input int    PollSeconds   = 2;                                // how often to read the command file
input int    TextWidthChars = 58;                              // wrap width of the on-chart explanation
input bool   ShowLivePrice  = true;                            // live bid/ask line, updated every second

string g_last_status_id = "";
string g_last_status_action = "";
string g_last_status_result = "";
const string PREFIX = "GSZ_";
bool     g_markup_on = false;
datetime g_last_live = 0;

//+------------------------------------------------------------------+
int OnInit()
{
   EventSetTimer(PollSeconds);
   WriteStatus();
   Print("GoldSniperZ chart controller started. Reading ", CommandFile);
   return(INIT_SUCCEEDED);
}

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
   EventKillTimer();
}

//+------------------------------------------------------------------+
// Read the whole command file into a key/value map (two parallel arrays).
bool ReadCommand(string &keys[], string &vals[], int &count)
{
   count = 0;
   int h = FileOpen(CommandFile, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
      return(false);
   while(!FileIsEnding(h))
   {
      string line = FileReadString(h);
      int eq = StringFind(line, "=");
      if(eq > 0)
      {
         ArrayResize(keys, count + 1);
         ArrayResize(vals, count + 1);
         keys[count] = StringSubstr(line, 0, eq);
         vals[count] = StringSubstr(line, eq + 1);
         count++;
      }
   }
   FileClose(h);
   return(true);
}

string Get(string &keys[], string &vals[], int count, string key)
{
   for(int i = 0; i < count; i++)
      if(keys[i] == key)
         return(vals[i]);
   return("");
}

//+------------------------------------------------------------------+
void OnTick()
{
   if(!ShowLivePrice || !g_markup_on)
      return;
   datetime now = TimeCurrent();
   if(now == g_last_live)
      return;                        // at most one update per second
   g_last_live = now;
   UpdateLivePrice();
}

// New York time (Eastern, with US daylight saving). DST starts the 2nd Sunday of March at 2am local (07:00 UTC)
// and ends the 1st Sunday of November at 2am local (06:00 UTC).
int NthSundayDay(int year, int month, int nth)
{
   MqlDateTime d;
   d.year = year; d.mon = month; d.day = 1; d.hour = 0; d.min = 0; d.sec = 0;
   TimeToStruct(StructToTime(d), d);
   int first = 1 + (7 - d.day_of_week) % 7;      // day_of_week: 0 = Sunday
   return(first + 7 * (nth - 1));
}

bool NYDaylightSaving(datetime utc)
{
   MqlDateTime t;
   TimeToStruct(utc, t);
   MqlDateTime s; s.year = t.year; s.mon = 3;  s.day = NthSundayDay(t.year, 3, 2); s.hour = 7; s.min = 0; s.sec = 0;
   MqlDateTime e; e.year = t.year; e.mon = 11; e.day = NthSundayDay(t.year, 11, 1); e.hour = 6; e.min = 0; e.sec = 0;
   return(utc >= StructToTime(s) && utc < StructToTime(e));
}

datetime NYTime()
{
   datetime utc = TimeGMT();
   return(utc + (NYDaylightSaving(utc) ? -4 : -5) * 3600);
}

void UpdateLivePrice()
{
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   int    dg  = (int)SymbolInfoInteger(_Symbol, SYMBOL_DIGITS);
   string obj = PREFIX + "live";
   bool created = (ObjectFind(0, obj) < 0);
   if(created)
   {
      ObjectCreate(0, obj, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, obj, OBJPROP_FONTSIZE, 10);
      ObjectSetInteger(0, obj, OBJPROP_COLOR, clrAqua);
      ObjectSetInteger(0, obj, OBJPROP_SELECTABLE, true);     // drag it with the mouse
      ObjectSetInteger(0, obj, OBJPROP_SELECTED, false);
      ObjectSetInteger(0, obj, OBJPROP_BACK, false);
      ObjectSetString(0, obj, OBJPROP_FONT, "Consolas");
   }
   // Every update: top-left anchoring. This also fixes a live line made by an older version, which was anchored to the right.
   ObjectSetInteger(0, obj, OBJPROP_CORNER, CORNER_LEFT_UPPER);
   ObjectSetInteger(0, obj, OBJPROP_ANCHOR, ANCHOR_LEFT_UPPER);
   if(created || LineOffChart(obj) || LiveAtDefault(obj))
   {
      int x, y;
      LiveDefaultPosition(x, y);
      ObjectSetInteger(0, obj, OBJPROP_XDISTANCE, x);
      ObjectSetInteger(0, obj, OBJPROP_YDISTANCE, y);
   }
   string text = "LIVE  " + _Symbol + "  bid " + DoubleToString(bid, dg) + "  ask " + DoubleToString(ask, dg)
               + "  updated " + TimeToString(NYTime(), TIME_SECONDS) + " ET";
   ObjectSetString(0, obj, OBJPROP_TEXT, text);
   ChartRedraw();
}

// True when a label sits outside the chart window, so it cannot be seen or clicked.
bool LineOffChart(string obj)
{
   int w = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS);
   int h = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS);
   int x = (int)ObjectGetInteger(0, obj, OBJPROP_XDISTANCE);
   int y = (int)ObjectGetInteger(0, obj, OBJPROP_YDISTANCE);
   return(x < 0 || y < 0 || x > w - 60 || y > h - 16);
}

// The live line starts at its default spot (below the explanation) until it is dragged.
bool LiveAtDefault(string obj)
{
   return(ObjectGetInteger(0, obj, OBJPROP_XDISTANCE) == 10 && ObjectGetInteger(0, obj, OBJPROP_YDISTANCE) == 22
          && ObjectFind(0, PREFIX + "text_0") >= 0);
}

int TextRows()
{
   int r = 0;
   while(ObjectFind(0, PREFIX + "text_" + IntegerToString(r)) >= 0)
      r++;
   return(r);
}

// Below the explanation box when there is one, otherwise top-left.
void LiveDefaultPosition(int &x, int &y)
{
   string first = PREFIX + "text_0";
   if(ObjectFind(0, first) >= 0)
   {
      x = (int)ObjectGetInteger(0, first, OBJPROP_XDISTANCE);
      y = (int)ObjectGetInteger(0, first, OBJPROP_YDISTANCE) + TextRows() * 16 + 12;
   }
   else
   {
      x = 10;
      y = 22;
   }
}

// Dragging any line of the explanation moves the whole box: the first line follows the mouse, the rest follow it.
void OnChartEvent(const int id, const long &lparam, const double &dparam, const string &sparam)
{
   if(id != CHARTEVENT_OBJECT_DRAG)
      return;
   string prefix = PREFIX + "text_";
   if(StringFind(sparam, prefix) != 0)
      return;
   int row = (int)StringToInteger(StringSubstr(sparam, StringLen(prefix)));
   int x = (int)ObjectGetInteger(0, sparam, OBJPROP_XDISTANCE);
   int y = (int)ObjectGetInteger(0, sparam, OBJPROP_YDISTANCE) - row * 16;
   int rows = TextRows();
   for(int r = 0; r < rows; r++)
   {
      string obj = prefix + IntegerToString(r);
      ObjectSetInteger(0, obj, OBJPROP_XDISTANCE, x);
      ObjectSetInteger(0, obj, OBJPROP_YDISTANCE, y + r * 16);
   }
   ChartRedraw();
}

//+------------------------------------------------------------------+
double IdKey(string id)
{
   double k = 0;
   for(int i = 0; i < StringLen(id); i++)
      k = MathMod(k * 31.0 + (double)StringGetCharacter(id, i), 1000000007.0);
   return(k);
}

string LastIdName()
{
   return("GSZ_last_" + IntegerToString(ChartID()));
}

void OnTimer()
{
   string keys[], vals[];
   int count = 0;
   if(ReadCommand(keys, vals, count))
   {
      string id = Get(keys, vals, count, "id");
      if(id != "")
      {
         double key = IdKey(id);
         bool done = GlobalVariableCheck(LastIdName()) && GlobalVariableGet(LastIdName()) == key;
         if(!done)
         {
            string action = Get(keys, vals, count, "action");
            string symbol = Get(keys, vals, count, "symbol");
            string tf     = Get(keys, vals, count, "timeframe");
            // A switch is needed when the pair OR the timeframe differs from what the chart shows.
            if(NeedsSwitch(symbol, tf))
            {
               // Mark the command done first, so a failed switch is not retried on every poll.
               // The restarted EA draws the setup from the next command, a few seconds later.
               GlobalVariableSet(LastIdName(), key);
               g_last_status_id = id;
               g_last_status_action = action;
               SwitchChart(symbol, tf);
               return;
            }
            if(action == "markup")
            {
               g_markup_on = true;
               DrawSetup(symbol, keys, vals, count);
            }
            else if(action == "clear")
            {
               g_markup_on = false;
               ClearDrawings();
            }
            GlobalVariableSet(LastIdName(), key);
            g_last_status_id = id;
            g_last_status_action = action;
            g_last_status_result = "OK";
         }
      }
   }
   WriteStatus();
}

// Status for the backend and dashboard: which pair this chart is on, and the last command's result.
void WriteStatus()
{
   string name = CommandFile;
   if(StringFind(name, "chart_") >= 0)
      StringReplace(name, "chart_", "status_");
   else
      name = "goldsniperz_status_default.txt";     // never overwrite the command file
   int h = FileOpen(name, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
      return;
   FileWriteString(h, "chart_symbol=" + _Symbol + "\n");
   FileWriteString(h, "chart_period=" + StringSubstr(EnumToString(_Period), 7) + "\n");
   FileWriteString(h, "last_id=" + g_last_status_id + "\n");
   FileWriteString(h, "last_action=" + g_last_status_action + "\n");
   FileWriteString(h, "result=" + g_last_status_result + "\n");
   FileWriteString(h, "updated=" + TimeToString(NYTime(), TIME_SECONDS) + " ET\n");
   FileClose(h);
}

//+------------------------------------------------------------------+
ENUM_TIMEFRAMES ParseTimeframe(string tf)
{
   if(tf == "M1")  return(PERIOD_M1);
   if(tf == "M5")  return(PERIOD_M5);
   if(tf == "M15") return(PERIOD_M15);
   if(tf == "H1")  return(PERIOD_H1);
   if(tf == "H4")  return(PERIOD_H4);
   return(PERIOD_M15);
}

bool NeedsSwitch(string symbol, string tf)
{
   if(symbol == "")
      return false;
   return (symbol != _Symbol || ParseTimeframe(tf) != _Period);
}

//+------------------------------------------------------------------+
void SwitchChart(string symbol, string tf)
{
   if(symbol == "")
      return;
   SymbolSelect(symbol, true);                       // make sure the pair is in Market Watch
   if(!ChartSetSymbolPeriod(0, symbol, ParseTimeframe(tf)))
   {
      g_last_status_result = "FAILED switching to " + symbol + " err " + IntegerToString(GetLastError());
      Print("Could not switch chart to ", symbol, " err ", GetLastError());
   }
   ChartRedraw();
}

//+------------------------------------------------------------------+
void ClearDrawings()
{
   for(int i = ObjectsTotal(0, -1, -1) - 1; i >= 0; i--)
   {
      string n = ObjectName(0, i, -1, -1);
      if(StringFind(n, PREFIX) == 0 && StringFind(n, "text_") < 0 && StringFind(n, "panel") < 0 && n != PREFIX + "live")
         ObjectDelete(0, n);
   }
   ChartRedraw();
}

//+------------------------------------------------------------------+
// Draw one horizontal line for each level the backend sent.
color LevelColor(string name)
{
   if(name == "swing_high")  return(clrTomato);
   if(name == "swing_low")   return(clrLimeGreen);
   if(name == "equilibrium") return(clrGold);
   if(name == "entry")       return(clrDeepSkyBlue);
   if(name == "stop")        return(clrRed);
   if(name == "target")      return(clrSpringGreen);
   return(clrSilver);
}

void DrawLine(string name, double price, color c, ENUM_LINE_STYLE style)
{
   string obj = PREFIX + name;
   ObjectDelete(0, obj);
   ObjectCreate(0, obj, OBJ_HLINE, 0, 0, price);
   ObjectSetInteger(0, obj, OBJPROP_COLOR, c);
   ObjectSetInteger(0, obj, OBJPROP_STYLE, style);
   ObjectSetInteger(0, obj, OBJPROP_WIDTH, 1);
   ObjectSetInteger(0, obj, OBJPROP_SELECTABLE, true);
   ObjectSetString(0, obj, OBJPROP_TEXT, name + " " + DoubleToString(price, _Digits));
}

void DrawSetup(string symbol, string &keys[], string &vals[], int count)
{
   ClearDrawings();
   if(symbol != _Symbol)
      return;                       // the chart shows another pair; its levels do not belong here

   for(int i = 0; i < count; i++)
   {
      if(StringFind(keys[i], "level_") != 0)
         continue;
      string name = StringSubstr(keys[i], 6);
      // Exactly three lines on the chart: red swing high, yellow equilibrium, green swing low. Nothing else.
      if(name != "swing_high" && name != "equilibrium" && name != "swing_low")
         continue;
      double price = StringToDouble(vals[i]);
      ENUM_LINE_STYLE style = STYLE_SOLID;
      if(name == "stop" || name == "target")
         style = STYLE_DASH;
      DrawLine(name, price, LevelColor(name), style);
   }

   // Explanation box in the middle of the chart, wrapped, and movable with the mouse.
   string text = Get(keys, vals, count, "text");
   int rows = DrawExplanation(text);
   for(int r = rows; r < 60; r++)
      ObjectDelete(0, PREFIX + "text_" + IntegerToString(r));
   ChartRedraw();
}

//+------------------------------------------------------------------+
// Wrap the text into lines and draw them as selectable labels. The box keeps the position the user dragged
// the first line to; if that position is off the chart (or the chart was small when it was drawn), it is moved back on.
int DrawExplanation(string text)
{
   if(text == "")
      return(0);
   string words[];
   int n = StringSplit(text, ' ', words);
   string lines[];
   int rows = 0;
   string line = "";
   for(int i = 0; i < n; i++)
   {
      string candidate = (line == "") ? words[i] : line + " " + words[i];
      if(StringLen(candidate) > TextWidthChars && line != "")
      {
         ArrayResize(lines, rows + 1);
         lines[rows++] = line;
         line = words[i];
      }
      else
         line = candidate;
   }
   if(line != "")
   {
      ArrayResize(lines, rows + 1);
      lines[rows++] = line;
   }

   int w = (int)ChartGetInteger(0, CHART_WIDTH_IN_PIXELS);
   int h = (int)ChartGetInteger(0, CHART_HEIGHT_IN_PIXELS);
   int longest = 0;
   for(int r = 0; r < rows; r++)
      longest = MathMax(longest, StringLen(lines[r]));
   int box_w = longest * 7 + 16;          // Consolas 10 is about 7 pixels a character
   int box_h = rows * 16 + 8;
   int x, y;
   string first = PREFIX + "text_0";
   if(ObjectFind(0, first) < 0)
   {                                  // first time: centred. After that, it stays where it was dragged.
      x = (w - box_w) / 2;
      y = (h - box_h) / 2;
   }
   else
   {
      x = (int)ObjectGetInteger(0, first, OBJPROP_XDISTANCE);
      y = (int)ObjectGetInteger(0, first, OBJPROP_YDISTANCE);
   }
   x = MathMax(8, MathMin(x, w - box_w));   // never off the chart
   y = MathMax(8, MathMin(y, h - box_h));

   for(int r = 0; r < rows; r++)
      MakeLabel(r, lines[r], x, y);

   // Dark backing panel behind the explanation, so the words stay readable over the candles.
   string panel = PREFIX + "panel";
   if(ObjectFind(0, panel) < 0)
   {
      ObjectCreate(0, panel, OBJ_RECTANGLE_LABEL, 0, 0, 0);
      ObjectSetInteger(0, panel, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, panel, OBJPROP_BORDER_TYPE, BORDER_FLAT);
      ObjectSetInteger(0, panel, OBJPROP_COLOR, C'70,120,255');
      ObjectSetInteger(0, panel, OBJPROP_BACK, false);
      ObjectSetInteger(0, panel, OBJPROP_SELECTABLE, false);
      ObjectSetInteger(0, panel, OBJPROP_ZORDER, 0);
   }
   ObjectSetInteger(0, panel, OBJPROP_BGCOLOR, C'6,8,26');
   ObjectSetInteger(0, panel, OBJPROP_XDISTANCE, x - 8);
   ObjectSetInteger(0, panel, OBJPROP_YDISTANCE, y - 4);
   ObjectSetInteger(0, panel, OBJPROP_XSIZE, box_w);
   ObjectSetInteger(0, panel, OBJPROP_YSIZE, box_h);
   return(rows);
}

void MakeLabel(int row, string text, int x, int y)
{
   string obj = PREFIX + "text_" + IntegerToString(row);
   if(ObjectFind(0, obj) < 0)
   {
      ObjectCreate(0, obj, OBJ_LABEL, 0, 0, 0);
      ObjectSetInteger(0, obj, OBJPROP_CORNER, CORNER_LEFT_UPPER);
      ObjectSetInteger(0, obj, OBJPROP_ANCHOR, ANCHOR_LEFT_UPPER);
      ObjectSetInteger(0, obj, OBJPROP_COLOR, clrWhite);
      ObjectSetInteger(0, obj, OBJPROP_FONTSIZE, 10);
      ObjectSetInteger(0, obj, OBJPROP_SELECTABLE, true);   // drag the first line with the mouse
      ObjectSetInteger(0, obj, OBJPROP_SELECTED, false);
      ObjectSetInteger(0, obj, OBJPROP_BACK, false);
      ObjectSetString(0, obj, OBJPROP_FONT, "Consolas");
   }
   ObjectSetString(0, obj, OBJPROP_TEXT, text);
   ObjectSetInteger(0, obj, OBJPROP_ZORDER, 10);          // words sit above the backing panel
   ObjectSetInteger(0, obj, OBJPROP_XDISTANCE, x);
   ObjectSetInteger(0, obj, OBJPROP_YDISTANCE, y + row * 16);
}
