"""Tests for microphone device selection, resampling, and preferences."""

import array
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from opendiveadk import audio
from opendiveadk import preferences


def _fake_sounddevice(devices, hostapis, default_hostapi=0):
  return types.SimpleNamespace(
      query_devices=lambda *args: devices,
      query_hostapis=lambda: hostapis,
      default=types.SimpleNamespace(hostapi=default_hostapi),
  )


class AudioDeviceTest(unittest.TestCase):

  def test_resolve_prefers_wasapi_over_mme_for_same_device_name(self):
    sd = _fake_sounddevice(
        devices=[
            {'name': 'Built-in Mic', 'max_input_channels': 2, 'hostapi': 0},
            {'name': 'AirPods Hands-Free', 'max_input_channels': 1, 'hostapi': 0},
            {'name': 'Speakers', 'max_input_channels': 0, 'hostapi': 1},
            {'name': 'AirPods Hands-Free', 'max_input_channels': 1, 'hostapi': 1},
        ],
        hostapis=[
            {'name': 'MME'},
            {'name': 'Windows WASAPI'},
        ],
        default_hostapi=0,
    )
    idx, label = audio.resolve_input_device('AirPods Hands-Free', sd)
    self.assertEqual(idx, 3)
    self.assertEqual(label, 'AirPods Hands-Free (Windows WASAPI)')

  def test_resolve_falls_back_to_default_when_device_disconnected(self):
    sd = _fake_sounddevice(
        devices=[
            {'name': 'Built-in Mic', 'max_input_channels': 2, 'hostapi': 0},
        ],
        hostapis=[{'name': 'Windows WASAPI'}],
    )
    idx, label = audio.resolve_input_device('Unplugged Earphones', sd)
    self.assertIsNone(idx)
    self.assertEqual(label, audio.DEFAULT_DEVICE)

  def test_list_input_devices_deduplicates_and_excludes_output_only(self):
    sd = _fake_sounddevice(
        devices=[
            {'name': 'Built-in Mic', 'max_input_channels': 2, 'hostapi': 0},
            {'name': 'Speakers', 'max_input_channels': 0, 'hostapi': 0},
            {'name': 'AirPods Hands-Free', 'max_input_channels': 1, 'hostapi': 0},
            {'name': 'AirPods Hands-Free', 'max_input_channels': 1, 'hostapi': 1},
        ],
        hostapis=[{'name': 'MME'}, {'name': 'Windows WASAPI'}],
    )
    with mock.patch.dict('sys.modules', {'sounddevice': sd}):
      names = audio.list_input_devices()
    self.assertEqual(names, ['default', 'Built-in Mic', 'AirPods Hands-Free'])

  def test_resample_pcm16_48k_to_16k(self):
    samples = array.array('h', [i * 100 for i in range(48)])
    resampled = audio.resample_pcm16(samples.tobytes(), 48000, 16000)
    out = array.array('h', resampled)
    self.assertEqual(len(out), 16)
    self.assertEqual(out[0], 0)
    self.assertEqual(out[1], 300)

  def test_input_device_preference_persists(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = pathlib.Path(tmp) / 'settings.json'
      store = preferences.PreferenceStore(
          preferences.Preferences('turbo', 'v', 'w'), path=path
      )
      self.assertEqual(store.get().input_device, preferences.DEFAULT_INPUT_DEVICE)
      store.set('input_device', 'Headset (Wireless Earphones)')
      reloaded = preferences.PreferenceStore(
          preferences.Preferences('turbo', 'v', 'w'), path=path
      )
      self.assertEqual(reloaded.get().input_device, 'Headset (Wireless Earphones)')

  def test_voice_name_preference_persists(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = pathlib.Path(tmp) / 'settings.json'
      store = preferences.PreferenceStore(
          preferences.Preferences('turbo', 'v', 'w'), path=path
      )
      self.assertEqual(store.get().voice_name, preferences.DEFAULT_VOICE_NAME)
      store.set('voice_name', 'Aoede')
      reloaded = preferences.PreferenceStore(
          preferences.Preferences('turbo', 'v', 'w'), path=path
      )
      self.assertEqual(reloaded.get().voice_name, 'Aoede')


if __name__ == '__main__':
  unittest.main()
