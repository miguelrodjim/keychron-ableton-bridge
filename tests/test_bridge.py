import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bridge  # noqa: E402


class FakeOutport:
    def __init__(self, fail_on_send=False):
        self.messages = []
        self.closed = False
        self.fail_on_send = fail_on_send

    def send(self, msg):
        if self.fail_on_send:
            raise OSError("MIDI send failed")
        self.messages.append(msg)

    def close(self):
        self.closed = True


def make_bridge(step_size=1, channel=15, outport=None, queue_maxsize=bridge.DEFAULT_QUEUE_MAXSIZE):
    port = outport or FakeOutport()
    with mock.patch("bridge.mido.open_output", return_value=port):
        instance = bridge.KeychronMidiBridge(
            step_size=step_size,
            channel=channel,
            queue_maxsize=queue_maxsize,
        )
    return instance, port


class TestForegroundAppGating(unittest.TestCase):
    def test_exact_bundle_id_matching(self):
        with mock.patch("bridge.get_frontmost_bundle_id", return_value="com.ableton.live"):
            self.assertTrue(bridge.is_ableton_frontmost())

        for non_live in (
            "",
            "com.apple.finder",
            "com.example.live.notes",
            "com.ableton.live.other",
            "com.ableton.installer",
            "ableton live 12",
        ):
            with self.subTest(bundle_id=non_live):
                with mock.patch("bridge.get_frontmost_bundle_id", return_value=non_live):
                    self.assertFalse(bridge.is_ableton_frontmost())

    def test_f13_f14_f15_numpad_gated_when_not_frontmost(self):
        inst, port = make_bridge()
        numpad_1 = bridge.keyboard.KeyCode.from_vk(83)
        with mock.patch("bridge.is_ableton_frontmost", return_value=False), \
             mock.patch("bridge.subprocess.run") as run_mock, \
             mock.patch.object(inst, "_get_live_modifiers", return_value=(False, False, True, False)):
            inst.on_press(numpad_1)
            inst.on_press(bridge.keyboard.Key.f13)
            inst.on_press(bridge.keyboard.Key.f14)
            inst.on_press(bridge.keyboard.Key.f15)

            run_mock.assert_not_called()
            self.assertEqual(port.messages, [])

    def test_release_still_fires_after_focus_loss(self):
        inst, port = make_bridge()
        numpad_1 = bridge.keyboard.KeyCode.from_vk(83)
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch.object(inst, "_get_live_modifiers", return_value=(False, False, True, False)):
            inst.on_press(numpad_1)
            inst.on_press(bridge.keyboard.Key.f14)
            inst.on_press(bridge.keyboard.Key.f15)

        self.assertEqual(
            [(m.control, m.value) for m in port.messages],
            [(91, 127), (bridge.CC_BTN_F14, 127), (bridge.CC_BTN_F15, 127)],
        )

        # Lose focus before releasing.
        with mock.patch("bridge.is_ableton_frontmost", return_value=False):
            inst.on_release(numpad_1)
            inst.on_release(bridge.keyboard.Key.f14)
            inst.on_release(bridge.keyboard.Key.f15)

        self.assertEqual(
            [(m.control, m.value) for m in port.messages],
            [
                (91, 127),
                (bridge.CC_BTN_F14, 127),
                (bridge.CC_BTN_F15, 127),
                (91, 0),
                (bridge.CC_BTN_F14, 0),
                (bridge.CC_BTN_F15, 0),
            ],
        )

    def test_global_volume_gestures_pass_through_quartz_tap(self):
        inst, _ = make_bridge()
        fake_event = object()

        def fake_field(event, field):
            return bridge.VK_F19 if field == bridge.kCGKeyboardEventKeycode else 0

        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=fake_field), \
             mock.patch("bridge.coregraphics.CGEventGetFlags", return_value=0):
            # Plain knob rotation -> pass through to Hammerspoon
            self.assertIs(inst._quartz_tap_callback(None, bridge.kCGEventKeyDown, fake_event, None), fake_event)
            self.assertTrue(inst.event_queue.empty())

        opt_shift = bridge.kCGEventFlagMaskAlternate | bridge.kCGEventFlagMaskShift
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=fake_field), \
             mock.patch("bridge.coregraphics.CGEventGetFlags", return_value=opt_shift):
            # Option + Shift + knob -> pass through to Hammerspoon
            self.assertIs(inst._quartz_tap_callback(None, bridge.kCGEventKeyDown, fake_event, None), fake_event)
            self.assertTrue(inst.event_queue.empty())

        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=fake_field), \
             mock.patch("bridge.coregraphics.CGEventGetFlags", return_value=bridge.kCGEventFlagMaskCommand):
            # Cmd + knob -> consumed and queued for Ableton
            self.assertIsNone(inst._quartz_tap_callback(None, bridge.kCGEventKeyDown, fake_event, None))
            self.assertEqual(inst.event_queue.get(timeout=0), ("rotate", True, (True, False, False, False)))


