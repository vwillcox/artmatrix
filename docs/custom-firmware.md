# Custom Firmware: Extra Plugin Repositories

This fork's firmware is Pimoroni's Art Matrix v1.0.0 with a few changes, chiefly a way to
install plugins from repositories other than Pimoroni's. Pimoroni didn't make it and doesn't
support it: report problems on this fork, not to Pimoroni.

- [What's Different](#whats-different)
- [Installing](#installing)
- [Adding a Repository](#adding-a-repository)
- [Going Back](#going-back)
- [Making Your Own Repository](#making-your-own-repository)
- [How the Lists Are Fetched](#how-the-lists-are-fetched)
- [HTTP Endpoints](#http-endpoints)

## What's Different

- **Extra plugin repositories.** Up to four more places to install plugins from, set under
  **Advanced settings > Plugin Repositories** on the settings page. Their plugins appear under
  "Discover more plugins" next to Pimoroni's, marked with the repository they come from. They
  install and update the same way. If a repository can't be reached, only its plugins drop out
  of the list.
- **Display on and off for home automation.** `/display` switches the panel and sets its
  brightness (see [HTTP Endpoints](#http-endpoints)).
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

There's no reflashing. Only three files on the board's own storage change: `main.py`,
`html/settings.html` and `html/install.html`. Your plugins, settings and Wi-Fi details stay as
they are.

1. Check that your Art Matrix runs Pimoroni's **v1.0.0** firmware: it shows under **Firmware**
   near the bottom of the settings page. If it shows something else, see
   [Updating/Reflashing Firmware](../README.md#updatingreflashing-firmware) in the README.
2. Download the zip from this fork's
   [latest release](https://github.com/vwillcox/artmatrix/releases/latest) and unzip it, or
   clone this repository and use the files in `firmware/`.
3. Connect your Art Matrix to your computer with a USB-C cable.
4. Copy the three files with [mpremote](https://docs.micropython.org/en/latest/reference/mpremote.html).
   `uvx mpremote` runs it without installing it, if you have [uv](https://docs.astral.sh/uv/).
   `pip install mpremote` works too, then type `mpremote` instead of `uvx mpremote`. Run these
   from the folder holding `main.py`:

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

   [Thonny](https://thonny.org/) works too. Press its Stop button to interrupt the board,
   open **View > Files**, upload the three files to the same places on the board, then press
   the board's RESET button.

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

Copy your backups back the same way, or Pimoroni's own copies from
[the v1.0.0 tag](https://github.com/pimoroni/artmatrix/tree/v1.0.0/firmware), then reset. The
extra repositories setting stays in `/repositories.json` but the stock firmware ignores it, and
plugins you installed from other repositories keep working.

Flashing Pimoroni's `-with-filesystem` firmware also puts the stock files back, but it resets
everything else too. Their firmware-only file leaves these three files alone. If Pimoroni
release a newer firmware, check this fork for a matching release before you update.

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

For example:

```sh
curl -X POST 'http://<name>.local/display?on=0'
curl -X POST -d 'value=https://github.com/vwillcox/artmatrix-my-plugins' http://<name>.local/repositories
```
