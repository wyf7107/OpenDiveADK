# OpenDiveADK

A voice assistant that sees your screen and operates your computer. Talk to
it ("switch to my Gmail tab", "reply to the last message from Sam", "turn the
volume down") and it clicks, types, presses shortcuts and runs scripts for
you. It runs on **macOS, Windows and Linux**, and is built on the
[Agent Development Kit (ADK)](https://github.com/google/adk-python) and the
Gemini Live API.

> [!NOTE]
> OpenDiveADK is in early development (alpha). The release builds are not
> code-signed yet, so your OS warns you the first time you open them. The
> steps to get past that are below.

## How it works

- A small floating bot sits at the top of your screen. Click it to start or
  stop talking; right-click it for settings.
- While a conversation runs, the voice model gets your voice and a low-rate
  video of your screen (the bot itself is left out). It acts directly with
  mouse, keyboard and script tools, pointing at what it sees.
- Longer jobs (several apps, files, calendars) go to a background task agent
  that uses scripts (AppleScript on macOS, PowerShell on Windows, bash on
  Linux), app menus, the accessibility tree and the screen.

## Install

Download the file for your computer from the
[latest release](https://github.com/wyf7107/OpenDiveADK/releases/latest):

| OS | File |
| --- | --- |
| macOS, Apple silicon (M1 and later) | `OpenDiveADK-<version>-macos-arm64.zip` |
| macOS, Intel | `OpenDiveADK-<version>-macos-x86_64.zip` |
| Windows 10 or 11 (64-bit) | `OpenDiveADK-<version>-windows-x86_64.zip` |
| Linux (64-bit, X11) | `OpenDiveADK-<version>-linux-x86_64.tar.gz` |

Each file has a matching `.sha256` file in the release to check the download.

### macOS

1. Unzip and move **OpenDiveADK.app** to **Applications**.
2. Open it. Because the app is not signed, macOS blocks it the first time.
   Open **System Settings > Privacy & Security**, scroll down and click
   **Open Anyway** next to the OpenDiveADK message, then confirm. (On macOS
   14 and earlier you can also Control-click the app and choose **Open**.)
   Alternatively, in Terminal:
   `xattr -dr com.apple.quarantine /Applications/OpenDiveADK.app`
3. Allow the permissions it needs, in **System Settings > Privacy &
   Security**:
   - **Microphone**: asked automatically on first use.
   - **Screen & System Audio Recording**: add OpenDiveADK, so it can see
     the screen.
   - **Accessibility**: add OpenDiveADK, so it can click and type.
   - **Automation**: macOS asks the first time it scripts each app.

   Quit and reopen the app after changing permissions.

### Windows

1. Unzip the folder anywhere (for example into `Documents`).
2. Unblock the downloaded files so Windows does not block the unsigned
   binaries and DLLs. In PowerShell, run:

   ```powershell
   Get-ChildItem -Recurse "<path-to-extracted-folder>" | Unblock-File
   ```

   For example:

   ```powershell
   Get-ChildItem -Recurse "$env:USERPROFILE\Downloads\OpenDiveADK-<version>-windows-x86_64" | Unblock-File
   ```

3. Run `OpenDiveADK\OpenDiveADK.exe`. If Windows SmartScreen still warns about
   an unrecognized app, click **More info**, then **Run anyway**.
4. The window uses the Microsoft Edge WebView2 Runtime, which comes with
   Windows 11 and up-to-date Windows 10. If the bot does not appear, install
   it from [Microsoft](https://developer.microsoft.com/microsoft-edge/webview2/).

Windows does not let a normal app control apps that run as administrator;
do those steps yourself, or start OpenDiveADK the same way.

### Linux

OpenDiveADK needs an **X11 session** (on Wayland desktops, choose "GNOME on
Xorg" or similar at the login screen): mouse and keyboard control do not
work in native Wayland windows.

1. Install the system packages it uses (Debian/Ubuntu names):

   ```sh
   sudo apt install libportaudio2 wmctrl xdotool xclip \
     libxcb-cursor0 libxkbcommon-x11-0 libegl1
   # Optional: read buttons and menus through the accessibility tree
   sudo apt install python3-gi gir1.2-atspi-2.0
   # Optional: faster file search
   sudo apt install plocate
   ```

2. Extract and run:

   ```sh
   tar -xzf OpenDiveADK-<version>-linux-x86_64.tar.gz
   ./OpenDiveADK/OpenDiveADK
   ```

## First run: your Gemini API key

OpenDiveADK uses your own Gemini API key. Get one for free at
[Google AI Studio](https://aistudio.google.com/apikey). On first launch the
settings menu opens: paste the key and click **Save**. It is stored in your
system keychain (macOS Keychain, Windows Credential Manager, or the Secret
Service on Linux), or in a private file in `~/.opendiveadk/` if no keychain
is available.

You can also set the `GOOGLE_API_KEY` (or `GEMINI_API_KEY`) environment
variable; it takes priority over a saved key.

## Use it

- **Click the bot** to start a conversation; click again to stop.
- **Right-click the bot** for settings: API key, task model, voice model,
  and Quit.
- Drag the bot to move it.
- The bot shows what it is doing: blue ripples while listening, purple while
  thinking, orange while acting, green while speaking.
- Say "stop" at any time to cancel the current task.

Use headphones if you can: with speakers, the assistant may hear itself.

## Privacy and safety

- While a conversation runs, your **voice and screen frames are sent to the
  Gemini API** under your API key, as described in the
  [Gemini API terms](https://ai.google.dev/gemini-api/terms). Nothing is
  sent while the bot is idle.
- The assistant acts **without asking for approval**, so it can be fast. A
  fixed set of dangerous actions is always refused: administrator rights
  (sudo, RunAs, pkexec), erasing disks, deleting your home folder, running
  scripts downloaded from the internet, changing system security settings,
  reading saved passwords, and touching its own settings or key.
- Moving the mouse into a screen corner stops mouse control immediately.
- Logs are written to `~/.opendiveadk/opendiveadk.log` (your API key is never
  logged).

## Run from source

Requires Python 3.11 or later.

```sh
git clone https://github.com/wyf7107/OpenDiveADK.git
cd OpenDiveADK
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install .
opendiveadk                      # or: python -m opendiveadk
```

Or, with [uv](https://docs.astral.sh/uv/), without cloning:

```sh
uvx --from git+https://github.com/wyf7107/OpenDiveADK opendiveadk
```

On Linux, install the system packages listed above first; on macOS, grant
the permissions to the terminal app you run it from.

### Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `GOOGLE_API_KEY` | (saved key) | Gemini API key. |
| `ASSISTANT_LIVE_MODEL` | `gemini-3.8-live` | Default voice model (the menu overrides it). |
| `ASSISTANT_COMPUTER_USE_MODEL` | `gemini-flash-latest` | Default task model. |
| `ASSISTANT_VOICE` | `Puck` | Voice of the spoken replies. |
| `ASSISTANT_BARGE_IN` | `false` | Keep the mic open while it speaks (headphones only). |
| `OPENDIVEADK_HOME` | `~/.opendiveadk` | Settings, saved skills and logs. |

## Build the apps

Each OS's app is built on that OS with [PyInstaller](https://pyinstaller.org):

```sh
pip install ".[build]"
pyinstaller packaging/opendiveadk.spec --noconfirm --clean
```

The result is in `dist/` (`OpenDiveADK.app` on macOS, an `OpenDiveADK`
folder elsewhere).

Releases are built by GitHub Actions
([`.github/workflows/release.yml`](.github/workflows/release.yml)): pushing a
tag such as `v0.1.0` builds macOS (Apple silicon and Intel), Windows and Linux
on GitHub's runners and attaches all four archives, plus checksums, to one
GitHub Release.

```sh
git tag v0.1.0
git push origin v0.1.0
```

## Tests

```sh
python -m unittest discover -s tests -p "*_test.py"
```

The tests fake every OS command, so they run on any OS.

## Project layout

```
opendiveadk/
  app.py             Floating window (pywebview) and the app controller
  session.py         The Gemini Live voice session
  live_acts.py       Screen streaming and the voice model's mouse/keyboard tools
  task_agent.py      Background ADK agent for longer tasks
  general_tools.py   Script, menu, accessibility, shortcut and shell tools
  quick_tools.py     Instant tools (open app, volume, time, ...)
  desktop_computer.py  Mouse, keyboard and screen capture
  platforms/         Everything OS specific: macos.py, windows.py, linux.py
  risk.py            Which actions are refused
  api_key.py         API key from the environment or the keychain
  ui/                The bot (HTML, CSS, JavaScript)
packaging/           PyInstaller spec, launcher and icons
tests/               Unit tests
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE).

OpenDiveADK is an independent open source project. It is not an official
Google product and is not endorsed by Google. Gemini is a trademark of Google
LLC.
