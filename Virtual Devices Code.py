#!/usr/bin/env python3
"""
Virtual Smart Energy Devices for Home Assistant (via MQTT Discovery)
-------------------------------------------------------------------
Creates 9 virtual devices you can control/observe in HA:

1) TV Plug           -> switch.smartplug_tv (+ sensor.tv_power_w, sensor.tv_energy_kwh)
2) Console Plug      -> switch.smartplug_console (+ sensor.console_power_w, sensor.console_energy_kwh)
3) PC Plug           -> switch.smartplug_pc (+ sensor.pc_power_w, sensor.pc_energy_kwh)
4) Heater Plug       -> switch.smartplug_heater (+ sensor.heater_power_w, sensor.heater_energy_kwh)
5) Router Plug       -> switch.smartplug_router (+ sensor.router_power_w, sensor.router_energy_kwh)
6) Fridge            -> sensor.fridge_power_w, sensor.fridge_energy_kwh (always on; no switch)
7) Living Room Motion-> binary_sensor.living_room_motion
8) Living Room Temp  -> sensor.living_room_temperature_c
9) Living Room Light -> light.living_room_light (+ sensor.living_room_light_power, sensor.living_room_light_energy)

Extra sensors:
- Total Power (W)
- Energy Today (kWh) (self-tracked, resets at midnight)

Smart Behaviour:
- If daily energy > 10 kWh → dim Living Room Light to brightness 80.
- If total power > 2500 W → turn off Heater Plug.

Usage:
  1) In Home Assistant, enable MQTT + Discovery.
  2) Update BROKER / USER / PASS below or set as environment vars.
  3) Install deps: pip install paho-mqtt
  4) Run: python3 virtual_smart_energy_devices.py
"""

import json, os, random, signal, sys, time
import paho.mqtt.client as mqtt
from dataclasses import dataclass, field
from typing import Dict

# ----------------------- CONFIG -----------------------
BROKER = os.getenv("MQTT_BROKER", "127.0.0.1")
PORT   = int(os.getenv("MQTT_PORT", "1883"))
USER   = os.getenv("MQTT_USER", "")
PASS   = os.getenv("MQTT_PASS", "")

DISCOVERY_PREFIX = os.getenv("MQTT_DISCOVERY_PREFIX", "homeassistant")
BASE_TOPIC = os.getenv("MQTT_BASE_TOPIC", "virtual_energy")
UPDATE_INTERVAL_SEC = float(os.getenv("MQTT_UPDATE_INTERVAL", "5.0"))
# ------------------------------------------------------

def jdump(obj): return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)

@dataclass
class PowerProfile:
    name: str
    min_w: float
    max_w: float

@dataclass
class Device:
    slug: str
    friendly: str
    has_switch: bool
    profile_on: PowerProfile
    standby_w: float = 0.6
    is_on: bool = True
    power_w: float = 0.0
    energy_kwh: float = 0.0
    device_info: Dict = field(default_factory=dict)

    def simulate_power(self):
        if self.has_switch and not self.is_on:
            self.power_w = self.standby_w
        else:
            self.power_w = random.uniform(self.profile_on.min_w, self.profile_on.max_w)
        self.power_w *= random.uniform(0.95, 1.05)

    def integrate_energy(self, dt_sec: float):
        self.energy_kwh += (self.power_w * dt_sec) / (1000.0 * 3600.0)

