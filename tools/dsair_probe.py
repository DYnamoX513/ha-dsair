#!/usr/bin/env python3
"""DS-AIR Gateway Read-only Probe Tool

Interactive CLI for debugging Daikin DS-AIR protocol without Home Assistant.

Usage:
    python tools/dsair_probe.py --host 192.168.1.213 --port 8008 --gw DTA117C611

Commands:
    connect  - Establish TCP connection and handshake
    devices  - Query room and device list
    aircons  - Query all air conditioner statuses
    sensors  - Query all sensor data
    vents    - Query all ventilation statuses
    listen   - Enter continuous listen mode for gateway push messages
    quit     - Exit

This tool intentionally does NOT send any control commands (no on/off, no temp change,
no mode change). It is read-only for safe protocol debugging.
"""

import argparse
import os
import socket
import sys
import time
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from typing import Any

import custom_components.ds_air.ds_air_service.decoder as decoder_mod
from custom_components.ds_air.const import C611, D611
from custom_components.ds_air.ds_air_service.config import Config
from custom_components.ds_air.ds_air_service.ctrl_enum import EnumCmdType, EnumDevice
from custom_components.ds_air.ds_air_service.decoder import decoder
from custom_components.ds_air.ds_air_service.display import display
from custom_components.ds_air.ds_air_service.param import (
    AirConQueryStatusParam,
    GetRoomInfoParam,
    HandShakeParam,
    Sensor2InfoParam,
    VentilationQueryCompositeSituationParam,
    VentilationQueryStatusParam,
)

# --- Monkey Patch Decode for Reverse Engineering ---
_original_decode_init = decoder_mod.Decode.__init__
_last_decode_instance = None


def _patched_decode_init(self, b: bytes):
    global _last_decode_instance
    _original_decode_init(self, b)
    _last_decode_instance = self


decoder_mod.Decode.__init__: Any = _patched_decode_init


