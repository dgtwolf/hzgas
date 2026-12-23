"""Constants for the 杭州燃气集团 (Hangzhou Gas Group) integration."""

DOMAIN = "hzgas"

CONF_USER_NO = "user_no"
CONF_ORG_ID = "org_id"
CONF_COMPANY = "company"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_SCAN_INTERVAL_HOURS = "scan_interval_hours"

DEFAULT_SCAN_INTERVAL_HOURS = 24  # hours
DEFAULT_SCAN_INTERVAL = DEFAULT_SCAN_INTERVAL_HOURS * 3600  # seconds

# 杭州市燃气集团下属 6 家区域公司（见 https://tl-service.hzgas.cn/web/group/）
# 共用同一套后端接口，仅子域名与 orgId 不同；公司名与官网入口页一致。
COMPANIES = {
    "ht": {
        "name": "杭天",
        "base_url": "https://ht-service.hzgas.cn",
        "org_id": "9901",
    },
    "qj": {
        "name": "钱江",
        "base_url": "https://qj-service.hzgas.cn",
        "org_id": "9902",
    },
    "ca": {
        "name": "淳安",
        "base_url": "https://ca-service.hzgas.cn",
        "org_id": "9905",
    },
    "hl": {
        "name": "临安",
        "base_url": "https://hl.hzgas.cn",
        "org_id": "9906",
    },
    "tl": {
        "name": "桐庐",
        "base_url": "https://tl-service.hzgas.cn",
        "org_id": "9904",
    },
    "xg": {
        "name": "星港",
        "base_url": "https://xg-service.hzgas.cn",
        "org_id": "9903",
    },
}
DEFAULT_COMPANY = "ht"
API_PATH = "/OnlineService/transferSystem"

# 每日用气（queryMeterDate）：按表号 + 日期区间查询，limit 为每页条数（接口默认只有 10 条）
QUERY_METER_DATE_PATH = "/queryMeterDate"
DAILY_DATE_FORMAT = "%Y-%m-%d"
DAILY_USAGE_DAYS = 30  # 常规轮询保留/展示的天数
MAX_DAILY_RANGE_DAYS = 366  # 单次查询区间上限，超过请拆分
MAX_DAILY_ROWS = 400  # 单页条数上限，避免一次拉过多数据
# 非智能表（meterType=11）没有每日读数，查询时优先跳过
NON_DAILY_METER_TYPE = "11"

# 每日用气整体状态
DAILY_STATUS_OK = "ok"
DAILY_STATUS_PARTIAL = "partial"
DAILY_STATUS_EMPTY = "empty"
# 单日记录状态
DAILY_DAY_OK = "ok"
DAILY_DAY_ZERO = "zero_usage"
DAILY_DAY_NO_READING = "no_reading"
DAILY_DAY_INVALID = "invalid"

SERVICE_QUERY_DAILY_USAGE = "query_daily_usage"
ATTR_DATE = "date"
ATTR_START_DATE = "start_date"
ATTR_END_DATE = "end_date"

# 兼容旧引用
BASE_URL = f"{COMPANIES[DEFAULT_COMPANY]['base_url']}{API_PATH}"
DEFAULT_ORG_ID = COMPANIES[DEFAULT_COMPANY]["org_id"]

# queryUserBill states: 11/41 = unpaid/pending, 12 = paid
PAID_BILL_STATE = "12"
UNPAID_BILL_STATES = ("11", "41")
BILL_LIMIT = 100
MAX_HISTORY_BILLS = 24


def company_from_entry(entry):
    """Resolve company key from a config entry (options override data)."""
    company = entry.options.get(
        CONF_COMPANY, entry.data.get(CONF_COMPANY, DEFAULT_COMPANY)
    )
    return company if company in COMPANIES else DEFAULT_COMPANY
