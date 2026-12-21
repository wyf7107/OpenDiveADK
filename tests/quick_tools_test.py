"""Tests for the voice agent's quick tools, with all commands faked."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import datetime
import subprocess
import unittest

from opendiveadk import quick_tools


class _FakeRunner:

  def __init__(self, stdout='', returncode=0, stderr=''):
    self.calls = []
    self._stdout = stdout
    self._returncode = returncode
    self._stderr = stderr

  def __call__(self, args):
    self.calls.append(list(args))
    return subprocess.CompletedProcess(
        args, self._returncode, self._stdout, self._stderr
    )


_NOW = datetime.datetime(
    2026, 12, 16, 9, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=-8))
)


def _tools(runner):
  return quick_tools.QuickTools(runner=runner, now=lambda: _NOW)


class QuickToolsTest(unittest.IsolatedAsyncioTestCase):

  async def test_open_app(self):
    runner = _FakeRunner()
    result = await _tools(runner).open_app('Safari')
    self.assertEqual(runner.calls, [['open', '-a', 'Safari']])
    self.assertTrue(result['ok'])

  async def test_command_failure_reports_stderr(self):
    runner = _FakeRunner(returncode=1, stderr='Unable to find application')
    result = await _tools(runner).open_app('Nope')
    self.assertFalse(result['ok'])
    self.assertEqual(result['error'], 'Unable to find application')

  async def test_get_current_time(self):
    result = await _tools(_FakeRunner()).get_current_time()
    self.assertEqual(result['local_time'], '2026-12-16T09:30-08:00')
    self.assertEqual(result['weekday'], 'Wednesday')

  async def test_quit_app_passes_name_as_argv(self):
    runner = _FakeRunner()
    await _tools(runner).quit_app('Notes')
    self.assertEqual(runner.calls[0][3:], ['Notes'])
    self.assertNotIn('Notes', runner.calls[0][2])

  async def test_list_running_apps(self):
    result = await _tools(_FakeRunner(stdout='Finder\nSafari\n')).list_running_apps()
    self.assertEqual(result['apps'], ['Finder', 'Safari'])

  async def test_open_url_rejects_non_http(self):
    runner = _FakeRunner()
    result = await _tools(runner).open_url('file:///etc/passwd')
    self.assertFalse(result['ok'])
    self.assertEqual(runner.calls, [])

  async def test_set_volume_clamps(self):
    runner = _FakeRunner()
    await _tools(runner).set_volume(150)
    self.assertEqual(runner.calls[0][3:], ['100'])

  async def test_search_files_limits_results(self):
    runner = _FakeRunner(
        stdout='\n'.join(f'/Users/me/f{i}.pdf' for i in range(40))
    )
    result = await _tools(runner).search_files('f')
    self.assertEqual(len(result['paths']), 25)
    self.assertEqual(result['total_matches'], 40)

  async def test_missing_command(self):
    def runner(args):
      raise FileNotFoundError(args[0])

    result = await _tools(runner).search_files('x')
    self.assertFalse(result['ok'])
    self.assertIn('mdfind', result['error'])

  def test_quick_tools_only(self):
    names = [tool.__name__ for tool in _tools(_FakeRunner()).all_tools()]
    self.assertEqual(
        names,
        ['get_current_time', 'open_app', 'quit_app', 'list_running_apps',
         'open_url', 'search_files', 'set_volume'],
    )
    for tool in _tools(_FakeRunner()).all_tools():
      self.assertTrue(tool.__doc__, tool.__name__)


if __name__ == '__main__':
  unittest.main()
