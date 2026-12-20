import asyncio
import builtins
import errno
import gc
import json
import math
import os
import socket
import sys
import time

import fetch
import machine
import ntptime
import sdcard
import splash
import version
from easing import easeOutCubic
from machine import Pin
from phew import logging, redirect, render_template, serve_file, server

sd_present = False
sd_logo = image.load("/assets/sd_card_icon.png")

try:
    spi = machine.SPI(0, baudrate=1_000_000, polarity=0, phase=0, sck=Pin.board.SD_SCLK, mosi=Pin.board.SD_CMD, miso=Pin.board.SD_SD0)
    sd = sdcard.SDCard(spi, Pin(Pin.board.SD_CS, Pin.OUT, value=1))
    os.mount(sd, "/sd")
    sd_present = True
except OSError:
    pass

while not display.calibrated():
    time.sleep_ms(10)

# Holding A and C through power-on forces provisioning.
PROVISION_BUTTONS = (Pin(BUTTON_A, Pin.IN, Pin.PULL_UP), Pin(BUTTON_C, Pin.IN, Pin.PULL_UP))
PROVISION_HOLD = 0.2


def provision_buttons_held(duration):
    held = True
    end = time.ticks_add(time.ticks_ms(), int(duration * 1000))
    while held and time.ticks_diff(end, time.ticks_ms()) > 0:
        held = not any(button.value() for button in PROVISION_BUTTONS)
        time.sleep(0.01)
    return held


force_provisioning = provision_buttons_held(PROVISION_HOLD)

try:
    import config
except (ImportError, SyntaxError):
    # missing or corrupt, so start again from the defaults
    with open("/defaults/config.py") as infile, open("config.py", "w") as outfile:
        outfile.write(infile.read())
    import config

# Settings newer than a board's config.py: their defaults until it's next saved, when
# save_config() adds them to the file
ADDED_SETTINGS = {
    "sound_volume": 60,  # 0-100, for plugins that play sounds through a Tiny FX on the Qw/ST port
    "sound_muted": False,  # muted from home automation (POST /sound?mute=1): sound_volume is 0 meanwhile
    "sound_unmuted": 60,  # the level unmuting goes back to
}
for _key, _value in ADDED_SETTINGS.items():
    if not hasattr(config, _key):
        setattr(config, _key, _value)

# Before set up, or with A and C held: the setup network runs from the end of boot
# until a reset, and the setup screen shows while a phone is on it
setup_mode = force_provisioning or not getattr(config, "provisioned", False)

import wifi  # noqa E402

# Start joining before the splash. The radio takes about a second to load, but
# the join itself carries on in the background, so the splash's 1.35 s comes off
# the wait for Wi-Fi rather than going before it.
if not setup_mode:
    wifi.connect()

# run the plash screen and store a copy of the last frame
static_splash = splash.run()

# We don't need anything related to the boot animation anymore, so we can remove it.
del splash
del sys.modules["splash"]
gc.collect()

# Override phew setting a low threshold. A collection holds up the frame it lands
# in, so no threshold at all: it would count memory that's handed straight back,
# which drawing gets through quickly. Collect when there's none left, and at each
# plugin switch, which in rotation comes first.
gc.threshold(-1)

# Keep the request log on the console only. Writing it takes the multicore
# lockout, so a per-request flash append stalls both cores and wears flash for
# every asset fetch.
logging.log_file = None

screen.antialias = image.X4

# pen and font read back as None until they're set, and neither setter takes
# None, so give them values before DEFAULT_STATE is captured from them.
screen.pen = color.white
screen.font = rom_font.nope

# Two drawing surfaces, so a transition gives the outgoing and incoming plugins
# one each and core1 blends them during the copy it already does. Surface 0 is
# the buffer memoryview(display) exposes, which is what `screen` wraps.
surfaces = (screen, image(screen.width, screen.height, display.surface(1)))

# An image carries its own pen, font, antialias and so on, but a surface is
# recycled once its plugin leaves the rotation. Carry the state with the plugin.
SURFACE_STATE = ("pen", "font", "antialias", "fill_rule", "alpha", "clip")

# What every plugin starts from, so what it inherits at import doesn't depend on
# which plugin happened to be imported before it.
DEFAULT_STATE = {key: getattr(screen, key) for key in SURFACE_STATE}


def capture_state(surface):
    return {key: getattr(surface, key) for key in SURFACE_STATE}


def apply_state(surface, state):
    for key, value in state.items():
        # defensive: pen and font refuse None, which is what they read back as
        # if a plugin somehow arrived without either set
        if value is not None:
            setattr(surface, key, value)

###
# Provisioning
###

loop = asyncio.get_event_loop()


def migrate_config():
    defaults = {}
    try:
        with open("/defaults/config.py") as infile:
            exec(infile.read(), defaults)
    except OSError:
        print("could not read /defaults/config.py, skipping config migration")
        return

    added = [k for k in defaults if not k.startswith("_") and not hasattr(config, k)]
    for key in added:
        setattr(config, key, defaults[key])

    if added:
        print("config.py is missing", ", ".join(added), "- adding from defaults")
        with open("config.py", "a") as outfile:
            for key in added:
                outfile.write(f"\n# {key} - added in an update or restored from default\n")
                outfile.write(f"{key} = {repr(defaults[key])}\n")


# check and add new settings to the config file before reading them.
# for cases where the firmware update has added new config elements :)
migrate_config()

import timezones  # noqa E402
from qr_screen import draw_qr_screen  # noqa E402

# How long boot waits for Wi-Fi before starting the plugins anyway
WIFI_DEADLINE = 20

# Where the connection stands. A plugin whose package.json sets
# requires_internet only runs while ONLINE.
NO_WIFI, NO_INTERNET, ONLINE = 0, 1, 2
CONNECTION_NAMES = ("no Wi-Fi", "no internet", "online")
connection = NO_WIFI

# Seconds without a link before the radio is restarted, the last repeating
RECONNECT_DELAYS = (30, 60)

# Seconds between internet checks while there's Wi-Fi but no internet. Each
# check can hold the display for a DNS lookup, so they spread out. The first
# come quickly: a network often drops the first few packets after a join, and
# waiting a minute for that left clocks blank long after the Wi-Fi was up.
CHECK_DELAYS = (5, 15, 60, 120, 300, 900)

# NTP tries at boot before the plugins start without the time. Each failed try
# waits a second, and up to four were lost straight after a join on a test.
BOOT_SYNC_TRIES = 4

# Seconds between clock syncs once it's set, for the RTC's drift. Failed syncs
# are retried on CHECK_DELAYS instead.
RESYNC_INTERVAL = 24 * 60 * 60

# The icon drawn over the plugins while not online: the splash's Wi-Fi icon on
# a half-transparent black rounded box, ICON_INSET in from the top right
ICON_INSET = 5
ICON_SCALE = 0.8
ICON_SIZE = 18
ICON_X = screen.width - ICON_INSET - ICON_SIZE
ICON_Y = ICON_INSET

# What the plugin drew under the icon, copied out before it's drawn and back
# once the frame is out. blit() blends, so it wouldn't restore exactly.
ROW_BYTES = len(memoryview(screen)) // screen.height
PATCH_BYTES = ROW_BYTES * ICON_SIZE // screen.width
PATCH_START = ICON_Y * ROW_BYTES + ROW_BYTES * ICON_X // screen.width
icon_patches = [bytearray(PATCH_BYTES * ICON_SIZE) for _ in surfaces]

# The plugin's name in a pill on the bottom left as it comes on, solid for
# LABEL_SOLID ms then fading out over LABEL_FADE ms. The rows under it are
# copied out and back like the icon's.
LABEL_SOLID = 2000
LABEL_FADE = 1000
LABEL_HEIGHT = 17
LABEL_PAD = 4
LABEL_Y = screen.height - ICON_INSET - LABEL_HEIGHT
LABEL_START = LABEL_Y * ROW_BYTES
LABEL_BYTES = LABEL_HEIGHT * ROW_BYTES
label_patch = bytearray(LABEL_BYTES)
label_name = None
label_start = 0
label_text = None

# Location of plugin index
INDEX_HOST = "raw.githubusercontent.com"
INDEX_BASE = "/pimoroni/artmatrix-plugins/refs/heads/main"
INDEX_PATH = f"{INDEX_BASE}/index.json"
INDEX_CACHE = "/index-cache.json"
# The plugin lists are downloaded when a web page asks for them and at no other
# time, as each download stalls the picture (TLS, then flash). Seconds after one
# before a page asking gets them downloaded again, or retried if it failed.
INDEX_FRESH = 5 * 60
INDEX_RETRY = 30

# the server name ntptime ships with, kept before sync_time() swaps in its address
NTP_HOST = ntptime.host

# The install page's browser fetches thumbnails from the index host itself, as
# plugins that aren't installed have none on the device.
THUMBNAIL_BASE = f"https://{INDEX_HOST}{INDEX_BASE}"

FIRMWARE = version.BUILD or version.DATE

# The index is fetched in the background and served from the cache. A blocking
# requests.get() here froze the display and every other connection for the whole
# TLS round trip, on every settings page load.
indexes_busy = False
# when they were last downloaded, by time.time(), None for due now
indexes_at = None
# set by a failed download, for watch_connection() to check the internet
index_failed = False
INSTALL_DIR = "/.install"
install_state = None

# Extra plugin repositories, listed alongside the official one above. Each is the
# address of a folder laid out the same way: index.json, then a folder per plugin.
# They're set on the settings page and kept in their own file, not config.py.
REPOS_FILE = "/repositories.json"
REPOS_MAX = 4