class DsAirProbe:
    def __init__(self, host: str, port: int, gw: str):
        self.host = host
        self.port = port
        self.gw = gw
        self.sock = None
        self.connected = False
        self._dev_cache = {}
        self._recv_buf = bytearray()

        Config.is_c611 = gw == C611
        Config.is_d611 = gw == D611

    def connect(self):
        if self.sock:
            self.close()

        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(10)
            self.sock.connect((self.host, self.port))
        except Exception as e:
            print(f"[ERR] TCP connect failed: {e}")
            self.sock = None
            return False

        try:
            self._send(HandShakeParam())
            results = self._recv_all(timeout=5)
        except Exception as e:
            print(f"[ERR] Handshake failed: {e}")
            self.close()
            return False

        ok = any(r.__class__.__name__ == "HandShakeResult" for r in results)
        if ok:
            self.connected = True
            print(f"[OK] Connected to {self.host}:{self.port} ({self.gw})")
        else:
            print("[WARN] No handshake response. Raw results:")
            for r in results:
                print("  ", display(r))
            self.connected = True  # Still allow further queries
        return True

    def _send(self, param):
        if not self.sock:
            raise RuntimeError("Not connected")
        data = param.to_string()
        self.sock.sendall(data)
        print(f"[SEND] {param.__class__.__name__} 0x{data.hex()}")

    def _recv_all(self, timeout=5):
        if not self.sock:
            return []
        results = []
        end_time = time.time() + timeout

        while True:
            # Process any complete packets from the buffer
            while len(self._recv_buf) >= 4:
                if self._recv_buf[0] != 2:
                    del self._recv_buf[0]
                    continue

                length = int.from_bytes(self._recv_buf[1:3], byteorder="little")
                if length == 0:
                    if self._recv_buf[3] == 3:
                        # Heartbeat
                        del self._recv_buf[:4]
                        continue
                    else:
                        del self._recv_buf[0]
                        continue

                if len(self._recv_buf) < length + 4:
                    break

                if self._recv_buf[length + 3] != 3:
                    del self._recv_buf[0]
                    continue

                packet = bytes(self._recv_buf[: length + 4])
                del self._recv_buf[: length + 4]
                print(f"[RECV] Raw hex: 0x{packet.hex()}")

                try:
                    global _last_decode_instance
                    _last_decode_instance = None

                    r, _ = decoder(packet)

                    if _last_decode_instance is not None:
                        unread = (
                            len(_last_decode_instance._b) - _last_decode_instance._pos
                        )
                        if unread > 0:
                            print(
                                f"[RE/DEBUG] Unparsed bytes detected! {unread} bytes left over in subbody."
                            )
                            print(
                                f"[RE/DEBUG] Leftover hex: 0x{_last_decode_instance._b[_last_decode_instance._pos :].hex()}"
                            )

                    if r is not None:
                        results.append(r)
                except Exception:
                    print(f"\n[WARN] Decode error on packet: 0x{packet.hex()}")
                    traceback.print_exc()
                    print("-" * 40)

            # Check if we should stop waiting
            rem = end_time - time.time()
            if rem <= 0:
                break

            self.sock.settimeout(rem)
            try:
                chunk = self.sock.recv(4096)
                if not chunk:
                    print("[RECV] Connection closed by peer")
                    self.close()
                    break
                self._recv_buf.extend(chunk)
            except socket.timeout:
                break
            except socket.error as e:
                print(f"[RECV] Socket error: {e}")
                self.close()
                break

        return results

    def query_devices(self):
        if not self.connected:
            print("[ERR] Not connected. Use 'connect' first.")
            return

        p1 = GetRoomInfoParam(EnumCmdType.SYS_GET_ROOM_INFO)
        p1.room_ids.append(0xFFFF)
        self._send(p1)
        time.sleep(0.5)
        results = self._recv_all(timeout=5)

        if not any(hasattr(r, "rooms") for r in results):
            p2 = GetRoomInfoParam(EnumCmdType.SYS_GET_ROOM_INFO_V1)
            p2.room_ids.append(0xFFFF)
            self._send(p2)
            time.sleep(0.5)
            results.extend(self._recv_all(timeout=5))

        self._dev_cache.clear()
        for r in results:
            if hasattr(r, "rooms"):
                print("\n--- Rooms & Devices ---")
                for room in r.rooms:
                    print(f"\nRoom {room.id}: {room.alias}")
                    if room.air_con:
                        ac = room.air_con
                        ac.alias = ac.alias or room.alias
                        print(f"  [AC]  {ac.alias} (unit={ac.unit_id})")
                        self._dev_cache[f"ac_{room.id}_{ac.unit_id}"] = ac
                    if room.ventilation:
                        vent = room.ventilation
                        vent.alias = vent.alias or room.alias
                        t = "SmallVAM" if vent.is_small_vam else "VAM"
                        print(f"  [Vent] {t} (unit={vent.unit_id})")
                        self._dev_cache[f"vent_{room.id}_{vent.unit_id}"] = vent
                if hasattr(r, "sensors") and r.sensors:
                    print(f"\n--- Sensors ({len(r.sensors)}) ---")
                    for s in r.sensors:
                        print(f"  [Sensor] {s.alias} (mac={s.mac}, room={s.room_id})")
                        self._dev_cache[f"sensor_{s.room_id}_{s.unit_id}"] = s

    def query_aircons(self):
        if not self.connected:
            print("[ERR] Not connected. Use 'connect' first.")
            return

        acs = [d for k, d in self._dev_cache.items() if k.startswith("ac_")]
        if not acs:
            print("[WARN] No air conditioners cached. Run 'devices' first.")
            return

        print("\n--- Air Conditioner Status ---")
        for ac in acs:
            p = AirConQueryStatusParam()
            p.device = ac
            p.target = self._ac_target(ac)
            self._send(p)
            time.sleep(0.3)
            for r in self._recv_all(timeout=3):
                if hasattr(r, "switch"):
                    st = r
                    print(f"\n{ac.alias} (room={st.room}, unit={st.unit}):")
                    print(f"  Switch: {st.switch.name}")
                    print(f"  Mode:   {st.mode.name}")
                    if st.setted_temp:
                        print(f"  Set:    {st.setted_temp / 10} C")
                    if st.current_temp:
                        print(f"  Cur:    {st.current_temp / 10} C")
                    print(f"  Fan:    {st.air_flow.name}")
                    if st.fan_direction1 and st.fan_direction1.value > 0:
                        print(f"  Dir1:   {st.fan_direction1.name}")
                    if st.fan_direction2 and st.fan_direction2.value > 0:
                        print(f"  Dir2:   {st.fan_direction2.name}")
                    if st.humidity and st.humidity.value > 0:
                        print(f"  Hum:    {st.humidity.name}")

    def query_sensors(self):
        if not self.connected:
            print("[ERR] Not connected. Use 'connect' first.")
            return

        self._send(Sensor2InfoParam())
        time.sleep(0.5)
        for r in self._recv_all(timeout=5):
            if hasattr(r, "sensors"):
                print(f"\n--- Sensor Data ({r.count}) ---")
                for s in r.sensors:
                    vals = []
                    if s.temp != -1000:
                        vals.append(f"temp={s.temp / 10} C")
                    if s.humidity != -1000:
                        vals.append(f"hum={s.humidity / 10}%")
                    if s.pm25 != -1000:
                        vals.append(f"PM2.5={s.pm25}")
                    if s.co2 != -1000:
                        vals.append(f"CO2={s.co2}")
                    if s.tvoc != -1000:
                        vals.append(f"TVOC={s.tvoc / 10}")
                    if s.hcho != -1000:
                        vals.append(f"HCHO={s.hcho / 100}")
                    line = ", ".join(vals) if vals else "No data"
                    print(f"\n  {s.alias} (mac={s.mac})")
                    print(f"    {line}")

    def query_vents(self):
        if not self.connected:
            print("[ERR] Not connected. Use 'connect' first.")
            return

        vents = [d for k, d in self._dev_cache.items() if k.startswith("vent_")]
        if not vents:
            print("[WARN] No ventilations cached. Run 'devices' first.")
            return

        print("\n--- Ventilation Status ---")
        for vent in vents:
            p = VentilationQueryStatusParam()
            p.device = vent
            p.target = (
                EnumDevice.SMALL_VAM if vent.is_small_vam else EnumDevice.VENTILATION
            )
            self._send(p)
            time.sleep(0.3)
            for r in self._recv_all(timeout=3):
                if hasattr(r, "switch"):
                    print(f"\n{vent.alias} (room={r.room_id}, unit={r.unit_id}):")
                    print(f"  Switch:   {r.switch.name}")
                    print(f"  Mode:     {r.mode.name}")
                    print(f"  Air Flow: {r.air_flow.name}")

            if vent.is_small_vam:
                p2 = VentilationQueryCompositeSituationParam()
                p2.device = vent
                p2.target = EnumDevice.SMALL_VAM
                self._send(p2)
                time.sleep(0.3)
                for r in self._recv_all(timeout=3):
                    if hasattr(r, "in_door_temp"):
                        vals = []
                        if r.in_door_temp != -1000:
                            vals.append(f"in={r.in_door_temp / 10} C")
                        if r.out_door_temp != -1000:
                            vals.append(f"out={r.out_door_temp / 10} C")
                        if r.out_door_humidity != -1000:
                            vals.append(f"out_hum={r.out_door_humidity / 10}%")
                        if r.pm25 != -1000:
                            vals.append(f"PM2.5={r.pm25}")
                        if vals:
                            print("  " + ", ".join(vals))

    def listen(self):
        if not self.connected or not self.sock:
            print("[ERR] Not connected. Use 'connect' first.")
            return

        print("\n[LISTEN] Waiting for gateway push messages...")
        print("Press Ctrl+C to stop")

        try:
            while self.connected:
                results = self._recv_all(timeout=1.0)
                for r in results:
                    print(f"\n[{r.__class__.__name__}]")
                    print(display(r))
        except KeyboardInterrupt:
            print("\n[LISTEN] Stopped")

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        self.connected = False

    @staticmethod
    def _ac_target(ac):
        if ac.new_air_con:
            return EnumDevice.NEWAIRCON
        if ac.bath_room:
            return EnumDevice.BATHROOM
        return EnumDevice.AIRCON


