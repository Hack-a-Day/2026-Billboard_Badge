"""Dual Weather: today's forecast for two places side by side, refreshed daily at 2 AM.

Install: apps/dual_weather.py + lib/dual_weather_core.py (see README.md)
Settings: /data/dual_weather.json (see lib/dual_weather_core.DEFAULT_CONFIG)
Wi-Fi:    /data/wlan_credentials.json  [{"ssid": "...", "key": "..."}]  (shared with HTTP Poller)
Cache:    /data/dual_weather_cache.json (last good forecast, survives reboots)
"""

import asyncio as aio
import gc
import json
import machine
import sys
import time

import lvgl

from apps.base_app import BaseApp
from lib import dual_weather_core as wc
from lib.button import UserA
from lib.epd import display, display_height, display_width
from lib.led_bar import leds

_WHITE = lvgl.color_hex(0xFFFFFF)
_BLACK = lvgl.color_hex(0x000000)
_RED = lvgl.color_hex(0xFF0000)

_HEADER_H = 76
_FOOTER_H = 30
_COL_W = display_width // 2
_BORDER_W = 14
_CHECK_MS = 30_000


def _font(size):
    """Largest built-in Montserrat <= size. The prebuilt badge firmware only has
    14, 16, 24, 28, 32, 36, 40, 44 and 48 (the simulator has every size)."""
    for s in range(size, 7, -1):
        f = getattr(lvgl, "font_montserrat_%d" % s, None)
        if f is not None:
            return f
    return lvgl.font_montserrat_14


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_json(path, obj):
    with open(path, "w") as f:
        json.dump(obj, f)


def _time_valid():
    return time.gmtime(time.time())[0] >= 2025


def _wake_info():
    """(woke_from_deep_sleep, woke_by_timer)"""
    try:
        deep = machine.reset_cause() == machine.DEEPSLEEP_RESET
        timer = deep and machine.wake_reason() == getattr(machine, "TIMER_WAKE", -1)
        return deep, timer
    except Exception:
        return False, False


