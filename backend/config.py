"""Tablet dashboard configuration.

Everything you might reasonably want to tweak lives here.
Restart the backend after editing.
"""

# --- Weather cities (気象庁 JMA area codes + lat/lon for the hourly forecast) -
# JMA weather uses area_code (forecast endpoint) + class10_code (sub-region);
# codes from https://www.jma.go.jp/bosai/common/const/area.json . lat/lon feed
# the met.no hourly forecast. Each device picks a city in Settings (tap the city
# name in the top-left). Add a city by appending a row (id must be unique).
# city_code (optional) is the municipality in area.json's class20s: 気象警報・注意報
# are looked up by it, or by the whole class10 sub-region without it. Cities JMA
# splits (横浜, 仙台, 神戸, 広島) name the part their lat/lon is in.
CITIES = [
    {"id": "tokyo",     "city_name": "東京",   "area_code": "130000", "class10_code": "130010", "city_code": "1310400", "lat": 35.69, "lon": 139.69},
    {"id": "osaka",     "city_name": "大阪",   "area_code": "270000", "class10_code": "270000", "city_code": "2710000", "lat": 34.69, "lon": 135.50},
    {"id": "nagoya",    "city_name": "名古屋", "area_code": "230000", "class10_code": "230010", "city_code": "2310000", "lat": 35.18, "lon": 136.91},
    {"id": "yokohama",  "city_name": "横浜",   "area_code": "140000", "class10_code": "140010", "city_code": "1410012", "lat": 35.44, "lon": 139.64},
    {"id": "kyoto",     "city_name": "京都",   "area_code": "260000", "class10_code": "260010", "city_code": "2610000", "lat": 35.01, "lon": 135.77},
    {"id": "kobe",      "city_name": "神戸",   "area_code": "280000", "class10_code": "280010", "city_code": "2811000", "lat": 34.69, "lon": 135.20},
    {"id": "sapporo",   "city_name": "札幌",   "area_code": "016000", "class10_code": "016010", "city_code": "0110000", "lat": 43.06, "lon": 141.35},
    {"id": "sendai",    "city_name": "仙台",   "area_code": "040000", "class10_code": "040010", "city_code": "0410001", "lat": 38.27, "lon": 140.87},
    {"id": "hiroshima", "city_name": "広島",   "area_code": "340000", "class10_code": "340010", "city_code": "3410100", "lat": 34.39, "lon": 132.46},
    {"id": "fukuoka",   "city_name": "福岡",   "area_code": "400000", "class10_code": "400010", "city_code": "4013000", "lat": 33.59, "lon": 130.40},
    {"id": "kanazawa",  "city_name": "金沢",   "area_code": "170000", "class10_code": "170010", "city_code": "1720100", "lat": 36.56, "lon": 136.66},
    {"id": "naha",      "city_name": "那覇",   "area_code": "471000", "class10_code": "471010", "city_code": "4720100", "lat": 26.21, "lon": 127.68},
]
DEFAULT_CITY = "tokyo"   # id from CITIES; each device can override in Settings

# --- News feeds (headlines only) --------------------------------------------
# A feed group is {"mode", "urls"}. Broken feeds are skipped silently.
#   "ranked" – keep the feed's own order. Google News Top ranks stories by how many
#              outlets cover them, so genuinely big events float to the top → 大事件流.
#   "recent" – merge all feeds, dedupe, sort newest-first (good for a topic stream).

# 主要ニュース column (fixed): Google News Top, importance-ranked.
NEWS_JAPAN = {"mode": "ranked", "urls": [
    "https://news.google.com/rss?hl=ja&gl=JP&ceid=JP:ja",
]}

