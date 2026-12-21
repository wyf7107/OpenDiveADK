"""End-to-end tests for TaskAgent in auto, screen and scripts modes.

Uses a scripted fake model, fake commands and a fake computer. Needs
google-adk and Pillow-free code paths only; skipped without google-adk.
"""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import asyncio
import base64
import enum
import pathlib
import subprocess
import tempfile
from typing import Any
import unittest
from unittest import mock

try:
  from google.adk.models.base_llm import BaseLlm  # pylint: disable=g-import-not-at-top
  from google.adk.models.llm_response import LlmResponse  # pylint: disable=g-import-not-at-top
  from google.adk.tools.computer_use import base_computer  # pylint: disable=g-import-not-at-top
  from google.genai import types  # pylint: disable=g-import-not-at-top
  from opendiveadk import task_agent  # pylint: disable=g-import-not-at-top
  HAVE_ADK = True
except ImportError:
  HAVE_ADK = False

from opendiveadk import confirmation
from opendiveadk import general_tools
from opendiveadk import preferences
from opendiveadk import skills

# A 1x1 PNG.
_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwAB'
    'BAEAwS2OUAAAAABJRU5ErkJggg=='
)
KEYS = 'KEYS'  # Placeholder: the fake model uses whichever key tool exists.


class _Runner:

  def __init__(self):
    self.calls = []
    self.returncode = 0

  def __call__(self, args, timeout=None):
    del timeout
    self.calls.append(list(args))
    if self.returncode:
      return subprocess.CompletedProcess(args, self.returncode, '', 'boom')
    return subprocess.CompletedProcess(args, 0, 'ok-output', '')


class _Confirmer(confirmation.Confirmer):

  def __init__(self, approve):
    self.approve = approve
    self.requests = []

  async def request(self, title, detail):
    self.requests.append((title, detail))
    return self.approve


if HAVE_ADK:

  class _Desktop(str, enum.Enum):
    ENVIRONMENT_DESKTOP = 'ENVIRONMENT_DESKTOP'

  class _FakeComputer(base_computer.BaseComputer):
    """Records actions instead of touching the Mac."""

    def __init__(self):
      self.actions = []

    def _state(self, action, *args):
      self.actions.append((action, *args))
      return base_computer.ComputerState(screenshot=_PNG)

    async def screen_size(self):
      return (1440, 900)

    async def environment(self):
      return _Desktop.ENVIRONMENT_DESKTOP

    async def current_state(self):
      return base_computer.ComputerState(screenshot=_PNG)

    async def open_web_browser(self):
      return self._state('open_web_browser')

    async def click_at(self, x, y):
      return self._state('click_at', x, y)

    async def hover_at(self, x, y):
      return self._state('hover_at', x, y)

    async def type_text_at(self, x, y, text, press_enter=True,
                           clear_before_typing=True):
      return self._state('type_text_at', x, y, text)

    async def scroll_document(self, direction):
      return self._state('scroll_document', direction)

    async def scroll_at(self, x, y, direction, magnitude):
      return self._state('scroll_at', x, y, direction)

    async def wait(self, seconds):
      return self._state('wait', seconds)

    async def go_back(self):
      return self._state('go_back')

    async def go_forward(self):
      return self._state('go_forward')

    async def search(self):
      return self._state('search')

    async def navigate(self, url):
      return self._state('navigate', url)

    async def key_combination(self, keys):
      return self._state('key_combination', tuple(keys))

    async def drag_and_drop(self, x, y, destination_x, destination_y):
      return self._state('drag_and_drop', x, y)

  class _ScriptedLlm(BaseLlm):
    """Makes the scripted calls (one per turn), then answers with results."""

    model: str = 'fake-model'
    script: list[Any] = []
    requests: list[Any] = []
    turn: int = 0

    async def generate_content_async(self, llm_request, stream=False):
      del stream
      self.requests.append(llm_request)
      if self.turn < len(self.script):
        name, args = self.script[self.turn]
        self.turn += 1
        if name == KEYS:
          tools = set(llm_request.tools_dict)
          name = 'key_combination' if 'key_combination' in tools else 'hotkey'
        yield LlmResponse(content=types.Content(role='model', parts=[
            types.Part(function_call=types.FunctionCall(name=name, args=args))
        ]))
        return
      self.turn += 1
      last = llm_request.contents[-1]
      results = [p.function_response.response for p in last.parts
                 if p.function_response]
      yield LlmResponse(content=types.Content(role='model', parts=[
          types.Part(text=f'Done: {results}')]))


def _text_of(request) -> str:
  return str([c.model_dump(exclude_none=True) for c in request.contents])


def _declared(request) -> set[str]:
  names = set()
  for tool in request.config.tools or []:
    for declaration in tool.function_declarations or []:
      names.add(declaration.name)
  return names


@unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
class _AgentTestBase(unittest.IsolatedAsyncioTestCase):

  def setUp(self):
    super().setUp()
    self.temp = tempfile.TemporaryDirectory()
    base = pathlib.Path(self.temp.name)
    self.store = preferences.PreferenceStore(
        preferences.Preferences('ask', 'voice', 'worker-model'),
        base / 'settings.json',
    )
    self.library = skills.SkillLibrary(base / 'skills')
    self.runner = _Runner()
    self.computer = _FakeComputer()
    self.progress = []
    self.log_path = base / 'actions.log'
    from opendiveadk import worker_common  # pylint: disable=g-import-not-at-top
    patcher = mock.patch.object(worker_common, '_rejections_path',
                                return_value=base / 'rejections.json')
    patcher.start()
    self.addCleanup(patcher.stop)
    worker_common.forget_rejections()
    self.addCleanup(worker_common.forget_rejections)

  def tearDown(self):
    self.temp.cleanup()
    super().tearDown()

  def _agent(self, mode, *script, approve=True, clipboard=None):
    self.confirmer = _Confirmer(approve)
    self.llm = _ScriptedLlm(script=list(script), requests=[])
    return task_agent.TaskAgent(
        mode=mode,
        store=self.store,
        confirmer=self.confirmer,
        tools=general_tools.GeneralTools(self.library, runner=self.runner),
        skill_library=self.library,
        computer_factory=lambda: self.computer,
        on_progress=self.progress.append,
        log_path=self.log_path,
        model=self.llm,
        clipboard=clipboard or (lambda: None),
    )


