"""Sensor platform for 杭州燃气集团 — meter reading, bills, balance, price, daily usage."""

from __future__ import annotations

import logging
from datetime import date as date_type
from typing import Any

import voluptuous as vol

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .api import (
    HzGasApi,
    HzGasApiError,
    daily_usage_summary,
    normalize_daily_rows,
    resolve_daily_meter_no,
)
from .const import (
    ATTR_DATE,
    ATTR_END_DATE,
    ATTR_START_DATE,
    COMPANIES,
    CONF_USER_NO,
    DOMAIN,
    MAX_DAILY_RANGE_DAYS,
    MAX_HISTORY_BILLS,
    SERVICE_QUERY_DAILY_USAGE,
    company_from_entry,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    entry_data: dict[str, Any] = hass.data[DOMAIN][entry.entry_id]
    coordinator: DataUpdateCoordinator = entry_data["coordinator"]
    api: HzGasApi = entry_data["api"]
    user_no = entry.data[CONF_USER_NO]
    company_name = COMPANIES[company_from_entry(entry)]["name"]

    _async_register_daily_service()

    async_add_entities(
        [
            HzGasMeterSensor(coordinator, user_no, company_name),
            HzGasLatestBillUsageSensor(coordinator, user_no, company_name),
            HzGasLatestBillAmountSensor(coordinator, user_no, company_name),
            HzGasUnpaidAmountSensor(coordinator, user_no, company_name),
            HzGasBalanceSensor(coordinator, user_no, company_name),
            HzGasPriceSensor(coordinator, user_no, company_name),
            HzGasDailyUsageSensor(coordinator, api, user_no, company_name),
        ],
        True,
    )


def _async_register_daily_service() -> None:
    """注册每日用气查询服务。

    HA 的实体服务按 domain 共享：同名服务已注册时 register 会直接返回，
    因此多个集成实例只会有一次注册。
    """
    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_QUERY_DAILY_USAGE,
        {
            vol.Optional(ATTR_DATE): cv.date,
            vol.Optional(ATTR_START_DATE): cv.date,
            vol.Optional(ATTR_END_DATE): cv.date,
        },
        "async_query_daily_usage",
        supports_response=SupportsResponse.ONLY,
    )


def _base_info(coordinator: DataUpdateCoordinator) -> dict[str, Any]:
    data = coordinator.data or {}
    info = data.get("baseInfo")
    return info if isinstance(info, dict) else {}


def _paid_bills(coordinator: DataUpdateCoordinator) -> list[dict[str, Any]]:
    """Paid bills of the active meter only.

    An account can have a replaced meter (meterStopAbout) whose historical
    bills still show up in queryUserBill. The portal filters bills by the
    selected meterNo; we do the same so readings never jump across meters.
    """
    data = coordinator.data or {}
    bills = data.get("paidBills")
    if not isinstance(bills, list):
        return []
    meter_no = _meter_about(coordinator).get("meterNo")
    if not meter_no:
        return bills
    return [b for b in bills if b.get("meterNo") == meter_no]


def _unpaid_bills(coordinator: DataUpdateCoordinator) -> list[dict[str, Any]]:
    """Unpaid bills of the active meter only (same reasoning as paid)."""
    data = coordinator.data or {}
    bills = data.get("unpaidBills")
    if not isinstance(bills, list):
        return []
    meter_no = _meter_about(coordinator).get("meterNo")
    if not meter_no:
        return bills
    return [b for b in bills if b.get("meterNo") == meter_no]


def _latest_bill(coordinator: DataUpdateCoordinator) -> dict[str, Any] | None:
    """Newest paid bill, ordered by readPeriod (e.g. '20261000')."""
    bills = _paid_bills(coordinator)
    if not bills:
        return None
    return max(bills, key=lambda b: str(b.get("readPeriod") or ""))