class TestMidiInitAndCliValidation(unittest.TestCase):
    def test_virtual_port_failure_without_fallback_raises(self):
        with mock.patch("bridge.mido.open_output", side_effect=RuntimeError("CoreMIDI unavailable")) as open_mock:
            with self.assertRaises(RuntimeError) as ctx:
                bridge.KeychronMidiBridge()
        self.assertIn("Refusing to fall back silently", str(ctx.exception))
        open_mock.assert_called_once_with(bridge.MIDI_PORT_NAME, virtual=True)

    def test_virtual_port_failure_with_explicit_fallback(self):
        port = FakeOutport()
        with mock.patch("bridge.mido.open_output", side_effect=[RuntimeError("no virtual"), port]) as open_mock:
            inst = bridge.KeychronMidiBridge(fallback_port="IAC Driver Bus 1")
        self.assertIs(inst.outport, port)
        self.assertEqual(
            open_mock.call_args_list,
            [
                mock.call(bridge.MIDI_PORT_NAME, virtual=True),
                mock.call("IAC Driver Bus 1"),
            ],
        )

    def test_virtual_port_and_fallback_failure_raises(self):
        with mock.patch(
            "bridge.mido.open_output",
            side_effect=[RuntimeError("no virtual"), OSError("port missing")],
        ):
            with self.assertRaises(RuntimeError) as ctx:
                bridge.KeychronMidiBridge(fallback_port="Missing Port")
        self.assertIn("Missing Port", str(ctx.exception))

    def test_cli_validation(self):
        args = bridge.parse_args(["--step", "2", "--channel", "16"])
        self.assertEqual(args.step, 2)
        self.assertEqual(args.channel, 16)
        self.assertIsNone(args.fallback_port)

        for bad_args in (
            ["--channel", "0"],
            ["--channel", "17"],
            ["--step", "0"],
            ["--step", "64"],
        ):
            with self.subTest(bad_args=bad_args):
                with self.assertRaises(SystemExit):
                    bridge.parse_args(bad_args)

    def test_constructor_validation(self):
        with self.assertRaises(ValueError):
            make_bridge(step_size=0)
        with self.assertRaises(ValueError):
            make_bridge(step_size=64)
        with self.assertRaises(ValueError):
            make_bridge(channel=-1)
        with self.assertRaises(ValueError):
            make_bridge(channel=16)

    def test_send_error_does_not_crash(self):
        port = FakeOutport(fail_on_send=True)
        inst, _ = make_bridge(outport=port)
        # Should log and swallow rather than raising out of event handler
        inst._send_button_press(bridge.CC_BTN_F14, "F14 Button")
        inst._handle_knob_rotate(clockwise=True, modifiers=(True, False, False, False))


