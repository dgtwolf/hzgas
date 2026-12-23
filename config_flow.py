"""Config flow for 杭州燃气集团 — 选择公司 + 输入户号，可随时在选项里切换公司."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import HzGasApi, HzGasApiError
from .const import (
    COMPANIES,
    CONF_COMPANY,
    CONF_ORG_ID,
    CONF_SCAN_INTERVAL,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USER_NO,
    DEFAULT_COMPANY,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _company_options() -> dict[str, str]:
    """Map company keys to display names for the dropdown."""
    return {key: info["name"] for key, info in COMPANIES.items()}


class HzGasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for 杭州燃气集团."""

    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: Any) -> OptionsFlow:
        """Return the options flow handler."""
        return HzGasOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the company and account number, then validate via API."""
        errors: dict[str, str] = {}

        if user_input is not None:
            company = user_input.get(CONF_COMPANY, DEFAULT_COMPANY)
            if company not in COMPANIES:
                company = DEFAULT_COMPANY
            user_no = user_input[CONF_USER_NO].strip()
            # orgId 由所选公司自动带出，无需用户输入
            org_id = COMPANIES[company]["org_id"]
            session = async_get_clientsession(self.hass)
            api = HzGasApi(session, org_id, company)
            try:
                info = await api.async_user_base_info(user_no)
            except HzGasApiError as err:
                _LOGGER.warning("户号 %s 校验失败: %s", user_no, err)
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("户号校验出现未知错误")
                errors["base"] = "unknown"
            else:
                address = info.get("addrshortdes") or info.get("addrDes")
                if not address:
                    errors["base"] = "invalid_account"
                else:
                    await self.async_set_unique_id(f"{company}_{user_no}")
                    self._abort_if_unique_id_configured()
                    hours = int(
                        user_input.get(
                            CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
                        )
                    )
                    return self.async_create_entry(
                        title=f"{COMPANIES[company]['name']} {address}",
                        data={
                            CONF_USER_NO: user_no,
                            CONF_COMPANY: company,
                            CONF_ORG_ID: org_id,
                            CONF_SCAN_INTERVAL: hours * 3600,
                        },
                        options={},
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_COMPANY, default=DEFAULT_COMPANY
                        ): vol.In(_company_options()),
                        vol.Required(CONF_USER_NO): str,
                        vol.Optional(
                            CONF_SCAN_INTERVAL_HOURS,
                            default=DEFAULT_SCAN_INTERVAL_HOURS,
                        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=168)),
                    }
                ),
                {CONF_COMPANY: DEFAULT_COMPANY},
            ),
            errors=errors,
        )


class HzGasOptionsFlow(OptionsFlow):
    """Options flow — 切换公司 / 更新间隔（保存后自动重载）."""

    def __init__(self, config_entry: Any) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options form."""
        if user_input is not None:
            company = user_input[CONF_COMPANY]
            if company not in COMPANIES:
                company = DEFAULT_COMPANY
            hours = int(user_input[CONF_SCAN_INTERVAL_HOURS])
            return self.async_create_entry(
                title="",
                data={
                    CONF_SCAN_INTERVAL: hours * 3600,
                    CONF_COMPANY: company,
                    # 切换公司后同步刷新 orgId，避免沿用旧公司编号
                    CONF_ORG_ID: COMPANIES[company]["org_id"],
                },
            )

        current_company = self._entry.options.get(
            CONF_COMPANY, self._entry.data.get(CONF_COMPANY, DEFAULT_COMPANY)
        )
        if current_company not in COMPANIES:
            current_company = DEFAULT_COMPANY
        # 存储为秒，界面显示为小时
        current_scan_seconds = self._entry.options.get(
            CONF_SCAN_INTERVAL,
            self._entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        )
        current_hours = max(1, round(int(current_scan_seconds) / 3600))
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_COMPANY, default=current_company): vol.In(
                            _company_options()
                        ),
                        vol.Optional(
                            CONF_SCAN_INTERVAL_HOURS, default=current_hours
                        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=168)),
                    }
                ),
                {CONF_COMPANY: current_company},
            ),
        )