def _meter_about(coordinator: DataUpdateCoordinator) -> dict[str, Any]:
    meters = _base_info(coordinator).get("meterAbout")
    if isinstance(meters, list) and meters and isinstance(meters[0], dict):
        return meters[0]
    return {}


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _history_bills(coordinator: DataUpdateCoordinator) -> list[dict[str, Any]]:
    """Paid bills newest-first, trimmed for chart consumption."""
    bills = sorted(
        _paid_bills(coordinator),
        key=lambda b: str(b.get("readPeriod") or ""),
        reverse=True,
    )[:MAX_HISTORY_BILLS]
    return [
        {
            "readPeriod": bill.get("readPeriod"),
            "realReadDate": bill.get("realReadDate"),
            "lastMeterReading": bill.get("lastMeterReading"),
            "thisMeterReading": bill.get("thisMeterReading"),
            "billingQty": bill.get("billingQty"),
            "payableAmt": bill.get("payableAmt"),
            "payTime": bill.get("payTime"),
            "appName": bill.get("appName"),
        }
        for bill in bills
    ]


class HzGasBaseSensor(CoordinatorEntity, SensorEntity):
    """Base class sharing device info."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator)
        self._user_no = user_no
        self._company_name = company_name

    @property
    def device_info(self) -> dict[str, Any]:
        info = _base_info(self.coordinator)
        address = info.get("addrshortdes") or self._user_no
        return {
            "identifiers": {(DOMAIN, self._user_no)},
            "name": f"{self._company_name} {address}",
            "manufacturer": info.get("deptName") or self._company_name,
            "model": "燃气表",
        }


class HzGasMeterSensor(HzGasBaseSensor):
    """Cumulative gas meter reading in m³."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:meter-gas"
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_gas_meter_reading"
        self._attr_translation_key = "gas_meter_reading"

    @property
    def native_value(self) -> float | None:
        bill = _latest_bill(self.coordinator)
        if bill is not None:
            value = _to_float(bill.get("thisMeterReading"))
            if value is not None:
                return value
        return _to_float(_meter_about(self.coordinator).get("lastMeterReading"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = _base_info(self.coordinator)
        meter = _meter_about(self.coordinator)
        bill = _latest_bill(self.coordinator) or {}
        attrs: dict[str, Any] = {
            "historyBills": _history_bills(self.coordinator),
            "company": info.get("deptName") or self._company_name,
        }
        for key, source in (
            ("meterNo", meter.get("meterNo")),
            ("lastReadDate", meter.get("lastReadDate")),
            ("jieSuanRi", meter.get("jieSuanRi")),
            ("address", info.get("addrshortdes") or info.get("addrDes")),
            ("stationName", info.get("stationName")),
        ):
            if source is not None:
                attrs[key] = source
        if bill.get("realReadDate") is not None:
            attrs["lastBillReadDate"] = bill["realReadDate"]
        if bill.get("readPeriod") is not None:
            attrs["lastBillPeriod"] = bill["readPeriod"]
        return attrs


class HzGasLatestBillUsageSensor(HzGasBaseSensor):
    """Gas usage of the latest billing period in m³."""

    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:fire"
    _attr_suggested_display_precision = 0

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_latest_bill_usage"
        self._attr_translation_key = "latest_bill_usage"

    @property
    def native_value(self) -> float | None:
        bill = _latest_bill(self.coordinator)
        if bill is None:
            return None
        return _to_float(bill.get("billingQty"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_bill(self.coordinator)
        if bill is None:
            return {}
        return {
            "readPeriod": bill.get("readPeriod"),
            "realReadDate": bill.get("realReadDate"),
            "lastMeterReading": bill.get("lastMeterReading"),
            "thisMeterReading": bill.get("thisMeterReading"),
        }


class HzGasLatestBillAmountSensor(HzGasBaseSensor):
    """Amount of the latest bill in CNY."""

    _attr_native_unit_of_measurement = "元"
    _attr_icon = "mdi:cash"
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_latest_bill_amount"
        self._attr_translation_key = "latest_bill_amount"

    @property
    def native_value(self) -> float | None:
        bill = _latest_bill(self.coordinator)
        if bill is None:
            return None
        return _to_float(bill.get("payableAmt"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_bill(self.coordinator)
        if bill is None:
            return {}
        return {
            "readPeriod": bill.get("readPeriod"),
            "payTime": bill.get("payTime"),
            "appName": bill.get("appName"),
            "payableLateFee": bill.get("payableLateFee"),
        }


class HzGasUnpaidAmountSensor(HzGasBaseSensor):
    """Total unpaid amount (states 11/41) in CNY."""

    _attr_native_unit_of_measurement = "元"
    _attr_icon = "mdi:cash-clock"
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_unpaid_amount"
        self._attr_translation_key = "unpaid_amount"

    @property
    def native_value(self) -> float:
        total = 0.0
        for bill in _unpaid_bills(self.coordinator):
            total += _to_float(bill.get("payableAmt")) or 0.0
            total += _to_float(bill.get("payableLateFee")) or 0.0
        return round(total, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bills = _unpaid_bills(self.coordinator)
        return {
            "unpaidCount": len(bills),
            "unpaidBills": [
                {
                    "readPeriod": bill.get("readPeriod"),
                    "billingQty": bill.get("billingQty"),
                    "payableAmt": bill.get("payableAmt"),
                    "payableLateFee": bill.get("payableLateFee"),
                }
                for bill in bills
            ],
        }


class HzGasBalanceSensor(HzGasBaseSensor):
    """Account balance in CNY."""

    _attr_native_unit_of_measurement = "元"
    _attr_icon = "mdi:wallet-outline"
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_balance"
        self._attr_translation_key = "balance"

    @property
    def native_value(self) -> float | None:
        return _to_float(_base_info(self.coordinator).get("balance"))


class HzGasPriceSensor(HzGasBaseSensor):
    """Current tier gas price in CNY per m³."""

    _attr_native_unit_of_measurement = "元/m³"
    _attr_icon = "mdi:currency-cny"
    _attr_suggested_display_precision = 2

    def __init__(
        self, coordinator: DataUpdateCoordinator, user_no: str, company_name: str
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._attr_unique_id = f"hzgas_{user_no}_current_price"
        self._attr_translation_key = "current_gas_price"

    def _current_tier(self) -> int:
        """Current tier (1-3) from the meter surplus string 't1|t2|t3'.

        Mirrors the portal logic: tier 1 while its remaining quota is
        positive, then tier 2, otherwise tier 3.
        """
        surplus = str(_meter_about(self.coordinator).get("surplus") or "")
        parts = surplus.split("|")
        for idx, part in enumerate(parts[:2]):
            if (_to_float(part) or 0) > 0:
                return idx + 1
        return 3

    @property
    def native_value(self) -> float | None:
        bill = _latest_bill(self.coordinator)
        if bill is None:
            return None
        return _to_float(bill.get(f"unitPrice{self._current_tier()}"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        bill = _latest_bill(self.coordinator) or {}
        surplus = str(_meter_about(self.coordinator).get("surplus") or "")
        return {
            "currentTier": self._current_tier(),
            "tierSurplus": surplus,
            "unitPrice1": bill.get("unitPrice1"),
            "unitPrice2": bill.get("unitPrice2"),
            "unitPrice3": bill.get("unitPrice3"),
        }


def _daily_records(coordinator: DataUpdateCoordinator) -> list[dict[str, Any]]:
    """Daily usage records collected by the coordinator (newest first)."""
    data = coordinator.data or {}
    records = data.get("dailyUsage")
    if not isinstance(records, list):
        return []
    return [record for record in records if isinstance(record, dict)]


def _latest_daily(coordinator: DataUpdateCoordinator) -> dict[str, Any] | None:
    """Newest daily usage record."""
    records = _daily_records(coordinator)
    if not records:
        return None
    return max(records, key=lambda record: str(record.get("date") or ""))


class HzGasDailyUsageSensor(HzGasBaseSensor):
    """最近一日用气量（m³），并可按日期或日期区间查询每日用气明细。

    每日用量是区间量而不是累计读数，所以不设 device_class=gas（HA 的 gas
    device_class 只接受 total/total_increasing），只保留 measurement 统计。
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:gas-burner"
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        api: HzGasApi,
        user_no: str,
        company_name: str,
    ) -> None:
        super().__init__(coordinator, user_no, company_name)
        self._api = api
        self._attr_unique_id = f"hzgas_{user_no}_daily_usage"
        self._attr_translation_key = "daily_usage"

    @property
    def native_value(self) -> float | None:
        record = _latest_daily(self.coordinator)
        if record is None:
            return None
        return _to_float(record.get("usage"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        records = _daily_records(self.coordinator)
        latest = _latest_daily(self.coordinator) or {}
        data = self.coordinator.data or {}
        summary = daily_usage_summary(records)
        attrs: dict[str, Any] = {
            "dailyUsage": records,
            "daysWithData": summary["count"],
            "totalUsage": summary["totalUsage"],
            "averageUsage": summary["averageUsage"],
            "maxUsage": summary["maxUsage"],
            "maxUsageDate": summary["maxUsageDate"],
        }
        for key, source in (
            ("date", latest.get("date")),
            ("reading", latest.get("reading")),
            ("status", latest.get("status")),
            ("meterNo", data.get("meterNo") or latest.get("meterNo")),
        ):
            if source not in (None, ""):
                attrs[key] = source
        return attrs

    async def async_query_daily_usage(
        self,
        date: date_type | None = None,
        start_date: date_type | None = None,
        end_date: date_type | None = None,
    ) -> dict[str, Any]:
        """按指定日期或日期区间查询每日用气，返回查询区间与逐日明细。

        - date：查询单日；
        - start_date / end_date：查询区间（可只给一端，另一端自动补齐）；
        - 结果含逐日 date/usage/reading/status，以及合计、日均、峰值与缺失日期。
        """
        if date is not None and (start_date is not None or end_date is not None):
            raise ServiceValidationError(
                "date 与 start_date/end_date 不能同时指定，单日查询请只用 date"
            )
        if date is not None:
            start = end = date
        else:
            start = start_date or end_date
            end = end_date or start_date
            if start is None or end is None:
                raise ServiceValidationError(
                    "请指定 date，或至少指定 start_date/end_date 之一"
                )
        if not isinstance(start, date_type) or not isinstance(end, date_type):
            raise ServiceValidationError("日期参数格式应为 YYYY-MM-DD")

        if start > end:
            raise ServiceValidationError(
                f"start_date({start.isoformat()}) 不能晚于 end_date({end.isoformat()})"
            )
        days = (end - start).days + 1
        if days > MAX_DAILY_RANGE_DAYS:
            raise ServiceValidationError(
                f"查询区间 {days} 天超过上限 {MAX_DAILY_RANGE_DAYS} 天，请拆分查询"
            )

        base_info = _base_info(self.coordinator)
        meter_no = resolve_daily_meter_no(base_info)
        if not meter_no:
            raise HomeAssistantError("未找到可用表号，无法查询每日用气")

        try:
            rows = await self._api.async_query_meter_date(meter_no, start, end)
        except HzGasApiError as err:
            raise HomeAssistantError(f"每日用气查询失败: {err}") from err

        records = normalize_daily_rows(rows, meter_no)
        summary = daily_usage_summary(records, start, end)
        return {
            "userNo": self._user_no,
            "company": self._company_name,
            "meterNo": meter_no,
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "days": days,
            "rawCount": len(rows),
            **summary,
            "dailyUsage": records,
        }

