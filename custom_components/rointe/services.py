"""Services for Rointe integration."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import voluptuous as vol

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)

from .const import DOMAIN
from .coordinator import RointeDataUpdateCoordinator
from .rointesdk.device import RointeDevice
from .rointesdk.rointe_api import ApiResponse

_LOGGER = logging.getLogger(__name__)

ATTR_DURATION = "duration"
ATTR_TEMPERATURE = "temperature"
ATTR_SCHEDULE = "schedule"

SERVICE_ACTIVATE_BOOST = "activate_boost"
SERVICE_DEACTIVATE_BOOST = "deactivate_boost"
SERVICE_SET_SCHEDULE = "set_schedule"

SERVICE_ACTIVATE_BOOST_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_ids,
        vol.Required(ATTR_DURATION, default=60): vol.All(
            vol.Coerce(int), vol.Range(min=5, max=240)
        ),
        vol.Optional(ATTR_TEMPERATURE): vol.All(
            vol.Coerce(float), vol.Range(min=15, max=30)
        ),
    }
)

SERVICE_DEACTIVATE_BOOST_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_ids,
    }
)

SERVICE_SET_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_ids,
        vol.Required(ATTR_SCHEDULE): dict,
    }
)


def _resolve_targets(
    hass: HomeAssistant, entity_ids: list[str]
) -> Iterator[tuple[RointeDataUpdateCoordinator, RointeDevice]]:
    """Yield (coordinator, device) for each targeted Rointe entity."""
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    for entity_id in entity_ids:
        entry = entity_registry.async_get(entity_id)
        if not entry or entry.platform != DOMAIN or not entry.device_id:
            _LOGGER.warning("%s is not a Rointe entity", entity_id)
            continue
        device_entry = device_registry.async_get(entry.device_id)
        coordinator = hass.data.get(DOMAIN, {}).get(entry.config_entry_id)
        if device_entry is None or not isinstance(
            coordinator, RointeDataUpdateCoordinator
        ):
            _LOGGER.warning("%s is not linked to a loaded Rointe device", entity_id)
            continue
        devices = coordinator.device_manager.rointe_devices
        device = next(
            (
                devices[rointe_id]
                for domain, rointe_id in device_entry.identifiers
                if domain == DOMAIN and rointe_id in devices
            ),
            None,
        )
        if device is None:
            _LOGGER.warning("No Rointe device found for %s", entity_id)
            continue
        yield coordinator, device


def _raise_on_failure(result: ApiResponse, action: str, device: RointeDevice) -> None:
    """Raise if a write did not reach the device."""
    if not result.success:
        raise HomeAssistantError(
            f"Failed to {action} on {device.name}: {result.error_message}"
        )


async def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for Rointe integration."""

    async def async_activate_boost(call: ServiceCall) -> None:
        """Activate boost mode."""
        entity_ids = call.data[ATTR_ENTITY_ID]
        duration = call.data[ATTR_DURATION]
        temperature = call.data.get(ATTR_TEMPERATURE)

        for coordinator, device in _resolve_targets(hass, entity_ids):
            _LOGGER.info(
                "Activating boost for %s: %d minutes, temp=%s",
                device.name,
                duration,
                temperature,
            )

            # Convert minutes to seconds
            duration_seconds = duration * 60

            result = await hass.async_add_executor_job(
                _activate_boost,
                coordinator.rointe_api,
                device,
                duration_seconds,
                temperature,
            )
            _raise_on_failure(result, "activate boost", device)

            await coordinator.async_request_refresh()

    async def async_deactivate_boost(call: ServiceCall) -> None:
        """Deactivate boost mode."""
        entity_ids = call.data[ATTR_ENTITY_ID]

        for coordinator, device in _resolve_targets(hass, entity_ids):
            _LOGGER.info("Deactivating boost for %s", device.name)

            result = await hass.async_add_executor_job(
                _deactivate_boost,
                coordinator.rointe_api,
                device,
            )
            _raise_on_failure(result, "deactivate boost", device)

            await coordinator.async_request_refresh()

    async def async_set_schedule(call: ServiceCall) -> None:
        """Set the schedule."""
        entity_ids = call.data[ATTR_ENTITY_ID]
        schedule = call.data[ATTR_SCHEDULE]

        for coordinator, device in _resolve_targets(hass, entity_ids):
            _LOGGER.info("Setting schedule for %s", device.name)

            result = await hass.async_add_executor_job(
                _set_schedule,
                coordinator.rointe_api,
                device,
                schedule,
            )
            _raise_on_failure(result, "set schedule", device)

            await coordinator.async_request_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_ACTIVATE_BOOST,
        async_activate_boost,
        schema=SERVICE_ACTIVATE_BOOST_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DEACTIVATE_BOOST,
        async_deactivate_boost,
        schema=SERVICE_DEACTIVATE_BOOST_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_SCHEDULE,
        async_set_schedule,
        schema=SERVICE_SET_SCHEDULE_SCHEMA,
    )


