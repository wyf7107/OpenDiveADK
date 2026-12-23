"""One live voice conversation: mic -> Gemini Live (via ADK) -> speaker + UI."""

import asyncio
from collections.abc import Callable
import logging
import time

from google.adk.agents import LiveRequestQueue
from google.adk.agents import RunConfig
from google.adk.agents.run_config import StreamingMode
from google.adk.runners import InMemoryRunner
from google.genai import types

from opendiveadk import agent
from opendiveadk import audio
from opendiveadk import config
from opendiveadk import confirmation
from opendiveadk import quick_tools
from opendiveadk import preferences
from opendiveadk import state
from opendiveadk import worker_common

_USER_ID = 'local_user'
_LEVEL_INTERVAL_S = 0.08
_STOP_GRACE_S = 2.0
_INPUT_MIME_TYPE = f'audio/pcm;rate={audio.INPUT_RATE}'


def _safely(what: str, cleanup: Callable[[], None]) -> None:
  """Runs one cleanup step; logs instead of raising so later steps run."""
  try:
    cleanup()
  except Exception:  # pylint: disable=broad-exception-caught
    logging.warning('Failed to %s', what, exc_info=True)


def live_acts_instruction(name: str = 'INSTRUCTION') -> str:
  """Voice instruction parts for live acts (imported lazily)."""
  from opendiveadk import live_acts  # pylint: disable=g-import-not-at-top

  return getattr(live_acts, name)


def _looks_like_bad_setting(error: BaseException) -> bool:
  """A connection refused for its settings (not for the key or network)."""
  text = str(error).lower()
  if 'api key' in text or 'permission' in text or 'quota' in text:
    return False
  return 'invalid_argument' in text or '1007' in text or 'invalid' in text


