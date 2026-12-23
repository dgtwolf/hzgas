"""杭州燃气集团 integration — 按所选公司域名采集表读数与账单数据."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    HzGasApi,
    HzGasApiError,
    normalize_daily_rows,
    resolve_daily_meter_no,
)
from .const import (
    COMPANIES,
    CONF_ORG_ID,
    CONF_SCAN_INTERVAL,
    CONF_USER_NO,
    DAILY_USAGE_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    PAID_BILL_STATE,
    UNPAID_BILL_STATES,
    company_from_entry,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]

type HzGasConfigEntry = ConfigEntry


async def async_setup_entry(hass: HomeAssistant, entry: HzGasConfigEntry) -> bool:
    """Set up 杭州燃气集团 from a config entry."""
    session = async_get_clientsession(hass)
    company = company_from_entry(entry)
    org_id = (
        entry.options.get(CONF_ORG_ID, entry.data.get(CONF_ORG_ID))
        or COMPANIES[company]["org_id"]
    )
    api = HzGasApi(session, org_id, company)

    user_no = entry.data[CONF_USER_NO]
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL,
        entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )

    async def _update() -> dict:
        """Fetch base info + bills + daily usage; keep last data on partial errors."""
        try:
            base_info = await api.async_user_base_info(user_no)
        except HzGasApiError as err:
            raise UpdateFailed(f"用户信息请求失败: {err}") from err
        except Exception as err:
            _LOGGER.exception("用户信息请求出现未知错误")
            raise UpdateFailed(f"用户信息请求失败: {err}") from err

        result: dict = {"baseInfo": base_info}

        # Bill failures must not wipe previously fetched bill data.
        previous = coordinator.data if isinstance(coordinator.data, dict) else {}
        for key, states in (
            ("paidBills", (PAID_BILL_STATE,)),
            ("unpaidBills", UNPAID_BILL_STATES),
        ):
            try:
                bills: list[dict] = []
                for state in states:
                    bills.extend(await api.async_query_bills(user_no, state))
            except Exception as err:
                _LOGGER.warning("账单获取失败(%s)，保留上次账单数据: %s", key, err)
                if key in previous:
                    result[key] = previous[key]
            else:
                result[key] = bills

        # Daily usage for the recent window; failures keep the previous window.
        meter_no = resolve_daily_meter_no(base_info)
        previous_daily = previous.get("dailyUsage")
        result["meterNo"] = meter_no
        if not meter_no:
            _LOGGER.warning("用户信息中没有可用表号，跳过每日用气采集")
            result["dailyUsage"] = previous_daily if isinstance(previous_daily, list) else []
        else:
            today = dt_util.now().date()
            start = today - timedelta(days=DAILY_USAGE_DAYS - 1)
            try:
                rows = await api.async_query_meter_date(meter_no, start, today)
            except Exception as err:
                _LOGGER.warning(
                    "每日用气获取失败(%s~%s)，保留上次数据: %s", start, today, err
                )
                result["dailyUsage"] = (
                    previous_daily if isinstance(previous_daily, list) else []
                )
            else:
                result["dailyUsage"] = normalize_daily_rows(rows, meter_no)

        return result

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=f"hzgas_{company}_{user_no}",
        update_method=_update,
        update_interval=timedelta(seconds=scan_interval),
    )

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _async_options_updated(
        _hass: HomeAssistant, _entry: HzGasConfigEntry
    ) -> None:
        await _hass.config_entries.async_reload(_entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: HzGasConfigEntry) -> bool:
    """Unload a config entry."""
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
