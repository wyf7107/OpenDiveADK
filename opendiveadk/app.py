"""Desktop shell: a floating, transparent pywebview window with the ADK bot.

pywebview owns the main thread (required by macOS; also fine on Windows
and Linux). The voice session runs on
an asyncio loop in a background thread. JavaScript calls `Api` methods; Python
pushes UI messages to `window.adkBot.receive(...)`.
"""

import asyncio
import concurrent.futures
import json
import logging
import os
import pathlib
import threading
import time

import webview

from opendiveadk import api_key
from opendiveadk import audio
from opendiveadk import config
from opendiveadk import models
from opendiveadk import platforms
from opendiveadk import preferences
from opendiveadk import session
from opendiveadk import state
from opendiveadk import window_guard

_UI_DIR = pathlib.Path(__file__).resolve().parent / 'ui'
# Just the bot circle; grows to _EXPANDED_SIZE while the settings menu or an
# approval card is open (anchored at the bottom-right corner).
_WINDOW_SIZE = (112, 112)
_EXPANDED_SIZE = (260, 600)
# Below the macOS menu bar (about 25 points tall, more with a notch) and
# clear of window title bars on Windows and Linux.
_TOP_MARGIN = 40
_STOP_GRACE_S = 8.0


class Controller:
  """Owns the background event loop and the current voice session."""

  def __init__(self, settings: config.Settings):
    self._settings = settings
    self._store = preferences.PreferenceStore(
        preferences.Preferences(
            approval_mode=preferences.APPROVAL_TURBO,
            voice_model=settings.live_model,
            worker_model=settings.worker_model,
            screen_model=settings.computer_use_model,
            worker_engine=preferences.ENGINE_NATIVE,
            voice_name=settings.voice_name,
        )
    )
    # Not in the menu any more: always Turbo, scripts plus mouse and
    # keyboard, native ADK and minimal thinking (also over saved settings).
    for key, value in preferences.FIXED.items():
      self._store.set(key, value)
    self._store.subscribe(self._on_preference_changed)
    self._model_choices = models.ModelChoices(voice=(), worker=())
    self._restart_after_stop = False
    self._window: webview.Window | None = None
    self._loop = asyncio.new_event_loop()
    self._thread = threading.Thread(
        target=self._loop.run_forever, name='adk-voice-loop', daemon=True
    )
    self._session: session.VoiceSession | None = None
    self._task: concurrent.futures.Future[None] | None = None
    self._lock = threading.Lock()
    # Set by shutdown (Quit): no more UI messages or window changes.
    self._closing = False

  def attach(self, window: webview.Window) -> None:
    self._window = window
    self._thread.start()
    threading.Thread(
        target=self._load_model_choices, name='adk-models', daemon=True
    ).start()

  # ---- Preferences (menu) --------------------------------------------------

  def preferences_message(self) -> state.UiMessage:
    prefs = self._store.get()
    input_devices = audio.list_input_devices()
    if prefs.input_device not in input_devices:
      input_devices = [*input_devices, prefs.input_device]
    output_devices = audio.list_output_devices()
    if prefs.output_device not in output_devices:
      output_devices = [*output_devices, prefs.output_device]
    return {
        'type': 'preferences',
        'voice_model': prefs.voice_model,
        'screen_model': prefs.screen_model,
        'screen_models': models.with_current(
            self._model_choices.screen, prefs.screen_model
        ),
        'voice_models': models.with_current(
            self._model_choices.voice, prefs.voice_model
        ),
        'voice_name': prefs.voice_name,
        'voice_names': models.with_current(
            preferences.VOICE_NAMES, prefs.voice_name
        ),
        'input_device': prefs.input_device,
        'input_devices': input_devices,
        'output_device': prefs.output_device,
        'output_devices': output_devices,
        'has_api_key': bool(os.environ.get('GOOGLE_API_KEY')),
        'api_key_source': api_key.current_source(),
    }

  def set_api_key(self, key: str) -> dict[str, object]:
    """Saves a key typed into the menu and loads the models it can use."""
    try:
      where = api_key.save(key)
    except ValueError as e:
      return {'ok': False, 'error': str(e)}
    logging.info('API key saved (%s)', where)
    threading.Thread(
        target=self._load_model_choices, name='adk-models', daemon=True
    ).start()
    self.emit(self.preferences_message())
    return {'ok': True, 'stored_in': where}

  def set_preference(self, key: str, value: str) -> None:
    if key in preferences.FIXED:
      self.emit({'type': 'error', 'message': f'{key} is fixed'})
      return
    try:
      self._store.set(key, value)
    except ValueError as e:
      self.emit({'type': 'error', 'message': str(e)})

  def _load_model_choices(self) -> None:
    api_key = os.environ.get('GOOGLE_API_KEY', '')
    if not api_key:
      return
    self._model_choices = models.fetch_model_choices(api_key)
    logging.info(
        'Models: %d voice, %d worker, %d screen',
        len(self._model_choices.voice),
        len(self._model_choices.worker),
        len(self._model_choices.screen),
    )
    # A saved or default model may be retired or not enabled for this key
    # (e.g. gemini-2.5-computer-use-preview). Switch to the best available.
    prefs = self._store.get()
    for key, choices in (
        ('voice_model', self._model_choices.voice),
        ('worker_model', self._model_choices.worker),
        ('screen_model', self._model_choices.screen),
    ):
      current = getattr(prefs, key)
      best = models.best_model(choices)
      if best and current not in choices:
        logging.warning(
            '%s %s is not available to this key; using %s', key, current, best
        )
        self._store.set(key, best)
    # Pinpointing a button needs a fast model, not a deep one: the newest
    # Flash-Lite answers in 1-2 s where a Flash model often takes 6-40 s.
    lite = [name for name in self._model_choices.screen if 'lite' in name]
    fastest = models.best_model(tuple(lite), prefer='flash-lite')
    if fastest and prefs.locator_model != fastest:
      self._store.set('locator_model', fastest)
    self.emit(self.preferences_message())

  def _on_preference_changed(
      self, prefs: preferences.Preferences, key: str
  ) -> None:
    del prefs  # Read again in preferences_message.
    self.emit(self.preferences_message())
    if key in ('voice_model', 'voice_name', 'input_device', 'output_device'):
      # The Live connection, voice, mic and speaker are bound at session
      # start; reconnect.
      with self._lock:
        running = self._task is not None and not self._task.done()
        self._restart_after_stop = running
      if running:
        logging.info('%s changed; reconnecting', key)
        self.stop_session()

  def _window_guard(self) -> window_guard.WindowGuard:
    """Lets screen control hide the bot when a click targets it."""
    window = self._window

    def rect() -> window_guard.Rect | None:
      if window is None:
        return None
      return window_guard.Rect(window.x, window.y, window.width, window.height)

    return window_guard.WindowGuard(
        get_rect=rect,
        hide=lambda: window and window.hide(),
        show=lambda: window and window.show(),
    )

  def emit(self, message: state.UiMessage) -> None:
    """Sends a UI message to the page. Safe to call from any thread."""
    # After Quit the window is going away; running JavaScript in a closing
    # WKWebView can crash the app, so late messages are dropped.
    if self._window is None or self._closing:
      return
    payload = json.dumps(message)
    try:
      self._window.evaluate_js(
          f'window.adkBot && window.adkBot.receive({payload})'
      )
    except Exception:  # pylint: disable=broad-exception-caught
      logging.warning(
          'Could not send %s to the UI', message.get('type'), exc_info=True
      )

  def start_session(self) -> None:
    with self._lock:
      if self._task is not None and not self._task.done():
        logging.info('Session already running')
        return
      if not os.environ.get('GOOGLE_API_KEY'):
        logging.info('No API key yet: asking for one')
        self.emit({'type': 'need_api_key'})
        return
      logging.info('Starting voice session')
      self._session = session.VoiceSession(
          self._settings,
          self._store,
          os.environ['GOOGLE_API_KEY'],
          self.emit,
          guard=self._window_guard(),
      )
      self._task = asyncio.run_coroutine_threadsafe(
          self._session.run(), self._loop
      )
      self._task.add_done_callback(self._on_session_done)

  def _on_session_done(
      self, task: concurrent.futures.Future[None]
  ) -> None:
    if task.cancelled():
      logging.info('Voice session cancelled')
      self.emit({'type': 'state', 'state': 'idle', 'detail': ''})
    elif task.exception() is not None:
      error = task.exception()
      logging.error('Voice session crashed: %r', error)
      self.emit({
          'type': 'state',
          'state': 'error',
          'detail': f'{type(error).__name__}: {error}',
      })
    else:
      logging.info('Voice session ended')
    with self._lock:
      restart, self._restart_after_stop = self._restart_after_stop, False
      if self._session is not None and self._session.restart_requested:
        logging.info('Reconnecting the voice session with new settings')
        restart = True
    if restart:
      self.start_session()

  def stop_session(self) -> None:
    with self._lock:
      voice_session, task = self._session, self._task
    if voice_session is None or task is None or task.done():
      return
    self._loop.call_soon_threadsafe(voice_session.stop)
    # If the connection does not close in time, cancel the run.
    threading.Timer(
        _STOP_GRACE_S,
        lambda: task.done() or self._loop.call_soon_threadsafe(task.cancel),
    ).start()

  def resolve_confirmation(self, prompt_id: str, approved: bool) -> None:
    with self._lock:
      voice_session = self._session
    if voice_session is not None:
      voice_session.confirmer.resolve(prompt_id, approved)

  def shutdown(self) -> None:
    """Stops the session and the loop. Safe to call more than once."""
    with self._lock:
      if self._closing:
        return
      self._closing = True
    logging.info('Shutting down')
    self.stop_session()
    self._loop.call_soon_threadsafe(self._loop.stop)

  def set_expanded(self, expanded: bool) -> None:
    """Grows the window for the menu or an approval card, or shrinks it.

    Keeps the top edge and the horizontal center in place, so the bot stays
    where it was and the menu opens below it.
    """
    window = self._window
    if window is None or self._closing:
      return
    width, height = _EXPANDED_SIZE if expanded else _WINDOW_SIZE
    try:
      center = window.x + window.width // 2
      top = window.y
    except Exception:  # pylint: disable=broad-exception-caught
      center = top = None
    try:
      from webview.window import FixPoint  # pylint: disable=g-import-not-at-top
      window.resize(width, height, fix_point=FixPoint.NORTH | FixPoint.WEST)
    except ImportError:
      window.resize(width, height)
    if center is not None:
      window.move(center - width // 2, top)


class Api:
  """Methods callable from JavaScript as `window.pywebview.api.<name>()`.

  Attributes are private so pywebview does not expose them to the page.
  """

  def __init__(self, controller: Controller):
    self._controller = controller

  def start_session(self) -> None:
    logging.info('UI: start_session')
    self._controller.start_session()

  def stop_session(self) -> None:
    logging.info('UI: stop_session')
    self._controller.stop_session()

  def confirm(self, prompt_id: str, approved: bool) -> None:
    self._controller.resolve_confirmation(prompt_id, bool(approved))

  def get_preferences(self) -> dict:
    return self._controller.preferences_message()

  def set_preference(self, key: str, value: str) -> None:
    logging.info('UI: set %s', key)
    self._controller.set_preference(str(key), str(value))

  def set_expanded(self, expanded: bool) -> None:
    self._controller.set_expanded(bool(expanded))

  def set_api_key(self, key: str) -> dict:
    # Never log the key itself.
    logging.info('UI: set_api_key')
    return self._controller.set_api_key(str(key))

  def quit(self) -> None:
    self._controller.shutdown()

    # Close the window from another thread a moment later: this call came
    # from the page itself, which must get its answer before the web view
    # is torn down.
    def close() -> None:
      time.sleep(0.2)
      for window in list(webview.windows):
        window.destroy()

    threading.Thread(target=close, name='adk-quit', daemon=True).start()


def _initial_position() -> tuple[int, int] | tuple[None, None]:
  """Top center of the main screen, just below the menu bar."""
  try:
    screen = webview.screens[0]
  except (IndexError, AttributeError):
    return None, None
  return (
      (screen.width - _WINDOW_SIZE[0]) // 2,
      _TOP_MARGIN,
  )


def _setup_logging() -> pathlib.Path:
  """Logs to the terminal (if any) and to ~/.opendiveadk/opendiveadk.log.

  Timestamps show where time goes (e.g. "User said" to the first action).
  Packaged apps have no terminal, so the file is where their logs end up.
  """
  import logging.handlers  # pylint: disable=g-import-not-at-top
  import sys  # pylint: disable=g-import-not-at-top

  formatter = logging.Formatter(
      '%(asctime)s.%(msecs)03d %(levelname)s %(message)s', datefmt='%H:%M:%S')
  root = logging.getLogger()
  root.setLevel(logging.INFO)
  if sys.stderr is not None:
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root.addHandler(console)
  log_path = preferences.APP_DIR / 'opendiveadk.log'
  try:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=2_000_000, backupCount=2, encoding='utf-8')
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)
  except OSError:
    pass
  return log_path


