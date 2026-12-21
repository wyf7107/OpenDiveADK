"""The task agent: carries out tasks with scripts, the mouse and keyboard, or
both, choosing the easier method for each step.

Modes (menu "How it acts"):
- auto: app-level steps (open, switch or quit apps, read data, files) use
  scripts; in-app UI work (tabs, typing a message, buttons) uses the mouse
  and keyboard. One Gemini 3+ model gets both the general tools and the
  built-in computer-use tool and mixes them freely.
- screen: mouse and keyboard only.
- scripts: scripts, menus and UI controls only (used when screen control
  is not available).

Approvals:
- Script actions: the risk gate (risk.py); in Ask mode changes need Allow.
- Mouse and keyboard: in Ask mode, the first screen action of a task asks
  once ("use your mouse and keyboard for: …"); Turbo skips it.
- Steps the model flags as risky (safety_decision "require_confirmation")
  always ask, in every mode, as the computer-use API requires.

Long tasks stay fast: only the newest screenshots are sent to the model.
"""

import asyncio
from collections.abc import Callable, Mapping
import hashlib
import json
import re
import logging
import pathlib
import textwrap
import time
from typing import Any

from google.adk.agents import Agent
from google.adk.agents import RunConfig
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.computer_use import base_computer
from google.adk.tools.computer_use.computer_use_tool import ComputerUseTool
from google.adk.tools.computer_use.computer_use_toolset import ComputerUseToolset
from google.adk.tools.tool_confirmation import ToolConfirmation
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from opendiveadk import clipboard as clipboard_lib
from opendiveadk import platforms
from opendiveadk import confirmation
from opendiveadk import general_tools
from opendiveadk import preferences
from opendiveadk import risk
from opendiveadk import skills
from opendiveadk import worker_common

MODE_AUTO = 'auto'
MODE_SCREEN = 'screen'
MODE_SCRIPTS = 'scripts'

_APP_NAME = 'task_agent'
_USER_ID = 'local_user'
# Complicated tasks need many steps; each one is visible on the bot.
MAX_STEPS = 80
TASK_TIMEOUT_S = 600.0
# Only the newest screenshot is sent with each model request; older ones are
# not needed (no verification) and cost input tokens on every call.
KEEP_SCREENSHOTS = 1
# Earlier tasks kept as context in each request ("the current page"); older
# ones are dropped from the request so prompts do not grow all session.
KEEP_TASKS = 2
_TASK_PREFIX = 'Now: '

_INTRO = textwrap.dedent("""\
    You carry out tasks on the user's %COMPUTER% (%OS%) and report back in one or two
    short spoken sentences (no markdown, no lists).
    Work fast: decide the steps, then do them without double-checking. Do
    not re-read or re-screenshot to confirm an action worked; move straight
    on. Only look again when you need information for the next step.
    """)

_SCRIPTS_METHOD = textwrap.dedent("""\
    Scripts and app controls:
    - If a listed skill matches, load_skill it and follow it.
    - To bring an app to the front (switch to it), use open_app.
    - run_script (%SCRIPT%) for scriptable apps, settings and files.
      %SCRIPT_TIPS%
      list_menu_items/click_menu_item for menu
      actions. read_ui/press_ui/set_ui_value for buttons and fields.
      press_shortcut for standard shortcuts. run_shell for files and system
      information. open_app/open_url to open things.
    - Label every action's effect (read, change, destructive) honestly with a
      short summary the user sees. Pass user text in args, not in scripts.
    - When a new script worked, save_skill it.
    """)

_SCREEN_METHOD = textwrap.dedent("""\
    Mouse and keyboard:
    - Use %MOD% shortcuts: %MOD%+T new tab, %MOD%+N new window, %MOD%+W
      close tab, %MOD%+L address bar.
    - To open an app, use open_app (or the system's app search).
    - Prefer a shortcut or a visible menu item over hunting with the mouse.
    - Send several actions in one reply whenever you know them (for
      example: click a field, type, press Tab, type, press Return). Every
      reply costs seconds; batching is much faster than one action per reply.
    - Do not take screenshots just to confirm; each action already returns
      the latest screen.
    - The round ADK logo window in a screen corner is you: ignore it.
    """)

_AUTO_GUIDE = textwrap.dedent("""\
    Choose the easier method for each step, and mix them:
    - Scripts for app-level steps %OS% already provides: open, switch to,
      hide or quit apps; read data (events, files, window titles); files.
    - Mouse and keyboard for work inside an app's window: tabs, typing and
      sending a message, filling forms, clicking buttons, anything visual,
      or anything with no matching skill.
    - If one method fails, try the other.
    """)

_FINISH = textwrap.dedent("""\
    SPEED RULES (most important; every reply takes seconds):
    - Finish in as few replies as possible. Usually that is ONE reply.
    - Put every action you can predict into one reply, in order, e.g.
      [click the search box, type "ADK", press Return].
    - End the reply that completes the task with finish, alongside its
      actions. Clicks and keys almost always work; you do not need to see
      the result first. Example for "open the Chat section":
      one reply = [click Chat in the left sidebar, finish "Opened Chat."].
      If an action fails, finish is refused and you can continue.
    - Never spend a reply only to report, to look, or to confirm.
    - Prefer shortcuts that skip clicking ("/" focuses search in Gmail and
      many sites, %MOD%+L the address bar). To send or submit in a chat,
      message or search box, press Return (or %MOD%+Return) instead of
      clicking a Send button.
    - If an action's result says the screen did not change, do not repeat
      it; try a different way.
    """)

