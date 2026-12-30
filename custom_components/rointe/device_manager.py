"""Rointe app data model."""

from __future__ import annotations

import asyncio
from datetime import datetime, tzinfo
from typing import Any

from .rointesdk.device import RointeDevice, ScheduleMode
from .rointesdk.dto import EnergyConsumptionData
from .rointesdk.model import RointeProduct
from .rointesdk.rointe_api import ApiResponse, RointeAPI
from .rointesdk.utils import get_product_by_type_version

from homeassistant.components.climate import PRESET_COMFORT, PRESET_ECO, HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    LOGGER,
    PRESET_ROINTE_ICE,
    RADIATOR_DEFAULT_TEMPERATURE,
    ROINTE_SUPPORTED_DEVICES,
    RointeCommand,
    RointeOperationMode,
    RointePreset,
)


def determine_latest_firmware(
    device_data: dict[str, Any], fw_map: dict[RointeProduct, dict[str, str]]
) -> str | None:
    """Determine the latest FW available for a device."""

    if not device_data or "data" not in device_data:
        return None

    product_type = device_data["data"].get("type", None)
    version = device_data["data"].get("product_version", None)
    current_firmware = (device_data.get("firmware") or {}).get(
        "firmware_version_device", None
    )

    if not any((product_type, version, current_firmware)):
        LOGGER.warning(
            "Unable to determine latest FW for [%s][%s] at v[%s]",
            product_type,
            version,
            current_firmware,
        )
        return None

    if (product := get_product_by_type_version(product_type, version)) is None:
        LOGGER.warning(
            "Product not found: [%s][%s] at v[%s]",
            product_type,
            version,
            current_firmware,
        )
        return None

    # Products missing from the firmware catalogue are mapped to None.
    product_updates = fw_map.get(product) or {}
    if current_firmware in product_updates:
        return product_updates[current_firmware]

    # If no update path available return the current firmware string.
    return current_firmware


