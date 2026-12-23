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

  def test_output_devices_listed_and_resolved(self):
    sd = _fake_sounddevice(
        devices=[
            {'name': 'Mic', 'max_input_channels': 1, 'max_output_channels': 0,
             'hostapi': 0},
            {'name': 'Speakers (Razer)', 'max_output_channels': 2,
             'hostapi': 0},
            {'name': 'Speakers (Razer)', 'max_output_channels': 2,
             'hostapi': 1},
        ],
        hostapis=[{'name': 'MME'}, {'name': 'Windows WASAPI'}],
    )
    with mock.patch.dict('sys.modules', {'sounddevice': sd}):
      self.assertEqual(audio.list_output_devices(),
                       ['default', 'Speakers (Razer)'])
    self.assertEqual(audio.resolve_output_device('Speakers (Razer)', sd),
                     (2, 'Speakers (Razer) (Windows WASAPI)'))
    self.assertEqual(audio.resolve_output_device('Gone', sd),
                     (None, audio.DEFAULT_DEVICE))
    self.assertEqual(audio.resolve_output_device('default', sd),
                     (None, audio.DEFAULT_DEVICE))

  def test_speaker_opens_chosen_device_at_its_own_rate(self):
    opened = []

    class _Stream:

      def __init__(self, device, samplerate, **kwargs):
        if samplerate != 48000:
          raise RuntimeError('Invalid sample rate')
        opened.append((device, samplerate))

      def start(self):
        pass

    sd = _fake_sounddevice(
        devices=[{'name': 'Speakers (Razer)', 'max_output_channels': 2,
                  'hostapi': 0, 'default_samplerate': 48000.0}],
        hostapis=[{'name': 'Windows WASAPI'}],
    )
    sd.query_devices = lambda *args: (
        sd_devices[args[0]] if args and args[0] is not None else sd_devices)
    sd_devices = [{'name': 'Speakers (Razer)', 'max_output_channels': 2,
                   'hostapi': 0, 'default_samplerate': 48000.0}]
    sd.RawOutputStream = _Stream
    with mock.patch.dict('sys.modules', {'sounddevice': sd}):
      speaker = audio.Speaker(device='Speakers (Razer)')
      speaker.start()
    self.assertEqual(opened, [(0, 48000)])
    # 24 kHz model audio is doubled to the device's 48 kHz.
    speaker.write(array.array('h', [0, 100, 200, 300]).tobytes())
    self.assertEqual(len(speaker._buffer), 16)  # pylint: disable=protected-access

  def test_output_device_preference_persists(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = pathlib.Path(tmp) / 'settings.json'
      store = preferences.PreferenceStore(
          preferences.Preferences(approval_mode='turbo', voice_model='v',
                                  worker_model='w'), path)
      self.assertEqual(store.get().output_device,
                       preferences.DEFAULT_OUTPUT_DEVICE)
      store.set('output_device', 'Speakers (Razer)')
      reloaded = preferences.PreferenceStore(
          preferences.Preferences(approval_mode='turbo', voice_model='v',
                                  worker_model='w'), path)
      self.assertEqual(reloaded.get().output_device, 'Speakers (Razer)')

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
