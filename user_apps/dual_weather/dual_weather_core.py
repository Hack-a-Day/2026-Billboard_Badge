"""Dual Weather: logic with no hardware or LVGL dependencies.

Runs on the badge (MicroPython) and under CPython for testing.
Data comes from Open-Meteo (https://open-meteo.com), free, no API key.
"""

import time

CONFIG_FILE = "/data/dual_weather.json"
CACHE_FILE = "/data/dual_weather_cache.json"
WIFI_FILE = "/data/wlan_credentials.json"   # same file and format as the HTTP Poller app

DEFAULT_CONFIG = {
    "locations": [
        {"name": "Chicago", "lat": 41.8781, "lon": -87.6298, "timezone": "America/Chicago"},
        {"name": "Los Angeles", "lat": 34.0522, "lon": -118.2437, "timezone": "America/Los_Angeles"},
    ],
    "timezone": "America/Chicago",  # for places without their own "timezone"
    "units": "imperial",       # "imperial" (F, mph, in) or "metric" (C, km/h, mm)
    "update_hour": 2,          # local hour of the daily refresh
    "autostart": False,        # open Dual Weather at boot instead of the app menu
    "deep_sleep": False,       # battery mode: deep sleep between refreshes
    "awake_minutes": 10,       # after a reset or button wake, stay awake this long before sleeping
    "retry_minutes": 15,       # wait after a failed refresh
    "accent_red": True,        # city names and highs in red (red refresh is slower)
    "rain_border": True,       # bold red border when rain is expected today
    "rain_threshold": 50,      # % chance of precipitation that counts as "rain expected"
    "forecast_days": 16,       # days fetched; the "next dry day" search looks this far (max 16)
}

# Drizzle, rain, freezing rain, rain showers, thunderstorms (not snow, fog or clouds)
RAIN_CODES = (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99)

_WMO = {
    0: "Clear",
    1: "Mostly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Light freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers",
    81: "Showers",
    82: "Heavy showers",
    85: "Snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorms",
    96: "T-storms, hail",
    99: "T-storms, heavy hail",
}

_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

DAILY_FIELDS = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
    "precipitation_sum",
    "snowfall_sum",
    "rain_sum",
    "showers_sum",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "sunrise",
    "sunset",
)


def merged_config(user):
    cfg = dict(DEFAULT_CONFIG)
    if user:
        cfg.update(user)
    return cfg


def condition(code):
    if code is None:
        return "?"
    return _WMO.get(int(code), "Code %d" % int(code))


def units(cfg):
    if cfg.get("units") == "metric":
        return {"temp": "C", "speed": "km/h", "precip": "mm"}
    return {"temp": "F", "speed": "mph", "precip": "in"}


def build_url(cfg, https=True):
    locs = cfg["locations"]
    lat = ",".join("%.4f" % l["lat"] for l in locs)
    lon = ",".join("%.4f" % l["lon"] for l in locs)
    q = [
        "latitude=" + lat,
        "longitude=" + lon,
        "daily=" + ",".join(DAILY_FIELDS),
        "forecast_days=%d" % max(3, min(16, int(cfg.get("forecast_days", 16)))),
        # One zone per place: each place's days, sunrise and sunset are in its own local time.
        # The first place's zone sets the header date and the daily update hour.
        "timezone=" + ",".join(
            l.get("timezone", cfg["timezone"]).replace("/", "%2F") for l in locs),
    ]
    if cfg.get("units") != "metric":
        q += ["temperature_unit=fahrenheit", "wind_speed_unit=mph", "precipitation_unit=inch"]
    scheme = "https" if https else "http"
    return scheme + "://api.open-meteo.com/v1/forecast?" + "&".join(q)


def parse_response(raw, cfg):
    """Open-Meteo JSON (dict for one location, list for several) -> compact dict."""
    if isinstance(raw, dict):
        if raw.get("error"):
            raise ValueError("Open-Meteo: %s" % raw.get("reason"))
        raw = [raw]
    if len(raw) != len(cfg["locations"]):
        raise ValueError("expected %d locations, got %d" % (len(cfg["locations"]), len(raw)))
    places = []
    for loc, item in zip(cfg["locations"], raw):
        d = item["daily"]
        days = []
        for i in range(len(d["time"])):
            day = {"date": d["time"][i]}
            for f in DAILY_FIELDS:
                vals = d.get(f)
                day[f] = vals[i] if vals else None
            days.append(day)
        places.append({"name": loc["name"], "days": days})
    return {
        "places": places,
        "utc_offset": raw[0].get("utc_offset_seconds", 0),
        "tz_abbr": raw[0].get("timezone_abbreviation", ""),
    }


# ---- dates and times -------------------------------------------------------

