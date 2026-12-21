"""Maps model key names (browser style) to pyautogui key names for this OS."""

from opendiveadk import platforms

# Key names the model uses (browser/Playwright style) -> neutral names. The
# platform then picks the OS's own (Command vs Ctrl, Option vs Alt).
_KEY_ALIASES = {
    'control': 'ctrl',
    'ctrl': 'ctrl',
    'meta': 'command',
    'cmd': 'command',
    'command': 'command',
    'super': 'win',
    'win': 'win',
    'windows': 'win',
    'alt': 'option',
    'option': 'option',
    'shift': 'shift',
    'enter': 'enter',
    'return': 'enter',
    'escape': 'esc',
    'esc': 'esc',
    'backspace': 'backspace',
    'delete': 'delete',
    'tab': 'tab',
    'space': 'space',
    'arrowup': 'up',
    'arrowdown': 'down',
    'arrowleft': 'left',
    'arrowright': 'right',
    'pageup': 'pageup',
    'pagedown': 'pagedown',
    'home': 'home',
    'end': 'end',
}


def to_pyautogui_keys(keys: list[str],
                      platform: platforms.Platform | None = None
                      ) -> list[str]:
  """Normalizes a key combination for this OS.

  E.g. ["Control", "C"] -> ["command", "c"] on macOS, ["ctrl", "c"] on
  Windows and Linux. Also accepts a single "control+c" style string as the
  only element.
  """
  if len(keys) == 1 and '+' in keys[0] and len(keys[0]) > 1:
    keys = keys[0].split('+')
  names = [_KEY_ALIASES.get(key.strip().lower(), key.strip().lower())
           for key in keys]
  return (platform or platforms.current()).map_keys(names)