# AI/テック column: each device picks one source group in Settings (→ AI ソース).
# "lang" tags the column so Chinese/Japanese render with the right font (no Han
# unification). Add a group by appending a row (unique id + display name + feeds).
AI_SOURCES = [
    {"id": "cn", "name": "中文", "lang": "zh", "mode": "recent", "urls": [
        "https://www.qbitai.com/feed",           # 量子位 (AI)
        "https://www.solidot.org/index.rss",     # Solidot 奇客 (极客/AI)
    ]},
    {"id": "jp", "name": "日本語", "lang": "ja", "mode": "recent", "urls": [
        "https://rss.itmedia.co.jp/rss/2.0/aiplus.xml",   # ITmedia AI+
    ]},
    {"id": "global", "name": "Global", "lang": "en", "mode": "recent", "urls": [
        # Hacker News. Do NOT add &count=N: hnrss answers the search query fine
        # without it (20 items, well over NEWS_MAX_PER_CATEGORY) but with count it
        # intermittently returns an EMPTY feed or hangs past our 15s timeout —
        # measured 0 items on 3 of 4 fast responses plus one outright timeout,
        # versus 20 items on 4 of 4 without it.
        "https://hnrss.org/newest?q=AI+OR+LLM+OR+OpenAI+OR+Anthropic",
    ]},
]
DEFAULT_AI_SOURCE = "cn"   # id from AI_SOURCES; each device can override in Settings

NEWS_MAX_PER_CATEGORY = 15   # max headlines kept per column (alerts + Google News share this cap);
                             # more room in portrait — the frontend hides what does not fit

# --- Severe real-time alerts (特務機関NERV / @UN_NERV; aggregates JMA + Jアラート) -
# NERV also posts every prefecture's routine advisory, so we keep only titles that
# signal a genuinely severe event. Usually empty — it lights up only when it matters,
# and those items are pinned to the top of the main-news column, highlighted.
ALERT_FEED = "https://unnerv.jp/@UN_NERV.rss"
# not a bare 噴火: that also matches the routine 噴火に関する火山観測報 of 諏訪之瀬島 & co.
ALERT_KEYWORDS = ["特別警報", "危険警報", "津波", "緊急地震速報", "噴火警報", "噴火速報", "Ｊアラート", "Jアラート", "記録的短時間大雨"]
# A post matching a key here is pinned only if its text also contains the value.
# NERV posts every 緊急地震速報 予報 bulletin (【緊急地震速報 第N報】, routine, and the
# quake screen already shows it); only its 警報 post carries 強い揺れに警戒.
ALERT_ONLY_IF = {"緊急地震速報": "強い揺れに警戒"}
ALERT_MAX = 3
# A pinned row normally leaves when NERV's RSS (its newest 20 posts) moves past it;
# this caps it anyway — also when NERV is down and the last-good rows would stay forever.
ALERT_MAX_AGE = 12 * 3600   # seconds since the post
# The alert feed is polled on its own clock, faster than the news, and any change is
# pushed to the tablets over the WebSocket at once (they then refetch /api/news).
# A tsunami warning riding along with the 5-minute news refresh — plus the tablets'
# own 5-minute poll — could take ~10 minutes to reach the wall; this brings it to
# about a minute. Polls are conditional (ETag/If-Modified-Since), so an unchanged
# feed costs a few hundred bytes.
ALERT_REFRESH = 60
# The subset that also gets a full-width banner on the tablets (a red line in the
# news column is invisible from across a room). Deliberately narrower than
# ALERT_KEYWORDS: 緊急地震速報 already takes the screen over via the quake path,
# and 記録的短時間大雨 fires several times a season. Matched against the full toot
# text; a post announcing a lift (解除) never banners.
ALERT_BANNER_KEYWORDS = ["大津波警報", "津波警報", "津波注意報", "特別警報", "Ｊアラート", "Jアラート", "噴火警報"]

# --- 気象警報・注意報 for the device's own city (気象庁, free, no key) -----------
# Shown next to the city name; a 危険警報 (警戒レベル4) or 特別警報 (5) there also takes
# the full-width banner. Conditional requests; a change is pushed to the tablets.
WARNING_REFRESH = 180
WARNING_MAX_AGE = 3600     # s without a successful fetch: say "unknown", not hours-old warnings

# --- Earthquake (P2P地震情報 v2 WebSocket, free, no key) ---------------------
P2P_WS_URL = "wss://api.p2pquake.net/v2/ws"

