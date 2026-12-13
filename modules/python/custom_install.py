# Puts this firmware's main.py and pages onto the filesystem, so the firmware-only
# .uf2 brings them along and keeps the board's settings, Wi-Fi details and plugins.
#
# The build packs copies of them into the ROMFS (ci/micropython.sh). boot.py calls
# install() before main.py runs. It works once for each build: a file is only
# written if it differs, the first file each one replaces is kept in BACKUP, and
# RECORD notes the build, so a main.py copied over by hand afterwards stays.

import os

import version

SOURCE = "/rom/custom"
# where the filesystem starts, for trying this out off the board
ROOT = ""
# (file in SOURCE, where it goes) with main.py last, so it's only swapped for
# the new one once the pages that go with it are in. In the ROMFS, main.py
# goes by another name, or the build would compile it.
FILES = (
    ("html/settings.html", "/html/settings.html"),
    ("html/install.html", "/html/install.html"),
    ("main.txt", "/main.py"),
)
STATE = "/.custom-firmware"
RECORD = f"{STATE}/installed"
BACKUP = f"{STATE}/backup"

CHUNK = 4096


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def make_dirs(path):
    # every folder above path
    current = ""
    for part in path.split("/")[1:-1]:
        current += "/" + part
        if not exists(current):
            os.mkdir(current)


def same(a, b):
    with open(a, "rb") as file_a, open(b, "rb") as file_b:
        while True:
            chunk = file_a.read(CHUNK)
            if chunk != file_b.read(CHUNK):
                return False
            if not chunk:
                return True


def copy(src, dest):
    # by way of a .new file, so a power cut leaves the old one whole
    make_dirs(dest)
    temp = dest + ".new"
    with open(src, "rb") as file_in, open(temp, "wb") as file_out:
        while True:
            chunk = file_in.read(CHUNK)
            if not chunk:
                break
            file_out.write(chunk)
    os.rename(temp, dest)


def build():
    return f"{version.BUILD} {version.DATE}"


def install():
    if not exists(f"{SOURCE}/main.txt"):
        return

    record = ROOT + RECORD
    this_build = build()
    try:
        with open(record) as file:
            if file.read() == this_build:
                return
    except OSError:
        pass

    for name, path in FILES:
        src = f"{SOURCE}/{name}"
        dest = ROOT + path
        if exists(dest):
            if same(src, dest):
                continue
            # the board's own copy, before this firmware first replaced it
            backup = ROOT + BACKUP + path
            if not exists(backup):
                copy(dest, backup)
        copy(src, dest)
        print("custom firmware: installed", dest)

    make_dirs(record)
    with open(record, "w") as file:
        file.write(this_build)
