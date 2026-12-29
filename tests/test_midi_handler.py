import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from midi_handler import MidiHandler, convert_cc20_curve


class FakeMidiOut:
    def __init__(self) -> None:
        self.closed = False
        self.messages = []

    def send(self, msg) -> None:
        self.messages.append((msg.channel, msg.control, msg.value))

    def close(self) -> None:
        self.closed = True


class TestMidiHandler(unittest.TestCase):
    def test_convert_cc20_curve_bounds_and_monotonic(self) -> None:
        self.assertEqual(convert_cc20_curve(0, "A"), 0)
        self.assertEqual(convert_cc20_curve(0, "B"), 0)
        self.assertEqual(convert_cc20_curve(126, "A"), 127)
        self.assertEqual(convert_cc20_curve(127, "B"), 127)

        # At mid-range, B-curve (cubic root) should be >= A-curve (cubic)
        mid_a = convert_cc20_curve(63, "A")
        mid_b = convert_cc20_curve(63, "B")
        self.assertLess(mid_a, mid_b)
        self.assertGreater(mid_b, 64)

    def test_cc20_threshold_and_timer(self) -> None:
        handler = MidiHandler()
        fake_out = FakeMidiOut()
        handler._outport = fake_out
        handler._cc20_threshold = 5
        handler._cc20_timer_delay = 0.08

        handler.handle_cc_message(20, 50)
        controls = {ctl: val for (_ch, ctl, val) in fake_out.messages}
        self.assertIn(20, controls)
        self.assertIn(30, controls)
        self.assertIn(31, controls)
        self.assertEqual(controls[33], 127)

        fake_out.messages.clear()
        handler.handle_cc_message(20, 2)
        time.sleep(0.15)
        self.assertIn((0, 33, 0), fake_out.messages)

    def test_output_level_and_tuner_trigger(self) -> None:
        triggered = []
        handler = MidiHandler(on_tuner_trigger=lambda: triggered.append(True))
        fake_out = FakeMidiOut()
        handler._outport = fake_out

        # Start only action worker
        import threading
        handler._stop_event.clear()
        handler._worker_thread = threading.Thread(target=handler._action_worker, daemon=True)
        handler._worker_thread.start()

        try:
            level = handler.send_output_level(999)
            self.assertEqual(level, 127)
            self.assertIn((0, config.OUTPUT_LEVEL_CC, 127), fake_out.messages)

            handler.handle_cc_message(config.TUNER_TOGGLE_CC, 0)
            time.sleep(0.1)
            self.assertEqual(len(triggered), 1)
        finally:
            handler.stop()

    def test_tap_tempo_consecutive_down_and_long_press_reset(self) -> None:
        taps = []
        tuners = []
        handler = MidiHandler(
            on_tuner_trigger=lambda: tuners.append(True),
            on_tap_tempo_trigger=lambda: taps.append(True),
        )
        fake_out = FakeMidiOut()
        handler._outport = fake_out
        handler._tap_timeout_sec = 0.25

        import threading
        handler._stop_event.clear()
        handler._worker_thread = threading.Thread(target=handler._action_worker, daemon=True)
        handler._worker_thread.start()

        try:
            # Standalone CC#9=0 (release without down) must NOT fire tap tempo
            handler.handle_cc_message(config.TAP_TEMPO_CC, 0)
            time.sleep(0.05)
            self.assertEqual(len(taps), 0)

            # First down/up only arms the sequence (does NOT click)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 0)
            time.sleep(0.05)
            self.assertEqual(len(taps), 0)

            # Consecutive 2nd and 3rd downstrokes fire immediately on CC#9=127 (not CC#9=0)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            time.sleep(0.05)
            self.assertEqual(len(taps), 1)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 0)
            time.sleep(0.05)
            self.assertEqual(len(taps), 1)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            time.sleep(0.05)
            self.assertEqual(len(taps), 2)

            # Long press tuner (CC#19=0) resets the tap sequence
            handler.handle_cc_message(config.TUNER_TOGGLE_CC, 0)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 0)
            time.sleep(0.05)
            self.assertEqual(len(tuners), 1)
            self.assertEqual(len(taps), 2)

            # First tap after tuner reset only arms again (does NOT click)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            time.sleep(0.05)
            self.assertEqual(len(taps), 2)

            # Timeout exceeded -> next down only re-arms (does NOT click)
            time.sleep(0.30)
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            time.sleep(0.05)
            self.assertEqual(len(taps), 2)

            # Consecutive tap after re-arm fires again
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            time.sleep(0.05)
            self.assertEqual(len(taps), 3)
        finally:
            handler.stop()

    def test_tap_tempo_led_sync_uses_perf_counter_and_avg3_to_mc_only(self) -> None:
        from unittest.mock import patch

        handler = MidiHandler()
        py_out = FakeMidiOut()
        mc_out = FakeMidiOut()
        handler._outport = py_out
        handler._mc_outport = mc_out

        # Simulate 4 taps with intervals: 500ms, 530ms, 470ms -> avg3 = 500ms
        with patch("midi_handler.time.perf_counter", side_effect=[10.000, 10.500, 11.030, 11.500]):
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)
            # First tap must NOT send LED sync
            self.assertEqual(mc_out.messages, [])

            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)  # 500ms
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)  # avg(500,530) = 515ms
            handler.handle_cc_message(config.TAP_TEMPO_CC, 127)  # avg(500,530,470) = 500ms

        # PYtoHSN must NEVER receive ch15 CC#118/119 sync messages
        for (ch, ctl, _val) in py_out.messages:
            self.assertNotEqual(ch, config.TAP_TEMPO_LED_SYNC_CHANNEL)
            self.assertNotIn(ctl, (config.TAP_TEMPO_LED_SYNC_CC_MSB, config.TAP_TEMPO_LED_SYNC_CC_LSB))

        # Decode 14-bit periods sent to MIDI Captain
        decoded = []
        msb = None
        for (ch, ctl, val) in mc_out.messages:
            self.assertEqual(ch, config.TAP_TEMPO_LED_SYNC_CHANNEL)
            if ctl == config.TAP_TEMPO_LED_SYNC_CC_MSB:
                msb = val
            elif ctl == config.TAP_TEMPO_LED_SYNC_CC_LSB and msb is not None:
                decoded.append((msb << 7) | val)
                msb = None
        self.assertEqual(decoded, [500, 515, 500])

        # Tuner long press must NOT send sync
        mc_out.messages.clear()
        handler.handle_cc_message(config.TUNER_TOGGLE_CC, 0)
        self.assertEqual(mc_out.messages, [])

        # Out-of-range period must NOT send sync
        self.assertFalse(handler.send_tap_tempo_sync(50))
        self.assertFalse(handler.send_tap_tempo_sync(2000))
        self.assertEqual(mc_out.messages, [])

    def test_status_reports_individual_ports_and_pytohsn(self) -> None:
        self.assertEqual(config.SEARCH_OUTPUT_PORT_NAME, "PYtoHSN")
        handler = MidiHandler()
        fake_out = FakeMidiOut()
        handler._outport = fake_out
        status = handler.get_status()
        self.assertFalse(status["connected"])
        self.assertFalse(status["input_connected"])
        self.assertTrue(status["output_connected"])

    def test_stop_clears_port_names_and_cancels_cc20_timer(self) -> None:
        handler = MidiHandler()
        fake_out = FakeMidiOut()
        handler._outport = fake_out
        handler._output_port_name = "PYtoHSN"
        handler._input_port_name = "Midi Captain"
        handler._cc20_threshold = 5
        handler._cc20_timer_delay = 0.08

        handler.handle_cc_message(20, 50)
        fake_out.messages.clear()
        handler.handle_cc_message(20, 2)
        handler.stop()
        time.sleep(0.15)

        self.assertNotIn((0, 33, 0), fake_out.messages)
        status = handler.get_status()
        self.assertIsNone(status["input_port"])
        self.assertIsNone(status["output_port"])

    def test_safe_port_enumeration_handles_errors(self) -> None:
        from unittest.mock import patch

        handler = MidiHandler()
        with (
            patch("midi_handler.mido.get_output_names", side_effect=OSError("boom")),
            patch("midi_handler.mido.get_input_names", side_effect=RuntimeError("boom")),
        ):
            self.assertEqual(handler.wait_for_ports(timeout=0.05), (False, False))
            self.assertFalse(handler._try_open_ports(log_missing=False))

    def test_connected_properties_safe_when_none_or_closed(self) -> None:
        handler = MidiHandler()
        self.assertFalse(handler.input_connected)
        self.assertFalse(handler.output_connected)
        closed_out = FakeMidiOut()
        closed_out.close()
        handler._outport = closed_out
        self.assertFalse(handler.output_connected)


if __name__ == "__main__":
    unittest.main()
