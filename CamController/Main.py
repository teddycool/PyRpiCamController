# This software-file was created by Pär Sundbäck and is part of the PyRpiCamController project
# The complete project is available at: https://github.com/teddycool/PyRpiCamController
# The project is licensed under GNU GPLv3, check the LICENSE file for details.

__author__ = 'teddycool'

import os
import signal
import sys

# Ensure the project root (parent of CamController/) is on the path so that
# top-level packages like Settings, Updates, etc. can always be imported,
# regardless of the working directory or PYTHONPATH at launch time.
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import MainLoop
import time
import logging
import logging.handlers
from Connectivity import cpuserial
import json
# Import the new settings manager
from Settings.settings_manager import settings_manager
import MetricsLogger

# TODO: check for OTA at start, if enabled start with new thread, close current and restart after install

#if(ota):
#    os.system("python /home/pi/ota/installota.py &")
 
mycpuserial = cpuserial.getserial().lstrip("0")

# TODO: get all settings from server at start...

import logging
loglevels = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR, "critical": logging.CRITICAL}
try:
    loglevel = loglevels[settings_manager.get("LogLevel").lower()]
except:
    loglevel = logging.DEBUG

old_factory = logging.getLogRecordFactory()

#Adding cpuid to the logging records
def record_factory(*args, **kwargs):
    record = old_factory(*args, **kwargs)
    record.cpuid = mycpuserial
    return record
logging.setLogRecordFactory(record_factory)


logger = logging.getLogger("cam")
logger.setLevel(loglevel)


#Settings formatters for log messages
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
jsonformatter = logging.Formatter(json.dumps({
    'time': '%(asctime)s',
    'logname': '%(name)s',
    'logLevel': '%(levelname)s',
    'message': '%(message)s'
}))

#Default, always log to the console
sh = logging.StreamHandler()
sh.setFormatter(formatter)
logger.addHandler(sh)

if settings_manager.get("LogToServer"):
    # Use secure logging if API key is configured
    log_api_key = settings_manager.get("LogApiKey")
    if log_api_key:
        from LoggingSecure import LoggingSecureHandler
        secure_handler = LoggingSecureHandler(
            host=settings_manager.get("LogHost"),
            url=settings_manager.get("LogUrl"),
            api_key=log_api_key
        )
        secure_handler.setFormatter(jsonformatter)
        logger.addHandler(secure_handler)
    else:
        httph = logging.handlers.HTTPHandler(
            host=settings_manager.get("LogHost"), 
            url=settings_manager.get("LogUrl"), 
            method="GET", 
            secure=False
        )
        logger.addHandler(httph)

if settings_manager.get("LogToFile"):
    fh = logging.handlers.RotatingFileHandler(
        settings_manager.get("LogFilePath"),
        maxBytes=settings_manager.get("LogFileSize"), 
        backupCount=settings_manager.get("LogFileBuCount")
    )
    fh.setFormatter(jsonformatter)
    logger.addHandler(fh)


MetricsLogger.setup_metrics_logger(settings_manager)


class Main(object):
    def __init__(self):
        logger.info("PyCam is starting...")
        logger.info("MainObject init")        #
        self._mainLoop=MainLoop.MainLoop()
        self._shutdown_requested = False
        self._shutdown_signal = None

    def _handle_shutdown_signal(self, signum, _frame):
        self._shutdown_signal = signum
        self._shutdown_requested = True

    def run(self):        
        previous_sigterm_handler = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, self._handle_shutdown_signal)
        try:
            logger.info("Starting mainloop initialize")
            self._mainLoop.initialize()
            logger.info("Starting mainloop update")
            while not self._shutdown_requested:
                try:
                    self._mainLoop.update()
                    time.sleep(0.5)
                except KeyboardInterrupt:
                    logger.info("User stopped the mainloop")
                    break
                except Exception:
                    logger.exception("Mainloop caught an exception but will continue")
            if self._shutdown_requested:
                logger.info("Shutdown requested by signal %s", getattr(self, "_shutdown_signal", "unknown"))
        finally:
            self._mainLoop.stop()
            signal.signal(signal.SIGTERM, previous_sigterm_handler)
        logger.info("PyCam has stopped")

    def __del__(self):
        logger.info("Mainloop destructor")
        




if __name__ == "__main__":
    cd=Main()
    cd.run()

