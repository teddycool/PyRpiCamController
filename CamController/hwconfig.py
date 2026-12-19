# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

# Purpose of this file:
# Fixed configurations for the different types of hardware sold by sensorwebben.se 
# This file should not be changed by the user, unless you create your own camera system or 
# know what you are doing.


hwconfig1 = {
    "Description": "RPi4 with PiCam3 and lightbox",
    "Version": 1, # version of the settings structure      
    "ProductType": "Kupspan",
    "HardwareVersion": None,  # Physical revision, if known; not the settings structure version.
    "RpiBoard": "Rpi4", 
    "CamChip": "PiCam3",  # PiCam2, PiCamHQ, PiCam3, WebCam
    "CamInterface": 0,  # Picamera2 camera index / CSI interface (0 or 1 on RPi5)
    "LightBox": True,
    "Io": {  # All pins defined as GPIO aka GPIO.BCM mode
        "lightcontrolgpio": 18,  # BCM18 (physical pin 12), PWM0 pin
        "displaycontrolgpio": None,
        "displaysize": 0,  # number of leds (0 disables display)
        "ds18b20pin": 4,  # GPIO pin reference for DS18B20; active 1-wire pin is configured in boot overlay
    },
}


