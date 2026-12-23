#!/usr/bin/env python3
# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

# Simplified Install-script for PyRpiCamController - One-time installation
# 
# Key features:
# - Simple one-time installation per Pi
# - Batched package installations for efficiency
# - Progress indicators with timing
# - Better error handling and recovery
# - Automatic configuration of all services
#
# Typical installation time: 15-30 minutes

import os
import time
import subprocess
import sys
import argparse
import logging
import json
import shutil
import secrets
import re
import stat
import tempfile
from datetime import datetime
from pathlib import Path

# Configuration
PROJECT_ROOT = "/home/pi/PyRpiCamController"

# Installation logging setup
class BufferedInstallLogger:
    """Logger that buffers messages and writes to shared directory when available"""
    
    def __init__(self):
        self.buffer = []
        self.start_time = datetime.now()
        self.shared_log_path = None
        
    def log(self, level, step, message):
        """Buffer a log message"""
        timestamp = datetime.now()
        log_record = {
            'timestamp': timestamp,
            'level': level,
            'step': step,
            'message': message,
            'console_msg': f"[{timestamp.strftime('%H:%M:%S')}] {step}: {message}"
        }
        self.buffer.append(log_record)
        
        # Print to console immediately
        print(log_record['console_msg'])
        
    def set_shared_path(self, shared_dir):
        """Set the path to shared directory and write buffered logs"""
        if shared_dir and os.path.exists(shared_dir):
            log_dir = os.path.join(shared_dir, 'logs')
            os.makedirs(log_dir, exist_ok=True)
            
            # Create install log filename with timestamp
            log_filename = f"install_{self.start_time.strftime('%Y%m%d_%H%M%S')}.log"
            self.shared_log_path = os.path.join(log_dir, log_filename)
            
            # Write all buffered logs
            self._write_buffered_logs()
            
    def _write_buffered_logs(self):
        """Write all buffered logs to the shared log file"""
        if not self.shared_log_path:
            return
            
        try:
            with open(self.shared_log_path, 'w') as f:
                # Write install session header
                header = {
                    'install_session': {
                        'start_time': self.start_time.isoformat(),
                        'hostname': os.uname().nodename,
                        'python_version': sys.version.split()[0],
                        'installer_version': '1.0'
                    }
                }
                f.write(json.dumps(header) + '\n')
                
                # Write all buffered log records in JSON format (same as main app)
                for record in self.buffer:
                    log_entry = {
                        'time': record['timestamp'].strftime('%Y-%m-%d %H:%M:%S,%f')[:-3],
                        'logname': 'install.' + record['step'].lower(),
                        'logLevel': record['level'],
                        'message': record['message']
                    }
                    f.write(json.dumps(log_entry) + '\n')
                    
        except Exception as e:
            print(f"Warning: Could not write install log to {self.shared_log_path}: {e}")
    
    def append_log(self, level, step, message):
        """Add a new log entry after shared path is set"""
        self.log(level, step, message)
        
        # If shared path is available, append immediately
        if self.shared_log_path:
            try:
                with open(self.shared_log_path, 'a') as f:
                    log_entry = {
                        'time': datetime.now().strftime('%Y-%m-%d %H:%M:%S,%f')[:-3],
                        'logname': 'install.' + step.lower(),
                        'logLevel': level,
                        'message': message
                    }
                    f.write(json.dumps(log_entry) + '\n')
            except:
                pass  # Don't fail installation if logging fails
    
    def finalize(self, success=True, duration=None):
        """Write final installation status"""
        status = "SUCCESS" if success else "FAILED"
        final_message = f"Installation {status}"
        if duration:
            final_message += f" - Total time: {duration} seconds ({duration//60}m {duration%60}s)"
            
        self.append_log("INFO", "INSTALL", final_message)

# Global logger instance
install_logger = BufferedInstallLogger()

def log_step(step, message, level="INFO"):
    """Log installation step with buffering"""
    install_logger.append_log(level, step, message)

def run_cmd(cmd, capture=False, check=True):
    """Run command with better error handling and optional output capture"""
    try:
        if capture:
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True, check=check)
            return result.stdout.strip()
        else:
            result = subprocess.run(cmd, shell=True, check=check)
            return result.returncode == 0
    except subprocess.CalledProcessError as e:
        log_step("ERROR", f"Command failed: {cmd}")
        log_step("ERROR", f"Error: {e}")
        return False

def run_cmd_with_retry(cmd, capture=False, check=True, retries=3, retry_delay=5, timeout=None):
    """Run command with retry support for flaky network or package-manager steps."""
    for attempt in range(1, retries + 1):
        try:
            if capture:
                result = subprocess.run(
                    cmd,
                    shell=True,
                    capture_output=True,
                    text=True,
                    check=check,
                    timeout=timeout,
                )
                return result.stdout.strip()

            result = subprocess.run(cmd, shell=True, check=check, timeout=timeout)
            return result.returncode == 0
        except subprocess.TimeoutExpired:
            log_step("WARNING", f"Command timed out (attempt {attempt}/{retries}): {cmd}")
        except subprocess.CalledProcessError as e:
            log_step("WARNING", f"Command failed (attempt {attempt}/{retries}): {cmd}")
            log_step("WARNING", f"Error: {e}")

        if attempt < retries:
            time.sleep(retry_delay)

    return False

def wait_for_apt_lock(timeout=300, poll=10):
    """Block until the dpkg/apt frontend lock is free, or raise after timeout seconds."""
    lock_files = [
        "/var/lib/dpkg/lock-frontend",
        "/var/lib/dpkg/lock",
        "/var/cache/apt/archives/lock",
    ]
    deadline = time.time() + timeout
    warned = False
    while time.time() < deadline:
        held = []
        for lf in lock_files:
            result = subprocess.run(
                f"sudo fuser {lf} 2>/dev/null",
                shell=True, capture_output=True, text=True,
            )
            if result.stdout.strip():
                held.append(lf)
        if not held:
            return
        if not warned:
            log_step("PACKAGES", f"Waiting for apt lock (held by another process)...")
            warned = True
        time.sleep(poll)
    raise RuntimeError(
        f"apt/dpkg lock not released within {timeout}s. "
        "Check if another package manager is running."
    )

def recover_package_manager():
    """Try to recover apt/dpkg state after interrupted installs."""
    log_step("PACKAGES", "Attempting package manager recovery...")
    run_cmd("sudo dpkg --configure -a", check=False)
    run_cmd(
        "sudo env DEBIAN_FRONTEND=noninteractive apt-get -f install -y "
        "-o Acquire::Retries=5 -o Dpkg::Use-Pty=0",
        check=False,
    )

def run_apt_command(args, retries=3, timeout=None):
    """Run apt-get with network-friendly defaults and recovery between attempts."""
    wait_for_apt_lock()
    apt_cmd = (
        "sudo env DEBIAN_FRONTEND=noninteractive apt-get "
        "-o Acquire::Retries=5 "
        "-o Acquire::http::Timeout=30 "
        "-o Acquire::https::Timeout=30 "
        "-o Dpkg::Use-Pty=0 "
        f"{args}"
    )

    for attempt in range(1, retries + 1):
        if run_cmd_with_retry(apt_cmd, check=True, retries=1, timeout=timeout):
            return True

        recover_package_manager()
        if attempt < retries:
            log_step("PACKAGES", f"Retrying apt command ({attempt + 1}/{retries})...")
            wait_for_apt_lock()
            time.sleep(5)

    return False

