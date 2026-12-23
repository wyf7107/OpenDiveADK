"""Linux (X11): bash, wmctrl/xdotool, AT-SPI and X11 screen capture.

Needs an X11 session (or XWayland apps) for the mouse, keyboard and capture:
pyautogui and xdotool cannot drive native Wayland windows. Optional tools
make more of the app work: wmctrl and xdotool (switching apps, shortcuts),
xclip or wl-clipboard (clipboard), python3-gi with AT-SPI (read_ui, menus),
pactl or amixer (volume), plocate/mlocate (fast file search).

Scripts run as `bash -c SCRIPT opendiveadk ARGS...`, so the model's values
arrive as $1, $2, ... and are never parsed as shell code.
"""

import logging
import shutil
import subprocess
import textwrap

from opendiveadk import platforms

_FIND_WINDOW = textwrap.dedent("""\
    # Prints the X window id of a window whose class or title matches $1.
    find_window() {
      local want="${1,,}" id cls title
      command -v wmctrl >/dev/null || return 1
      while read -r id _ cls _ title; do
        if [[ "${cls,,}" == *"${want// /}"* || "${cls,,}" == *"${want// /-}"* \\
              || "${title,,}" == *"$want"* ]]; then
          echo "$id"; return 0
        fi
      done < <(wmctrl -lx)
      return 1
    }
    """)

_USE_APP = _FIND_WINDOW + textwrap.dedent("""\
    launch_app() {
      local want="${1,,}" f name dir
      for dir in "$HOME/.local/share/applications" /usr/share/applications \\
          /usr/local/share/applications /var/lib/flatpak/exports/share/applications \\
          "$HOME/.local/share/flatpak/exports/share/applications" \\
          /var/lib/snapd/desktop/applications; do
        for f in "$dir"/*.desktop; do
          [[ -f "$f" ]] || continue
          name=$(grep -m1 '^Name=' "$f" | cut -d= -f2-)
          if [[ "${name,,}" == "$want" ]]; then
            if command -v gtk-launch >/dev/null; then
              gtk-launch "$(basename "$f" .desktop)" >/dev/null 2>&1 && return 0
            fi
            gio launch "$f" >/dev/null 2>&1 && return 0
          fi
        done
      done
      local cmd="${want// /-}"
      for c in "$cmd" "${want// /}" "${want##* }"; do
        if command -v "$c" >/dev/null; then
          setsid -f "$c" >/dev/null 2>&1 </dev/null
          return 0
        fi
      done
      echo "App not found: $1" >&2
      return 1
    }
    use_app() {
      [[ -n "$1" ]] || return 0
      local id
      if id=$(find_window "$1"); then
        wmctrl -i -a "$id"
      else
        launch_app "$1" || return 1
        for _ in $(seq 20); do
          sleep 0.25
          if id=$(find_window "$1"); then wmctrl -i -a "$id"; break; fi
        done
      fi
      sleep 0.3
    }
    """)

_OPEN_APP = _USE_APP + 'use_app "$1"\n'

_OPEN_URL = textwrap.dedent("""\
    url="$1"; browser="${2,,}"
    if [[ -n "$browser" ]]; then
      case "$browser" in
        "google chrome"|chrome) cands="google-chrome google-chrome-stable chromium chromium-browser" ;;
        chromium) cands="chromium chromium-browser" ;;
        firefox|"mozilla firefox") cands="firefox" ;;
        "microsoft edge"|edge) cands="microsoft-edge microsoft-edge-stable" ;;
        *) cands="${browser// /-}" ;;
      esac
      for c in $cands; do
        if command -v "$c" >/dev/null; then
          setsid -f "$c" "$url" >/dev/null 2>&1 </dev/null
          exit 0
        fi
      done
    fi
    xdg-open "$url" >/dev/null 2>&1 </dev/null &
    """)

_QUIT_APP = _FIND_WINDOW + textwrap.dedent("""\
    if id=$(find_window "$1"); then
      wmctrl -i -c "$id"
    else
      echo "App is not running: $1" >&2
      exit 1
    fi
    """)

_LIST_APPS = textwrap.dedent("""\
    if command -v wmctrl >/dev/null; then
      wmctrl -lx | awk '{print $3}' | awk -F. '{print $NF}' | sort -u
    else
      echo "wmctrl is not installed (it lists open windows)" >&2
      exit 1
    fi
    """)