# An extra repository's cached index bigger than this is skipped, not parsed. The
# official one is 10 kB for 45 plugins.
REPO_INDEX_MAX = 64 * 1024

# Folder names an extra repository's plugin may have. Each becomes a folder under
# /lib/plugins and goes into URLs and the pages unescaped.
PLUGIN_NAME_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"

# Each extra repository as (url, host, port, use_tls, base, cache file), from
# load_repositories()
extra_repos = []

# delay between plugins
delay = int(config.delay)

if delay >= 3600:
    delay_value, delay_unit = delay // 3600, "hours"
elif delay >= 60:
    delay_value, delay_unit = delay // 60, "minutes"
else:
    delay_value, delay_unit = delay, "seconds"
last_changed = None
current_plugin = 0
enabled_plugins = []

# Every enabled plugin as (name, module, requires_internet), and the ones in
# the rotation now as (name, module)
loaded = []
modules = []

# Each loaded plugin's name from its package.json, for the label
display_names = {}

# global brightness and setting
brightness = int(config.brightness)
display.set_brightness(config.brightness / 100)
display.set_ambient(config.ambient_leds)

# Switched off over the network (by a voice assistant at bedtime, say) the panel
# and ambient LEDs go dark and the plugins pause, but Wi-Fi and the clock stay
# up, so it's straight back on in the morning. Not saved: a power cut brings it
# back on, rather than leaving a board that looks dead.
display_on = True

# When the clock is next due a sync, and the syncs that have failed in a row
time_sync_at = 0
time_sync_failures = 0

# Per-plugin image state, and which plugin currently occupies each surface
plugin_state = {}
slot_owner = [None, None]

# Consecutive update() failures per plugin, and how many before it's skipped
plugin_failures = {}
PLUGIN_MAX_FAILURES = 5

# Plugins that draw somewhere other than the surface they were handed. They
# can't be blended, so they get a hard cut instead. Detected in run_plugin().
direct_framebuffer = set()
checked_surface_use = set()
surface_use_attempts = {}

# Plugins already reported for calling display.update(), so it's said once
warned_held = set()

# Pending config save, flushed by flush_config()
config_dirty = False
CONFIG_FLUSH_DELAY = 2

# Frames to watch a plugin for before giving up on classifying it. A frame
# limiter can skip several in a row, and a skipped frame proves nothing.
SURFACE_CHECK_FRAMES = 120

cx, cy = screen.width / 2, screen.height / 2


def import_plugin(name):
    """Import a plugin with a known starting surface state, and record what it set."""
    surface = surfaces[0]

    # the plugin on surface 0 gets its state back on the next bind
    if slot_owner[0] is not None:
        plugin_state[slot_owner[0]] = capture_state(surface)

    apply_state(surface, DEFAULT_STATE)
    builtins.screen = surface

    module = __import__(f"/lib/plugins/{name}")

    plugin_state[name] = capture_state(surface)

    # the import left arbitrary state on surface 0; force the next bind to restore
    slot_owner[0] = None

    return module


def bind(name, slot):
    """Make `name` the occupant of surface `slot` and bind it as the global screen."""
    surface = surfaces[slot]

    if slot_owner[slot] != name:
        if slot_owner[slot] is not None:
            plugin_state[slot_owner[slot]] = capture_state(surface)

        # The previous occupant's pixels are nothing to do with this plugin, and
        # not every plugin clears before it draws. Both alpha and clip bound what
        # clear() actually touches, so reset them first or a leftover value from
        # the previous occupant leaves its picture showing through.
        surface.alpha = 255
        surface.clip = rect(0, 0, surface.width, surface.height)
        surface.pen = color.black
        surface.clear()

        apply_state(surface, plugin_state.get(name, DEFAULT_STATE))

        slot_owner[slot] = name

    builtins.screen = surface


def sample(surface):
    """Cheap checksum of a surface, to tell whether a plugin drew into it."""
    buf = memoryview(surface)
    total = 0
    for offset in range(0, len(buf), 253):
        total += buf[offset]
    return total


def run_plugin(name, module, slot, verify=False):
    """Draw a plugin into surface `slot`. Returns False once it's failed too often."""
    bind(name, slot)

    # A plugin that captured a buffer at import keeps drawing into that one
    # whatever surface it is handed, and a frame that lands on surface 0 can't be
    # blended. Watch both surfaces the first time it runs on surface 1, and only
    # outside a transition, where nothing else is drawing.
    checking = verify and slot == 1 and name not in checked_surface_use
    if checking:
        before, before_other = sample(surfaces[1]), sample(surfaces[0])

    # A plugin that calls display.update() itself would commit a surface part
    # way through being drawn, and during a transition would commit the wrong
    # one. The frame belongs to draw(); hold it while the plugin renders.
    display.set_hold(True)
    try:
        module.update()
    except MemoryError:
        raise
    except Exception as e:  # noqa: BLE001
        count = plugin_failures.get(name, 0) + 1
        plugin_failures[name] = count

        # A plugin that never recovers is called every frame, so stop reporting
        # it once it has been skipped. The counter only resets on a good frame.
        if count <= PLUGIN_MAX_FAILURES:
            print(f"plugin {name} update failed ({count}/{PLUGIN_MAX_FAILURES}):")
            sys.print_exception(e)

        return count < PLUGIN_MAX_FAILURES
    finally:
        # also on the raising path, or nothing would ever flip again
        held = display.set_hold(False)
        if held and name not in warned_held:
            warned_held.add(name)
            print(f"plugin {name} calls display.update(); the frame is the host's, so it was ignored")

    plugin_failures.pop(name, None)

    if checking:
        attempts = surface_use_attempts.get(name, 0) + 1
        surface_use_attempts[name] = attempts

        if sample(surfaces[1]) != before:
            # drew where it was told
            checked_surface_use.add(name)
        elif sample(surfaces[0]) != before_other:
            print(f"plugin {name} draws outside its surface, its transitions will cut")
            direct_framebuffer.add(name)
            checked_surface_use.add(name)
        elif attempts >= SURFACE_CHECK_FRAMES:
            # drew nothing either way often enough that there's nothing to learn
            checked_surface_use.add(name)

    return True


def write_config():
    """Mark the config for saving. A flash write takes the multicore lockout, so
    coalesce the run of them a handful of settings clicks produces."""
    global config_dirty
    config_dirty = True


async def flush_config():
    global config_dirty

    while True:
        await asyncio.sleep(CONFIG_FLUSH_DELAY)
        if config_dirty:
            config_dirty = False
            save_config()


def save_config():
    lines = []
    with open("config.py", "r") as infile:
        lines = infile.read().split("\n")

    seen = set()
    for i in range(len(lines)):
        line = lines[i]
        parts = line.split("=", 1)
        if len(parts) == 2:
            key = parts[0].strip()
            if hasattr(config, key):
                seen.add(key)
                value = getattr(config, key)
                lines[i] = f"{key} = {repr(value)}"

    # a setting newer than the file goes on its end
    end = len(lines) - 1 if lines and lines[-1] == "" else len(lines)
    for key in ADDED_SETTINGS:
        if key not in seen:
            lines.insert(end, f"{key} = {repr(getattr(config, key))}")
            end += 1

    with open("config.py", "w") as outfile:
        outfile.write("\n".join(lines))


def load_plugins():
    global enabled_plugins, modules, loaded, delay

    delay = int(config.delay)

    plugins_on_disk = os.listdir("/lib/plugins")
    known = len(config.plugins) + len(config.disabled_plugins)

    # remove plugins that no longer exist on disk
    config.plugins = [p for p in config.plugins if p in plugins_on_disk]
    config.disabled_plugins = [p for p in config.disabled_plugins if p in plugins_on_disk]

    # add plugins that have been added to the disk, switched off
    to_add = [p for p in plugins_on_disk if p not in config.plugins]
    config.plugins += to_add
    config.disabled_plugins += to_add

    enabled_plugins = [p for p in config.plugins if p not in config.disabled_plugins]

    # and write them out if changes have been made to either remove or add
    if to_add or len(config.plugins) + len(config.disabled_plugins) != known:
        write_config()

    # what's showing, so it can stay on if it's still enabled
    showing = modules[current_plugin][0] if modules else None

    # drop plugins that are no longer running, before importing, so their RAM is
    # back in time for whatever is being enabled.
    modules = []
    loaded = []

    for key in list(sys.modules):
        if key.startswith("/lib/plugins/"):
            name = key[13:]
        elif key.startswith("plugins."):
            name = key.split(".")[1]
        else:
            continue

        if name not in enabled_plugins:
            del sys.modules[key]
            plugin_state.pop(name, None)
            plugin_failures.pop(name, None)

    gc.collect()

    # Import every enabled plugin, those that need the internet included while
    # there's none, so the rotation can change later without an import's pause
    for plugin in list(enabled_plugins):
        # one already running keeps its module, re-importing would reset its state
        module = sys.modules.get(f"/lib/plugins/{plugin}")
        try:
            module = module or import_plugin(plugin)
        except (ImportError, SyntaxError, OSError, MemoryError, ValueError, TypeError):

            # claw back some memory, especially if the error was memory related.
            gc.collect()

            # a bad or partial install, disabled so the settings page says so
            print(f"plugin {plugin} failed to import, disabling it:")
            enabled_plugins.remove(plugin)
            config.disabled_plugins.append(plugin)
            write_config()
            continue

        try:
            with open(f"/lib/plugins/{plugin}/package.json") as file:
                manifest = json.load(file)
        except (OSError, ValueError):
            # no manifest on the board, so it runs whatever the connection
            manifest = {}

        needs_internet = manifest.get("requires_internet", False)
        display_names[plugin] = manifest.get("name", plugin)

        loaded.append((plugin, module, needs_internet))

    pick_rotation(showing)