def install_package_group(group_name, packages, retries=3, timeout=None):
    """Install one logical package group with retries and clear progress logging."""
    package_list = " ".join(packages)
    log_step("PACKAGES", f"Installing {group_name} ({len(packages)} packages)...")
    return run_apt_command(
        f"install -y --no-install-recommends --fix-missing {package_list}",
        retries=retries,
        timeout=timeout,
    )

def get_serial():
    """Extract serial from cpuinfo file and return only the second half"""
    try:
        with open('/proc/cpuinfo', 'r') as f:
            for line in f:
                if line.startswith('Serial'):
                    full_serial = line.split(':')[1].strip().lstrip("0")
                    # Return only the second half of the serial for shorter hostname
                    half_length = len(full_serial) // 2
                    return full_serial[half_length:]
    except:
        pass
    return "ERROR000000000"

def detect_model():
    """Detect Raspberry Pi model and return detailed info"""
    try:
        with open('/proc/device-tree/model', 'r') as f:
            full_model = f.read().strip()
        
        # Extract key model info
        model_info = {
            'full_name': full_model,
            'is_pi3': 'Pi 3' in full_model,
            'is_pi4': 'Pi 4' in full_model,
            'is_pi5': 'Pi 5' in full_model,
            'memory_gb': detect_memory_size()
        }
        
        return model_info
    except:
        return {
            'full_name': "Unknown Pi Model",
            'is_pi3': False,
            'is_pi4': False,
            'is_pi5': False,
            'memory_gb': 1
        }

def detect_memory_size():
    """Detect total memory size in GB"""
    try:
        with open('/proc/meminfo', 'r') as f:
            for line in f:
                if line.startswith('MemTotal:'):
                    # Extract memory in KB and convert to GB
                    mem_kb = int(line.split()[1])
                    mem_gb = round(mem_kb / 1024 / 1024)
                    return max(1, mem_gb)  # Minimum 1GB
    except:
        pass
    return 1

def setup_led_dependency():
    """Install rpi_ws281x using apt package detection with pip fallback."""
    log_step("PACKAGES", "Ensuring LED dependency (rpi_ws281x)...")

    if run_cmd("/usr/bin/python3 -c 'import rpi_ws281x'", capture=False, check=False):
        log_step("PACKAGES", "rpi_ws281x already available")
        return True

    apt_candidates = ["python3-rpi-ws281x", "python3-ws281x"]
    for pkg in apt_candidates:
        if run_cmd(f"apt-cache show {pkg} >/dev/null 2>&1", check=False):
            log_step("PACKAGES", f"Installing {pkg} via apt...")
            run_cmd(f"sudo apt-get install -y --no-install-recommends {pkg}", check=False)
            if run_cmd("/usr/bin/python3 -c 'import rpi_ws281x'", capture=False, check=False):
                log_step("PACKAGES", "rpi_ws281x installed successfully")
                return True

    log_step("PACKAGES", "Apt package unavailable, installing build deps for pip fallback...")
    run_cmd("sudo apt-get install -y --no-install-recommends python3-dev build-essential", check=False)

    log_step("PACKAGES", "Trying pip fallback for rpi-ws281x...")
    run_cmd("sudo /usr/bin/python3 -m pip install --break-system-packages rpi-ws281x", check=False)

    if run_cmd("/usr/bin/python3 -c 'import rpi_ws281x'", capture=False, check=False):
        log_step("PACKAGES", "rpi_ws281x installed successfully")
        return True

    log_step("WARNING", "Failed to install rpi_ws281x - LED functionality will be disabled")
    return False

def package_install(with_opencv=False):
    """Install all required packages efficiently"""
    log_step("PACKAGES", "Starting package installation...")
    
    # Detect Pi model for any model-specific adjustments
    model_info = detect_model()
    log_step("PACKAGES", f"Detected: {model_info['full_name']}")
    
    # Check available memory and setup swap if needed
    if model_info['memory_gb'] <= 1:
        log_step("PACKAGES", "Low memory detected - checking swap...")
        swap_size = run_cmd("free -m | awk '/^Swap:/ {print $2}'", capture=True)
        if swap_size and int(swap_size) < 512:
            log_step("PACKAGES", "Setting up temporary swap for installation...")
            run_cmd("sudo dphys-swapfile swapoff", check=False)
            run_cmd("sudo sed -i 's/CONF_SWAPSIZE=.*/CONF_SWAPSIZE=512/' /etc/dphys-swapfile", check=False)
            run_cmd("sudo dphys-swapfile setup", check=False)
            run_cmd("sudo dphys-swapfile swapon", check=False)
    
    # Update package lists
    log_step("PACKAGES", "Updating package lists...")
    if not run_apt_command("update -y", retries=3, timeout=1800):
        log_step("ERROR", "Failed to update package lists")
        return False

    # Install APT packages in staged groups so interrupted runs can resume more cleanly.
    core_packages = [
        "python3-pip", "python3-picamera2", "python3-simplejpeg", "libcamera-apps", "python3-libcamera",
        "python3-lgpio", "python3-rpi.gpio", "python3-numpy",
        "python3-pigpio", "pigpio",
        "gunicorn", "python3-setuptools", "python3-wheel", "python3-dev", "build-essential"
    ]
    media_packages = [
        "ffmpeg",
        "python3-opencv",
        "opencv-data",
    ]

    install_plan = [("core runtime packages", core_packages)]

    # The OpenCV/media stack pulls in most dependencies and is the most sensitive on Pi 3 + slow links.
    if model_info['memory_gb'] <= 1 or model_info['is_pi3']:
        install_plan.extend([
            ("media support", ["ffmpeg"]),
            ("opencv stack", ["python3-opencv", "opencv-data"]),
        ])
    else:
        install_plan.append(("media stack", media_packages))

    for group_name, package_group in install_plan:
        if not install_package_group(group_name, package_group, retries=3, timeout=7200):
            log_step("ERROR", f"Failed to install {group_name}")
            return False
    
    # Keep the ABI-sensitive camera stack under APT ownership. Installing
    # NumPy/OpenCV/simplejpeg with system-wide pip can make Debian's picamera2
    # extensions unloadable after a NumPy ABI upgrade.
    requirements_file = Path(PROJECT_ROOT) / "requirements-pi.txt"
    if not requirements_file.exists():
        log_step("ERROR", f"Requirements file not found: {requirements_file}")
        return False

    log_step("PACKAGES", f"Installing Python packages from {requirements_file}...")
    pip_cmd = f"sudo pip3 install --break-system-packages -r {requirements_file}"
    if not run_cmd_with_retry(pip_cmd, check=False, retries=3, timeout=3600):
        log_step("WARNING", "pip requirements installation reported errors")

    camera_import_check = (
        "/usr/bin/python3 -c "
        "'import numpy, cv2, simplejpeg; from picamera2 import Picamera2; "
        "print(\"Camera Python stack OK\", numpy.__version__, cv2.__version__)'"
    )
    if not run_cmd(camera_import_check, capture=False, check=False):
        log_step(
            "ERROR",
            "Camera Python stack import failed. "
            "Do not mix pip NumPy/OpenCV/simplejpeg with Raspberry Pi OS picamera2 packages.",
        )
        return False

    setup_led_dependency()
    
    return True