class AutoModeTest(_AgentTestBase):

  async def test_mixes_scripts_and_screen_with_one_screen_approval(self):
    agent = self._agent(
        task_agent.MODE_AUTO,
        ('run_script', {'script': 'tell application "Google Chrome" to'
                                  ' activate', 'effect': 'read',
                        'summary': 'Switch to Chrome'}),
        (KEYS, {'keys': ['Meta', 't']}),
        (KEYS, {'keys': ['Meta', 'l']}),
    )
    result = await agent.do_task('Open a new tab in Chrome')
    self.assertEqual(result['status'], 'completed')
    # The script ran (its activate is backed by `open -a`); then both key
    # presses on screen.
    self.assertEqual(self.runner.calls[1], ['open', '-a', 'Google Chrome'])
    self.assertEqual(
        self.computer.actions,
        [('key_combination', ('Meta', 't')), ('key_combination', ('Meta', 'l'))],
    )
    # 'activate' raised the read label to change: one script Allow card, and
    # one screen approval for the whole task (not per key press).
    titles = [title for title, _ in self.confirmer.requests]
    self.assertEqual(titles, ['Approve change', 'Use your mouse and keyboard?'])
    self.assertIn('Open a new tab in Chrome', self.confirmer.requests[1][1])
    first = self.llm.requests[0]
    declared = _declared(first)
    self.assertIn('run_script', declared)
    self.assertIn('load_skill', declared)
    self.assertNotIn('use_screen', declared)
    self.assertTrue(any(t.computer_use for t in first.config.tools))
    self.assertIn('Choose the easier method for each step',
                  str(first.config.system_instruction))
    self.assertIn('Step 3: Pressing Meta+l', self.progress)

  async def test_read_only_script_needs_no_approval(self):
    agent = self._agent(
        task_agent.MODE_AUTO,
        ('list_menu_items', {'app_name': 'Google Chrome'}))
    await agent.do_task('What can Chrome do?')
    self.assertEqual(self.confirmer.requests, [])

  async def test_screen_denied_tells_model_and_does_not_act(self):
    agent = self._agent(task_agent.MODE_AUTO, (KEYS, {'keys': ['Meta', 't']}),
                        approve=False)
    result = await agent.do_task('Open a tab')
    self.assertEqual(self.computer.actions, [])
    self.assertIn('did not allow mouse and keyboard', result['answer'])

  async def test_thinking_level_reaches_the_model(self):
    self.store.set('screen_model', 'gemini-4-flash')
    agent = self._agent(task_agent.MODE_AUTO)
    await agent.do_task('Hi')
    self.assertEqual(self.llm.requests[0].config.thinking_config.thinking_level,
                     types.ThinkingLevel.MINIMAL)
    self.store.set('thinking', 'balanced')
    await agent.do_task('Hi')
    self.assertEqual(self.llm.requests[-1].config.thinking_config.thinking_level,
                     types.ThinkingLevel.LOW)
    self.store.set('thinking', 'deep')
    await agent.do_task('Hi again')
    self.assertEqual(self.llm.requests[-1].config.thinking_config.thinking_level,
                     types.ThinkingLevel.HIGH)
    self.store.set('thinking', 'default')
    await agent.do_task('And again')
    self.assertIsNone(self.llm.requests[-1].config.thinking_config)

  async def test_finish_in_same_reply_saves_the_report_call(self):
    class _OneShotLlm(BaseLlm):
      model: str = 'one-shot'
      requests: list[Any] = []

      async def generate_content_async(self, llm_request, stream=False):
        del stream
        self.requests.append(llm_request)
        name = ('key_combination' if 'key_combination' in
                llm_request.tools_dict else 'hotkey')
        yield LlmResponse(content=types.Content(role='model', parts=[
            types.Part(function_call=types.FunctionCall(
                name=name, args={'keys': ['Meta', 't']})),
            types.Part(function_call=types.FunctionCall(
                name='finish', args={'answer': 'Opened a new tab.'})),
        ]))

    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    llm = _OneShotLlm(requests=[])
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_AUTO, store=self.store,
        confirmer=_Confirmer(True),
        tools=general_tools.GeneralTools(self.library, runner=self.runner),
        skill_library=self.library, computer_factory=lambda: self.computer,
        log_path=self.log_path, model=llm)
    result = await agent.do_task('Open a new tab')
    self.assertEqual(result['answer'], 'Opened a new tab.')
    self.assertEqual(result['status'], 'completed')
    self.assertEqual(self.computer.actions, [('key_combination', ('Meta', 't'))])
    # One model call in total: no extra call just to say "done".
    self.assertEqual(len(llm.requests), 1)
    self.assertIn('finish', _declared(llm.requests[0]))

  async def test_finish_alone_needs_no_approval(self):
    agent = self._agent(task_agent.MODE_SCRIPTS,
                        ('finish', {'answer': 'Nothing to do.'}))
    result = await agent.do_task('Nothing')
    self.assertEqual(result['answer'], 'Nothing to do.')
    self.assertEqual(self.confirmer.requests, [])

  async def test_rejected_thinking_level_falls_back_and_retries(self):
    class _PickyLlm(BaseLlm):
      model: str = 'picky'
      levels: list[Any] = []

      async def generate_content_async(self, llm_request, stream=False):
        del stream
        thinking = llm_request.config.thinking_config
        level = thinking.thinking_level if thinking else None
        self.levels.append(level)
        if level == types.ThinkingLevel.MINIMAL:
          raise ValueError(
              '400 INVALID_ARGUMENT. Thinking level MINIMAL is not supported'
              ' for this model. Please retry with other thinking level.')
        yield LlmResponse(content=types.Content(
            role='model', parts=[types.Part(text='Done.')]))

    self.store.set('screen_model', 'gemini-3.8-flash')
    llm = _PickyLlm(levels=[])
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_AUTO, store=self.store, confirmer=_Confirmer(True),
        tools=general_tools.GeneralTools(self.library, runner=self.runner),
        skill_library=self.library, computer_factory=lambda: self.computer,
        log_path=self.log_path, model=llm)
    result = await agent.do_task('Hi')
    self.assertEqual(result['status'], 'completed')
    self.assertEqual(result['answer'], 'Done.')
    self.assertEqual(llm.levels,
                     [types.ThinkingLevel.MINIMAL, types.ThinkingLevel.LOW])
    # Remembered: the next task goes straight to LOW.
    await agent.do_task('Again')
    self.assertEqual(llm.levels[-1], types.ThinkingLevel.LOW)
    self.assertEqual(len(llm.levels), 3)

  async def test_script_and_finish_in_one_reply(self):
    agent = self._agent(
        task_agent.MODE_AUTO,
        ('run_script', {'script': 'return 1', 'effect': 'read',
                        'summary': 'Switch tab'}))
    # Replace the scripted model with one reply: script + finish.
    class _Llm(BaseLlm):
      model: str = 'one'
      requests: list[Any] = []

      async def generate_content_async(self, llm_request, stream=False):
        del stream
        self.requests.append(llm_request)
        if len(self.requests) > 1:
          yield LlmResponse(content=types.Content(
              role='model', parts=[types.Part(text='Recovered.')]))
          return
        yield LlmResponse(
            content=types.Content(role='model', parts=[
                types.Part(function_call=types.FunctionCall(
                    name='run_script', args={
                        'script': 'return 1', 'effect': 'read',
                        'summary': 'Switch tab'})),
                types.Part(function_call=types.FunctionCall(
                    name='finish', args={'answer': 'Switched.'})),
            ]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=1200, thoughts_token_count=80,
                candidates_token_count=40))

    llm = _Llm(requests=[])
    agent._model = llm  # pylint: disable=protected-access
    with self.assertLogs(level='INFO') as logs:
      result = await agent.do_task('Switch tab')
    self.assertEqual(result['answer'], 'Switched.')
    self.assertEqual(len(llm.requests), 1)
    self.assertTrue(any(
        '[prompt 1200 (cached 0), thinking 80, output 40 tokens]' in line
        for line in logs.output))
    # take_screenshot is not offered: every action already returns a screen.
    self.assertNotIn('take_screenshot', _declared(llm.requests[0]))

  async def test_finish_refused_when_an_action_in_the_reply_failed(self):
    def failing_runner(args, timeout=None):
      del timeout
      return subprocess.CompletedProcess(args, 1, '', 'Chrome got an error')

    class _Llm(BaseLlm):
      model: str = 'two'
      requests: list[Any] = []

      async def generate_content_async(self, llm_request, stream=False):
        del stream
        self.requests.append(llm_request)
        if len(self.requests) > 1:
          yield LlmResponse(content=types.Content(
              role='model', parts=[types.Part(text='It failed.')]))
          return
        yield LlmResponse(content=types.Content(role='model', parts=[
            types.Part(function_call=types.FunctionCall(
                name='run_script', args={
                    'script': 'return 1', 'effect': 'read',
                    'summary': 'Switch tab'})),
            types.Part(function_call=types.FunctionCall(
                name='finish', args={'answer': 'Switched.'})),
        ]))

    llm = _Llm(requests=[])
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_AUTO, store=self.store, confirmer=_Confirmer(True),
        tools=general_tools.GeneralTools(self.library, runner=failing_runner),
        skill_library=self.library, computer_factory=lambda: self.computer,
        log_path=self.log_path, model=llm)
    result = await agent.do_task('Switch tab')
    # finish was refused, so the model got a second call and reported failure.
    self.assertEqual(len(llm.requests), 2)
    self.assertEqual(result['answer'], 'It failed.')
    self.assertIn('not finished', _text_of(llm.requests[1]))

  async def test_uses_screen_model(self):
    self.store.set('screen_model', 'gemini-4-flash')
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_AUTO, store=self.store, confirmer=_Confirmer(True),
        tools=general_tools.GeneralTools(self.library, runner=self.runner),
        skill_library=self.library, computer_factory=lambda: self.computer)
    self.assertEqual(agent.model_name(), 'gemini-4-flash')
    built = agent.build_agent(agent.model_name())
    self.assertEqual(built.model.model, 'gemini-4-flash')
    self.assertIn(503, built.model.retry_options.http_status_codes)


