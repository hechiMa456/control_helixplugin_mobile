"""MIDI input/output routing, CC#20 expression processing, Tuner trigger, and CC#22 Output Level."""

from __future__ import annotations

import os
import queue
import threading
import time
from typing import Callable, Optional

os.environ["MIDO_BACKEND"] = "mido.backends.rtmidi"

import mido

import config


def convert_cc20_curve(cc_value: int, curve_type: str = "A") -> int:
    """Apply exponential (A) or cubic-root (B) curve mapping to CC#20 values."""
    if cc_value < 1:
        return 0
    if cc_value > 125:
        return 127
    normalized = (cc_value - 1) / 124.0
    if curve_type == "B":
        result = (normalized ** (1.0 / 3.0)) * 127.0
    else:
        result = (normalized ** 3) * 127.0
    return min(127, max(0, int(result)))


class MidiHandler:
    """Handles MIDI Captain -> PYtoHSN routing, CC#20 transforms, CC#22 output level, Tuner, and Tap Tempo."""

    def __init__(
        self,
        on_tuner_trigger: Optional[Callable[[], None]] = None,
        on_tap_tempo_trigger: Optional[Callable[[], None]] = None,
        on_status_change: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_tuner_trigger = on_tuner_trigger
        self._on_tap_tempo_trigger = on_tap_tempo_trigger
        self._on_status_change = on_status_change
        self._out_lock = threading.Lock()
        self._mc_out_lock = threading.Lock()
        self._in_lock = threading.Lock()
        self._timer_lock = threading.Lock()

        self._inport = None
        self._outport = None
        self._mc_outport = None
        self._input_port_name: Optional[str] = None
        self._output_port_name: Optional[str] = None
        self._mc_output_port_name: Optional[str] = None

        self._cc20_above_threshold = False
        self._cc20_below_timer: Optional[threading.Timer] = None
        self._cc20_threshold = config.CC20_THRESHOLD
        self._cc20_timer_delay = config.CC20_TIMER_DELAY

        self._last_tap_down_at: Optional[float] = None
        self._tap_sequence_count = 0
        self._tap_intervals_ms: list[float] = []
        self._tap_timeout_sec = config.TAP_TEMPO_SEQUENCE_TIMEOUT_SEC
        self._tap_avg_window = max(1, int(config.TAP_TEMPO_AVG_WINDOW))

        self._output_level = config.DEFAULT_OUTPUT_LEVEL
        self._stop_event = threading.Event()
        self._action_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._worker_thread: Optional[threading.Thread] = None
        self._reconnect_thread: Optional[threading.Thread] = None

    @property
    def output_level(self) -> int:
        return self._output_level

    @property
    def input_connected(self) -> bool:
        with self._in_lock:
            port = self._inport
            return bool(port and not port.closed)

    @property
    def output_connected(self) -> bool:
        with self._out_lock:
            port = self._outport
            return bool(port and not port.closed)

    @property
    def mc_output_connected(self) -> bool:
        with self._mc_out_lock:
            port = self._mc_outport
            return bool(port and not port.closed)

    @property
    def is_connected(self) -> bool:
        return self.input_connected and self.output_connected

    def get_status(self) -> dict:
        in_ok = self.input_connected
        out_ok = self.output_connected
        with self._in_lock:
            in_name = self._input_port_name
        with self._out_lock:
            out_name = self._output_port_name
        return {
            "connected": in_ok and out_ok,
            "input_connected": in_ok,
            "output_connected": out_ok,
            "input_port": in_name,
            "output_port": out_name,
            "output_level": self._output_level,
        }

    def _debug(self, msg: str) -> None:
        if config.DEBUG_MODE:
            print(msg)

    def _safe_get_port_names(self, getter: Callable[[], list[str]], kind: str) -> list[str]:
        try:
            return list(getter())
        except Exception as exc:
            self._debug(f"[MIDI] failed to list {kind} ports: {exc}")
            return []

    def _find_port(self, names: list[str], query: str) -> Optional[str]:
        for name in names:
            if query in name:
                return name
        return None

    def _action_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                fn = self._action_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                fn()
            except Exception as exc:
                print(f"[MIDI Action] error: {exc}")
            finally:
                self._action_queue.task_done()

    def wait_for_ports(self, timeout: float = config.DEVICE_WAIT_TIMEOUT) -> tuple[bool, bool]:
        """Poll until configured MIDI output and input ports are visible (or timeout expires)."""
        deadline = time.monotonic() + timeout
        out_ok = False
        in_ok = False
        while time.monotonic() < deadline:
            out_names = self._safe_get_port_names(mido.get_output_names, "output")
            in_names = self._safe_get_port_names(mido.get_input_names, "input")
            out_ok = bool(self._find_port(out_names, config.SEARCH_OUTPUT_PORT_NAME))
            in_ok = bool(self._find_port(in_names, config.SEARCH_INPUT_PORT_NAME))
            if out_ok and in_ok:
                break
            time.sleep(0.3)
        return (out_ok, in_ok)

    def _try_open_ports(self, log_missing: bool = False) -> bool:
        """Open missing input/output MIDI ports. Returns True if connection state changed."""
        changed = False
        if not self.output_connected:
            out_names = self._safe_get_port_names(mido.get_output_names, "output")
            output_name = self._find_port(out_names, config.SEARCH_OUTPUT_PORT_NAME)
            if output_name:
                try:
                    with self._out_lock:
                        self._outport = mido.open_output(output_name)
                        self._output_port_name = output_name
                    print(f"[MIDI] opened output port: {output_name}")
                    changed = True
                except OSError as exc:
                    print(f"[MIDI] failed to open output '{output_name}': {exc}")
            elif log_missing:
                print(f"[MIDI] output port containing '{config.SEARCH_OUTPUT_PORT_NAME}' not found")

        if config.TAP_TEMPO_LED_SYNC_ENABLED and not self.mc_output_connected:
            out_names = self._safe_get_port_names(mido.get_output_names, "output")
            mc_out_name = self._find_port(out_names, config.SEARCH_MC_OUTPUT_PORT_NAME)
            if mc_out_name:
                try:
                    with self._mc_out_lock:
                        self._mc_outport = mido.open_output(mc_out_name)
                        self._mc_output_port_name = mc_out_name
                    print(f"[MIDI] opened MC sync output port: {mc_out_name}")
                except OSError as exc:
                    print(f"[MIDI] failed to open MC sync output '{mc_out_name}': {exc}")
            elif log_missing:
                print(f"[MIDI] MC sync output port containing '{config.SEARCH_MC_OUTPUT_PORT_NAME}' not found")

        if not self.input_connected:
            in_names = self._safe_get_port_names(mido.get_input_names, "input")
            input_name = self._find_port(in_names, config.SEARCH_INPUT_PORT_NAME)
            if input_name:
                try:
                    with self._in_lock:
                        self._inport = mido.open_input(input_name, callback=self._on_midi_message)
                        self._input_port_name = input_name
                    print(f"[MIDI] opened input port: {input_name}")
                    changed = True
                except OSError as exc:
                    print(f"[MIDI] failed to open input '{input_name}': {exc}")
            elif log_missing:
                print(f"[MIDI] input port containing '{config.SEARCH_INPUT_PORT_NAME}' not found")

        if changed and self._on_status_change:
            try:
                self._on_status_change()
            except Exception:
                pass
        return changed

    def _reconnect_loop(self) -> None:
        while not self._stop_event.wait(config.MIDI_RECONNECT_INTERVAL):
            need_mc = config.TAP_TEMPO_LED_SYNC_ENABLED and not self.mc_output_connected
            if not self.is_connected or need_mc:
                try:
                    self._try_open_ports(log_missing=False)
                except Exception as exc:
                    print(f"[MIDI] reconnect error: {exc}")

    def start(self, wait_output_timeout: float = config.LOOPMIDI_WAIT_TIMEOUT) -> bool:
        """Open MIDI input/output ports and start background action/reconnect workers."""
        self._stop_event.clear()
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._worker_thread = threading.Thread(target=self._action_worker, daemon=True)
            self._worker_thread.start()

        deadline = time.monotonic() + wait_output_timeout
        while time.monotonic() < deadline:
            out_names = self._safe_get_port_names(mido.get_output_names, "output")
            if self._find_port(out_names, config.SEARCH_OUTPUT_PORT_NAME):
                break
            time.sleep(0.3)

        self._try_open_ports(log_missing=True)

        if self._reconnect_thread is None or not self._reconnect_thread.is_alive():
            self._reconnect_thread = threading.Thread(target=self._reconnect_loop, daemon=True)
            self._reconnect_thread.start()

        return self.is_connected

    def stop(self) -> None:
        """Close MIDI ports and cancel timers."""
        self._stop_event.set()
        with self._timer_lock:
            if self._cc20_below_timer:
                self._cc20_below_timer.cancel()
                self._cc20_below_timer = None
            self._cc20_above_threshold = False
        self._last_tap_down_at = None
        self._tap_sequence_count = 0
        self._tap_intervals_ms.clear()

        with self._in_lock:
            if self._inport and not self._inport.closed:
                try:
                    self._inport.close()
                except Exception:
                    pass
            self._inport = None
            self._input_port_name = None

        with self._out_lock:
            if self._outport and not self._outport.closed:
                try:
                    self._outport.close()
                except Exception:
                    pass
            self._outport = None
            self._output_port_name = None

        with self._mc_out_lock:
            if self._mc_outport and not self._mc_outport.closed:
                try:
                    self._mc_outport.close()
                except Exception:
                    pass
            self._mc_outport = None
            self._mc_output_port_name = None
        print("[MIDI] stopped")

    def send_cc(self, control: int, value: int, channel: int = 0) -> bool:
        """Thread-safely send a MIDI CC message to the virtual output port."""
        val = max(0, min(127, int(value)))
        ctl = max(0, min(127, int(control)))
        ch = max(0, min(15, int(channel)))
        msg = mido.Message("control_change", channel=ch, control=ctl, value=val)
        with self._out_lock:
            if not self._outport or self._outport.closed:
                return False
            try:
                self._outport.send(msg)
                self._debug(f"[MIDI TX] ch={ch} CC#{ctl} val={val}")
                return True
            except Exception as exc:
                print(f"[MIDI TX] CC#{ctl} send error: {exc}")
                return False

    def send_tap_tempo_sync(self, period_ms: float) -> bool:
        """Send averaged tap period (ms) to MIDI Captain LED sync as 14-bit CC pair on ch15."""
        if not config.TAP_TEMPO_LED_SYNC_ENABLED:
            return False
        rounded = int(round(period_ms))
        if rounded < config.TAP_TEMPO_MIN_PERIOD_MS or rounded > config.TAP_TEMPO_MAX_PERIOD_MS:
            return False
        msb = (rounded >> 7) & 0x7F
        lsb = rounded & 0x7F
        ch = max(0, min(15, int(config.TAP_TEMPO_LED_SYNC_CHANNEL)))
        msg_msb = mido.Message("control_change", channel=ch, control=config.TAP_TEMPO_LED_SYNC_CC_MSB, value=msb)
        msg_lsb = mido.Message("control_change", channel=ch, control=config.TAP_TEMPO_LED_SYNC_CC_LSB, value=lsb)
        with self._mc_out_lock:
            if not self._mc_outport or self._mc_outport.closed:
                return False
            try:
                self._mc_outport.send(msg_msb)
                self._mc_outport.send(msg_lsb)
                self._debug(f"[TapTempo] LED sync TX ch={ch} period={rounded}ms (msb={msb}, lsb={lsb})")
                return True
            except Exception as exc:
                print(f"[TapTempo] LED sync TX error: {exc}")
                return False

    def send_output_level(self, value: int) -> int:
        """Send Output Level (CC#22) to Helix Stadium Native and store latest value."""
        clamped = max(0, min(127, int(value)))
        self._output_level = clamped
        self.send_cc(config.OUTPUT_LEVEL_CC, clamped, channel=0)
        return clamped

    def handle_cc20_threshold(self, cc_value: int) -> None:
        """Transform CC#20 into A/B curves (CC#30/31) and threshold switch (CC#33)."""
        self.send_cc(30, convert_cc20_curve(cc_value, "A"))
        self.send_cc(31, convert_cc20_curve(cc_value, "B"))

        send_high = False
        with self._timer_lock:
            if cc_value > self._cc20_threshold:
                if not self._cc20_above_threshold:
                    self._cc20_above_threshold = True
                    send_high = True
                if self._cc20_below_timer:
                    self._cc20_below_timer.cancel()
                    self._cc20_below_timer = None
            elif self._cc20_above_threshold:
                self._cc20_above_threshold = False
                if self._cc20_below_timer:
                    self._cc20_below_timer.cancel()
                    self._cc20_below_timer = None

                timer_holder: list[Optional[threading.Timer]] = [None]

                def _send_zero() -> None:
                    with self._timer_lock:
                        if self._stop_event.is_set() or self._cc20_below_timer is not timer_holder[0]:
                            return
                        self._cc20_below_timer = None
                    self.send_cc(33, 0)

                timer = threading.Timer(self._cc20_timer_delay, _send_zero)
                timer.daemon = True
                timer_holder[0] = timer
                self._cc20_below_timer = timer
                timer.start()

        if send_high:
            self.send_cc(33, 127)

    def handle_cc_message(self, cc_number: int, cc_value: int, channel: int = 0) -> None:
        """Process an incoming CC message from MIDI Captain."""
        self._debug(f"[MIDI RX] ch={channel} CC#{cc_number} val={cc_value}")

        # Pass-through to PYtoHSN
        self.send_cc(cc_number, cc_value, channel=channel)

        if cc_number == config.OUTPUT_LEVEL_CC:
            self._output_level = max(0, min(127, int(cc_value)))
        elif cc_number == 20:
            self.handle_cc20_threshold(cc_value)
        elif cc_number == config.TAP_TEMPO_CC:
            if cc_value == config.TAP_TEMPO_DOWN_VALUE:
                now = time.perf_counter()
                if (
                    self._last_tap_down_at is not None
                    and (now - self._last_tap_down_at) <= self._tap_timeout_sec
                ):
                    interval_ms = (now - self._last_tap_down_at) * 1000.0
                    self._tap_sequence_count += 1
                    self._last_tap_down_at = now
                    self._tap_intervals_ms.append(interval_ms)
                    if len(self._tap_intervals_ms) > self._tap_avg_window:
                        self._tap_intervals_ms = self._tap_intervals_ms[-self._tap_avg_window:]
                    avg_ms = sum(self._tap_intervals_ms) / len(self._tap_intervals_ms)
                    synced = self.send_tap_tempo_sync(avg_ms)
                    if config.TAP_TEMPO_LOG_INTERVALS or config.DEBUG_MODE:
                        inst_bpm = (60000.0 / interval_ms) if interval_ms > 0 else 0.0
                        avg_bpm = (60000.0 / avg_ms) if avg_ms > 0 else 0.0
                        sync_note = f" sync={round(avg_ms)}ms" if synced else ""
                        print(
                            f"[TapTempo] down #{self._tap_sequence_count} "
                            f"interval={interval_ms:.1f}ms ({inst_bpm:.1f} BPM) "
                            f"avg{len(self._tap_intervals_ms)}={avg_ms:.1f}ms ({avg_bpm:.1f} BPM)"
                            f"{sync_note}"
                        )
                    if self._on_tap_tempo_trigger:
                        self._action_queue.put(self._on_tap_tempo_trigger)
                else:
                    self._tap_sequence_count = 1
                    self._last_tap_down_at = now
                    self._tap_intervals_ms.clear()
                    if config.TAP_TEMPO_LOG_INTERVALS or config.DEBUG_MODE:
                        print("[TapTempo] down #1 (waiting for 2nd tap)")
        elif cc_number == config.TUNER_TOGGLE_CC and cc_value in config.TUNER_TOGGLE_VALUES:
            # Reset tap sequence when TS escalates to long-press tuner toggle
            self._last_tap_down_at = None
            self._tap_sequence_count = 0
            self._tap_intervals_ms.clear()
            if self._on_tuner_trigger:
                self._action_queue.put(self._on_tuner_trigger)

    def _on_midi_message(self, message: mido.Message) -> None:
        try:
            if message.type == "control_change":
                self.handle_cc_message(message.control, message.value, getattr(message, "channel", 0))
        except Exception as exc:
            print(f"[MIDI RX] fatal error: {exc}")
