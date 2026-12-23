"""Tests for live acts: screen streaming and the voice model's actions."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import asyncio
import io
import pathlib
import tempfile
import unittest
from unittest import mock

from opendiveadk import confirmation
from opendiveadk import preferences

try:
  from PIL import Image  # pylint: disable=g-import-not-at-top
  from opendiveadk import live_acts  # pylint: disable=g-import-not-at-top
  HAVE_PIL = True
except ImportError:
  HAVE_PIL = False


def _png(color) -> bytes:
  buffer = io.BytesIO()
  Image.new('RGB', (200, 120), color).save(buffer, format='PNG')
  return buffer.getvalue()


class _Confirmer(confirmation.Confirmer):

  def __init__(self, answer):
    self.answer = answer
    self.requests = []

  async def request(self, title, detail):
    self.requests.append(title)
    return self.answer


class _Computer:

  def __init__(self):
    self.calls = []

  async def screen_size(self):
    return (1441, 901)

  async def click_at(self, x, y, clicks=1, button='left'):
    self.calls.append(('click', x, y, clicks) if button == 'left'
                      else ('click', x, y, clicks, button))

  async def hover_at(self, x, y):
    self.calls.append(('hover', x, y))

  async def type_text_at(self, x, y, text, press_enter=True,
                         clear_before_typing=True):
    self.calls.append(('type_at', x, y, text, press_enter))

  async def drag_and_drop(self, x, y, destination_x, destination_y):
    self.calls.append(('drag', x, y, destination_x, destination_y))

  async def type_text(self, text, press_enter=False):
    self.calls.append(('type', text, press_enter))

  async def key_combination(self, keys):
    self.calls.append(('keys', tuple(keys)))

  async def scroll_at(self, x, y, direction, magnitude):
    self.calls.append(('scroll', x, y, direction))


@unittest.skipUnless(HAVE_PIL, 'Pillow not installed')
class ScreenStreamTest(unittest.IsolatedAsyncioTestCase):

  async def test_sends_only_changes_unless_pushed(self):
    screens = [_png('white')]
    frames = []

    async def capture():
      return screens[-1]

    stream = live_acts.ScreenStream(capture, frames.append)
    self.assertTrue(await stream.send_once(force=True))
    self.assertFalse(await stream.send_once())  # Same screen: nothing sent.
    self.assertTrue(await stream.send_once(force=True))  # After an action.
    screens.append(_png('black'))
    self.assertTrue(await stream.send_once())
    self.assertEqual(len(frames), 3)
    self.assertTrue(all(frame.startswith(b'\xff\xd8') for frame in frames))

  async def test_push_now_wakes_the_loop(self):
    frames = []

    async def capture():
      return _png('white')

    stream = live_acts.ScreenStream(capture, frames.append, interval_s=30)
    task = asyncio.create_task(stream.run())
    await asyncio.sleep(0.1)
    self.assertEqual(len(frames), 1)  # The first frame, at start.
    stream.push_now()
    await asyncio.sleep(0.1)
    task.cancel()
    self.assertEqual(len(frames), 2)


@unittest.skipUnless(HAVE_PIL, 'Pillow not installed')
class LiveActionsTest(unittest.IsolatedAsyncioTestCase):

  def setUp(self):
    super().setUp()
    self.temp = tempfile.TemporaryDirectory()
    self.store = preferences.PreferenceStore(
        preferences.Preferences('ask', 'v', 'w'),
        pathlib.Path(self.temp.name) / 's.json')
    self.computer = _Computer()
    self.scripts = []
    self.pushed = []

    async def run_script(args):
      self.scripts.append(args)
      return {'ok': True, 'output': 'done'}

    self.run_script = run_script
    patcher = mock.patch.object(live_acts, '_AFTER_ACTION_S', 0)
    patcher.start()
    self.addCleanup(patcher.stop)

  def tearDown(self):
    self.temp.cleanup()
    super().tearDown()

  def _actions(self, answer=True):
    self.confirmer = _Confirmer(answer)
    return live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=self.confirmer,
        run_script_tool=self.run_script,
        on_action=lambda: self.pushed.append(1))

  async def test_click_maps_the_grid_and_asks_once_in_ask_mode(self):
    actions = self._actions()
    await actions.click(500, 1000)
    await actions.click(0, 0, clicks=3)
    self.assertEqual(self.computer.calls,
                     [('click', 720, 900, 1), ('click', 0, 0, 3)])
    self.assertEqual(self.confirmer.requests, ['Use your mouse and keyboard?'])
    self.assertEqual(len(self.pushed), 2)  # A fresh frame after each.

  async def test_denied_screen_control_does_nothing(self):
    actions = self._actions(answer=False)
    result = await actions.type_text('hi')
    self.assertFalse(result['ok'])
    self.assertEqual(self.computer.calls, [])

  async def test_turbo_never_asks(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    actions = self._actions(answer=False)
    await actions.press_keys(['cmd', 't'])
    await actions.scroll('down')
    self.assertEqual(self.confirmer.requests, [])
    self.assertEqual(self.computer.calls[0], ('keys', ('cmd', 't')))
    self.assertEqual(self.computer.calls[1][3], 'down')

  async def test_scripts_follow_the_risk_rules(self):
    actions = self._actions(answer=False)
    read = await actions.run_script(
        'tell application "Google Chrome" to get title of tabs of window 1',
        'read', 'List tabs')
    self.assertTrue(read['ok'])
    self.assertEqual(self.confirmer.requests, [])
    sent = await actions.run_script(
        'tell application "Messages" to send "hi" to buddy "Sam"',
        'change', 'Send hi')
    self.assertFalse(sent['ok'])
    self.assertEqual(self.confirmer.requests, ['Approve: cannot be undone'])
    blocked = await actions.run_script(
        'do shell script "x" with administrator privileges', 'change', 'x')
    self.assertFalse(blocked['ok'])
    self.assertEqual(len(self.scripts), 1)

  async def test_scripts_and_app_switches_are_checked_on_screen_too(self):
    """A script that 'succeeds' without changing anything is not done."""
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)

    async def capture():
      return _png('white')  # The screen never changes.

    actions = live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=_Confirmer(True),
        run_script_tool=self.run_script, capture=capture)
    switched = await actions.run_script(
        'tell application "Google Chrome" to set active tab index of'
        ' window 1 to 2', 'change', 'Switch to the Gmail tab')
    self.assertTrue(switched['ok'])
    self.assertFalse(switched['screen_changed'])
    self.assertIn('Do not say it worked', switched['note'])
    read = await actions.run_script(
        'tell application "Google Chrome" to get title of tabs of window 1',
        'read', 'List tabs')
    self.assertNotIn('screen_changed', read)  # Reads change nothing.

  async def test_repeats_are_skipped_or_refused(self):
    """Same action twice: skipped if it worked, refused if it did nothing."""
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    screens = [_png('white')]
    flip = {'on': True}

    async def capture():
      return screens[-1]

    async def type_text(text, press_enter=False):
      self.computer.calls.append(('type', text, press_enter))
      screens.append(_png('black' if flip['on'] else 'white'))
      flip['on'] = not flip['on']

    self.computer.type_text = type_text
    actions = live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=_Confirmer(True),
        run_script_tool=self.run_script, capture=capture)
    await actions.type_text('hello')
    again = await actions.type_text('hello')  # A duplicate tool call.
    self.assertTrue(again['skipped'])
    self.assertEqual(len(self.computer.calls), 1)  # Not typed twice.

    await actions.click(400, 500)  # Fake click: the screen never changes.
    stuck = await actions.click(402, 503)  # Same spot, a few pixels off.
    self.assertFalse(stuck['ok'])
    self.assertIn('already done', stuck['error'])
    self.assertEqual(len(self.computer.calls), 2)

    await actions.press_keys(['down'])
    await actions.press_keys(['tab'])
    await actions.press_keys(['tab'])  # Keys repeat on purpose: not skipped.
    self.assertEqual(len(self.computer.calls), 5)

  async def test_one_model_points_by_coordinates(self):
    """Every pointer action takes 0-1000 frame coordinates: no other model."""
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    actions = self._actions()
    await actions.hover(500, 500)
    await actions.click(500, 500, button='right')
    await actions.drag(100, 200, 900, 200)
    await actions.type_at(400, 300, 'sam@example.com', press_enter=True)
    self.assertEqual(self.computer.calls, [
        ('hover', 720, 450),
        ('click', 720, 450, 1, 'right'),
        ('drag', 144, 180, 1296, 180),
        ('type_at', 576, 270, 'sam@example.com', True),
    ])
    names = [tool.__name__ for tool in actions.tools()]
    self.assertNotIn('click_on', names)
    self.assertIn('type_at', names)

  async def test_a_missed_click_says_so_and_how_to_retry(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    screens = [_png('white')]

    async def capture():
      return screens[-1]

    actions = live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=_Confirmer(True),
        run_script_tool=self.run_script, capture=capture)
    missed = await actions.click(25, 335)  # The fake screen never changes.
    self.assertFalse(missed['screen_changed'])
    self.assertIn('adjust the point', missed['note'])

    async def changing_click(x, y, clicks=1, button='left'):
      del x, y, clicks, button
      screens.append(_png('black'))

    self.computer.click_at = changing_click
    hit = await actions.click(60, 335)
    self.assertTrue(hit['screen_changed'])
    self.assertNotIn('note', hit)

  def test_tools_have_docs_for_the_model(self):
    for tool in self._actions().tools():
      self.assertTrue(tool.__doc__, tool.__name__)

  def test_parse_located_box(self):
    found, pt = live_acts.parse_located_box(
        '```json\n{"found": true, "box_2d": [400, 300, 500, 500]}\n```'
    )
    self.assertTrue(found)
    self.assertEqual(pt, (400.0, 450.0))
    self.assertEqual(live_acts.parse_located_box('{"found": false}'),
                     (False, None))

  @mock.patch('opendiveadk.live_acts.LOCATOR_MIN_DOWNSCALE', 0.0)
  async def test_screen_locator_grounds_target_and_blocks_missing(self):
    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    seen = []

    async def capture():
      return _png('white')

    async def locator(png, target):
      seen.append((len(png) > 0, target))
      if target == 'first chat row in WeChat':
        return (500.0, 500.0)
      return None

    actions = live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=_Confirmer(True),
        run_script_tool=self.run_script, capture=capture, locator=locator)
    # Voice model guessed off-target (412, 147), but locator grounds (500, 500).
    await actions.click(412, 147, target='first chat row in WeChat')
    self.assertEqual(self.computer.calls, [('click', 720, 450, 1)])
    self.assertEqual(seen, [(True, 'first chat row in WeChat')])

    # If the target is not visible on screen, do not blindly click Chrome.
    missing = await actions.click(412, 147, target='missing button')
    self.assertFalse(missing['ok'])
    self.assertIn('Could not find', missing['error'])
    self.assertEqual(len(self.computer.calls), 1)


  def _actions_with_locator(self, locator, computer=None):
    async def capture():
      return _png('white')

    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    return live_acts.LiveActions(
        computer=computer or self.computer, store=self.store,
        confirmer=_Confirmer(True), run_script_tool=self.run_script,
        capture=capture, locator=locator)

  async def test_locator_skipped_on_ordinary_screens(self):
    calls = []

    async def locator(image, target):
      calls.append(target)
      return (900.0, 900.0)

    actions = self._actions_with_locator(locator)  # 1441 px wide screen.
    await actions.click(500, 500, target='Send button')
    self.assertEqual(calls, [])
    self.assertEqual(self.computer.calls, [('click', 720, 450, 1)])

  async def test_locator_used_on_wide_screens_and_not_for_typing(self):
    calls = []

    class _Wide(_Computer):

      async def screen_size(self):
        return (5121, 2161)

    async def locator(image, target):
      calls.append(target)
      return (100.0, 100.0)

    wide = _Wide()
    actions = self._actions_with_locator(locator, wide)
    await actions.click(500, 500, target='second chat row')
    await actions.type_at(500, 900, 'hi', target='chat input box')
    self.assertEqual(calls, ['second chat row'])
    self.assertEqual(wide.calls[0], ('click', 512, 216, 1))
    self.assertEqual(wide.calls[1], ('type_at', 2560, 1944, 'hi', False))

  @mock.patch('opendiveadk.live_acts.LOCATOR_MIN_DOWNSCALE', 0.0)
  @mock.patch('opendiveadk.live_acts.LOCATOR_TIMEOUT_S', 0.05)
  async def test_slow_locator_falls_back_to_the_voice_models_point(self):
    async def locator(image, target):
      await asyncio.sleep(5)
      return (100.0, 100.0)

    actions = self._actions_with_locator(locator)
    result = await actions.click(500, 500, target='Send button')
    self.assertTrue(result.get('ok', True))
    self.assertEqual(self.computer.calls, [('click', 720, 450, 1)])

  def test_locator_uses_minimal_thinking_and_learns_rejections(self):
    from opendiveadk import worker_common  # pylint: disable=g-import-not-at-top

    worker_common.forget_rejections()
    seen = []

    class _Models:

      def generate_content(self, model, contents, config):
        level = (config.thinking_config.thinking_level
                 if config.thinking_config else None)
        seen.append((str(level), config.automatic_function_calling.disable,
                     contents[0].inline_data.mime_type))
        if 'MINIMAL' in str(level):
          raise ValueError('400 INVALID_ARGUMENT. Thinking level MINIMAL is'
                           ' not supported for this model.')
        return mock.Mock(text='{"found": true, "box_2d": [0, 0, 100, 200]}')

    fake_client = mock.Mock(models=_Models())
    with tempfile.TemporaryDirectory() as home, \
        mock.patch.object(preferences, 'APP_DIR', pathlib.Path(home)), \
        mock.patch('google.genai.Client', return_value=fake_client):
      locate = live_acts.make_screen_locator('KEY', lambda: 'gemini-9-flash')
      jpeg = b'\xff\xd8' + b'0' * 10
      point = asyncio.run(locate(jpeg, 'Send button'))
      self.assertEqual(point, (100.0, 50.0))
      asyncio.run(locate(jpeg, 'Send button'))
    worker_common.forget_rejections()
    self.assertIn('MINIMAL', seen[0][0])
    self.assertIn('LOW', seen[1][0])
    self.assertIn('LOW', seen[2][0])  # The rejection is remembered.
    self.assertEqual(len(seen), 3)
    self.assertTrue(all(disabled for _, disabled, _ in seen))
    self.assertEqual(seen[0][2], 'image/jpeg')

  async def test_switch_app_reports_the_window_in_front(self):
    import subprocess  # pylint: disable=g-import-not-at-top

    done = subprocess.CompletedProcess([], 0, 'in_front: Weixin - 微信\n', '')
    actions = self._actions_with_locator(None)
    with mock.patch('opendiveadk.platforms.run_command', return_value=done):
      result = await actions.switch_app('WeChat')
    self.assertEqual(result.get('in_front'), 'Weixin - 微信')
    failed = subprocess.CompletedProcess(
        [], 1, '', 'No open window matches "WeChat". Open windows: Weixin.')
    with mock.patch('opendiveadk.platforms.run_command', return_value=failed):
      result = await actions.switch_app('WeChat Desktop')
    self.assertFalse(result['ok'])
    self.assertIn('Open windows', result['error'])

  def test_crop_box_and_mapping_back(self):
    from opendiveadk import screenshots  # pylint: disable=g-import-not-at-top

    screen = (5120, 2160)
    # A small login window in the middle of an ultrawide screen.
    box = screenshots.crop_box((2400, 800, 320, 440), screen)
    self.assertAlmostEqual(box[0], (2400 - 24) / 5120)
    self.assertAlmostEqual(box[3], (800 + 440 + 24) / 2160)
    # Center of the crop maps to the center of the window on screen.
    x, y = live_acts.to_screen_grid((500.0, 500.0), box)
    self.assertAlmostEqual(x, (2400 + 160) / 5120 * 1000, delta=0.5)
    self.assertAlmostEqual(y, (800 + 220) / 2160 * 1000, delta=0.5)
    # No crop for unknown, tiny or nearly full-screen windows.
    full = (0.0, 0.0, 1.0, 1.0)
    self.assertEqual(screenshots.crop_box(None, screen), full)
    self.assertEqual(screenshots.crop_box((0, 0, 40, 40), screen), full)
    self.assertEqual(screenshots.crop_box((0, 0, 5120, 2100), screen), full)

  @mock.patch('opendiveadk.live_acts.LOCATOR_MIN_DOWNSCALE', 0.0)
  async def test_locator_on_a_cropped_window(self):
    async def locator(image, target):
      return (500.0, 500.0)  # Center of the cropped image.

    async def crop_capture():
      return b'img', (0.25, 0.5, 0.75, 1.0)

    self.store.set('approval_mode', preferences.APPROVAL_TURBO)
    actions = live_acts.LiveActions(
        computer=self.computer, store=self.store, confirmer=_Confirmer(True),
        run_script_tool=self.run_script, locator=locator,
        locator_capture=crop_capture)
    await actions.click(100, 100, target='Log In button')
    # Grid point (500, 750) on a 1441x901 screen.
    self.assertEqual(self.computer.calls, [('click', 720, 675, 1)])

  def test_detailed_jpeg_keeps_wide_screens_sharp(self):
    from opendiveadk import screenshots  # pylint: disable=g-import-not-at-top

    data = screenshots.detailed_jpeg(Image.new('RGB', (5120, 2160), 'white'))
    with Image.open(io.BytesIO(data)) as image:
      self.assertEqual(image.format, 'JPEG')
      self.assertEqual(image.size, (2560, 1080))


if __name__ == '__main__':
  unittest.main()