_RULES = textwrap.dedent("""\
    Rules:
    - Only do what the task asks. Never buy, send, delete, sign in, change
      settings or close unsaved work unless the task says so.
    - Typing or pasting text is not sending it: press Return or a Send
      button only when the task says to send or submit.
    - Do the kind of action asked, never a substitute: switching to or
      finding something that exists never means opening, creating or
      navigating to a new one. If you cannot find it, finish and name the
      closest matches you saw.
    - Names in the task were heard by speech recognition and may be split,
      misspelled or differently cased. Match loosely (ignore case, spaces
      and punctuation; take the closest match). When an exact lookup finds
      nothing, list what exists once and pick the closest yourself; do not
      retry the same exact-text search.
    - Use what earlier results already showed instead of fetching it again.
    - If a tool error has a hint about a %OS% permission, stop and tell the
      user exactly which setting to turn on.
    - If the user denies or rejects an action, or it is blocked, do not try
      another way to do the same thing. Stop and say what was not done.
    - If you need information only the user has, stop and ask in your reply.
    """)

_ACTION_CAPTIONS = {
    'click_at': 'Clicking',
    'click': 'Clicking',
    'hover_at': 'Pointing',
    'move': 'Pointing',
    'type_text_at': 'Typing',
    'type': 'Typing',
    'key_combination': 'Pressing {keys}',
    'hotkey': 'Pressing {keys}',
    'press_key': 'Pressing {key}',
    'scroll_document': 'Scrolling',
    'scroll_at': 'Scrolling',
    'scroll': 'Scrolling',
    'drag_and_drop': 'Dragging',
    'navigate': 'Opening a page',
    'open_web_browser': 'Opening the browser',
    'search': 'Opening search',
    'go_back': 'Going back',
    'go_forward': 'Going forward',
    'wait': 'Waiting',
    'take_screenshot': 'Looking at the screen',
    'current_state': 'Looking at the screen',
}


def instruction_for(mode: str, skill_records: list[skills.SkillRecord]) -> str:
  """Builds the agent instruction for a mode."""
  parts = [_INTRO, _FINISH]
  if mode in (MODE_AUTO, MODE_SCRIPTS):
    parts.append(_SCRIPTS_METHOD)
  if mode in (MODE_AUTO, MODE_SCREEN):
    parts.append(_SCREEN_METHOD)
  if mode == MODE_AUTO:
    parts.append(_AUTO_GUIDE)
  parts.append(_RULES)
  text = platforms.current().render('\n'.join(parts))
  if mode != MODE_SCREEN and skill_records:
    text += '\nSkills (load one with load_skill):\n' + '\n'.join(
        f'- {record.name}: {record.description}' for record in skill_records
    )
  return text


def action_caption(name: str, args: Mapping[str, Any]) -> str:
  """What the bot shows for one mouse or keyboard action."""
  template = _ACTION_CAPTIONS.get(name, 'Working on it')
  values = dict(args)
  if isinstance(values.get('keys'), list):
    values['keys'] = '+'.join(str(key) for key in values['keys'])
  try:
    return template.format(**values)
  except (KeyError, IndexError, ValueError):
    return template.split(' {', 1)[0]


def prune_screenshots(
    contents: list[types.Content], keep: int = KEEP_SCREENSHOTS
) -> tuple[list[types.Content], int]:
  """Drops all but the newest `keep` screenshots from a request's history.

  Counts screenshots returned by actions and the ones attached to task
  messages. Returns new contents (originals are not modified, so the session
  keeps them) and how many screenshots were dropped.
  """
  seen = 0
  dropped = 0
  pruned: list[types.Content] = []
  for content in reversed(contents):
    new_parts = []
    changed = False
    for part in reversed(content.parts or []):
      response = part.function_response
      if response is not None and response.parts and any(
          p.inline_data for p in response.parts
      ):
        seen += 1
        if seen > keep:
          note = dict(response.response or {})
          note['screenshot'] = 'omitted (older step)'
          part = part.model_copy(update={
              'function_response': response.model_copy(
                  update={'parts': None, 'response': note}
              )
          })
          dropped += 1
          changed = True
      elif part.inline_data is not None and (
          part.inline_data.mime_type or ''
      ).startswith('image/'):
        seen += 1
        if seen > keep:
          part = types.Part(text='(earlier screenshot omitted)')
          dropped += 1
          changed = True
      new_parts.append(part)
    new_parts.reverse()
    pruned.append(
        content.model_copy(update={'parts': new_parts}) if changed else content
    )
  pruned.reverse()
  return pruned, dropped


# Loop guards (enforced in code, not left to the model):
# - the same action with the same arguments may run at most this many times;
MAX_SAME_ACTION = 2
# - at most this many script/shell runs per task before it must stop;
MAX_SCRIPT_RUNS = 12
# Failed scripts per task before scripts are refused: a model that keeps
# writing broken scripts should switch method or stop. Scripts that work
# (e.g. listing tabs to find the right one) do not count.
MAX_SCRIPT_FAILURES = 3
_SCRIPT_TOOLS = frozenset({'run_script', 'run_shell'})
# - read actions that only re-check earlier work are refused.
_VERIFY_WORDS = re.compile(
    r'\b(verify|verifying|verification|check|checking|confirm|confirming'
    r'|make sure|ensure|double-check|validate)\b',
    re.I,
)
# Pointer actions whose effect is visible; keyboard shortcuts are not judged
# by the screen (copy, for example, changes nothing you can see).
POINTER_ACTIONS = frozenset({
    'click', 'click_at', 'double_click', 'right_click', 'drag_and_drop',
    'scroll', 'scroll_at', 'scroll_document', 'type_text_at',
})
# After this many pointer actions in a row that change nothing, more are
# refused and the model must finish and report.
MAX_UNCHANGED_STREAK = 3
_QUOTED = re.compile(r'["“”‘’\']([^"“”‘’]{2,})["“”‘’\']')
_MORE_STEPS = re.compile(r'\b(and|then|after|paste|send|switch|open)\b', re.I)


