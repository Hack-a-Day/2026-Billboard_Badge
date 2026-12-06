# Dual Weather

Today's forecast for two places (Work and Home) side by side on the e-paper.
Made to be externally powered and auto refresh every day at 2:00 AM.
The example settings show Chicago and Los Angeles; change the places in `dual_weather.json`.
Data comes from [Open-Meteo](https://open-meteo.com) (free, no API key).

![Dual Weather on the badge](dual_weather_preview.png)

Each column shows today's conditions, high/low, chance and amount of precipitation, snow (when
there is any), wind and gusts, sunrise/sunset, the next two days, and the next dry day. A bold red
border goes around the whole screen when rain is expected today in either place.

## Install

From the repo root, with the badge on USB:

```bash
cp user_apps/dual_weather/wlan_credentials.sample.json ~/wlan_credentials.json   # edit: your Wi-Fi
mpremote cp user_apps/dual_weather/dual_weather_core.py :lib/dual_weather_core.py
mpremote cp user_apps/dual_weather/dual_weather.py :apps/dual_weather.py
mpremote cp user_apps/dual_weather/dual_weather.json :data/dual_weather.json
mpremote cp ~/wlan_credentials.json :data/wlan_credentials.json
mpremote reset
```

- `data/wlan_credentials.json` is the same file the HTTP Poller app uses: a list of
  `{"ssid": ..., "key": ...}`, tried in order. Use a 2.4 GHz network.
- `data/dual_weather.json` is optional; without it the defaults below are used.
- Works on a badge as shipped (factory image) and on the current firmware in this repo; it needs
  nothing beyond the stock firmware (`requests`, `ntptime`, `network` and LVGL are built in).
  On the factory image a redraw takes ~15 s of rendering before the panel refresh, and the
  buttons don't respond during it.

## Use

- Pick Dual Weather from the app menu. To have the badge open it at power-on instead of the
  menu, set `"autostart": true`. Menu +/- still switch apps as usual.
- **A**: fetch a new forecast now (LEDs blue while fetching). Ignored while the screen is still
  updating.
- The first time it opens after a power-on or RESET it fetches a fresh forecast.
- The daily refresh runs while Dual Weather is the open app. If you come back to it after 2 AM
  has passed, it catches up.
- If a fetch fails, the last forecast stays up, the footer says "Update failed (...)", and it
  retries every `retry_minutes`.

## Settings (`data/dual_weather.json`)

| key | default | meaning |
|---|---|---|
| locations | Chicago, Los Angeles | `name`, `lat`, `lon` and optional `timezone` (IANA) for each; the first two are shown |
| timezone | America/Chicago | zone for places that don't set their own |
| units | imperial | `imperial` (°F, mph, in) or `metric` (°C, km/h, mm) |
| update_hour | 2 | local hour of the daily refresh |
| autostart | false | open Dual Weather at boot instead of the app menu |
| deep_sleep | false | battery mode, see below |
| awake_minutes | 10 | battery mode: stay awake this long after a reset or BOOT-button wake |
| retry_minutes | 15 | wait after a failed fetch |
| accent_red | true | red place names, highs and next dry day; false = black only (faster refresh) |
| rain_border | true | red border when rain is expected today in either place |
| rain_threshold | 50 | % chance of precipitation that counts as rain (see below) |
| forecast_days | 16 | days fetched (3-16); limits the next-dry-day search |

Each place's days, sunrise and sunset are in its own time zone. The header date and
`update_hour` follow the first place's zone (2:00 AM Chicago time in the example).

**Rain expected** for a day means its weather code is a rain type (drizzle, rain, freezing rain,
showers, thunderstorms), or the chance of precipitation is at least `rain_threshold` % and some
of it is rain rather than snow. **Next dry day** is the first day after today with no rain
expected: "Tomorrow", a date such as "Tue, Dec 8", or "No dry day in the next N days".

## Battery mode (`deep_sleep: true`)

After drawing, the badge deep-sleeps until `update_hour` (the e-paper keeps the image with no
power), wakes, refreshes and sleeps again. After a power-on, RESET or BOOT-button wake it stays
awake for `awake_minutes` so you can use the menu or connect over USB; USB is gone while it
sleeps, so press RESET first. The ESP32 sleep timer drifts; the badge re-syncs NTP at every
refresh and an early wake just sleeps again until the update hour. Battery mode also opens Dual
Weather at boot, since it must be the running app to go back to sleep.

## How the schedule works

The forecast belongs to a "weather day" that rolls over at `update_hour` local time. Every
30 s the app compares the cached forecast's day with the current one; when they differ (or the
clock isn't set yet) it connects to Wi-Fi, syncs NTP, fetches both places in one request, saves
`data/dual_weather_cache.json`, turns Wi-Fi off and redraws. The cache survives reboots.

## Files

- `dual_weather.py` → `apps/`: the app (screen, buttons, Wi-Fi, scheduling, deep sleep)
- `dual_weather_core.py` → `lib/`: URL, parsing, text and time math; no hardware imports, so it
  also runs under desktop Python for testing
- `dual_weather.json` → `data/`: settings
- `wlan_credentials.sample.json`: Wi-Fi file template
