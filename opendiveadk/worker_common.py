"""Pieces both worker engines share: instruction, approvals, captions, log.

The native ADK worker (task_agent.py) and the live actions (live_acts.py)
use the same general tools, risk rules, approval card and skills.
"""

from collections.abc import Callable, Mapping
import datetime
import json
import logging
import pathlib
import textwrap
from typing import Any

from opendiveadk import confirmation
from opendiveadk import preferences
from opendiveadk import risk

MAX_TURNS = 30
MAX_TOOL_CALLS = 60
_PREVIEW_CHARS = 700

WORKER_INSTRUCTION = textwrap.dedent("""\
    You carry out tasks on the user's %COMPUTER% (%OS%) and report back in one or two
    short spoken sentences (no markdown, no lists).

    Method:
    1. If a listed skill matches the task, load_skill it and follow it.
    2. Otherwise pick the most reliable way, in this order:
       a. run_script (%SCRIPT%) for scriptable apps, settings and files.
          %SCRIPT_TIPS%
       b. list_menu_items then click_menu_item: almost every app action is
          in its menu bar.
       c. read_ui then press_ui or set_ui_value for buttons and fields.
       d. press_shortcut with the app's standard shortcut.
       e. run_shell for files and system information.
       f. use_screen only if everything above failed.
    3. Work fast: do not read results back just to confirm them. If an
       action returns an error, try the next way.
    4. When a new script worked, save_skill it with clear instructions so
       the same kind of task works first time next time.

    Rules:
    - Label every action honestly with effect read, change or destructive,
      and give a short summary the user will see on the approval card.
    - Pass user-provided text to scripts in args (argv), never pasted into
      the script source.
    - If a tool fails, read its error and hint. If the hint says %OS% needs
      a permission, stop and tell the user exactly which setting to turn on;
      do not keep trying other ways.
    - If the user denies an action or it is blocked, do not try another way
      to do the same thing. Stop and say what was not done.
    - If you need information only the user has (which of two events, the
      exact recipient), stop and ask in your final answer.
    - Do the kind of action asked, never a substitute: switching to or
      finding something that exists never means opening or creating a new
      one. If you cannot find it, say the closest matches you saw.
    - Names in the task come from speech recognition and may be split,
      misspelled or differently cased: match loosely and take the closest
      match. When an exact lookup finds nothing, list what exists once and
      pick the closest yourself.
    """)

_CAPTIONS = {
    'load_skill': 'Remembering how to do this',
    'app_dictionary': 'Reading what {app_name} can do',
    'list_menu_items': 'Looking at {app_name} menus',
    'read_ui': 'Looking at {app_name}',
    'open_app': 'Opening {app_name}',
    'open_url': 'Opening a web page',
    'save_skill': 'Saving what worked',
}


def task_message(request: str) -> str:
  """The user message for a task, with the local time for relative dates."""
  now = datetime.datetime.now().astimezone()
  return (
      f'Now: {now.isoformat(timespec="minutes")} ({now.strftime("%A")}).'
      f'\nTask: {request}'
  )


def caption(name: str, args: Mapping[str, Any]) -> str:
  """What the bot shows while a worker tool runs."""
  summary = args.get('summary')
  if isinstance(summary, str) and summary.strip():
    return summary.strip()
  try:
    return _CAPTIONS.get(name, 'Working on it').format(**args)
  except (KeyError, IndexError, ValueError):
    return 'Working on it'


def approval_card(name: str, args: Mapping[str, Any], reason: str) -> str:
  """The detail text of the Allow card: summary, then what will run."""
  detail = reason
  body = args.get('script') or args.get('command') or args.get('task')
  if not body and args.get('path'):
    body = ' > '.join(str(part) for part in args['path'])
  if body:
    body = str(body)
    if len(body) > _PREVIEW_CHARS:
      body = body[:_PREVIEW_CHARS] + ' …'
    detail += f'\n\n{body}'
  if args.get('args'):
    detail += '\n\nWith: ' + ', '.join(str(arg) for arg in args['args'])
  return f'[{name}] {detail}'


async def ask_user(
    confirmer: confirmation.Confirmer,
    name: str,
    args: Mapping[str, Any],
    reason: str,
) -> bool:
  """Shows the Allow card for one call and returns the user's answer."""
  effect, _ = risk.classify(name, args)
  title = (
      'Approve: cannot be undone'
      if effect >= risk.Effect.DESTRUCTIVE
      else 'Approve change'
  )
  return await confirmer.request(title, approval_card(name, args, reason))


class ActionLog:
  """Appends one JSON line per worker action to actions.log."""

  def __init__(self, path: pathlib.Path | None = None):
    self._path = path or preferences.APP_DIR / 'actions.log'

  def write(self, record: Mapping[str, Any]) -> None:
    line = {
        'time': datetime.datetime.now().isoformat(timespec='seconds'),
        **{key: value for key, value in record.items() if value is not None},
    }
    try:
      self._path.parent.mkdir(parents=True, exist_ok=True)
      with self._path.open('a', encoding='utf-8') as log_file:
        log_file.write(json.dumps(line, default=str) + '\n')
    except OSError:
      logging.debug('Could not write the action log', exc_info=True)