def pick_rotation(showing=None):
    """Rotate the loaded plugins that can run as things stand, without importing
    anything. The plugin showing stays on if it can still run. load_plugins()
    empties the rotation first, so it says which one that was."""
    global modules, current_plugin, fading

    if modules:
        showing = modules[current_plugin][0]
    modules = [(name, module) for name, module, needs_internet in loaded
               if connection == ONLINE or not needs_internet]
    names = [entry[0] for entry in modules]

    if showing in names:
        # as in resync_modules(), a fade's indices are stale but the surfaces stand
        fading = False
        current_plugin = names.index(showing)
    else:
        current_plugin = 0

        # This runs from web handlers, so a transition may be part way through
        # and holding indices into the list just rebuilt.
        reset_transition()


def resync_modules():
    """Match the module order to enabled_plugins without re-importing anything."""
    global current_plugin, fading

    # plugins held out of the rotation keep their place for when they rejoin
    loaded.sort(key=lambda entry: enabled_plugins.index(entry[0]))

    if not modules:
        return

    showing = modules[current_plugin][0]
    modules.sort(key=lambda entry: enabled_plugins.index(entry[0]))

    # A fade's slots belong to the order as it was, so drop any transition in flight.
    # Surface ownership stands: it's the same set of plugins on the same surfaces.
    fading = False
    current_plugin = [entry[0] for entry in modules].index(showing)


def rmtree(d):
    if not d:
        raise ValueError

    for name, type, *_ in os.ilistdir(d):
        path = d + "/" + name
        if type & 0x4000:  # dir
            rmtree(path)
        else:  # file
            os.unlink(path)
    os.rmdir(d)


@server.catchall()
def catchall(request):

    # the path is pasted straight onto html/, so keep it inside that directory
    if ".." in request.path:
        return "404 Not Found Buddy!", 404

    # check if requested file exists. server.file_exists excludes directories,
    # unlike the builtin: opening one mid-response raises and drops the socket.
    file = f"html{request.path}"
    if server.file_exists(file):
        return serve_file(file)

    # requested domain was wrong
    if request.headers.get("host") != DOMAIN:
        return redirect(f"http://{DOMAIN}/wrong-host-redirect", status=302)

    return "404 Not Found Buddy!", 404


# TODO This did not seem to work for me...
@server.route("/wrong-host-redirect", methods=["GET"])
def wrong_host_redirect(_request):
    # if the client requested a resource at the wrong host then present
    # a meta redirect so that the captive portal browser can be sent to the correct location
    return f"<!DOCTYPE html><head><meta http-equiv=\"refresh\" content=\"0;URL='http://{DOMAIN}/'\" /></head>"


@server.route("/", methods=["GET"])
def device_settings(_request):
    # a template html-escapes a plain name, which suits an attribute, so the
    # zones go as json and the page builds the options
    return render_template("html/settings.html", version=FIRMWARE,
                           delay_value=str(delay_value), delay_unit=delay_unit,
                           time_zones=json.dumps(timezones.choices()),
                           repositories="\n".join(repo[0] for repo in extra_repos))


@server.route("/install", methods=["GET", "POST"])
def install_page(request):
    global install_state

    if request.method == "POST":
        plugin = request.form["selected-plugin"]

        # not busy, able to install.
        if install_state is None or install_state["finished"] is True:
            # check the plugin is not already install
            if plugin not in config.plugins:
                # the install page only offers what's in the cached indexes
                name, repo = find_plugin(plugin)

                install_state = {"plugin": plugin,
                                 "name": name,
                                 "done": 0,
                                 "total": 0,
                                 "finished": False,
                                 "error": None}

                loop.create_task(install_plugin(plugin, repo))

        return redirect("/install", status=303)

    return render_template("html/install.html", thumbnail_base=THUMBNAIL_BASE)


def reboot(_timer=None):
    # Leave the network first. An access point still holding the old association
    # took 8.6 s to let the board back on, against 2.9 s after a clean leave.
    try:
        if wifi.wlan is not None:
            wifi.wlan.disconnect()
            time.sleep_ms(300)
    except OSError:
        pass
    machine.reset()


@server.route("/reboot", methods=["POST"])
def device_reboot(_request):

    if install_state is not None and not install_state["finished"]:
        return "A plugin is still installing. Go back and reboot once it has finished.", 409, "text/plain"

    # reset after the response has gone out, or the browser waits on a dead connection
    machine.Timer(mode=machine.Timer.ONE_SHOT, period=1000, callback=reboot)

    return render_template("html/rebooting.html")


@server.route("/synctime", methods=["POST"])
def device_sync_time(_request):

    try:
        ntptime.settime()
    except (OSError, OverflowError, ValueError):
        return "Time sync failed", 502, "text/plain"

    now = time.time()
    minutes = timezones.utc_offset(now)
    year, month, day, hour, minute, second = time.gmtime(now + minutes * 60)[:6]
    label = timezones.offset_label(minutes)
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d} {label}", 200, "text/plain"


@server.route("/network_status", methods=["POST"])
def device_network_status(request):

    config.network_status = request.form.get("value") == "true"
    write_config()

    return "OK", 200


@server.route("/plugin_label", methods=["POST"])
def device_plugin_label(request):

    config.plugin_label = request.form.get("value") == "true"
    write_config()

    return "OK", 200


@server.route("/time_zone", methods=["POST"])
def device_time_zone(request):

    zone = request.form.get("value")
    if zone not in [row[0] for row in timezones.ZONES]:
        return "Unknown time zone", 400

    config.time_zone = zone
    write_config()

    return "OK", 200


@server.route("/ambient_leds", methods=["POST"])
def device_ambient_leds(request):

    config.ambient_leds = request.form.get("value") == "true"
    write_config()
    display.set_ambient(config.ambient_leds)

    return "OK", 200


@server.route("/brightness", methods=["POST"])
def device_brightness(request):

    # clamp it
    config.brightness = (max(0, min(int(request.query.get("value", 100)), 100)))

    # write it
    write_config()

    # bop it, wait no, set it! A level picked while it's switched off brings it back.
    set_display(display_on or config.brightness > 0)

    # the settings page sets this in the background, it has nothing to show
    return "", 204


@server.route("/sound_volume", methods=["POST"])
def device_sound_volume(request):
    """How loud plugins play sounds through a Tiny FX on the Qw/ST port, 0 to 100.
    They read config.sound_volume as they run, so a new level is heard at once."""
    try:
        config.sound_volume = max(0, min(int(request.query.get("value", 60)), 100))
    except ValueError:
        return "Give value=0 to 100", 400, "text/plain"
    config.sound_muted = False  # a level chosen here ends a mute
    write_config()
    return "", 204


def sound_status():
    return json.dumps({"muted": config.sound_muted, "volume": config.sound_volume}), 200, "application/json"


@server.route("/sound", methods=["GET", "POST"])
def device_sound(request):
    """For home automation. GET says whether plugins' sounds are muted and how loud
    they are. POST with mute=1 silences them and mute=0 puts back the level they
    had, or Medium if that was Off. The mute is saved, so a restart stays quiet.
    Both answer with the state it's left in."""
    if request.method == "GET":
        return sound_status()

    mute = request.query.get("mute")
    if mute not in ("0", "1"):
        return "Give mute=1 or 0", 400, "text/plain"

    if mute == "1":
        if not config.sound_muted:
            config.sound_unmuted = config.sound_volume
            config.sound_volume = 0
            config.sound_muted = True
            write_config()
    elif config.sound_muted or config.sound_volume == 0:
        level = config.sound_unmuted if config.sound_muted else 0
        config.sound_volume = level or ADDED_SETTINGS["sound_volume"]
        config.sound_muted = False
        write_config()
    return sound_status()


def set_display(on):
    """Switch the display on or off. On shows config.brightness."""
    global display_on, last_changed

    if on and not display_on:
        # the plugin showing gets a whole turn, not what was left of it last night
        last_changed = time.time()

    display_on = on
    display.set_brightness(config.brightness / 100 if on else 0)


SWITCH_VALUES = {"1": True, "true": True, "on": True, "0": False, "false": False, "off": False}


def display_status():
    return json.dumps({"on": display_on, "brightness": config.brightness}), 200, "application/json"


@server.route("/display", methods=["GET", "POST"])
def device_display(request):
    """For home automation. GET says whether it's on. POST with on=1 or 0
    switches it, and with brightness=1 to 100 sets the level and switches it on,
    unless on=0 comes with it. Both answer with the state it's left in."""
    if request.method == "GET":
        return display_status()

    on = request.query.get("on")
    level = request.query.get("brightness")

    if on is None and level is None:
        return "Give on=1 or 0, or brightness=1 to 100", 400, "text/plain"

    if on is None:
        on = True
    else:
        on = SWITCH_VALUES.get(on.lower())
        if on is None:
            return "on should be 1 or 0", 400, "text/plain"

    if level is not None:
        try:
            level = int(level)
        except ValueError:
            level = 0
        if not 1 <= level <= 100:
            return "brightness should be 1 to 100", 400, "text/plain"
        config.brightness = level
        write_config()
    elif on and config.brightness == 0:
        # saved as Off on the settings page, which on can't mean
        config.brightness = 100
        write_config()

    set_display(on)
    return display_status()


DELAY_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600}


@server.route("/reorder", methods=["POST"])
def reorder_plugins(request):
    global delay, delay_value, delay_unit

    if request.method == "POST":
        delay_value = int(request.form["delay_value"])
        delay_unit = request.form["delay_unit"]

        delay = delay_value * DELAY_UNITS[delay_unit]
        config.delay = delay

        write_config()

    # the settings page saves this in the background, it has nothing to show
    return "", 204


