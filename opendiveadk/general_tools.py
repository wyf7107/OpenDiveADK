"""General action tools for the task worker, on macOS, Windows and Linux.

A handful of primitives that reach almost any app, instead of one tool per
task: scripts (AppleScript/JXA on macOS, PowerShell on Windows, bash on
Linux), the scripting dictionary (macOS), the menu bar, the accessibility
tree, keyboard shortcuts, a restricted shell, and screen control. The OS
specific command lines come from the platform layer (platforms/). Each tool
takes one `args` dict and returns a JSON dict.
Approval is not decided here: the worker's risk gate runs before every call.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
import logging
import os
import subprocess
import types
from typing import Any
import urllib.parse
import xml.etree.ElementTree as ElementTree

from opendiveadk import platforms
from opendiveadk import skills

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
ScreenRunner = Callable[[str], Awaitable[str]]
ToolResult = dict[str, Any]

_TIMEOUT_S = 60
# Shell commands are for quick lookups; a long one is usually a disk-wide
# search the model should not make (it froze a task for a minute).
_SHELL_TIMEOUT_S = 15
_MAX_OUTPUT_CHARS = 2500
_EFFECT_PARAM = {
    'type': 'string',
    'enum': ['read', 'change', 'destructive'],
    'description': (
        'What this does: read (only looks), change (creates or edits'
        ' something), destructive (deletes, sends, quits or cannot be undone).'
    ),
}
_SUMMARY_PARAM = {
    'type': 'string',
    'description': 'One short sentence for the user saying what this does.',
}

_MODIFIERS = types.MappingProxyType({
    'command': 'command',
    'cmd': 'command',
    'meta': 'command',
    'shift': 'shift',
    'option': 'option',
    'alt': 'option',
    'control': 'control',
    'ctrl': 'control',
})


_RUN_SCRIPT_DESCRIPTIONS = types.MappingProxyType({
    'macos': (
        'Runs AppleScript or JavaScript for Automation (JXA) with'
        ' osascript. The main way to control scriptable apps (Calendar,'
        ' Reminders, Notes, Mail, Messages, Music, Finder, Safari, Chrome,'
        ' System Events). Pass user-provided values in `args` and read'
        ' them from argv (`on run argv` / `function run(argv)`) instead'
        ' of pasting them into the script.'),
    'windows': (
        'Runs a Windows PowerShell 5.1 script. The main way to automate'
        ' Windows and apps with cmdlets, COM objects (Outlook, Excel, Word,'
        ' Shell.Application) and UI Automation. Pass user-provided values'
        ' in `args` and read them from the $argv string array instead of'
        ' pasting them into the script.'),
    'linux': (
        'Runs a bash script. The main way to automate the desktop and apps'
        ' with command-line tools (wmctrl, xdotool, xdg-open, gsettings,'
        ' gdbus, notify-send) and files. Pass user-provided values in'
        ' `args` and read them as "$1", "$2", ... instead of pasting them'
        ' into the script.'),
})
_MODIFIER_ENUMS = types.MappingProxyType({
    'macos': ['command', 'shift', 'option', 'control'],
    'windows': ['control', 'shift', 'alt'],
    'linux': ['control', 'shift', 'alt'],
})


def _default_runner(
    args: Sequence[str], timeout: float = _TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
  return platforms.run_command(args, timeout)


def _truncate(text: str) -> str:
  if len(text) <= _MAX_OUTPUT_CHARS:
    return text
  return text[:_MAX_OUTPUT_CHARS] + f'\n… ({len(text)} chars, truncated)'


def summarize_sdef(xml_text: str, search: str = '') -> str:
  """Turns an app's scripting definition (sdef XML) into a compact summary."""
  root = ElementTree.fromstring(xml_text)
  needle = search.strip().lower()
  lines = []
  for suite in root.iter('suite'):
    suite_lines = []
    for command in suite.findall('command'):
      name = command.get('name', '')
      description = command.get('description', '')
      params = [p.get('name', '') for p in command.findall('parameter')]
      text = f'  command {name}: {description}'
      if params:
        text += f' (params: {", ".join(params)})'
      if not needle or needle in text.lower():
        suite_lines.append(text)
    for cls in [*suite.findall('class'), *suite.findall('class-extension')]:
      name = cls.get('name') or cls.get('extends', '')
      description = cls.get('description', '')
      props = [p.get('name', '') for p in cls.findall('property')][:20]
      elements = [e.get('type', '') for e in cls.findall('element')]
      responds = [r.get('command', '') for r in cls.findall('responds-to')]
      text = f'  class {name}: {description}'
      if props:
        text += f' | properties: {", ".join(props)}'
      if elements:
        text += f' | elements: {", ".join(elements)}'
      if responds:
        text += f' | responds to: {", ".join(responds)}'
      if not needle or needle in text.lower():
        suite_lines.append(text)
    if suite_lines:
      lines.append(f'suite {suite.get("name", "")}:')
      lines.extend(suite_lines)
  return '\n'.join(lines) or 'Nothing matched.'