# 緊急地震速報 from Wolfx's JMA EEW relay (free, no key). P2P relays only the 警報
# (5弱+ predicted), so without this a 震度3–4 quake shows nothing until JMA's 震度速報,
# ~90 s after the shaking starts; a 予報 goes out seconds after detection. Wolfx is
# also a second path for 警報 (whichever source is first). Optional: while Wolfx is
# down the behaviour is exactly P2P-only. "" disables it.
WOLFX_EEW_WS_URL = "wss://ws-api.wolfx.jp/jma_eew"
WOLFX_EEW_MAX_AGE = 180   # older reports (s, by JMA's announce time) are replays, not news

# Backup 地震情報 source (気象庁 XML feed, free, no key). P2P is a single point of
# failure for the one feature here that actually matters, so when its WebSocket has
# been down for EARTHQUAKE_FALLBACK_AFTER seconds the backend starts polling JMA
# directly. It is a safety net, not a replacement: polling lags the push by up to a
# minute and JMA's public feed carries no EEW, so while P2P is down 緊急地震速報
# come from Wolfx alone. The 🗾 button turns amber on every tablet whenever this is
# in play.
# Set EARTHQUAKE_FALLBACK_AFTER = 0 to disable the fallback entirely.
JMA_QUAKE_FEED = "https://www.data.jma.go.jp/developer/xml/feed/eqvol.xml"
EARTHQUAKE_FALLBACK_AFTER = 300   # P2P silent this long (s) → start polling JMA
EARTHQUAKE_FALLBACK_POLL = 60     # how often to poll JMA while P2P is down (s)
# While P2P is up the feed is still checked, rarely and conditionally (a 304 costs
# a few hundred bytes), so that we always know what JMA has already published.
# Without that, the moment the fallback arms it either has to spend a whole poll
# interval learning the feed before it may publish, or — after a first outage —
# replays every report JMA issued while P2P was up as a fresh full-screen alert.
EARTHQUAKE_STANDBY_POLL = 300
# Keep the earthquake screen this long. Keep it ABOVE 60: a tablet whose WebSocket
# is down learns about a quake from its 60-second poll of /api/earthquake/current,
# which only returns events still inside this window.
EARTHQUAKE_HOLD_SECONDS = 120
EARTHQUAKE_SHOW_TEST = False    # show EEW drill (訓練) messages as full-screen?
EARTHQUAKE_RECENT_COUNT = 5     # how many recent quakes the 🗾 button lets you browse
# Default full-screen 震度 threshold for a new device (each device can change it in
# Settings; smaller quakes stay in the 🗾 list without a full-screen alert).
# Codes: 10=1 20=2 30=3 40=4 45=5弱 50=5強 55=6弱 60=6強 70=7 . Default 30 (震度3+).
# An EEW whose predicted intensity is still unknown (-1) full-screens regardless.
EARTHQUAKE_MIN_SCALE = 30

# Cap on simultaneously connected tablets. Each open /ws socket is one entry in a
# set and one recipient per alert; a handful of wall screens is the intended scale.
# The limit exists so a runaway/looping client can't grow the set without bound.
MAX_WS_CLIENTS = 32

# --- UI ---------------------------------------------------------------------
DEFAULT_LANGUAGE = "ja"   # ja / zh / en (UI chrome only; content stays in its source language). Each device can override.
# Default for the top-bar 🔗 button: an http(s) page shown full screen in a frame
# (e.g. a home-control panel on the LAN). "" = no button. A device that sets its
# own link in Settings uses that instead; clearing it there falls back to this.
# A LAN address belongs in config_local.py (see the end of this file), not here.
# A page on this same host (another port of it) shares one browser process with the
# dashboard: while it holds a confirm()/alert() open, the dashboard is frozen too —
# earthquake screen included. Give such a page another hostname, or no dialogs.
CUSTOM_LINK = ""

# --- Demo -------------------------------------------------------------------
# When True, /api/demo/quake and /api/demo/eew inject a sample event so you can
# preview the earthquake screen.
#
# OFF by default, deliberately. Those routes are unauthenticated GETs: anyone who
# can reach the port — and any link prefetch, browser speculative navigation or
# crawler that happens across the URL — can put a fake full-screen earthquake alert
# on every tablet. False alarms are how people learn to ignore real ones, and the
# alert is the only part of this dashboard that can actually matter.
#
# Flip to True while you set the wall screen up, look at the takeover, flip it back.
# While it is on, the backend logs a WARNING on every start so you don't forget.
ENABLE_DEMO = False