_SEARCH_FILES = textwrap.dedent("""\
    if command -v plocate >/dev/null || command -v locate >/dev/null; then
      out=$(locate -i -l 200 -- "$1" 2>/dev/null)
      if [[ -n "$out" ]]; then echo "$out"; exit 0; fi
    fi
    find "$HOME" -maxdepth 6 -iname "*$1*" -not -path '*/.*' 2>/dev/null \\
      | head -n 200
    """)

_SET_VOLUME = textwrap.dedent("""\
    if command -v pactl >/dev/null; then
      pactl set-sink-mute @DEFAULT_SINK@ "$([[ "$1" == 0 ]] && echo 1 || echo 0)"
      pactl set-sink-volume @DEFAULT_SINK@ "$1%"
    elif command -v amixer >/dev/null; then
      amixer -q sset Master "$1%" unmute
    else
      echo "No pactl or amixer to set the volume." >&2
      exit 1
    fi
    """)

_SHORTCUT = _USE_APP + textwrap.dedent("""\
    command -v xdotool >/dev/null || { echo "xdotool is not installed" >&2; exit 1; }
    use_app "$1" || exit 1
    xdotool key --clearmodifiers "$2"
    """)

# The AT-SPI tree, read with the system Python's GObject bindings (the app's
# own Python may be a frozen build without them). Same output and arguments
# as the macOS and Windows versions.
_ATSPI = textwrap.dedent('''\
    import sys
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception:
        sys.exit("AT-SPI is not available: install python3-gi and gir1.2-atspi-2.0")

    def children(node):
        try:
            count = node.get_child_count()
        except Exception:
            return
        for i in range(count):
            try:
                child = node.get_child_at_index(i)
            except Exception:
                child = None
            if child is not None:
                yield child

    def label(node):
        try:
            return node.get_name() or node.get_description() or ""
        except Exception:
            return ""

    def role(node):
        try:
            return node.get_role_name() or ""
        except Exception:
            return ""

    def walk(node, limit=6000):
        stack, seen = [node], 0
        while stack and seen < limit:
            cur = stack.pop()
            seen += 1
            yield cur
            stack.extend(reversed(list(children(cur))))

    def is_active(window):
        try:
            return window.get_state_set().contains(Atspi.StateType.ACTIVE)
        except Exception:
            return False

    def front_window(app_name):
        desktop = Atspi.get_desktop(0)
        want = app_name.strip().lower()
        apps = list(children(desktop))
        if want:
            matches = [a for a in apps if label(a).lower() == want] or [
                a for a in apps if want in label(a).lower()
                or (label(a) and label(a).lower() in want)]
            apps = matches or apps
        windows = [w for a in apps for w in children(a)]
        active = [w for w in windows if is_active(w)]
        if active:
            return active[0]
        if want and windows:
            return windows[0]
        sys.exit("No window found for " + (app_name or "the front app"))

    def value(node):
        try:
            text = node.get_text_iface()
            if text is not None:
                return Atspi.Text.get_text(text, 0, min(200, Atspi.Text.get_character_count(text)))
        except Exception:
            pass
        return ""

    def press(node):
        action = node.get_action_iface()
        if action is None or Atspi.Action.get_n_actions(action) == 0:
            sys.exit(role(node) + " \\"" + label(node) + "\\" cannot be pressed.")
        Atspi.Action.do_action(action, 0)

    def set_value(node, new_value):
        try:
            node.grab_focus()
        except Exception:
            pass
        editable = node.get_editable_text_iface()
        if editable is None:
            sys.exit(role(node) + " \\"" + label(node) + "\\" has no value to set.")
        Atspi.EditableText.set_text_contents(editable, new_value)

    def menus(window):
        bars = [n for n in walk(window) if role(n) == "menu bar"]
        if not bars:
            sys.exit("This app has no menu bar. Use read_ui and press_ui, or shortcuts.")
        return bars[0]

    def menu_paths(node, prefix, depth, out):
        for child in children(node):
            r, name = role(child), label(child)
            if r in ("menu", "menu item", "check menu item", "radio menu item") and name:
                path = prefix + [name]
                out.append(" > ".join(path))
                if r == "menu" and depth < 2:
                    menu_paths(child, path, depth + 1, out)
            elif r not in ("separator",):
                menu_paths(child, prefix, depth, out)

    def main(argv):
        command, app_name = argv[0], argv[1]
        window = front_window(app_name)
        if command == "ui":
            mode, role_name, element_name, new_value, max_items = argv[2:7]
            found = 0
            for node in walk(window):
                r, name = role(node), label(node)
                if mode == "read":
                    if name:
                        print(r + "\\t" + name + "\\t" + value(node).replace("\\n", " "))
                        found += 1
                        if found >= int(max_items):
                            return
                elif r.lower() == role_name.lower() and name == element_name:
                    if mode == "press":
                        press(node)
                    else:
                        set_value(node, new_value)
                    print("done")
                    return
            if mode != "read":
                sys.exit("No " + role_name + " named \\"" + element_name + "\\" in the front window.")
        elif command == "menus":
            out = []
            menu_paths(menus(window), [], 0, out)
            print("\\n".join(out))
        elif command == "click_menu":
            node = menus(window)
            for want in argv[2:]:
                match = None
                for cand in walk(node, 3000):
                    if cand is not node and label(cand).lower() == want.lower() and "menu" in role(cand):
                        match = cand
                        break
                if match is None:
                    sys.exit("No menu item \\"" + want + "\\".")
                node = match
            press(node)
            print("clicked")

    main(sys.argv[1:])
    ''')