class TestModifierTrackingAndButtonLifecycle(unittest.TestCase):
    def test_left_and_right_modifiers_tracked_independently(self):
        inst, _ = make_bridge()
        inst.on_press(bridge.keyboard.Key.shift_l)
        inst.on_press(bridge.keyboard.Key.shift_r)
        self.assertTrue(inst.shift_pressed)

        inst.on_release(bridge.keyboard.Key.shift_l)
        self.assertTrue(inst.shift_pressed)

        inst.on_release(bridge.keyboard.Key.shift_r)
        self.assertFalse(inst.shift_pressed)

    def test_modifier_reconciliation_clears_stale_pressed_state(self):
        inst, _ = make_bridge()
        inst.on_press(bridge.keyboard.Key.cmd_l)
        self.assertTrue(inst.cmd_pressed)

        with mock.patch("bridge.coregraphics.CGEventSourceFlagsState", return_value=0):
            mods = inst._get_live_modifiers()
        self.assertEqual(mods, (False, False, False, False))
        self.assertFalse(inst.cmd_pressed)

    def test_autorepeat_suppressed_for_f13_f14_numpad(self):
        inst, port = make_bridge()
        numpad_1 = bridge.keyboard.KeyCode.from_vk(83)
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.subprocess.run") as run_mock, \
             mock.patch.object(inst, "_get_live_modifiers", return_value=(False, False, True, False)):
            inst.on_press(bridge.keyboard.Key.f13)
            inst.on_press(bridge.keyboard.Key.f13)
            inst.on_press(bridge.keyboard.Key.f14)
            inst.on_press(bridge.keyboard.Key.f14)
            inst.on_press(numpad_1)
            inst.on_press(numpad_1)

            run_mock.assert_called_once()
        self.assertEqual(
            [(m.control, m.value) for m in port.messages],
            [(bridge.CC_BTN_F14, 127), (91, 127)],
        )

    def test_numpad_release_without_matching_press_is_ignored(self):
        inst, port = make_bridge()
        numpad_2 = bridge.keyboard.KeyCode.from_vk(84)
        inst.on_release(numpad_2)
        self.assertEqual(port.messages, [])

    def test_f18_click_pairs_only_pressed_cc_and_handles_focus_loss(self):
        inst, port = make_bridge()
        inst.running = True
        fake_event = object()

        def field_fn(event, field):
            return bridge.VK_F18 if field == bridge.kCGKeyboardEventKeycode else 0

        def repeat_field_fn(event, field):
            if field == bridge.kCGKeyboardEventKeycode:
                return bridge.VK_F18
            if field == bridge.kCGKeyboardEventAutorepeat:
                return 1
            return 0

        # Press Shift + F18 while Live is frontmost
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=field_fn), \
             mock.patch("bridge.coregraphics.CGEventGetFlags", return_value=bridge.kCGEventFlagMaskShift):
            self.assertIsNone(inst._quartz_tap_callback(None, bridge.kCGEventKeyDown, fake_event, None))

        # Autorepeat while still held is consumed but not enqueued again
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=repeat_field_fn), \
             mock.patch("bridge.coregraphics.CGEventGetFlags", return_value=bridge.kCGEventFlagMaskShift):
            self.assertIsNone(inst._quartz_tap_callback(None, bridge.kCGEventKeyDown, fake_event, None))

        # Release F18 AFTER Live lost focus -> still enqueues click_up and consumes release
        with mock.patch("bridge.is_ableton_frontmost", return_value=False), \
             mock.patch("bridge.coregraphics.CGEventGetIntegerValueField", side_effect=field_fn):
            self.assertIsNone(inst._quartz_tap_callback(None, bridge.kCGEventKeyUp, fake_event, None))

        # Process the two queued items
        items = [inst.event_queue.get(timeout=0), inst.event_queue.get(timeout=0)]
        self.assertTrue(inst.event_queue.empty())
        for item in items:
            if item[0] == "click_down":
                cc, label = inst._resolve_click_action(item[1])
                inst._active_click_cc = cc
                inst._send_button_press(cc, label)
            elif item[0] == "click_up":
                cc = inst._active_click_cc
                inst._active_click_cc = None
                inst._send_button_release(cc, "Click")

        # Only CC_DEVICE_ON_OFF (87) should have been pressed and released
        self.assertEqual(
            [(m.control, m.value) for m in port.messages],
            [(bridge.CC_DEVICE_ON_OFF, 127), (bridge.CC_DEVICE_ON_OFF, 0)],
        )

    def test_f15_command_ignored_and_plain_pairs_release(self):
        inst, port = make_bridge()
        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch.object(inst, "_get_live_modifiers", return_value=(True, False, False, False)):
            inst.on_press(bridge.keyboard.Key.f15)
        inst.on_release(bridge.keyboard.Key.f15)
        self.assertEqual(port.messages, [])

        with mock.patch("bridge.is_ableton_frontmost", return_value=True), \
             mock.patch.object(inst, "_get_live_modifiers", return_value=(False, False, False, False)):
            inst.on_press(bridge.keyboard.Key.f15)
        with mock.patch("bridge.is_ableton_frontmost", return_value=False):
            inst.on_release(bridge.keyboard.Key.f15)
        self.assertEqual(
            [(m.control, m.value) for m in port.messages],
            [(bridge.CC_BTN_F15, 127), (bridge.CC_BTN_F15, 0)],
        )

    def test_knob_rotation_modifier_precedence(self):
        inst, port = make_bridge(step_size=2)
        # (cmd, shift, ctrl, opt)
        cases = [
            ((False, True, True, False), bridge.CC_CUE_VOLUME, 66),
            ((True, True, False, False), bridge.CC_PAN, 66),
            ((False, True, False, False), bridge.CC_TIMELINE_SCRUB, 66),
            ((True, False, False, False), bridge.CC_VOLUME, 66),
            ((False, False, True, False), bridge.CC_DEVICE_NAV, 66),
            ((False, False, False, True), bridge.CC_CLIP_GAIN, 66),
        ]
        for mods, expected_cc, expected_val in cases:
            with self.subTest(mods=mods):
                port.messages.clear()
                inst._handle_knob_rotate(clockwise=True, modifiers=mods)
                self.assertEqual(len(port.messages), 1)
                self.assertEqual(port.messages[0].control, expected_cc)
                self.assertEqual(port.messages[0].value, expected_val)


