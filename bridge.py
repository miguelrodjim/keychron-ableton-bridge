#!/usr/bin/env python3
"""
Keychron Rotary Knob & NumPad to Virtual MIDI Bridge for Ableton Live
Translates Keychron F13-F19 and NumPad 1-9 keystrokes into clean MIDI CC messages.
Dynamically tracks Command (CMD), Control (CTRL), and Shift modifiers.
Uses selective macOS Quartz CGEventTap to suppress raw F17/F18/F19 key events when Ableton Live is frontmost.
"""

import sys
import os
import time
import errno
import fcntl
import signal
import tempfile
import subprocess
import argparse
import ctypes
import collections
import threading
import mido
from pynput import keyboard


# Load CoreGraphics & CoreFoundation
coregraphics = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
corefoundation = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
objc = ctypes.CDLL('/usr/lib/libobjc.dylib')

# CoreGraphics function signatures
coregraphics.CGEventGetFlags.argtypes = [ctypes.c_void_p]
coregraphics.CGEventGetFlags.restype = ctypes.c_uint64
coregraphics.CGEventSourceFlagsState.argtypes = [ctypes.c_uint32]
coregraphics.CGEventSourceFlagsState.restype = ctypes.c_uint64

coregraphics.CGEventTapCreate.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_void_p]
coregraphics.CGEventTapCreate.restype = ctypes.c_void_p
coregraphics.CGEventTapEnable.argtypes = [ctypes.c_void_p, ctypes.c_bool]
coregraphics.CGEventTapEnable.restype = None
coregraphics.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
coregraphics.CGEventGetIntegerValueField.restype = ctypes.c_int64

# CoreFoundation function signatures
corefoundation.CFMachPortCreateRunLoopSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
corefoundation.CFMachPortCreateRunLoopSource.restype = ctypes.c_void_p
corefoundation.CFRunLoopGetCurrent.argtypes = []
corefoundation.CFRunLoopGetCurrent.restype = ctypes.c_void_p
corefoundation.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
corefoundation.CFRunLoopAddSource.restype = None
corefoundation.CFRunLoopRemoveSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
corefoundation.CFRunLoopRemoveSource.restype = None
corefoundation.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
corefoundation.CFRunLoopRunInMode.restype = ctypes.c_int32
corefoundation.CFRelease.argtypes = [ctypes.c_void_p]

kCFRunLoopCommonModes = ctypes.c_void_p.in_dll(corefoundation, 'kCFRunLoopCommonModes')
kCFRunLoopDefaultMode = ctypes.c_void_p.in_dll(corefoundation, 'kCFRunLoopDefaultMode')

# CoreGraphics Constants
kCGHIDEventTap = 0
kCGSessionEventTap = 1
kCGHeadInsertEventTap = 0
kCGEventTapOptionDefault = 0

kCGEventKeyDown = 10
kCGEventKeyUp = 11
kCGEventTapDisabledByTimeout = 0xFFFFFFFF
kCGEventTapDisabledByUserInput = 0xFFFFFFFE
kCGKeyboardEventAutorepeat = 8
kCGKeyboardEventKeycode = 9

# Virtual Key Codes for Knob / Wheel
VK_F17 = 64  # Rotate CCW
VK_F18 = 79  # Click
VK_F19 = 80  # Rotate CW

# CoreGraphics modifier flag bitmasks
kCGEventFlagMaskCommand   = 0x00100000
kCGEventFlagMaskShift     = 0x00020000
kCGEventFlagMaskControl   = 0x00040000
kCGEventFlagMaskAlternate = 0x00080000

# Objective-C messaging setup for frontmost app check
objc.objc_getClass.argtypes = [ctypes.c_char_p]
objc.objc_getClass.restype = ctypes.c_void_p
objc.sel_registerName.argtypes = [ctypes.c_char_p]
objc.sel_registerName.restype = ctypes.c_void_p

