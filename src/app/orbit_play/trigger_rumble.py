"""DualSense adaptive trigger effect -> Xbox Impulse Trigger translator.

Follows John "Nielk1" Klein's documented 11-byte DualSense HID trigger block
layout (matching chiaki-py's on_trigger_effects() payload and Darner's
ps5_trigger.rs byte-for-byte):
  - 0x05: Off / reset
  - 0x21: Feedback / MultiFeedback / Slope (10-bit zone mask + packed 3-bit forces)
  - 0x25: Weapon (start/end zone bitfield + byte 3 strength)
  - 0x26: Vibration / MultiVibration (10-bit zone mask + packed 3-bit amps + byte 9 Hz)
"""
from dataclasses import dataclass
import math
import time

MODE_OFF = 0x05
MODE_FEEDBACK = 0x21
MODE_WEAPON = 0x25
MODE_VIBRATION = 0x26

MAX_RUMBLE = 65535
ZONES = 10
SNAP_DURATION = 0.055  # seconds for weapon firing break kick


def _zone_index(pull: int) -> int:
    """Map trigger pull (0..255) to DualSense zone index (0..9)."""
    return max(0, min(ZONES - 1, (pull * ZONES) // 256))


def _unpack_zone_forces(data: bytes) -> list[int]:
    """Unpack ten 3-bit force/amplitude values (0..7) from bytes 3..6 (uint32 LE)."""
    if len(data) < 7:
        return [0] * ZONES
    raw = int.from_bytes(data[3:7], "little")
    return [(raw >> (3 * i)) & 0x7 for i in range(ZONES)]


def _pack_zone_forces(forces: list[int]) -> bytes:
    """Pack ten 3-bit values (0..7) into 4 bytes (uint32 LE)."""
    raw = 0
    for i, val in enumerate(forces[:ZONES]):
        raw |= (max(0, min(7, int(val))) & 0x7) << (3 * i)
    return raw.to_bytes(4, "little")


def _active_zones(data: bytes) -> int:
    if len(data) < 3:
        return 0
    return int.from_bytes(data[1:3], "little") & 0x03FF


def _weapon_range(mask: int) -> tuple[int, int]:
    """Extract (start_zone, end_zone) from a 0x25 Weapon zone bitfield."""
    bits = [i for i in range(ZONES) if (mask >> i) & 1]
    if len(bits) >= 2:
        return bits[0], bits[-1]
    if len(bits) == 1:
        return bits[0], min(ZONES - 1, bits[0] + 1)
    return 2, 6


def build_off() -> bytes:
    return bytes([MODE_OFF]) + bytes(10)


def build_feedback(start_zone: int = 2, strength: int = 7) -> bytes:
    """Build a 0x21 Feedback block: constant resistance from start_zone..9."""
    start_zone = max(0, min(9, int(start_zone)))
    strength = max(0, min(7, int(strength)))
    mask = 0
    forces = [0] * ZONES
    for z in range(start_zone, ZONES):
        mask |= 1 << z
        forces[z] = strength
    return bytes([MODE_FEEDBACK]) + mask.to_bytes(2, "little") + _pack_zone_forces(forces) + bytes(4)


def build_weapon(start_zone: int = 2, end_zone: int = 6, strength: int = 7) -> bytes:
    """Build a 0x25 Weapon block: catch at start_zone, break/snap at end_zone."""
    start_zone = max(2, min(7, int(start_zone)))
    end_zone = max(start_zone + 1, min(8, int(end_zone)))
    strength = max(0, min(7, int(strength)))
    start_and_stop = (1 << start_zone) | (1 << end_zone)
    return bytes([MODE_WEAPON]) + start_and_stop.to_bytes(2, "little") + bytes([strength]) + bytes(7)


def build_vibration(start_zone: int = 1, amplitude: int = 6, frequency_hz: int = 20) -> bytes:
    """Build a 0x26 Vibration block: oscillating pulse from start_zone..9."""
    start_zone = max(0, min(9, int(start_zone)))
    amplitude = max(0, min(7, int(amplitude)))
    frequency_hz = max(1, min(255, int(frequency_hz)))
    mask = 0
    amps = [0] * ZONES
    for z in range(start_zone, ZONES):
        mask |= 1 << z
        amps[z] = amplitude
    return (
        bytes([MODE_VIBRATION])
        + mask.to_bytes(2, "little")
        + _pack_zone_forces(amps)
        + bytes([0, 0, frequency_hz, 0])
    )


@dataclass
class _SingleTriggerState:
    effect: bytes = b"\x05" + b"\x00" * 10
    last_zone: int = 0
    snap_until: float = 0.0
    vib_start: float = 0.0

    def set_effect(self, raw: bytes, now: float) -> None:
        if len(raw) != 11:
            return
        if raw != self.effect:
            self.effect = bytes(raw)
            if raw[0] == MODE_VIBRATION:
                self.vib_start = now

    def reset(self) -> None:
        self.effect = build_off()
        self.last_zone = 0
        self.snap_until = 0.0

    @property
    def mode(self) -> int:
        return self.effect[0]

    def compute(self, pull: int, now: float, scale: float = 1.0) -> int:
        pull = max(0, min(255, int(pull)))
        mode = self.mode
        zone = _zone_index(pull)
        prev_zone = self.last_zone
        self.last_zone = zone

        level = 0.0

        # Active weapon break-point kick (decays smoothly over SNAP_DURATION)
        if now < self.snap_until:
            remain = (self.snap_until - now) / SNAP_DURATION
            level = max(level, min(1.0, remain))

        if mode == MODE_OFF:
            self.snap_until = 0.0
            return 0

        if mode == MODE_FEEDBACK:
            mask = _active_zones(self.effect)
            forces = _unpack_zone_forces(self.effect)
            if (mask >> zone) & 1:
                strength = (forces[zone] + 1) / 8.0
                depth_factor = 0.55 + 0.45 * (pull / 255.0)
                level = max(level, strength * depth_factor)

        elif mode == MODE_WEAPON:
            mask = _active_zones(self.effect)
            start_z, end_z = _weapon_range(mask)
            strength = ((self.effect[3] & 0x7) + 1) / 8.0
            if start_z <= zone < end_z:
                progress = (zone - start_z + 1) / max(1, (end_z - start_z))
                level = max(level, strength * (0.45 + 0.55 * progress))
            if prev_zone < end_z <= zone:
                self.snap_until = now + SNAP_DURATION
                level = 1.0

        elif mode == MODE_VIBRATION:
            mask = _active_zones(self.effect)
            amps = _unpack_zone_forces(self.effect)
            freq_hz = self.effect[9] if len(self.effect) > 9 and self.effect[9] > 0 else 15
            if (mask >> zone) & 1:
                amp = (amps[zone] + 1) / 8.0
                phase = 2.0 * math.pi * freq_hz * (now - self.vib_start)
                pulse = 0.5 + 0.5 * math.sin(phase)
                level = max(level, amp * (0.25 + 0.75 * pulse))

        return min(MAX_RUMBLE, int(round(max(0.0, min(1.0, level * scale)) * MAX_RUMBLE)))


class TriggerTranslator:
    """Tracks left (L2) and right (R2) DualSense trigger effects."""

    def __init__(self) -> None:
        self.left = _SingleTriggerState()
        self.right = _SingleTriggerState()

    def set_effects(self, effects22: bytes | list[int], now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        data = bytes(effects22)
        if len(data) != 22:
            return
        self.left.set_effect(data[:11], now)
        self.right.set_effect(data[11:22], now)

    def reset(self) -> None:
        self.left.reset()
        self.right.reset()

    def compute(
        self, left_pull: int, right_pull: int, now: float | None = None, scale: float = 1.0
    ) -> tuple[int, int]:
        now = time.monotonic() if now is None else now
        return (
            self.left.compute(left_pull, now, scale),
            self.right.compute(right_pull, now, scale),
        )