@server.route("/position", methods=["POST"])
def position(request):
    global enabled_plugins

    plugin_name = request.query.get("plugin")
    move_action = request.query.get("action")

    current_pos = config.plugins.index(plugin_name)

    if "pos" in request.query:
        new_pos = int(request.query["pos"])
    elif move_action == "up":
        new_pos = current_pos - 1
    else:
        new_pos = current_pos + 1

    if new_pos < 0:
        new_pos = 0
    elif new_pos >= len(config.plugins):
        new_pos = len(config.plugins) - 1

    config.plugins.remove(plugin_name)
    config.plugins.insert(new_pos, plugin_name)

    enabled_plugins = [p for p in config.plugins if p not in config.disabled_plugins]
    write_config()

    # the set is unchanged, so permute what's already imported and stay on the
    # plugin that's showing rather than restarting the rotation
    resync_modules()

    return "OK", 200


@server.route("/active", methods=["POST"])
def set_active_state(request):

    plugin_name = request.query.get("plugin")
    plugin_state = request.query.get("state")

    if plugin_state == "false":
        if plugin_name not in config.disabled_plugins:
            config.disabled_plugins.append(plugin_name)
    elif plugin_name in config.disabled_plugins:
        config.disabled_plugins.remove(plugin_name)

    load_plugins()
    write_config()

    # a failed import is disabled again inside load_plugins()
    if plugin_state != "false" and plugin_name in config.disabled_plugins:
        return "This plugin failed to start", 500

    return "OK", 200


@server.route("/remove", methods=["POST"])
def remove_plugin(request):

    # parse out the plugin name and create the path to remove
    plugin_name = request.query["plugin"]

    # check if the plugin is in one of the lists
    # prevents a manually written POST req removing something it shouldn't
    if plugin_name in config.plugins:
        directory = f"lib/plugins/{plugin_name}/"

        # remove the plugin directory
        rmtree(directory)

        # remove the entries from the plugin and disabled lists
        config.plugins.remove(plugin_name)
        if plugin_name in config.disabled_plugins:
            config.disabled_plugins.remove(plugin_name)

        # write this config
        write_config()
        load_plugins()

        # redirect back to the config page
        return "OK", 200
    return "404 Not Found Buddy!", 404


@server.route("/update", methods=["POST"])
def update_plugin(request):
    global install_state

    plugin = request.query.get("plugin")

    # installed and in the cached indexes, as a manually written POST could name anything
    name, repo = find_plugin(plugin)

    if plugin not in config.plugins or name is None:
        return "404 Not Found Buddy!", 404

    if install_state is not None and not install_state["finished"]:
        return "Another install is running", 409

    install_state = {"plugin": plugin,
                     "name": name,
                     "done": 0,
                     "total": 0,
                     "finished": False,
                     "error": None}

    loop.create_task(install_plugin(plugin, repo))
    return "OK", 200


@server.route("/config", methods=["GET", "POST"])
def configure_plugin(request):

    plugin = request.query["plugin"]

    if plugin in config.plugins:
        p = __import__(f"/lib/plugins/{plugin}")

        # Plugins without a settings page fall back to a default
        config_page = f"lib/plugins/{plugin}/config.html"
        try:
            os.stat(config_page)
            configurable = True
        except OSError:
            config_page = "html/no-config.html"
            configurable = False

        if request.method == "POST":
            if "reset" in request.form:
                try:
                    os.remove(f"lib/plugins/{plugin}/config.json")
                except OSError:
                    print(f"{plugin} has no saved config to reset")
            else:
                # Check if the plugin has it own processor
                process = getattr(p, "process_config", None)
                if process:
                    process(request.form)
                elif configurable:
                    with open(f"lib/plugins/{plugin}/config.json", "w") as file:
                        json.dump(request.form, file)
                else:
                    # nothing to configure
                    return redirect(f"/config?plugin={plugin}", status=303)

            del sys.modules[f"/lib/plugins/{plugin}"]
            gc.collect()

            # only enabled plugins are loaded, a disabled one reloads when enabled
            for index, (name, _module, needs_internet) in enumerate(loaded):
                if name == plugin:
                    loaded[index] = (plugin, import_plugin(plugin), needs_internet)
                    pick_rotation()
                    reset_transition()
                    break
            return redirect(f"/config?plugin={plugin}", status=303)

        show_reset = configurable and not hasattr(p, "process_config")

        try:
            with open(f"/lib/plugins/{plugin}/package.json") as file:
                name = json.load(file).get("name", plugin)
        except (OSError, ValueError):
            name = plugin

        return render_template("html/config.html", plugin=plugin, name=name, placeholder=p, config_page=config_page, show_reset=show_reset)

    return "404 Not Found Buddy!", 404


@server.route("/usage.json")
def usage(_request):
    # statvfs reports fragment size, total fragments and free fragments
    frsize, blocks, bfree = os.statvfs("/")[1:4]

    # collect first or the free figure counts garbage that isn't really in use.
    # mem_free() walks the whole heap, so it's read once
    gc.collect()
    mem_free = gc.mem_free()
    j = {"flash_total": frsize * blocks, "flash_free": frsize * bfree,
         "mem_total": gc.mem_alloc() + mem_free, "mem_free": mem_free}

    if sd_present:
        try:
            frsize, blocks, bfree = os.statvfs("/sd")[1:4]
            j["sd_total"] = frsize * blocks
            j["sd_free"] = frsize * bfree
        except OSError:
            pass

    return json.dumps(j), 200, "application/json"


@server.route("/plugins.json")
def plugins(_request):
    names = {}
    hashes = {}
    for plugin in config.plugins:
        # no readable manifest leaves it out, and the page title-cases the folder
        try:
            with open(f"/lib/plugins/{plugin}/package.json") as file:
                manifest = json.load(file)
            hashes[plugin] = manifest.get("hash")
            names[plugin] = manifest["name"]
        except (OSError, ValueError, KeyError):
            pass

    j = {"plugins": config.plugins, "disabled": config.disabled_plugins, "names": names, "hashes": hashes}
    return json.dumps(j), 200, "application/json"


@server.route("/thumbnail/<plugin>")
def thumbnail(_request, plugin):
    file = f"/lib/plugins/{plugin}/thumbnail.png"
    if plugin not in config.plugins or not server.file_exists(file):
        return "404 Not Found Buddy!", 404

    # a day without asking the board again, an updated plugin's picture can lag that long
    response = serve_file(file)
    response.headers["Cache-Control"] = "max-age=86400"
    return response


def parse_repo(url):
    """(url, host, port, use_tls, base) for an extra repository's address, the
    url tidied, or None if it isn't one. Takes the folder holding index.json or
    index.json itself, over https or http, with a port or without. A github.com
    repository's page becomes its branch's raw files, main unless it names one."""
    url = url.strip()
    if url.endswith("/index.json"):
        url = url[:-11]
    url = url.rstrip("/")

    # it goes into request lines, URLs and the pages, so plain characters only
    if len(url) > 200 or any(c in " \"'<>\\?#%" or not " " < c < "\x7f" for c in url):
        return None

    if url.startswith("https://"):
        use_tls, rest = True, url[8:]
    elif url.startswith("http://"):
        use_tls, rest = False, url[7:]
    else:
        return None

    host, path = (rest.split("/", 1) + [""])[:2]
    port = None
    if ":" in host:
        host, port = host.rsplit(":", 1)
        try:
            port = int(port)
        except ValueError:
            return None
        if not 0 < port < 65536:
            return None
    if not host:
        return None

    parts = path.split("/")
    if host == "github.com" and all(parts) and (len(parts) == 2 or (len(parts) == 4 and parts[2] == "tree")):
        branch = parts[3] if len(parts) == 4 else "main"
        host, port, use_tls = "raw.githubusercontent.com", None, True
        path = f"{parts[0]}/{parts[1]}/refs/heads/{branch}"

    base = f"/{path}" if path else ""
    address = host if port is None else f"{host}:{port}"
    return f"{'https' if use_tls else 'http'}://{address}{base}", host, port, use_tls, base


def repo_cache(url):
    """The index cache file for an extra repository, named for its address so a
    cache is never read as another repository's."""
    h = 5381
    for byte in url.encode():
        h = (h * 33 + byte) & 0xFFFFFFFF
    return f"/index-cache-{h:08x}.json"


def set_repositories(urls):
    """Use these extra repositories from now on, and delete the cached indexes of
    any others."""
    global extra_repos, indexes_at

    repos = []
    for url in urls:
        repo = parse_repo(url) if isinstance(url, str) else None
        if repo is None or len(repos) == REPOS_MAX or repo[0] in [r[0] for r in repos]:
            continue
        repos.append(repo + (repo_cache(repo[0]),))

    # a new repository's list is wanted the next time a page asks
    if repos != extra_repos:
        indexes_at = None
    extra_repos = repos

    keep = [repo[5][1:] for repo in repos]
    for name in os.listdir("/"):
        # a .part can be open while the lists are downloading, so those stay
        if indexes_busy and name.endswith(".part"):
            continue
        if name.startswith("index-cache-") and name not in keep:
            try:
                os.remove(f"/{name}")
            except OSError:
                pass


def load_repositories():
    try:
        with open(REPOS_FILE) as file:
            urls = json.load(file)["repositories"]
    except (OSError, ValueError, KeyError, TypeError):
        urls = []
    set_repositories(urls if isinstance(urls, list) else [])


