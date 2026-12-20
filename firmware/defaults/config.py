# art matrix config file

# you may edit this file by hand but if you enter provisioning mode
# then the file will be automatically overwritten with new details

provisioned = False

# network access details
wifi_ssid = None
wifi_password = None
wifi_hostname = None
wifi_country = "GB"

# Time to display each plugin before changing
delay = 10

# Installed plugins, in the order they're listed and shown.
plugins = ["domain_warp", "flow", "resonance", "aurora"]

# The installed plugins that are switched off
disabled_plugins = []

# global brightness
brightness = 100

# show an icon in the corner of the plugins when internet access or the network connection is lost
network_status = True

# show the plugin's name in the bottom left corner for a few seconds when it comes on
plugin_label = False

# light the leds with the colours along the top of the display
ambient_leds = True

# how loud plugins play sounds through a Tiny FX on the Qw/ST port, 0 to 100
sound_volume = 60
sound_muted = False
sound_unmuted = 60

# the zone plugins show local time in, a key from timezones.ZONES
time_zone = "uk"
