"""Tests for task handling in the voice session (needs google-adk)."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import asyncio
import pathlib
import tempfile
import unittest

try:
  from google.adk.tools.function_tool import FunctionTool  # pylint: disable=g-import-not-at-top
  from google.genai import types  # pylint: disable=g-import-not-at-top
  from opendiveadk import agent  # pylint: disable=g-import-not-at-top
  from opendiveadk import session  # pylint: disable=g-import-not-at-top
  HAVE_ADK = True
except ImportError:
  HAVE_ADK = False

from opendiveadk import config
from opendiveadk import quick_tools
from opendiveadk import preferences


class _SlowWorker:

  def __init__(self):
    self.requests = []
    self.release = asyncio.Event()

  async def do_task(self, request):
    self.requests.append(request)
    await self.release.wait()
    return {'status': 'completed', 'answer': f'did {request}'}


@unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
class SessionTaskTest(unittest.IsolatedAsyncioTestCase):

  def setUp(self):
    super().setUp()
    self.temp = tempfile.TemporaryDirectory()
    self.store = preferences.PreferenceStore(
        preferences.Preferences('ask', 'v', 'w', 'native',
                                action_mode=preferences.ACTION_SCRIPTS),
        pathlib.Path(self.temp.name) / 's.json',
    )
    self.voice = session.VoiceSession(
        config.Settings(), self.store, 'KEY', lambda message: None)
    self.worker = _SlowWorker()
    self.voice._workers['scripts'] = self.worker  # pylint: disable=protected-access

  def tearDown(self):
    self.temp.cleanup()
    super().tearDown()

  async def test_second_task_while_busy_is_refused_not_queued(self):
    first = asyncio.create_task(self.voice._run_task('open a tab'))  # pylint: disable=protected-access
    await asyncio.sleep(0)
    second = await self.voice._run_task('open a tab')  # pylint: disable=protected-access
    self.assertEqual(second['status'], 'busy')
    self.assertIn('open a tab', second['error'])
    self.worker.release.set()
    self.assertEqual((await first)['status'], 'completed')
    self.assertEqual(self.worker.requests, ['open a tab'])
    third_release = asyncio.get_running_loop().call_soon(self.worker.release.set)
    del third_release
    self.assertEqual(
        (await self.voice._run_task('next'))['status'], 'completed')  # pylint: disable=protected-access

  async def test_stop_cancels_running_task_and_frees_the_next_one(self):
    first = asyncio.create_task(self.voice._run_task('long task'))  # pylint: disable=protected-access
    await asyncio.sleep(0)
    busy = await self.voice._run_task('second')  # pylint: disable=protected-access
    self.assertEqual(busy['status'], 'busy')
    self.assertIn('stop_task', busy['error'])
    stopped = await self.voice._stop_task()  # pylint: disable=protected-access
    self.assertEqual(stopped, {'ok': True, 'stopped': 'long task'})
    self.assertEqual((await first)['status'], 'cancelled')
    # The next request runs right away.
    asyncio.get_running_loop().call_soon(self.worker.release.set)
    result = await self.voice._run_task('second')  # pylint: disable=protected-access
    self.assertEqual(result['status'], 'completed')
    self.assertEqual(
        await self.voice._stop_task(),  # pylint: disable=protected-access
        {'ok': False, 'error': 'No task is running.'})

  async def test_approval_is_asked_out_loud_and_answered_by_voice(self):
    sent = []

    class _Queue:

      def send_content(self, content):
        sent.append(content.parts[0].text)

    self.voice._queue = _Queue()  # pylint: disable=protected-access
    pending = asyncio.create_task(self.voice.confirmer.request(
        'Approve: risky step', 'Types into the chat box.'))
    await asyncio.sleep(0)
    self.assertEqual(len(sent), 1)
    self.assertIn('Approval needed: Approve: risky step', sent[0])
    self.assertIn('Types into the chat box.', sent[0])
    answer = await self.voice._answer_approval(True)  # pylint: disable=protected-access
    self.assertEqual(answer, {'ok': True, 'approved': True})
    self.assertTrue(await pending)
    # Answered: nothing is waiting any more.
    self.assertFalse(
        (await self.voice._answer_approval(True))['ok'])  # pylint: disable=protected-access

  async def test_voice_denial_rejects_the_step(self):
    self.voice._queue = None  # pylint: disable=protected-access
    pending = asyncio.create_task(
        self.voice.confirmer.request('Send', 'To: Sam'))
    await asyncio.sleep(0)
    await self.voice._answer_approval(False)  # pylint: disable=protected-access
    self.assertFalse(await pending)

  def test_worker_is_native_adk_with_scripts_and_screen(self):
    from unittest import mock  # pylint: disable=g-import-not-at-top
    from opendiveadk import task_agent  # pylint: disable=g-import-not-at-top

    voice = session.VoiceSession(
        config.Settings(), self.store, 'KEY', lambda message: None)
    with mock.patch.object(voice, '_computer_factory',
                           return_value=(lambda: None, '')):
      worker, note = voice._worker_for_mode('auto')  # pylint: disable=protected-access
    self.assertIsInstance(worker, task_agent.TaskAgent)
    self.assertEqual(worker.mode, 'auto')
    self.assertEqual(note, '')

  def test_voice_agent_thinking_setting(self):
    fast = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), lambda r: None,
        thinking={'thinking_level': 'MINIMAL'})
    self.assertIn('MINIMAL',
                  str(fast.generate_content_config.thinking_config
                      .thinking_level))
    default = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), lambda r: None)
    self.assertIsNone(getattr(default.generate_content_config,
                              'thinking_config', None))

  def test_bad_setting_detection(self):
    self.assertTrue(session._looks_like_bad_setting(  # pylint: disable=protected-access
        RuntimeError('1007 None. Request contains an invalid argument.')))
    self.assertFalse(session._looks_like_bad_setting(  # pylint: disable=protected-access
        RuntimeError('1007 None. API key not valid.')))

  def test_live_acts_gives_the_voice_model_eyes_and_hands(self):
    from unittest import mock  # pylint: disable=g-import-not-at-top

    class _Computer:

      async def current_state(self):
        return None

    voice = session.VoiceSession(
        config.Settings(), self.store, 'KEY', lambda message: None)
    with mock.patch.object(voice, '_computer_factory',
                           return_value=(_Computer, '')):
      live = voice._build_live_acts()  # pylint: disable=protected-access
    self.assertIsNotNone(live)
    voice_agent = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), lambda r: None,
        extra_tools=tuple(live[0].tools()),
        extra_instruction=session.live_acts_instruction(),
        routing=session.live_acts_instruction('ROUTING'))
    names = [getattr(t, 'name', getattr(t, '__name__', '')) for t in
             voice_agent.tools]
    for name in ('click', 'type_at', 'hover', 'type_text', 'press_keys',
                 'switch_app', 'run_script', 'do_task'):
      self.assertIn(name, names)
    self.assertIn('0-1000 grid', voice_agent.instruction)
    self.assertNotIn('click_on', names)  # One model: no lookups.
    # On-screen work is done directly, not handed to the worker.
    self.assertIn('Do everything on the current screen yourself',
                  voice_agent.instruction)
    self.assertNotIn('For anything else on the computer', voice_agent.instruction)
    default = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), lambda r: None)
    self.assertIn('For anything else on the computer', default.instruction)
    self.assertNotIn('{routing}', default.instruction)
    config_ = voice._run_config()  # pylint: disable=protected-access
    self.assertIsNotNone(config_.context_window_compression)
    no_screen = session.VoiceSession(
        config.Settings(enable_computer_use=False), self.store, 'KEY',
        lambda message: None)
    self.assertIsNone(no_screen._build_live_acts())  # pylint: disable=protected-access

  def test_voice_agent_has_stop_task(self):
    async def run_task(request):
      return {'answer': request}

    async def stop():
      return {'ok': True}

    voice_agent = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), run_task, stop)
    names = [getattr(t, 'name', getattr(t, '__name__', '')) for t in
             voice_agent.tools]
    self.assertIn('stop_task', names)
    self.assertIn('answer_approval', names)

  def test_do_task_is_non_blocking_and_speaks_when_idle(self):
    async def run_task(request):
      return {'answer': request}

    voice_agent = agent.build_voice_agent(
        'gemini-3.8-live', quick_tools.QuickTools(), run_task)
    task_tools = [t for t in voice_agent.tools
                  if isinstance(t, FunctionTool) and t.name == 'do_task']
    self.assertEqual(len(task_tools), 1)
    self.assertEqual(task_tools[0].behavior, types.Behavior.NON_BLOCKING)
    self.assertEqual(task_tools[0].response_scheduling,
                     types.FunctionResponseScheduling.WHEN_IDLE)


if __name__ == '__main__':
  unittest.main()