def setup_comitup(model_info=None):
    """Setup ComitUp WiFi management - simple version with proper repository"""
    log_step("COMITUP", "Setting up ComitUp WiFi management...")

    if model_info is None:
        model_info = detect_model()
    is_pi5 = bool(model_info.get("is_pi5", False))
    
    # First, configure WiFi country and unblock WiFi
    log_step("COMITUP", "Configuring WiFi country and unblocking WiFi...")
    run_cmd("sudo rfkill unblock wifi")
    
    # Set WiFi country to Sweden (SE) - adjust as needed
    # This can also be set via raspi-config non-interactively
    run_cmd('sudo raspi-config nonint do_wifi_country SE')
    
    # Alternative method if raspi-config doesn't work
    run_cmd('echo "country=SE" | sudo tee -a /etc/wpa_supplicant/wpa_supplicant.conf', check=False)
    
    # Add ComitUp repository
    log_step("COMITUP", "Adding ComitUp repository...")
    comitup_deb = "davesteele-comitup-apt-source_1.3_all.deb"
    if not run_cmd(f"wget -O /tmp/{comitup_deb} https://davesteele.github.io/comitup/deb/{comitup_deb}", check=False):
        if is_pi5:
            log_step(
                "ERROR",
                "Failed to download ComitUp repository package on Raspberry Pi 5. "
                "RPi5 requires the upstream ComitUp build to avoid known NetworkManager compatibility crashes.",
                "ERROR",
            )
            return False
        log_step("WARNING", "Failed to download ComitUp repository - skipping WiFi management setup")
        return False
    
    if not run_cmd(f"sudo dpkg -i /tmp/{comitup_deb}", check=False):
        if is_pi5:
            log_step(
                "ERROR",
                "Failed to install ComitUp external repository package on Raspberry Pi 5. "
                "RPi5 requires the upstream ComitUp build to avoid known NetworkManager compatibility crashes.",
                "ERROR",
            )
            return False
        log_step("WARNING", "Failed to install ComitUp repository")
        return False
    
    # Update package lists and install ComitUp
    log_step("COMITUP", "Installing ComitUp...")
    run_cmd("sudo apt-get update")
    if not run_apt_command("install -y comitup", retries=3, timeout=1800):
        log_step("WARNING", "Failed to install ComitUp - skipping WiFi management setup")
        return False

    if is_pi5:
        # Debian's 1.38 build has a known crash with newer NetworkManager device types
        # on some Pi 5 setups (KeyError: dbus.UInt32(32)). Require upstream fixed build.
        has_required_version = run_cmd(
            "dpkg --compare-versions \"$(dpkg-query -W -f='${Version}' comitup 2>/dev/null)\" ge 1.47.1-1",
            check=False,
        )
        if not has_required_version:
            installed_version = run_cmd(
                "dpkg-query -W -f='${Version}' comitup 2>/dev/null || echo unknown",
                capture=True,
                check=False,
            )
            installed_version = (installed_version or "unknown").strip()
            log_step(
                "ERROR",
                f"Installed ComitUp version on Raspberry Pi 5 is too old ({installed_version}). "
                "Require >= 1.47.1-1 from upstream ComitUp repository.",
                "ERROR",
            )
            return False

    comitup_unit_present = run_cmd(
        "systemctl cat comitup.service >/dev/null 2>&1",
        check=False,
    )
    if not comitup_unit_present:
        log_step("WARNING", "ComitUp package installed but comitup.service unit was not found")
        if is_pi5:
            return False
    
    # Generate dynamic configuration with hostname-based AP name
    log_step("COMITUP", "Creating ComitUp configuration...")
    hostname = get_serial()
    
    comitup_config = f"""#
# Comitup configuration
#

# ap_name - Using hostname for easy identification
#
# This defines the name used for the AP hotspot, and for the ZeroConf
# host name.
#
ap_name: {hostname}-comitup

# ap_password
#
# If an ap_password is defined, then the AP hotspot is configured with 
# "infrastructure WPA-psk" authentication, requiring this password
# to connect. The password must be between 8 and 63 characters. You
# should reboot after changing this value.
#
# ap_password: supersecretpassword

# primary_wifi_device
#
# By default, the first wifi device returned by NetworkManager is used as
# the primary wifi device. This allows you to override this choice.
# The primary device is used to spawn the access point.
#
primary_wifi_device: wlan0

# Enable GPIO nuke button functionality
# DISABLED to prevent GPIO conflicts with camera controller
# This prevents "Failed to add edge detection" errors
enable_nuke: 0
"""
    
    # Write the dynamic configuration
    with open('/tmp/comitup.conf', 'w') as f:
        f.write(comitup_config)
    run_cmd("sudo mv /tmp/comitup.conf /etc/comitup.conf")
    run_cmd("sudo chown root:root /etc/comitup.conf")
    run_cmd("sudo chmod 644 /etc/comitup.conf")
    
    # Enable the service (don't force start - let it start when needed)
    log_step("COMITUP", "Enabling ComitUp service...")
    condition_script = f"{PROJECT_ROOT}/Services/comitup_no_network_condition.sh"
    if os.path.exists(condition_script):
        run_cmd(f"sudo chmod +x {condition_script}", check=False)
        run_cmd("sudo mkdir -p /etc/systemd/system/comitup.service.d", check=False)
        dropin = """[Unit]
    After=NetworkManager-wait-online.service
    Wants=NetworkManager-wait-online.service

    [Service]
ExecCondition=
ExecCondition=/bin/bash /home/pi/PyRpiCamController/Services/comitup_no_network_condition.sh
"""
        with open('/tmp/10-no-real-network.conf', 'w', encoding='utf-8') as f:
            f.write(dropin)
        run_cmd("sudo mv /tmp/10-no-real-network.conf /etc/systemd/system/comitup.service.d/10-no-real-network.conf", check=False)
        run_cmd("sudo chown root:root /etc/systemd/system/comitup.service.d/10-no-real-network.conf", check=False)
        run_cmd("sudo chmod 644 /etc/systemd/system/comitup.service.d/10-no-real-network.conf", check=False)
        run_cmd("sudo systemctl daemon-reload", check=False)
    else:
        log_step("WARNING", f"ComitUp network condition script not found: {condition_script}")

    run_cmd("sudo systemctl enable comitup")
    
    # Ensure network-online.target works properly for NetworkManager-managed systems
    log_step("COMITUP", "Configuring network wait services...")
    run_cmd("sudo systemctl enable NetworkManager-wait-online.service", check=False)
    run_cmd("sudo systemctl disable systemd-networkd-wait-online.service", check=False)
    
    log_step("COMITUP", "ComitUp setup completed - WiFi unblocked and will start when no network is available")
    return True


def disable_comitup_services():
    """Disable ComitUp services for wired/PoE deployments."""
    log_step("COMITUP", "Disabling ComitUp services (default PoE/wired mode)...")

    run_cmd("sudo systemctl disable --now comitup.service", check=False)
    run_cmd("sudo systemctl disable --now comitup-web.service", check=False)
    run_cmd("sudo systemctl mask comitup.service", check=False)
    run_cmd("sudo systemctl mask comitup-web.service", check=False)
    run_cmd("sudo systemctl reset-failed comitup.service", check=False)
    run_cmd("sudo systemctl reset-failed comitup-web.service", check=False)
    run_cmd("sudo rm -rf /etc/systemd/system/comitup.service.d", check=False)
    run_cmd("sudo systemctl daemon-reload", check=False)

    log_step("COMITUP", "ComitUp services disabled")
    return True