class TestBoundedQueueAndShutdown(unittest.TestCase):
    def test_overflow_evicts_oldest_rotate_and_preserves_click_events(self):
        q = bridge.BoundedEventQueue(maxsize=3)
        self.assertTrue(q.put(("rotate", True, (True, False, False, False))))
        self.assertTrue(q.put(("click_down", (False, False, False, False))))
        self.assertTrue(q.put(("rotate", False, (True, False, False, False))))
        # Queue is now full; click_up must evict the oldest rotate, not drop click_up.
        self.assertTrue(q.put(("click_up", None)))

        self.assertEqual(len(q), 3)
        self.assertEqual(q.dropped_events, 1)
        self.assertEqual(
            [q.get(timeout=0), q.get(timeout=0), q.get(timeout=0)],
            [
                ("click_down", (False, False, False, False)),
                ("rotate", False, (True, False, False, False)),
                ("click_up", None),
            ],
        )

    def test_overflow_drops_new_event_when_only_clicks_pending(self):
        q = bridge.BoundedEventQueue(maxsize=2)
        self.assertTrue(q.put(("click_down", (False, False, False, False))))
        self.assertTrue(q.put(("click_up", None)))
        self.assertFalse(q.put(("rotate", True, (True, False, False, False))))
        self.assertEqual(q.dropped_events, 1)
        self.assertEqual(len(q), 2)

    def test_cleanup_stops_listener_and_worker_before_closing_outport(self):
        order = []

        class RecordingOutport(FakeOutport):
            def close(self):
                order.append("outport.close")
                super().close()

        class RecordingListener:
            def is_alive(self):
                return True

            def stop(self):
                order.append("listener.stop")

            def join(self, timeout=None):
                order.append("listener.join")

        class RecordingWorker:
            def is_alive(self):
                return True

            def join(self, timeout=None):
                order.append("worker.join")

        class RecordingLock:
            def release(self):
                order.append("lock.release")

        port = RecordingOutport()
        with mock.patch("bridge.mido.open_output", return_value=port):
            inst = bridge.KeychronMidiBridge(instance_lock=RecordingLock())
        inst.listener = RecordingListener()
        inst.worker_thread = RecordingWorker()

        inst.cleanup()
        # Idempotent second call should do nothing.
        inst.cleanup()

        self.assertEqual(
            order,
            ["listener.stop", "listener.join", "worker.join", "outport.close", "lock.release"],
        )

    def test_partial_startup_failure_runs_cleanup_and_closes_port(self):
        inst, port = make_bridge()
        with mock.patch.object(inst, "_init_quartz_tap", side_effect=RuntimeError("no accessibility")):
            with self.assertRaises(RuntimeError):
                inst.run()
        self.assertFalse(inst.running)
        self.assertTrue(port.closed)
        self.assertIsNone(inst.worker_thread)

    def test_rapid_rotation_drains_cleanly_on_shutdown(self):
        inst, port = make_bridge(queue_maxsize=8)
        inst.running = True
        worker = threading.Thread(target=inst._event_worker, daemon=True)
        inst.worker_thread = worker
        worker.start()

        for i in range(50):
            inst.event_queue.put(("rotate", (i % 2 == 0), (True, False, False, False)))

        inst.cleanup()
        self.assertTrue(port.closed)
        self.assertLessEqual(len(port.messages), 50)
        self.assertGreater(len(port.messages), 0)


class TestSingleInstanceLock(unittest.TestCase):
    def test_prevents_concurrent_acquisition_and_allows_rapid_restart(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = os.path.join(tmpdir, "bridge.lock")
            lock1 = bridge.InstanceLock(path=lock_path)
            lock2 = bridge.InstanceLock(path=lock_path)

            lock1.acquire()
            try:
                with self.assertRaises(bridge.AlreadyRunningError):
                    lock2.acquire()
            finally:
                lock1.release()

            # Rapid restart immediately reacquires after release.
            lock2.acquire()
            lock2.release()

    def test_stale_lock_file_is_reacquired_safely(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = os.path.join(tmpdir, "stale.lock")
            with open(lock_path, "w", encoding="ascii") as f:
                f.write("999999\n")

            lock = bridge.InstanceLock(path=lock_path)
            lock.acquire()
            try:
                with open(lock_path, "r", encoding="ascii") as f:
                    self.assertEqual(f.read().strip(), str(os.getpid()))
            finally:
                lock.release()

    def test_main_exits_nonzero_when_already_locked(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = os.path.join(tmpdir, "bridge.lock")
            existing = bridge.InstanceLock(path=lock_path)
            existing.acquire()
            try:
                with mock.patch("bridge.mido.open_output") as open_mock:
                    code = bridge.main(["--lock-file", lock_path])
                self.assertEqual(code, 1)
                open_mock.assert_not_called()
            finally:
                existing.release()


if __name__ == "__main__":
    unittest.main()
