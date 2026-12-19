# Shared Integration Protocol & Compatibility Matrix

This document defines the wire formats, gesture ownership, and compatibility expectations across the three repositories that power the Keychron K17 Max + Ableton Live 12 workflow:

- [`keychron-ableton-bridge`](https://github.com/miguelrodjim/keychron-ableton-bridge) — macOS key capture daemon and virtual MIDI producer.
- [`ableton-live-keychron-script`](https://github.com/miguelrodjim/ableton-live-keychron-script) — Ableton Live 12 Control Surface (`AAKeychron_Live12`).
- [`les-macos-hammerspoon`](https://github.com/miguelrodjim/les-macos-hammerspoon) — Hammerspoon lifecycle manager, global volume handler, and Live UI actions.

> **Stability rule:** Do not change MIDI port names, channel numbering, CC assignments, relative encoding, or IPC payloads without updating all three repos and running coordinated tests.

## Compatibility Matrix

| Component | Target / Supported Version | Notes |
| --- | --- | --- |
| macOS | macOS 12+ | Requires Accessibility permission for `CGEventTap` |
| Python (bridge) | 3.9–3.12 (3.10+ recommended) | Uses `mido>=1.3.0`, `python-rtmidi>=1.5.0`, `pynput>=1.7.0` |
| Ableton Live | Live 12 | Matched strictly by bundle ID `com.ableton.live` |
| Hammerspoon | Current macOS release | Manages `bridge.py` lifecycle, global volume tap, `Ctrl + NumPad 0`, and `pluginmenu` |
| StudioMeterHost | Local UDP listener on `127.0.0.1:5556` | Required for global TotalMix Main / Phones 1 volume steps |

## MIDI Transport

| Setting | Value |
| --- | --- |
| Virtual port name | `Keychron K17 Max MIDI` |
| MIDI channel (1-indexed / CLI) | `16` (default) |
| MIDI channel (0-indexed / `mido` & Live) | `15` |
| Isolation | Separate from Arturia MiniLab MkII (Channels 2 and 10) |
| Fallback policy | No silent fallback; only explicit `--fallback-port <PORT_NAME>` |

## Value Encodings

### Relative Encoders (Binary Offset)

Ableton Live `MapMode.relative_binary_offset` expects values centered at `64`:

| Direction | Formula | Default (`--step 1`) | Allowed `--step` range |
| --- | --- | --- | --- |
| Neutral (no-op) | `64` | `64` | — |
| Clockwise (CW / `+`) | `min(127, 64 + step)` | `65` | `1–63` |
| Counter-clockwise (CCW / `-`) | `max(0, 64 - step)` | `63` | `1–63` |

### Momentary Buttons

| State | Value |
| --- | --- |
| Pressed (`keyDown`) | `127` |
| Released (`keyUp`) | `0` |

Autorepeat is suppressed for all button actions. Releases are always paired with the CC that was actually pressed, even if Ableton Live loses focus before release.

## Control Change (CC) Map

| CC | Type | Bridge Gesture | Ableton Live Action (`AAKeychron_Live12`) | Owner |
| --- | --- | --- | --- | --- |
| `80` | Relative | `Cmd + Knob` | Track volume | Bridge → Live |
| `81` | Momentary | `Knob Click (F18)` | Toggle plugin window | Bridge → Live |
| `85` | Relative | `Cmd + Shift + Knob` | Track pan | Bridge → Live |
| `86` | Relative | *(reserved / not sent by bridge)* | Track navigation (declared in `Keychron.py`) | Live |
| `87` | Momentary | `Shift + Click (F18)` | Toggle device on/off (A/B) | Bridge → Live |
| `88` | Relative | `Ctrl + Knob` | Device navigation | Bridge → Live |
| `89` | Relative | `Shift + Knob` | Timeline navigation / scrub | Bridge → Live |
| `90` | Relative | `Option + Knob` | Gain of selected audio clips | Bridge → Live |
| `91–99` | Momentary | `Ctrl + NumPad 1–9` | Jump to locator 1–9 in Arrangement order | Bridge → Live |
| `101` | Momentary | `F14` | Toggle metronome | Bridge → Live |
| `102` | Momentary | `F15` (except plain `Cmd + F15`) | Toggle Main track Mono via Utility | Bridge → Live |
| `103` | Momentary | `Ctrl + Cmd + Click (F18)` | Cycle track monitoring mode | Bridge → Live |
| `104` | Relative | `Ctrl + Shift + Knob` | Cue volume | Bridge → Live |

## Modifier Precedence

### Knob Rotation (`F17` = CCW, `F19` = CW)

Evaluated in order when `com.ableton.live` is frontmost:

1. Global volume passthrough (not consumed by bridge): `not cmd and not ctrl and shift == opt` (plain knob and `Option + Shift + knob`).
2. `ctrl and shift` → `CC 104` (Cue volume)
3. `cmd and shift` → `CC 85` (Track pan)
4. `shift and not cmd and not ctrl and not opt` → `CC 89` (Timeline scrub)
5. `cmd and not ctrl and not opt` → `CC 80` (Track volume)
6. `ctrl and not cmd and not opt` → `CC 88` (Device navigation)
7. `opt and not cmd and not ctrl and not shift` → `CC 90` (Clip gain)

### Knob Click (`F18`)

Evaluated in order on `keyDown` when `com.ableton.live` is frontmost:

1. `shift` → `CC 87` (Toggle device on/off)
2. `ctrl and cmd` → `CC 103` (Cycle track monitoring mode)
3. Default → `CC 81` (Toggle plugin window)

## Non-MIDI IPC Formats & Gesture Ownership

| Gesture | Scope | Transport | Target / Payload | Owner |
| --- | --- | --- | --- | --- |
| Knob rotate (`F17`/`F19`) | Global | UDP `127.0.0.1:5556` | `keychron:main:-` / `keychron:main:+` | Hammerspoon → StudioMeterHost |
| `Option + Shift + Knob` | Global | UDP `127.0.0.1:5556` | `keychron:phones:-` / `keychron:phones:+` | Hammerspoon → StudioMeterHost |
| `F13` | Live frontmost | URL event | `open hammerspoon://pluginmenu` | Bridge → Hammerspoon |
| `Ctrl + NumPad 0` | Live frontmost | Menu automation | `Create → Add Locator` / `Crear → Añadir localizador` | Hammerspoon → Live |

## Process Lifecycle Coordination

- Hammerspoon starts `bridge.py` after `com.ableton.live` launches (delayed start is cancelled if Live exits early).
- Hammerspoon terminates only its own `hs.task` on Live exit (no broad `pkill -f`).
- `bridge.py` acquires an advisory `fcntl.flock` lock before creating the virtual MIDI port, preventing concurrent manual + Hammerspoon instances.
- `bridge.py` handles `SIGTERM`/`SIGINT` deterministically: stops event tap, listener, and worker thread before closing the MIDI output port and releasing the lock.

## Related Cross-Repo Issues

- `ableton-live-keychron-script`:
  - [#1 — Fix relative MIDI decoding and neutral navigation events](https://github.com/miguelrodjim/ableton-live-keychron-script/issues/1)
  - [#3 — Validate clip gain range and multi-clip behavior](https://github.com/miguelrodjim/ableton-live-keychron-script/issues/3)
  - [#4 — Harden interprocess status/request handling and listener cleanup](https://github.com/miguelrodjim/ableton-live-keychron-script/issues/4)
  - [#6 — Complete public documentation and MIT license](https://github.com/miguelrodjim/ableton-live-keychron-script/issues/6)
- `keychron-ableton-bridge`:
  - `#4` (bounded queue & deterministic shutdown), `#8` (this protocol), `#12` (single-instance lock & safe ownership).
- `les-macos-hammerspoon`:
  - IPC handling for StudioMeterHost UDP volume events (`127.0.0.1:5556`), `pluginmenu` URL event, and `Ctrl + NumPad 0`.