def _normalized(text: str) -> str:
  return ' '.join(text.split()).strip().rstrip('.').casefold()


def copy_only_target(request: str) -> str | None:
  """The quoted text of a task that only copies it, normalized, else None.

  E.g. 'Copy the message "Hi there" to the clipboard' -> 'hi there'. Tasks
  with more steps ("... and switch to the tab") return None.
  """
  if not re.match(r'\s*copy\b', request, re.I):
    return None
  quoted = _QUOTED.findall(request)
  if len(quoted) != 1:
    return None
  rest = _QUOTED.sub('', request)
  if _MORE_STEPS.search(rest):
    return None
  return _normalized(quoted[0])

# Refused actions in a row after which the task ends: the model is not
# listening to the refusals and would only burn calls until the step limit.
MAX_REFUSALS_IN_A_ROW = 3
# Clipboard text shown to the worker after a copy, and returned to voice.
CLIPBOARD_NOTE_CHARS = 400
COPIED_TEXT_CHARS = 1000
# Click positions within this many units of the model's 0-999 grid count as
# the same spot for the repeat limit.
SAME_SPOT_GRID = 10
# Outputs of earlier steps are cut to this many characters in later requests.
OLD_OUTPUT_CHARS = 300

_UNCHANGED_NOTE = (
    'Nothing visible changed after this action. Do not repeat it. If you'
    ' clicked a text field, it is most likely focused now (a caret is too'
    ' small to see): go on and type or paste (%MOD%+V). Otherwise try'
    ' something else: a keyboard shortcut (e.g. Return to send or submit),'
    ' a different spot, or another element.'
).replace('%MOD%', platforms.current().mod_label)


def _screen_signature(png: bytes):
  try:
    from opendiveadk import screenshots  # pylint: disable=g-import-not-at-top
  except ImportError:  # No Pillow: fall back to exact comparison.
    return hashlib.sha1(png).digest()
  return screenshots.signature(png) or hashlib.sha1(png).digest()


def _same_screen(first, second) -> bool:
  if first is None or second is None:
    return False
  if len(first) == 20 or len(second) == 20:  # SHA-1 fallback.
    return first == second
  from opendiveadk import screenshots  # pylint: disable=g-import-not-at-top
  return screenshots.looks_same(first, second)


def mark_unchanged_screens(
    content: types.Content, last_signature
) -> tuple[types.Content, Any, list[tuple[str, bool]]]:
  """Notes pointer actions whose screenshot looks like the previous one.

  ADK attaches each action's screenshot to its function response. Compares
  small grayscale thumbnails, so a blinking cursor still counts as
  unchanged. Returns the (possibly copied) content, the signature of its
  last screenshot, and (action name, unchanged?) for each pointer action.
  """
  new_parts = []
  outcomes = []
  changed = False
  for part in content.parts or []:
    response = part.function_response
    images = [p.inline_data.data for p in (response.parts or [])
              if p.inline_data and p.inline_data.data] if response else []
    if images:
      current = _screen_signature(images[-1])
      if response.name in POINTER_ACTIONS:
        unchanged = _same_screen(current, last_signature)
        outcomes.append((response.name or '', unchanged))
        if unchanged:
          note = dict(response.response or {})
          note['screen_changed'] = False
          note['note'] = _UNCHANGED_NOTE
          part = part.model_copy(update={
              'function_response': response.model_copy(
                  update={'response': note})
          })
          changed = True
      last_signature = current
    new_parts.append(part)
  if changed:
    content = content.model_copy(update={'parts': new_parts})
  return content, last_signature, outcomes


def _result_preview(response: Any, limit: int = 150) -> str:
  """A one-line summary of a tool result for the log."""
  if not isinstance(response, Mapping):
    return repr(response)[:limit]
  if response.get('error'):
    return 'ERROR ' + str(response['error']).replace('\n', ' ')[:limit]
  shown = {key: value for key, value in response.items() if key != 'image'}
  if 'image' in response:
    shown['image'] = '<screenshot>'
  text = json.dumps(shown, default=str).replace('\\n', ' ')
  return ('ok ' if response.get('ok', True) else 'not ok ') + text[:limit]


def shrink_old_outputs(
    contents: list[types.Content], limit: int = OLD_OUTPUT_CHARS
) -> list[types.Content]:
  """Cuts long tool outputs in all but the newest message to a preview.

  The newest results are what the model needs now; older outputs (e.g. a
  whole clipboard) would otherwise be re-sent on every call.
  """
  shrunk = []
  for index, content in enumerate(contents):
    if index == len(contents) - 1:
      shrunk.append(content)
      continue
    new_parts = []
    changed = False
    for part in content.parts or []:
      response = part.function_response
      if response is not None and isinstance(response.response, dict):
        body = response.response
        result = body.get('result', body)
        if isinstance(result, dict):
          trimmed = {}
          for key, value in result.items():
            if isinstance(value, str) and len(value) > limit:
              value = value[:limit] + f'... ({len(value)} chars)'
              changed = True
            trimmed[key] = value
          if trimmed != result:
            new_body = dict(body)
            if 'result' in body:
              new_body['result'] = trimmed
            else:
              new_body = trimmed
            part = part.model_copy(update={
                'function_response': response.model_copy(
                    update={'response': new_body})
            })
      new_parts.append(part)
    shrunk.append(
        content.model_copy(update={'parts': new_parts}) if changed else content
    )
  return shrunk