ProgressFn = Callable[[str], None]


def retrying_model(name: str):
  """A Gemini model that retries busy/overloaded errors with backoff."""
  from google.adk.models.google_llm import Gemini  # pylint: disable=g-import-not-at-top
  from google.genai import types  # pylint: disable=g-import-not-at-top

  return Gemini(
      model=name,
      retry_options=types.HttpRetryOptions(
          attempts=3,
          initial_delay=2.0,
          max_delay=8.0,
          http_status_codes=[429, 500, 502, 503, 504],
      ),
  )


def _major_version(model: str) -> int:
  """Gemini major version from a model name; 3 for aliases like *-latest."""
  name = model.rsplit('/', 1)[-1]
  if name.startswith('gemini-'):
    head = name.split('-')[1].split('.')[0]
    if head.isdigit():
      return int(head)
  return 3


# Thinking settings to try, cheapest first, per menu choice. None means "send
# no thinking config" (the model's default), which every model accepts.
_LEVEL_LADDER = {
    preferences.THINKING_FAST: (
        {'thinking_level': 'MINIMAL'}, {'thinking_level': 'LOW'}, None
    ),
    preferences.THINKING_BALANCED: ({'thinking_level': 'LOW'}, None),
    preferences.THINKING_DEEP: ({'thinking_level': 'HIGH'}, None),
}
_BUDGET_LADDER = {
    preferences.THINKING_FAST: (
        {'thinking_budget': 0}, {'thinking_budget': 128}, None
    ),
    preferences.THINKING_BALANCED: ({'thinking_budget': 512}, None),
    preferences.THINKING_DEEP: (None,),
}
# Settings models have rejected: model -> rejected settings. Saved, so each
# model costs at most one rejected request per setting, ever.
_rejected: dict[str, list[dict[str, Any]]] | None = None


def _rejections_path() -> pathlib.Path:
  return preferences.APP_DIR / 'thinking_rejections.json'


def _load_rejections() -> dict[str, list[dict[str, Any]]]:
  global _rejected
  if _rejected is None:
    try:
      loaded = json.loads(_rejections_path().read_text(encoding='utf-8'))
      _rejected = {
          str(model): [dict(item) for item in items if isinstance(item, dict)]
          for model, items in loaded.items() if isinstance(items, list)
      }
    except (OSError, ValueError, AttributeError):
      _rejected = {}
  return _rejected


def thinking_settings(thinking: str, model: str) -> dict[str, Any] | None:
  """Thinking config for a worker model as a dict, or None for the default.

  Picks the cheapest setting for the menu choice that this model has not
  rejected. Models differ (e.g. some Flash models have no MINIMAL), so the
  API decides: a rejected setting is recorded with `reject_thinking` and the
  next one is used. Gemini 3+ takes levels; Gemini 2.x takes token budgets.
  """
  if thinking == preferences.THINKING_DEFAULT:
    return None
  ladders = _LEVEL_LADDER if _major_version(model) >= 3 else _BUDGET_LADDER
  rejected = _load_rejections().get(model, [])
  for settings in ladders.get(thinking, (None,)):
    if settings is None or settings not in rejected:
      return settings
  return None


def reject_thinking(model: str, settings: dict[str, Any] | None) -> None:
  """Records that `model` rejected `settings`, so the next one is tried."""
  if settings is None:
    return
  rejected = _load_rejections()
  if settings not in rejected.setdefault(model, []):
    rejected[model].append(settings)
  logging.warning(
      '%s does not support thinking %s; trying the next setting',
      model, settings)
  try:
    path = _rejections_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rejected, indent=2), encoding='utf-8')
  except OSError:
    logging.debug('Could not save thinking rejections', exc_info=True)


def forget_rejections() -> None:
  """Clears remembered rejections (tests; or after a model gains a level)."""
  global _rejected
  _rejected = {}


def is_thinking_rejection(error: BaseException | str | None) -> bool:
  """True if an error (or any error it wraps) is a rejected thinking setting."""
  seen = set()
  while error is not None and id(error) not in seen:
    seen.add(id(error))
    text = str(error).lower()
    if 'thinking' in text and (
        'not supported' in text or 'unsupported' in text
        or 'invalid' in text
    ):
      return True
    if isinstance(error, str):
      return False
    error = error.__cause__ or error.__context__
  return False


def generate_config(thinking: str, model: str):
  """A GenerateContentConfig with the thinking setting and a call time limit.

  A call that hangs (we saw 42 s for a normal 3 s step) is cut off after
  MODEL_CALL_TIMEOUT_S and retried by retrying_model's retry options, which
  retry timeouts.
  """
  settings = thinking_settings(thinking, model)
  from google.genai import types  # pylint: disable=g-import-not-at-top

  return types.GenerateContentConfig(
      thinking_config=(
          types.ThinkingConfig(**settings) if settings is not None else None),
      http_options=types.HttpOptions(timeout=int(MODEL_CALL_TIMEOUT_S * 1000)),
  )


# Normal worker calls take 2-10 s; slower ones are stuck, so retry them.
MODEL_CALL_TIMEOUT_S = 20.0
