"""macOS: AppleScript/JXA via osascript, System Events, Quartz and AppKit."""

import logging
import os
import re
import subprocess
import tempfile
import textwrap
import types

from opendiveadk import platforms

_APP_PATH = textwrap.dedent("""\
    on run argv
      return POSIX path of (path to application (item 1 of argv))
    end run
    """)

_ACTIVATE_FRONT = textwrap.dedent("""\
    on frontProcess(appName)
      if appName is not "" then
        tell application appName to activate
        delay 0.4
      end if
      tell application "System Events"
        return first application process whose frontmost is true
      end tell
    end frontProcess
    """)

_LIST_MENUS = _ACTIVATE_FRONT + textwrap.dedent("""\
    on run argv
      set proc to my frontProcess(item 1 of argv)
      set output to ""
      tell application "System Events"
        tell proc
          repeat with topItem in menu bar items of menu bar 1
            set topName to name of topItem
            if topName is not missing value and topName is not "Apple" then
              try
                repeat with mi in menu items of menu 1 of topItem
                  set miName to name of mi
                  if miName is not missing value then
                    set output to output & topName & " > " & miName & linefeed
                    try
                      repeat with sub in menu items of menu 1 of mi
                        set subName to name of sub
                        if subName is not missing value then
                          set output to output & topName & " > " & miName ¬
                            & " > " & subName & linefeed
                        end if
                      end repeat
                    end try
                  end if
                end repeat
              end try
            end if
          end repeat
        end tell
      end tell
      return output
    end run
    """)

_CLICK_MENU = _ACTIVATE_FRONT + textwrap.dedent("""\
    on run argv
      set proc to my frontProcess(item 1 of argv)
      set depth to (count of argv) - 1
      tell application "System Events"
        tell proc
          if depth is 2 then
            click menu item (item 3 of argv) of menu 1 of ¬
              menu bar item (item 2 of argv) of menu bar 1
          else if depth is 3 then
            click menu item (item 4 of argv) of menu 1 of ¬
              menu item (item 3 of argv) of menu 1 of ¬
              menu bar item (item 2 of argv) of menu bar 1
          else
            error "A menu path needs 2 or 3 parts, e.g. File > New Tab."
          end if
        end tell
      end tell
      return "clicked"
    end run
    """)

_UI = _ACTIVATE_FRONT + textwrap.dedent("""\
    on run argv
      set {appName, mode, roleName, elementName, newValue, maxItems} to argv
      set proc to my frontProcess(appName)
      set output to ""
      set found to 0
      tell application "System Events"
        tell proc
          set elems to entire contents of front window
          repeat with e in elems
            set r to ""
            set nm to ""
            try
              set r to role of e
            end try
            try
              set nm to name of e
              if nm is missing value then set nm to ""
            end try
            if nm is "" then
              try
                set nm to description of e
                if nm is missing value then set nm to ""
              end try
            end if
            if mode is "read" then
              if nm is not "" then
                set v to ""
                try
                  set v to (value of e) as text
                end try
                set output to output & r & tab & nm & tab & v & linefeed
                set found to found + 1
                if found ≥ (maxItems as integer) then exit repeat
              end if
            else if r is roleName and nm is elementName then
              if mode is "press" then
                perform action "AXPress" of e
              else
                set focused of e to true
                set value of e to newValue
              end if
              return "done"
            end if
          end repeat
        end tell
      end tell
      if mode is "read" then return output
      error "No " & roleName & " named \\"" & elementName & "\\" in the front window."
    end run
    """)

_PRESS_KEYS = textwrap.dedent("""\
    on run argv
      set appName to item 1 of argv
      set keyValue to item 2 of argv
      set isKeyCode to item 3 of argv
      set mods to {}
      repeat with i from 4 to (count of argv)
        set m to item i of argv
        if m is "command" then set end of mods to command down
        if m is "shift" then set end of mods to shift down
        if m is "option" then set end of mods to option down
        if m is "control" then set end of mods to control down
      end repeat
      if appName is not "" then
        tell application appName to activate
        delay 0.3
      end if
      tell application "System Events"
        if isKeyCode is "1" then
          if mods is {} then
            key code (keyValue as integer)
          else
            key code (keyValue as integer) using mods
          end if
        else
          if mods is {} then
            keystroke keyValue
          else
            keystroke keyValue using mods
          end if
        end if
      end tell
    end run
    """)