def trim_old_tasks(
    contents: list[types.Content], keep: int = KEEP_TASKS
) -> tuple[list[types.Content], int]:
  """Keeps only the last `keep` tasks of a request's history.

  A task starts at a user message whose text begins with the task prefix.
  Returns the trimmed contents (a new list) and how many were dropped.
  """
  starts = [
      i for i, content in enumerate(contents)
      if content.role == 'user' and any(
          (part.text or '').startswith(_TASK_PREFIX)
          for part in content.parts or []
      )
  ]
  if len(starts) <= keep:
    return contents, 0
  cut = starts[-keep]
  return contents[cut:], cut


class SpecTool(BaseTool):
  """An ADK tool built from a ToolSpec dict and an args function.

  Both worker engines then send the model exactly the same declarations.
  """

  def __init__(self, spec: Mapping[str, Any], function):
    super().__init__(name=spec['name'], description=spec['description'])
    self._parameters = spec['parameters']
    self._function = function

  def _get_declaration(self) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=self.name,
        description=self.description,
        parameters_json_schema=self._parameters,
    )

  async def run_async(
      self, *, args: dict[str, Any], tool_context: ToolContext
  ) -> Any:
    del tool_context  # Unused.
    # Models sometimes attach a computer-use safety_decision to these tools
    # too. TaskAgent asks the user first (see _before_tool); the response must
    # then acknowledge it, or the API rejects the next request.
    safety = args.pop('safety_decision', None)
    result = await self._function(args)
    if (isinstance(safety, Mapping)
        and safety.get('decision') == 'require_confirmation'
        and isinstance(result, Mapping)):
      result = {**result, 'safety_acknowledgement': 'true'}
    return result


class FinishTool(BaseTool):
  """Ends the task with the spoken answer, with no extra model call.

  The model calls it in the same reply as its last action. Setting
  skip_summarization makes ADK stop instead of asking the model again just
  to say "done", which saves a whole model call per task.
  """

  def __init__(self):
    super().__init__(
        name='finish',
        description=(
            'Ends the task. Call it in the SAME reply as the actions that'
            ' complete the task (no need to see their result first), with'
            ' the one or two sentences to tell the user.'
        ),
    )

  def _get_declaration(self) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=self.name,
        description=self.description,
        parameters_json_schema={
            'type': 'object',
            'properties': {'answer': {'type': 'string'}},
            'required': ['answer'],
        },
    )

  async def run_async(
      self, *, args: dict[str, Any], tool_context: ToolContext
  ) -> Any:
    tool_context.actions.skip_summarization = True
    return {'answer': str(args.get('answer', ''))}


def _load_skill_tool(records: list[skills.SkillRecord]) -> SpecTool:
  by_name = {record.name: record for record in records}

  async def load_skill(args: Mapping[str, Any]) -> dict[str, Any]:
    record = by_name.get(str(args.get('name', '')))
    if record is None:
      return {'error': f'unknown skill: {args.get("name")}'}
    return {'content': record.content}

  return SpecTool(
      {
          'name': 'load_skill',
          'description': 'Loads a listed skill: its instructions and script.',
          'parameters': {
              'type': 'object',
              'properties': {'name': {'type': 'string'}},
              'required': ['name'],
          },
      },
      load_skill,
  )


def _hit_step_limit(error: BaseException | None) -> bool:
  seen = set()
  while error is not None and id(error) not in seen:
    seen.add(id(error))
    if type(error).__name__ == 'LlmCallsLimitExceededError':
      return True
    error = error.__cause__ or error.__context__
  return False


