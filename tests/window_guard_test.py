"""Tests for keeping the bot window out of the way of clicks."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import unittest

from opendiveadk import window_guard


class WindowGuardTest(unittest.TestCase):

  def setUp(self):
    super().setUp()
    self.events = []
    self.guard = window_guard.WindowGuard(
        get_rect=lambda: window_guard.Rect(1200, 600, 250, 320),
        hide=lambda: self.events.append('hide'),
        show=lambda: self.events.append('show'),
    )

  def test_hides_only_for_points_under_the_window(self):
    with self.guard.clear((1300, 700)) as hidden:
      self.assertTrue(hidden)
      self.assertEqual(self.events, ['hide'])
    self.assertEqual(self.events, ['hide', 'show'])
    self.events.clear()
    with self.guard.clear((100, 100)) as hidden:
      self.assertFalse(hidden)
    self.assertEqual(self.events, [])

  def test_margin_and_drag_destination(self):
    self.assertTrue(self.guard.covers(1196, 600))  # Within the margin.
    self.assertFalse(self.guard.covers(1180, 600))
    with self.guard.clear((10, 10), (1450, 900)) as hidden:
      self.assertTrue(hidden)

  def test_shown_again_after_an_error(self):
    with self.assertRaises(RuntimeError):
      with self.guard.clear((1300, 700)):
        raise RuntimeError('click failed')
    self.assertEqual(self.events, ['hide', 'show'])

  def test_no_window_is_a_no_op(self):
    guard = window_guard.WindowGuard()
    with guard.clear((1, 1)) as hidden:
      self.assertFalse(hidden)

  def test_broken_rect_does_not_break_clicks(self):
    def broken():
      raise RuntimeError('window gone')

    guard = window_guard.WindowGuard(get_rect=broken)
    self.assertFalse(guard.covers(1, 1))


if __name__ == '__main__':
  unittest.main()