_QUIT_APP = textwrap.dedent("""\
    on run argv
      tell application (item 1 of argv) to quit
    end run
    """)

_LIST_RUNNING_APPS = textwrap.dedent("""\
    tell application "System Events"
      set AppleScript's text item delimiters to linefeed
      return (name of every application process whose background only ¬
        is false) as text
    end tell
    """)

_SET_VOLUME = textwrap.dedent("""\
    on run argv
      set volume output volume ((item 1 of argv) as integer)
    end run
    """)

KEY_CODES = types.MappingProxyType({
    'return': 36,
    'enter': 36,
    'tab': 48,
    'space': 49,
    'delete': 51,
    'backspace': 51,
    'escape': 53,
    'esc': 53,
    'forwarddelete': 117,
    'home': 115,
    'end': 119,
    'pageup': 116,
    'pagedown': 121,
    'left': 123,
    'right': 124,
    'down': 125,
    'up': 126,
})

# macOS errors that mean a missing permission, with what the user must do.
_PERMISSION_HINTS = (
    (
        ('-1743', 'not authorized to send apple events', 'not permitted to'
         ' send apple events'),
        'macOS blocked this app from controlling another app. Ask the user to'
        ' allow it in System Settings > Privacy & Security > Automation (turn'
        ' on the target app under Terminal or the app running the assistant),'
        ' then try again.',
    ),
    (
        ('-1719', '-25211', 'assistive access', 'not allowed to send'
         ' keystrokes', 'accessibility'),
        'macOS blocked keyboard, menu or UI control. Ask the user to turn on'
        ' Terminal (or the app running the assistant) in System Settings >'
        ' Privacy & Security > Accessibility, then restart the assistant.',
    ),
    (
        ('-600', "application isn't running", 'application is not running'),
        'The app is not running. Open it with open_app first, then retry.',
    ),
    (
        ('-1728', "can't get"),
        'The script referred to something that does not exist (wrong name,'
        ' no window open, or not supported). Check with app_dictionary,'
        ' list_menu_items or read_ui, or open a window first.',
    ),
    (
        ('is turned off', 'is disabled', 'not enabled'),
        'This way is switched off in the app. Do not retry it or work around'
        ' it: read or act on the screen instead (the screenshot shows the'
        ' page), or tell the user which setting is off.',
    ),
    (
        ("can't convert types", '-1700', 'syntaxerror', 'syntax error'),
        'The script is invalid. Write it again in plain AppleScript (tell'
        ' application "App" ... end tell), or use the screen instead.',
    ),
)

_TELL_APP = re.compile(r'tell\s+application\s+"([^"]+)"', re.I)
_JXA_APP = re.compile(r'Application\(\s*["\']([^"\']+)["\']\s*\)')
_APPLESCRIPT_MARKERS = re.compile(
    r'^\s*(tell\s+application|on\s+run|set\s+\w+\s+to|do\s+shell\s+script|'
    r'display\s+(dialog|notification)|return\s+\w)|\bend\s+tell\b',
    re.I | re.M)
_JXA_MARKERS = re.compile(
    r'\bApplication\(|\bObjC\.|\b(const|let|var|function)\s|=>|;\s*$', re.M)

# The model was trained mostly on Linux/Windows browsers, where Control+<key>
# is the editing shortcut. On macOS these are Command+<key>.
_COMMAND_SHORTCUT_KEYS = frozenset('acflnqrstvwxyz')


def _osascript(script: str, *argv: str) -> list[str]:
  return ['osascript', '-e', script, *argv]


