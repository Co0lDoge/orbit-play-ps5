"""Native Windows.Gaming.Input (WGI) 4-motor Xbox vibration backend.

Drives left_motor, right_motor, left_trigger and right_trigger independently
through Microsoft's WinRT GamepadVibration API on Windows 10/11 — bypassing
SDL3's RawInput correlation bug on Xbox Wireless Adapter / Elite controllers
and matching Darner's impulse.rs output model (12 ms / ~80 Hz loop).

On non-Windows platforms or when winrt-Windows.Gaming.Input is unavailable,
every method degrades cleanly to a no-op so the caller falls back to SDL3.
"""
import sys
import threading
import time

OUTPUT_PERIOD = 0.012  # ~80 Hz, matching Darner's impulse.rs
RESCAN_PERIOD = 2.0


def _load_wgi():
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.gaming.input import Gamepad, GamepadVibration
        return Gamepad, GamepadVibration
    except Exception:
        return None


class WgiRumble:
    """Thread-safe 4-motor Xbox vibration controller backed by Windows.Gaming.Input."""

    def __init__(self, loader=_load_wgi, clock=time.monotonic):
        self._loader = loader
        self._clock = clock
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread = None
        self._grip = (0.0, 0.0)
        self._grip_until = 0.0
        self._triggers = (0.0, 0.0)
        self._active = False  # True while WGI owns a connected gamepad

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def start(self) -> bool:
        """Start the background WGI output loop if available on this platform."""
        if self._thread is not None and self._thread.is_alive():
            return True
        api = self._loader()
        if api is None:
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, args=(api,), daemon=True, name="wgi-rumble")
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop the loop and zero all four motors."""
        self._stop_event.set()
        with self._lock:
            self._grip = (0.0, 0.0)
            self._grip_until = 0.0
            self._triggers = (0.0, 0.0)
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        with self._lock:
            self._active = False

    def set_grip(self, left_u16: int, right_u16: int, duration_ms: int) -> None:
        left = max(0.0, min(1.0, left_u16 / 65535.0))
        right = max(0.0, min(1.0, right_u16 / 65535.0))
        with self._lock:
            self._grip = (left, right)
            if duration_ms > 0 and (left > 0.0 or right > 0.0):
                self._grip_until = self._clock() + (duration_ms / 1000.0)
            else:
                self._grip_until = 0.0

    def set_triggers(self, left_u16: int, right_u16: int) -> None:
        left = max(0.0, min(1.0, left_u16 / 65535.0))
        right = max(0.0, min(1.0, right_u16 / 65535.0))
        with self._lock:
            self._triggers = (left, right)

    def _run(self, api) -> None:
        Gamepad, GamepadVibration = api
        off = GamepadVibration(left_motor=0.0, right_motor=0.0, left_trigger=0.0, right_trigger=0.0)
        token = None
        try:
            token = Gamepad.add_gamepad_added(lambda _sender, _pad: None)
        except Exception:
            pass
        pad = None
        last_scan = 0.0
        try:
            while not self._stop_event.is_set():
                now = self._clock()
                if now - last_scan >= RESCAN_PERIOD or pad is None:
                    last_scan = now
                    try:
                        pads = Gamepad.gamepads
                        found = pads[0] if len(pads) == 1 else None
                    except Exception:
                        found = None
                    if pad is not None and found is None:
                        try:
                            pad.vibration = off
                        except Exception:
                            pass
                    pad = found
                    with self._lock:
                        self._active = pad is not None

                if pad is not None:
                    with self._lock:
                        grip_l, grip_r = self._grip if now < self._grip_until else (0.0, 0.0)
                        trig_l, trig_r = self._triggers
                    try:
                        pad.vibration = GamepadVibration(
                            left_motor=grip_l,
                            right_motor=grip_r,
                            left_trigger=trig_l,
                            right_trigger=trig_r,
                        )
                    except Exception:
                        pad = None
                        with self._lock:
                            self._active = False

                self._stop_event.wait(timeout=OUTPUT_PERIOD)
        finally:
            if pad is not None:
                try:
                    pad.vibration = off
                except Exception:
                    pass
            if token is not None:
                try:
                    Gamepad.remove_gamepad_added(token)
                except Exception:
                    pass
            with self._lock:
                self._active = False
