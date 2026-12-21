"""Tests for the general tools, preferences, skills and model listing."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import json
import pathlib
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from opendiveadk import general_tools
from opendiveadk import platforms
from opendiveadk import models
from opendiveadk import preferences
from opendiveadk import skills


class _FakeRunner:
  """Returns scripted outputs in order and records each command."""

  def __init__(self, *outputs, returncode=0):
    self.calls = []
    self._outputs = list(outputs)
    self._returncode = returncode

  def __call__(self, args, timeout=None):
    del timeout
    self.calls.append(list(args))
    stdout = self._outputs.pop(0) if self._outputs else ''
    return subprocess.CompletedProcess(args, self._returncode, stdout, 'boom')


_SDEF = """<?xml version="1.0"?>
<dictionary>
  <suite name="Chromium Suite">
    <command name="reload" description="Reload a tab."/>
    <class name="tab" description="A browser tab.">
      <property name="URL"/><property name="title"/>
      <responds-to command="reload"/>
    </class>
    <class name="window" description="A window.">
      <element type="tab"/>
    </class>
  </suite>
</dictionary>"""


class GeneralToolsTest(unittest.IsolatedAsyncioTestCase):

  def setUp(self):
    super().setUp()
    self.temp = tempfile.TemporaryDirectory()
    self.library = skills.SkillLibrary(pathlib.Path(self.temp.name))

  def tearDown(self):
    self.temp.cleanup()
    super().tearDown()

  def _tools(self, runner, screen_runner=None):
    return general_tools.GeneralTools(
        self.library, runner=runner, screen_runner=screen_runner
    )

  async def test_specs_and_functions_match(self):
    tools = self._tools(_FakeRunner())
    names = [spec['name'] for spec in tools.specs()]
    self.assertEqual(sorted(names), sorted(tools.functions()))
    self.assertNotIn('use_screen', names)
    self.assertIn('run_script', names)
    for spec in tools.specs():
      self.assertEqual(spec['parameters']['type'], 'object')
      self.assertTrue(spec['description'])

  async def test_use_screen_listed_when_enabled(self):
    async def screen(task):
      return f'did {task}'

    tools = self._tools(_FakeRunner(), screen_runner=screen)
    self.assertIn('use_screen', tools.functions())
    result = await tools.functions()['use_screen'](
        {'task': 'click OK', 'effect': 'change', 'summary': 's'}
    )
    self.assertEqual(result, {'ok': True, 'report': 'did click OK'})

  async def test_run_script_applescript_with_argv(self):
    runner = _FakeRunner('done')
    result = await self._tools(runner).functions()['run_script']({
        'script': 'on run argv\nreturn item 1 of argv\nend run',
        'args': ['Lunch "x"'],
        'effect': 'read',
        'summary': 's',
    })
    self.assertEqual(runner.calls[0][0:2], ['osascript', '-e'])
    self.assertEqual(runner.calls[0][-1], 'Lunch "x"')
    self.assertEqual(result, {'ok': True, 'output': 'done'})

  async def test_activate_is_backed_by_open_a(self):
    runner = _FakeRunner('', '')
    result = await self._tools(runner).functions()['run_script']({
        'script': 'tell application "Google Chrome"\n activate\n'
                  ' set active tab index of front window to 3\nend tell',
        'effect': 'change', 'summary': 'Switch to Chrome'})
    self.assertEqual(runner.calls[1], ['open', '-a', 'Google Chrome'])
    self.assertEqual(result['brought_to_front'], 'Google Chrome')

  async def test_no_open_without_activate_or_on_failure(self):
    runner = _FakeRunner('x')
    await self._tools(runner).functions()['run_script']({
        'script': 'tell application "Notes" to get name of every note',
        'effect': 'read', 'summary': 's'})
    self.assertEqual(len(runner.calls), 1)
    failing = _FakeRunner('', returncode=1)
    await self._tools(failing).functions()['run_script']({
        'script': 'tell application "Safari" to activate',
        'effect': 'change', 'summary': 's'})
    self.assertEqual(len(failing.calls), 1)

  def test_activated_app(self):
    self.assertEqual(platforms.get('macos').activated_app(
        'tell application "System Events" to keystroke "a"\n'
        'tell application "Terminal" to activate'), 'Terminal')
    self.assertEqual(platforms.get('macos').activated_app(
        "Application('Safari').activate()"), 'Safari')
    self.assertIsNone(platforms.get('macos').activated_app(
        'tell application "Safari" to get URL of front document'))

  async def test_run_script_jxa(self):
    runner = _FakeRunner()
    await self._tools(runner).functions()['run_script'](
        {'script': 'function run(argv){}', 'language': 'javascript',
         'effect': 'read', 'summary': 's'}
    )
    self.assertEqual(runner.calls[0][:3], ['osascript', '-l', 'JavaScript'])

  async def test_bad_arguments_are_reported_not_raised(self):
    result = await self._tools(_FakeRunner()).functions()['run_script'](
        {'nope': 1}
    )
    self.assertFalse(result['ok'])
    self.assertIn('Bad arguments', result['error'])

  async def test_app_dictionary(self):
    runner = _FakeRunner('/Applications/Google Chrome.app/', _SDEF)
    result = await self._tools(runner).functions()['app_dictionary'](
        {'app_name': 'Google Chrome', 'search': 'URL'}
    )
    self.assertTrue(result['ok'])
    self.assertIn('class tab', result['dictionary'])
    self.assertNotIn('class window', result['dictionary'])
    self.assertEqual(runner.calls[1], ['sdef', '/Applications/Google Chrome.app/'])

  async def test_app_without_dictionary(self):
    runner = _FakeRunner('/Applications/Slack.app/', '')
    result = await self._tools(runner).functions()['app_dictionary'](
        {'app_name': 'Slack'}
    )
    self.assertFalse(result['ok'])
    self.assertIn('menus', result['error'])

  async def test_menus(self):
    runner = _FakeRunner('File > New Tab\nFile > New Window\n')
    tools = self._tools(runner).functions()
    listed = await tools['list_menu_items']({'app_name': 'Google Chrome'})
    self.assertEqual(listed['menu_items'], ['File > New Tab', 'File > New Window'])
    await tools['click_menu_item']({
        'app_name': 'Google Chrome', 'path': ['File', 'New Tab'],
        'effect': 'change', 'summary': 's'})
    self.assertEqual(runner.calls[1][3:], ['Google Chrome', 'File', 'New Tab'])
    bad = await tools['click_menu_item']({
        'app_name': 'X', 'path': ['File'], 'effect': 'change', 'summary': 's'})
    self.assertFalse(bad['ok'])

  async def test_read_and_press_ui(self):
    runner = _FakeRunner('AXButton\tNew Event\t\nAXTextField\tSearch\thello\n')
    tools = self._tools(runner).functions()
    read = await tools['read_ui']({'app_name': 'Calendar'})
    self.assertEqual(read['controls'][1],
                     {'role': 'AXTextField', 'name': 'Search', 'value': 'hello'})
    await tools['press_ui']({'app_name': 'Calendar', 'role': 'AXButton',
                             'name': 'New Event', 'effect': 'change',
                             'summary': 's'})
    self.assertEqual(runner.calls[1][3:],
                     ['Calendar', 'press', 'AXButton', 'New Event', '', '0'])

  async def test_press_shortcut(self):
    runner = _FakeRunner()
    tools = self._tools(runner).functions()
    await tools['press_shortcut']({'key': 'T', 'modifiers': ['cmd'],
                                   'app_name': 'Google Chrome',
                                   'effect': 'change', 'summary': 's'})
    self.assertEqual(runner.calls[0][3:], ['Google Chrome', 't', '0', 'command'])
    await tools['press_shortcut']({'key': 'Tab', 'modifiers': ['ctrl'],
                                   'effect': 'change', 'summary': 's'})
    self.assertEqual(runner.calls[1][3:], ['', '48', '1', 'control'])
    bad = await tools['press_shortcut']({'key': 'F13', 'effect': 'change',
                                         'summary': 's'})
    self.assertFalse(bad['ok'])

  async def test_run_shell(self):
    runner = _FakeRunner('a\nb')
    await self._tools(runner).functions()['run_shell'](
        {'command': 'ls', 'effect': 'read', 'summary': 's'})
    self.assertEqual(runner.calls[0], ['/bin/zsh', '-c', 'ls'])

  async def test_open_url_validates(self):
    runner = _FakeRunner()
    tools = self._tools(runner).functions()
    self.assertFalse((await tools['open_url']({'url': 'javascript:x'}))['ok'])
    await tools['open_url']({'url': 'https://a.com', 'browser': 'Safari'})
    self.assertEqual(runner.calls, [['open', '-a', 'Safari', 'https://a.com']])

  async def test_output_is_truncated(self):
    runner = _FakeRunner('x' * 20000)
    result = await self._tools(runner).functions()['run_shell'](
        {'command': 'yes', 'effect': 'read', 'summary': 's'})
    self.assertLess(len(result['output']), 9000)

  async def test_permission_errors_get_hints(self):
    cases = {
        'execution error: Not authorized to send Apple events to Google'
        ' Chrome. (-1743)': 'Automation',
        'System Events got an error: osascript is not allowed to send'
        ' keystrokes. (1002)': 'Accessibility',
        'System Events got an error: osascript is not allowed assistive'
        ' access. (-1719)': 'Accessibility',
    }
    for stderr, setting in cases.items():
      def failing(args, timeout=None, stderr=stderr):
        del timeout
        return subprocess.CompletedProcess(args, 1, '', stderr)

      result = await self._tools(failing).functions()['press_shortcut'](
          {'key': 't', 'modifiers': ['command'], 'effect': 'change',
           'summary': 's'})
      self.assertIn(setting, result['hint'], stderr)
    plain = await self._tools(_FakeRunner(returncode=1)).functions()[
        'run_shell'](
            {'command': 'false', 'effect': 'read', 'summary': 's'})
    self.assertNotIn('hint', plain)

  async def test_mislabelled_script_runs_in_its_real_language(self):
    runner = _FakeRunner('', '')
    tools = self._tools(runner).functions()
    await tools['run_script']({
        'script': 'tell application "Google Chrome" to get title of tabs'
                  ' of front window',
        'language': 'javascript', 'effect': 'read', 'summary': 's'})
    self.assertEqual(runner.calls[0][:2], ['osascript', '-e'])
    await tools['run_script']({
        'script': "const chrome = Application('Google Chrome');\n"
                  'chrome.windows[0].tabs.length;',
        'language': 'applescript', 'effect': 'read', 'summary': 's'})
    self.assertEqual(runner.calls[1][:3], ['osascript', '-l', 'JavaScript'])

  def test_script_language_keeps_label_when_unclear(self):
    self.assertEqual(platforms.get('macos').detect_language('1 + 1', 'javascript'),
                     'javascript')
    self.assertEqual(platforms.get('macos').detect_language('1 + 1', 'applescript'),
                     'applescript')

  async def test_switched_off_and_invalid_scripts_get_hints(self):
    for stderr, words in {
        'Google Chrome got an error: Executing JavaScript through'
        ' AppleScript is turned off.': 'Do not retry',
        "execution error: Error: Error: Can't convert types. (-1700)":
            'invalid',
    }.items():
      def failing(args, timeout=None, stderr=stderr):
        del timeout
        return subprocess.CompletedProcess(args, 1, '', stderr)

      result = await self._tools(failing).functions()['run_script'](
          {'script': 'tell application "X" to get y', 'effect': 'read',
           'summary': 's'})
      self.assertIn(words, result['hint'], stderr)

  async def test_shell_has_a_short_time_limit(self):
    seen = []

    def runner(args, timeout=None):
      seen.append(timeout)
      raise subprocess.TimeoutExpired(args, timeout)

    result = await self._tools(runner).functions()['run_shell'](
        {'command': 'find / -name x', 'effect': 'read', 'summary': 's'})
    self.assertEqual(seen, [general_tools._SHELL_TIMEOUT_S])  # pylint: disable=protected-access
    self.assertIn('whole disk', result['hint'])

  async def test_timeout(self):
    def runner(args, timeout=None):
      raise subprocess.TimeoutExpired(args, timeout)

    result = await self._tools(runner).functions()['run_shell'](
        {'command': 'sleep 99', 'effect': 'read', 'summary': 's'})
    self.assertFalse(result['ok'])
    self.assertIn('Timed out', result['error'])

  async def test_save_skill(self):
    tools = self._tools(_FakeRunner()).functions()
    saved = await tools['save_skill'](
        {'name': 'chrome-close-tab', 'description': 'Close the tab.',
         'content': 'press_shortcut w command'})
    self.assertTrue(saved['ok'])
    self.assertIn('chrome-close-tab', [s.name for s in self.library.all()])
    bad = await tools['save_skill'](
        {'name': 'Bad Name', 'description': 'x', 'content': 'y'})
    self.assertFalse(bad['ok'])


class SkillLibraryTest(unittest.TestCase):

  def test_builtins_present_and_protected(self):
    with tempfile.TemporaryDirectory() as directory:
      library = skills.SkillLibrary(pathlib.Path(directory))
      names = [s.name for s in library.all()]
      self.assertIn('calendar-delete-event', names)
      self.assertIn('browser-new-tab', names)
      self.assertIn('terminal-copy-last-lines', names)
      with self.assertRaises(ValueError):
        library.save('calendar-add-event', 'x', 'y')

  def test_saved_skill_round_trip_and_bad_files_skipped(self):
    with tempfile.TemporaryDirectory() as directory:
      path = pathlib.Path(directory)
      (path / 'broken.json').write_text('{nope', encoding='utf-8')
      library = skills.SkillLibrary(path)
      library.save('music-pause', 'Pause Music.', 'run_script ...')
      saved = [s for s in library.all() if not s.builtin]
      self.assertEqual([s.name for s in saved], ['music-pause'])


class PreferenceStoreTest(unittest.TestCase):

  def test_fixed_settings_are_turbo_auto_native_minimal(self):
    self.assertEqual(preferences.FIXED, {
        'approval_mode': preferences.APPROVAL_TURBO,
        'action_mode': preferences.ACTION_AUTO,
        'worker_engine': preferences.ENGINE_NATIVE,
        'thinking': preferences.THINKING_FAST,
    })
    with tempfile.TemporaryDirectory() as directory:
      path = pathlib.Path(directory) / 'settings.json'
      path.write_text(json.dumps({'approval_mode': 'ask',
                                  'thinking': 'deep'}))
      store = preferences.PreferenceStore(self._defaults(), path)
      for key, value in preferences.FIXED.items():  # What app.py does.
        store.set(key, value)
      prefs = store.get()
      self.assertEqual(prefs.approval_mode, 'turbo')
      self.assertEqual(prefs.thinking, 'fast')

  def _defaults(self):
    return preferences.Preferences('ask', 'voice-a', 'worker-a')

  def test_set_persists_and_notifies(self):
    with tempfile.TemporaryDirectory() as directory:
      path = pathlib.Path(directory) / 'settings.json'
      store = preferences.PreferenceStore(self._defaults(), path)
      changes = []
      store.subscribe(lambda prefs, key: changes.append((key, prefs)))
      store.set('approval_mode', 'turbo')
      store.set('approval_mode', 'turbo')  # Unchanged: no second event.
      self.assertEqual(len(changes), 1)
      self.assertEqual(json.loads(path.read_text())['approval_mode'], 'turbo')
      reloaded = preferences.PreferenceStore(self._defaults(), path)
      self.assertEqual(reloaded.get().approval_mode, 'turbo')

  def test_rejects_bad_values(self):
    with tempfile.TemporaryDirectory() as directory:
      store = preferences.PreferenceStore(
          self._defaults(), pathlib.Path(directory) / 's.json')
      with self.assertRaises(ValueError):
        store.set('approval_mode', 'yolo')
      with self.assertRaises(ValueError):
        store.set('nope', 'x')
      with self.assertRaises(ValueError):
        store.set('worker_model', ' ')

  def test_corrupt_file_uses_defaults(self):
    with tempfile.TemporaryDirectory() as directory:
      path = pathlib.Path(directory) / 'settings.json'
      path.write_text('{"approval_mode": "yolo", "voice_model": 3}')
      store = preferences.PreferenceStore(self._defaults(), path)
      self.assertEqual(store.get(), self._defaults())


class ThinkingTest(unittest.TestCase):

  def setUp(self):
    super().setUp()
    from opendiveadk import worker_common  # pylint: disable=g-import-not-at-top

    self.wc = worker_common
    self.temp = tempfile.TemporaryDirectory()
    self.path = pathlib.Path(self.temp.name) / 'rejections.json'
    patcher = mock.patch.object(
        worker_common, '_rejections_path', return_value=self.path)
    patcher.start()
    self.addCleanup(patcher.stop)
    self.addCleanup(self.temp.cleanup)
    worker_common.forget_rejections()
    self.addCleanup(worker_common.forget_rejections)

  def test_cheapest_first_then_falls_back_when_rejected(self):
    settings = self.wc.thinking_settings
    self.assertEqual(settings('fast', 'gemini-3.8-flash'),
                     {'thinking_level': 'MINIMAL'})
    self.wc.reject_thinking('gemini-3.8-flash', {'thinking_level': 'MINIMAL'})
    self.assertEqual(settings('fast', 'gemini-3.8-flash'),
                     {'thinking_level': 'LOW'})
    self.wc.reject_thinking('gemini-3.8-flash', {'thinking_level': 'LOW'})
    self.assertIsNone(settings('fast', 'gemini-3.8-flash'))
    # Other models are unaffected.
    self.assertEqual(settings('fast', 'gemini-4-neon'),
                     {'thinking_level': 'MINIMAL'})
    self.assertEqual(settings('balanced', 'gemini-4-neon'),
                     {'thinking_level': 'LOW'})
    self.assertEqual(settings('deep', 'gemini-4-neon'),
                     {'thinking_level': 'HIGH'})
    self.assertIsNone(settings('default', 'gemini-4-neon'))

  def test_rejections_are_saved_and_reloaded(self):
    self.wc.reject_thinking('gemini-3.8-flash', {'thinking_level': 'MINIMAL'})
    self.assertIn('MINIMAL', self.path.read_text())
    self.wc._rejected = None  # pylint: disable=protected-access
    self.assertEqual(self.wc.thinking_settings('fast', 'gemini-3.8-flash'),
                     {'thinking_level': 'LOW'})

  def test_gemini_2_budgets(self):
    settings = self.wc.thinking_settings
    self.assertEqual(settings('fast', 'gemini-2.5-pro'),
                     {'thinking_budget': 0})
    self.wc.reject_thinking('gemini-2.5-pro', {'thinking_budget': 0})
    self.assertEqual(settings('fast', 'gemini-2.5-pro'),
                     {'thinking_budget': 128})
    self.assertIsNone(settings('deep', 'gemini-2.5-flash'))

  def test_thinking_rejection_detection(self):
    message = ("400 INVALID_ARGUMENT. {'error': {'code': 400, 'message': "
               "'Thinking level MINIMAL is not supported for this model.'}}")
    self.assertTrue(self.wc.is_thinking_rejection(message))
    try:
      try:
        raise ValueError(message)
      except ValueError as inner:
        raise RuntimeError('Dynamic node failed') from inner
    except RuntimeError as wrapped:
      self.assertTrue(self.wc.is_thinking_rejection(wrapped))
    self.assertFalse(self.wc.is_thinking_rejection('503 UNAVAILABLE'))
    self.assertFalse(self.wc.is_thinking_rejection(None))

  def test_preference_validation(self):
    with tempfile.TemporaryDirectory() as directory:
      store = preferences.PreferenceStore(
          preferences.Preferences('ask', 'v', 'w'),
          pathlib.Path(directory) / 's.json')
      self.assertEqual(store.get().thinking, 'fast')
      store.set('thinking', 'deep')
      with self.assertRaises(ValueError):
        store.set('thinking', 'extreme')


class ModelsTest(unittest.TestCase):

  def test_classify(self):
    def model(name, *actions):
      return types.SimpleNamespace(name=f'models/{name}',
                                   supported_actions=list(actions))

    choices = models.classify_models([
        model('gemini-3.8-live', 'bidiGenerateContent'),
        model('gemini-2.5-flash', 'generateContent', 'countTokens'),
        model('gemini-3.5-flash', 'generateContent'),
        model('gemini-4-pro', 'generateContent'),
        model('gemini-2.5-flash-native-audio', 'bidiGenerateContent',
              'generateContent'),
        model('gemini-embedding-001', 'embedContent', 'generateContent'),
        model('gemini-2.5-computer-use-preview', 'generateContent'),
        model('gemini-3-flash-image', 'generateContent'),
        model('imagen-4', 'predict'),
    ])
    self.assertEqual(choices.voice,
                     ('gemini-3.8-live', 'gemini-2.5-flash-native-audio'))
    self.assertEqual(choices.worker,
                     ('gemini-4-pro', 'gemini-3.5-flash', 'gemini-2.5-flash'))
    # Computer use is built into Gemini 3+; plus dedicated computer-use models.
    self.assertEqual(choices.screen, (
        'gemini-4-pro', 'gemini-3.5-flash', 'gemini-2.5-computer-use-preview'))

  def test_best_model_prefers_newest_flash(self):
    self.assertEqual(
        models.best_model(('gemini-4-pro', 'gemini-3.5-flash',
                           'gemini-4-flash', 'gemini-2.5-flash')),
        'gemini-4-flash')
    self.assertEqual(models.best_model(('gemini-4-pro', 'gemini-3-pro')),
                     'gemini-4-pro')
    self.assertIsNone(models.best_model(()))
    self.assertEqual(models.gemini_version('gemini-3.5-flash'), (3, 5))
    self.assertEqual(models.gemini_version('learnlm-2'), (0, 0))

  def test_with_current(self):
    self.assertEqual(models.with_current(('a', 'b'), 'c'), ['c', 'a', 'b'])
    self.assertEqual(models.with_current(('a', 'b'), 'b'), ['a', 'b'])


if __name__ == '__main__':
  unittest.main()
