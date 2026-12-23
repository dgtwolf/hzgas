"""Async API client for 杭州燃气集团 (hzgas.cn).

集团下属各区域公司共用同一套后端（见 https://tl-service.hzgas.cn/web/group/），
仅子域名与 orgId 不同。三个接口均免登录，仅凭户号/表号查询：

- GET /OnlineService/transferSystem/userBaseInfo?userNo=<户号>&orgId=<组织号>
- GET /OnlineService/transferSystem/queryUserBill?userno=<户号>&state=<11|41|12>&limit=N
- GET /OnlineService/transferSystem/queryMeterDate?meterNo=<表号>&startTime=YYYY-MM-DD
      &endTime=YYYY-MM-DD&limit=N

三者均返回 {"status": "200", "message": "...", "data": ...}；queryMeterDate 额外带分页
元信息（total/pages/pageNum/pageSize），其中 limit 即每页条数，接口默认只返回 10 条，
所以按日期区间查询时必须显式把 limit 传够。日期只接受 YYYY-MM-DD，传其它格式接口会返回
status=500 "系统错误或者传入参数有误"，因此日期格式与区间顺序在本地先校验。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any, Iterable

import aiohttp

from .const import (
    API_PATH,
    BILL_LIMIT,
    COMPANIES,
    DAILY_DATE_FORMAT,
    DAILY_DAY_INVALID,
    DAILY_DAY_NO_READING,
    DAILY_DAY_OK,
    DAILY_DAY_ZERO,
    DAILY_STATUS_EMPTY,
    DAILY_STATUS_OK,
    DAILY_STATUS_PARTIAL,
    DEFAULT_COMPANY,
    DEFAULT_ORG_ID,
    MAX_DAILY_RANGE_DAYS,
    MAX_DAILY_ROWS,
    NON_DAILY_METER_TYPE,
    QUERY_METER_DATE_PATH,
)

_LOGGER = logging.getLogger(__name__)

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_MIN_DAILY_PAGE_SIZE = 10  # 接口默认页大小，低于它没有意义


class HzGasApiError(Exception):
    """Raised when the hzgas API request fails or returns an error status."""


def parse_daily_date(value: Any) -> date | None:
    """把每日用气的日期字段解析成 date，无法解析返回 None。

    接口的 useTime 形如 '2026-12-19' 或 '2026-12-19 00:00:00'，这里同时兼容
    datetime、date 以及 YYYY/MM/DD、YYYYMMDD 几种写法。
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    text = text.replace("T", " ").split(" ")[0]
    for fmt in (DAILY_DATE_FORMAT, "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _as_float(value: Any) -> float | None:
    """把接口里的数字（可能是字符串）转成 float，失败返回 None。"""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _daily_day_status(usage: float | None, reading: float | None) -> str:
    """单日记录状态：正常 / 零用量 / 缺读数 / 数据不可用。"""
    if usage is None:
        return DAILY_DAY_INVALID
    if reading is None:
        return DAILY_DAY_NO_READING
    if usage <= 0:
        return DAILY_DAY_ZERO
    return DAILY_DAY_OK


def normalize_daily_rows(
    rows: Iterable[dict[str, Any]], meter_no: str = ""
) -> list[dict[str, Any]]:
    """把 queryMeterDate 的返回行规整为按日期倒序的每日记录。

    只保留能解析出日期的行，同日重复数据以最后一条为准；每条记录含
    date/usage/reading/meterNo/status，可直接给传感器属性与服务返回。
    """
    by_date: dict[str, dict[str, Any]] = {}
    rows = [row for row in rows if isinstance(row, dict)]
    for row in rows:
        day = parse_daily_date(
            row.get("useTime") or row.get("useDate") or row.get("date")
        )
        if day is None:
            _LOGGER.debug("丢弃无法解析日期的每日用气记录: %s", row)
            continue
        usage = _as_float(row.get("usage"))
        reading = _as_float(row.get("reading"))
        record = {
            "date": day.isoformat(),
            "usage": usage,
            "reading": reading,
            "meterNo": str(row.get("meterNo") or meter_no or ""),
            "status": _daily_day_status(usage, reading),
        }
        by_date[record["date"]] = record
    if rows and not by_date:
        # 接口有返回但字段对不上，留一条样本便于排查接口变更
        _LOGGER.warning(
            "每日用气返回 %s 条但没有可解析的日期字段，样本: %s", len(rows), rows[0]
        )
    return [by_date[key] for key in sorted(by_date, reverse=True)]


def daily_usage_summary(
    records: list[dict[str, Any]],
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict[str, Any]:
    """汇总每日用气：合计、日均、峰值、缺失日期与整体状态。

    传入日期区间时会算出区间内没有记录的日期（当日读数通常次日才出，缺失最后
    一天属正常现象），据此把整体状态标为 ok/partial/empty。
    """
    usages = [
        (record.get("date"), float(record["usage"]))
        for record in records
        if isinstance(record.get("usage"), (int, float))
    ]
    total = round(sum(usage for _, usage in usages), 3)
    average = round(total / len(usages), 3) if usages else None
    peak_date, peak_usage = (
        max(usages, key=lambda item: item[1]) if usages else (None, None)
    )

    missing_dates: list[str] = []
    if start_date is not None and end_date is not None and start_date <= end_date:
        present = {record.get("date") for record in records if record.get("date")}
        missing_dates = [
            (start_date + timedelta(days=offset)).isoformat()
            for offset in range((end_date - start_date).days + 1)
            if (start_date + timedelta(days=offset)).isoformat() not in present
        ]

    if not records:
        status = DAILY_STATUS_EMPTY
    elif missing_dates:
        status = DAILY_STATUS_PARTIAL
    else:
        status = DAILY_STATUS_OK

    return {
        "status": status,
        "count": len(records),
        "totalUsage": total,
        "averageUsage": average,
        "maxUsage": peak_usage,
        "maxUsageDate": peak_date,
        "missingDates": missing_dates,
    }


def resolve_daily_meter_no(base_info: dict[str, Any] | None) -> str:
    """从用户信息中挑出可查询每日用气的表号。

    智能表（meterType != "11"）才有每日读数，所以优先选它；没有智能表时退回第
    一块带表号的表，交由接口返回空数据，由调用方按「无数据」处理。
    """
    meters = (base_info or {}).get("meterAbout")
    if not isinstance(meters, list):
        return ""

    candidates: list[tuple[str, str]] = []
    for meter in meters:
        if not isinstance(meter, dict):
            continue
        meter_no = str(meter.get("meterNo") or "").strip()
        if meter_no:
            candidates.append((meter_no, str(meter.get("meterType") or "")))

    for meter_no, meter_type in candidates:
        if meter_type and meter_type != NON_DAILY_METER_TYPE:
            return meter_no
    if candidates:
        _LOGGER.debug("未找到智能表，按第一块表查询每日用气: %s", candidates[0][0])
        return candidates[0][0]
    return ""


class HzGasApi:
    """Minimal async wrapper around the hzgas transferSystem endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        org_id: str = DEFAULT_ORG_ID,
        company: str = DEFAULT_COMPANY,
    ) -> None:
        """Init with a shared aiohttp session, company and org id."""
        self._session = session
        self._company = company if company in COMPANIES else DEFAULT_COMPANY
        info = COMPANIES[self._company]
        self._base_url = f"{info['base_url']}{API_PATH}"
        self._org_id = org_id or info["org_id"]

    async def _get_payload(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        """GET helper returning the whole payload (status/message/data/分页字段)."""
        url = f"{self._base_url}{path}"
        try:
            async with self._session.get(
                url, params=params, timeout=_TIMEOUT
            ) as resp:
                if resp.status != 200:
                    raise HzGasApiError(f"HTTP {resp.status} from {path}")
                payload = await resp.json(content_type=None)
        except (TimeoutError, asyncio.TimeoutError) as err:
            raise HzGasApiError(f"请求超时: {path}") from err
        except aiohttp.ClientError as err:
            raise HzGasApiError(f"网络错误: {err}") from err
        except ValueError as err:
            # 网关返回 HTML/空包时 resp.json() 会抛 JSONDecodeError
            raise HzGasApiError(f"接口返回无法解析的响应: {path}") from err

        if not isinstance(payload, dict):
            raise HzGasApiError(f"接口返回非 JSON 对象: {path}")
        status = str(payload.get("status", ""))
        if status != "200":
            raise HzGasApiError(
                f"接口返回错误 status={status} message={payload.get('message')}"
            )
        return payload

    async def _get(self, path: str, params: dict[str, Any]) -> Any:
        """GET helper returning the payload's data field."""
        payload = await self._get_payload(path, params)
        return payload.get("data")

    async def async_user_base_info(self, user_no: str) -> dict[str, Any]:
        """Fetch user base info (address, meters, balance, tier surplus)."""
        data = await self._get(
            "/userBaseInfo", {"userNo": user_no, "orgId": self._org_id}
        )
        if not isinstance(data, dict):
            raise HzGasApiError("userBaseInfo 返回数据格式异常")
        return data

    async def async_query_bills(
        self, user_no: str, state: str, limit: int = BILL_LIMIT
    ) -> list[dict[str, Any]]:
        """Fetch bills for one state. state: 11/41 unpaid-ish, 12 paid."""
        data = await self._get(
            "/queryUserBill", {"userno": user_no, "state": state, "limit": limit}
        )
        if data is None:
            return []
        if not isinstance(data, list):
            raise HzGasApiError(f"queryUserBill(state={state}) 返回数据格式异常")
        return [bill for bill in data if isinstance(bill, dict)]

    async def async_query_meter_date(
        self,
        meter_no: str,
        start_date: date,
        end_date: date,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch daily meter rows for a meter and an inclusive date range.

        接口按 meterNo + startTime/endTime 查询，日期必须是 YYYY-MM-DD；limit 是
        每页条数（默认 10），这里按区间天数自动放宽，避免结果被服务端截断。
        """
        meter = str(meter_no or "").strip()
        if not meter:
            raise HzGasApiError("缺少表号（meterNo），无法查询每日用气")
        if start_date > end_date:
            raise HzGasApiError(
                f"开始日期 {start_date.isoformat()} 晚于结束日期 {end_date.isoformat()}"
            )
        days = (end_date - start_date).days + 1
        if days > MAX_DAILY_RANGE_DAYS:
            raise HzGasApiError(
                f"查询区间 {days} 天超过上限 {MAX_DAILY_RANGE_DAYS} 天，请拆分查询"
            )
        page_size = limit or min(max(days, _MIN_DAILY_PAGE_SIZE), MAX_DAILY_ROWS)
        page_size = max(1, min(int(page_size), MAX_DAILY_ROWS))

        payload = await self._get_payload(
            QUERY_METER_DATE_PATH,
            {
                "meterNo": meter,
                "startTime": start_date.strftime(DAILY_DATE_FORMAT),
                "endTime": end_date.strftime(DAILY_DATE_FORMAT),
                "limit": page_size,
            },
        )

        data = payload.get("data")
        if data is None:
            return []
        if not isinstance(data, list):
            raise HzGasApiError(
                f"queryMeterDate({start_date}~{end_date}) 返回数据格式异常"
            )

        total = payload.get("total")
        if isinstance(total, (int, float)) and total > len(data):
            _LOGGER.warning(
                "每日用气返回 %s 条，接口 total=%s，可能被分页截断，请缩短查询区间",
                len(data),
                total,
            )
        return [row for row in data if isinstance(row, dict)]