def setup_os_security_updates():
    """Configure unattended OS security updates for production devices."""
    log_step("SECURITY", "Configuring unattended OS security updates...")

    if not run_apt_command("install -y unattended-upgrades apt-listchanges", retries=3, timeout=1800):
        log_step("WARNING", "Failed to install unattended-upgrades packages")
        return False

    auto_upgrades_conf = """APT::Periodic::Update-Package-Lists \"1\";
APT::Periodic::Download-Upgradeable-Packages \"1\";
APT::Periodic::Unattended-Upgrade \"1\";
APT::Periodic::AutocleanInterval \"7\";
"""

    unattended_conf = """Unattended-Upgrade::Origins-Pattern {
        \"origin=Debian,codename=${distro_codename}-security,label=Debian-Security\";
        \"origin=Raspberry Pi Foundation,codename=${distro_codename},label=Raspberry Pi Foundation\";
        \"origin=Raspbian,codename=${distro_codename},label=Raspbian\";
};

Unattended-Upgrade::Package-Blacklist {
};

Unattended-Upgrade::Remove-Unused-Dependencies \"true\";
Unattended-Upgrade::Automatic-Reboot \"false\";
Unattended-Upgrade::Automatic-Reboot-Time \"03:30\";
Unattended-Upgrade::SyslogEnable \"true\";
"""

    with open('/tmp/20auto-upgrades', 'w', encoding='utf-8') as f:
        f.write(auto_upgrades_conf)
    with open('/tmp/52camcontroller-unattended-upgrades', 'w', encoding='utf-8') as f:
        f.write(unattended_conf)

    run_cmd("sudo mv /tmp/20auto-upgrades /etc/apt/apt.conf.d/20auto-upgrades")
    run_cmd("sudo mv /tmp/52camcontroller-unattended-upgrades /etc/apt/apt.conf.d/52camcontroller-unattended-upgrades")
    run_cmd("sudo chown root:root /etc/apt/apt.conf.d/20auto-upgrades /etc/apt/apt.conf.d/52camcontroller-unattended-upgrades")
    run_cmd("sudo chmod 644 /etc/apt/apt.conf.d/20auto-upgrades /etc/apt/apt.conf.d/52camcontroller-unattended-upgrades")

    run_cmd("sudo systemctl enable apt-daily.timer apt-daily-upgrade.timer", check=False)
    run_cmd("sudo systemctl restart apt-daily.timer apt-daily-upgrade.timer", check=False)
    run_cmd("sudo systemctl enable unattended-upgrades.service", check=False)
    run_cmd("sudo systemctl restart unattended-upgrades.service", check=False)

    log_step("SECURITY", "Unattended OS security updates configured")
    return True

def setup_directories():
    """Create all needed directories"""
    log_step("DIRS", "Creating directory structure...")
    
    directories = [
        "/home/pi/shared",
        "/home/pi/shared/images", 
        "/home/pi/shared/logs",
        "/home/pi/ota",
        "/home/pi/ota/commands",
    ]
    
    for directory in directories:
        os.makedirs(directory, exist_ok=True)
        if directory.startswith("/home/pi/shared"):
            os.chmod(directory, 0o777)
        else:
            os.chmod(directory, 0o755)
    
    run_cmd("sudo chown -R pi:pi /home/pi/shared")
    run_cmd("sudo chown -R pi:pi /home/pi/ota")
    run_cmd("sudo chmod 775 /home/pi/ota/commands", check=False)
    
    # Initialize install logging to shared directory now that it exists
    install_logger.set_shared_path("/home/pi/shared")
    log_step("DIRS", "Directory structure created and logging initialized")

def load_local_smb_credentials(path):
    """Read test credentials only when OTA has explicitly been disabled."""
    settings_path = Path(PROJECT_ROOT) / "Settings" / "user_settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    if not isinstance(settings, dict) or settings.get("OtaEnable") is not False:
        raise ValueError("Local SMB credentials require OTA to be explicitly disabled")

    path = Path(path)
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Local SMB credentials file must be private (mode 600)")
    credentials = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(credentials, dict)
        or not isinstance(credentials.get("username"), str)
        or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", credentials["username"])
        or not isinstance(credentials.get("password"), str)
        or not re.fullmatch(r"[A-Za-z0-9]+", credentials["password"])
    ):
        raise ValueError("Invalid local SMB credentials file")
    return credentials


def setup_samba(local_credentials=None):
    """Setup Samba file sharing"""
    log_step("SAMBA", "Setting up Samba file sharing...")

    hostname = get_serial()
    if local_credentials is None:
        smb_username = f"{hostname}_admin"
        password_chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        smb_password = "".join(secrets.choice(password_chars) for _ in range(8))
    else:
        smb_username = local_credentials["username"]
        smb_password = local_credentials["password"]

    # Install Samba packages using the apt recovery/retry path to survive transient dpkg locks.
    samba_packages = [
        "samba",
        "samba-common",
        "samba-common-bin",
        "smbclient",
        "avahi-daemon",
        "libnss-mdns",
        "avahi-utils",
    ]
    if not install_package_group("Samba packages", samba_packages, retries=5, timeout=3600):
        log_step("WARNING", "Samba packages failed to install")
        return False

    # wsdd improves SMB discovery on modern Windows systems when available.
    if not run_apt_command("install -y --no-install-recommends wsdd", retries=5, timeout=1800):
        log_step("WARNING", "wsdd install failed - SMB discovery may be limited")

    # Ensure dedicated SMB user exists (new installs only, no guest access).
    user_exists = run_cmd(f"id -u '{smb_username}' >/dev/null 2>&1", check=False)
    if not user_exists:
        run_cmd(
            f"sudo useradd --no-create-home --shell /usr/sbin/nologin --user-group '{smb_username}'",
            check=False,
        )

    # Configure Samba credentials for the device user.
    result = subprocess.run(
        ["sudo", "smbpasswd", "-a", "-s", smb_username],
        input=f"{smb_password}\n{smb_password}\n",
        text=True,
        check=False,
    )
    if result.returncode != 0:
        log_step("WARNING", "Failed to create Samba user credentials")
        return False
    run_cmd(f"sudo smbpasswd -e '{smb_username}'", check=False)

    smb_config_text = f"""[global]
   workgroup = WORKGROUP
   server string = Camera File Share
   security = user
   map to guest = Never
   name resolve order = bcast host lmhosts wins
   wins support = yes
   local master = yes
   domain master = yes
   preferred master = yes
   os level = 65
   disable spoolss = yes
   load printers = no
   printing = bsd
   printcap name = /dev/null
   min protocol = SMB3_11
   server min protocol = SMB3_11
   client min protocol = SMB3_11
   unix extensions = no
   smb encrypt = required
   server signing = required
   ntlm auth = ntlmv2-only
   restrict anonymous = 2

   netbios name = {hostname[:15]}
   netbios aliases =
   browse list = yes
   enhanced browsing = yes

[shared]
   comment = Shared Files
   path = /home/pi/shared
   guest ok = no
   public = no
   browseable = yes
   writable = yes
   read only = no
   valid users = {smb_username}
   force user = pi
   force group = pi
   create mask = 0664
   directory mask = 0775
   force create mode = 0664
   force directory mode = 0775
   delete readonly = yes
   inherit permissions = no
   inherit owner = yes
   follow symlinks = no
   wide links = no
"""

    generated_conf = Path("/tmp/pycam_smb.conf")
    generated_conf.write_text(smb_config_text)
    run_cmd("sudo mkdir -p /etc/samba", check=False)
    if not run_cmd(f"sudo cp '{generated_conf}' /etc/samba/smb.conf", check=False):
        log_step("WARNING", "Failed to install generated Samba configuration")
        return False
    log_step("SAMBA", "Samba configuration installed (encrypted SMB3, authenticated)")
    
    # Install SMB service advertisement for better network discovery
    avahi_smb_source = f"{PROJECT_ROOT}/Services/avahi-smb.service"
    if os.path.exists(avahi_smb_source):
        run_cmd("sudo mkdir -p /etc/avahi/services")
        run_cmd(f"sudo cp {avahi_smb_source} /etc/avahi/services/smb.service")
        log_step("SAMBA", "SMB service advertisement installed")
    else:
        log_step("WARNING", "Avahi SMB service file not found")
    
    # Enable and start Samba services
    run_cmd("sudo systemctl enable smbd nmbd avahi-daemon", check=False)
    run_cmd("sudo systemctl restart smbd nmbd avahi-daemon", check=False)
    run_cmd("sudo systemctl enable wsdd", check=False)
    run_cmd("sudo systemctl restart wsdd", check=False)
    
    # Ensure proper permissions on shared directory for authenticated SMB access.
    log_step("SAMBA", "Setting permissions for authenticated SMB access...")
    run_cmd("sudo chown -R pi:pi /home/pi/shared", check=False)
    run_cmd("sudo find /home/pi/shared -type d -exec chmod 775 {} +", check=False)
    run_cmd("sudo find /home/pi/shared -type f -exec chmod 664 {} +", check=False)

    # Save credentials for operator/sticker printing.
    creds_text = (
        f"Device: {hostname}\n"
        f"SMB Share: \\\\{hostname}.local\\shared\n"
        f"Username: {smb_username}\n"
        f"Password: {smb_password}\n"
        f"IP Share: \\\\{hostname}\\shared\n"
    )
    creds_env = (
        f"SMB_HOSTNAME={hostname}\n"
        f"SMB_USERNAME={smb_username}\n"
        f"SMB_PASSWORD={smb_password}\n"
        f"SMB_SHARE=shared\n"
    )

    with tempfile.TemporaryDirectory(prefix="pycam-smb-") as temp_dir:
        for filename, contents in (
            ("smb_credentials.txt", creds_text),
            ("smb_credentials.env", creds_env),
        ):
            credentials_path = Path(temp_dir) / filename
            credentials_path.write_text(contents)
            if not run_cmd(
                f"sudo install -m 600 -o pi -g pi '{credentials_path}' "
                f"'/home/pi/shared/{filename}'",
                check=False,
            ):
                log_step("WARNING", f"Failed to save {filename}")
                return False
    
    return {
        "hostname": hostname,
        "username": smb_username,
        "password": smb_password,
        "share": "shared",
        "credentials_file": "/home/pi/shared/smb_credentials.txt",
    }