class ScreenModeTest(_AgentTestBase):

  async def test_screen_only_desktop_and_progress(self):
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {'keys': ['Meta', 't']}))
    result = await agent.do_task('Open a new tab in Chrome')
    self.assertEqual(result['status'], 'completed')
    self.assertEqual(self.computer.actions, [('key_combination', ('Meta', 't'))])
    first = self.llm.requests[0]
    self.assertNotIn('run_script', _declared(first))
    computer_use = [t.computer_use for t in first.config.tools if t.computer_use]
    self.assertEqual(computer_use[0].environment,
                     types.Environment.ENVIRONMENT_DESKTOP)
    self.assertIn('Step 1: Pressing Meta+t', self.progress)
    self.assertIn('Step 1: deciding next', self.progress)
    log = self.log_path.read_text()
    self.assertIn('"model_call": 1', log)
    self.assertIn('"step": 1', log)

  async def test_batched_actions_and_first_screenshot(self):
    class _BatchLlm(BaseLlm):
      model: str = 'batch'
      requests: list[Any] = []

      async def generate_content_async(self, llm_request, stream=False):
        del stream
        self.requests.append(llm_request)
        if len(self.requests) == 1:
          name = ('key_combination' if 'key_combination' in
                  llm_request.tools_dict else 'hotkey')
          yield LlmResponse(content=types.Content(role='model', parts=[
              types.Part(function_call=types.FunctionCall(
                  name=name, args={'keys': ['Meta', 't']})),
              types.Part(function_call=types.FunctionCall(
                  name=name, args={'keys': ['Meta', 'l']})),
          ]))
          return
        yield LlmResponse(content=types.Content(
            role='model', parts=[types.Part(text='Done.')]))

    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    llm = _BatchLlm(requests=[])
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_SCREEN, store=self.store,
        confirmer=_Confirmer(True), computer_factory=lambda: self.computer,
        log_path=self.log_path, model=llm)
    result = await agent.do_task('New tab and address bar')
    self.assertEqual(result['answer'], 'Done.')
    # Two actions from one model reply: two model calls in total, not three.
    self.assertEqual(len(llm.requests), 2)
    self.assertEqual(
        self.computer.actions,
        [('key_combination', ('Meta', 't')), ('key_combination', ('Meta', 'l'))])
    # The first request already carries the current screen.
    task_parts = llm.requests[0].contents[-1].parts
    self.assertTrue(any(p.inline_data for p in task_parts))
    instruction = str(llm.requests[0].config.system_instruction)
    self.assertIn('Send several actions in one reply', instruction)
    self.assertNotIn('Check the new screenshot', instruction)

  async def test_unchanged_screen_is_reported_to_the_model(self):
    # The fake computer always returns the same image: nothing changes.
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN,
                        ('click_at', {'x': 842, 'y': 952}))
    await agent.do_task('Press send')
    second = _text_of(self.llm.requests[1])
    self.assertIn('Nothing visible changed', second)
    self.assertIn("'screen_changed': False", second)
    # The image itself still reaches the model.
    parts = [p for c in self.llm.requests[1].contents for p in c.parts
             if p.function_response]
    self.assertTrue(parts[-1].function_response.parts)
    self.assertIn('Return (or Command+Return)',
                  str(self.llm.requests[0].config.system_instruction))

  async def test_nearby_clicks_count_as_repeats(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(
        task_agent.MODE_SCREEN,
        ('click_at', {'x': 956, 'y': 664}),
        ('click_at', {'x': 957, 'y': 664}),
        ('click_at', {'x': 956, 'y': 665}))
    result = await agent.do_task('Copy the message')
    self.assertEqual(len(self.computer.actions), 2)
    self.assertIn('already ran 2 times', result['answer'])

  async def test_clicks_that_change_nothing_are_stopped(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    clicks = [('click_at', {'x': 100 * i, 'y': 500}) for i in range(1, 6)]
    agent = self._agent(task_agent.MODE_SCREEN, *clicks)
    result = await agent.do_task('Click around')
    # The fake screen never changes: 3 unchanged clicks, then refused.
    self.assertEqual(len(self.computer.actions), 3)
    self.assertIn('changed nothing on screen', result['answer'])

  async def test_refusals_in_a_row_end_the_task(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    clicks = [('click_at', {'x': 100 * i, 'y': 500}) for i in range(1, 12)]
    agent = self._agent(task_agent.MODE_SCREEN, *clicks)
    result = await agent.do_task('Click around')
    # 3 unchanged clicks run, 3 are refused, then the task ends with no
    # further model call.
    self.assertEqual(len(self.computer.actions), 3)
    self.assertEqual(self.llm.turn, 6)
    self.assertEqual(result['status'], 'stopped')
    self.assertIn('Gave up', result['answer'])

  async def test_copy_shows_the_clipboard_to_the_model_and_voice(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)

    def clipboard():
      copied = bool(self.computer.actions)
      return (2 if copied else 1, 'This is a message' if copied else 'old')

    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {'keys': ['Meta', 'c']}),
                        clipboard=clipboard)
    result = await agent.do_task('Copy the message')
    self.assertIn('clipboard now holds 17 characters',
                  _text_of(self.llm.requests[-1]))
    self.assertEqual(result['copied_text'], 'This is a message')

  async def test_no_copied_text_when_nothing_was_copied(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {'keys': ['Return']}),
                        clipboard=lambda: (5, 'old'))
    result = await agent.do_task('Send it')
    self.assertNotIn('copied_text', result)
    self.assertNotIn('clipboard now holds', _text_of(self.llm.requests[-1]))

  async def test_typing_through_the_clipboard_is_not_a_copy(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    # Typing pastes and restores the old text: the count moves, text does not.
    agent = self._agent(
        task_agent.MODE_SCREEN, (KEYS, {'keys': ['Return']}),
        clipboard=lambda: (5 + len(self.computer.actions), 'old'))
    result = await agent.do_task('Type it')
    self.assertNotIn('copied_text', result)
    self.assertNotIn('clipboard now holds', _text_of(self.llm.requests[-1]))

  async def test_copy_only_task_ends_when_the_text_is_on_the_clipboard(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)

    def clipboard():
      copied = bool(self.computer.actions)
      return (2 if copied else 1, 'Hello ADK.' if copied else 'old')

    agent = self._agent(
        task_agent.MODE_SCREEN, (KEYS, {'keys': ['Meta', 'c']}),
        ('click_at', {'x': 10, 'y': 10}), clipboard=clipboard)
    result = await agent.do_task('Copy the message "Hello ADK" to the clipboard')
    self.assertEqual(self.llm.turn, 1)  # No model call after the copy.
    self.assertEqual(len(self.computer.actions), 1)
    self.assertEqual(result['status'], 'completed')
    self.assertIn('Copied "Hello ADK."', result['answer'])

  def test_copy_only_target(self):
    target = task_agent.copy_only_target
    self.assertEqual(target('Copy the message "Hi there." to the clipboard'),
                     'hi there')
    self.assertEqual(target('Copy \u201cHi\u201d'), 'hi')
    self.assertIsNone(target('Copy "Hi" and switch to the jetski tab'))
    self.assertIsNone(target('Paste "Hi" into the box'))
    self.assertIsNone(target('Copy the last message'))

  async def test_keyboard_shortcuts_are_not_judged_by_the_screen(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {'keys': ['Meta', 'c']}))
    await agent.do_task('Copy')
    self.assertNotIn('Nothing visible changed', _text_of(self.llm.requests[-1]))

  async def test_same_screen_action_a_third_time_is_refused(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    press = (KEYS, {'keys': ['Return']})
    agent = self._agent(task_agent.MODE_SCREEN, press, press, press)
    result = await agent.do_task('Send it')
    self.assertEqual(len(self.computer.actions), 2)
    self.assertIn('already ran 2 times', result['answer'])

  async def test_turbo_skips_screen_approval(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {'keys': ['Meta', 't']}),
                        approve=False)
    await agent.do_task('Open a new tab')
    self.assertEqual(self.confirmer.requests, [])
    self.assertEqual(len(self.computer.actions), 1)

  async def test_risky_step_asks_even_in_turbo_and_acknowledges(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {
        'keys': ['Return'],
        'safety_decision': {'decision': 'require_confirmation',
                            'explanation': 'This sends an email.'}}))
    result = await agent.do_task('Send the draft')
    self.assertEqual([t for t, _ in self.confirmer.requests],
                     ['Approve: risky step'])
    self.assertEqual(self.computer.actions, [('key_combination', ('Return',))])
    self.assertIn("'safety_acknowledgement': 'true'", result['answer'])

  async def test_rejected_risky_step_does_not_run(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCREEN, (KEYS, {
        'keys': ['Return'],
        'safety_decision': {'decision': 'require_confirmation',
                            'explanation': 'Deletes a file.'}}),
                        approve=False)
    result = await agent.do_task('Delete it')
    self.assertEqual(self.computer.actions, [])
    # The API needs the step acknowledged, so the task ends without sending
    # the declined step back to the model, and the next task starts fresh.
    self.assertEqual(self.llm.turn, 1)
    self.assertEqual(result['status'], 'stopped')
    self.assertIn('declined', result['answer'])
    self.assertIsNone(agent._session_id)  # pylint: disable=protected-access

  async def test_cancel_mid_task_frees_agent(self):
    class _SlowLlm(BaseLlm):
      model: str = 'slow'

      async def generate_content_async(self, llm_request, stream=False):
        del llm_request, stream
        await asyncio.sleep(30)
        yield LlmResponse()

    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_SCREEN, store=self.store,
        confirmer=_Confirmer(True), computer_factory=lambda: self.computer,
        log_path=self.log_path, model=_SlowLlm())
    task = asyncio.create_task(agent.do_task('Long task'))
    await asyncio.sleep(0.2)
    task.cancel()
    with self.assertRaises(asyncio.CancelledError):
      await asyncio.wait_for(task, 2)
    # The agent's lock was released: a new task can start immediately.
    second = asyncio.create_task(agent.do_task('Next task'))
    await asyncio.sleep(0.2)
    self.assertFalse(second.done())  # Running (slow model), not blocked.
    second.cancel()

  async def test_slow_model_times_out(self):
    class _SlowLlm(BaseLlm):
      model: str = 'slow'

      async def generate_content_async(self, llm_request, stream=False):
        del llm_request, stream
        await asyncio.sleep(30)
        yield LlmResponse()

    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_SCREEN, store=self.store,
        confirmer=_Confirmer(True), computer_factory=lambda: self.computer,
        log_path=self.log_path, model=_SlowLlm())
    original = task_agent.TASK_TIMEOUT_S
    task_agent.TASK_TIMEOUT_S = 0.2
    try:
      result = await agent.do_task('Open a new tab')
    finally:
      task_agent.TASK_TIMEOUT_S = original
    self.assertEqual(result['status'], 'stopped')
    self.assertIn('1 model calls, 0 actions', result['reason'])


