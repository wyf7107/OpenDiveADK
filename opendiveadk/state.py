"""Turns live ADK events into bot states and UI messages for the animation.

Kept free of ADK and audio imports so it can be unit-tested anywhere. Events
are read by attribute (input_transcription, output_transcription, content,
interrupted, turn_complete, error_code, partial), matching google.adk Event.
"""

from collections.abc import Callable, Mapping
import enum
import types
from typing import Any

UiMessage = dict[str, Any]


class BotState(enum.Enum):
  IDLE = 'idle'  # No session.
  CONNECTING = 'connecting'
  LISTENING = 'listening'  # Session open, waiting for or hearing the user.
  THINKING = 'thinking'  # User finished; waiting for the model.
  ACTING = 'acting'  # A tool is running.
  SPEAKING = 'speaking'  # Assistant audio is playing.
  CONFIRMING = 'confirming'  # Waiting for the user to approve an action.
  ERROR = 'error'


# Friendly "acting" captions per tool. Placeholders are tool arguments.
_TOOL_CAPTIONS: Mapping[str, str] = types.MappingProxyType({
    'get_current_time': 'Checking the time',
    'open_app': 'Opening {app_name}',
    'quit_app': 'Quitting {app_name}',
    'list_running_apps': 'Looking at open apps',
    'open_url': 'Opening a web page',
    'search_files': 'Searching files for "{name_query}"',
    'set_volume': 'Setting volume to {level}',
    'do_task': 'Working on it',
    'stop_task': 'Stopping',
})


def tool_caption(name: str, args: Mapping[str, Any] | None) -> str:
  """Returns a short caption describing a tool call."""
  template = _TOOL_CAPTIONS.get(name)
  if template is None:
    return f'Running {name}'
  try:
    return template.format(**(args or {}))
  except (KeyError, IndexError, ValueError):
    return template.split(' {', 1)[0].split(' "{', 1)[0]


class StateTracker:
  """Tracks the bot state from session lifecycle, live events and playback."""

  def __init__(self, emit: Callable[[UiMessage], None]):
    self._emit = emit
    self._state = BotState.IDLE
    self._detail = ''
    self._user_text = ''
    self._bot_text = ''
    self._active_tools = 0
    self._turn_complete = False
    self._playing = False

  @property
  def state(self) -> BotState:
    return self._state

  def session_starting(self) -> None:
    self._reset_turn()
    self._set(BotState.CONNECTING, 'Connecting')

  def session_started(self) -> None:
    self._set(BotState.LISTENING)

  def session_ended(self, error: str | None = None) -> None:
    self._active_tools = 0
    self._playing = False
    if error:
      self._emit({'type': 'error', 'message': error})
      self._set(BotState.ERROR, error)
    else:
      self._set(BotState.IDLE)

  def worker_progress(self, caption: str) -> None:
    """Shows what the worker is doing now, while a do_task call runs."""
    if self._state == BotState.ACTING and caption:
      self._set(BotState.ACTING, caption)

  def confirmation_started(self, title: str) -> None:
    self._set(BotState.CONFIRMING, title)

  def confirmation_finished(self) -> None:
    self._set(BotState.ACTING if self._active_tools else BotState.THINKING)

  def playback_changed(self, playing: bool) -> None:
    """Called when assistant audio starts or stops coming out the speaker."""
    self._playing = playing
    if playing:
      if self._state not in (BotState.ACTING, BotState.CONFIRMING):
        self._set(BotState.SPEAKING)
    elif self._state == BotState.SPEAKING:
      self._set(BotState.LISTENING if self._turn_complete else BotState.THINKING)

  def on_event(self, event: Any) -> None:
    """Updates state from one google.adk Event yielded by run_live."""
    if event.error_code:
      self._emit({
          'type': 'error',
          'message': event.error_message or event.error_code,
      })

    if event.input_transcription is not None:
      self._on_user_transcript(event)

    if event.output_transcription is not None:
      self._on_bot_transcript(event)

    content = event.content
    for part in (content.parts if content and content.parts else ()):
      if part.function_call is not None:
        self._active_tools += 1
        self._turn_complete = False
        call = part.function_call
        self._emit({'type': 'tool', 'name': call.name, 'phase': 'start'})
        self._set(BotState.ACTING, tool_caption(call.name, call.args))
      elif part.function_response is not None:
        self._active_tools = max(0, self._active_tools - 1)
        self._emit({
            'type': 'tool',
            'name': part.function_response.name,
            'phase': 'end',
        })
        if not self._active_tools:
          self._set(BotState.THINKING)

    if event.interrupted:
      self._bot_text = ''
      self._turn_complete = True
      self._set(BotState.LISTENING)

    if event.turn_complete:
      self._turn_complete = True
      self._bot_text = ''
      if not self._playing and not self._active_tools:
        self._set(BotState.LISTENING)

  def _on_user_transcript(self, event: Any) -> None:
    transcription = event.input_transcription
    text = transcription.text or ''
    if event.partial:
      self._user_text += text
    elif text:
      self._user_text = text
    final = bool(transcription.finished) or not event.partial
    if self._user_text.strip():
      self._turn_complete = False
      if not final and self._state in (
          BotState.THINKING,
          BotState.SPEAKING,
      ):
        self._set(BotState.LISTENING)
      self._emit({
          'type': 'transcript',
          'role': 'user',
          'text': self._user_text.strip(),
          'final': final,
      })
    if final:
      self._user_text = ''
      if self._state == BotState.LISTENING:
        self._set(BotState.THINKING)

  def _on_bot_transcript(self, event: Any) -> None:
    text = event.output_transcription.text or ''
    if event.partial:
      self._bot_text += text
    elif text:
      self._bot_text = text
    if self._bot_text.strip():
      self._emit({
          'type': 'transcript',
          'role': 'bot',
          'text': self._bot_text.strip(),
          'final': not event.partial,
      })

  def _reset_turn(self) -> None:
    self._user_text = ''
    self._bot_text = ''
    self._active_tools = 0
    self._turn_complete = False
    self._playing = False

  def _set(self, state: BotState, detail: str = '') -> None:
    if state == self._state and detail == self._detail:
      return
    self._state = state
    self._detail = detail
    self._emit({'type': 'state', 'state': state.value, 'detail': detail})