class MacOS(platforms.Platform):
  """macOS."""

  key = 'macos'
  os_name = 'macOS'
  computer_name = 'Mac'
  mod_key = 'command'
  mod_label = 'Command'
  alt_label = 'Option'
  script_label = 'AppleScript'
  script_languages = ('applescript', 'javascript')
  shell_label = 'zsh'
  has_app_dictionary = True
  ui_role_example = 'AXButton'
  script_tips = (
      'Scripts are AppleScript or JXA run with osascript. To bring an app'
      ' to the front use open_app: macOS may ignore AppleScript\'s activate.')
  slow_shell_hint = (
      'Too slow. Never search the whole disk: use mdfind, or look only in'
      ' /Applications or the user folder.')

  # ---- Scripts and shell ------------------------------------------------------

  def detect_language(self, script: str, requested: str) -> str:
    """The language the script is actually written in.

    Models often label AppleScript as JavaScript (or the reverse); running it
    in the wrong one fails with a syntax error and costs a whole model call.
    """
    applescript = bool(_APPLESCRIPT_MARKERS.search(script))
    jxa = bool(_JXA_MARKERS.search(script))
    if applescript and not jxa:
      return 'applescript'
    if jxa and not applescript:
      return 'javascript'
    return requested or 'applescript'

  def script_argv(self, script, language, args):
    command = ['osascript']
    if language == 'javascript':
      command += ['-l', 'JavaScript']
    return command + ['-e', script, *[str(arg) for arg in args]]

  def shell_argv(self, command):
    return ['/bin/zsh', '-c', command]

  def activated_app(self, script):
    """The app a script brings to the front with activate, if any (last one).

    macOS (cooperative activation) often ignores `activate` sent from a
    background process, so the caller also runs `open -a` for it.
    """
    if not re.search(r'\bactivate\b', script, re.I):
      return None
    apps = _TELL_APP.findall(script) or _JXA_APP.findall(script)
    apps = [app for app in apps if app.lower() != 'system events']
    return apps[-1] if apps else None

  def permission_hint(self, error_text):
    lowered = error_text.lower()
    for needles, hint in _PERMISSION_HINTS:
      if any(needle in lowered for needle in needles):
        return hint
    return ''

  # ---- Apps -----------------------------------------------------------------

  def open_app_argv(self, app_name):
    return ['open', '-a', app_name]

  def open_url_argv(self, url, browser=''):
    if browser:
      return ['open', '-a', browser, url]
    return ['open', url]

  def quit_app_argv(self, app_name):
    return _osascript(_QUIT_APP, app_name)

  def list_apps_argv(self):
    return _osascript(_LIST_RUNNING_APPS)

  def search_files_argv(self, name_query):
    return ['mdfind', '-name', name_query]

  def set_volume_argv(self, level):
    return _osascript(_SET_VOLUME, str(level))

  def app_dictionary_argvs(self, app_name):
    """First locates the app, then `sdef <path>` (see GeneralTools)."""
    return [_osascript(_APP_PATH, app_name), ['sdef']]

  # ---- Menus, accessibility tree, shortcuts ---------------------------------

  def list_menus_argv(self, app_name):
    return _osascript(_LIST_MENUS, app_name)

  def click_menu_argv(self, app_name, path):
    return _osascript(_CLICK_MENU, app_name, *path)

  def ui_argv(self, app_name, mode, role, name, value, max_items):
    return _osascript(_UI, app_name, mode, role, name, value, str(max_items))

  def shortcut_argv(self, app_name, key, modifiers):
    stripped = key.strip()
    key_name = stripped.lower() if len(stripped) > 1 else key
    if key_name in KEY_CODES:
      key_value, is_key_code = str(KEY_CODES[key_name]), '1'
    elif len(key) == 1:
      key_value, is_key_code = (key.lower() if modifiers else key), '0'
    else:
      raise platforms.PlatformError(f'Unknown key {key!r}.')
    return _osascript(_PRESS_KEYS, app_name, key_value, is_key_code,
                      *modifiers)

  # ---- Screen, clipboard, keys ---------------------------------------------

  def front_window_rect(self):
    """The frontmost normal window of another app, in points."""
    try:
      import Quartz  # pylint: disable=g-import-not-at-top

      infos = Quartz.CGWindowListCopyWindowInfo(
          Quartz.kCGWindowListOptionOnScreenOnly
          | Quartz.kCGWindowListExcludeDesktopElements,
          Quartz.kCGNullWindowID) or []
      own = os.getpid()
      for info in infos:  # Front to back.
        if info.get(Quartz.kCGWindowLayer) != 0:
          continue
        if info.get(Quartz.kCGWindowOwnerPID) == own:
          continue
        bounds = info.get(Quartz.kCGWindowBounds) or {}
        width, height = int(bounds.get('Width', 0)), int(bounds.get('Height', 0))
        if width > 50 and height > 50:
          return int(bounds.get('X', 0)), int(bounds.get('Y', 0)), width, height
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Could not read the front window', exc_info=True)
    return None

  def grab_screen(self):
    return _grab_main_display()

  def clipboard_read(self):
    try:
      from AppKit import NSPasteboard  # pylint: disable=g-import-not-at-top
      from AppKit import NSPasteboardTypeString  # pylint: disable=g-import-not-at-top
    except ImportError:
      return None
    board = NSPasteboard.generalPasteboard()
    text = board.stringForType_(NSPasteboardTypeString)
    return int(board.changeCount()), str(text or '')

  def clipboard_write(self, text):
    try:
      from AppKit import NSPasteboard  # pylint: disable=g-import-not-at-top
      from AppKit import NSPasteboardTypeString  # pylint: disable=g-import-not-at-top
    except ImportError:
      subprocess.run(['pbcopy'], input=text.encode('utf-8'), check=False)
      return
    board = NSPasteboard.generalPasteboard()
    board.clearContents()
    board.setString_forType_(text, NSPasteboardTypeString)

  def map_keys(self, names):
    """Ctrl+<editing key> -> Command+<key>; meta/super are Command."""
    names = ['command' if name in ('win', 'super', 'meta') else name
             for name in names]
    names = ['option' if name == 'alt' else name for name in names]
    non_modifiers = [name for name in names
                     if name not in ('ctrl', 'command', 'option', 'shift')]
    if (
        'ctrl' in names
        and 'command' not in names
        and len(non_modifiers) == 1
        and non_modifiers[0] in _COMMAND_SHORTCUT_KEYS
    ):
      names = ['command' if name == 'ctrl' else name for name in names]
    return names


