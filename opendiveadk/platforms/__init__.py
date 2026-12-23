"""Operating system layer: everything that differs between macOS, Windows
and Linux lives behind one `Platform` interface.

The rest of the app asks `platforms.current()` for:
- command lines (argv lists) for scripts, the shell, opening and quitting
  apps, menus, the accessibility tree, shortcuts, file search and volume;
- the screen capture, the clipboard and the paste shortcut;
- the words used in the model's instructions (Command vs Ctrl, AppleScript
  vs PowerShell vs Bash), via `render()`.

Command builders are pure functions, so each OS is unit tested on any OS.
Values from the model reach scripts only as arguments, never as script text.
"""

import functools
import os
import subprocess
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
  from PIL import Image  # pylint: disable=g-import-not-at-top

# (change count, text). The count goes up on every copy where the OS keeps
# one (macOS, Windows); elsewhere it is 0 and only the text is compared.
ClipboardSnapshot = tuple[int, str]

DEFAULT_TIMEOUT_S = 60


class PlatformError(Exception):
  """The operation is not available on this operating system."""


def run_command(
    args: Sequence[str], timeout: float = DEFAULT_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
  """Runs a command in the home folder and captures its text output.

  On Windows the child gets no console window (the app has none), and all
  output is read as UTF-8 everywhere.
  """
  kwargs: dict[str, Any] = {}
  if sys.platform == 'win32':
    kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
  return subprocess.run(
      list(args),
      capture_output=True,
      text=True,
      encoding='utf-8',
      errors='replace',
      timeout=timeout,
      check=False,
      cwd=os.path.expanduser('~'),
      stdin=subprocess.DEVNULL,
      **kwargs,
  )


class Platform:
  """The interface every operating system implements.

  Attributes:
    key: 'macos', 'windows' or 'linux'.
    os_name: Name shown to the model, e.g. 'macOS'.
    computer_name: How to call the computer, e.g. 'Mac', 'PC'.
    mod_key: pyautogui name of the main shortcut modifier.
    mod_label: The same for people and the model ('Command', 'Ctrl').
    alt_label: 'Option' or 'Alt'.
    script_label: Language run_script runs, for people and the model.
    script_languages: Values run_script accepts for `language`.
    shell_label: Shell run_shell uses.
    has_app_dictionary: Apps publish a scripting dictionary (macOS sdef).
    has_menu_bar_tools: list_menu_items / click_menu_item are meaningful.
    ui_role_example: An example role name from read_ui.
  """

  key = ''
  os_name = ''
  computer_name = 'computer'
  mod_key = 'ctrl'
  mod_label = 'Ctrl'
  alt_label = 'Alt'
  script_label = ''
  script_languages: tuple[str, ...] = ()
  shell_label = ''
  has_app_dictionary = False
  has_menu_bar_tools = True
  ui_role_example = 'Button'
  # Extra lines for the model about this OS (scripting tips).
  script_tips = ''
  # Where file search looks and what to say when the shell is too slow.
  slow_shell_hint = ''

  # ---- Words in instructions ----------------------------------------------

  def tokens(self) -> dict[str, str]:
    return {
        '%OS%': self.os_name,
        '%COMPUTER%': self.computer_name,
        '%MOD%': self.mod_label,
        '%ALT%': self.alt_label,
        '%SCRIPT%': self.script_label,
        '%SHELL%': self.shell_label,
        '%ROLE%': self.ui_role_example,
        '%SCRIPT_TIPS%': self.script_tips,
    }

  def render(self, text: str) -> str:
    """Replaces the %TOKEN% words in an instruction for this OS."""
    for token, value in self.tokens().items():
      text = text.replace(token, value)
    return text

  # ---- Scripts and shell ------------------------------------------------------

  def detect_language(self, script: str, requested: str) -> str:
    del script
    return requested or self.script_languages[0]

  def script_argv(
      self, script: str, language: str, args: Sequence[str]
  ) -> list[str]:
    raise NotImplementedError

  def shell_argv(self, command: str) -> list[str]:
    raise NotImplementedError

  def activated_app(self, script: str) -> str | None:
    """The app a script brings to the front, if the OS may ignore that."""
    del script
    return None

  def permission_hint(self, error_text: str) -> str:
    del error_text
    return ''

  # ---- Apps -----------------------------------------------------------------

  def open_app_argv(self, app_name: str) -> list[str]:
    raise NotImplementedError

  def open_url_argv(self, url: str, browser: str = '') -> list[str]:
    raise NotImplementedError

  def quit_app_argv(self, app_name: str) -> list[str]:
    raise NotImplementedError

  def list_apps_argv(self) -> list[str]:
    raise NotImplementedError

  def search_files_argv(self, name_query: str) -> list[str]:
    raise NotImplementedError

  def set_volume_argv(self, level: int) -> list[str]:
    raise NotImplementedError

  def app_dictionary_argvs(self, app_name: str) -> list[list[str]]:
    del app_name
    raise PlatformError(f'Scripting dictionaries do not exist on {self.os_name}.')

  # ---- Menus, accessibility tree, shortcuts ---------------------------------

  def list_menus_argv(self, app_name: str) -> list[str]:
    raise NotImplementedError

  def click_menu_argv(self, app_name: str, path: Sequence[str]) -> list[str]:
    raise NotImplementedError

  def ui_argv(self, app_name: str, mode: str, role: str, name: str,
              value: str, max_items: int) -> list[str]:
    """Reads ('read'), presses ('press') or sets ('set') front-window controls.

    'read' prints one control per line: role TAB name TAB value.
    """
    raise NotImplementedError

  def shortcut_argv(self, app_name: str, key: str,
                    modifiers: Sequence[str]) -> list[str]:
    """Presses `key` with modifiers (command/control/option/shift)."""
    raise NotImplementedError

  # ---- Screen, clipboard, keys ---------------------------------------------

  def grab_screen(self) -> 'tuple[Image.Image, bool]':
    """The main display and whether the bot window was left out of it."""
    raise NotImplementedError

  def front_window_rect(self) -> tuple[int, int, int, int] | None:
    """The frontmost app window (not this app's own) as (x, y, w, h).

    In the same units as pyautogui's screen size. None if unknown.
    """
    return None

  def exclude_window_from_capture(self, title: str) -> bool:
    """Asks the OS to leave the bot window out of screen captures."""
    del title
    return False

  def clipboard_read(self) -> ClipboardSnapshot | None:
    raise NotImplementedError

  def clipboard_write(self, text: str) -> None:
    raise NotImplementedError

  def map_keys(self, names: list[str]) -> list[str]:
    """Adjusts normalized pyautogui key names for this OS (see keys.py)."""
    return names


@functools.cache
def get(key: str) -> Platform:
  """The platform for 'macos', 'windows' or 'linux'."""
  # pylint: disable=g-import-not-at-top
  if key == 'macos':
    from opendiveadk.platforms import macos
    return macos.MacOS()
  if key == 'windows':
    from opendiveadk.platforms import windows
    return windows.Windows()
  if key == 'linux':
    from opendiveadk.platforms import linux
    return linux.Linux()
  raise ValueError(f'Unknown platform {key!r}')


def current_key() -> str:
  override = os.environ.get('OPENDIVEADK_PLATFORM', '').strip().lower()
  if override:
    return override
  if sys.platform == 'darwin':
    return 'macos'
  if sys.platform == 'win32':
    return 'windows'
  return 'linux'


def current() -> Platform:
  """The platform this process runs on (OPENDIVEADK_PLATFORM overrides)."""
  return get(current_key())
