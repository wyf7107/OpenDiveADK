"""User preferences changed from the bot's menu, saved across restarts.

Stored in ~/.opendiveadk/settings.json. The risk gate and the worker
read them on every call, so changes apply immediately. Tools are never allowed
to touch this folder (see risk.py), so the model cannot switch on Turbo mode.
"""

from collections.abc import Callable
import dataclasses
import json
import logging
import os
import pathlib
import threading

APP_DIR = pathlib.Path(
    os.environ.get('OPENDIVEADK_HOME', '~/.opendiveadk')
).expanduser()

APPROVAL_ASK = 'ask'  # Read-only runs; anything that changes something asks.
APPROVAL_TURBO = 'turbo'  # Everything not blocked runs without asking.
APPROVAL_MODES = (APPROVAL_ASK, APPROVAL_TURBO)

ENGINE_HARNESS = 'harness'  # Retired engine; kept so old settings load.
ENGINE_NATIVE = 'native'  # Plain ADK; works with `pip install google-adk`.
WORKER_ENGINES = (ENGINE_HARNESS, ENGINE_NATIVE)

ACTION_AUTO = 'auto'  # Per step: scripts for app-level, screen for in-app.
ACTION_SCREEN = 'screen'  # Mouse and keyboard only: works in any app.
ACTION_SCRIPTS = 'scripts'  # Scripts, menus and UI controls only.
ACTION_MODES = (ACTION_AUTO, ACTION_SCREEN, ACTION_SCRIPTS)
DEFAULT_SCREEN_MODEL = 'gemini-flash-latest'
DEFAULT_INPUT_DEVICE = 'default'
DEFAULT_OUTPUT_DEVICE = 'default'
DEFAULT_VOICE_NAME = 'Puck'
VOICE_NAMES = (
    'Puck', 'Aoede', 'Charon', 'Fenrir', 'Kore', 'Leda', 'Orus', 'Zephyr',
)

THINKING_FAST = 'fast'  # Minimal thinking: quickest steps (default).
THINKING_BALANCED = 'balanced'  # Low thinking.
THINKING_DEEP = 'deep'  # High thinking: slower, for hard tasks.
THINKING_DEFAULT = 'default'  # Whatever the model does by default.
THINKING_LEVELS = (
    THINKING_FAST, THINKING_BALANCED, THINKING_DEEP, THINKING_DEFAULT
)

# Settings the app no longer offers in its menu; it always uses these.
FIXED = {
    'approval_mode': APPROVAL_TURBO,
    'action_mode': ACTION_AUTO,
    'worker_engine': ENGINE_NATIVE,
    'thinking': THINKING_FAST,
}


@dataclasses.dataclass(frozen=True)
class Preferences:
  """Menu-controlled settings.

  Attributes:
    approval_mode: APPROVAL_ASK or APPROVAL_TURBO.
    voice_model: Gemini Live model for the conversation.
    worker_model: Model the worker uses to plan and act.
    worker_engine: ENGINE_HARNESS or ENGINE_NATIVE (scripts mode).
    action_mode: ACTION_AUTO, ACTION_SCREEN or ACTION_SCRIPTS.
    screen_model: Model for auto and screen modes (needs computer use).
    thinking: One of THINKING_LEVELS, for the worker models.
    input_device: Microphone name, or DEFAULT_INPUT_DEVICE for system default.
    output_device: Speaker name, or DEFAULT_OUTPUT_DEVICE for system default.
    voice_name: Prebuilt Gemini Live voice name (e.g. 'Puck', 'Aoede').
    locator_model: Fast vision model that pinpoints click targets; picked
      automatically (the newest Flash-Lite this key can use). Empty means
      use screen_model.
  """

  approval_mode: str
  voice_model: str
  worker_model: str
  worker_engine: str = ENGINE_NATIVE
  action_mode: str = ACTION_AUTO
  screen_model: str = DEFAULT_SCREEN_MODEL
  thinking: str = THINKING_FAST
  input_device: str = DEFAULT_INPUT_DEVICE
  output_device: str = DEFAULT_OUTPUT_DEVICE
  voice_name: str = DEFAULT_VOICE_NAME
  locator_model: str = ''


class PreferenceStore:
  """Thread-safe preferences with change listeners and JSON persistence."""

  def __init__(self, defaults: Preferences, path: pathlib.Path | None = None):
    self._path = path or APP_DIR / 'settings.json'
    self._lock = threading.Lock()
    self._listeners: list[Callable[[Preferences, str], None]] = []
    self._prefs = self._load(defaults)

  def get(self) -> Preferences:
    with self._lock:
      return self._prefs

  def set(self, key: str, value: str) -> Preferences:
    """Changes one preference, saves, and notifies listeners."""
    if key not in {field.name for field in dataclasses.fields(Preferences)}:
      raise ValueError(f'Unknown preference {key!r}')
    if key == 'approval_mode' and value not in APPROVAL_MODES:
      raise ValueError(f'Unknown approval mode {value!r}')
    if key == 'worker_engine' and value not in WORKER_ENGINES:
      raise ValueError(f'Unknown worker engine {value!r}')
    if key == 'action_mode' and value not in ACTION_MODES:
      raise ValueError(f'Unknown action mode {value!r}')
    if key == 'thinking' and value not in THINKING_LEVELS:
      raise ValueError(f'Unknown thinking level {value!r}')
    if not isinstance(value, str) or not value.strip():
      raise ValueError(f'Empty value for {key!r}')
    with self._lock:
      if getattr(self._prefs, key) == value:
        return self._prefs
      self._prefs = dataclasses.replace(self._prefs, **{key: value})
      prefs = self._prefs
      self._save(prefs)
      listeners = list(self._listeners)
    logging.info('Preference %s set to %s', key, value)
    for listener in listeners:
      listener(prefs, key)
    return prefs

  def subscribe(self, listener: Callable[[Preferences, str], None]) -> None:
    with self._lock:
      self._listeners.append(listener)

  def _load(self, defaults: Preferences) -> Preferences:
    try:
      stored = json.loads(self._path.read_text(encoding='utf-8'))
    except FileNotFoundError:
      return defaults
    except (OSError, ValueError):
      logging.warning('Ignoring unreadable %s', self._path, exc_info=True)
      return defaults
    values = dataclasses.asdict(defaults)
    for key in values:
      value = stored.get(key)
      if isinstance(value, str) and value.strip():
        values[key] = value
    if values['approval_mode'] not in APPROVAL_MODES:
      values['approval_mode'] = defaults.approval_mode
    if values['worker_engine'] not in WORKER_ENGINES:
      values['worker_engine'] = defaults.worker_engine
    if values['action_mode'] not in ACTION_MODES:
      values['action_mode'] = defaults.action_mode
    if values['thinking'] not in THINKING_LEVELS:
      values['thinking'] = defaults.thinking
    return Preferences(**values)

  def _save(self, prefs: Preferences) -> None:
    try:
      self._path.parent.mkdir(parents=True, exist_ok=True)
      temp_path = self._path.with_suffix('.tmp')
      temp_path.write_text(
          json.dumps(dataclasses.asdict(prefs), indent=2), encoding='utf-8'
      )
      temp_path.replace(self._path)
    except OSError:
      logging.warning('Could not save %s', self._path, exc_info=True)