class GeneralTools:
  """The worker's host tools. `functions()` maps tool names to callables."""

  def __init__(
      self,
      skill_library: skills.SkillLibrary,
      runner: CommandRunner = _default_runner,
      screen_runner: ScreenRunner | None = None,
      platform: platforms.Platform | None = None,
  ):
    self._platform = platform or platforms.current()
    self._skills = skill_library
    self._runner = runner
    self._screen_runner = screen_runner

  # ---- Registration ------------------------------------------------------

  def specs(self) -> list[dict[str, Any]]:
    """Tool declarations (ToolSpec dicts) for the worker, for this OS."""
    plat = self._platform
    specs = [
        _spec(
            'run_script',
            _RUN_SCRIPT_DESCRIPTIONS[plat.key],
            {
                'script': {'type': 'string', 'description': 'Script source.'},
                'language': {
                    'type': 'string',
                    'enum': list(plat.script_languages),
                    'description': f'Default {plat.script_languages[0]}.',
                },
                'args': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'Values passed to the script as arguments.',
                },
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['script', 'effect', 'summary'],
        ),
        _spec(
            'app_dictionary',
            "Summarizes what an app can do from scripts (its sdef): commands,"
            ' classes, properties. Call before writing a script for an app'
            ' you are unsure about.',
            {
                'app_name': {'type': 'string'},
                'search': {
                    'type': 'string',
                    'description': 'Optional word to filter by, e.g. "tab".',
                },
            },
            ['app_name'],
        ),
        _spec(
            'list_menu_items',
            "Lists an app's menu bar items as paths like"
            ' "File > New Tab". Works in apps that have a menu bar.',
            {'app_name': {'type': 'string'}},
            ['app_name'],
        ),
        _spec(
            'click_menu_item',
            'Clicks a menu bar item by path, e.g. ["File", "New Tab"] or'
            ' ["View", "Sort By", "Name"]. Use exact names from'
            ' list_menu_items.',
            {
                'app_name': {'type': 'string'},
                'path': {'type': 'array', 'items': {'type': 'string'}},
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['app_name', 'path', 'effect', 'summary'],
        ),
        _spec(
            'read_ui',
            "Lists named controls in the app's front window from the"
            ' accessibility tree: role, name and value per line.',
            {
                'app_name': {'type': 'string'},
                'max_items': {'type': 'integer', 'description': 'Default 150.'},
            },
            ['app_name'],
        ),
        _spec(
            'press_ui',
            'Presses a control in the front window by role and name, as'
            ' listed by read_ui (e.g. role "%s", name "New Event").'
            % plat.ui_role_example,
            {
                'app_name': {'type': 'string'},
                'role': {'type': 'string'},
                'name': {'type': 'string'},
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['app_name', 'role', 'name', 'effect', 'summary'],
        ),
        _spec(
            'set_ui_value',
            'Sets the value of a text field or similar control by role and'
            ' name, as listed by read_ui.',
            {
                'app_name': {'type': 'string'},
                'role': {'type': 'string'},
                'name': {'type': 'string'},
                'value': {'type': 'string'},
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['app_name', 'role', 'name', 'value', 'effect', 'summary'],
        ),
        _spec(
            'press_shortcut',
            'Presses a keyboard shortcut, optionally after bringing an app'
            ' to the front. Key is one character or one of: return, tab,'
            ' space, delete, escape, forwarddelete, home, end, pageup,'
            ' pagedown, left, right, up, down.',
            {
                'key': {'type': 'string'},
                'modifiers': {
                    'type': 'array',
                    'items': {
                        'type': 'string',
                        'enum': _MODIFIER_ENUMS[plat.key],
                    },
                },
                'app_name': {'type': 'string'},
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['key', 'effect', 'summary'],
        ),
        _spec(
            'run_shell',
            f'Runs a {plat.shell_label} command in the home folder'
            f' ({_SHELL_TIMEOUT_S} s limit). For files and system'
            ' information. No sudo or administrator rights.',
            {
                'command': {'type': 'string'},
                'effect': _EFFECT_PARAM,
                'summary': _SUMMARY_PARAM,
            },
            ['command', 'effect', 'summary'],
        ),
        _spec(
            'open_app',
            'Opens or brings an app to the front.',
            {'app_name': {'type': 'string'}},
            ['app_name'],
        ),
        _spec(
            'open_url',
            'Opens an http(s) URL, in a specific browser if given.',
            {
                'url': {'type': 'string'},
                'browser': {
                    'type': 'string',
                    'description': 'Optional app name, e.g. "Google Chrome".',
                },
            },
            ['url'],
        ),
        _spec(
            'save_skill',
            'Saves a script that just worked (and was checked) as a reusable'
            ' skill, so the same kind of task works first time later. Content'
            ' must say how to call it: which tool, the script, and what argv'
            ' means.',
            {
                'name': {
                    'type': 'string',
                    'description': 'lowercase-with-dashes, e.g.'
                    ' "chrome-new-tab".',
                },
                'description': {
                    'type': 'string',
                    'description': 'When to use it, in one sentence.',
                },
                'content': {'type': 'string'},
            },
            ['name', 'description', 'content'],
        ),
    ]
    if not plat.has_app_dictionary:
      specs = [spec for spec in specs if spec['name'] != 'app_dictionary']
    if self._screen_runner is not None:
      specs.append(
          _spec(
              'use_screen',
              'Last resort: a screen-control agent looks at the screen and'
              ' clicks and types to do one self-contained task. Slow. Use'
              ' only when scripts, menus, UI controls and shortcuts failed.',
              {
                  'task': {'type': 'string'},
                  'effect': _EFFECT_PARAM,
                  'summary': _SUMMARY_PARAM,
              },
              ['task', 'effect', 'summary'],
          )
      )
    return specs

  def functions(self) -> dict[str, Callable[..., Awaitable[ToolResult]]]:
    """Tool name -> async callable taking one args dict."""
    names = [spec['name'] for spec in self.specs()]
    return {name: _adapt(getattr(self, name)) for name in names}

  # ---- Helpers -------------------------------------------------------------

  async def _run(
      self, args: Sequence[str], timeout: float = _TIMEOUT_S
  ) -> ToolResult:
    try:
      completed = await asyncio.to_thread(self._runner, args, timeout)
    except FileNotFoundError:
      return {'ok': False, 'error': f'Command not found: {args[0]}'}
    except subprocess.TimeoutExpired:
      return {'ok': False, 'error': f'Timed out after {timeout:.0f} s'}
    result: ToolResult = {'ok': completed.returncode == 0}
    output = completed.stdout.strip()
    if output:
      result['output'] = _truncate(output)
    if completed.returncode != 0:
      error = completed.stderr.strip() or 'Unknown error'
      result['error'] = _truncate(error)
      hint = self._platform.permission_hint(error)
      if hint:
        result['hint'] = hint
    return result

  async def _run_argv(self, build: Callable[[], list[str]]) -> ToolResult:
    """Runs the command line `build()` returns; it may refuse (bad input)."""
    try:
      argv = build()
    except platforms.PlatformError as e:
      return {'ok': False, 'error': str(e)}
    return await self._run(argv)

  # ---- Tools ---------------------------------------------------------------

  async def run_script(
      self,
      script: str,
      effect: str,
      summary: str,
      language: str = '',
      args: list[str] | None = None,
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    languages = self._platform.script_languages
    language = language or languages[0]
    if language not in languages:
      # Models sometimes name the wrong language; the OS has one or two.
      logging.info('run_script: unknown language %r, using %s', language,
                   languages[0])
      language = languages[0]
    detected = self._platform.detect_language(script, language)
    if detected != language:
      logging.info('run_script: running as %s (labelled %s)', detected,
                   language)
      language = detected
    result = await self._run(
        self._platform.script_argv(script, language, args or []))
    # macOS (cooperative activation) often ignores `activate` sent from a
    # background process: the script succeeds but the app stays behind.
    # Launch Services (`open -a`) reliably brings it to the front.
    app = self._platform.activated_app(script)
    if result.get('ok') and app:
      await self._run(self._platform.open_app_argv(app))
      result['brought_to_front'] = app
    return result

  async def app_dictionary(self, app_name: str, search: str = '') -> ToolResult:
    try:
      locate, sdef = self._platform.app_dictionary_argvs(app_name)
    except platforms.PlatformError as e:
      return {'ok': False, 'error': str(e)}
    located = await self._run(locate)
    if not located['ok'] or not located.get('output'):
      return {'ok': False, 'error': f'App not found: {app_name}'}
    try:
      completed = await asyncio.to_thread(
          self._runner, [*sdef, located['output']], _TIMEOUT_S
      )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
      return {'ok': False, 'error': f'sdef failed: {e}'}
    if completed.returncode != 0 or not completed.stdout.strip():
      return {
          'ok': False,
          'error': f'{app_name} has no scripting dictionary. Try menus or'
          ' read_ui instead.',
      }
    try:
      summary = summarize_sdef(completed.stdout, search)
    except ElementTree.ParseError as e:
      return {'ok': False, 'error': f'Could not read the dictionary: {e}'}
    return {'ok': True, 'dictionary': _truncate(summary)}

  async def list_menu_items(self, app_name: str) -> ToolResult:
    result = await self._run_argv(
        lambda: self._platform.list_menus_argv(app_name))
    if result['ok']:
      result['menu_items'] = [
          line for line in result.pop('output', '').splitlines()
          if line.strip()][:600]
    return result

  async def click_menu_item(
      self, app_name: str, path: list[str], effect: str, summary: str
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    if not 2 <= len(path) <= 3:
      return {'ok': False, 'error': 'Path needs 2 or 3 parts.'}
    return await self._run_argv(
        lambda: self._platform.click_menu_argv(app_name, path))

  async def read_ui(self, app_name: str, max_items: int = 150) -> ToolResult:
    result = await self._run_argv(lambda: self._platform.ui_argv(
        app_name, 'read', '', '', '', int(max_items)))
    if result['ok']:
      controls = []
      for line in result.pop('output', '').splitlines():
        if not line.strip():
          continue
        role, _, rest = line.partition('\t')
        name, _, value = rest.partition('\t')
        controls.append({'role': role, 'name': name, 'value': value[:200]})
      result['controls'] = controls
    return result

  async def press_ui(
      self, app_name: str, role: str, name: str, effect: str, summary: str
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    return await self._run_argv(lambda: self._platform.ui_argv(
        app_name, 'press', role, name, '', 0))

  async def set_ui_value(
      self,
      app_name: str,
      role: str,
      name: str,
      value: str,
      effect: str,
      summary: str,
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    return await self._run_argv(lambda: self._platform.ui_argv(
        app_name, 'set', role, name, value, 0))

  async def press_shortcut(
      self,
      key: str,
      effect: str,
      summary: str,
      modifiers: list[str] | None = None,
      app_name: str = '',
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    mods = []
    for modifier in modifiers or []:
      name = _MODIFIERS.get(str(modifier).strip().lower())
      if name is None:
        return {'ok': False, 'error': f'Unknown modifier {modifier!r}.'}
      if name not in mods:
        mods.append(name)
    return await self._run_argv(
        lambda: self._platform.shortcut_argv(app_name, key, mods))

  async def run_shell(
      self, command: str, effect: str, summary: str
  ) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    result = await self._run(self._platform.shell_argv(command),
                             _SHELL_TIMEOUT_S)
    if str(result.get('error', '')).startswith('Timed out'):
      result['hint'] = self._platform.slow_shell_hint
    return result

  async def open_app(self, app_name: str) -> ToolResult:
    return await self._run(self._platform.open_app_argv(app_name))

  async def open_url(self, url: str, browser: str = '') -> ToolResult:
    if urllib.parse.urlparse(url).scheme.lower() not in ('http', 'https'):
      return {'ok': False, 'error': 'Only http and https URLs are allowed.'}
    return await self._run(self._platform.open_url_argv(url, browser))

  async def save_skill(
      self, name: str, description: str, content: str
  ) -> ToolResult:
    try:
      self._skills.save(name, description, content)
    except ValueError as e:
      return {'ok': False, 'error': str(e)}
    return {'ok': True, 'saved': name}

  async def use_screen(self, task: str, effect: str, summary: str) -> ToolResult:
    del effect, summary  # Used by the risk gate.
    if self._screen_runner is None:
      return {'ok': False, 'error': 'Screen control is turned off.'}
    try:
      report = await self._screen_runner(task)
    except Exception as e:  # pylint: disable=broad-exception-caught
      return {'ok': False, 'error': f'{type(e).__name__}: {e}'}
    return {'ok': True, 'report': report}


def _spec(
    name: str,
    description: str,
    properties: Mapping[str, Any],
    required: Sequence[str],
) -> dict[str, Any]:
  return {
      'name': name,
      'description': description,
      'parameters': {
          'type': 'object',
          'properties': dict(properties),
          'required': list(required),
      },
  }


def _adapt(
    method: Callable[..., Awaitable[ToolResult]],
) -> Callable[..., Awaitable[ToolResult]]:
  """Wraps a keyword method as a tool taking one `args` dict."""

  async def tool(args: Mapping[str, Any], **_: Any) -> ToolResult:
    try:
      return await method(**dict(args or {}))
    except TypeError as e:
      return {'ok': False, 'error': f'Bad arguments: {e}'}

  tool.__name__ = method.__name__
  return tool
