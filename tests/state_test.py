"""Tests for the event -> bot state mapping."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import types
import unittest

from opendiveadk import state


def _event(**fields):
  defaults = dict(
      error_code=None,
      error_message=None,
      input_transcription=None,
      output_transcription=None,
      content=None,
      interrupted=None,
      turn_complete=None,
      partial=None,
  )
  defaults.update(fields)
  return types.SimpleNamespace(**defaults)


def _transcription(text, finished=None):
  return types.SimpleNamespace(text=text, finished=finished)


def _content(*parts):
  return types.SimpleNamespace(parts=list(parts))


def _call_part(name, args=None):
  return types.SimpleNamespace(
      function_call=types.SimpleNamespace(name=name, args=args or {}),
      function_response=None,
  )


def _response_part(name):
  return types.SimpleNamespace(
      function_call=None,
      function_response=types.SimpleNamespace(name=name),
  )


class StateTrackerTest(unittest.TestCase):

  def setUp(self):
    super().setUp()
    self.messages = []
    self.tracker = state.StateTracker(self.messages.append)
    self.tracker.session_starting()
    self.tracker.session_started()

  def _states(self):
    return [m['state'] for m in self.messages if m['type'] == 'state']

  def test_full_turn_walks_through_every_animation_state(self):
    self.tracker.on_event(
        _event(input_transcription=_transcription('open '), partial=True)
    )
    self.tracker.on_event(
        _event(input_transcription=_transcription('open safari'))
    )
    self.tracker.on_event(
        _event(content=_content(_call_part('open_app', {'app_name': 'Safari'})))
    )
    self.tracker.on_event(_event(content=_content(_response_part('open_app'))))
    self.tracker.playback_changed(True)
    self.tracker.on_event(_event(turn_complete=True))
    self.tracker.playback_changed(False)

    self.assertEqual(
        self._states(),
        ['connecting', 'listening', 'thinking', 'acting', 'thinking',
         'speaking', 'listening'],
    )
    acting = [m for m in self.messages
              if m['type'] == 'state' and m['state'] == 'acting']
    self.assertEqual(acting[0]['detail'], 'Opening Safari')

  def test_partial_user_transcripts_accumulate(self):
    self.tracker.on_event(
        _event(input_transcription=_transcription('add '), partial=True)
    )
    self.tracker.on_event(
        _event(input_transcription=_transcription('lunch'), partial=True)
    )
    transcripts = [m for m in self.messages if m['type'] == 'transcript']
    self.assertEqual(transcripts[-1]['text'], 'add lunch')
    self.assertFalse(transcripts[-1]['final'])

  def test_interrupt_returns_to_listening(self):
    self.tracker.playback_changed(True)
    self.tracker.on_event(_event(interrupted=True))
    self.assertEqual(self.tracker.state, state.BotState.LISTENING)

  def test_turn_complete_while_playing_waits_for_playback(self):
    self.tracker.playback_changed(True)
    self.tracker.on_event(_event(turn_complete=True))
    self.assertEqual(self.tracker.state, state.BotState.SPEAKING)
    self.tracker.playback_changed(False)
    self.assertEqual(self.tracker.state, state.BotState.LISTENING)

  def test_playback_does_not_hide_running_tool(self):
    self.tracker.on_event(_event(content=_content(_call_part('open_app'))))
    self.tracker.playback_changed(True)
    self.assertEqual(self.tracker.state, state.BotState.ACTING)

  def test_confirmation_states(self):
    self.tracker.on_event(_event(content=_content(_call_part('do_task'))))
    self.tracker.worker_progress('Reading Calendar')
    self.assertEqual(self.messages[-1]['detail'], 'Reading Calendar')
    self.tracker.confirmation_started('Approve change')
    self.assertEqual(self.tracker.state, state.BotState.CONFIRMING)
    self.tracker.confirmation_finished()
    self.assertEqual(self.tracker.state, state.BotState.ACTING)

  def test_error_event_and_session_error(self):
    self.tracker.on_event(_event(error_code='500', error_message='boom'))
    self.tracker.session_ended('ConnectionError: closed')
    errors = [m['message'] for m in self.messages if m['type'] == 'error']
    self.assertEqual(errors, ['boom', 'ConnectionError: closed'])
    self.assertEqual(self.tracker.state, state.BotState.ERROR)

  def test_session_end_goes_idle(self):
    self.tracker.session_ended()
    self.assertEqual(self.tracker.state, state.BotState.IDLE)


class ToolCaptionTest(unittest.TestCase):

  def test_known_tool_formats_args(self):
    self.assertEqual(
        state.tool_caption('search_files', {'name_query': 'tax'}),
        'Searching files for "tax"',
    )

  def test_missing_args_fall_back_to_prefix(self):
    self.assertEqual(state.tool_caption('open_app', {}), 'Opening')

  def test_unknown_tool(self):
    self.assertEqual(state.tool_caption('mystery', None), 'Running mystery')


if __name__ == '__main__':
  unittest.main()
