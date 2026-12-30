"""Provides the Rointe DataUpdateCoordinator."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta

from .rointesdk.device import RointeDevice

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, LOGGER
from .device_manager import RointeDeviceManager

ROINTE_API_REFRESH_INTERVAL = timedelta(seconds=15)


class RointeDataUpdateCoordinator(DataUpdateCoordinator[dict[str, RointeDevice]]):
    """Rointe data coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        device_manager: RointeDeviceManager,
    ) -> None:
        """Initialize Rointe data updater."""
        self.device_manager = device_manager

        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=ROINTE_API_REFRESH_INTERVAL,
        )

    @property
    def devices(self) -> dict[str, RointeDevice]:
        """Return the current device dictionary."""
        return self.data or {}

    @property
    def rointe_api(self):
        """Return the Rointe API instance."""
        return self.device_manager.rointe_api

    async def _async_update_data(self) -> dict[str, RointeDevice]:
        """Fetch data from API."""

        new_devices = await self.device_manager.update()

        for device in new_devices.values():
            device_update_info(self.hass, self.config_entry.entry_id, device)

        return self.device_manager.rointe_devices

    @callback
    def async_add_device_entities(
        self,
        async_add_entities: AddEntitiesCallback,
        build_entities: Callable[[RointeDevice], Iterable[Entity]],
    ) -> None:
        """Add a platform's entities for current devices and any found later.

        Called from a platform's `async_setup_entry`.
        """
        known_devices: set[str] = set()

        @callback
        def _add_new_devices() -> None:
            new_devices = [
                device
                for device_id, device in self.devices.items()
                if device_id not in known_devices
            ]
            if not new_devices:
                return

            known_devices.update(device.id for device in new_devices)
            async_add_entities(
                [entity for device in new_devices for entity in build_entities(device)]
            )

        _add_new_devices()
        self.config_entry.async_on_unload(self.async_add_listener(_add_new_devices))


@callback
def device_update_info(
    hass: HomeAssistant, config_entry_id: str, rointe_device: RointeDevice
) -> None:
    """Update device registry info."""

    LOGGER.debug("Updating device registry info for %s", rointe_device.name)

    dev_registry = dr.async_get(hass)

    if device := dev_registry.async_get_device_by_identifier(
        (DOMAIN, rointe_device.id), config_entry_id
    ):
        dev_registry.async_update_device(
            device.id, sw_version=rointe_device.firmware_version
        )
