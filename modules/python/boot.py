import cppmem

# Switch C++ memory allocations to use MicroPython's heap
cppmem.set_mode(cppmem.MICROPYTHON)

import artmatrix  # noqa F401

# This firmware's main.py and pages, onto the filesystem once for each build.
# Nothing here may stop the boot: the files already there still work.
try:
    import custom_install
    custom_install.install()
    del custom_install
except Exception as e:  # noqa: BLE001
    print("custom firmware: install failed:", e)

if file_exists("hardware_test.txt"):
    import hardware_test  # noqa F401

# Defer to user boot if it's present
if file_exists("/boot.py"):
    __import__("/boot.py")