_XDOTOOL_NAMES = {
    'return': 'Return',
    'enter': 'Return',
    'tab': 'Tab',
    'space': 'space',
    'delete': 'BackSpace',
    'backspace': 'BackSpace',
    'forwarddelete': 'Delete',
    'escape': 'Escape',
    'esc': 'Escape',
    'home': 'Home',
    'end': 'End',
    'pageup': 'Prior',
    'pagedown': 'Next',
    'left': 'Left',
    'right': 'Right',
    'up': 'Up',
    'down': 'Down',
    **{f'f{n}': f'F{n}' for n in range(1, 13)},
}
_XDOTOOL_MODIFIERS = {
    'command': 'ctrl',
    'control': 'ctrl',
    'shift': 'shift',
    'option': 'alt',
}
_XDOTOOL_CHARS = {
    ' ': 'space', '+': 'plus', '-': 'minus', '=': 'equal', ',': 'comma',
    '.': 'period', '/': 'slash', '\\': 'backslash', ';': 'semicolon',
    "'": 'apostrophe', '[': 'bracketleft', ']': 'bracketright',
    '`': 'grave',
}

_PERMISSION_HINTS = (
    (
        ('app is not running',),
        'The app is not running. Open it with open_app first, then retry.',
    ),
    (
        ('not installed', 'command not found', 'no pactl'),
        'A helper program is missing. Tell the user which one (see the'
        ' error) or do this step on the screen instead.',
    ),
    (
        ('at-spi is not available',),
        'Reading controls needs AT-SPI. Use the screen instead, and tell the'
        ' user they can install python3-gi and gir1.2-atspi-2.0.',
    ),
    (
        ('has no menu bar',),
        'Use read_ui and press_ui, a keyboard shortcut, or the screen.',
    ),
    (
        ('syntax error', 'unexpected token'),
        'The script is invalid. Write it again in plain bash (values are'
        ' $1, $2, ...), or use the screen instead.',
    ),
)


def bash(script: str, args=()) -> list[str]:
  """argv running `script` with `args` as $1, $2, ... (never as code)."""
  return ['bash', '-c', script, 'opendiveadk', *[str(arg) for arg in args]]


def _atspi(*args: str) -> list[str]:
  return ['python3', '-c', _ATSPI, *args]


def xdotool_combo(key: str, modifiers) -> str:
  """xdotool key name for a key with modifiers, e.g. ctrl+shift+t."""
  stripped = key.strip()
  name = stripped.lower() if len(stripped) > 1 else key
  if name in _XDOTOOL_NAMES:
    key_name = _XDOTOOL_NAMES[name]
  elif len(key) == 1:
    key_name = _XDOTOOL_CHARS.get(key, key.lower() if modifiers else key)
  else:
    raise platforms.PlatformError(f'Unknown key {key!r}.')
  parts = []
  for modifier in modifiers:
    mod = _XDOTOOL_MODIFIERS.get(modifier)
    if mod is None:
      raise platforms.PlatformError(f'Unknown modifier {modifier!r}.')
    if mod not in parts:
      parts.append(mod)
  return '+'.join([*parts, key_name])


