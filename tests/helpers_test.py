"""Tests for confirmation prompts, key mapping and audio levels."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import array
import asyncio
import unittest

from opendiveadk import audio
from opendiveadk import confirmation
from opendiveadk import keys


class UiConfirmerTest(unittest.IsolatedAsyncioTestCase):

  async def _confirmer(self, timeout_s=5.0):
    self.shown = []
    self.hidden = []
    return confirmation.UiConfirmer(
        show_prompt=self.shown.append,
        hide_prompt=self.hidden.append,
        timeout_s=timeout_s,
    )

  async def test_approve(self):
    confirmer = await self._confirmer()
    with self.assertLogs(level='INFO') as logs:
      task = asyncio.create_task(confirmer.request('Send', 'hi\nmore'))
      await asyncio.sleep(0)
    self.assertTrue(any('Approval card: Send | hi' in line
                        for line in logs.output))
    await asyncio.sleep(0)
    confirmer.resolve(self.shown[0].prompt_id, True)
    self.assertTrue(await task)
    self.assertEqual(self.hidden, [self.shown[0].prompt_id])

  async def test_deny_all(self):
    confirmer = await self._confirmer()
    task = asyncio.create_task(confirmer.request('Send', 'hi'))
    await asyncio.sleep(0)
    confirmer.deny_all()
    self.assertFalse(await task)

  async def test_timeout_denies(self):
    confirmer = await self._confirmer(timeout_s=0.01)
    self.assertFalse(await confirmer.request('Send', 'hi'))
    self.assertEqual(len(self.hidden), 1)

  async def test_unknown_id_is_ignored(self):
    confirmer = await self._confirmer(timeout_s=0.05)
    task = asyncio.create_task(confirmer.request('Send', 'hi'))
    await asyncio.sleep(0)
    confirmer.resolve('confirm-999', True)
    self.assertFalse(await task)

  async def test_auto_deny(self):
    self.assertFalse(
        await confirmation.AutoDenyConfirmer().request('Send', 'hi')
    )


class KeysTest(unittest.TestCase):

  def test_control_shortcut_becomes_command(self):
    self.assertEqual(keys.to_pyautogui_keys(['Control', 'C']),
                     ['command', 'c'])

  def test_plus_string(self):
    self.assertEqual(keys.to_pyautogui_keys(['control+v']), ['command', 'v'])

  def test_non_shortcut_control_kept(self):
    self.assertEqual(keys.to_pyautogui_keys(['Control', 'ArrowLeft']),
                     ['ctrl', 'left'])

  def test_aliases(self):
    self.assertEqual(keys.to_pyautogui_keys(['Meta', 'Shift', 'Tab']),
                     ['command', 'shift', 'tab'])
    self.assertEqual(keys.to_pyautogui_keys(['Enter']), ['enter'])

  def test_single_plus_key(self):
    self.assertEqual(keys.to_pyautogui_keys(['+']), ['+'])


class RmsLevelTest(unittest.TestCase):

  def test_silence(self):
    self.assertEqual(audio.rms_level(b'\x00\x00' * 100), 0.0)

  def test_empty_and_odd_length(self):
    self.assertEqual(audio.rms_level(b''), 0.0)
    self.assertEqual(audio.rms_level(b'\x01'), 0.0)

  def test_loud_is_clamped(self):
    loud = array.array('h', [32767, -32767] * 50).tobytes()
    self.assertEqual(audio.rms_level(loud), 1.0)

  def test_quiet_is_between(self):
    quiet = array.array('h', [1000, -1000] * 50).tobytes()
    self.assertAlmostEqual(audio.rms_level(quiet), 1000 / 32768 * 4, places=3)


if __name__ == '__main__':
  unittest.main()