_msgSend_void = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(('objc_msgSend', objc))
_msgSend_char_p = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p)(('objc_msgSend', objc))

_NSWorkspace_class = objc.objc_getClass(b'NSWorkspace')
_sel_sharedWorkspace = objc.sel_registerName(b'sharedWorkspace')
_sel_frontmostApplication = objc.sel_registerName(b'frontmostApplication')
_sel_bundleIdentifier = objc.sel_registerName(b'bundleIdentifier')
_sel_UTF8String = objc.sel_registerName(b'UTF8String')

ABLETON_BUNDLE_IDS = frozenset({
    "com.ableton.live",
})


def get_frontmost_bundle_id():
    try:
        ws = _msgSend_void(_NSWorkspace_class, _sel_sharedWorkspace)
        if not ws:
            return ""
        app = _msgSend_void(ws, _sel_frontmostApplication)
        if not app:
            return ""

        bundle_id_ptr = _msgSend_void(app, _sel_bundleIdentifier)
        if not bundle_id_ptr:
            return ""

        s = _msgSend_char_p(bundle_id_ptr, _sel_UTF8String)
        if not s:
            return ""

        return s.decode('utf-8', errors='ignore').strip().lower()
    except Exception:
        return ""


def is_ableton_frontmost():
    return get_frontmost_bundle_id() in ABLETON_BUNDLE_IDS


# CGEventTap callback prototype
CGEventTapCallBack = ctypes.CFUNCTYPE(
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_void_p,
    ctypes.c_void_p
)

# MIDI Settings
MIDI_PORT_NAME = "Keychron K17 Max MIDI"
MIDI_CHANNEL = 15

# CC Assignments
CC_DEVICE_NAV = 88
CC_VOLUME = 80
CC_PAN = 85
CC_TIMELINE_SCRUB = 89
CC_CLIP_GAIN = 90

CC_PLUGIN_TOGGLE = 81
CC_DEVICE_ON_OFF = 87

CC_BTN_F14 = 101
CC_BTN_F15 = 102
CC_MONITORING_MODE = 103
CC_CUE_VOLUME = 104

NUMPAD_VK_MAP = {
    83: (91, 1),
    84: (92, 2),
    85: (93, 3),
    86: (94, 4),
    87: (95, 5),
    88: (96, 6),
    89: (97, 7),
    91: (98, 8),
    92: (99, 9)
}

SHIFT_KEYS = {keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r}
CTRL_KEYS  = {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}
CMD_KEYS   = {keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r}
OPT_KEYS   = {keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r}


MIN_STEP_SIZE = 1
MAX_STEP_SIZE = 63
MIN_MIDI_CHANNEL = 1
MAX_MIDI_CHANNEL = 16
DEFAULT_QUEUE_MAXSIZE = 64
DEFAULT_LOCK_FILE = os.path.join(tempfile.gettempdir(), "keychron-ableton-bridge.lock")


class AlreadyRunningError(RuntimeError):
    """Raised when another instance of the bridge already holds the instance lock."""


class InstanceLock:
    """Non-blocking OS advisory lock preventing concurrent bridge instances.

    Uses fcntl.flock() so stale lock files left by crashed/SIGKILL'd processes
    are automatically released by the kernel and can be reacquired safely.
    The lock file is intentionally not unlinked on release to avoid inode races.
    """

    def __init__(self, path=DEFAULT_LOCK_FILE):
        self.path = path
        self._fd = None

    def acquire(self):
        if self._fd is not None:
            return
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as err:
            existing_pid = self._read_pid(fd)
            os.close(fd)
            if err.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                pid_msg = f" (PID {existing_pid})" if existing_pid else ""
                raise AlreadyRunningError(
                    f"Another Keychron MIDI Bridge instance is already running{pid_msg} (lock: {self.path})."
                ) from err
            raise

        self._fd = fd
        self._write_pid(fd, os.getpid())

    def release(self):
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def _read_pid(fd):
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 32).decode("ascii", errors="ignore").strip()
            return raw if raw.isdigit() else None
        except OSError:
            return None

    @staticmethod
    def _write_pid(fd, pid):
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, f"{pid}\n".encode("ascii"))
        except OSError:
            pass