def setup_camera_boot_config():
    """Ensure gpu_mem is sufficient for PiCam3 DMA allocation."""
    log_step("CAMERA", "Checking GPU memory allocation...")

    config_paths = ["/boot/firmware/config.txt", "/boot/config.txt"]
    config_path = next((p for p in config_paths if os.path.exists(p)), None)
    if not config_path:
        log_step("WARNING", "Boot config not found - gpu_mem not set")
        return

    existing = run_cmd(f"grep -E '^gpu_mem' {config_path} || true", capture=True, check=False)
    if existing:
        log_step("CAMERA", f"gpu_mem already set ({existing.strip()}) - skipping")
    else:
        run_cmd(f"sudo sed -i '/\\[all\\]/a gpu_mem=256' {config_path}")
        log_step("CAMERA", "gpu_mem=256 added to boot config (reboot required)")


def _read_hwconfig_light_profile():
    """Read Light and DS18B20 profile values from generated hwconfig.py."""
    hwconfig_path = Path(PROJECT_ROOT) / "CamController" / "hwconfig.py"
    if not hwconfig_path.exists():
        return {"lightbox_enabled": None, "light_gpio": None, "ds18b20_pin": None}

    try:
        text = hwconfig_path.read_text(encoding="utf-8")
    except OSError:
        return {"lightbox_enabled": None, "light_gpio": None, "ds18b20_pin": None}

    lightbox_match = re.search(r'"LightBox"\s*:\s*(True|False)', text)
    light_gpio_match = re.search(r'"lightcontrolgpio"\s*:\s*(None|-?\d+)', text)
    ds18b20_pin_match = re.search(r'"ds18b20pin"\s*:\s*(None|-?\d+)', text)

    lightbox_enabled = None
    if lightbox_match:
        lightbox_enabled = lightbox_match.group(1) == "True"

    light_gpio = None
    if light_gpio_match:
        raw_gpio = light_gpio_match.group(1)
        if raw_gpio != "None":
            try:
                light_gpio = int(raw_gpio)
            except ValueError:
                light_gpio = None

    ds18b20_pin = None
    if ds18b20_pin_match:
        raw_pin = ds18b20_pin_match.group(1)
        if raw_pin != "None":
            try:
                ds18b20_pin = int(raw_pin)
            except ValueError:
                ds18b20_pin = None

    return {
        "lightbox_enabled": lightbox_enabled,
        "light_gpio": light_gpio,
        "ds18b20_pin": ds18b20_pin,
    }


def setup_rpi5_light_pwm_overlay(model_info, lightbox_enabled, light_gpio):
    """Ensure Pi 5 LightBox PWM pin is mapped for hardware PWM via overlay."""
    if not model_info.get("is_pi5"):
        log_step("PWM", "Skipping Pi 5 PWM overlay (not a Raspberry Pi 5)")
        return False

    if lightbox_enabled is False:
        log_step("PWM", "Skipping Pi 5 PWM overlay (LightBox disabled in hwconfig)")
        return False

    if light_gpio is None:
        log_step("PWM", "Skipping Pi 5 PWM overlay (lightcontrolgpio is not set)")
        return False

    pwm_pin_map = {
        12: 0,
        13: 0,
        18: 2,
        19: 2,
    }

    if light_gpio not in pwm_pin_map:
        log_step(
            "WARNING",
            f"Pi 5 Light GPIO {light_gpio} is not a supported hardware PWM pin. "
            "Supported BCM pins: 12, 13, 18, 19",
        )
        return False

    config_paths = ["/boot/firmware/config.txt", "/boot/config.txt"]
    config_path = next((p for p in config_paths if os.path.exists(p)), None)
    if not config_path:
        log_step("WARNING", "Boot config file not found - Pi 5 PWM overlay not set")
        return False

    func = pwm_pin_map[light_gpio]
    overlay_line = f"dtoverlay=pwm,pin={light_gpio},func={func}"

    existing_exact = run_cmd(
        f"grep -Fx '{overlay_line}' {config_path} || true",
        capture=True,
        check=False,
    )
    if existing_exact:
        log_step("PWM", f"Pi 5 hardware PWM overlay already present ({overlay_line})")
    else:
        run_cmd(f"echo '{overlay_line}' | sudo tee -a {config_path} >/dev/null")
        log_step("PWM", f"Added Pi 5 hardware PWM overlay: {overlay_line} (reboot required)")

    audio_enabled = run_cmd(
        f"grep -E '^\\s*dtparam=audio=on\\s*$' {config_path} || true",
        capture=True,
        check=False,
    )
    if audio_enabled:
        log_step(
            "PWM",
            "Note: dtparam=audio=on is enabled. If PWM output conflicts, set dtparam=audio=off.",
        )

    return True


