import signal
import sys
import types


if "RPi.GPIO" not in sys.modules:
    rpi_package = types.ModuleType("RPi")
    gpio_module = types.ModuleType("RPi.GPIO")
    rpi_package.GPIO = gpio_module
    sys.modules["RPi"] = rpi_package
    sys.modules["RPi.GPIO"] = gpio_module

if "rpi_ws281x" not in sys.modules:
    ws281x_module = types.ModuleType("rpi_ws281x")
    ws281x_module.Adafruit_NeoPixel = object
    ws281x_module.Color = lambda *args: args
    sys.modules["rpi_ws281x"] = ws281x_module

from Settings.settings_manager import settings_manager

_original_get = settings_manager.get
settings_manager.get = lambda path, default=None: False if path in ("LogToFile", "LogToServer") else _original_get(path, default)
import Main as main_module
settings_manager.get = _original_get


class _FakeMainLoop:
    def __init__(self):
        self.stop_calls = 0
        self.main = None

    def initialize(self):
        pass

    def update(self):
        self.main._handle_shutdown_signal(signal.SIGTERM, None)

    def stop(self):
        self.stop_calls += 1


def test_sigterm_exits_run_loop_and_stops_mainloop(monkeypatch):
    previous_handler = object()
    signal_calls = []
    monkeypatch.setattr(main_module.signal, "getsignal", lambda _signum: previous_handler)
    monkeypatch.setattr(main_module.signal, "signal", lambda signum, handler: signal_calls.append((signum, handler)))
    monkeypatch.setattr(main_module.time, "sleep", lambda _seconds: None)

    main = object.__new__(main_module.Main)
    main._shutdown_requested = False
    main._mainLoop = _FakeMainLoop()
    main._mainLoop.main = main

    main.run()

    assert main._mainLoop.stop_calls == 1
    assert signal_calls[0][0] == signal.SIGTERM
    assert signal_calls[1] == (signal.SIGTERM, previous_handler)