def _own_backmost_window(quartz) -> int | None:
  """The ID of this app's back-most on-screen window, or None.

  The window list is ordered front to back, and the bot floats on top, so
  everything below this window is the user's screen without the bot.
  """
  infos = quartz.CGWindowListCopyWindowInfo(
      quartz.kCGWindowListOptionOnScreenOnly, quartz.kCGNullWindowID) or []
  own = [info.get(quartz.kCGWindowNumber) for info in infos
         if info.get(quartz.kCGWindowOwnerPID) == os.getpid()]
  own = [number for number in own if number]
  return int(own[-1]) if own else None


def _grab_main_display():
  """The main display as a PIL image, captured in-process with Quartz.

  Captures only the windows below the bot, so the bot never hides what is
  under it. Returns (image, whether the bot was left out). Falls back to the
  whole display, then to the `screencapture` command.
  """
  from PIL import Image  # pylint: disable=g-import-not-at-top

  try:
    import Quartz  # pylint: disable=g-import-not-at-top

    image_ref = None
    excluded = False
    try:
      below = _own_backmost_window(Quartz)
      if below is not None:
        image_ref = Quartz.CGWindowListCreateImage(
            Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()),
            Quartz.kCGWindowListOptionOnScreenBelowWindow,
            below,
            Quartz.kCGWindowImageDefault,
        )
        excluded = image_ref is not None
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Capture below the bot failed', exc_info=True)
    if image_ref is None:
      image_ref = Quartz.CGDisplayCreateImage(Quartz.CGMainDisplayID())
    if image_ref is None:
      raise RuntimeError('CGDisplayCreateImage returned nothing')
    width = Quartz.CGImageGetWidth(image_ref)
    height = Quartz.CGImageGetHeight(image_ref)
    row_bytes = Quartz.CGImageGetBytesPerRow(image_ref)
    data = Quartz.CGDataProviderCopyData(
        Quartz.CGImageGetDataProvider(image_ref)
    )
    return Image.frombuffer(
        'RGBA', (width, height), bytes(data), 'raw', 'BGRA', row_bytes, 1
    ), excluded
  except Exception:  # pylint: disable=broad-exception-caught
    logging.debug('Quartz capture failed; using screencapture', exc_info=True)
  fd, path = tempfile.mkstemp(suffix='.png')
  os.close(fd)
  try:
    subprocess.run(
        ['screencapture', '-x', '-m', '-t', 'png', path], check=True
    )
    with Image.open(path) as image:
      image.load()
      return image.copy(), False
  finally:
    os.remove(path)
