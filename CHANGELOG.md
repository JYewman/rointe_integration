# Changelog

## v3.3.0 (2026-12-30)

### Added
- **Turn on / turn off support for climate entities** — `climate.turn_on`, `climate.turn_off` and `climate.toggle` now work, so voice assistants such as Alexa can switch heaters on and off. `climate.turn_on` sets the `heat` mode. (#20)
- **Devices added later appear automatically** — a heater that is added to the installation, or that could not be read at startup, now gets its entities on a later refresh without reloading the integration.
- **Nexa settings can be changed from Home Assistant** — switch and number entities now write to the device. (#16)

### Fixed
- **No entities after a failed startup** — if Rointe could not be reached during setup, the integration loaded with no entities until it was reloaded. Home Assistant now retries setup.
- **One bad device no longer breaks every device** — a device with no data, no firmware details or no serial number, or a model missing from the firmware catalogue, no longer makes the whole refresh fail.
- **Nexa presets now stay visible** — the active preset is worked out from the target temperature, because Nexa does not report it. In `heat` mode at the comfort temperature, the preset shows as `comfort`.
- **Expired Nexa logins recover** — the integration now logs in again when Nexa rejects its token, at most once every 10 minutes, instead of repeatedly retrying the rejected one.
- **Energy sensor warnings** — values are rounded to 3 decimals, which stops the "not strictly increasing" warning caused by tiny rounding differences.
- **Rointe Connect requests time out** — a stalled connection can no longer block updates indefinitely.
- **API type option applies immediately** — changing it now reloads the integration.
- **Legionella sensor for water heaters** — it was never created because the wrong device type was checked.
- **Boost and schedule services** — they now find the targeted heater and reach Nexa devices. (#16)
- **Schedules use the device's time zone** instead of UTC. (#18)
- **Window and boost entities** are created when the device supports them, not only when active at startup. (#19)
- **Unreadable Nexa devices** no longer cause repeated logins and log errors. (#17)
- **Firmware update entities** are no longer created for Nexa accounts, which have no firmware catalogue. (#15)

## v3.0.5 (2026-09-17)

### Fixed
- **Deprecated `device_registry.async_get_device` call** — HA now warns that `async_get_device` is deprecated because device identifiers are no longer unique across config entries, and will stop working in HA Core 2027.8.0. `device_update_info` now calls `async_get_device_by_identifier` with the coordinator's `config_entry_id`, which requires the coordinator to be constructed with the config entry (passed through as `config_entry` to `DataUpdateCoordinator`, matching current HA conventions).

## v3.0.4 (2026-05-06)

### Fixed
- **Climate entity stuck at OFF for Connect (legacy) radiators** — `RointeDevice.update_data` was decoding the `power` field as a Nexa integer code (1=standby, 2=heating). Because `bool` is a subclass of `int` in Python, `int(True)` yields `1`, so a Connect radiator reporting `power=True` was being misread as Nexa standby and `self.power` was set to `False` on every refresh. The climate entity therefore reported `HVACMode.OFF` and `target_temperature=None`, even though sensors and the preset switch (which don't read `power`) updated correctly. Now we check `isinstance(power_val, bool)` before the integer branch so Connect's boolean is trusted as-is and Nexa's integer codes still decode correctly.

## v3.0.3 (2026-05-03)

### Fixed
- **Nexa energy sensor froze after the first refresh** — `_nexa_installation_energy` was cached on first fetch but never invalidated, so every subsequent refresh cycle returned the same kWh value forever. The device manager now invalidates the cache at the start of each cycle, and the per-device fetch holds a lock while repopulating it so all devices in the same cycle share a single HTTP call instead of stampeding the Nexa statistics endpoint.

## v3.0.2 (2026-05-03)

### Fixed
- **Schedule status sensor crash on legacy (list-format) schedules** — `_get_schedule_status` assumed the schedule was always a dict (Nexa format) and called `.get()` on it, raising `AttributeError: 'list' object has no attribute 'get'` for legacy accounts. Now delegates to `RointeDevice.get_current_schedule_mode()`, which already handles both list and dict formats.

## v3.0.1 (2026-03-17)

### Fixed
- **Nexa WebSocket commands now include `last_sync_datetime_app` timestamp** — radiators were ignoring commands sent via WebSocket because the sync timestamp was missing, causing them to treat updates as stale data rather than fresh commands from the app.
- **WebSocket auth response verification** — both read and write operations now properly wait for and verify the Firebase auth response before sending commands, instead of blindly proceeding after a 300ms delay.
- **Automatic re-authentication on token expiry** — when the Firebase refresh token expires, the integration now performs a full re-login using stored credentials instead of silently failing with "Permission denied" errors.
- **Permission denied retry logic** — if a WebSocket read or write gets a "Permission denied" response, the integration forces a token refresh and retries once before giving up.

## v3.0.0 (2026-02-17)

### Added
- Full Nexa API support (Rointe's new cloud platform)
- Auto-detection of legacy vs Nexa accounts
- WebSocket-based real-time communication for Nexa devices
- Binary sensors (window open, boost active, timer active, heating, connected, etc.)
- Number entities for comfort/eco/frost protection temperatures
- Switch entities for window detection, silence mode, lock controls, etc.
- Schedule-aware target temperature in AUTO mode
- Energy consumption tracking via Nexa statistics API
- Firmware update detection

### Changed
- Derive HVAC action from temperature differential instead of stale Firebase status
- Improved device discovery and zone mapping
- Better error handling throughout

## v2.2.2

- Bug fixes and stability improvements

## v2.2.1-1

- Minor fixes

## v2.1.0

- Added additional sensor entities
- Improved error handling