NEXA_ONLY = ApiResponse(False, None, "only supported on Nexa accounts")


def _activate_boost(
    api, device, duration_seconds: int, temperature: float | None
) -> ApiResponse:
    """Activate boost mode via API."""
    if not api.use_nexa_ws:
        return NEXA_ONLY
    device_key = api._get_nexa_device_key(device)

    body: dict[str, Any] = {
        "boost_active": True,
        "boost_countdown": duration_seconds,
    }

    if temperature is not None:
        body["temp"] = temperature

    return api._write_via_websocket(device_key, body)


def _deactivate_boost(api, device) -> ApiResponse:
    """Deactivate boost mode via API."""
    if not api.use_nexa_ws:
        return NEXA_ONLY
    device_key = api._get_nexa_device_key(device)

    body = {
        "boost_active": False,
        "boost_countdown": 0,
    }

    return api._write_via_websocket(device_key, body)


SCHEDULE_DAYS = ("0", "1", "2", "3", "4", "5", "6")


def _validate_schedule(schedule: dict) -> dict[str, str]:
    """Return the schedule keyed by day "0".."6", raising if it is invalid."""
    validated_schedule = {}
    for day, hours in schedule.items():
        day_num = str(day)
        if day_num not in SCHEDULE_DAYS:
            raise ValueError(f"Invalid schedule day: {day}")
        if not isinstance(hours, str) or len(hours) != 24:
            raise ValueError(f"Schedule for day {day} must be a 24-character string")
        # Validate characters
        for char in hours.upper():
            if char not in ("C", "E", "O"):
                raise ValueError(f"Invalid schedule character: {char}")
        validated_schedule[day_num] = hours.upper()
    return validated_schedule


def _set_schedule(api, device, schedule: dict) -> ApiResponse:
    """Set the schedule via API."""
    validated_schedule = _validate_schedule(schedule)

    if not api.use_nexa_ws:
        return NEXA_ONLY
    device_key = api._get_nexa_device_key(device)

    # The radiator ignores writes to single days and only applies the schedule
    # when the whole week is written, as the Rointe app does. Merge the given
    # days into the current week, read now rather than from the last poll so a
    # recent change made in the app is kept.
    week = validated_schedule
    if len(week) < len(SCHEDULE_DAYS):
        current = api._read_via_websocket(f"/devices/{device_key}/data/schedule")
        if isinstance(current, list):
            current = {str(day): hours for day, hours in enumerate(current)}
        try:
            current = _validate_schedule(current) if isinstance(current, dict) else {}
        except ValueError:
            current = {}
        if any(day not in current for day in SCHEDULE_DAYS):
            return ApiResponse(
                False,
                None,
                "could not read the current weekly schedule, "
                "so all seven days (0-6) must be given",
            )
        week = {**current, **validated_schedule}

    return api._write_via_websocket(
        device_key, {"schedule": [week[day] for day in SCHEDULE_DAYS]}
    )
