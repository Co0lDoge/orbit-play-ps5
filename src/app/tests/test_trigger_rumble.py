"""Unit tests for DualSense -> Xbox Impulse Trigger translation and WgiRumble."""
import unittest

from orbit_play.trigger_rumble import (
    MAX_RUMBLE,
    TriggerTranslator,
    build_feedback,
    build_off,
    build_vibration,
    build_weapon,
)
from orbit_play.wgi_rumble import WgiRumble


class TestTriggerTranslator(unittest.TestCase):
    def test_off_returns_zero(self):
        t = TriggerTranslator()
        t.set_effects(build_off() * 2, now=0.0)
        self.assertEqual(t.compute(0, 0, now=0.0), (0, 0))
        self.assertEqual(t.compute(200, 255, now=0.1), (0, 0))

    def test_feedback_zone_threshold(self):
        t = TriggerTranslator()
        t.set_effects(build_feedback(start_zone=3, strength=7) * 2, now=0.0)
        # Below zone 3 -> zero
        self.assertEqual(t.compute(0, 50, now=0.0), (0, 0))
        # Past zone 3 -> positive, increases with deeper pull
        low_l, _ = t.compute(100, 0, now=0.0)
        high_l, _ = t.compute(255, 0, now=0.0)
        self.assertGreater(low_l, 0)
        self.assertGreater(high_l, low_l)
        self.assertLessEqual(high_l, MAX_RUMBLE)

    def test_weapon_tension_and_snap_kick(self):
        t = TriggerTranslator()
        t.set_effects(build_weapon(start_zone=2, end_zone=6, strength=7) * 2, now=0.0)
        # Before start zone
        self.assertEqual(t.compute(20, 20, now=0.0), (0, 0))
        # Inside [2, 6) -> tension
        mid, _ = t.compute(110, 0, now=0.0)
        self.assertGreater(mid, 0)
        # Cross end zone 6 -> full break kick
        snap, _ = t.compute(180, 0, now=0.01)
        self.assertEqual(snap, MAX_RUMBLE)
        # After snap decays
        after, _ = t.compute(200, 0, now=0.2)
        self.assertEqual(after, 0)

    def test_vibration_oscillates(self):
        t = TriggerTranslator()
        t.set_effects(build_vibration(start_zone=1, amplitude=6, frequency_hz=10) * 2, now=0.0)
        self.assertEqual(t.compute(0, 0, now=0.0), (0, 0))
        peak, _ = t.compute(180, 0, now=0.025)  # sin(pi/2) = 1
        trough, _ = t.compute(180, 0, now=0.075)  # sin(3*pi/2) = -1
        self.assertGreater(peak, trough)

    def test_scale_and_reset(self):
        t = TriggerTranslator()
        t.set_effects(build_feedback(start_zone=0, strength=7) * 2, now=0.0)
        full, _ = t.compute(255, 0, now=0.0, scale=1.0)
        half, _ = t.compute(255, 0, now=0.0, scale=0.5)
        self.assertAlmostEqual(half, full // 2, delta=2)
        t.reset()
        self.assertEqual(t.compute(255, 255, now=0.0), (0, 0))


class TestWgiRumbleFallback(unittest.TestCase):
    def test_graceful_noop_without_wgi(self):
        wgi = WgiRumble(loader=lambda: None)
        self.assertFalse(wgi.start())
        self.assertFalse(wgi.active)
        wgi.set_grip(32768, 16384, 500)
        wgi.set_triggers(65535, 0)
        wgi.stop()


if __name__ == "__main__":
    unittest.main()