@server.route("/repositories", methods=["POST"])
def plugin_repositories(request):
    """Set the extra repositories, one address per line. Answers with the list
    as it was kept, tidied."""
    urls = []
    for line in request.form.get("value", "").split("\n"):
        if not line.strip():
            continue
        repo = parse_repo(line)
        if repo is None:
            return f"Not a repository address: {line.strip()}".encode(), 400, "text/plain"
        if repo[0] not in urls:
            urls.append(repo[0])

    if len(urls) > REPOS_MAX:
        return f"{REPOS_MAX} repositories at most", 400, "text/plain"

    with open(REPOS_FILE, "w") as file:
        json.dump({"repositories": urls}, file)
    set_repositories(urls)

    return json.dumps(urls), 200, "application/json"


def valid_plugin_name(plugin):
    return isinstance(plugin, str) and 0 < len(plugin) <= 40 and all(c in PLUGIN_NAME_CHARS for c in plugin)


def extra_indexes():
    """Each extra repository's cached index that reads, as (position, plugins,
    details). One that's missing, too big or malformed is passed over."""
    for n, repo in enumerate(extra_repos):
        try:
            if os.stat(repo[5])[6] > REPO_INDEX_MAX:
                continue
            with open(repo[5]) as file:
                index = json.load(file)
            plugins = index["plugins"]
            details = index.get("details", {})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, MemoryError):
            continue
        if isinstance(plugins, dict) and isinstance(details, dict):
            yield n, plugins, details


def add_extra_plugins(index):
    """Add the extra repositories' plugins to the official index, each marked
    with the repository it's from. A folder name the official index or an
    earlier repository already has stays as it is, so a plugin's updates always
    come from one place."""
    if not extra_repos or not isinstance(index, dict) or not isinstance(index.get("plugins"), dict):
        return

    plugins = index["plugins"]
    details = index.get("details")
    if not isinstance(details, dict):
        details = index["details"] = {}
    source = {}

    for n, extra_plugins, extra_details in extra_indexes():
        for plugin, name in extra_plugins.items():
            if plugin in plugins or not isinstance(name, str) or not valid_plugin_name(plugin):
                continue
            about = extra_details.get(plugin)
            plugins[plugin] = name
            details[plugin] = about if isinstance(about, dict) else {}
            source[plugin] = n

    index["repositories"] = [repo[0] for repo in extra_repos]
    index["source"] = source