def main() -> None:
  log_path = _setup_logging()
  logging.info('Log file: %s', log_path)
  settings = config.load_settings()
  platform = platforms.current()
  logging.info('Running on %s', platform.os_name)
  if not api_key.load():
    logging.info('No Gemini API key yet; the menu will ask for one')
  logging.info('The voice model acts on the streamed screen; longer tasks'
               ' go to the native ADK worker')
  controller = Controller(settings)
  x, y = _initial_position()
  window = webview.create_window(
      'OpenDiveADK',
      url=str(_UI_DIR / 'index.html'),
      js_api=Api(controller),
      width=_WINDOW_SIZE[0],
      height=_WINDOW_SIZE[1],
      x=x,
      y=y,
      frameless=True,
      # Only the bot is a drag region (ui/index.html), so the menu and the
      # Allow card never move the window.
      easy_drag=False,
      transparent=True,
      on_top=True,
      resizable=False,
  )
  controller.attach(window)
  window.events.closing += controller.shutdown

  def on_shown() -> None:
    # Windows: leave the bot out of screenshots (macOS captures below it).
    if platform.exclude_window_from_capture('OpenDiveADK'):
      logging.info('The bot window is excluded from screen captures')

  window.events.shown += on_shown
  webview.start(debug=settings.debug)
  # The window is closed: exit now rather than wait for audio or network
  # threads to wind down.
  logging.info('Bye')
  logging.shutdown()
  os._exit(0)  # pylint: disable=protected-access