class ScriptsModeTest(_AgentTestBase):

  _FLAGGED = {'decision': 'require_confirmation',
              'explanation': 'Types into a chat box.'}

  async def test_flagged_script_asks_and_is_acknowledged(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCRIPTS, ('run_script', {
        'script': 'return 1', 'effect': 'change', 'summary': 'Paste it',
        'safety_decision': self._FLAGGED}))
    result = await agent.do_task('Paste it')
    self.assertEqual([t for t, _ in self.confirmer.requests],
                     ['Approve: risky step'])
    self.assertEqual(len(self.runner.calls), 1)
    self.assertIn("'safety_acknowledgement': 'true'", result['answer'])
    self.assertNotIn('Bad arguments', result['answer'])

  async def test_declined_flagged_script_stops_without_a_model_call(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    agent = self._agent(task_agent.MODE_SCRIPTS, ('run_script', {
        'script': 'return 1', 'effect': 'change', 'summary': 'Paste it',
        'safety_decision': self._FLAGGED}), approve=False)
    result = await agent.do_task('Paste it')
    self.assertEqual(self.runner.calls, [])
    self.assertEqual(self.llm.turn, 1)
    self.assertEqual(result['status'], 'stopped')
    self.assertIsNone(agent._session_id)  # pylint: disable=protected-access

  async def test_model_calls_have_a_time_limit(self):
    agent = self._agent(task_agent.MODE_SCRIPTS)
    await agent.do_task('Anything')
    options = self.llm.requests[0].config.http_options
    self.assertEqual(options.timeout, 20000)

  async def test_read_runs_change_asks(self):
    agent = self._agent(
        task_agent.MODE_SCRIPTS,
        ('run_script', {'script': 'return name of front window',
                        'effect': 'read', 'summary': 'Reading Chrome'}),
        ('click_menu_item', {'app_name': 'Google Chrome',
                             'path': ['File', 'New Tab'], 'effect': 'change',
                             'summary': 'Open a new Chrome tab'}))
    result = await agent.do_task('New tab')
    self.assertEqual(result['status'], 'completed')
    self.assertEqual(len(self.runner.calls), 2)
    self.assertEqual([t for t, _ in self.confirmer.requests],
                     ['Approve change'])
    self.assertIn('File > New Tab', self.confirmer.requests[0][1])
    first = self.llm.requests[0]
    self.assertFalse(any(t.computer_use for t in first.config.tools or []))
    self.assertIn('calendar-delete-event', str(first.config.system_instruction))

  async def test_denied_and_blocked(self):
    agent = self._agent(
        task_agent.MODE_SCRIPTS,
        ('run_script', {'script': 'delete (first event whose uid is u)',
                        'effect': 'destructive', 'summary': 'Delete Lunch'}),
        ('run_shell', {'command': 'sudo rm -rf /tmp/x', 'effect': 'change',
                       'summary': 'Clean'}),
        approve=False)
    result = await agent.do_task('Delete lunch, clean tmp')
    self.assertEqual(self.runner.calls, [])
    self.assertEqual([t for t, _ in self.confirmer.requests],
                     ['Approve: cannot be undone'])
    self.assertIn('sudo', result['answer'])

  async def test_memory_and_saved_skill(self):
    agent = self._agent(
        task_agent.MODE_SCRIPTS,
        ('save_skill', {'name': 'chrome-close-tab',
                        'description': 'Close the current Chrome tab.',
                        'content': 'press_shortcut key w, modifiers command'}))
    await agent.do_task('First task')
    await agent.do_task('Second task')
    last = self.llm.requests[-1]
    self.assertIn('First task', _text_of(last))
    self.assertIn('chrome-close-tab', str(last.config.system_instruction))
    agent.reset()
    await agent.do_task('Third task')
    self.assertNotIn('First task', _text_of(self.llm.requests[-1]))

  async def test_only_recent_tasks_are_sent(self):
    agent = self._agent(task_agent.MODE_SCRIPTS)
    for name in ('Task one', 'Task two', 'Task three', 'Task four'):
      await agent.do_task(name)
    last = _text_of(self.llm.requests[-1])
    self.assertIn('Task four', last)
    self.assertIn('Task three', last)
    self.assertNotIn('Task one', last)
    self.assertNotIn('Task two', last)

  async def test_verification_reads_are_refused(self):
    agent = self._agent(
        task_agent.MODE_SCRIPTS,
        ('run_script', {'script': 'return the clipboard', 'effect': 'read',
                        'summary': 'Read clipboard to verify'}))
    result = await agent.do_task('Copy rows')
    self.assertEqual(self.runner.calls, [])
    self.assertIn('no need to verify', result['answer'])

  async def test_repeats_and_endless_scripts_are_refused(self):
    same = ('run_script', {'script': 'return 1', 'effect': 'read',
                           'summary': 'Get rows'})
    agent = self._agent(task_agent.MODE_SCRIPTS, same, same, same)
    result = await agent.do_task('Copy rows')
    self.assertEqual(len(self.runner.calls), 2)
    self.assertIn('already ran 2 times', result['answer'])

    scripts = [('run_script', {'script': f'return {i}', 'effect': 'read',
                               'summary': f'Attempt {i}'})
               for i in range(10)]
    agent = self._agent(task_agent.MODE_SCRIPTS, *scripts)
    self.runner.calls.clear()
    self.runner.returncode = 1
    result = await agent.do_task('Copy rows again')
    # Only failures use up the budget.
    self.assertEqual(len(self.runner.calls), task_agent.MAX_SCRIPT_FAILURES)
    self.assertIn('scripts failed', result['answer'])

  async def test_working_scripts_do_not_use_up_the_failure_budget(self):
    scripts = [('run_script', {'script': f'return {i}', 'effect': 'read',
                               'summary': f'Attempt {i}'})
               for i in range(5)]
    agent = self._agent(task_agent.MODE_SCRIPTS, *scripts)
    await agent.do_task('List tabs, then pick one')
    self.assertEqual(len(self.runner.calls), 5)

  async def test_screen_and_scripts_rules_cover_misheard_names(self):
    agent = self._agent(task_agent.MODE_SCRIPTS)
    await agent.do_task('Switch to the jet ski tab')
    text = str(self.llm.requests[0].config.system_instruction)
    self.assertIn('speech recognition', text)
    self.assertIn('never a substitute', text)

  async def test_scripts_mode_uses_the_task_model(self):
    agent = task_agent.TaskAgent(
        mode=task_agent.MODE_SCRIPTS, store=self.store,
        confirmer=_Confirmer(True),
        tools=general_tools.GeneralTools(self.library, runner=self.runner),
        skill_library=self.library)
    self.store.set('screen_model', 'gemini-4-flash')
    self.assertEqual(agent.model_name(), 'gemini-4-flash')


@unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
class PruneScreenshotsTest(unittest.TestCase):

  def _screenshot_turn(self, i):
    return types.Content(role='user', parts=[types.Part(
        function_response=types.FunctionResponse(
            name='click', response={'step': i},
            parts=[types.FunctionResponsePart.from_bytes(
                data=_PNG, mime_type='image/png')]))])

  def test_keeps_newest_and_leaves_originals(self):
    contents = [types.Content(role='user', parts=[types.Part(text='task')])]
    contents += [self._screenshot_turn(i) for i in range(5)]
    pruned, dropped = task_agent.prune_screenshots(contents, keep=3)
    self.assertEqual(dropped, 2)
    images = [bool(c.parts[0].function_response.parts) for c in pruned[1:]]
    self.assertEqual(images, [False, False, True, True, True])
    self.assertEqual(pruned[1].parts[0].function_response.response,
                     {'step': 0, 'screenshot': 'omitted (older step)'})
    # The session's own history is untouched.
    self.assertTrue(contents[1].parts[0].function_response.parts)

  def test_task_screenshots_count_too(self):
    task = types.Content(role='user', parts=[
        types.Part(text='task'),
        types.Part.from_bytes(data=_PNG, mime_type='image/png')])
    contents = [task] + [self._screenshot_turn(i) for i in range(3)]
    pruned, dropped = task_agent.prune_screenshots(contents, keep=3)
    self.assertEqual(dropped, 1)
    self.assertEqual(pruned[0].parts[1].text, '(earlier screenshot omitted)')
    self.assertTrue(contents[0].parts[1].inline_data)


@unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
class ShrinkOldOutputsTest(unittest.TestCase):

  def test_old_outputs_are_cut_newest_kept(self):
    big = 'x' * 5000

    def result(name):
      return types.Content(role='user', parts=[types.Part(
          function_response=types.FunctionResponse(
              name=name, response={'result': {'ok': True, 'output': big}}))])

    contents = [result('old'), result('new')]
    shrunk = task_agent.shrink_old_outputs(contents, limit=100)
    old = shrunk[0].parts[0].function_response.response['result']['output']
    new = shrunk[1].parts[0].function_response.response['result']['output']
    self.assertEqual(len(new), 5000)
    self.assertTrue(old.startswith('x' * 100))
    self.assertIn('(5000 chars)', old)
    # Originals untouched.
    self.assertEqual(
        len(contents[0].parts[0].function_response.response['result'][
            'output']), 5000)


@unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
class TrimOldTasksTest(unittest.TestCase):

  def test_keeps_last_tasks(self):
    def task(i):
      return types.Content(role='user', parts=[types.Part(
          text=f'Now: 2026-12-16T09:00 (Wednesday).\nTask: t{i}')])

    def reply(i):
      return types.Content(role='model', parts=[types.Part(text=f'r{i}')])

    contents = [c for i in range(4) for c in (task(i), reply(i))]
    trimmed, dropped = task_agent.trim_old_tasks(contents, keep=2)
    self.assertEqual(dropped, 4)
    self.assertEqual([c.parts[0].text[-2:] for c in trimmed],
                     ['t2', 'r2', 't3', 'r3'])
    same, none = task_agent.trim_old_tasks(contents[:4], keep=2)
    self.assertEqual((len(same), none), (4, 0))


class ConstructionTest(unittest.TestCase):

  @unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
  def test_mode_requirements(self):
    store = preferences.PreferenceStore(
        preferences.Preferences('ask', 'v', 'w'),
        pathlib.Path(tempfile.mkdtemp()) / 's.json')
    with self.assertRaises(ValueError):
      task_agent.TaskAgent(mode='nope', store=store, confirmer=_Confirmer(True))
    with self.assertRaises(ValueError):
      task_agent.TaskAgent(mode=task_agent.MODE_SCREEN, store=store,
                         confirmer=_Confirmer(True))
    with self.assertRaises(ValueError):
      task_agent.TaskAgent(mode=task_agent.MODE_SCRIPTS, store=store,
                         confirmer=_Confirmer(True))

  @unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
  def test_result_preview(self):
    preview = task_agent._result_preview  # pylint: disable=protected-access
    self.assertEqual(preview({'ok': False, 'error': 'boom\nline'}),
                     'ERROR boom line')
    self.assertTrue(preview({'ok': True, 'output': 'hi'}).startswith('ok '))
    self.assertIn('<screenshot>', preview({'image': {'data': 'x' * 999}}))
    self.assertLessEqual(len(preview({'output': 'y' * 999})), 160)

  @unittest.skipUnless(HAVE_ADK, 'google-adk not installed')
  def test_captions(self):
    self.assertEqual(task_agent.action_caption('click_at', {'x': 1}),
                     'Clicking')
    self.assertEqual(
        task_agent.action_caption('hotkey', {'keys': ['Meta', 't']}),
        'Pressing Meta+t')
    self.assertEqual(task_agent.action_caption('mystery', {}), 'Working on it')


if __name__ == '__main__':
  unittest.main()