class DualWeatherApp(BaseApp):
    def __init__(self, name=None):
        self.name = "Dual Weather"
        self.sleep_ms = 200
        self.launched = False
        self.cfg = wc.merged_config(_load_json(wc.CONFIG_FILE))
        self.cache = _load_json(wc.CACHE_FILE)
        self._scr = None
        self._need_draw = False
        self._first_launch = True
        self._drawn_error = None
        self._error = None
        self._next_try = time.ticks_ms()
        self._next_check = time.ticks_ms()
        _deep, self._timer_wake = _wake_info()
        # Power-on, RESET, or a button wake from deep sleep: always fetch a fresh forecast.
        # Only the scheduled 2 AM timer wake goes by the normal schedule.
        self._force = not self._timer_wake
        self._awake_until = time.ticks_add(
            time.ticks_ms(), int(self.cfg.get("awake_minutes", 10)) * 60_000)
        if self.cfg.get("autostart") or self.cfg.get("deep_sleep"):
            # Apps are built while main.py imports the switcher, before asyncio runs.
            # This task runs first once it does and opens this app instead of the menu.
            aio.create_task(self._autostart())

    async def _autostart(self):
        from lib.app_switcher import switcher
        for idx, app in enumerate(switcher.apps):
            if app is self:
                print("Dual Weather: autostart")
                switcher.active_idx = switcher.selection_idx = idx
                switcher.selecting_mode = False
                self.launched = True
                return

    # ---- app loop ---------------------------------------------------------

    async def arun(self):
        try:
            await self._step()
        except Exception as ex:
            print("Dual Weather: exception", ex)
            sys.print_exception(ex)
            # Don't retry a failing draw every loop; wait for the next 30 s check.
            self._need_draw = False
            gc.collect()
        await aio.sleep_ms(self.sleep_ms)

    async def _step(self):
        now = time.ticks_ms()
        if self.launched:
            UserA.pressed()  # drop a press left over from the menu or another app
        elif UserA.pressed():
            if display.is_done_updating():
                print("Dual Weather: A pressed, refreshing")
                self._force = True
                self._next_check = now
            else:
                print("Dual Weather: A pressed, ignored (screen still updating)")
        if self.launched:
            # After a timed deep-sleep wake the panel still shows the last forecast,
            # so only redraw if a refresh happens (or fails).
            self._need_draw = not (self._timer_wake and self._first_launch)
            self._first_launch = False
            self._next_check = now
        if time.ticks_diff(now, self._next_check) < 0 and not self._need_draw:
            return
        self._next_check = time.ticks_add(now, _CHECK_MS)

        due = (not _time_valid()) or wc.is_due(
            self.cache, time.time(), self.cfg["update_hour"])
        if self._force or (due and time.ticks_diff(now, self._next_try) >= 0):
            self._force = False
            ok = await self._refresh()
            if ok:
                self._need_draw = True
            else:
                self._next_try = time.ticks_add(
                    time.ticks_ms(), int(self.cfg["retry_minutes"]) * 60_000)
                # Show the failure once, on top of the last good data if any.
                if self._drawn_error != self._error:
                    self._need_draw = True

        if self._need_draw:
            self._draw()
            self._need_draw = False

        if self.cfg.get("deep_sleep"):
            await self._maybe_sleep(due_failed=self._error is not None)

    # ---- network ----------------------------------------------------------

    async def _wifi_up(self):
        import network
        creds = _load_json(wc.WIFI_FILE)
        if isinstance(creds, dict):
            creds = [creds]
        creds = [c for c in (creds or []) if c.get("ssid")]
        if not creds:
            raise OSError("no Wi-Fi settings in " + wc.WIFI_FILE)
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        for c in creds:
            if wlan.isconnected():
                break
            print("Dual Weather: connecting to", c["ssid"])
            # Another app (e.g. Billboard) may have left the radio connecting to a different
            # network; connect() then raises "Wifi Internal Error". Stop that first, and on
            # an error restart the radio once and try again.
            started = False
            for attempt in range(2):
                try:
                    wlan.disconnect()
                except OSError:
                    pass
                await aio.sleep_ms(300)
                try:
                    wlan.connect(c["ssid"], c.get("key", c.get("password", "")))
                    started = True
                    break
                except OSError as ex:
                    print("Dual Weather: connect failed:", ex)
                    wlan.active(False)
                    await aio.sleep_ms(500)
                    wlan.active(True)
                    await aio.sleep_ms(500)
            if not started:
                continue
            for _ in range(40):
                if wlan.isconnected():
                    break
                await aio.sleep_ms(500)
            if not wlan.isconnected():
                wlan.disconnect()
        if not wlan.isconnected():
            raise OSError("Wi-Fi did not connect (%s)" % ", ".join(c["ssid"] for c in creds))
        print("Dual Weather: Wi-Fi up", wlan.ifconfig()[0])
        return wlan

    def _sync_clock(self):
        import ntptime
        ntptime.timeout = 3
        last = None
        for _ in range(3):
            try:
                ntptime.settime()
                return
            except Exception as ex:
                last = ex
                time.sleep_ms(500)
        if not _time_valid():
            raise OSError("NTP failed: %s" % last)

    def _fetch(self):
        try:
            import requests
        except ImportError:
            import urequests as requests
        last = None
        for https in (True, False):
            url = wc.build_url(self.cfg, https)
            try:
                r = requests.get(url, headers={"User-Agent": "billboard-badge-dual-weather"})
                try:
                    if r.status_code != 200:
                        raise OSError("HTTP %d" % r.status_code)
                    return r.json()
                finally:
                    r.close()
            except Exception as ex:
                print("Dual Weather: fetch failed (%s): %s" % ("https" if https else "http", ex))
                last = ex
                gc.collect()
        raise last

    async def _refresh(self):
        leds.fill((0, 0, 1))
        wlan = None
        try:
            try:
                wlan = await self._wifi_up()
            except ImportError:
                wlan = None  # no network module (simulator): use the host's network and clock
            if wlan is not None:
                self._sync_clock()
            gc.collect()
            data = wc.parse_response(self._fetch(), self.cfg)
            now = time.time()
            lt = wc.local_tuple(now, data["utc_offset"])
            data["fetched_day"] = wc.update_day(now, data["utc_offset"], self.cfg["update_hour"])
            data["fetched_at"] = "%s %s %d" % (
                wc.clock12(lt[3], lt[4]), wc._MONTHS[lt[1] - 1], lt[2])
            _save_json(wc.CACHE_FILE, data)
            self.cache = data
            self._error = None
            print("Dual Weather: updated", data["fetched_day"], data["fetched_at"])
            return True
        except Exception as ex:
            sys.print_exception(ex)
            self._error = str(ex) or ex.__class__.__name__
            return False
        finally:
            if wlan is not None:
                try:
                    wlan.disconnect()
                    wlan.active(False)
                except Exception:
                    pass
            leds.fill((0, 0, 0))
            gc.collect()

    # ---- deep sleep -------------------------------------------------------

    async def _maybe_sleep(self, due_failed):
        if not self._timer_wake and time.ticks_diff(time.ticks_ms(), self._awake_until) < 0:
            return  # just reset / woken by a button: stay usable for a while
        while not display.is_done_updating():
            await aio.sleep_ms(200)
        if due_failed:
            secs = int(self.cfg["retry_minutes"]) * 60
        else:
            offset = (self.cache or {}).get("utc_offset", 0)
            secs = wc.seconds_until(time.time(), offset, self.cfg["update_hour"]) + 30
        print("Dual Weather: deep sleep for %d s" % secs)
        leds.fill((0, 0, 0))
        leds.write()
        try:
            import esp32
            esp32.wake_on_ext0(machine.Pin(0), esp32.WAKEUP_ALL_LOW)  # BOOT button wakes it
        except Exception as ex:
            print("Dual Weather: no button wake:", ex)
        await aio.sleep_ms(200)
        machine.deepsleep(secs * 1000)

    # ---- drawing ----------------------------------------------------------

    def _label(self, parent, text, size, color=_BLACK, width=None):
        lab = lvgl.label(parent)
        lab.set_text(text)
        lab.set_style_text_font(_font(size), 0)
        lab.set_style_text_color(color, 0)
        if width:
            lab.set_width(width)
        return lab

    def _box(self, parent, w, h, x, y, color=None):
        o = lvgl.obj(parent)
        o.remove_style_all()
        o.set_size(w, h)
        o.set_pos(x, y)
        if color is not None:
            o.set_style_bg_color(color, 0)
            o.set_style_bg_opa(lvgl.OPA.COVER, 0)
        return o

    def _build(self):
        accent = _RED if self.cfg.get("accent_red", True) else _BLACK
        scr = lvgl.obj()
        scr.remove_style_all()
        scr.set_size(display_width, display_height)
        scr.set_style_bg_color(_WHITE, 0)
        scr.set_style_bg_opa(lvgl.OPA.COVER, 0)

        header = self._box(scr, display_width, _HEADER_H, 0, 0, _BLACK)
        title = self._label(header, "Dual Weather", 40, _WHITE)
        title.align(lvgl.ALIGN.LEFT_MID, 24, 0)
        date_lab = self._label(header, "", 40, _WHITE)
        date_lab.align(lvgl.ALIGN.RIGHT_MID, -24, 0)

        footer = self._label(scr, "", 16)
        footer.align(lvgl.ALIGN.BOTTOM_RIGHT, -_BORDER_W - 12, -_BORDER_W - 2)

        data = self.cache
        if not data:
            msg = "Waiting for the first forecast..."
            if self._error:
                msg = "Could not get the forecast:\n" + self._error
            body = self._label(scr, msg, 32, _BLACK, display_width - 80)
            body.align(lvgl.ALIGN.CENTER, 0, 0)
            return scr

        u = wc.units(self.cfg)
        date_lab.set_text(wc.long_date(data["places"][0]["days"][0]["date"]))
        foot = "Updated %s  |  Open-Meteo" % data.get("fetched_at", "?")
        if self._error:
            foot = "Update failed (%s)  |  " % self._error[:40] + foot
        footer.set_text(foot)

        col_h = display_height - _HEADER_H - _FOOTER_H - 16
        divider = self._box(scr, 3, col_h - 24, _COL_W - 1, _HEADER_H + 24, _BLACK)
        inner_w = _COL_W - 56
        for i, place in enumerate(data["places"][:2]):
            t = wc.place_lines(place, u, self.cfg.get("rain_threshold", 50))
            col = self._box(scr, _COL_W, col_h, i * _COL_W, _HEADER_H + 12)
            col.set_flex_flow(lvgl.FLEX_FLOW.COLUMN)
            col.set_style_pad_left(28, 0)
            col.set_style_pad_top(8, 0)
            col.set_style_pad_row(8, 0)

            self._label(col, t["name"], 44, accent, inner_w)
            self._label(col, t["condition"], 32, _BLACK, inner_w)

            self._label(col, t["high"], 48, accent, inner_w)
            self._label(col, t["low"], 48, _BLACK, inner_w)

            for key in ("precip", "snow", "wind", "sun"):
                if t[key]:
                    self._label(col, t[key], 28, _BLACK, inner_w)

            rule = lvgl.obj(col)
            rule.remove_style_all()
            rule.set_size(inner_w, 2)
            rule.set_style_bg_color(_BLACK, 0)
            rule.set_style_bg_opa(lvgl.OPA.COVER, 0)
            rule.set_style_margin_top(8, 0)
            rule.set_style_margin_bottom(4, 0)

            for line in t["later"]:
                self._label(col, line, 24, _BLACK, inner_w)

            dry = self._label(col, t["dry"], 28, accent, inner_w)
            dry.set_style_margin_top(10, 0)

        # Bold red frame over everything when rain is expected today in either place.
        if self.cfg.get("rain_border", True):
            wet = wc.rain_places(data, self.cfg.get("rain_threshold", 50))
            print("Dual Weather: rain expected today in", wet or "neither place")
            if wet:
                frame = lvgl.obj(scr)
                frame.remove_style_all()
                frame.set_size(display_width, display_height)
                frame.set_pos(0, 0)
                frame.set_style_border_color(_RED, 0)
                frame.set_style_border_width(_BORDER_W, 0)
                frame.set_style_border_opa(lvgl.OPA.COVER, 0)
                frame.set_style_bg_opa(lvgl.OPA.TRANSP, 0)
        return scr

    def _draw(self):
        leds.fill((0, 1, 1))
        old = self._scr
        self._scr = self._build()
        display.clear()
        lvgl.screen_load(self._scr)
        if old is not None:
            try:
                old.delete()
            except Exception:
                pass
        self._scr.update_layout()
        self._scr.invalidate()
        if hasattr(display, "refresh_lvgl"):
            display.refresh_lvgl()
        else:
            # Factory firmware (as shipped): no refresh_lvgl(); render LVGL directly.
            lvgl.refr_now(display.lv_display)
        display.update()
        self._drawn_error = self._error
        leds.fill((0, 1, 0))
        gc.collect()
