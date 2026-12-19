# Keychron Ableton Bridge

macOS daemon that captures Keychron K17 Max keystrokes (rotary knob, NumPad, function keys) and converts them into virtual MIDI CC messages for Ableton Live 12.

## How It Works

The bridge runs as a background process, listening for specific key events from the Keychron K17 Max keyboard. It translates these into MIDI CC messages on **Channel 16** and sends them to a virtual MIDI port that appears directly in Ableton Live.

## Control Map

| Gesture | MIDI CC | Action in Ableton |
| --- | --- | --- |
| Knob rotate | — | TotalMix Main volume globally via Hammerspoon and StudioMeterHost |
| Option + Shift + knob | — | TotalMix Phones 1 volume globally via Hammerspoon and StudioMeterHost |
| Ctrl + knob | 88 | Device navigation |
| Cmd + knob | 80 | Track volume |
| Cmd + Shift + knob | 85 | Track pan |
| Shift + knob | 89 | Timeline navigation |
| Option + knob | 90 | Gain of selected audio clips |
| Ctrl + Shift + knob | 104 | Cue volume |
| Knob click (F18) | 81 | Toggle plugin window |
| Shift + click | 87 | Toggle device on/off |
| Ctrl + Cmd + click | 103 | Cycle track monitoring |
| Ctrl + NumPad 0 | — | Add a locator via Hammerspoon |
| Ctrl + NumPad 1–9 | 91–99 | Jump to locator 1–9 in Arrangement order |
| F13 | — | Open the Hammerspoon plugin menu |
| F14 | 101 | Toggle metronome |
| F15 | 102 | Toggle Main track Mono via a Utility device |

The knob sends F17/F19 for rotation and F18 for a click. The bridge handles the Live-specific gestures when Live is frontmost.

TotalMix volume changes are relative 1 dB steps and require StudioMeterHost running locally. The bridge is started by the matching [Hammerspoon configuration](https://github.com/miguelrodjim/les-macos-hammerspoon). Hammerspoon also handles Ctrl + NumPad 0 and F13.

## Requirements & Supported Versions

- macOS 12+
- Python 3.9–3.12 (3.10+ recommended)
- Ableton Live 12 (`com.ableton.live`)
- Keychron K17 Max keyboard
- Python packages (installed from `requirements.txt`):
  - `mido>=1.3.0`
  - `python-rtmidi>=1.5.0`
  - `pynput>=1.7.0`

### macOS Permissions

Grant **Accessibility** permission (`System Settings → Privacy & Security → Accessibility`) to the app running the bridge (Terminal, iTerm2, or Hammerspoon) so the Quartz `CGEventTap` can intercept and suppress `F17/F18/F19` when Ableton Live is frontmost.

For the full MIDI/IPC wire protocol and cross-repo compatibility matrix, see [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Installation

1. Clone this repository:
   ```bash
   git clone https://github.com/miguelrodjim/keychron-ableton-bridge.git
   cd keychron-ableton-bridge
   ```

2. Create a virtual environment and install dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

## Usage

### Manual Start

Double-click `Start_Keychron_MIDI.command` or run from terminal:

```bash
./Start_Keychron_MIDI.command
```

Or directly with Python:

```bash
./venv/bin/python bridge.py
```

### Command Line Options

```bash
./venv/bin/python bridge.py --step 2                         # Step multiplier 1-63 (default: 1)
./venv/bin/python bridge.py --channel 16                     # MIDI channel 1-16 (default: 16)
./venv/bin/python bridge.py --fallback-port "IAC Driver Bus 1"  # Explicit fallback if virtual port fails
./venv/bin/python bridge.py --lock-file /tmp/custom.lock     # Override single-instance lock path
./venv/bin/python bridge.py --verbose                        # Log individual knob/button events
```

By default, routine per-gesture logs are suppressed; startup status, warnings, and errors are always printed. Pass `--verbose` when debugging mappings.

### Auto-start with Ableton Live

See `examples/hammerspoon_auto_start.lua` for a Hammerspoon configuration that automatically starts the bridge when Ableton Live launches and stops it when Ableton closes.

## Setting Up in Ableton Live

1. Open Ableton Live
2. Go to Settings / Preferences (Cmd+,) > Link, Tempo & MIDI
3. Under Control Surface, select `AAKeychron_Live12` (install separately from [ableton-live-keychron-script](https://github.com/miguelrodjim/ableton-live-keychron-script))
4. Set Input to `Keychron K17 Max MIDI`
5. Set Output to `None`
6. Enable Track and Remote for the `Keychron K17 Max MIDI` input in the MIDI Ports table

## Troubleshooting

- **`Unable to create macOS Quartz CGEventTap`**: Enable Accessibility permission for Terminal / Hammerspoon in `System Settings → Privacy & Security → Accessibility`, then restart the bridge.
- **`Failed to create virtual MIDI port`**: Verify `python-rtmidi` is installed (`./Start_Keychron_MIDI.command --setup-only`) and CoreMIDI is available. Only pass `--fallback-port` if you intentionally want to target an existing port.
- **`Another Keychron MIDI Bridge instance is already running`**: Stop the existing manual or Hammerspoon-managed instance before starting another.
- **No response in Ableton Live**: Confirm Live is frontmost, `AAKeychron_Live12` is selected as the Control Surface with input `Keychron K17 Max MIDI`, and `Track` + `Remote` are enabled for that input. Run with `--verbose` to inspect emitted CCs.

## Architecture

- `bridge.py`: Main daemon. Uses `pynput` for key capture, `mido` for virtual MIDI output, and CoreGraphics `CGEventTap` for selective `F17/F18/F19` handling.
- `Start_Keychron_MIDI.command`: Launcher that validates/repairs `venv` from `requirements.txt` and starts the bridge (`--setup-only` supported).
- `examples/hammerspoon_auto_start.lua`: Example Hammerspoon configuration for owned auto-start/stop with Ableton Live.
- `docs/PROTOCOL.md`: Shared MIDI/IPC protocol and compatibility matrix across the three repos.

## Testing

Run the automated unit test suite (mocks CoreGraphics/CoreMIDI so no hardware is required):

```bash
./venv/bin/python -m unittest discover -s tests -v
```

### Manual macOS / Ableton Live Checks

Before releasing changes, validate with the Keychron K17 Max and Ableton Live 12:

- Virtual port `Keychron K17 Max MIDI` appears in Live and receives Channel 16 CCs.
- Plain knob rotation and `Option + Shift + knob` still reach Hammerspoon for TotalMix volume when Live is frontmost.
- `F13–F15` and `Ctrl + NumPad 1–9` do not trigger outside Ableton Live.
- Holding `Shift + Click` or `Ctrl + Cmd + Click` and switching apps before release still releases only the pressed CC.
- Launching a second bridge instance exits with an already-running error; quitting Live via Hammerspoon stops only the owned bridge process.
- Running `./Start_Keychron_MIDI.command --setup-only` succeeds on a clean or incomplete `venv`.

## License

MIT License. See [LICENSE](LICENSE).