def setup_ds18b20_hardware(ds18b20_pin=4):
    """Configure DS18B20 1-wire temperature sensor hardware support"""
    log_step("DS18B20", "Configuring DS18B20 temperature sensor hardware...")
    
    if ds18b20_pin is None:
        log_step("DS18B20", "Skipping DS18B20 boot overlay setup (ds18b20pin is None in hwconfig)")
        return False

    try:
        ds18b20_pin = int(ds18b20_pin)
    except (TypeError, ValueError):
        log_step("WARNING", f"Invalid DS18B20 GPIO pin '{ds18b20_pin}', falling back to GPIO 4")
        ds18b20_pin = 4
    
    # Determine config file path (Bookworm vs older versions)
    config_paths = ["/boot/firmware/config.txt", "/boot/config.txt"]
    config_path = None
    
    for path in config_paths:
        if os.path.exists(path):
            config_path = path
            break
    
    if not config_path:
        log_step("WARNING", "Boot config file not found - DS18B20 configuration skipped")
        return False
    
    log_step("DS18B20", f"Using config file: {config_path}")
    
    target_overlay = f"dtoverlay=w1-gpio,gpiopin={ds18b20_pin}"

    # Check if DS18B20 overlay is already configured to target pin
    existing_target = run_cmd(
        f"grep -E '^\\s*{target_overlay}\\s*$' {config_path} || true",
        capture=True,
        check=False,
    )

    if existing_target:
        log_step("DS18B20", f"1-wire overlay already configured ({target_overlay})")
    else:
        # Remove any pre-existing w1-gpio lines to avoid duplicate/ambiguous overlays
        run_cmd(f"sudo sed -i '/^\\s*dtoverlay=w1-gpio/d' {config_path}", check=False)

        log_step("DS18B20", f"Setting 1-wire overlay to GPIO {ds18b20_pin}...")
        overlay_config = f"\\n# DS18B20 Temperature Sensor (GPIO {ds18b20_pin})\\n{target_overlay}\\n"
        run_cmd(f"echo '{overlay_config}' | sudo tee -a {config_path} >/dev/null")
        log_step("DS18B20", f"1-wire overlay configured: {target_overlay}")
    
    # Configure required kernel modules
    modules_file = "/etc/modules"
    required_modules = ["w1-gpio", "w1-therm"]
    
    log_step("DS18B20", "Configuring kernel modules...")
    
    for module in required_modules:
        # Check if module is already configured
        existing_module = run_cmd(f"grep -E '^{module}\\\\s*$' {modules_file} || true", capture=True, check=False)
        
        if existing_module:
            log_step("DS18B20", f"Module {module} already configured")
        else:
            log_step("DS18B20", f"Adding {module} to {modules_file}")
            run_cmd(f"echo '{module}' | sudo tee -a {modules_file} >/dev/null")
    
    log_step("DS18B20", "DS18B20 hardware configuration complete")
    log_step("DS18B20", "Note: Reboot required to activate 1-wire interface")
    
    return True

def setup_services(model_info=None, comitup_enabled=False):
    """Setup all systemd services"""
    log_step("SERVICES", "Setting up system services...")

    if model_info is None:
        model_info = detect_model()
    is_pi5 = bool(model_info.get("is_pi5", False))

    self_heal_script = f"{PROJECT_ROOT}/Services/self_heal_shared.sh"
    if os.path.exists(self_heal_script):
        run_cmd(f"sudo chmod +x {self_heal_script}", check=False)
    else:
        log_step("WARNING", f"Self-heal script not found: {self_heal_script}")

    wait_network_script = f"{PROJECT_ROOT}/Services/wait_for_real_network.sh"
    if os.path.exists(wait_network_script):
        run_cmd(f"sudo chmod +x {wait_network_script}", check=False)
    else:
        log_step("WARNING", f"Network wait script not found: {wait_network_script}")

    if comitup_enabled:
        comitup_condition_script = f"{PROJECT_ROOT}/Services/comitup_no_network_condition.sh"
        if os.path.exists(comitup_condition_script):
            run_cmd(f"sudo chmod +x {comitup_condition_script}", check=False)
        else:
            log_step("WARNING", f"ComitUp condition script not found: {comitup_condition_script}")
    
    services = [
        ("camcontroller.service", "Services/camcontroller.service"),
        ("camcontroller-web.service", "Services/camcontroller-web.service"),
        ("camcontroller-update.service", "Services/camcontroller-update.service"),
    ]
    
    for service_name, service_path in services:
        source_path = f"{PROJECT_ROOT}/{service_path}"
        if os.path.exists(source_path):
            log_step("SERVICES", f"Installing {service_name}...")
            run_cmd(f"sudo cp {source_path} /etc/systemd/system/")
            run_cmd(f"sudo systemctl enable {service_name}")
        else:
            log_step("WARNING", f"Service file not found: {source_path}")
    
    # Reload systemd daemon
    run_cmd("sudo systemctl daemon-reload")
    
    # Restart web service to apply new configuration
    run_cmd("sudo systemctl restart camcontroller-web.service", check=False)
    run_cmd("sudo systemctl restart camcontroller-update.service", check=False)

    if is_pi5:
        log_step("SERVICES", "Pi 5 detected - skipping pigpiod service enable/restart")
        run_cmd("sudo systemctl disable --now pigpiod", check=False)

        run_cmd("sudo mkdir -p /etc/systemd/system/camcontroller.service.d", check=False)
        pi5_env_dropin = """[Service]
Environment=PYCAM_PI5_SYSFS_PWM=1
"""
        with open('/tmp/30-pi5-sysfs-pwm.conf', 'w', encoding='utf-8') as f:
            f.write(pi5_env_dropin)
        run_cmd(
            "sudo mv /tmp/30-pi5-sysfs-pwm.conf /etc/systemd/system/camcontroller.service.d/30-pi5-sysfs-pwm.conf",
            check=False,
        )
        run_cmd(
            "sudo chown root:root /etc/systemd/system/camcontroller.service.d/30-pi5-sysfs-pwm.conf",
            check=False,
        )
        run_cmd(
            "sudo chmod 644 /etc/systemd/system/camcontroller.service.d/30-pi5-sysfs-pwm.conf",
            check=False,
        )

        run_cmd(
            f"sudo sed -i '/pigpiod.service/d' {PROJECT_ROOT}/Services/camcontroller.service",
            check=False,
        )
        run_cmd(
            "sudo sed -i '/pigpiod.service/d' /etc/systemd/system/camcontroller.service",
            check=False,
        )
        run_cmd("sudo rm -f /etc/systemd/system/camcontroller.service.d/20-pi5-no-pigpiod.conf", check=False)
        run_cmd("sudo systemctl daemon-reload", check=False)
    else:
        run_cmd("sudo rm -f /etc/systemd/system/camcontroller.service.d/30-pi5-sysfs-pwm.conf", check=False)
        run_cmd("sudo rm -f /etc/systemd/system/camcontroller.service.d/20-pi5-no-pigpiod.conf", check=False)
        run_cmd("sudo systemctl daemon-reload", check=False)

        # Enable pigpio daemon for stable hardware PWM on supported GPIO pins.
        run_cmd("sudo systemctl enable pigpiod", check=False)
        run_cmd("sudo systemctl restart pigpiod", check=False)

def sync_hostname_in_hosts(hostname):
    """Ensure /etc/hosts contains a local mapping for the configured hostname."""
    log_step("HOSTNAME", f"Syncing /etc/hosts mapping for {hostname}...")

    # Keep a backup for recovery if the hosts update fails.
    run_cmd("sudo cp /etc/hosts /etc/hosts.bak", check=False)

    existing_entry = run_cmd("grep -E '^127\\.0\\.1\\.1[[:space:]]+' /etc/hosts | head -n1", capture=True, check=False)
    if existing_entry:
        run_cmd(f"sudo sed -i 's/^127\\.0\\.1\\.1[[:space:]]\+.*/127.0.1.1 {hostname}/' /etc/hosts", check=False)
    else:
        run_cmd(f"echo '127.0.1.1 {hostname}' | sudo tee -a /etc/hosts >/dev/null", check=False)

    resolved = run_cmd(f"getent hosts {hostname}", capture=True, check=False)
    if resolved:
        log_step("HOSTNAME", f"Host resolution OK: {resolved}")
    else:
        log_step("WARNING", f"Hostname {hostname} not resolvable via /etc/hosts")