class BoundedEventQueue:
    """Thread-safe non-blocking bounded queue with rotate coalescing on overflow.

    Policy:
    - Never blocks the producer (safe for Quartz CGEventTap callbacks).
    - On overflow, evicts the oldest pending 'rotate' event before dropping
      any new event so button lifecycle ('click_down' / 'click_up') is preserved.
    """

    def __init__(self, maxsize=DEFAULT_QUEUE_MAXSIZE):
        if maxsize < 1:
            raise ValueError(f"queue maxsize must be >= 1, got {maxsize}")
        self.maxsize = maxsize
        self._deque = collections.deque()
        self._cond = threading.Condition()
        self._closed = False
        self.dropped_events = 0

    def put(self, item):
        with self._cond:
            if self._closed:
                return False
            if len(self._deque) >= self.maxsize:
                if not self._evict_oldest_rotate():
                    self.dropped_events += 1
                    return False
                self.dropped_events += 1
            self._deque.append(item)
            self._cond.notify()
            return True

    def _evict_oldest_rotate(self):
        for idx, queued in enumerate(self._deque):
            if queued and queued[0] == 'rotate':
                del self._deque[idx]
                return True
        return False

    def get(self, timeout=0.1):
        with self._cond:
            if not self._deque and not self._closed:
                self._cond.wait(timeout=timeout)
            if not self._deque:
                return None
            return self._deque.popleft()

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def __len__(self):
        with self._cond:
            return len(self._deque)

    def empty(self):
        with self._cond:
            return len(self._deque) == 0


def _validate_step_size(step_size):
    if not (MIN_STEP_SIZE <= step_size <= MAX_STEP_SIZE):
        raise ValueError(
            f"Step size must be between {MIN_STEP_SIZE} and {MAX_STEP_SIZE}, got {step_size}."
        )
    return step_size


def _validate_channel_index(channel):
    if not (0 <= channel <= 15):
        raise ValueError(
            f"MIDI channel index must be between 0 and 15 (CLI {MIN_MIDI_CHANNEL}-{MAX_MIDI_CHANNEL}), got {channel}."
        )
    return channel