class VoiceSession:
  """Runs `Runner.run_live` and bridges audio and UI around it.

  Create one per conversation and await `run()` on an asyncio loop. Call
  `stop()` from that loop to end it; `run()` then returns after cleanup.
  """

  def __init__(
      self,
      settings: config.Settings,
      store: preferences.PreferenceStore,
      api_key: str,
      emit: Callable[[state.UiMessage], None],
      guard=None,
  ):
    # window_guard.WindowGuard for the bot window, or None (no window).
    self._guard = guard
    self._settings = settings
    self._store = store
    self._api_key = api_key
    self._emit = emit
    self._tracker = state.StateTracker(emit)
    self.confirmer = confirmation.UiConfirmer(
        show_prompt=self._show_prompt,
        hide_prompt=self._hide_prompt,
        timeout_s=settings.confirm_timeout_s,
    )
    self._queue: LiveRequestQueue | None = None
    self._speaker: audio.Speaker | None = None
    self._stop_requested: asyncio.Event | None = None
    self._last_mic_level_time = 0.0
    self._turn_audio_bytes = 0
    self._heard_at: float | None = None
    # Set when the session should reconnect at once (see app.py).
    self.restart_requested = False
    self._model_answered = False
    self._workers: dict[str, object] = {}
    self._shared_tools = None
    self._current_task: str | None = None
    self._task_handle: asyncio.Future | None = None
    # The approval the worker is waiting for, so it can be answered by voice.
    self._pending_prompt_id: str | None = None

  def _build_live_acts(self):
    """(LiveActions, ScreenStream), or None without mouse and keyboard."""
    factory, why_not = self._computer_factory()
    if factory is None:
      logging.warning('Live acts are off: %s', why_not)
      return None
    from opendiveadk import live_acts  # pylint: disable=g-import-not-at-top

    computer = factory()
    tools, _ = self._shared()

    async def capture() -> bytes:
      return (await computer.current_state()).screenshot

    async def detailed_capture():
      grab = getattr(computer, 'detailed_screenshot', None)
      return await grab() if grab is not None else await capture()

    def send_frame(jpeg: bytes) -> None:
      if self._queue is not None:
        self._queue.send_realtime(
            types.Blob(data=jpeg, mime_type='image/jpeg'))

    stream = live_acts.ScreenStream(capture, send_frame)
    actions = live_acts.LiveActions(
        computer=computer,
        store=self._store,
        confirmer=self.confirmer,
        run_script_tool=tools.functions()['run_script'],
        on_action=stream.push_now,
        on_progress=self._tracker.worker_progress,
        capture=capture,
        locator=live_acts.make_screen_locator(
            self._api_key,
            lambda: (self._store.get().locator_model
                     or self._store.get().screen_model),
        ),
        locator_capture=detailed_capture,
    )
    logging.info('Live acts on: streaming the screen to the voice model')
    return actions, stream

  def _shared(self):
    """General tools and skills, shared by every worker (built once)."""
    # Imported lazily: general tools only matter once a task runs.
    from opendiveadk import general_tools  # pylint: disable=g-import-not-at-top
    from opendiveadk import skills  # pylint: disable=g-import-not-at-top

    if self._shared_tools is None:
      library = skills.SkillLibrary()
      self._shared_tools = (
          general_tools.GeneralTools(
              library,
              screen_runner=(
                  agent.make_screen_runner(self._settings)
                  if self._settings.enable_computer_use
                  else None
              ),
          ),
          library,
      )
    return self._shared_tools

  def _computer_factory(self):
    """Returns (DesktopComputer class or None, why not)."""
    if not self._settings.enable_computer_use:
      return None, 'mouse and keyboard are off (ASSISTANT_COMPUTER_USE=0)'
    try:
      # Imported lazily: needs pyautogui, Pillow and macOS permissions.
      from opendiveadk import desktop_computer  # pylint: disable=g-import-not-at-top
    except Exception as e:  # pylint: disable=broad-exception-caught
      # pyautogui can fail on import with non-ImportErrors (no display).
      return None, f'mouse and keyboard unavailable ({e})'
    guard = self._guard
    return (lambda: desktop_computer.DesktopComputer(guard)), ''

  def _worker_for_mode(self, mode: str):
    """Returns (worker, note) for an action mode, building it on first use.

    The worker (native ADK) handles tasks the voice model hands off. It
    falls back to scripts when screen control is unavailable.
    """
    note = ''
    computer, why_not = (None, '')
    if mode != preferences.ACTION_SCRIPTS:
      computer, why_not = self._computer_factory()
      if computer is None:
        note = f'Used scripts only: {why_not}.'
        mode = preferences.ACTION_SCRIPTS
    key = mode
    if key not in self._workers:
      self._workers[key] = self._build_worker(key, computer)
    return self._workers[key], note

  def _build_worker(self, key: str, computer):
    tools, library = self._shared()
    from opendiveadk import task_agent  # pylint: disable=g-import-not-at-top

    return task_agent.TaskAgent(
        mode=key,
        store=self._store,
        confirmer=self.confirmer,
        tools=tools,
        skill_library=library,
        computer_factory=computer,
        on_progress=self._tracker.worker_progress,
    )

  async def _run_task(self, request: str) -> dict:
    # One task at a time: a repeated call must not queue duplicate work.
    if self._current_task is not None:
      logging.info('Ignoring task while busy: %s', request)
      return {
          'status': 'busy',
          'answer': '',
          'error': (
              f'Already working on: {self._current_task}. Ask the user'
              ' whether to stop it (stop_task) before starting this one.'
          ),
      }
    self._current_task = request
    self._task_handle = asyncio.ensure_future(self._run_task_now(request))
    try:
      return await self._task_handle
    except asyncio.CancelledError:
      current = asyncio.current_task()
      if current is not None and current.cancelling():
        raise  # The session itself is ending: let that cancellation through.
      logging.info('Task stopped by the user: %s', request)
      return {'status': 'cancelled', 'answer': 'Stopped.'}
    finally:
      self._current_task = None
      self._task_handle = None

  async def _stop_task(self) -> dict:
    """Cancels the running task (voice "stop", or the session ending)."""
    handle, request = self._task_handle, self._current_task
    if handle is None or handle.done():
      return {'ok': False, 'error': 'No task is running.'}
    handle.cancel()
    self.confirmer.deny_all()
    try:
      await asyncio.wait({handle}, timeout=3.0)
    except asyncio.CancelledError:
      pass
    logging.info('Stopped task: %s', request)
    return {'ok': True, 'stopped': request}

  async def _run_task_now(self, request: str) -> dict:
    mode = self._store.get().action_mode
    logging.info('Task (%s): %s', mode, request)
    try:
      worker, note = self._worker_for_mode(mode)
      result = await worker.do_task(request)
    except Exception as e:  # pylint: disable=broad-exception-caught
      logging.exception('Worker failed')
      return {'status': 'failed', 'error': f'{type(e).__name__}: {e}'}
    if note:
      result['note'] = note
    return result

  def stop(self) -> None:
    """Ends the conversation. Must run on the session's loop.

    `run()` returns within about `_STOP_GRACE_S` even if the live connection
    does not close cleanly.
    """
    logging.info('Stop requested')
    if self._stop_requested is not None:
      self._stop_requested.set()
    if self._queue is not None:
      self._queue.close()

  async def run(self) -> None:
    """Runs the conversation until `stop()`, an error, or cancellation."""
    self._tracker.session_starting()
    loop = asyncio.get_running_loop()
    self._stop_requested = asyncio.Event()
    self._queue = LiveRequestQueue()
    self._speaker = audio.Speaker(device=self._store.get().output_device)
    microphone = audio.Microphone(
        loop, self._on_mic_chunk, device=self._store.get().input_device
    )
    monitor = asyncio.create_task(self._monitor_playback())
    runner: InMemoryRunner | None = None
    stream: asyncio.Task[None] | None = None
    screen_task: asyncio.Task[None] | None = None
    error: str | None = None
    voice_model = self._store.get().voice_model
    # Less reasoning before each reply or action: the purple "thinking"
    # wait. The cheapest level this model accepts, learned once per model.
    thinking = worker_common.thinking_settings(
        preferences.THINKING_FAST, voice_model)
    logging.info('Voice model %s, thinking %s', voice_model,
                 thinking or 'default')
    try:
      live = self._build_live_acts()
      runner = InMemoryRunner(
          agent=agent.build_voice_agent(
              voice_model,
              quick_tools.QuickTools(),
              self._run_task,
              self._stop_task,
              self._answer_approval,
              extra_tools=tuple(live[0].tools()) if live else (),
              extra_instruction=(
                  live_acts_instruction() if live else ''),
              routing=live_acts_instruction('ROUTING') if live else '',
              thinking=thinking,
          ),
          app_name=agent.APP_NAME,
      )
      session = await runner.session_service.create_session(
          app_name=agent.APP_NAME, user_id=_USER_ID
      )
      self._speaker.start()
      microphone.start()
      self._tracker.session_started()
      stream = asyncio.create_task(self._consume(runner, session.id))
      if live:
        screen_task = asyncio.create_task(live[1].run())
      stop_wait = asyncio.create_task(self._stop_requested.wait())
      await asyncio.wait(
          {stream, stop_wait}, return_when=asyncio.FIRST_COMPLETED
      )
      stop_wait.cancel()
      if stream.done():
        stream.result()  # Re-raises a stream error.
      else:
        # Give the connection a moment to close, then stop waiting for it.
        # Never await the stream task again: if it ignores cancellation,
        # awaiting it would hang the stop.
        await asyncio.wait({stream}, timeout=_STOP_GRACE_S)
        if not stream.done():
          logging.warning('Live stream did not close in time; cancelling it')
          stream.cancel()
        elif not stream.cancelled() and stream.exception() is not None:
          logging.info('Live stream closed with %r', stream.exception())
    except asyncio.CancelledError:
      logging.info('Voice session cancelled')
    except Exception as e:  # pylint: disable=broad-exception-caught
      if thinking is not None and (
          worker_common.is_thinking_rejection(e)
          or (not self._model_answered and _looks_like_bad_setting(e))):
        # The model refused the thinking setting (or the connection failed
        # before any answer, which is how some Live models refuse it).
        # Remember it and reconnect with the next setting (see app.py).
        logging.warning('Voice model failed with thinking %s: %s', thinking, e)
        worker_common.reject_thinking(voice_model, thinking)
        self.restart_requested = True
      else:
        logging.exception('Live session failed')
        error = f'{type(e).__name__}: {e}'
    finally:
      monitor.cancel()
      if screen_task is not None:
        screen_task.cancel()
      if self._task_handle is not None and not self._task_handle.done():
        self._task_handle.cancel()
      if stream is not None and not stream.done():
        stream.cancel()
      _safely('stop microphone', microphone.stop)
      _safely('stop speaker', self._speaker.stop)
      _safely('close live queue', self._queue.close)
      self._queue = None
      _safely('deny pending prompts', self.confirmer.deny_all)
      # Tell the UI first, so a slow runner shutdown cannot hide the stop.
      self._tracker.session_ended(error)
      if runner is not None:
        try:
          await asyncio.wait_for(runner.close(), timeout=_STOP_GRACE_S)
        except (Exception, asyncio.CancelledError):  # pylint: disable=broad-exception-caught
          logging.warning('Runner did not close cleanly', exc_info=True)
      logging.info('Voice session cleaned up')

  async def _consume(self, runner: InMemoryRunner, session_id: str) -> None:
    async for event in runner.run_live(
        user_id=_USER_ID,
        session_id=session_id,
        live_request_queue=self._queue,
        run_config=self._run_config(),
    ):
      if self._stop_requested is not None and self._stop_requested.is_set():
        break  # Drop late events so the bot stays asleep after Stop.
      self._model_answered = True
      if event.interrupted:
        self._speaker.clear()
      self._log_voice(event)
      self._play_audio(event)
      self._tracker.on_event(event)
    logging.info('Live stream ended')

  def _run_config(self) -> RunConfig:
    extra = {}
    if self._settings.enable_computer_use:
      # Screen frames fill the context fast (a video session is limited to
      # about 2 minutes otherwise): drop the oldest turns as it fills.
      extra['context_window_compression'] = (
          types.ContextWindowCompressionConfig(
              sliding_window=types.SlidingWindow()))
    return RunConfig(
        **extra,
        streaming_mode=StreamingMode.BIDI,
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=self._store.get().voice_name
                )
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

  def _on_mic_chunk(self, chunk: bytes) -> None:
    if self._queue is None or self._speaker is None:
      return
    # Without headphones the mic hears the speaker, so the model would
    # interrupt itself. Hold the mic while the assistant is talking.
    if not self._settings.barge_in and self._speaker.is_playing:
      return
    self._queue.send_realtime(
        types.Blob(data=chunk, mime_type=_INPUT_MIME_TYPE)
    )
    now = time.monotonic()
    if now - self._last_mic_level_time >= _LEVEL_INTERVAL_S:
      self._last_mic_level_time = now
      self._emit({
          'type': 'level',
          'source': 'mic',
          'value': round(audio.rms_level(chunk), 3),
      })

  def _log_voice(self, event) -> None:
    """Logs what was heard and said, and audio arriving from the model.

    Also logs how long the voice model took from the end of the user's
    words to its first tool call or audio: the purple "thinking" time.
    """
    if not event.partial:
      if event.input_transcription and event.input_transcription.text:
        logging.info('User said: %s', event.input_transcription.text.strip())
        self._heard_at = time.monotonic()
    if self._heard_at is not None and event.content and event.content.parts:
      for part in event.content.parts:
        call = part.function_call
        audio_out = (part.inline_data and (part.inline_data.mime_type or '')
                     .startswith('audio/'))
        if call is not None or audio_out:
          logging.info('Voice model responded in %.1f s (%s)',
                       time.monotonic() - self._heard_at,
                       f'tool {call.name}' if call is not None else 'speech')
          self._heard_at = None
          break
      if event.output_transcription and event.output_transcription.text:
        logging.info('Assistant said: %s',
                     event.output_transcription.text.strip())
    if event.turn_complete:
      logging.info('Voice turn complete (%d audio bytes this turn)',
                   self._turn_audio_bytes)
      self._turn_audio_bytes = 0
    if event.error_code:
      logging.warning('Voice model error %s: %s', event.error_code,
                      event.error_message)

  def _play_audio(self, event) -> None:
    if self._speaker is None or not event.content or not event.content.parts:
      return
    for part in event.content.parts:
      blob = part.inline_data
      if blob and blob.data and (blob.mime_type or '').startswith('audio/'):
        self._turn_audio_bytes += len(blob.data)
        self._speaker.write(blob.data)

  async def _monitor_playback(self) -> None:
    playing = False
    while True:
      now_playing = self._speaker.is_playing
      if now_playing != playing:
        playing = now_playing
        logging.info('Speaker: %s', 'playing' if playing else 'stopped')
        self._tracker.playback_changed(playing)
      if playing:
        self._emit({
            'type': 'level',
            'source': 'speaker',
            'value': round(self._speaker.level, 3),
        })
      await asyncio.sleep(_LEVEL_INTERVAL_S)

  def _show_prompt(self, prompt: confirmation.ConfirmationPrompt) -> None:
    self._tracker.confirmation_started(prompt.title)
    self._emit({
        'type': 'confirm',
        'id': prompt.prompt_id,
        'title': prompt.title,
        'detail': prompt.detail,
    })
    self._pending_prompt_id = prompt.prompt_id
    # Ask out loud too: the user may not be looking at the bot.
    if self._queue is not None:
      detail = (prompt.detail or '').strip()[:300]
      self._queue.send_content(types.Content(role='user', parts=[types.Part(
          text=(f'Approval needed: {prompt.title}. {detail} Ask me, then'
                ' call answer_approval with my answer.'))]))

  async def _answer_approval(self, approved: bool) -> dict:
    prompt_id = self._pending_prompt_id
    if prompt_id is None:
      return {'ok': False, 'error': 'Nothing is waiting for approval.'}
    logging.info('Approval answered by voice: %s', approved)
    self.confirmer.resolve(prompt_id, approved)
    return {'ok': True, 'approved': approved}

  def _hide_prompt(self, prompt_id: str) -> None:
    if self._pending_prompt_id == prompt_id:
      self._pending_prompt_id = None
    self._emit({'type': 'confirm_done', 'id': prompt_id})
    self._tracker.confirmation_finished()