def detect_rpi_board_name(model_info):
    """Map detected runtime model to hwconfig RpiBoard value."""
    model_name = model_info.get("full_name", "").lower()
    if "raspberry pi 5" in model_name:
        return "Rpi5"
    if "raspberry pi 4" in model_name:
        return "Rpi4"
    if "raspberry pi 3 model b plus" in model_name:
        return "Rpi3B+"
    if "raspberry pi 3 model b" in model_name:
        return "Rpi3B"
    if "raspberry pi zero 2" in model_name:
        return "RpiZero2"
    if "raspberry pi zero" in model_name:
        return "RpiZero"
    return "Unknown"


def prompt_bool(prompt_text, default_value, interactive):
    """Prompt for a yes/no value with default fallback."""
    if not interactive:
        return default_value

    default_suffix = "Y/n" if default_value else "y/N"
    answer = input(f"{prompt_text} [{default_suffix}]: ").strip().lower()
    if answer == "":
        return default_value
    return answer in ("y", "yes", "1", "true")


def prompt_int(prompt_text, default_value, interactive, allow_none=False):
    """Prompt for integer value with default fallback."""
    if not interactive:
        return default_value

    default_text = "None" if default_value is None else str(default_value)
    while True:
        answer = input(f"{prompt_text} [{default_text}]: ").strip()
        if answer == "":
            return default_value
        if allow_none and answer.lower() in ("none", "null"):
            return None
        try:
            return int(answer)
        except ValueError:
            print("Please enter a valid number")


def prompt_choice(prompt_text, options, default_value, interactive):
    """Prompt for value from a finite set with default fallback."""
    if not interactive:
        return default_value

    option_text = "/".join(options)
    while True:
        answer = input(f"{prompt_text} ({option_text}) [{default_value}]: ").strip()
        if answer == "":
            return default_value
        if answer in options:
            return answer
        print(f"Please choose one of: {option_text}")


def normalize_cam_interface(value, default=0):
    """Normalize camera interface index to a non-negative integer."""
    if value is None:
        return default
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        return default
    return normalized if normalized >= 0 else default


def configure_hwconfig(interactive=True, cam_interface=None):
    """Generate device-unique hwconfig.py from template with prompts/defaults."""
    template_path = Path(PROJECT_ROOT) / "CamController" / "hwconfig.template.py"
    output_path = Path(PROJECT_ROOT) / "CamController" / "hwconfig.py"

    if not template_path.exists():
        log_step("WARNING", f"hwconfig template not found: {template_path}")
        return False

    model_info = detect_model()
    detected_board = detect_rpi_board_name(model_info)

    default_cam = "PiCam3"
    default_lightbox = True
    default_display_enabled = False
    default_ds18b20_enabled = True

    if interactive:
        print("\nHardware profile setup (device-unique)")
        print(f"Detected board: {detected_board}")
        print(f"Detected memory: {model_info.get('memory_gb', 1)}GB")

    product_type = "Kupspan"
    hardware_version = None
    if interactive:
        product_type = input("Product type [Kupspan]: ").strip() or product_type
        hardware_version = input("Hardware version (leave blank if unknown): ").strip() or None

    default_cam_interface = normalize_cam_interface(cam_interface, default=0)
    if interactive and cam_interface is None and detected_board == "Rpi5":
        default_cam_interface = prompt_int(
            "Camera interface index (RPi5 CSI port)",
            default_cam_interface,
            interactive,
        )
        default_cam_interface = normalize_cam_interface(default_cam_interface, default=0)

    cam_chip = prompt_choice(
        "Camera module",
        ["PiCam2", "PiCamHQ", "PiCam3", "WebCam"],
        default_cam,
        interactive,
    )
    lightbox_enabled = prompt_bool("Enable LightBox", default_lightbox, interactive)
    light_gpio = prompt_int("Light control GPIO", 18 if lightbox_enabled else None, interactive, allow_none=True)

    display_enabled = prompt_bool("Enable status LED display", default_display_enabled, interactive)
    display_gpio = prompt_int("Display control GPIO", 18 if display_enabled else None, interactive, allow_none=True)
    display_size = prompt_int("Display LED count", 1 if display_enabled else 0, interactive)

    ds18b20_enabled = prompt_bool("Enable DS18B20 temperature sensor", default_ds18b20_enabled, interactive)
    ds18b20_pin = prompt_int("DS18B20 GPIO", 4 if ds18b20_enabled else None, interactive, allow_none=True)

    description = f"{detected_board} with {cam_chip}" + (" and lightbox" if lightbox_enabled else "")

    template_text = template_path.read_text()
    replacements = {
        "{{DESCRIPTION}}": description,
        "{{PRODUCT_TYPE}}": repr(product_type),
        "{{HARDWARE_VERSION}}": repr(hardware_version),
        "{{RPI_BOARD}}": detected_board,
        "{{CAM_CHIP}}": cam_chip,
        "{{CAM_INTERFACE}}": str(default_cam_interface),
        "{{LIGHTBOX}}": "True" if lightbox_enabled else "False",
        "{{LIGHT_GPIO}}": "None" if light_gpio is None else str(light_gpio),
        "{{DISPLAY_GPIO}}": "None" if display_gpio is None else str(display_gpio),
        "{{DISPLAY_SIZE}}": str(max(0, display_size)),
        "{{DS18B20_PIN}}": "None" if ds18b20_pin is None else str(ds18b20_pin),
    }

    rendered = template_text
    for marker, value in replacements.items():
        rendered = rendered.replace(marker, value)

    if output_path.exists():
        backup_path = output_path.with_suffix(".py.bak")
        shutil.copy2(output_path, backup_path)
        log_step("HWCONFIG", f"Backed up existing hwconfig to {backup_path}")

    output_path.write_text(rendered)
    log_step("HWCONFIG", f"Generated device hwconfig: {output_path}")
    return {
        "success": True,
        "lightbox_enabled": lightbox_enabled,
        "light_gpio": light_gpio,
        "ds18b20_pin": ds18b20_pin,
    }