class TaskAgent:
  """Runs one task at a time in a fixed mode and keeps short-term memory."""

  def __init__(
      self,
      mode: str,
      store: preferences.PreferenceStore,
      confirmer: confirmation.Confirmer,
      tools: general_tools.GeneralTools | None = None,
      skill_library: skills.SkillLibrary | None = None,
      computer_factory: Callable[[], base_computer.BaseComputer] | None = None,
      on_progress: worker_common.ProgressFn = lambda caption: None,
      log_path: pathlib.Path | None = None,
      model: BaseLlm | None = None,
      clipboard: Callable[[], clipboard_lib.Snapshot | None] = (
          clipboard_lib.read),
  ):
    if mode not in (MODE_AUTO, MODE_SCREEN, MODE_SCRIPTS):
      raise ValueError(f'Unknown mode {mode!r}')
    if mode != MODE_SCREEN and (tools is None or skill_library is None):
      raise ValueError(f'{mode} mode needs tools and a skill library')
    if mode != MODE_SCRIPTS and computer_factory is None:
      raise ValueError(f'{mode} mode needs a computer')
    self.mode = mode
    self.engine = 'native-' + mode
    self._store = store
    self._confirmer = confirmer
    self._tools = tools
    self._skills = skill_library
    self._computer_factory = computer_factory
    self._computer: base_computer.BaseComputer | None = None
    self._on_progress = on_progress
    self._log = worker_common.ActionLog(log_path)
    # For tests: a BaseLlm used instead of the preferred Gemini model.
    self._model = model
    self._sessions = InMemorySessionService()
    self._session_id: str | None = None
    self._lock = asyncio.Lock()
    self._steps = 0
    self._tool_calls = 0
    self._model_calls = 0
    self._model_started = 0.0
    self._screen_allowed = False
    self._request = ''
    # Actions of the current model reply: finish waits until all of them are
    # done, and is refused if one failed (it never reports a failure as done).
    self._expected_actions = 0
    self._done_actions = 0
    self._actions_done = asyncio.Event()
    self._actions_done.set()
    self._reply_failed = False
    # Hash of the latest screenshot, to tell the model when an action did
    # not change anything (so it tries something else instead of repeating).
    self._last_screen: str | None = None
    self._action_counts: dict[str, int] = {}
    self._script_runs = 0
    self._script_failures = 0
    self._unchanged_streak = 0
    self._refused_streak = 0
    self._gave_up: str | None = None
    self._auto_answer: str | None = None
    # Set when the session history must not be reused (see _screen_gate).
    self._drop_session = False
    # Reads (change count, text); the worker is told what each copy put on
    # the clipboard, so a partial selection is noticed instead of reported
    # as done.
    self._read_clipboard = clipboard
    self._clipboard_seen: clipboard_lib.Snapshot | None = None

  def reset(self) -> None:
    """Forgets earlier tasks (e.g. at the start of a new voice session)."""
    self._session_id = None

  def model_name(self) -> str:
    prefs = self._store.get()
    # One task model for every worker mode (the menu's "Task model").
    return prefs.screen_model

  def build_agent(self, model: str) -> Agent:
    """The agent for this mode with the current preferences and skills."""
    records = self._skills.all() if self._skills else []
    tools: list[Any] = []
    if self.mode != MODE_SCREEN:
      functions = self._tools.functions()
      tools += [
          SpecTool(spec, functions[spec['name']])
          for spec in self._tools.specs()
          if spec['name'] != 'use_screen'  # The agent has the screen itself.
          or self.mode == MODE_SCRIPTS
      ]
      if records:
        tools.append(_load_skill_tool(records))
    if self.mode != MODE_SCRIPTS:
      if self._computer is None:
        self._computer = self._computer_factory()
      tools.append(ComputerUseToolset(
          computer=self._computer,
          # Every action already returns the latest screen and the task
          # starts with one, so a separate "look" action only costs a call.
          excluded_predefined_functions=['take_screenshot'],
      ))
    tools.append(FinishTool())
    return Agent(
        model=self._model or worker_common.retrying_model(model),
        generate_content_config=worker_common.generate_config(
            self._store.get().thinking, model
        ),
        name='task_agent',
        description='Carries out tasks on the computer.',
        instruction=instruction_for(self.mode, records),
        tools=tools,
        before_tool_callback=self._before_tool,
        after_tool_callback=self._after_tool,
        on_tool_error_callback=self._on_tool_error,
        before_model_callback=self._before_model,
        after_model_callback=self._after_model,
    )

  async def do_task(self, request: str) -> dict[str, Any]:
    """Carries out one task; returns {status, answer, error?, reason?}.

    If the model rejects the thinking setting (it fails on the first call,
    before any action), the next setting is used and the task is retried.
    """
    for _ in range(3):
      model = self.model_name()
      settings = worker_common.thinking_settings(
          self._store.get().thinking, model)
      result = await self._do_task_once(request)
      if result.get('thinking_rejected') and self._steps == 0:
        worker_common.reject_thinking(model, settings)
        continue
      result.pop('thinking_rejected', None)
      return result
    result.pop('thinking_rejected', None)
    return result

  async def _do_task_once(self, request: str) -> dict[str, Any]:
    async with self._lock:
      model = self.model_name()
      self._request = request
      self._action_counts = {}
      self._script_runs = 0
      self._script_failures = 0
      self._unchanged_streak = 0
      self._refused_streak = 0
      self._gave_up = None
      self._auto_answer = None
      self._drop_session = False
      clipboard_at_start = self._clipboard()
      self._clipboard_seen = clipboard_at_start
      self._steps = 0
      self._tool_calls = 0
      self._model_calls = 0
      self._screen_allowed = (
          self._store.get().approval_mode == preferences.APPROVAL_TURBO
      )
      if self._session_id is None:
        session = await self._sessions.create_session(
            app_name=_APP_NAME, user_id=_USER_ID
        )
        self._session_id = session.id
      runner = Runner(
          app_name=_APP_NAME,
          agent=self.build_agent(model),
          session_service=self._sessions,
      )
      started = time.monotonic()
      result: dict[str, Any] = {
          'status': 'completed',
          'engine': self.engine,
          'model': model,
          'thinking': self._store.get().thinking,
      }
      self._on_progress(f'Starting ({model})')
      parts = [types.Part(text=worker_common.task_message(request))]
      if self._computer is not None:
        # Attach the current screen so the model does not spend its first
        # call asking for a screenshot.
        try:
          state = await self._computer.current_state()
          if state.screenshot:
            self._last_screen = _screen_signature(state.screenshot)
            parts += [
                types.Part(text='Current screen:'),
                types.Part.from_bytes(
                    data=state.screenshot, mime_type='image/png'
                ),
            ]
        except Exception:  # pylint: disable=broad-exception-caught
          logging.warning('Could not capture the first screenshot',
                          exc_info=True)
      events = runner.run_async(
          user_id=_USER_ID,
          session_id=self._session_id,
          new_message=types.Content(role='user', parts=parts),
          run_config=RunConfig(max_llm_calls=MAX_STEPS),
      )

      async def consume() -> str:
        final = ''
        async for event in events:
          if event.error_message:
            result['error'] = event.error_message
          for response in event.get_function_responses():
            if response.name == 'finish' and response.response:
              final = str(response.response.get('answer', '')) or final
          if (
              event.is_final_response()
              and event.content
              and event.content.parts
          ):
            text = ''.join(
                part.text or ''
                for part in event.content.parts
                if not part.thought
            )
            if text.strip():
              final = text.strip()
        return final

      answer = ''
      try:
        answer = await asyncio.wait_for(consume(), timeout=TASK_TIMEOUT_S)
      except asyncio.TimeoutError:
        logging.warning(
            'Task timed out after %.0f s (%d model calls, %d actions)',
            TASK_TIMEOUT_S, self._model_calls, self._steps)
        result['status'] = 'stopped'
        result['reason'] = (
            f'Stopped after {TASK_TIMEOUT_S:.0f} s: {self._model_calls} model'
            f' calls, {self._steps} actions. The model may be slow or stuck;'
            ' try again or pick another model.'
        )
      except Exception as e:  # pylint: disable=broad-exception-caught
        if _hit_step_limit(e):
          logging.warning('Task hit the step limit')
          result['status'] = 'stopped'
          result['reason'] = 'Step limit reached before the task finished.'
        elif worker_common.is_thinking_rejection(e):
          logging.warning('Model rejected the thinking setting: %s', e)
          result['status'] = 'failed'
          result['error'] = str(e)
          result['thinking_rejected'] = True
        else:
          logging.exception('Task failed')
          result['status'] = 'failed'
          result['error'] = f'{type(e).__name__}: {e}'
          if 'INVALID_ARGUMENT' in str(e):
            # A request the API rejects would be rejected again with the
            # same history: start the next task in a fresh session.
            self._drop_session = True
      if self._drop_session:
        logging.info('Starting a fresh worker session for the next task')
        self._session_id = None
      if self._gave_up and result['status'] == 'completed':
        result['status'] = 'stopped'
        result['reason'] = self._gave_up
      result['answer'] = answer
      clipboard_at_end = self._clipboard()
      if clipboard_at_end and (
          clipboard_at_start is None
          or clipboard_at_end[1] != clipboard_at_start[1]):
        # The real copied text, so the voice model never guesses it.
        result['copied_text'] = clipboard_at_end[1][:COPIED_TEXT_CHARS]
      if 'error' in result and not answer and result['status'] == 'completed':
        result['status'] = 'failed'
        if worker_common.is_thinking_rejection(result['error']):
          result['thinking_rejected'] = True
      logging.info(
          'Task finished (%s, %s) in %.1f s: %d model calls, %d actions',
          result['status'], self.mode, time.monotonic() - started,
          self._model_calls, self._steps)
      return result

  def _clipboard(self) -> clipboard_lib.Snapshot | None:
    try:
      return self._read_clipboard()
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Clipboard read failed', exc_info=True)
      return None

  def _clipboard_note(self) -> str | None:
    """Says what the clipboard holds now if something was copied."""
    current = self._clipboard()
    if current is None or (
        self._clipboard_seen is not None
        and current[1] == self._clipboard_seen[1]):
      # Same text: nothing new was copied. Typing pastes through the
      # clipboard and puts the old text back, which bumps the count only.
      self._clipboard_seen = current or self._clipboard_seen
      return None
    self._clipboard_seen = current
    text = current[1]
    if copy_only_target(self._request) == _normalized(text) and text.strip():
      logging.info('Clipboard holds the requested text: task done')
      self._auto_answer = f'Copied "{text.strip()}" to the clipboard.'
    shown = text[:CLIPBOARD_NOTE_CHARS]
    more = '…' if len(text) > len(shown) else ''
    logging.info('Clipboard changed (%d chars)', len(text))
    return (f'The clipboard now holds {len(text)} characters: «{shown}{more}».'
            ' If that is not exactly what was asked, fix the selection'
            ' (e.g. triple-click the message, or select and use the'
            ' keyboard) before you finish.')

  # ---- Callbacks -----------------------------------------------------------

  async def _before_tool(
      self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
  ) -> dict[str, Any] | None:
    """Approval gate. A returned dict skips the tool and is its result."""
    if tool.name == 'finish':
      try:
        await asyncio.wait_for(self._actions_done.wait(), timeout=120)
      except asyncio.TimeoutError:
        logging.warning('finish waited 120 s for the other actions')
      if self._reply_failed:
        return {
            'error': 'An action in this reply failed (see its result), so'
                     ' the task is not finished. Fix it, then finish.'
        }
      self._on_progress('Done')
      return None
    self._tool_calls += 1
    if self._tool_calls > worker_common.MAX_TOOL_CALLS * 2:
      return {'ok': False, 'error': 'tool call limit reached'}
    if isinstance(tool, ComputerUseTool):
      blocked = await self._screen_gate(tool.name, args, tool_context)
    else:
      blocked = await self._confirm_flagged_step(tool.name, args)
      if blocked is None:
        blocked = await self._script_gate(tool.name, args)
        safety = args.get('safety_decision')
        if blocked is not None and isinstance(safety, Mapping) and (
            safety.get('decision') == 'require_confirmation'):
          # Approved but refused for another reason: still acknowledge it.
          blocked = {**blocked, 'safety_acknowledgement': 'true'}
    if blocked is not None:
      if str(blocked.get('error', '')).startswith(('Refused', 'Skipped')):
        self._refused_streak += 1
        if self._refused_streak >= MAX_REFUSALS_IN_A_ROW:
          self._gave_up = (
              f'Gave up: {self._refused_streak} actions in a row were'
              ' refused because they repeated something that did not work.'
              f' Last refusal: {blocked["error"]}')
          logging.warning('%s', self._gave_up)
      # ADK still runs after_tool_callback with this result, which counts it
      # (as failed: it has an error) for finish.
      return blocked
    self._refused_streak = 0
    self._steps += 1
    caption = (
        action_caption(tool.name, args)
        if isinstance(tool, ComputerUseTool)
        else worker_common.caption(tool.name, args)
    )
    logging.info(
        'Step %d: %s %s', self._steps, tool.name,
        {key: value for key, value in args.items()
         if isinstance(tool, ComputerUseTool) and key != 'safety_decision'
         or key in ('x', 'y', 'keys', 'key', 'text', 'url', 'app_name',
                    'summary', 'effect', 'path')})
    self._on_progress(f'Step {self._steps}: {caption}')
    self._log.write({
        'engine': self.engine, 'step': self._steps, 'tool': tool.name,
        'effect': args.get('effect'), 'summary': args.get('summary'),
    })
    return None

  def _action_done(self, failed: bool) -> None:
    if failed:
      self._reply_failed = True
    self._done_actions += 1
    if self._done_actions >= self._expected_actions:
      self._actions_done.set()

  async def _confirm_flagged_step(
      self, name: str, args: Mapping[str, Any]
  ) -> dict[str, Any] | None:
    """Asks the user about a non-screen step the model flagged as risky.

    Same rule as screen steps: the API requires the user's approval, and a
    declined step ends the task (it cannot be acknowledged).
    """
    safety = args.get('safety_decision')
    if not (isinstance(safety, Mapping)
            and safety.get('decision') == 'require_confirmation'):
      return None
    explanation = str(safety.get('explanation') or 'This step may be risky.')
    summary = str(args.get('summary') or name)
    logging.info('The model flagged a risky %s step: %s', name, explanation)
    approved = await self._confirmer.request(
        'Approve: risky step', f'{summary}\n\n{explanation}')
    self._log.write({'engine': self.engine, 'tool': name,
                     'safety': explanation, 'approved': approved})
    if approved:
      return None
    self._gave_up = f'Stopped: the user declined this step ({summary}).'
    self._drop_session = True
    return {'ok': False,
            'error': 'The user rejected this step. Stop and report.'}

  async def _script_gate(
      self, name: str, args: Mapping[str, Any]
  ) -> dict[str, Any] | None:
    if name == 'load_skill':
      return None
    loop_error = self._loop_guard(name, args)
    if loop_error is not None:
      logging.info('Refused %s: %s', name, loop_error)
      self._log.write({'engine': self.engine, 'tool': name,
                       'refused': loop_error})
      return {'ok': False, 'error': loop_error}
    assessment = risk.assess(name, args, self._store.get().approval_mode)
    if assessment.decision == risk.Decision.DENY:
      logging.warning('Blocked %s: %s', name, assessment.reason)
      self._log.write({'engine': self.engine, 'tool': name, 'blocked': True,
                       'error': assessment.reason})
      return {'ok': False, 'error': assessment.reason}
    if assessment.decision == risk.Decision.ASK:
      approved = await worker_common.ask_user(
          self._confirmer, name, args, assessment.reason
      )
      if not approved:
        self._log.write({'engine': self.engine, 'tool': name, 'denied': True})
        return {
            'ok': False,
            'error': 'The user denied this action. Do not try another way.',
        }
    return None

  def _loop_guard(self, name: str, args: Mapping[str, Any]) -> str | None:
    """Refuses verification-only reads, repeats and endless retries."""
    summary = str(args.get('summary', ''))
    effect, _ = risk.classify(name, args)
    if effect == risk.Effect.READ and _VERIFY_WORDS.search(summary):
      return ('Skipped: no need to verify. If the previous action had no'
              ' error, call finish now with your answer.')
    key = name + ':' + json.dumps(
        {k: v for k, v in args.items() if k not in ('summary', 'effect')},
        sort_keys=True, default=str)
    self._action_counts[key] = self._action_counts.get(key, 0) + 1
    if self._action_counts[key] > MAX_SAME_ACTION:
      return ('Refused: this exact action already ran'
              f' {MAX_SAME_ACTION} times. Do not repeat it; try a different'
              ' way or call finish and say what did not work.')
    if name in _SCRIPT_TOOLS:
      if self._script_failures >= MAX_SCRIPT_FAILURES:
        return (f'Refused: {self._script_failures} scripts failed for this'
                ' task. Use what earlier results showed, or the mouse and'
                ' keyboard, or call finish and say what did not work.')
      self._script_runs += 1
      if self._script_runs > MAX_SCRIPT_RUNS:
        return (f'Refused: {MAX_SCRIPT_RUNS} scripts already ran for this'
                ' task. Stop now: call finish and say what worked and what'
                ' did not.')
    return None

  async def _screen_gate(
      self, name: str, args: Mapping[str, Any], tool_context: ToolContext
  ) -> dict[str, Any] | None:
    if (name in POINTER_ACTIONS
        and self._unchanged_streak >= MAX_UNCHANGED_STREAK):
      logging.info('Refused %s: %d pointer actions changed nothing',
                   name, self._unchanged_streak)
      return {'error': (
          f'Refused: the last {self._unchanged_streak} clicks changed'
          ' nothing on screen. Stop clicking: use a keyboard shortcut, or'
          ' call finish and say what did not work.')}
    spot = {
        k: (round(v / SAME_SPOT_GRID) if isinstance(v, (int, float))
            and k in ('x', 'y', 'start_x', 'start_y', 'end_x', 'end_y',
                      'destination_x', 'destination_y') else v)
        for k, v in args.items() if k != 'safety_decision'
    }
    key = 'screen:' + name + ':' + json.dumps(spot, sort_keys=True,
                                              default=str)
    self._action_counts[key] = self._action_counts.get(key, 0) + 1
    if self._action_counts[key] > MAX_SAME_ACTION:
      logging.info('Refused repeated %s %s', name, args)
      return {'error': (
          f'Refused: this exact action already ran {MAX_SAME_ACTION} times.'
          ' Do not repeat it; try a keyboard shortcut (e.g. Return), a'
          ' different spot, or call finish and say what did not work.')}
    safety = args.get('safety_decision')
    if isinstance(safety, Mapping) and (
        safety.get('decision') == 'require_confirmation'
    ):
      explanation = str(safety.get('explanation') or 'This step may be risky.')
      logging.info(
          'The model flagged a risky step (asks even in Turbo, as the'
          ' computer-use API requires): %s', explanation)
      approved = await self._confirmer.request(
          'Approve: risky step',
          f'[screen] {explanation}\n\nAction: {action_caption(name, args)}',
      )
      self._log.write({'engine': self.engine, 'tool': name,
                       'safety': explanation, 'approved': approved})
      if not approved:
        # The API requires every flagged step's response to acknowledge the
        # user's approval, so a declined step must end the task here: no
        # further model call, and a fresh session for the next task (this
        # unacknowledged step must not be sent back in the history).
        self._gave_up = (
            'Stopped: the user declined this step'
            f' ({action_caption(name, args)}). It was not done.')
        self._drop_session = True
        return {'error': 'The user rejected this step. Stop and report.'}
      # ComputerUseTool then runs the step and acknowledges it to the model.
      tool_context.tool_confirmation = ToolConfirmation(confirmed=True)
      self._screen_allowed = True
      return None
    if not self._screen_allowed and name not in (
        'take_screenshot', 'current_state', 'wait'
    ):
      approved = await self._confirmer.request(
          'Use your mouse and keyboard?',
          f'[screen] To: {self._request}\n\nThe assistant wants to click and'
          ' type for this task. Move the mouse into a screen corner to stop'
          ' it at any time.',
      )
      if not approved:
        self._log.write({'engine': self.engine, 'screen_denied': True})
        return {'error': 'The user did not allow mouse and keyboard for this'
                         ' task. Use scripts or stop and report.'}
      self._screen_allowed = True
    return None

  async def _after_tool(
      self,
      tool: BaseTool,
      args: dict[str, Any],
      tool_context: ToolContext,
      tool_response: Any,
  ) -> None:
    del args, tool_context  # Unused.
    if tool.name == 'finish':
      return None
    failed = isinstance(tool_response, Mapping) and (
        bool(tool_response.get('error')) or tool_response.get('ok') is False
    )
    self._action_done(failed)
    if (failed and tool.name in _SCRIPT_TOOLS
        and not str(tool_response.get('error', '')).startswith(
            ('Refused', 'Skipped'))):
      self._script_failures += 1
    logging.info('Result of %s: %s', tool.name, _result_preview(tool_response))
    if isinstance(tool_response, Mapping):
      self._log.write({
          'engine': self.engine, 'tool': tool.name,
          'ok': tool_response.get('ok'), 'error': tool_response.get('error'),
      })
    return None

  async def _on_tool_error(
      self, tool: BaseTool, args: dict[str, Any], tool_context: ToolContext,
      error: Exception,
  ) -> None:
    del args, tool_context  # Unused.
    if tool.name != 'finish':
      self._action_done(failed=True)
    logging.warning('Tool %s raised %r', tool.name, error)
    return None

  async def _before_model(self, callback_context, llm_request) -> None:
    del callback_context  # Unused.
    self._model_calls += 1
    self._model_started = time.monotonic()
    self._reply_failed = False
    if self._gave_up:
      # Ends the task without another model call (text = final answer).
      return LlmResponse(content=types.Content(
          role='model', parts=[types.Part(text=(
              self._gave_up + ' Tell the user what did not work.'))]))
    note = self._clipboard_note()
    if self._auto_answer:
      # A copy-only task whose text is now on the clipboard: done, no need
      # to ask the model (it tends to keep selecting and copying).
      return LlmResponse(content=types.Content(
          role='model', parts=[types.Part(text=self._auto_answer)]))
    contents, old_messages = trim_old_tasks(list(llm_request.contents))
    contents = shrink_old_outputs(contents)
    if contents and contents[-1].role == 'user':
      if note:
        contents[-1] = contents[-1].model_copy(update={
            'parts': list(contents[-1].parts or []) + [types.Part(text=note)]
        })
      contents[-1], self._last_screen, outcomes = mark_unchanged_screens(
          contents[-1], self._last_screen)
      for name, unchanged in outcomes:
        if unchanged:
          self._unchanged_streak += 1
          logging.info('Screen did not change after %s (%d in a row)',
                       name, self._unchanged_streak)
        else:
          self._unchanged_streak = 0
    llm_request.contents, dropped = prune_screenshots(contents)
    if old_messages:
      logging.debug('Dropped %d messages of older tasks', old_messages)
    if dropped:
      logging.debug('Dropped %d old screenshots from the request', dropped)
    self._on_progress(
        'Thinking' if self._steps == 0
        else f'Step {self._steps}: deciding next'
    )
    return None

  async def _after_model(self, callback_context, llm_response) -> None:
    del callback_context  # Unused.
    elapsed = time.monotonic() - self._model_started
    calls = llm_response.get_function_calls() if llm_response else []
    error = llm_response.error_message if llm_response else None
    actions = [call for call in calls if call.name != 'finish']
    self._expected_actions = len(actions)
    self._done_actions = 0
    if actions:
      self._actions_done.clear()
    else:
      self._actions_done.set()
    usage = getattr(llm_response, 'usage_metadata', None) if llm_response else None
    tokens = ''
    if usage is not None:
      tokens = (
          f' [prompt {usage.prompt_token_count or 0} (cached'
          f' {usage.cached_content_token_count or 0}), thinking'
          f' {usage.thoughts_token_count or 0}, output'
          f' {usage.candidates_token_count or 0} tokens]'
      )
    logging.info(
        'Model call %d took %.1f s%s -> %s', self._model_calls, elapsed,
        tokens,
        [call.name for call in calls] or (f'error: {error}' if error else
                                          'answer'))
    self._log.write({'engine': self.engine, 'model_call': self._model_calls,
                     'seconds': round(elapsed, 1),
                     'actions': [call.name for call in calls],
                     'error': error})
    return None