def main():
    parser = argparse.ArgumentParser(description="DS-AIR Gateway Read-only Probe")
    parser.add_argument("--host", default="192.168.1.213", help="Gateway IP")
    parser.add_argument("--port", type=int, default=8008, help="Gateway port")
    parser.add_argument(
        "--gw",
        default="DTA117C611",
        choices=["DTA117B611", "DTA117C611", "DTA117D611"],
        help="Gateway model",
    )
    args = parser.parse_args()

    probe = DsAirProbe(args.host, args.port, args.gw)

    print(f"=== DS-AIR Probe ({args.gw} @ {args.host}:{args.port}) ===")
    print("Commands: connect | devices | aircons | sensors | vents | listen | quit")

    while True:
        try:
            cmd = input("\n> ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            break

        if cmd in ("quit", "q", "exit"):
            break
        elif cmd.startswith("raw "):
            # Parse raw hex manually
            hex_str = cmd.split(" ", 1)[1].strip()
            if hex_str.startswith("0x"):
                hex_str = hex_str[2:]
            try:
                packet = bytes.fromhex(hex_str)
                print(f"[RAW] Parsing: 0x{packet.hex()}")

                global _last_decode_instance
                _last_decode_instance = None
                r, _ = decoder(packet)

                if _last_decode_instance is not None:
                    unread = len(_last_decode_instance._b) - _last_decode_instance._pos
                    if unread > 0:
                        print(
                            f"[RE/DEBUG] Unparsed bytes detected! {unread} bytes left over in subbody."
                        )
                        print(
                            f"[RE/DEBUG] Leftover hex: 0x{_last_decode_instance._b[_last_decode_instance._pos :].hex()}"
                        )

                if r is not None:
                    print(display(r))
                else:
                    print("[RAW] Decoder returned None (invalid packet or length 0)")
            except Exception:
                print("\n[WARN] Decode error:")
                traceback.print_exc()
        elif cmd == "connect":
            probe.connect()
        elif cmd == "devices":
            probe.query_devices()
        elif cmd in ("aircons", "ac"):
            probe.query_aircons()
        elif cmd == "sensors":
            probe.query_sensors()
        elif cmd in ("vents", "vent"):
            probe.query_vents()
        elif cmd == "listen":
            probe.listen()
        elif cmd == "":
            continue
        else:
            print(
                "Unknown command. Available: connect, devices, aircons, sensors, vents, listen, quit"
            )

    probe.close()
    print("Bye!")


if __name__ == "__main__":
    main()