# --- Hourly forecast (met.no / yr.no, free, no key; needs a User-Agent) -----
HOURLY_REFRESH = 1800   # hourly forecast refreshed every 30 min
HOURLY_COUNT = 12       # how many points the strip shows (rolling, from the current hour)
HOURLY_STEP = 2         # hours between points (2 → 12 points cover a full day)

# --- Weekly forecast --------------------------------------------------------
WEEKLY_COUNT = 6    # days shown in the weekly strip (fixed; JMA gives 6–7 → capped)

# --- Rain radar (気象庁 ナウキャスト + 降水短時間予報 tiles, 地理院 base map; free, no key)
# The ☔ button loops the past hour of observed rain, then the forecast, around the
# device's city. Tiles go through the backend (the page's CSP is 'self' only) and
# are cached there; see backend/radar.py.
RADAR_ZOOM = 8         # map zoom; 8 ≈ 0.5 km/px, ~600 km across a 1280-px screen (JMA serves 6–10)
RADAR_PAST_MIN = 60    # minutes of observed rain before "now"
RADAR_STEP_MIN = 30    # minutes between frames up to +1 h (multiple of 5; the nowcast is 5-minutely)
RADAR_HOURS = 6        # forecast horizon (h); hourly frames after +1 h. JMA's 10-minute runs end at +6 h
# While the earthquake screen is up, the 降水短時間予報 for the next N hours loops over
# its map, one frame per hour at zoom RADAR_QUAKE_ZOOM — 6, the coarsest zoom JMA's
# rain tiles carry data at (z≤5 is blank). Hours 7–12 are a 5-km numerical forecast
# (JMA's hourly runs), coarser and less accurate than 1–6.
RADAR_QUAKE_HOURS = 12
RADAR_QUAKE_ZOOM = 6

# "Rain in 20 min" next to the city name: the nowcast over the city for the next hour
# (backend/radar.py fetch_point). Asked for only while a tablet is on.
RAIN_SOON_REFRESH = 300

# --- Exchange rate (open.er-api.com, free, no key; ~daily rates) -------------
# The bottom widget shows both directions with decimals: "1 元 = 23.802 円" and
# "1 円 = … 元". When a side's integer part would be < 1, BOTH amounts scale ×10
# until it isn't (e.g. "1 円 = 0.042 元" → "100 円 = 4.201 元").
FX_BASE = "CNY"
FX_QUOTE = "JPY"
FX_BASE_LABEL = "元"    # short display label per currency
FX_QUOTE_LABEL = "円"
FX_REFRESH = 21600   # 6h; open.er-api free rates only update ~once a day

# --- Anime (AniList, Jikan / MyAnimeList fallback; free, no key) -----------
# The 新番 slot shows the broadcast day (00:00 today → 05:59 tomorrow) in time order.
# Refreshed every 6h, aligned to 00/06/12/18 JST so the day rolls over at midnight.
ANIME_REFRESH = 21600   # 6 hours
# Safety cap on rows served, NOT an editorial one: the list is chronological and
# the panel itself picks what to show (from 18:00 on, only what has not aired).
# Cutting the tail at 24 dropped exactly the late-night 24:00–29:59 shows on a
# busy day. A full weekday page from Jikan is ~25 shows; two of them fit here.
ANIME_COUNT = 60

# --- Japanese holidays (holidays-jp, free, no key) --------------------------
# The 為替 slot's 3rd line counts down to the next holiday. The day count itself
# is computed client-side each render, so this only needs an occasional refresh.
HOLIDAY_REFRESH = 43200   # 12 hours

# --- Refresh intervals (seconds) --------------------------------------------
WEATHER_REFRESH = 600
NEWS_REFRESH = 300

# --- Per-deployment overrides -------------------------------------------------
# Optional backend/config_local.py (git-ignored): plain `NAME = value` lines that
# replace any setting above on this one server — e.g. CUSTOM_LINK pointing at a
# LAN page — so local values never land in the repo and `git pull` stays clean.
try:
    from config_local import *  # noqa: F401,F403
except ModuleNotFoundError as e:
    if e.name != "config_local":
        raise                       # a broken import INSIDE config_local.py: say so, don't drop every override
