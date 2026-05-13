# AGENTS.md — DS-AIR Home Assistant Integration

## What this repo is

Home Assistant custom integration for Daikin DS-AIR / 金制空气 smart gateway (models DTA117B611/C611/D611). Distributed via HACS. Zero external Python dependencies.

## Architecture (non-obvious)

- **Entry**: `custom_components/ds_air/__init__.py` → sets up `Service` singleton → forwards to `climate`, `sensor`, `fan` platforms.
- **Protocol stack**: custom binary TCP protocol.
  - `ds_air_service/param.py` — frame encoder (builds bytes with header `0x02`, length, subbody, footer `0x03`).
  - `ds_air_service/decoder.py` — frame decoder; dispatches to `BaseResult` subclasses by `dev_id` + `cmd_type`.
  - `ds_air_service/service.py` — `SocketClient` (raw TCP) + `RecvThread` (blocking recv loop) + `HeartBeatThread` (60s heartbeat + poll every `scan_interval` minutes).
- **Global state**: `Service` is a static-method singleton holding device lists (`_rooms`, `_aircons`, `_new_aircons`, `_bathrooms`, `_ventilations`) and HA entity hooks.
- **HA instance holder**: `hass_inst.py` (`GetHass.get_hash()` — yes, the method name is misspelled, should be `get_hass()`).

## Critical bugs to avoid reintroducing

*(已修复并移除)*

## HA version compatibility

- Minimum HA: `2023.7.0` (per `hacs.json`).
- Conditional feature flags:
  - `climate.py:36`: adds `TURN_ON | TURN_OFF` only if `(MAJOR_VERSION, MINOR_VERSION) >= (2024, 2)`.
  - `fan.py:39`: adds `TURN_ON | TURN_OFF` only if `(MAJOR_VERSION, MINOR_VERSION) >= (2024, 8)`.

## Manual testing

There are **no automated tests, no lint config, no CI**. Testing requires:

1. A real Daikin DS-AIR gateway on the local network.
2. Copy `custom_components/ds_air/` into your HA `custom_components/` directory (or load via HACS from your fork).
3. Restart HA, add the integration via UI (Config Flow), enter gateway IP/port/model.
4. Watch `home-assistant.log` for debug output; the integration uses `_log()` everywhere, which splits multi-line strings and calls `_LOGGER.debug()` per line.
5. Without a real gateway, you can inspect the protocol format in `protocol-demo.txt` (hex dumps) and run `custom_components/ds_air/test.py` (a standalone protocol debug script).

## Style & conventions

- All modules define a local `_log(s: str)` helper that splits on `\n` and calls `_LOGGER.debug()` per line.
- `Service` uses `@staticmethod` for everything; state is held in class variables.
- Enum mappings live in `ds_air_service/ctrl_enum.py`; device data objects in `ds_air_service/dao.py`.
- Gateway model flag globals (`Config.is_c611`, `Config.is_d611`) are set once at integration setup and read by platforms.

## HACS / release notes

- `manifest.json` version is the source of truth for releases (currently `1.3.5`).
- `hacs.json` sets `homeassistant: "2023.7.0"`.
