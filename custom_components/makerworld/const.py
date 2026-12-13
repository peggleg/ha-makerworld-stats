"""Constants for the MakerWorld Stats integration."""

DOMAIN = "makerworld"

CONF_TOKEN = "token"
CONF_HANDLE = "handle"
CONF_MONITOR_ALL_MODELS = "monitor_all_models"
CONF_WATCHED_MODELS = "watched_models"
CONF_CUSTOM_MODEL_IDS = "custom_model_ids"
CONF_GIFT_CARD_TARGET = "gift_card_target"
CONF_GIFT_CARD_VALUE = "gift_card_value"
CONF_CURRENCY = "currency"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_MONITOR_ALL_MODELS = False

DEFAULT_GIFT_CARD_TARGET = 535  # 535 pts = £35 UK (490 = $40 US, 524 = €40 EU)
DEFAULT_GIFT_CARD_VALUE = 35
DEFAULT_CURRENCY = "£ - UK"
DEFAULT_SCAN_INTERVAL = 30  # minutes
MAX_CONCURRENT_MODEL_FETCHES = 5
RETRY_AFTER_DEFAULT_SECONDS = 2.0
RETRY_AFTER_MAX_SECONDS = 10.0

CURRENCY_OPTIONS = [
    "£ - UK",
    "$ - USA",
    "€ - EU",
    "CA$ - CA",
    "AU$ - AU",
    "₩ - KR",
    "¥ - JP",
    "MX$ - MX",
    "¥ - CN",
    "$ - ASIA",
]

API_BASE_URL = "https://api.bambulab.com/v1/design-user-service/my/profile"
DESIGN_API_URL = "https://api.bambulab.com/v1/design-service/design/{design_id}"
UPLOAD_PAGE_URL = "https://makerworld.com/en/@{handle}/upload"
MODEL_OVERVIEW_URL = "https://makerworld.com/en/my/data-overview/model"
PUBLISHED_DESIGNS_URL = (
    "https://api.bambulab.com/v1/design-service/publisheddesigns/"
    "{uid}?offset={offset}&limit={limit}&type=ALL"
)