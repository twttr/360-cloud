from datetime import timedelta

DOMAIN = "s360_local"
DEFAULT_NAME = "360 S7"
UPDATE_INTERVAL = timedelta(seconds=30)
FAN_SPEEDS = ["quiet", "auto", "strong", "max"]
CONSUMABLE_LIFETIMES = {
    "mainBrush": ("Main brush", 300, "mdi:brush"),
    "sideBrush": ("Side brush", 200, "mdi:brush"),
    "filter": ("Filter", 150, "mdi:air-filter"),
}