class Linux(platforms.Platform):
  """Linux desktops on X11 (GNOME, KDE, Xfce, ...)."""

  key = 'linux'
  os_name = 'Linux'
  computer_name = 'computer'
  mod_key = 'ctrl'
  mod_label = 'Ctrl'
  alt_label = 'Alt'
  script_label = 'Bash'
  script_languages = ('bash',)
  shell_label = 'bash'
  ui_role_example = 'push button'
  script_tips = (
      'Scripts are bash; arguments arrive as $1, $2, ... Useful commands:'
      ' wmctrl, xdotool, xdg-open, gsettings, notify-send. read_ui /'
      ' press_ui use AT-SPI (roles like "push button", "text", "page tab").')
  slow_shell_hint = (
      'Too slow. Never search the whole disk: use search_files, or look'
      ' only in the home folder.')

  # ---- Scripts and shell ------------------------------------------------------

  def detect_language(self, script, requested):
    del script, requested
    return 'bash'

  def script_argv(self, script, language, args):
    del language
    return bash(script, args)

  def shell_argv(self, command):
    return ['bash', '-c', command]

  def permission_hint(self, error_text):
    lowered = error_text.lower()
    for needles, hint in _PERMISSION_HINTS:
      if any(needle in lowered for needle in needles):
        return hint
    return ''

  # ---- Apps -----------------------------------------------------------------

  def open_app_argv(self, app_name):
    return bash(_OPEN_APP, [app_name])

  def open_url_argv(self, url, browser=''):
    return bash(_OPEN_URL, [url, browser])

  def quit_app_argv(self, app_name):
    return bash(_QUIT_APP, [app_name])

  def list_apps_argv(self):
    return bash(_LIST_APPS)

  def search_files_argv(self, name_query):
    return bash(_SEARCH_FILES, [name_query])

  def set_volume_argv(self, level):
    return bash(_SET_VOLUME, [str(level)])

  # ---- Menus, accessibility tree, shortcuts ---------------------------------

  def list_menus_argv(self, app_name):
    return _atspi('menus', app_name)

  def click_menu_argv(self, app_name, path):
    return _atspi('click_menu', app_name, *path)

  def ui_argv(self, app_name, mode, role, name, value, max_items):
    return _atspi('ui', app_name, mode, role, name, value, str(max_items))

  def shortcut_argv(self, app_name, key, modifiers):
    return bash(_SHORTCUT, [app_name, xdotool_combo(key, modifiers)])

  # ---- Screen, clipboard, keys ---------------------------------------------

  def front_window_rect(self):
    """The active window from xdotool, in pixels (None for this app)."""
    if not shutil.which('xdotool'):
      return None
    try:
      import os  # pylint: disable=g-import-not-at-top

      pid = subprocess.run(['xdotool', 'getactivewindow', 'getwindowpid'],
                           capture_output=True, text=True, timeout=3,
                           check=False).stdout.strip()
      if pid == str(os.getpid()):
        return None
      out = subprocess.run(
          ['xdotool', 'getactivewindow', 'getwindowgeometry', '--shell'],
          capture_output=True, text=True, timeout=3, check=False).stdout
      values = dict(line.split('=', 1) for line in out.splitlines()
                    if '=' in line)
      x, y = int(values['X']), int(values['Y'])
      width, height = int(values['WIDTH']), int(values['HEIGHT'])
      if width > 50 and height > 50:
        return x, y, width, height
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Could not read the front window', exc_info=True)
    return None

  def grab_screen(self):
    from PIL import Image  # pylint: disable=g-import-not-at-top
    from PIL import ImageGrab  # pylint: disable=g-import-not-at-top

    try:
      return ImageGrab.grab(), False
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('X11 capture failed; trying Wayland tools', exc_info=True)
    import os  # pylint: disable=g-import-not-at-top
    import tempfile  # pylint: disable=g-import-not-at-top

    fd, path = tempfile.mkstemp(suffix='.png')
    os.close(fd)
    try:
      for argv in (['grim', path], ['gnome-screenshot', '-f', path],
                   ['spectacle', '-b', '-n', '-o', path]):
        if shutil.which(argv[0]) and subprocess.run(
            argv, capture_output=True, check=False).returncode == 0:
          with Image.open(path) as image:
            image.load()
            return image.copy(), False
    finally:
      os.remove(path)
    raise RuntimeError('Could not capture the screen (X11 session needed).')

  def clipboard_read(self):
    import pyperclip  # pylint: disable=g-import-not-at-top

    return 0, str(pyperclip.paste() or '')

  def clipboard_write(self, text):
    import pyperclip  # pylint: disable=g-import-not-at-top

    pyperclip.copy(text)

  def map_keys(self, names):
    """Command/meta -> Ctrl, Option -> Alt; the Super key is 'win'."""
    mapped = []
    for name in names:
      if name in ('command', 'meta'):
        name = 'ctrl'
      elif name == 'super':
        name = 'win'
      elif name == 'option':
        name = 'alt'
      if name not in mapped:
        mapped.append(name)
    return mapped