class VirtualFleet:
    def __init__(self, client: mqtt.Client):
        self.client = client
        self.devices: Dict[str, Device] = {}
        self.motion_on = False
        self.temperature_c = 23.0

        self.add_device(Device("tv", "TV Plug", True, PowerProfile("TV", 60, 140), 2.0))
        self.add_device(Device("console", "Console Plug", True, PowerProfile("Console", 80, 180), 1.5))
        self.add_device(Device("pc", "PC Plug", True, PowerProfile("PC", 100, 450), 3.0))
        self.add_device(Device("heater", "Heater Plug", True, PowerProfile("Heater", 1200, 2200), 0.8))
        self.add_device(Device("router", "Router Plug", True, PowerProfile("Router", 8, 15), 8.0))
        self.add_device(Device("fridge", "Fridge", False, PowerProfile("Fridge", 60, 120), 60.0))

        # -------------------- Virtual Dimmable Light --------------------
        self.light_id = "living_room_light"
        self.light_friendly = "Living Room Light"
        self.light_device_info = {
            "identifiers": [f"virtual_{self.light_id}"],
            "manufacturer": "Virtual Labs",
            "model": f"{self.light_friendly} (sim)",
            "name": self.light_friendly
        }
        self.light_state = "OFF"
        self.light_brightness = 0     # 0..255
        self.light_power_w = 0.0
        self.light_energy_kwh = 0.0
        self._light_last_ts = time.time()
        self.light_base = f"{BASE_TOPIC}/light/{self.light_id}"
        self.light_cmd_topic = f"{self.light_base}/cmd"
        self.light_state_topic = f"{self.light_base}/state"
        self.light_power_topic = f"{self.light_base}/power"
        self.light_energy_topic = f"{self.light_base}/energy_kwh"
        # ----------------------------------------------------------------

        # -------------------- Daily Energy Tracker ----------------------
        self.energy_today_kwh = 0.0
        self._last_midnight = time.localtime().tm_yday
        # ----------------------------------------------------------------

    def add_device(self, d: Device):
        d.device_info = {
            "identifiers": [f"virtual_{d.slug}"],
            "manufacturer": "Virtual Labs",
            "model": f"{d.friendly} (sim)",
            "name": d.friendly
        }
        self.devices[d.slug] = d

    def publish_discovery(self):
        for slug, d in self.devices.items():
            dev = d.device_info
            # Power sensor
            topic = f"{DISCOVERY_PREFIX}/sensor/{BASE_TOPIC}_{slug}_power/config"
            payload = {
                "name": f"{d.friendly} Power",
                "unique_id": f"{BASE_TOPIC}_{slug}_power",
                "state_topic": f"{BASE_TOPIC}/{slug}/power",
                "unit_of_measurement": "W",
                "device_class": "power",
                "state_class": "measurement",
                "device": dev,
                "availability_topic": f"{BASE_TOPIC}/status"
            }
            self.client.publish(topic, jdump(payload), retain=True)

            # Energy sensor
            topic = f"{DISCOVERY_PREFIX}/sensor/{BASE_TOPIC}_{slug}_energy/config"
            payload = {
                "name": f"{d.friendly} Energy",
                "unique_id": f"{BASE_TOPIC}_{slug}_energy",
                "state_topic": f"{BASE_TOPIC}/{slug}/energy_kwh",
                "unit_of_measurement": "kWh",
                "device_class": "energy",
                "state_class": "total_increasing",
                "device": dev,
                "availability_topic": f"{BASE_TOPIC}/status"
            }
            self.client.publish(topic, jdump(payload), retain=True)

            # Switch
            if d.has_switch:
                topic = f"{DISCOVERY_PREFIX}/switch/{BASE_TOPIC}_{slug}/config"
                payload = {
                    "name": d.friendly,
                    "unique_id": f"{BASE_TOPIC}_{slug}_switch",
                    "state_topic": f"{BASE_TOPIC}/{slug}/switch/state",
                    "command_topic": f"{BASE_TOPIC}/{slug}/switch/cmd",
                    "payload_on": "ON", "payload_off": "OFF",
                    "state_on": "ON", "state_off": "OFF",
                    "device": dev,
                    "availability_topic": f"{BASE_TOPIC}/status"
                }
                self.client.publish(topic, jdump(payload), retain=True)

        # Motion sensor
        topic = f"{DISCOVERY_PREFIX}/binary_sensor/{BASE_TOPIC}_motion/config"
        payload = {
            "name": "Living Room Motion",
            "unique_id": f"{BASE_TOPIC}_motion",
            "state_topic": f"{BASE_TOPIC}/motion/state",
            "device_class": "motion",
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # Temperature sensor
        topic = f"{DISCOVERY_PREFIX}/sensor/{BASE_TOPIC}_temperature/config"
        payload = {
            "name": "Living Room Temperature",
            "unique_id": f"{BASE_TOPIC}_temperature",
            "state_topic": f"{BASE_TOPIC}/temperature/state",
            "unit_of_measurement": "°C",
            "device_class": "temperature",
            "state_class": "measurement",
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # Total power sensor
        topic = f"{DISCOVERY_PREFIX}/sensor/{BASE_TOPIC}_total_power/config"
        payload = {
            "name": "Total Power",
            "unique_id": f"{BASE_TOPIC}_total_power",
            "state_topic": f"{BASE_TOPIC}/total_power/state",
            "unit_of_measurement": "W",
            "device_class": "power",
            "state_class": "measurement",
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # Energy Today sensor
        topic = f"{DISCOVERY_PREFIX}/sensor/{BASE_TOPIC}_energy_today/config"
        payload = {
            "name": "Energy Today",
            "unique_id": f"{BASE_TOPIC}_energy_today",
            "state_topic": f"{BASE_TOPIC}/energy_today/state",
            "unit_of_measurement": "kWh",
            "device_class": "energy",
            "state_class": "total_increasing",
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # -------------------- Light discovery configs --------------------
        topic = f"{DISCOVERY_PREFIX}/light/{self.light_id}/config"
        payload = {
            "name": f"{self.light_friendly}",
            "unique_id": f"{self.light_id}_uid",
            "schema": "json",
            "command_topic": self.light_cmd_topic,
            "state_topic": self.light_state_topic,
            "availability_topic": f"{BASE_TOPIC}/status",
            "payload_available": "online",
            "payload_not_available": "offline",
            "supported_color_modes": ["brightness"],
            "device": self.light_device_info
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # Light power sensor
        topic = f"{DISCOVERY_PREFIX}/sensor/{self.light_id}_power/config"
        payload = {
            "name": f"{self.light_friendly} Power",
            "unique_id": f"{self.light_id}_power",
            "state_topic": self.light_power_topic,
            "unit_of_measurement": "W",
            "device_class": "power",
            "state_class": "measurement",
            "device": self.light_device_info,
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

        # Light energy sensor
        topic = f"{DISCOVERY_PREFIX}/sensor/{self.light_id}_energy/config"
        payload = {
            "name": f"{self.light_friendly} Energy",
            "unique_id": f"{self.light_id}_energy",
            "state_topic": self.light_energy_topic,
            "unit_of_measurement": "kWh",
            "device_class": "energy",
            "state_class": "total_increasing",
            "device": self.light_device_info,
            "availability_topic": f"{BASE_TOPIC}/status"
        }
        self.client.publish(topic, jdump(payload), retain=True)

    def publish_state(self, dt_sec: float):
        if random.random() < 0.1:
            self.motion_on = not self.motion_on
        self.temperature_c += random.uniform(-0.05, 0.05)

        total_power = 0
        for d in self.devices.values():
            d.simulate_power()
            d.integrate_energy(dt_sec)
            total_power += d.power_w
            self.client.publish(f"{BASE_TOPIC}/{d.slug}/power", f"{d.power_w:.1f}")
            self.client.publish(f"{BASE_TOPIC}/{d.slug}/energy_kwh", f"{d.energy_kwh:.4f}")
            if d.has_switch:
                self.client.publish(f"{BASE_TOPIC}/{d.slug}/switch/state", "ON" if d.is_on else "OFF")

        # -------------------- Light simulation --------------------
        now = time.time()
        dt_h = (now - self._light_last_ts) / 3600.0
        self._light_last_ts = now
        if self.light_state == "OFF":
            self.light_power_w = 1.0
        else:
            frac = max(0, min(255, self.light_brightness)) / 255.0
            self.light_power_w = 1.0 + frac * 39.0
        self.light_energy_kwh += (self.light_power_w * dt_h) / 1000.0
        self.client.publish(self.light_power_topic, f"{self.light_power_w:.2f}")
        self.client.publish(self.light_energy_topic, f"{self.light_energy_kwh:.6f}")
        self.client.publish(self.light_state_topic, jdump({
            "state": self.light_state,
            "brightness": int(self.light_brightness)
        }))
        total_power += self.light_power_w
        # ----------------------------------------------------------

        # Update daily energy
        self.energy_today_kwh += (total_power * dt_sec) / (1000.0 * 3600.0)
        current_day = time.localtime().tm_yday
        if current_day != self._last_midnight:
            self.energy_today_kwh = 0.0
            self._last_midnight = current_day
        self.client.publish(f"{BASE_TOPIC}/energy_today/state", f"{self.energy_today_kwh:.3f}")

        # Publish common sensors
        self.client.publish(f"{BASE_TOPIC}/motion/state", "ON" if self.motion_on else "OFF")
        self.client.publish(f"{BASE_TOPIC}/temperature/state", f"{self.temperature_c:.2f}")
        self.client.publish(f"{BASE_TOPIC}/total_power/state", f"{total_power:.0f}")

        # -------------------- SMART BEHAVIOUR --------------------
        # Rule 1: Dim light if energy today > 10 kWh
        if self.energy_today_kwh > 10 and self.light_state == "ON":
            if self.light_brightness > 80:
                self.light_brightness = 80
                self.client.publish(self.light_state_topic, jdump({
                    "state": self.light_state,
                    "brightness": int(self.light_brightness)
                }))
        # Rule 2: Shut off heater if load > 2500 W
        if total_power > 2500 and self.devices["heater"].is_on:
            self.devices["heater"].is_on = False
            self.client.publish(f"{BASE_TOPIC}/heater/switch/state", "OFF")
            
                    # -------------------- EXTRA SMART BEHAVIOURS --------------------

        # 1) Fridge power alert – detect abnormal low power
        if self.devices["fridge"].power_w < 40:
            self.client.publish(f"{BASE_TOPIC}/alerts/fridge", "WARNING: Fridge may be OFF/failed!")

        # 2) Router uptime check – notify if router unexpectedly off
        if not self.devices["router"].is_on:
            self.client.publish(f"{BASE_TOPIC}/alerts/router", "Router OFF – connectivity may be lost")

        # 3) Stagger device usage – if TV, Console, PC all ON, dim light
        if (self.devices["tv"].is_on and self.devices["console"].is_on and self.devices["pc"].is_on):
            if self.light_state == "ON" and self.light_brightness > 100:
                self.light_brightness = 100
                self.client.publish(self.light_state_topic, jdump({
                    "state": self.light_state,
                    "brightness": int(self.light_brightness)
                }))

        # 4) Dynamic pricing (simulated) – evening hours = expensive power
        hour = time.localtime().tm_hour
        if 18 <= hour <= 21:  # peak time: 6–9 pm
            if self.light_state == "ON" and self.light_brightness > 120:
                self.light_brightness = 120
                self.client.publish(self.light_state_topic, jdump({
                    "state": self.light_state,
                    "brightness": int(self.light_brightness)
                }))
            if self.devices["heater"].is_on and total_power > 2000:
                self.devices["heater"].is_on = False
                self.client.publish(f"{BASE_TOPIC}/heater/switch/state", "OFF")

        # 5) Motion + Light integration – auto turn off light if idle
        if not self.motion_on and self.light_state == "ON":
            # simple idle behaviour: dim instead of off
            self.light_brightness = max(50, self.light_brightness - 20)
            self.client.publish(self.light_state_topic, jdump({
                "state": self.light_state,
                "brightness": int(self.light_brightness)
            }))

        # 6) Temperature-aware heater
        if self.temperature_c > 20 and self.devices["heater"].is_on:
            self.devices["heater"].is_on = False
            self.client.publish(f"{BASE_TOPIC}/heater/switch/state", "OFF")

        # 7) Daily summary notification – publish daily stats at 23:59
        if hour == 23 and time.localtime().tm_min == 59:
            top_device = max(self.devices.values(), key=lambda d: d.energy_kwh)
            summary = {
                "energy_today": round(self.energy_today_kwh, 3),
                "top_device": top_device.friendly,
                "top_device_energy": round(top_device.energy_kwh, 3)
            }
            self.client.publish(f"{BASE_TOPIC}/summary/daily", jdump(summary), retain=False)

        # 8) Leaderboard display – publish sorted top 3 devices by energy
        leaderboard = sorted(
            self.devices.values(),
            key=lambda d: d.energy_kwh,
            reverse=True
        )[:3]
        lb_payload = [
            {"name": d.friendly, "energy_kwh": round(d.energy_kwh, 3)}
            for d in leaderboard
        ]
        self.client.publish(f"{BASE_TOPIC}/leaderboard", jdump(lb_payload), retain=False)

        # 9) Virtual battery – charge/discharge simulation
        # Assume solar available between 9am–3pm, capacity = 5 kWh
        if not hasattr(self, "battery_kwh"):
            self.battery_kwh = 0.0
        if 9 <= hour <= 15:
            self.battery_kwh = min(5.0, self.battery_kwh + 0.05)  # charge
        else:
            if total_power > 1500 and self.battery_kwh > 0:
                self.battery_kwh = max(0.0, self.battery_kwh - 0.05)  # discharge
        self.client.publish(f"{BASE_TOPIC}/battery/state", f"{self.battery_kwh:.2f}")

        # 10) CO₂ footprint estimate – assume 0.8 kg CO2 per kWh
        co2_today = self.energy_today_kwh * 0.8
        self.client.publish(f"{BASE_TOPIC}/co2_today/state", f"{co2_today:.2f}")

        # ----------------------------------------------------------

    def on_message(self, _c, _u, msg):
        parts = msg.topic.split("/")
        if len(parts) >= 4 and parts[0] == BASE_TOPIC and parts[2] == "switch" and parts[3] == "cmd":
            slug = parts[1]
            dev = self.devices.get(slug)
            if dev and dev.has_switch:
                payload = msg.payload.decode().strip().upper()
                if payload in ("ON", "OFF"):
                    dev.is_on = (payload == "ON")
        # Handle light commands
        if msg.topic == self.light_cmd_topic:
            try:
                data = json.loads(msg.payload.decode())
                if "state" in data:
                    self.light_state = "ON" if str(data["state"]).upper() == "ON" else "OFF"
                if "brightness" in data:
                    b = int(data["brightness"])
                    self.light_brightness = max(0, min(255, b))
                    if self.light_brightness > 0 and self.light_state == "OFF":
                        self.light_state = "ON"
                self.client.publish(self.light_state_topic, jdump({
                    "state": self.light_state,
                    "brightness": int(self.light_brightness)
                }))
            except Exception:
                pass

    def subscribe_commands(self):
        for slug, d in self.devices.items():
            if d.has_switch:
                self.client.subscribe(f"{BASE_TOPIC}/{slug}/switch/cmd")
        self.client.subscribe(self.light_cmd_topic)

    def announce(self, online=True):
        self.client.publish(f"{BASE_TOPIC}/status", "online" if online else "offline", retain=True)

def main():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="virtual-energy")
    if USER: client.username_pw_set(USER, PASS)
    fleet = VirtualFleet(client)

    def on_connect(c, u, f, rc, _p=None):
        if rc == 0:
            fleet.publish_discovery()
            fleet.subscribe_commands()
            fleet.announce(True)
        else:
            print("MQTT connect failed", rc)

    client.on_connect = on_connect
    client.on_message = fleet.on_message
    client.will_set(f"{BASE_TOPIC}/status", "offline", retain=True)
    client.connect(BROKER, PORT, keepalive=60)
    client.loop_start()

    running = True
    def stop(*_): nonlocal running; running=False
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    last = time.time()
    while running:
        now = time.time()
        if now - last >= UPDATE_INTERVAL_SEC:
            fleet.publish_state(now-last)
            last = now
        time.sleep(0.2)

    fleet.announce(False)
    client.loop_stop()
    client.disconnect()

if __name__ == "__main__":
    main()