class KeychronMidiBridge:
    def __init__(
        self,
        step_size=1,
        channel=MIDI_CHANNEL,
        fallback_port=None,
        queue_maxsize=DEFAULT_QUEUE_MAXSIZE,
        instance_lock=None,
        verbose=False,
    ):
        self.step_size = _validate_step_size(step_size)
        self.channel = _validate_channel_index(channel)
        self.fallback_port = fallback_port
        self.verbose = verbose
        self._instance_lock = instance_lock
        self._state_lock = threading.RLock()
        self._cleanup_lock = threading.Lock()
        self._cleaned_up = False
        self._stop_event = threading.Event()
        self._pressed_shift = set()
        self._pressed_ctrl = set()
        self._pressed_cmd = set()
        self._pressed_opt = set()
        self._f13_active = False
        self._f14_active = False
        self._f15_action = None
        self._f18_tap_active = False
        self._active_click_cc = None
        self._active_numpad_ccs = {}

        self.tap_port = None
        self.tap_source = None
        self.run_loop = None
        self._tap_callback_ref = None
        self.listener = None

        self.event_queue = BoundedEventQueue(maxsize=queue_maxsize)
        self.worker_thread = None
        self.running = False

        self.outport = self._open_midi_output(fallback_port=fallback_port)

        print(f"[MIDI] Channel: {self.channel + 1} (isolated from Arturia)")
        if self.verbose:
            print("[READY] Control layers active:")
            print("   - CTRL + Knob         -> Device/Plugin Navigation (CC 88)")
            print("   - CMD + Knob          -> Track Volume (CC 80, 0.5 dB steps)")
            print("   - CMD + Shift + Knob  -> Track Pan (CC 85, 5 pt steps)")
            print("   - Ctrl + Shift + Knob -> Cue Volume (CC 104)")
            print("   - Click (F18)         -> Toggle Plugin Window (CC 81)")
            print("   - Shift + Click (F18) -> Toggle Device On/Off A/B (CC 87)")
            print("   - Ctrl+Cmd+Click(F18) -> Cycle Track Monitoring Mode (CC 103)")
            print("   - NumPad 1-9          -> Marker/Locator Jump 1-9 (CC 91-99)")
            print("   - F13                 -> Open Plugin Menu")
            print("   - F14, F15            -> Metronome, Main Mono (CC 101, 102)")
            print("=" * 70)

    def _open_midi_output(self, fallback_port=None):
        try:
            outport = mido.open_output(MIDI_PORT_NAME, virtual=True)
            print(f"[MIDI] Virtual port created: '{MIDI_PORT_NAME}'")
            return outport
        except Exception as virtual_err:
            if fallback_port:
                print(
                    f"[WARN] Could not create virtual MIDI port '{MIDI_PORT_NAME}' ({virtual_err}). "
                    f"Trying explicit fallback port '{fallback_port}'..."
                )
                try:
                    outport = mido.open_output(fallback_port)
                    print(f"[MIDI] Connected to fallback port: '{fallback_port}'")
                    return outport
                except Exception as fallback_err:
                    raise RuntimeError(
                        f"Failed to create virtual MIDI port '{MIDI_PORT_NAME}' ({virtual_err}) "
                        f"and failed to open explicit fallback port '{fallback_port}' ({fallback_err}). "
                        "Check CoreMIDI availability, macOS permissions, and python-rtmidi installation."
                    ) from fallback_err

            raise RuntimeError(
                f"Failed to create virtual MIDI port '{MIDI_PORT_NAME}': {virtual_err}. "
                "Refusing to fall back silently to an arbitrary system port. "
                "Check CoreMIDI availability, macOS permissions, and python-rtmidi installation, "
                "or pass --fallback-port <PORT_NAME> explicitly."
            ) from virtual_err

    @property
    def shift_pressed(self):
        with self._state_lock:
            return bool(self._pressed_shift)

    @property
    def ctrl_pressed(self):
        with self._state_lock:
            return bool(self._pressed_ctrl)

    @property
    def cmd_pressed(self):
        with self._state_lock:
            return bool(self._pressed_cmd)

    @property
    def opt_pressed(self):
        with self._state_lock:
            return bool(self._pressed_opt)

    def _get_live_modifiers(self, event=None):
        if event is not None:
            flags = coregraphics.CGEventGetFlags(event)
        else:
            flags = coregraphics.CGEventSourceFlagsState(0) | coregraphics.CGEventSourceFlagsState(1)
        cmd = bool(flags & kCGEventFlagMaskCommand)
        shift = bool(flags & kCGEventFlagMaskShift)
        ctrl = bool(flags & kCGEventFlagMaskControl)
        opt = bool(flags & kCGEventFlagMaskAlternate)
        with self._state_lock:
            # Reconcile tracked left/right key sets with authoritative OS modifier flags
            # so a missed key-up event (e.g., across focus changes) never leaves a modifier stuck.
            if not cmd:
                self._pressed_cmd.clear()
            if not shift:
                self._pressed_shift.clear()
            if not ctrl:
                self._pressed_ctrl.clear()
            if not opt:
                self._pressed_opt.clear()
        return cmd, shift, ctrl, opt

    def _resolve_click_action(self, modifiers):
        cmd, shift, ctrl, _opt = modifiers
        if shift:
            return CC_DEVICE_ON_OFF, "Shift + Click (Plugin On/Off A-B)"
        if ctrl and cmd:
            return CC_MONITORING_MODE, "Ctrl + Cmd + Click (Monitoring Mode)"
        return CC_PLUGIN_TOGGLE, "Click (Toggle Plugin Window)"

    def _event_worker(self):
        while self.running or not self.event_queue.empty():
            item = self.event_queue.get(timeout=0.1)
            if item is None:
                if not self.running:
                    break
                continue

            try:
                task_type = item[0]
                if task_type == 'rotate':
                    _, clockwise, modifiers = item
                    self._handle_knob_rotate(clockwise=clockwise, modifiers=modifiers)
                elif task_type == 'click_down':
                    _, modifiers = item
                    with self._state_lock:
                        if self._active_click_cc is not None:
                            continue
                        cc, label = self._resolve_click_action(modifiers)
                        self._active_click_cc = cc
                    self._send_button_press(cc, label)
                elif task_type == 'click_up':
                    with self._state_lock:
                        cc = self._active_click_cc
                        self._active_click_cc = None
                    if cc is not None:
                        self._send_button_release(cc, "Click")
            except Exception as e:
                print(f"[ERROR] processing queued event: {e}")

    def _quartz_tap_callback(self, proxy, event_type, event, refcon):
        if event_type in (kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput):
            if self.tap_port:
                coregraphics.CGEventTapEnable(self.tap_port, True)
            return event

        if event_type in (kCGEventKeyDown, kCGEventKeyUp):
            keycode = coregraphics.CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
            if keycode in (VK_F17, VK_F18, VK_F19):
                if keycode == VK_F18 and event_type == kCGEventKeyUp:
                    with self._state_lock:
                        was_active = self._f18_tap_active
                        self._f18_tap_active = False
                    if was_active:
                        self.event_queue.put(('click_up', None))
                        return None
                    return event

                if is_ableton_frontmost():
                    modifiers = self._get_live_modifiers(event)
                    cmd, shift, ctrl, opt = modifiers
                    if keycode != VK_F18 and not cmd and not ctrl and shift == opt:
                        # Both global volume gestures belong to the Hammerspoon tap.
                        return event
                    if event_type == kCGEventKeyDown:
                        if keycode == VK_F17:
                            self.event_queue.put(('rotate', False, modifiers))
                        elif keycode == VK_F19:
                            self.event_queue.put(('rotate', True, modifiers))
                        elif keycode == VK_F18:
                            is_repeat = bool(
                                coregraphics.CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat)
                            )
                            if not is_repeat:
                                with self._state_lock:
                                    should_enqueue = not self._f18_tap_active
                                    self._f18_tap_active = True
                                if should_enqueue:
                                    self.event_queue.put(('click_down', modifiers))

                    # Return None to consume F17/F18/F19 key events so Ableton/macOS receives no raw key press
                    return None

        return event

    def _init_quartz_tap(self):
        self._tap_callback_ref = CGEventTapCallBack(self._quartz_tap_callback)
        mask = (1 << kCGEventKeyDown) | (1 << kCGEventKeyUp)

        self.tap_port = coregraphics.CGEventTapCreate(
            kCGHIDEventTap,
            kCGHeadInsertEventTap,
            kCGEventTapOptionDefault,
            mask,
            self._tap_callback_ref,
            None
        )

        if not self.tap_port:
            # Fallback to session tap
            self.tap_port = coregraphics.CGEventTapCreate(
                kCGSessionEventTap,
                kCGHeadInsertEventTap,
                kCGEventTapOptionDefault,
                mask,
                self._tap_callback_ref,
                None
            )

        if not self.tap_port:
            raise RuntimeError(
                "Unable to create macOS Quartz CGEventTap for F17/F18/F19 key suppression. "
                "Please ensure Terminal / Python has Accessibility permissions in macOS System Settings."
            )

        self.tap_source = corefoundation.CFMachPortCreateRunLoopSource(None, self.tap_port, 0)
        self.run_loop = corefoundation.CFRunLoopGetCurrent()
        corefoundation.CFRunLoopAddSource(self.run_loop, self.tap_source, kCFRunLoopCommonModes)
        coregraphics.CGEventTapEnable(self.tap_port, True)
        print("[QUARTZ] EventTap active: selective F17/F18/F19 suppression enabled when Ableton Live is frontmost.")

    def on_press(self, key):
        try:
            with self._state_lock:
                if key in SHIFT_KEYS:
                    self._pressed_shift.add(key)
                    return
                if key in CTRL_KEYS:
                    self._pressed_ctrl.add(key)
                    return
                if key in CMD_KEYS:
                    self._pressed_cmd.add(key)
                    return
                if key in OPT_KEYS:
                    self._pressed_opt.add(key)
                    return

            if hasattr(key, 'vk') and key.vk in NUMPAD_VK_MAP:
                with self._state_lock:
                    if key.vk in self._active_numpad_ccs:
                        return
                if not is_ableton_frontmost():
                    return
                _cmd, _shift, ctrl, _opt = self._get_live_modifiers()
                if ctrl:
                    cc_num, marker_idx = NUMPAD_VK_MAP[key.vk]
                    with self._state_lock:
                        if key.vk in self._active_numpad_ccs:
                            return
                        self._active_numpad_ccs[key.vk] = cc_num
                    self._send_button_press(cc_num, f"NumPad {marker_idx} -> Marker {marker_idx}")

            elif key == keyboard.Key.f13:
                with self._state_lock:
                    if self._f13_active:
                        return
                if not is_ableton_frontmost():
                    return
                with self._state_lock:
                    if self._f13_active:
                        return
                    self._f13_active = True
                if self.verbose:
                    print("[ACTION] F13 Button -> Open Plugin Menu")
                subprocess.run(["open", "hammerspoon://pluginmenu"])
            elif key == keyboard.Key.f14:
                with self._state_lock:
                    if self._f14_active:
                        return
                if not is_ableton_frontmost():
                    return
                with self._state_lock:
                    if self._f14_active:
                        return
                    self._f14_active = True
                self._send_button_press(CC_BTN_F14, "F14 Button")
            elif key == keyboard.Key.f15:
                with self._state_lock:
                    if self._f15_action is not None:
                        return
                if not is_ableton_frontmost():
                    return
                cmd, shift, ctrl, opt = self._get_live_modifiers()
                # Leave Command-F15 available without toggling Main Mono.
                action = 'ignored' if cmd and not (shift or ctrl or opt) else 'mono'
                with self._state_lock:
                    if self._f15_action is not None:
                        return
                    self._f15_action = action
                if action == 'mono':
                    self._send_button_press(CC_BTN_F15, "F15 Button")
        except Exception as e:
            print(f"[ERROR] handling key press: {e}")

    def on_release(self, key):
        try:
            with self._state_lock:
                if key in SHIFT_KEYS:
                    self._pressed_shift.discard(key)
                    return
                if key in CTRL_KEYS:
                    self._pressed_ctrl.discard(key)
                    return
                if key in CMD_KEYS:
                    self._pressed_cmd.discard(key)
                    return
                if key in OPT_KEYS:
                    self._pressed_opt.discard(key)
                    return

            if hasattr(key, 'vk') and key.vk in NUMPAD_VK_MAP:
                with self._state_lock:
                    cc_num = self._active_numpad_ccs.pop(key.vk, None)
                if cc_num is not None:
                    self._send_button_release(cc_num, "NumPad")

            elif key == keyboard.Key.f13:
                with self._state_lock:
                    self._f13_active = False
            elif key == keyboard.Key.f14:
                with self._state_lock:
                    was_active = self._f14_active
                    self._f14_active = False
                if was_active:
                    self._send_button_release(CC_BTN_F14, "F14 Button")
            elif key == keyboard.Key.f15:
                with self._state_lock:
                    action, self._f15_action = self._f15_action, None
                if action == 'mono':
                    self._send_button_release(CC_BTN_F15, "F15 Button")
        except Exception as e:
            print(f"[ERROR] handling key release: {e}")

    def _log_verbose(self, message):
        if self.verbose:
            print(message)

    def _handle_knob_rotate(self, clockwise=True, modifiers=None):
        val = min(127, 64 + self.step_size) if clockwise else max(0, 64 - self.step_size)
        direction = "CW" if clockwise else "CCW"

        if modifiers is None:
            cmd, shift, ctrl, opt = self._get_live_modifiers()
        else:
            cmd, shift, ctrl, opt = modifiers

        if ctrl and shift:
            self._send_cc(CC_CUE_VOLUME, val, "Ctrl + Shift + Knob (Cue Volume)")
            self._log_verbose(f"{direction} | Ctrl + Shift + Knob (Cue Volume) -> CC {CC_CUE_VOLUME} (Val {val})")

        elif cmd and shift:
            self._send_cc(CC_PAN, val, "CMD + Shift + Knob (Pan)")
            self._log_verbose(f"{direction} | CMD + Shift + Knob (Pan) -> CC {CC_PAN} (Val {val})")

        elif shift and not cmd and not ctrl and not opt:
            self._send_cc(CC_TIMELINE_SCRUB, val, "Shift + Knob (Timeline Scrub)")
            self._log_verbose(f"{direction} | Shift + Knob (Timeline Scrub) -> CC {CC_TIMELINE_SCRUB} (Val {val})")

        elif cmd and not ctrl and not opt:
            self._send_cc(CC_VOLUME, val, "CMD + Knob (Volume)")
            self._log_verbose(f"{direction} | CMD + Knob (Volume) -> CC {CC_VOLUME} (Val {val})")

        elif ctrl and not cmd and not opt:
            self._send_cc(CC_DEVICE_NAV, val, "CTRL + Knob (Device Nav)")
            self._log_verbose(f"{direction} | CTRL + Knob (Device Nav) -> CC {CC_DEVICE_NAV} (Val {val})")

        elif opt and not cmd and not ctrl and not shift:
            self._send_cc(CC_CLIP_GAIN, val, "Option + Knob (Clip Gain)")
            self._log_verbose(f"{direction} | Option + Knob (Clip Gain) -> CC {CC_CLIP_GAIN} (Val {val})")

    def _send_cc(self, cc, value, label):
        msg = mido.Message('control_change', channel=self.channel, control=cc, value=value)
        try:
            self.outport.send(msg)
        except Exception as e:
            print(f"[ERROR] Failed to send MIDI CC {cc} (Val {value}) for {label}: {e}")

    def _send_button_press(self, cc, name):
        self._log_verbose(f"[BTN] {name} Pressed -> CC {cc} (127)")
        self._send_cc(cc, 127, name)

    def _send_button_release(self, cc, name):
        self._send_cc(cc, 0, f"{name} Release")

    def request_stop(self):
        self.running = False
        self._stop_event.set()
        self.event_queue.close()

    def cleanup(self):
        with self._cleanup_lock:
            if self._cleaned_up:
                return
            self._cleaned_up = True

        # 1. Signal producers and worker to stop accepting/waiting for events.
        self.request_stop()

        # 2. Disable and tear down Quartz EventTap first so no new tap callbacks fire.
        if self.tap_port:
            try:
                coregraphics.CGEventTapEnable(self.tap_port, False)
            except Exception:
                pass
        if self.run_loop and self.tap_source:
            try:
                corefoundation.CFRunLoopRemoveSource(self.run_loop, self.tap_source, kCFRunLoopCommonModes)
            except Exception:
                pass
        if self.tap_source:
            try:
                corefoundation.CFRelease(self.tap_source)
            except Exception:
                pass
            self.tap_source = None
        if self.tap_port:
            try:
                corefoundation.CFRelease(self.tap_port)
            except Exception:
                pass
            self.tap_port = None

        # 3. Stop and join keyboard listener before closing MIDI output.
        listener = self.listener
        if listener is not None:
            try:
                if listener.is_alive():
                    listener.stop()
                listener.join(timeout=2.0)
            except Exception:
                pass
            self.listener = None

        # 4. Join worker thread before closing MIDI output so it never sends to a closed port.
        worker = self.worker_thread
        if worker is not None and worker is not threading.current_thread():
            try:
                if worker.is_alive():
                    worker.join(timeout=2.0)
            except Exception:
                pass
            self.worker_thread = None

        # 5. Close MIDI output port.
        outport = getattr(self, 'outport', None)
        if outport is not None:
            try:
                outport.close()
            except Exception:
                pass
            self.outport = None

        # 6. Release single-instance lock last.
        lock = self._instance_lock
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass
            self._instance_lock = None

    def run(self):
        self.running = True
        self._stop_event.clear()
        self._cleaned_up = False

        try:
            self.worker_thread = threading.Thread(target=self._event_worker, daemon=True)
            self.worker_thread.start()

            self._init_quartz_tap()

            self.listener = keyboard.Listener(
                on_press=self.on_press,
                on_release=self.on_release
            )
            self.listener.start()
            print("[RUNNING] Event tap & MIDI bridge active. Press Ctrl+C to exit.")
            while self.listener.is_alive() and not self._stop_event.is_set():
                corefoundation.CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.2, False)
        except KeyboardInterrupt:
            print("\n[STOPPING] Keychron MIDI Bridge terminating...")
        finally:
            self.cleanup()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Keychron Rotary Knob & NumPad to Virtual MIDI Bridge")
    parser.add_argument(
        '--step',
        type=int,
        default=1,
        help=f"Step multiplier {MIN_STEP_SIZE}-{MAX_STEP_SIZE} (default: 1)",
    )
    parser.add_argument(
        '--channel',
        type=int,
        default=16,
        help=f"MIDI Channel {MIN_MIDI_CHANNEL}-{MAX_MIDI_CHANNEL} (default: 16)",
    )
    parser.add_argument(
        '--fallback-port',
        type=str,
        default=None,
        help="Explicit named MIDI output port to use if virtual port creation fails",
    )
    parser.add_argument(
        '--lock-file',
        type=str,
        default=DEFAULT_LOCK_FILE,
        help=f"Path to single-instance lock file (default: {DEFAULT_LOCK_FILE})",
    )
    parser.add_argument(
        '--verbose',
        action='store_true',
        help="Log individual knob rotations, button presses, and startup control map",
    )
    args = parser.parse_args(argv)
    if not (MIN_STEP_SIZE <= args.step <= MAX_STEP_SIZE):
        parser.error(f"--step must be between {MIN_STEP_SIZE} and {MAX_STEP_SIZE} (got {args.step})")
    if not (MIN_MIDI_CHANNEL <= args.channel <= MAX_MIDI_CHANNEL):
        parser.error(f"--channel must be between {MIN_MIDI_CHANNEL} and {MAX_MIDI_CHANNEL} (got {args.channel})")
    return args


def main(argv=None):
    args = parse_args(argv)
    lock = InstanceLock(path=args.lock_file)
    try:
        lock.acquire()
    except Exception as exc:
        print(f"[FATAL ERROR] {exc}", file=sys.stderr)
        return 1

    try:
        bridge = KeychronMidiBridge(
            step_size=args.step,
            channel=args.channel - 1,
            fallback_port=args.fallback_port,
            instance_lock=lock,
            verbose=args.verbose,
        )
    except Exception as exc:
        lock.release()
        print(f"[FATAL ERROR] {exc}", file=sys.stderr)
        return 1

    def _handle_signal(signum, _frame):
        print(f"\n[STOPPING] Received signal {signum}, shutting down...")
        bridge.request_stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        bridge.run()
    except Exception as exc:
        print(f"[FATAL ERROR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
