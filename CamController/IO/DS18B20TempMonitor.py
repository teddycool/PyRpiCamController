# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

"""Stable identity and bounded reads for DS18B20 1-Wire sensors."""

import logging
import re
import subprocess
import time
from pathlib import Path

logger = logging.getLogger("cam.IO.ds18b20temp")
BASE_DIR = Path("/sys/bus/w1/devices")
SENSOR_ID = re.compile(r"28-[0-9a-f]{12}")
INSIDE_SETTING = "TemperatureSensors.inside_id"
SECOND_SETTING = "TemperatureSensors.second_id"


def discover_sensors(base_dir=None):
    """Return stable sensor IDs, independent of filesystem discovery order."""
    root = Path(base_dir) if base_dir is not None else BASE_DIR
    return sorted(path.name for path in root.glob("28-*") if SENSOR_ID.fullmatch(path.name))


class DS18B20TempMonitor:
    def __init__(self, pin, sensor_id, base_dir=None):
        if not isinstance(sensor_id, str) or not SENSOR_ID.fullmatch(sensor_id):
            raise ValueError("Invalid DS18B20 sensor ID")
        self._pin = pin
        self._device_file = (Path(base_dir) if base_dir is not None else BASE_DIR) / sensor_id / "w1_slave"
        self.sensor_id = sensor_id

    def is_available(self):
        return self._device_file.is_file()

    def get_temperature(self):
        """Return Celsius, or None for a missing, invalid or unreadable sensor."""
        for attempt in range(3):
            try:
                lines = self._device_file.read_text(encoding="ascii").splitlines()
                if len(lines) < 2:
                    raise ValueError("incomplete sensor response")
                if not lines[0].strip().endswith("YES"):
                    if attempt < 2:
                        time.sleep(0.2)
                        continue
                    raise ValueError("sensor CRC check failed")
                match = re.search(r"(?:^|\s)t=(-?\d+)(?:\s|$)", lines[1])
                if not match:
                    raise ValueError("temperature missing from sensor response")
                return int(match.group(1)) / 1000.0
            except (OSError, UnicodeError, ValueError) as exc:
                logger.warning("Cannot read DS18B20 sensor %s: %s", self.sensor_id, exc)
                return None
        return None


class TemperatureSensors:
    """Keep configured sensor roles stable across reconnects and restarts."""

    def __init__(self, pin, settings, base_dir=None):
        self.pin = pin
        self.settings = settings
        self.base_dir = base_dir
        if pin is not None:
            for module in ("w1-gpio", "w1-therm"):
                try:
                    result = subprocess.run(["modprobe", module], check=False, capture_output=True)
                except OSError as exc:
                    logger.warning("Could not load %s: %s", module, exc)
                    continue
                if result.returncode:
                    logger.warning("Could not load %s; relying on existing 1-Wire configuration", module)

    def read(self):
        """Discover, conditionally assign the first sensor, then read both roles."""
        values = {"inside": None, "second": None}
        if self.pin is None:
            return values
        found = discover_sensors(self.base_dir)
        inside = self.settings.get(INSIDE_SETTING, "auto")
        second = self.settings.get(SECOND_SETTING, "")
        if inside == "auto" and len(found) == 1 and found[0] != second:
            try:
                if self.settings.update_if_current(
                    INSIDE_SETTING, found[0], "auto", also_expected={SECOND_SETTING: second}
                ):
                    inside = found[0]
                    second = self.settings.get(SECOND_SETTING, "")
                    logger.info("Assigned DS18B20 %s to inside-box temperature", inside)
                else:
                    inside = self.settings.get(INSIDE_SETTING, "auto")
                    second = self.settings.get(SECOND_SETTING, "")
            except (OSError, ValueError, KeyError) as exc:
                logger.error("Could not persist inside-box sensor assignment: %s", exc)
                return values

        if inside == "auto" and len(found) > 1:
            logger.warning("Multiple DS18B20 sensors detected; select the inside-box sensor in the Web GUI")
        if inside == second and inside not in ("", "auto"):
            logger.error("The same DS18B20 sensor is assigned to both roles")
            second = ""
        for role, sensor_id in (("inside", inside), ("second", second)):
            if sensor_id in found:
                values[role] = DS18B20TempMonitor(self.pin, sensor_id, self.base_dir).get_temperature()
            elif sensor_id not in ("", "auto"):
                logger.warning("Assigned %s DS18B20 sensor %s is not detected", role, sensor_id)
        return values