def find_plugin(plugin):
    """A plugin's display name in the cached indexes, or None, and the extra
    repository it installs from, None for the official one. The official index
    is asked first, as add_extra_plugins() lists them."""
    try:
        with open(INDEX_CACHE) as file:
            plugins = json.load(file)["plugins"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, None

    if plugin in plugins:
        return plugins[plugin], None

    if valid_plugin_name(plugin):
        for n, extra_plugins, _details in extra_indexes():
            name = extra_plugins.get(plugin)
            if isinstance(name, str):
                return name, extra_repos[n]

    return None, None


@server.route("/index.json")
def serve_index(_request):
    # asking is what downloads the lists, and the cache answers meanwhile
    refresh_indexes()

    try:
        with open(INDEX_CACHE, "r") as file:
            index = json.load(file)

    except (ValueError, OSError):
        # nothing cached yet, tell the page to come back
        index = {"plugins": {}, "pending": True}

    else:
        # the extra repositories join the official list, but never hold it up
        add_extra_plugins(index)

    # the pages show what's cached now, and look again for newer lists
    index["updating"] = indexes_busy

    # so the pages stop waiting for the catalogue while offline
    index["offline"] = connection != ONLINE

    # as bytes, so Content-Length counts the bytes of a name like Bézier, not its characters
    return json.dumps(index).encode(), 200, "application/json"


@server.route("/install.json")
def serve_install_status(_request):
    global install_state

    if install_state is None:
        return "{}", 200, "application/json"

    state = install_state
    if state["finished"]:
        install_state = None
    return json.dumps(state), 200, "application/json"


def sync_time():
    """Set the clock from NTP, which doubles as the check for the internet.
    Returns None once synced, or the error."""
    global time_sync_at, time_sync_failures

    try:
        if time_sync_failures:
            # The cached server can be one that's stopped answering, and the
            # cache is kept across reboots and judged by a clock that NTP never
            # set, so it would be tried for good. Each lookup of the pool hands
            # out another server.
            ntptime.host = socket.getaddrinfo(NTP_HOST, 123)[0][-1][0]
        else:
            # an address, so ntptime doesn't look the name up on every check
            ntptime.host = fetch.resolve(NTP_HOST, 123)[-1][0]
        ntptime.settime()
        error = None
    except (OSError, OverflowError, ValueError) as e:
        error = e

    # the next sync while online: a day on, or soon if this one failed
    if error is None:
        time_sync_failures = 0
        wait = RESYNC_INTERVAL
    else:
        wait = CHECK_DELAYS[min(time_sync_failures, len(CHECK_DELAYS) - 1)]
        time_sync_failures += 1
    time_sync_at = time.ticks_add(time.ticks_ms(), wait * 1000)

    return error


def set_connection(state):
    global connection, time_sync_at, time_sync_failures

    was_online = connection == ONLINE
    connection = state
    print("connection:", CONNECTION_NAMES[state])

    # plugins that need the internet join or leave the rotation
    if was_online != (state == ONLINE):
        pick_rotation()

    # Online by way of GitHub, with NTP still failing. The internet is there, so
    # the clock's retries start again from the quick end, on a fresh server.
    if state == ONLINE and time_sync_failures:
        time_sync_failures = 1
        time_sync_at = time.ticks_ms()


def refresh_indexes():
    """Start downloading the plugin lists, unless they're on their way already or
    were downloaded a short while ago. The web pages are what ask."""
    global indexes_busy, indexes_at

    if indexes_busy or connection != ONLINE:
        return

    # a clock that's been set back counts as stale, not as fresh for years
    if indexes_at is not None and 0 <= time.time() - indexes_at < INDEX_FRESH:
        return

    indexes_busy = True
    indexes_at = time.time()
    loop.create_task(download_indexes())


async def download_indexes():
    """Fetch the official index, then each extra repository's, one connection at
    a time and not while an install has one open. A failed one leaves its cache
    as it was."""
    global indexes_busy, indexes_at, index_failed

    wanted = [(INDEX_HOST, None, True, INDEX_PATH, INDEX_CACHE)]
    wanted += [(host, port, use_tls, f"{base}/index.json", cache)
               for _url, host, port, use_tls, base, cache in extra_repos]

    try:
        for host, port, use_tls, path, cache in wanted:
            while install_state is not None and not install_state["finished"]:
                await asyncio.sleep_ms(200)

            download = fetch.AsyncFetch(host, port, use_tls)
            try:
                download.fetch(path, file=cache)
                while download.update() == fetch.AsyncFetch.FETCHING:
                    await asyncio.sleep_ms(100)
            except Exception as e:  # noqa: BLE001
                # anything at all from someone else's server
                print("plugin list failed:", host, path, e)
                indexes_at = time.time() - INDEX_FRESH + INDEX_RETRY
                # an extra repository's failure is only its own
                if cache == INDEX_CACHE:
                    index_failed = True
            finally:
                download.reset()
    finally:
        indexes_busy = False


async def watch_connection():
    global index_failed

    lost_at = time.ticks_ms()
    reconnects = 0

    # boot has just tried NTP, so the first check waits
    check_at = time.ticks_add(time.ticks_ms(), CHECK_DELAYS[0] * 1000)
    checks = 1

    while True:
        now = time.ticks_ms()

        if not wifi.is_connected():
            if connection != NO_WIFI:
                lost_at = now
                reconnects = 0
                set_connection(NO_WIFI)

            # cyw43 rejoins a short dropout by itself; a long one needs the radio restarted
            elif time.ticks_diff(now, lost_at) > RECONNECT_DELAYS[min(reconnects, len(RECONNECT_DELAYS) - 1)] * 1000:
                wifi.disconnect()
                wifi.connect()
                lost_at = time.ticks_ms()
                reconnects += 1

            await asyncio.sleep(1)
            continue

        if connection == NO_WIFI:
            check_at = now
            checks = 0
            set_connection(NO_INTERNET)

        if connection == NO_INTERNET:
            if time.ticks_diff(now, check_at) >= 0:
                error = sync_time()
                online = error is None

                # A network that blocks NTP can still reach GitHub. A failed
                # lookup, a negative lwIP code, means DNS is down, and GitHub's
                # lookup would block for as long again.
                dns_down = isinstance(error, OSError) and isinstance(error.errno, int) and error.errno < 0
                if not online and not dns_down:
                    probe = fetch.AsyncFetch(INDEX_HOST)
                    probe.fetch(INDEX_PATH, method="HEAD")
                    try:
                        while probe.update() == fetch.AsyncFetch.FETCHING:
                            await asyncio.sleep_ms(100)
                        online = True
                    except (OSError, ValueError, fetch.HTTPException) as e:
                        print("index check failed:", e)
                    probe.reset()

                if online:
                    set_connection(ONLINE)
                else:
                    check_at = time.ticks_add(time.ticks_ms(), CHECK_DELAYS[min(checks, len(CHECK_DELAYS) - 1)] * 1000)
                    checks += 1

            await asyncio.sleep(1)
            continue

        # A plugin list that couldn't be downloaded: one unreachable host could be
        # just that host, so check NTP as well
        if index_failed:
            index_failed = False
            if sync_time() is not None:
                check_at = time.ticks_add(time.ticks_ms(), CHECK_DELAYS[0] * 1000)
                checks = 1
                set_connection(NO_INTERNET)

        # Online by way of GitHub leaves the clock unset if NTP was what failed,
        # and a set one drifts over the weeks a board now stays on for. A failure
        # here says nothing new about the connection, so it only reschedules.
        if connection == ONLINE and time.ticks_diff(time.ticks_ms(), time_sync_at) >= 0:
            sync_time()

        await asyncio.sleep_ms(100)

###
# CheerLights
###

# The CheerLights colour for plugins, as fetch.cheerlights. A plugin showing it
# calls cheerlights.want() every frame and reads hex, name, rgb and serial. The
# board subscribes over MQTT only while a plugin has wanted it in the last
# CL_WANT_FOR ms, and only while online with the display on. The broker holds the
# colour as a retained message, so it comes as soon as the subscription is made,
# and each change as it happens, with nothing polled.
CL_HOST = "mqtt.cheerlights.com"
CL_PORT = 1883
CL_WANT_FOR = 10 * 60 * 1000
# a ping every 45 s keeps inside the 60 s keepalive, and one unanswered in 15 s is a dead link
CL_PING_EVERY = 45 * 1000
CL_PING_WAIT = 15 * 1000
# to connect, then be subscribed
CL_OPEN_WAIT = 10 * 1000
# seconds before trying again after a failure, doubling, so an outage never becomes a storm
CL_RETRY_FIRST = 5
CL_RETRY_MOST = 120
# a packet longer than this is skipped unread. The colour's are under 20 bytes.
CL_PACKET_MAX = 128
CL_PALETTE = {"red": "#ff0000", "green": "#008000", "blue": "#0000ff", "cyan": "#00ffff",
              "white": "#ffffff", "oldlace": "#fdf5e6", "purple": "#800080", "magenta": "#ff00ff",
              "yellow": "#ffff00", "orange": "#ffa500", "pink": "#ffc0cb"}
CL_NAMES = {value: key for key, value in CL_PALETTE.items()}


def cl_hex(payload):
    """A payload's '#rrggbb' in lowercase, or None if it isn't one."""
    try:
        text = payload.decode().strip().lower()
    except ValueError:
        return None
    return text if len(text) == 7 and text[0] == "#" and not text[1:].strip("0123456789abcdef") else None


def cl_name(payload):
    """A payload's palette name, or None if it isn't one. warmwhite was oldlace's first name."""
    try:
        text = payload.decode().strip().lower().replace(" ", "").replace("-", "")
    except ValueError:
        return None
    text = "oldlace" if text == "warmwhite" else text
    return text if text in CL_PALETTE else None


def cl_packet(first, body):
    """An MQTT packet: type and flags, the body's length as a varint, the body."""
    head = bytearray((first,))
    size = len(body)
    while size > 127:
        head.append((size & 127) | 128)
        size >>= 7
    head.append(size)
    return bytes(head) + body


def cl_string(text):
    return bytes((len(text) >> 8, len(text) & 255)) + text


def cl_hello(client):
    """CONNECT (MQTT 3.1.1, clean session, 60 s keepalive) then SUBSCRIBE to hex and
    color at QoS 0, for one write: a client needn't wait for the CONNACK."""
    connect = cl_packet(0x10, cl_string(b"MQTT") + b"\x04\x02\x00\x3c" + cl_string(client))
    return connect + cl_packet(0x82, b"\x00\x01" + cl_string(b"hex") + b"\x00" + cl_string(b"color") + b"\x00")


class CLParser:
    """Splits a byte stream into MQTT packets, in whatever pieces it arrives, and
    calls handle(type, flags, body) for each. Bytes are read straight into the
    buffer, space() then took(), and a packet too long for it is skipped."""

    def __init__(self, handle, size=CL_PACKET_MAX):
        self.handle = handle
        self.buf = bytearray(size)
        self.view = memoryview(self.buf)
        self.reset()

    def reset(self):
        self.held = 0  # bytes in buf
        self.skip = 0  # bytes of a skipped packet still to come

    def space(self):
        # never empty: a packet that fits is passed on as soon as it's whole
        return self.view[self.held:] if self.held else self.view

    def length(self, at, held):
        """The remaining-length varint at buf[at:held] as (length, where the body
        starts), or None if it isn't all there yet."""
        size = shift = 0
        while at < held:
            byte = self.buf[at]
            size |= (byte & 127) << shift
            at += 1
            if byte < 128:
                return size, at
            shift += 7
            if shift > 21:
                raise ValueError("bad packet length")
        return None

    def took(self, count):
        """count more bytes have been read into space()."""
        buf = self.buf
        held = self.held + count
        start = 0
        while start < held:
            if self.skip:
                drop = min(self.skip, held - start)
                self.skip -= drop
                start += drop
                continue
            found = self.length(start + 1, held)
            if found is None:
                break
            size, body = found
            if body - start + size > len(buf):
                self.skip = size
                start = body
                continue
            if body + size > held:
                break
            self.handle(buf[start] >> 4, buf[start] & 15, self.view[body:body + size])
            start = body + size

        # an unfinished packet moves to the front
        held -= start
        for i in range(held):
            buf[i] = buf[start + i]
        self.held = held


class CheerLights:
    """fetch.cheerlights. Plugins call want() and read live, hex, name, rgb,
    serial and at. cheerlights_service() calls step()."""

    def __init__(self):
        self.live = False
        self.hex = self.name = self.rgb = None
        self.serial = self.at = 0
        self.sock = None
        self.parser = CLParser(self._packet)
        self.client = ("artmatrix-%02x%02x%02x" % tuple(os.urandom(3))).encode()
        self._want = None  # ticks of the last want(), None once it has run out
        self._retry = CL_RETRY_FIRST
        self._retry_at = None
        self._out = b""
        self._sent = 0
        self._now = 0

    def want(self):
        self._want = time.ticks_ms()

    def wanted(self):
        return self._want is not None

    def step(self, now, allowed):
        """One short go at the link, with no waiting: open it, read, keep it alive,
        send. now is time.ticks_ms()."""
        self._now = now

        # cleared, as a ticks value days old can read as recent once they wrap
        if self._want is not None and time.ticks_diff(now, self._want) >= CL_WANT_FOR:
            self._want = None

        if not allowed or self._want is None:
            if self.sock is not None:
                self._close(b"\xe0\x00")  # DISCONNECT
                logging.info("cheerlights: disconnected,", "not wanted" if allowed else "offline or display off")
            return

        try:
            if self.sock is None:
                # waiting while 0 < time left <= the longest wait, so one from days ago has passed
                if self._retry_at is not None and 0 < time.ticks_diff(self._retry_at, now) <= CL_RETRY_MOST * 1000:
                    return
                self._open(now)
            self._pump(now)
        except Exception as e:  # noqa: BLE001
            # anything at all, from the network or the broker, closes and backs off
            self._close()
            # A failed lookup, a negative lwIP code, held the display for seconds, and
            # another would too, so the next waits longest.
            if isinstance(e, OSError) and isinstance(e.errno, int) and e.errno < 0:
                self._retry = CL_RETRY_MOST
            self._retry_at = time.ticks_add(now, self._retry * 1000)
            logging.warn("cheerlights:", e, "- next try in", self._retry, "s")
            self._retry = min(self._retry * 2, CL_RETRY_MOST)

    def _open(self, now):
        # The lookup blocks, but fetch.resolve() keeps the address for 30 minutes
        # and through reboots, so it's rare. The connect itself doesn't wait.
        family, kind, proto, _, address = fetch.resolve(CL_HOST, CL_PORT)
        sock = socket.socket(family, kind, proto)
        sock.setblocking(False)
        try:
            sock.connect(address)
        except OSError as e:
            if e.errno != errno.EINPROGRESS:
                sock.close()
                raise
        self.sock = sock
        self.parser.reset()
        self._out = cl_hello(self.client)
        self._sent = 0
        self._opened = now
        self._ping_at = time.ticks_add(now, CL_PING_EVERY)
        self._pong_by = None

    def _pump(self, now):
        sock = self.sock

        # a few reads of whatever has arrived. None is nothing yet, 0 a closed link.
        for _ in range(4):
            count = sock.readinto(self.parser.space())
            if count is None:
                break
            if not count:
                raise OSError("closed by the broker")
            self.parser.took(count)

        if not self.live:
            if time.ticks_diff(now, self._opened) > CL_OPEN_WAIT:
                raise OSError("no answer from " + CL_HOST)
        elif self._pong_by is not None:
            if time.ticks_diff(now, self._pong_by) > 0:
                raise OSError("no answer to a ping")
        elif time.ticks_diff(now, self._ping_at) >= 0:
            self._out = self._out[self._sent:] + b"\xc0\x00"  # PINGREQ
            self._sent = 0
            self._pong_by = time.ticks_add(now, CL_PING_WAIT)
            self._ping_at = time.ticks_add(now, CL_PING_EVERY)

        # None while still connecting, or with the send buffer full
        if self._sent < len(self._out):
            self._sent += sock.write(memoryview(self._out)[self._sent:]) or 0

    def _packet(self, kind, flags, body):
        if kind == 3:  # PUBLISH, retained or not
            end = 2 + ((body[0] << 8) | body[1])
            topic = bytes(body[2:end])
            payload = bytes(body[end + (2 if flags & 6 else 0):])
            if topic == b"hex":
                code = cl_hex(payload)
                if code:
                    self._colour(code, CL_NAMES.get(code, self.name))
            elif topic == b"color":
                name = cl_name(payload)
                if name:
                    # The two topics come one after the other. The palette fills in
                    # the other half, so a change is one change, unless the hex is one
                    # the palette doesn't have.
                    code = self.hex
                    if code is None or CL_NAMES.get(code, name) != name:
                        code = CL_PALETTE[name]
                    self._colour(code, name)
        elif kind == 2:  # CONNACK
            if body[1]:
                raise OSError("connection refused, code %d" % body[1])
        elif kind == 9:  # SUBACK
            if b"\x80" in bytes(body[2:]):
                raise OSError("subscription refused")
            self.live = True
            self._retry = CL_RETRY_FIRST
            logging.info("cheerlights: subscribed at", CL_HOST)
        elif kind == 13:  # PINGRESP
            self._pong_by = None

    def _colour(self, code, name):
        self.at = self._now
        if code != self.hex or name != self.name:
            self.hex, self.name = code, name
            self.rgb = (int(code[1:3], 16), int(code[3:5], 16), int(code[5:7], 16))
            self.serial += 1
            logging.info("cheerlights:", name, code)

    def _close(self, goodbye=None):
        if self.sock is not None:
            try:
                if goodbye and self.live:
                    self.sock.write(goodbye)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.live = False
        self._out = b""
        self._sent = 0


# On fetch, the module every plugin already uses: getattr(builtins, ...) can't see
# an attribute set on builtins in this MicroPython, only a bare name can.
cheerlights = fetch.cheerlights = CheerLights()


async def cheerlights_service():
    while True:
        cheerlights.step(time.ticks_ms(), display_on and connection == ONLINE)
        await asyncio.sleep_ms(100 if cheerlights.sock else 500)


@server.route("/cheerlights.json", methods=["GET"])
def device_cheerlights(_request):
    """The CheerLights service's state, for checking it: whether a plugin wants
    it, whether it is connected and subscribed, and the colour it has."""
    c = cheerlights
    now = time.ticks_ms()
    return json.dumps({
        "wanted": c.wanted(),
        "connected": c.sock is not None,
        "live": c.live,
        "hex": c.hex,
        "name": c.name,
        "serial": c.serial,
        "age_ms": time.ticks_diff(now, c.at) if c.serial else None,
        "allowed": display_on and connection == ONLINE,
    }), 200, "application/json"


async def install_plugin(plugin, repo=None):

    # from the official repository, or the extra one find_plugin() found it in
    if repo is None:
        install_fetch = fetch.AsyncFetch(INDEX_HOST)
        plugin_base = f"{INDEX_BASE}/{plugin}/"
    else:
        install_fetch = fetch.AsyncFetch(repo[1], repo[2], repo[3])
        plugin_base = f"{repo[4]}/{plugin}/"

    temp_location = f"{INSTALL_DIR}/{plugin}"
    package_file = "package.json"

    try:
        # get the manifest for the plugin
        install_fetch.fetch(f"{plugin_base}{package_file}")

        # we can't do anything else until that file is with us.
        while install_fetch.update() == fetch.AsyncFetch.FETCHING:
            await asyncio.sleep_ms(5)

        # total number of plugin files
        j = install_fetch.to_json()
        install_state["total"] = len(j["urls"])

        try:
            os.mkdir(INSTALL_DIR)
        except OSError as e:
            if e.errno != errno.EEXIST:
                raise

        try:
            os.mkdir(temp_location)
        except OSError as e:
            if e.errno != errno.EEXIST:
                raise

        # kept with the plugin, load_plugins() reads requires_internet from it
        with open(f"{temp_location}/package.json", "w") as file:
            json.dump(j, file)

        expected_prefix = f"plugins/{plugin}/"

        # download each file listed for the requested plugin
        for dest, src in j["urls"]:
            package_file = src
            if ".." in dest or not dest.startswith(expected_prefix):
                raise ValueError
            file_path = dest[len(expected_prefix):]
            if "/" in file_path:

                # split the folders out so we can create them
                folders = file_path.split("/")

                # the last element is the file name, we don't need that.
                folders.pop()

                # go through and create the sub folders.
                current = temp_location
                for folder in folders:
                    current += f"/{folder}"
                    try:
                        os.mkdir(current)
                    except OSError as e:
                        if e.errno != errno.EEXIST:
                            raise

            # grab the next file
            install_fetch.fetch(f"{plugin_base}{src}", file=f"{temp_location}/{file_path}")
            while install_fetch.update() == fetch.AsyncFetch.FETCHING:
                await asyncio.sleep_ms(5)

            # bump the counter by one
            install_state["done"] += 1

        target = f"/lib/plugins/{plugin}"

        if plugin in config.plugins:
            was_disabled = plugin in config.disabled_plugins
            old_location = f"{temp_location}.old"

            # the user's files are whatever neither version ships, like config.json or pictures
            shipped = {"package.json"}
            shipped.update(src for _dest, src in j["urls"])
            try:
                with open(f"{target}/package.json") as file:
                    shipped.update(src for _dest, src in json.load(file)["urls"])
            except (OSError, ValueError, KeyError):
                pass

            # left behind by an update that was cut off
            try:
                rmtree(old_location)
            except OSError:
                pass

            # no awaits from here on, so the old version never runs half swapped
            os.rename(target, old_location)
            os.rename(temp_location, target)

            folders = [""]
            while folders:
                folder = folders.pop()
                for entry, kind, *_ in list(os.ilistdir(old_location + folder)):
                    path = f"{folder}/{entry}"
                    if kind & 0x4000:
                        try:
                            os.mkdir(target + path)
                        except OSError as e:
                            if e.errno != errno.EEXIST:
                                raise
                        folders.append(path)
                    elif path[1:] not in shipped:
                        os.rename(old_location + path, target + path)

            rmtree(old_location)

            for key in list(sys.modules):
                if key == target or (key.startswith("plugins.") and key.split(".")[1] == plugin):
                    del sys.modules[key]
            plugin_failures.pop(plugin, None)

            load_plugins()
            reset_transition()

            if plugin in config.disabled_plugins and not was_disabled:
                install_state["error"] = "updated but failed to start"
        else:
            # now it's done, we can move the downloaded plugin to the right folder.
            os.rename(temp_location, target)

            config.plugins.append(plugin)
            load_plugins()

            if plugin in config.disabled_plugins:
                install_state["error"] = "installed but failed to start"
            else:
                write_config()

    except (OSError, ValueError, KeyError, fetch.HTTPException):
        try:
            # the download failed. we want to remove the folder.
            rmtree(temp_location)
        except OSError:
            pass

        install_state["error"] = f"unable to download {package_file}"

    # complete or not, we're done now. Close the connection, a later install makes its own.
    install_fetch.reset()
    install_state["finished"] = True


def draw_wifi_icon(surface, x1, y1, connected, label=None, scale=1):
    """The Wi-Fi arcs with their centre at x1, y1, drawn at scale. Unless
    connected they're crossed out in red, with label centred below."""

    radius = 10
    arc = 50
    line_angle = math.radians(arc)
    dx = ((radius * 2) / 2) * math.cos(line_angle) * scale
    dy = ((radius * 2) / 2) * math.sin(line_angle) * scale
    oy = -7 * scale
    ox = -1 * scale

    surface.pen = color.white
    for r in range(0, radius + 1, 5):
        surface.shape(shape.arc(x1, y1, r * scale, (r + 3) * scale, -arc, arc))
    surface.shape(shape.circle(x1, y1 - scale, 2 * scale))

    if not connected:
        surface.pen = color.red
        surface.shape(shape.line(x1 + ox - dx, y1 + oy - dy, x1 + ox + dx, y1 + oy + dy, 2 * scale))

        if label:
            surface.font = font.smart
            w, h = surface.measure_text(label)
            x = (surface.width / 2) - (w / 2)
            surface.pen = color.white
            surface.text(label, vec2(x, 100))


def show_wifi_failed():

    screen.pen = color.rgb(0, 0, 0)
    screen.clear()

    y = 5
    screen.pen = color.white
    screen.font = rom_font.nope
    screen.text("No Wi-Fi :(", 5, y)
    y += 25
    screen.text("Can't reach", 5, y)
    y += 15

    # A long SSID is trimmed
    name = f"{config.wifi_ssid}"
    if screen.measure_text(name)[0] > screen.width - 5:
        while name and screen.measure_text(name + "…")[0] > screen.width - 5:
            name = name[:-1]
        name += "…"
    screen.pen = color.blue
    screen.text(name, 5, y)
    y += 23
    screen.pen = color.white
    screen.text("Still trying.", 5, y)
    y += 15
    screen.text("Hold A+C and", 5, y)
    y += 15
    screen.text("RESET to change", 5, y)
    y += 15
    screen.text("Wi-Fi details.", 5, y)


def wait_for_wifi(deadline):
    while not wifi.is_connected() and time.ticks_diff(deadline, time.ticks_ms()) > 0:
        wifi.tick()
        time.sleep_ms(50)
    return wifi.is_connected()


FADE_DURATION = 500
fade_start = 0
fading = False
current_slot = 0

# A fade blends two still pictures, the outgoing plugin's last frame and the
# incoming one's first, so it runs as smoothly as core1 can flip however long
# the plugins take to draw. incoming_blank is the incoming surface's sample()
# before it drew.
incoming_blank = 0


def reset_transition():
    global fading, current_slot, last_changed
    fading = False
    current_slot = 0
    slot_owner[0] = slot_owner[1] = None
    last_changed = time.time()


async def flip(blend, slots=(), label_slot=None):
    """Commit a frame, then wait for core1 before anything draws again. While
    not online the icon goes over the surfaces in slots, and for its first
    seconds on the plugin's name goes over label_slot, for this frame only."""
    global label_text

    covered = slots if connection != ONLINE and config.network_status and not setup_mode else ()

    label_age = time.ticks_diff(time.ticks_ms(), label_start)
    labelled = (label_slot is not None and (config.plugin_label or setup_mode) and label_name in display_names
                and label_age < LABEL_SOLID + LABEL_FADE)

    if labelled:
        surface = surfaces[label_slot]
        label_patch[:] = memoryview(surface)[LABEL_START:LABEL_START + LABEL_BYTES]

        state = capture_state(surface)
        surface.font = rom_font.nope

        # trimmed once per plugin, the round end takes half the height
        if label_text is None:
            label_text = display_names[label_name]
            room = surface.width - LABEL_PAD - LABEL_HEIGHT // 2
            if surface.measure_text(label_text)[0] > room:
                while label_text and surface.measure_text(label_text + "…")[0] > room:
                    label_text = label_text[:-1]
                label_text += "…"

        width = surface.measure_text(label_text)[0] + LABEL_PAD + LABEL_HEIGHT // 2
        radius = LABEL_HEIGHT / 2

        # the layer alpha fades the pill and the text together
        surface.alpha = 255 if label_age < LABEL_SOLID else 255 - 255 * (label_age - LABEL_SOLID) // LABEL_FADE
        surface.antialias = image.X4
        surface.clip = rect(0, LABEL_Y, surface.width, LABEL_HEIGHT)
        surface.pen = color.rgb(0, 0, 0, 128)
        surface.shape(shape.rounded_rectangle(0, LABEL_Y, width, LABEL_HEIGHT, 0, radius, radius, 0))
        surface.pen = color.rgb(255, 255, 255, 191)
        surface.text(label_text, LABEL_PAD, LABEL_Y + 2)

        apply_state(surface, state)

    # At full size the arcs reach 10 px either side of x1, the cross 16 px above
    # y1 and the dot 1 px below, so this centres the icon in its box, a pixel
    # high by eye
    x1 = ICON_X + ICON_SIZE // 2
    y1 = ICON_Y + round(17 * ICON_SCALE)
    s = ICON_SCALE

    for slot in covered:
        surface = surfaces[slot]
        buffer = memoryview(surface)
        patch = icon_patches[slot]
        for row in range(ICON_SIZE):
            start = PATCH_START + row * ROW_BYTES
            patch[row * PATCH_BYTES:(row + 1) * PATCH_BYTES] = buffer[start:start + PATCH_BYTES]

        # the surface's pen, clip and so on are the plugin's
        state = capture_state(surface)
        surface.alpha = 255
        surface.antialias = image.X4
        surface.clip = rect(ICON_X, ICON_Y, ICON_SIZE, ICON_SIZE)
        surface.pen = color.rgb(0, 0, 0, 128)
        surface.shape(shape.rounded_rectangle(ICON_X, ICON_Y, ICON_SIZE, ICON_SIZE, 3, 3, 3, 3))

        draw_wifi_icon(surface, x1, y1, connection != NO_WIFI, scale=s)

        if connection == NO_INTERNET:
            # over the right of the arcs, with a black edge to keep it apart from them
            surface.pen = color.black
            surface.shape(shape.rectangle(x1 + 5 * s, y1 - 14 * s, 4 * s, 16 * s))
            surface.pen = color.rgb(255, 160, 0)
            surface.shape(shape.rectangle(x1 + 6 * s, y1 - 13 * s, 2 * s, 9 * s))
            surface.shape(shape.rectangle(x1 + 6 * s, y1 - 2 * s, 2 * s, 2 * s))

        apply_state(surface, state)

    display.update(blend)

    # Waiting here rather than after the next draw is what keeps the clear from
    # chasing the flip, and the awaits let the web server run meanwhile.
    while display.is_busy():
        await asyncio.sleep_ms(0)

    # the plugin's next frame starts from the pixels it drew
    for slot in covered:
        buffer = memoryview(surfaces[slot])
        patch = icon_patches[slot]
        for row in range(ICON_SIZE):
            start = PATCH_START + row * ROW_BYTES
            buffer[start:start + PATCH_BYTES] = patch[row * PATCH_BYTES:(row + 1) * PATCH_BYTES]

    if labelled:
        memoryview(surfaces[label_slot])[LABEL_START:LABEL_START + LABEL_BYTES] = label_patch


def start_transition():
    global current_plugin, current_slot, fade_start, fading, last_changed, incoming_blank

    prev_slot = current_slot
    outgoing_direct = modules[current_plugin][0] in direct_framebuffer

    current_plugin = (current_plugin + 1) % len(modules)
    name, module = modules[current_plugin]

    if name in direct_framebuffer:
        # it writes surface 0 whatever surface it is handed, so that is its slot
        current_slot = 0
    else:
        current_slot = 1 - prev_slot

    # Two plugins can't share surface 0, and a direct one can't be moved off it,
    # so those transitions cut instead of blending.
    fading = current_slot != prev_slot and not (outgoing_direct and prev_slot != 0)

    if fading:
        # Draw the incoming plugin before any of it is shown. bind() clears its
        # surface, so what it looks like then tells whether the plugin drew.
        bind(name, current_slot)
        incoming_blank = sample(surfaces[current_slot])
        run_plugin(name, module, current_slot)

    gc.collect()

    # timed from here, or a slow first draw is over part of the fade unseen
    fade_start = time.ticks_ms()
    last_changed = time.time()


async def draw():
    global fading, current_slot, label_name, label_start, label_text

    reset_transition()

    while True:
        setup_screen = setup_mode and (not modules or provisioning.phone_joined
                                       or provisioning.status_line != provisioning.WAITING)

        if setup_screen:
            # the plugin showing comes back after, on a full turn with its name
            reset_transition()
            label_name = None
            builtins.screen = surfaces[0]
            provisioning.draw()
            await flip(0)
        elif not display_on:
            # Nothing runs while it's off. A new brightness only reaches the
            # panel with the next flip, so the frame showing is flipped again
            # now and then rather than every frame: dark from the first one.
            await flip(255 if current_slot else 0)
            await asyncio.sleep_ms(250)
            continue
        elif modules:
            name, module = modules[current_plugin]

            if name != label_name:
                label_name = name
                label_start = time.ticks_ms()
                label_text = None

            if fading:
                progress = min(1.0, time.ticks_diff(time.ticks_ms(), fade_start) / FADE_DURATION)
                mix = int(255 * easeOutCubic(progress))

                # Both pictures hold still while core1 blends them. A frame
                # limiter can skip the first update, so one that hasn't drawn yet
                # is still called, or the fade would blend toward black.
                if sample(surfaces[current_slot]) == incoming_blank:
                    run_plugin(name, module, current_slot)

                if progress >= 1.0:
                    fading = False

                await flip(mix if current_slot else 255 - mix, (0, 1), current_slot)
            else:
                healthy = run_plugin(name, module, current_slot, verify=True)

                # just found to write surface 0, so show that rather than the
                # surface it was handed and never touched
                if current_slot and name in direct_framebuffer:
                    current_slot = 0

                await flip(255 if current_slot else 0, (current_slot,), current_slot)

                due = (time.time() - last_changed) > delay
                if (due or not healthy) and len(modules) > 1:
                    start_transition()
        else:
            builtins.screen = surfaces[0]
            # the surface belongs to no plugin now, so the next bind restores fully
            slot_owner[0] = None
            if connection == NO_WIFI:
                show_wifi_failed()
            elif connection == NO_INTERNET and enabled_plugins:
                # everything switched on needs the internet
                draw_qr_screen("No Internet :(", "Scan for plugins")
            else:
                draw_qr_screen("Nothing to show", "Scan for plugins")
            await flip(0)

        await asyncio.sleep_ms(0)

# One join, started before the splash, then the plugins start whatever happened.
# watch_connection() carries on from there. Setup mode skips it and runs its own
# network.
if not setup_mode:
    screen.blit(static_splash, vec2(0, 0))
    draw_wifi_icon(screen, screen.width / 2, 23, False, "Connecting")
    display.update()

    if wait_for_wifi(time.ticks_add(time.ticks_ms(), WIFI_DEADLINE * 1000)):
        # NTP's first packets after a join are often lost, so a few goes. A
        # failed lookup means DNS is down, and another would only wait as long.
        for _ in range(BOOT_SYNC_TRIES):
            error = sync_time()
            if error is None or (isinstance(error, OSError) and isinstance(error.errno, int) and error.errno < 0):
                break
        connection = ONLINE if error is None else NO_INTERNET

print("connection:", CONNECTION_NAMES[connection])


try:
    os.mkdir("/lib")
    os.mkdir("/lib/plugins")
except OSError:
    pass

try:
    rmtree(INSTALL_DIR)
except OSError:
    pass

# A+C shows the setup screen alone and leaves the plugins as they were
if not force_provisioning:
    load_plugins()

# blit the last frame of the splash as a "clear", in the state plugins start
# from as their imports leave theirs behind
apply_state(screen, DEFAULT_STATE)
screen.blit(static_splash, vec2(0, 0))

if setup_mode:
    # only the setup pages are served until set up. provisioning takes the
    # splash on screen as its background
    server.clear_routes()
    import provisioning
else:
    # draw the connected icon and update the display
    draw_wifi_icon(screen, screen.width / 2, 23, wifi.is_connected(), "Connecting")
if sd_present:
    screen.blit(sd_logo, 5, 5)
display.update()

del sd_logo

# we're done with the splash frame so we can remove it now.
del static_splash

print(config.wifi_hostname)
print(wifi.ipv4())
DOMAIN = f"{config.wifi_hostname}.local"

# Core1 owns the surfaces between update() and the flip completing. Up to here
# the blocking wait is what keeps the next clear off a frame core1 is still
# reading; from here draw() waits cooperatively so the web server can run.
display.set_blocking(False)

loop.create_task(draw())
if not setup_mode:
    load_repositories()
    loop.create_task(watch_connection())
    loop.create_task(cheerlights_service())
loop.create_task(flush_config())
server.run(host="0.0.0.0", port=80)
