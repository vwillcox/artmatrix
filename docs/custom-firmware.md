# Custom Firmware: Extra Plugin Repositories

This fork's firmware is Pimoroni's Art Matrix v1.0.0 with a few changes, chiefly a way to
install plugins from repositories other than Pimoroni's. Pimoroni didn't make it and doesn't
support it: report problems on this fork, not to Pimoroni.

- [What's Different](#whats-different)
- [Installing](#installing)
- [Adding a Repository](#adding-a-repository)
- [Going Back](#going-back)
- [Making Your Own Repository](#making-your-own-repository)
- [CheerLights for Plugins](#cheerlights-for-plugins)
- [How the Lists Are Fetched](#how-the-lists-are-fetched)
- [HTTP Endpoints](#http-endpoints)

## What's Different

- **Extra plugin repositories.** Up to four more places to install plugins from, set under
  **Advanced settings > Plugin Repositories** on the settings page. Their plugins appear under
  "Discover more plugins" next to Pimoroni's, marked with the repository they come from. They
  install and update the same way. If a repository can't be reached, only its plugins drop out
  of the list.
- **Display on and off, and mute, for home automation.** `/display` switches the panel and
  sets its brightness, and `/sound` mutes plugins' sounds (see [HTTP Endpoints](#http-endpoints)).
- **Quicker start.** Wi-Fi starts joining before the splash screen. The clock is set from NTP
  before the plugins start, with quick retries just after joining, and resynced now and then
  for the clock's drift. A missing or damaged settings file starts again from the defaults.
- **Smoother switches.** The fade from one plugin to the next blends two still frames, so a
  slow plugin can't make it judder. Garbage collection runs only when memory runs out and at
  each switch, so far fewer frames are held up.
- **Plugin lists only on request.** The plugin lists are downloaded when the settings or
  install page asks for them, at most every 5 minutes, not at boot or on a timer, so the
  picture doesn't stall for a download nobody is looking at.

## Installing

It installs just like Pimoroni's firmware. Each release has two files, the same two flavours
as theirs:

- `artmatrix-vX.X.X-customN-micropython.uf2` is the firmware only. It installs the custom
  firmware and **keeps** your Wi-Fi details, settings and plugins. This is the one you want.
- `artmatrix-vX.X.X-customN-micropython-with-filesystem.uf2` is a complete firmware and
  filesystem image, with the default plugins and settings. It will **replace** your Wi-Fi
  details, settings and any plugins you've installed!

Download one from the [latest release](https://github.com/vwillcox/artmatrix/releases/latest),
then:

* Connect your Art Matrix to your computer with a USB Type-C cable.
* Press and hold the BOOT button.
* Briefly tap the RESET button.
* A disk named "RP2350" should appear on your computer.
* Drag and drop the .uf2 onto this disk.
* Your Art Matrix will update and then reboot!

The settings page then shows the release under **Firmware**, for example `v1.0.0-custom2`.

### What the Firmware-Only File Changes

Most of this firmware's changes are in three files on the board's own storage, not in the
firmware itself: `main.py`, `html/settings.html` and `html/install.html`. Pimoroni's
firmware-only file never touches the storage, so this one carries copies of the three files.
The first time a new release starts, it puts them in place before the plugins start, which
takes a moment. It only writes a file that differs, and keeps the first copy of each file it
replaces in `/.custom-firmware/backup` on the board. It does this once for each release, so
if you copy your own `main.py` over afterwards, it stays until you flash another release.

### By Hand

You can also copy the three files onto a board running Pimoroni's v1.0.0 firmware, with no
reflashing. This is how the custom firmware is developed. Get the files from `firmware/` in
this repository (or the "Source code" zip on a release), connect the board by USB, and copy
them with [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html).
`uvx mpremote` runs it without installing it, if you have [uv](https://docs.astral.sh/uv/).
`pip install mpremote` works too, then type `mpremote` instead of `uvx mpremote`. From the
`firmware` folder:

```sh
# keep the board's own copies first
mkdir -p backup/html
uvx mpremote cp :main.py backup/main.py
uvx mpremote cp :html/settings.html backup/html/settings.html
uvx mpremote cp :html/install.html backup/html/install.html

# then copy the new ones over and restart
uvx mpremote cp main.py :main.py
uvx mpremote cp html/settings.html :html/settings.html
uvx mpremote cp html/install.html :html/install.html
uvx mpremote reset
```

[Thonny](https://thonny.org/) works too. Press its Stop button to interrupt the board, open
**View > Files**, upload the three files to the same places on the board, then press the
board's RESET button.

From a clone of this repository, `tools/backup_repos_files.sh` and
`tools/deploy_repos_files.sh` do the same steps and then check that the board's web page comes
back. They need the board's address: `ARTMATRIX_HOST=<name>.local tools/deploy_repos_files.sh`.

## Adding a Repository

1. Open `http://<name>.local`, the settings page, and go to **Advanced settings > Plugin
   Repositories**.
2. Enter one address per line, up to four, and press **Save**. Any of these work:
   - a GitHub repository's page: `https://github.com/vwillcox/artmatrix-my-plugins`
   - a branch other than `main`: `https://github.com/you/your-plugins/tree/dev`
   - any web folder that holds an `index.json`, over https or http:
     `https://raw.githubusercontent.com/you/your-plugins/refs/heads/main`
3. Press **Discover more plugins**. The new repository's plugins appear after a few seconds,
   each with "from owner/repository" under its author.

If a repository has a plugin with the same folder name as one of Pimoroni's, Pimoroni's is the
one listed and installed. Between two extra repositories, the one higher in the list wins.

To try it out, [vwillcox/artmatrix-my-plugins](https://github.com/vwillcox/artmatrix-my-plugins)
has more than twenty plugins: games that play themselves, clocks, weather and more.

## Going Back

The simplest way is Pimoroni's `-with-filesystem` file from their
[latest release](https://github.com/pimoroni/artmatrix/releases/latest), flashed the same way.
It puts everything back as it came, but it also replaces your Wi-Fi details, settings and
plugins.

Pimoroni's firmware-only file on its own isn't enough: it changes the firmware but leaves the
board's storage alone, so this firmware's `main.py` and pages stay and keep working. To go
back and keep your settings, flash Pimoroni's firmware-only file, then put their three files
back with mpremote, from a copy of
[their v1.0.0 `firmware` folder](https://github.com/pimoroni/artmatrix/tree/v1.0.0/firmware)
(or the copies this firmware kept in `/.custom-firmware/backup`):

```sh
uvx mpremote cp main.py :main.py
uvx mpremote cp html/settings.html :html/settings.html
uvx mpremote cp html/install.html :html/install.html
uvx mpremote rm -r :.custom-firmware
uvx mpremote reset
```

Removing `/.custom-firmware` matters if you come back to this firmware later: it notes which
release was installed, and the same release wouldn't install its files a second time.

The extra repositories setting stays in `/repositories.json`, but Pimoroni's firmware ignores
it. Plugins you installed from other repositories keep working.

If Pimoroni release a newer firmware, check this fork for a matching release before you
update.

## Making Your Own Repository

A repository is laid out exactly like Pimoroni's
[artmatrix-plugins](https://github.com/pimoroni/artmatrix-plugins): an `index.json` at the
top, then a folder per plugin.

```
index.json
my_plugin/
    package.json
    __init__.py
    thumbnail.png
    ...
```

`index.json` maps each plugin's folder name to its display name, with details for the install
page:

```json
{
  "plugins": {"my_plugin": "My Plugin"},
  "details": {
    "my_plugin": {
      "description": "What it shows, in a line",
      "author": "Your Name",
      "category": "Scenes",
      "hash": "1a2b3c4d5e6f"
    }
  }
}
```

Each plugin's `package.json` has the same details plus `version` and `requires_internet`, and
lists every file to download as `[destination, source]` pairs. The destination always starts
with `plugins/<folder>/`, and the source is relative to the plugin's folder:

```json
{
  "name": "My Plugin",
  "version": "1.0.0",
  "hash": "1a2b3c4d5e6f",
  "description": "What it shows, in a line",
  "author": "Your Name",
  "category": "Scenes",
  "requires_internet": false,
  "urls": [
    ["plugins/my_plugin/__init__.py", "__init__.py"],
    ["plugins/my_plugin/thumbnail.png", "thumbnail.png"]
  ]
}
```

- Folder names may only have letters, digits and underscores, up to 40 characters.
- `index.json` must be under 64 kB. Pimoroni's is about 10 kB for 45 plugins.
- The settings page offers **Update** when the `hash` in the index differs from the one in the
  installed `package.json`. Pimoroni's `ci/generate_packages.py` makes it: the first 12 hex
  digits of a SHA-1 over each shipped file's path, a zero byte, then the file's contents, in
  path order. Any value that changes when the files change will do.
- The install page loads `thumbnail.png` straight from the repository in the browser, so it
  should be 128×128 like Pimoroni's.
- Files must be served byte for byte: GitHub's raw files are fine.

See [Plugins](plugins.md) for writing the plugins themselves.

## CheerLights for Plugins

On this firmware only, `fetch.cheerlights` follows the [CheerLights](https://cheerlights.com)
colour over MQTT, so a plugin sees a change within a second or two without fetching anything
itself. Pimoroni's firmware doesn't have it, so look for it with
`getattr(fetch, "cheerlights", None)` after `import fetch`. (It isn't on `builtins`:
`getattr(builtins, ...)` can't see an attribute set there in this MicroPython.) Call `cheerlights.want()` on every frame that shows
the colour: the board stays subscribed only while a plugin has called it in the last 10
minutes, and only while it's online with the display on. Then read `hex` (`"#rrggbb"`,
lowercase), `name` (one of the 11 palette names, with warm white as `oldlace`) and `rgb`
(`(r, g, b)`), each `None` until the first colour arrives; `serial`, which goes up by one each
time the colour changes (0 before the first), so a plugin can redraw only then; `at`, the
`time.ticks_ms()` of the last colour message (0 before the first); and `live`, `True` while
subscribed with the link answering. The last colour is kept through a lost connection.
`GET /cheerlights.json` shows the service's state, for checking it.

## How the Lists Are Fetched

When the settings or install page opens and the lists are more than 5 minutes old, the board
downloads Pimoroni's `index.json`, then each extra repository's, one at a time. Each one is
cached on the board (`/index-cache.json`, and `/index-cache-<hash>.json` for each extra
repository), and the pages show what's cached straight away, then draw again when newer lists
arrive. If a repository can't be reached, its previous list is kept. Saving a different list of
repositories deletes the caches of the ones taken out.

## HTTP Endpoints

As well as the stock firmware's endpoints:

| Endpoint | |
|---|---|
| `POST /repositories` | Form field `value`: the repository addresses, one per line (an empty value removes them all). Answers with the list as it was saved, as JSON. They're kept in `/repositories.json`. |
| `GET /index.json` | As in the stock firmware, with the extra repositories' plugins added, plus `repositories` (their addresses) and `source` (for each of their plugins, its repository's position in that list). |
| `GET /display` | `{"on": true, "brightness": 100}` |
| `POST /display?on=1` | Switches the panel on (`on=0` for off). |
| `POST /display?brightness=40` | Sets the brightness, 1 to 100, and switches the panel on unless `on=0` comes with it. |
| `GET /sound` | `{"muted": false, "volume": 60}`: plugins' sounds through a Tiny FX on the Qw/ST port. |
| `POST /sound?mute=1` | Mutes them: the volume goes to 0 and the level it had is kept. `mute=0` puts that level back (Medium if it was Off). The mute is saved, so a restart stays quiet; choosing a level on the settings page ends it. Answers like `GET /sound`. |
| `GET /cheerlights.json` | The CheerLights service's state: whether a plugin wants it, whether it's connected and subscribed, and its colour. |

For example:

```sh
curl -X POST 'http://<name>.local/display?on=0'
curl -X POST 'http://<name>.local/sound?mute=1'
curl -X POST -d 'value=https://github.com/vwillcox/artmatrix-my-plugins' http://<name>.local/repositories
```