class RointeDeviceManager:
    """Device Manager."""

    def __init__(
        self,
        username: str,
        password: str,
        installation_id: str,
        hass: HomeAssistant,
        rointe_api: RointeAPI,
    ) -> None:
        """Initialize the device manager."""
        self.username = username
        self.password = password
        self.installation_id = installation_id
        self.rointe_api = rointe_api

        self.hass = hass
        self.auth_token = None
        self.auth_token_expire_date: datetime | None = None

        self.rointe_devices: dict[str, RointeDevice] = {}
        self._failing_devices: set[str] = set()

    def _fail_all_devices(self):
        """Set all devices as unavailable."""

        if self.rointe_devices:
            for device in self.rointe_devices.values():
                device.hass_available = False

    async def update(self) -> dict[str, list[RointeDevice]]:
        """Retrieve the devices from the user's installation.

        Returns the newly discovered devices. Raises UpdateFailed if the
        installation can't be read, so a failed first refresh is retried.
        """

        LOGGER.debug("Device manager updating")

        installation_devices_response: ApiResponse = (
            await self.hass.async_add_executor_job(
                self.rointe_api.get_installation_devices, self.installation_id
            )
        )

        if not installation_devices_response.success:
            self._fail_all_devices()
            raise UpdateFailed(
                "Unable to get zone devices. Error: "
                f"{installation_devices_response.error_message}"
            )

        user_device_ids: list[str] = installation_devices_response.data
        discovered_devices: dict[str, list[RointeDevice]] = {}

        # Drop the previous cycle's Nexa installation energy snapshot so the
        # first per-device energy fetch this cycle pulls fresh stats. Without
        # this, the cache stays populated forever and the kWh sensor freezes
        # at whatever value it had after the first refresh.
        self.rointe_api.invalidate_nexa_energy_cache()

        # device_id -> (base data future, energy data future)
        device_data_futures: dict[str, tuple[asyncio.Future, asyncio.Future]] = {}
        pending_futures: list[asyncio.Future] = []

        # Firmware data.
        firmware_map_future: asyncio.Future = self.hass.async_add_executor_job(
            self.rointe_api.get_latest_firmware
        )

        pending_futures.append(firmware_map_future)

        # Dispatch API calls for all devices, in all zones. Each device requires a call
        # to retrieve its base data and another one for energy data.
        for device_id in user_device_ids:
            LOGGER.debug("Found device ID: %s", device_id)
            futures = (
                self.hass.async_add_executor_job(self.rointe_api.get_device, device_id),
                self.hass.async_add_executor_job(
                    self.rointe_api.get_latest_energy_stats,
                    device_id,
                    self.installation_id,
                ),
            )

            pending_futures.extend([futures[0], futures[1]])
            device_data_futures[device_id] = futures

        # Gather all futures.
        await asyncio.gather(*pending_futures)

        # Firmware data result.
        firmware_map_response: ApiResponse = firmware_map_future.result()

        if firmware_map_response.success:
            # May be empty for Nexa users (no firmware endpoint)
            firmware_map: dict[RointeProduct, dict[str, str]] | None = (
                firmware_map_response.data or None
            )
        else:
            LOGGER.warning(
                "Unable to fetch firmware map: %s",
                firmware_map_response.error_message,
            )
            firmware_map = None

        # Process all completed device data futures.
        for device_id, device_futures in device_data_futures.items():
            base_data_response: ApiResponse = device_futures[0].result()
            energy_data_response: ApiResponse = device_futures[1].result()

            new_device = await self._process_api_data(
                base_data_response, device_id, energy_data_response, firmware_map
            )

            if new_device:
                self.rointe_devices[device_id] = new_device
                discovered_devices[new_device.id] = new_device

        return discovered_devices

    async def _process_api_data(
        self,
        base_data_response: ApiResponse,
        device_id: str,
        energy_data_response: ApiResponse,
        firmware_map: dict[RointeProduct, dict[str, str]] | None,
    ) -> RointeDevice | None:
        """Process the data related to a single device."""

        LOGGER.debug("Processing data for device ID: %s", device_id)

        base_data = base_data_response.data
        error_message = base_data_response.error_message
        has_data = base_data_response.success
        if has_data and not (isinstance(base_data, dict) and base_data.get("data")):
            # Firebase answers 200 with null for a device that no longer exists.
            has_data = False
            error_message = "No device data"

        if has_data:
            self._failing_devices.discard(device_id)
        else:
            # Log once per outage; a device the account cannot read would
            # otherwise warn on every refresh.
            log = LOGGER.debug if device_id in self._failing_devices else LOGGER.warning
            self._failing_devices.add(device_id)
            log(
                "Failed getting device status for %s. Error: %s",
                device_id,
                error_message,
            )

            # Mark the device as unavailable on our existing devices cache.
            if device_id in self.rointe_devices:
                self.rointe_devices[device_id].hass_available = False

            return None

        if energy_data_response.success:
            energy_data = energy_data_response.data
        else:
            energy_data = None

        if firmware_map:
            latest_fw = determine_latest_firmware(base_data_response.data, firmware_map)
        else:
            latest_fw = None

        # Device payloads name the zone their schedule runs in (an IANA key).
        zone_name = (base_data.get("data") or {}).get("utczone")
        time_zone = (
            await dt_util.async_get_time_zone(zone_name)
            if isinstance(zone_name, str) and zone_name
            else None
        )

        return self._add_or_update_device(
            base_data, energy_data, device_id, latest_fw, time_zone
        )

    def _add_or_update_device(
        self,
        device_data,
        energy_stats: EnergyConsumptionData,
        device_id: str,
        latest_fw: str | None,
        time_zone: tzinfo | None,
    ) -> RointeDevice:
        """Process a device from the API and add or update it.

        Return the device if it's new or None if it's an existing one.
        """

        device_data_data = device_data.get("data", None)

        if not device_data_data:
            LOGGER.error("Device ID %s has no valid data. Ignoring", device_id)
            return None

        # Existing device, update it.
        if device_id in self.rointe_devices:
            target_device = self.rointe_devices[device_id]

            if not target_device.hass_available:
                LOGGER.debug("Restoring device %s", target_device.name)
                target_device.hass_available = True

            target_device.update_data(device_data, energy_stats, latest_fw, time_zone)

            LOGGER.debug(
                "Updating existing device [%s]",
                device_data_data.get("name", "N/A"),
            )

            return None

        # New device.
        device_type = device_data["data"]["type"]

        if device_type not in ROINTE_SUPPORTED_DEVICES:
            LOGGER.warning("Ignoring Rointe device of type %s", device_type)
            return None

        firmware_data = device_data.get("firmware", None)
        LOGGER.debug(
            "Found new device %s [%s] - %s. FW: %s",
            device_data_data.get("name", "N/A"),
            device_data_data.get("type", "N/A"),
            device_data_data.get("product_version", "N/A"),
            firmware_data.get("firmware_version_device", "N/A")
            if firmware_data
            else "N/A",
        )

        return RointeDevice(
            device_info=device_data,
            device_id=device_id,
            energy_data=energy_stats,
            latest_fw=latest_fw,
            time_zone=time_zone,
        )

    async def send_command(
        self, device: RointeDevice, command: RointeCommand, arg
    ) -> bool:
        """Send command to the device."""

        LOGGER.debug(
            "Sending command [%s] to device ID [%s]. Args: %s",
            command,
            device.name,
            arg,
        )

        if command == RointeCommand.SET_TEMP:
            return await self._set_device_temp(device, arg)

        if command == RointeCommand.SET_PRESET:
            return await self._set_device_preset(device, arg)

        if command == RointeCommand.SET_HVAC_MODE:
            return await self._set_device_mode(device, arg)

        LOGGER.warning("Ignoring unsupported command: %s", command)
        return False

    async def _set_device_temp(self, device: RointeDevice, new_temp: float) -> bool:
        """Set device temperature."""

        result: ApiResponse = await self.hass.async_add_executor_job(
            self.rointe_api.set_device_temp, device, new_temp
        )

        if not result.success:
            LOGGER.debug("_set_device_temp failed: %s", result.error_message)

            # Set the device as unavailable.
            device.hass_available = False

            return False

        # Update the device internal status
        device.temp = new_temp
        device.mode = RointeOperationMode.MANUAL.value
        device.power = True

        if new_temp == device.comfort_temp:
            device.preset = RointePreset.COMFORT
        elif new_temp == device.eco_temp:
            device.preset = RointePreset.ECO
        elif new_temp == device.ice_temp:
            device.preset = RointePreset.ICE
        else:
            device.preset = RointePreset.NONE

        return True

    async def _set_device_mode(self, device: RointeDevice, hvac_mode) -> bool:
        """Set the device hvac mode."""
        # Convert HVACMode enum to string if needed
        hvac_mode_str = hvac_mode.value if hasattr(hvac_mode, 'value') else str(hvac_mode)

        result = await self.hass.async_add_executor_job(
            self.rointe_api.set_device_mode, device, hvac_mode_str
        )

        if not result.success:
            LOGGER.debug("_set_device_mode failed: %s", result.error_message)
            # Set the device as unavailable.
            device.hass_available = False
            return False

        # Update the device's internal status
        if hvac_mode == HVACMode.OFF:
            if device.mode == RointeOperationMode.MANUAL:
                device.temp = RADIATOR_DEFAULT_TEMPERATURE

            device.power = False
            device.preset = HVACMode.OFF

        elif hvac_mode == HVACMode.HEAT:
            device.temp = device.comfort_temp
            device.power = True
            device.mode = RointeOperationMode.MANUAL.value
            device.preset = RointePreset.NONE

        elif hvac_mode == RointeOperationMode.MANUAL:
            current_mode: ScheduleMode = device.get_current_schedule_mode()

            # Set the appropriate temperature and preset according to the schedule.
            if current_mode == ScheduleMode.COMFORT:
                device.temp = device.comfort_temp
                device.preset = RointePreset.COMFORT
            elif current_mode == ScheduleMode.ECO:
                device.temp = device.eco_temp
                device.preset = RointePreset.ECO
            elif device.ice_mode:
                device.temp = device.ice_temp
                device.preset = RointePreset.ICE
            else:
                device.temp = RADIATOR_DEFAULT_TEMPERATURE

            device.power = True
            device.mode = RointeOperationMode.MANUAL.value

        return True

    async def _set_device_preset(self, device: RointeDevice, preset: str) -> bool:
        """Set device preset mode."""

        result = await self.hass.async_add_executor_job(
            self.rointe_api.set_device_preset, device, preset
        )

        if not result.success:
            LOGGER.debug("_set_device_preset failed: %s", result.error_message)

            # Set the device as unavailable.
            device.hass_available = False
            return False

        # Update the device internal status
        if preset == PRESET_COMFORT:
            device.power = True
            device.temp = device.comfort_temp
            device.mode = RointeOperationMode.MANUAL.value
            device.preset = RointePreset.COMFORT
        elif preset == PRESET_ECO:
            device.power = True
            device.temp = device.eco_temp
            device.mode = RointeOperationMode.MANUAL.value
            device.preset = RointePreset.ECO
        elif preset == PRESET_ROINTE_ICE:
            device.power = True
            device.temp = device.ice_temp
            device.mode = RointeOperationMode.MANUAL.value
            device.preset = RointePreset.ICE

        return True