def main():
    """Main installation routine"""
    start_time = time.time()
    
    # Initialize logging before anything else
    install_logger.log("INFO", "INSTALL", "Starting PyRpiCamController installation")
    
    parser = argparse.ArgumentParser(description="Install PyRpiCamController on Raspberry Pi")
    parser.add_argument(
        "--with-opencv",
        action="store_true",
        help="(Deprecated - OpenCV is now always installed)",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Use defaults for device-unique hwconfig generation without prompts",
    )
    parser.add_argument(
        "--skip-hwconfig",
        action="store_true",
        help="Skip hwconfig generation step",
    )
    parser.add_argument(
        "--cam-interface",
        type=int,
        help="Picamera2 camera interface index to store in hwconfig (e.g. 0 or 1 on Raspberry Pi 5)",
    )
    parser.add_argument(
        "--enable-comitup",
        action="store_true",
        help="Enable ComitUp WiFi onboarding services (disabled by default for PoE/wired installs)",
    )
    parser.add_argument(
        "--local-smb-credentials",
        help="Private credentials file for local testing with OTA disabled",
    )
    args = parser.parse_args()

    local_smb_credentials = None
    if args.local_smb_credentials:
        try:
            local_smb_credentials = load_local_smb_credentials(args.local_smb_credentials)
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot use local SMB credentials: {exc}")

    print("=" * 60)
    print("PyRpiCamController - Installation")
    print("OpenCV install: enabled (required)")
    print(f"ComitUp setup: {'enabled' if args.enable_comitup else 'disabled (default)'}")
    print("Samba setup: enabled")
    print("=" * 60)
    
    # Detect Pi model
    model_info = detect_model()
    install_logger.log("INFO", "SYSTEM", f"Pi Model: {model_info['full_name']}")
    install_logger.log("INFO", "SYSTEM", f"Memory: {model_info['memory_gb']}GB")
    install_logger.log("INFO", "SYSTEM", f"Serial: {get_serial()}")
    print(f"Pi Model: {model_info['full_name']}")
    print(f"Memory: {model_info['memory_gb']}GB")
    print(f"Serial: {get_serial()}")
    print("=" * 60)
    
    try:
        # Pre-flight checks
        log_step("CHECK", "Verifying project deployment...")
        
        if not os.path.exists(PROJECT_ROOT):
            error_msg = f"Project not found at {PROJECT_ROOT}"
            install_logger.log("ERROR", "CHECK", error_msg)
            print(f"ERROR: {error_msg}")
            print("Please deploy the project first:")
            print(f"git clone https://github.com/teddycool/PyRpiCamController.git {PROJECT_ROOT}")
            sys.exit(1)
        
        required_dirs = ["CamController", "Settings", "WebGui", "Services"]
        for dir_name in required_dirs:
            if not os.path.exists(f"{PROJECT_ROOT}/{dir_name}"):
                error_msg = f"Required directory missing: {dir_name}"
                install_logger.log("ERROR", "CHECK", error_msg)
                print(f"ERROR: {error_msg}")
                sys.exit(1)
        
        log_step("CHECK", "Project deployment verified ✓")
        
        # Package installation
        if not package_install(with_opencv=args.with_opencv):
            log_step("ERROR", "Package installation failed!", "ERROR")
            sys.exit(1)
        
        # Optional ComitUp setup (WiFi onboarding)
        if args.enable_comitup:
            comitup_ok = setup_comitup(model_info=model_info)
            if not comitup_ok and model_info.get("is_pi5"):
                log_step(
                    "ERROR",
                    "ComitUp setup failed on Raspberry Pi 5. "
                    "Aborting install because --enable-comitup was explicitly requested.",
                    "ERROR",
                )
                sys.exit(1)
        else:
            disable_comitup_services()

        # OS security patching (unattended-upgrades)
        setup_os_security_updates()
        
        # Directory structure
        setup_directories()
        
        # Samba setup
        smb_credentials = setup_samba(local_smb_credentials)
        if local_smb_credentials is not None and not smb_credentials:
            raise RuntimeError("Failed to configure local Samba credentials")
        
        # Generate device-unique hardware config from template
        hwconfig_profile = None
        if args.skip_hwconfig:
            log_step("HWCONFIG", "Skipping hwconfig generation (--skip-hwconfig)")
            hwconfig_profile = _read_hwconfig_light_profile()
            if hwconfig_profile["lightbox_enabled"] is None and hwconfig_profile["light_gpio"] is None:
                log_step("HWCONFIG", "No existing hwconfig.py found to infer Light PWM pin")
        else:
            hwconfig_profile = configure_hwconfig(
                interactive=(not args.non_interactive and sys.stdin.isatty()),
                cam_interface=args.cam_interface,
            )

        # GPU memory for camera DMA allocation
        setup_camera_boot_config()

        if hwconfig_profile:
            setup_rpi5_light_pwm_overlay(
                model_info=model_info,
                lightbox_enabled=hwconfig_profile.get("lightbox_enabled"),
                light_gpio=hwconfig_profile.get("light_gpio"),
            )

        # DS18B20 temperature sensor hardware setup
        ds18b20_pin = None
        if hwconfig_profile:
            ds18b20_pin = hwconfig_profile.get("ds18b20_pin")
        setup_ds18b20_hardware(ds18b20_pin=ds18b20_pin if ds18b20_pin is not None else 4)

        # Services setup
        setup_services(model_info=model_info, comitup_enabled=args.enable_comitup)
        
        # Set hostname
        hostname = get_serial()
        run_cmd(f"sudo hostnamectl set-hostname {hostname}")
        sync_hostname_in_hosts(hostname)
        log_step("HOSTNAME", f"Hostname set to: {hostname}")
        
        # Installation completed
        end_time = time.time()
        install_duration = int(end_time - start_time)
        
        # Finalize installation logging
        install_logger.finalize(success=True, duration=install_duration)
        
        print("\\n" + "=" * 60)
        print("INSTALLATION COMPLETED SUCCESSFULLY!")
        print("=" * 60)
        print(f"Total time: {install_duration} seconds ({install_duration//60}m {install_duration%60}s)")
        print(f"Hostname: {hostname}.local")
        print(f"Web interface: http://{hostname}.local")
        print(f"Samba share: \\\\{hostname}.local\\shared")
        if smb_credentials:
            print("SMB authentication (Mode B):")
            print(f"  Username: {smb_credentials['username']}")
            if local_smb_credentials is None:
                print(f"  Password: {smb_credentials['password']}")
            print(f"  Credential card: {smb_credentials['credentials_file']}")
        if args.enable_comitup:
            print(f"ComitUp portal: http://10.41.0.1 (when connected to {hostname}-comitup WiFi)")
        else:
            print("ComitUp portal: disabled (default PoE/wired mode)")
        print(f"Install log: /home/pi/shared/logs/install_{install_logger.start_time.strftime('%Y%m%d_%H%M%S')}.log")
        print("\\nHardware Configuration:")
        if args.skip_hwconfig:
            print("• Device hwconfig: not changed (--skip-hwconfig)")
        else:
            print("• Device hwconfig: generated from template (CamController/hwconfig.template.py)")
        print("• DS18B20 temperature sensor: 1-wire interface configured (GPIO from hwconfig, default GPIO 4)")
        print("• Temperature monitoring: Available in web interface after reboot")
        print(f"• ComitUp: {'enabled' if args.enable_comitup else 'disabled'}")
        print("\\nNext steps:")
        print("1. Reboot to activate all services and hardware interfaces")
        if args.enable_comitup:
            print(f"2. Configure WiFi via ComitUp portal (connect to {hostname}-comitup network)")
            print("3. Access web interface for camera and temperature monitoring")
            print("4. Connect DS18B20 temperature sensor to GPIO 4 (physical pin 7) if desired")
        else:
            print("2. Access web interface for camera and temperature monitoring")
            print("3. Connect DS18B20 temperature sensor to GPIO 4 (physical pin 7) if desired")
        print("=" * 60)
            
    except KeyboardInterrupt:
        end_time = time.time()
        install_duration = int(end_time - start_time)
        log_step("INTERRUPT", "Installation interrupted by user", "WARNING")
        install_logger.finalize(success=False, duration=install_duration)
        sys.exit(0)
    except Exception as e:
        end_time = time.time()
        install_duration = int(end_time - start_time)
        log_step("ERROR", f"Installation failed: {e}", "ERROR")
        install_logger.finalize(success=False, duration=install_duration)
        sys.exit(1)

if __name__ == "__main__":
    main()