def weekday(y, m, d):
    """0 = Monday (Sakamoto)."""
    t = (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)
    if m < 3:
        y -= 1
    sun0 = (y + y // 4 - y // 100 + y // 400 + t[m - 1] + d) % 7  # 0 = Sunday
    return (sun0 + 6) % 7


def split_date(iso):
    return int(iso[0:4]), int(iso[5:7]), int(iso[8:10])


def long_date(iso):
    y, m, d = split_date(iso)
    return "%s, %s %d" % (_DAYS[weekday(y, m, d)], _MONTHS[m - 1], d)


def short_day(iso):
    y, m, d = split_date(iso)
    return _DAYS[weekday(y, m, d)][:3]


def clock12(h, mi):
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return "%d:%02d %s" % (h12, mi, suffix)


def iso_clock(iso):
    """'2026-12-05T07:02' -> '7:02 AM'."""
    if not iso or "T" not in iso:
        return "--"
    hm = iso.split("T")[1]
    return clock12(int(hm[0:2]), int(hm[3:5]))


def local_tuple(utc_secs, offset):
    return time.gmtime(int(utc_secs) + int(offset))


def update_day(utc_secs, offset, update_hour):
    """The 'weather day' a moment belongs to. It rolls over at update_hour local."""
    t = time.gmtime(int(utc_secs) + int(offset) - int(update_hour) * 3600)
    return "%04d-%02d-%02d" % (t[0], t[1], t[2])


def seconds_until(utc_secs, offset, hour, minimum=60):
    """Seconds from now until the next local hour:00."""
    t = local_tuple(utc_secs, offset)
    sod = t[3] * 3600 + t[4] * 60 + t[5]
    delta = (hour * 3600 - sod) % 86400
    if delta < minimum:
        delta += 86400
    return delta


def is_due(cache, utc_secs, update_hour):
    if not cache or "fetched_day" not in cache:
        return True
    return update_day(utc_secs, cache.get("utc_offset", 0), update_hour) != cache["fetched_day"]


def rain_expected(day, threshold=50):
    """Today's rain call for one place.

    Yes if the day's weather code is a rain type, or if the chance of precipitation
    is at least `threshold` % and some of the forecast precipitation is rain
    (not snow). Missing fields count as no rain.
    """
    code = day.get("weather_code")
    if code is not None and int(code) in RAIN_CODES:
        return True
    prob = day.get("precipitation_probability_max")
    liquid = (day.get("rain_sum") or 0) + (day.get("showers_sum") or 0)
    return prob is not None and prob >= threshold and liquid > 0


def next_dry_day(days, threshold=50):
    """Index of the first day after today (1 = tomorrow) with no rain expected, or None.
    Today is never the answer."""
    for i in range(1, len(days)):
        if not rain_expected(days[i], threshold):
            return i
    return None


def dry_line(days, threshold=50):
    i = next_dry_day(days, threshold)
    if i is None:
        return "No dry day in the next %d days" % max(0, len(days) - 1)
    if i == 1:
        return "Next dry day: Tomorrow"
    y, m, d = split_date(days[i]["date"])
    return "Next dry day: %s, %s %d" % (_DAYS[weekday(y, m, d)][:3], _MONTHS[m - 1], d)


def rain_places(data, threshold=50):
    """Names of the places where rain is expected today."""
    return [p["name"] for p in data["places"] if p["days"] and rain_expected(p["days"][0], threshold)]


# ---- display text ----------------------------------------------------------

def _num(v, fmt="%d"):
    if v is None:
        return "--"
    if fmt == "%d":
        return "%d" % round(v)
    return fmt % v


def place_lines(place, u, threshold=50):
    """Text for one location column."""
    today = place["days"][0]
    deg = "\u00b0"
    lines = {
        "name": place["name"],
        "condition": condition(today["weather_code"]),
        "high": "High " + _num(today["temperature_2m_max"]) + deg,
        "low": "Low " + _num(today["temperature_2m_min"]) + deg,
        "precip": "Precip %s%%   %s %s" % (
            _num(today["precipitation_probability_max"]),
            _num(today["precipitation_sum"], "%.2f" if u["precip"] == "in" else "%.1f"),
            u["precip"],
        ),
        "wind": "Wind %s %s, gusts %s" % (
            _num(today["wind_speed_10m_max"]), u["speed"], _num(today["wind_gusts_10m_max"])),
        "sun": "Sunrise %s   Sunset %s" % (
            iso_clock(today["sunrise"])[:-3], iso_clock(today["sunset"])[:-3]),
        "snow": None,
        "later": [],
        "dry": dry_line(place["days"], threshold),
    }
    snow = today.get("snowfall_sum")
    if snow:
        unit = "in" if u["precip"] == "in" else "cm"   # Open-Meteo snowfall is cm in metric
        lines["snow"] = "Snow %s %s" % (_num(snow, "%.1f"), unit)
    for day in place["days"][1:3]:
        lines["later"].append("%s  %s%s/%s%s  %s%%  %s" % (
            short_day(day["date"]),
            _num(day["temperature_2m_max"]), deg,
            _num(day["temperature_2m_min"]), deg,
            _num(day["precipitation_probability_max"]),
            condition(day["weather_code"]),
        ))
    return lines
