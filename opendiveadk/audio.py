"""Microphone capture and speaker playback as raw 16-bit mono PCM.

Gemini Live takes 16 kHz PCM in and returns 24 kHz PCM out. PortAudio calls
the stream callbacks on its own thread; chunks are handed to asyncio with
call_soon_threadsafe. `sounddevice` is imported lazily so the level helper
can be tested without PortAudio.
"""

import array
import asyncio
from collections.abc import Callable
import logging
import math
import threading
import time
from typing import Any

INPUT_RATE = 16000
OUTPUT_RATE = 24000
DEFAULT_DEVICE = 'default'
_BLOCK_MS = 40
_BYTES_PER_SAMPLE = 2
# Playback counts as "still playing" for this long after the buffer drains,
# so the mic does not reopen on the speaker's echo tail.
_PLAYBACK_TAIL_S = 0.35
_SILENCE_WARN_S = 4.0


def rms_level(pcm: bytes) -> float:
  """Returns the loudness of 16-bit PCM as 0.0 to 1.0 (scaled for display)."""
  usable = len(pcm) - len(pcm) % _BYTES_PER_SAMPLE
  if not usable:
    return 0.0
  samples = array.array('h', pcm[:usable])
  mean_square = sum(sample * sample for sample in samples) / len(samples)
  # Speech RMS rarely exceeds ~1/4 of full scale; stretch it for the UI.
  return min(1.0, math.sqrt(mean_square) / 32768.0 * 4.0)


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
  """Resamples 16-bit mono PCM from `src_rate` to `dst_rate` (linear)."""
  if src_rate == dst_rate or not pcm:
    return pcm
  usable = len(pcm) - len(pcm) % _BYTES_PER_SAMPLE
  if usable < _BYTES_PER_SAMPLE:
    return b''
  src = array.array('h', pcm[:usable])
  src_len = len(src)
  dst_len = max(1, round(src_len * dst_rate / src_rate))
  ratio = src_rate / dst_rate
  out = array.array('h', [0] * dst_len)
  last = src_len - 1
  for i in range(dst_len):
    pos = i * ratio
    idx = int(pos)
    if idx >= last:
      out[i] = src[last]
    else:
      frac = pos - idx
      out[i] = int(src[idx] + (src[idx + 1] - src[idx]) * frac)
  return out.tobytes()


def _hostapi_rank(hostapi_name: str, is_default_hostapi: bool) -> int:
  """Lower is preferred when the same mic appears under multiple Windows APIs."""
  lower = hostapi_name.lower()
  if 'wasapi' in lower:
    return 0
  if is_default_hostapi:
    return 1
  if 'directsound' in lower:
    return 2
  if 'mme' in lower:
    return 3
  return 4


def _input_device_entries(sounddevice: Any) -> list[tuple[int, str, str, int]]:
  """Returns [(index, name, hostapi_name, rank)] for all input devices."""
  return _device_entries(sounddevice, 'max_input_channels')


def _output_device_entries(sounddevice: Any) -> list[tuple[int, str, str, int]]:
  """Returns [(index, name, hostapi_name, rank)] for all output devices."""
  return _device_entries(sounddevice, 'max_output_channels')


def _device_entries(
    sounddevice: Any, channels_key: str
) -> list[tuple[int, str, str, int]]:
  devices = sounddevice.query_devices()
  hostapis = sounddevice.query_hostapis()
  default_hostapi = getattr(sounddevice.default, 'hostapi', None)
  entries: list[tuple[int, str, str, int]] = []
  for idx, dev in enumerate(devices):
    if dev.get(channels_key, 0) <= 0:
      continue
    name = str(dev.get('name', '')).strip()
    if not name:
      continue
    api_idx = dev.get('hostapi', -1)
    api_name = (
        str(hostapis[api_idx].get('name', ''))
        if 0 <= api_idx < len(hostapis)
        else ''
    )
    rank = _hostapi_rank(api_name, api_idx == default_hostapi)
    entries.append((idx, name, api_name, rank))
  return entries


def list_input_devices() -> list[str]:
  """Returns ['default', <unique input device names...>] for the settings UI."""
  return _list_devices(_input_device_entries)


def list_output_devices() -> list[str]:
  """Returns ['default', <unique output device names...>] for the settings UI."""
  return _list_devices(_output_device_entries)


def _list_devices(entries_of: Callable[[Any], list[tuple[int, str, str, int]]]
                  ) -> list[str]:
  try:
    import sounddevice  # pylint: disable=g-import-not-at-top

    entries = entries_of(sounddevice)
  except Exception:  # pylint: disable=broad-exception-caught
    logging.debug('Could not enumerate audio devices', exc_info=True)
    return [DEFAULT_DEVICE]
  best_rank: dict[str, int] = {}
  ordered: list[str] = []
  for _, name, _, rank in entries:
    if name not in best_rank:
      ordered.append(name)
      best_rank[name] = rank
    elif rank < best_rank[name]:
      best_rank[name] = rank
  return [DEFAULT_DEVICE, *ordered]


def resolve_input_device(
    device_name: str, sounddevice: Any
) -> tuple[int | None, str]:
  """Resolves a saved device name to (PortAudio index or None, description)."""
  return _resolve_device(device_name, _input_device_entries(sounddevice)
                         if device_name and device_name != DEFAULT_DEVICE
                         else [], 'microphone')


def resolve_output_device(
    device_name: str, sounddevice: Any
) -> tuple[int | None, str]:
  """Resolves a saved speaker name to (PortAudio index or None, description)."""
  return _resolve_device(device_name, _output_device_entries(sounddevice)
                         if device_name and device_name != DEFAULT_DEVICE
                         else [], 'speaker')


def _resolve_device(
    device_name: str, all_entries: list[tuple[int, str, str, int]], kind: str
) -> tuple[int | None, str]:
  if not device_name or device_name == DEFAULT_DEVICE:
    return None, DEFAULT_DEVICE
  entries = [e for e in all_entries if e[1] == device_name]
  if not entries:
    logging.warning(
        'Saved %s %r not found; falling back to system default',
        kind, device_name,
    )
    return None, DEFAULT_DEVICE
  entries.sort(key=lambda e: e[3])
  idx, name, api_name, _ = entries[0]
  return idx, f'{name} ({api_name})' if api_name else name


class Microphone:
  """Streams microphone audio to `on_chunk` on the asyncio loop."""

  def __init__(
      self,
      loop: asyncio.AbstractEventLoop,
      on_chunk: Callable[[bytes], None],
      device: str = DEFAULT_DEVICE,
  ):
    self._loop = loop
    self._on_chunk = on_chunk
    self._device = device
    self._stream: Any = None
    self._capture_rate = INPUT_RATE
    self._started_at = 0.0
    self._saw_nonzero = False
    self._warned_silence = False

  def start(self) -> None:
    import sounddevice  # pylint: disable=g-import-not-at-top

    device_idx, label = resolve_input_device(self._device, sounddevice)
    info = sounddevice.query_devices(device_idx, 'input')
    native_rate = int(round(info.get('default_samplerate') or INPUT_RATE))
    hostapis = sounddevice.query_hostapis()
    api_idx = info.get('hostapi', -1)
    api_name = (
        hostapis[api_idx].get('name', '')
        if 0 <= api_idx < len(hostapis)
        else ''
    )

    rates_to_try = [INPUT_RATE]
    if native_rate and native_rate != INPUT_RATE:
      rates_to_try.append(native_rate)

    last_error: Exception | None = None
    for rate in rates_to_try:
      try:
        self._capture_rate = rate
        self._stream = sounddevice.RawInputStream(
            device=device_idx,
            samplerate=rate,
            channels=1,
            dtype='int16',
            blocksize=rate * _BLOCK_MS // 1000,
            callback=self._callback,
        )
        self._stream.start()
        self._started_at = time.monotonic()
        self._saw_nonzero = False
        self._warned_silence = False
        logging.info(
            'Microphone opened: %s (requested=%s, rate=%d Hz, hostapi=%s)',
            info.get('name', label),
            self._device,
            rate,
            api_name or 'unknown',
        )
        return
      except Exception as e:  # pylint: disable=broad-exception-caught
        last_error = e
        logging.warning(
            'Could not open microphone %r at %d Hz: %s',
            info.get('name', label),
            rate,
            e,
        )
        self._stream = None
    if last_error is not None:
      raise last_error

  def stop(self) -> None:
    if self._stream is not None:
      self._stream.stop()
      self._stream.close()
      self._stream = None

  def _callback(self, indata, frames, time_info, status) -> None:
    del frames, time_info  # Unused.
    if status:
      logging.debug('Microphone status: %s', status)
    raw = bytes(indata)
    if not self._saw_nonzero:
      if any(raw):
        self._saw_nonzero = True
      elif (
          not self._warned_silence
          and self._started_at
          and time.monotonic() - self._started_at >= _SILENCE_WARN_S
      ):
        self._warned_silence = True
        logging.warning(
            'Microphone has sent only silence for %.0fs — check OS microphone'
            ' privacy settings or pick a different microphone in Settings',
            _SILENCE_WARN_S,
        )
    if self._capture_rate != INPUT_RATE:
      raw = resample_pcm16(raw, self._capture_rate, INPUT_RATE)
    self._loop.call_soon_threadsafe(self._on_chunk, raw)


class Speaker:
  """Plays PCM chunks as they arrive; `clear()` stops speech immediately."""

  def __init__(self, device: str = DEFAULT_DEVICE):
    self._device = device
    self._buffer = bytearray()
    self._lock = threading.Lock()
    self._last_audio_time = 0.0
    self._level = 0.0
    self._stream: Any = None
    # Rate the device plays at; model audio (24 kHz) is resampled to it.
    self._play_rate = OUTPUT_RATE

  def start(self) -> None:
    import sounddevice  # pylint: disable=g-import-not-at-top

    device_idx, label = resolve_output_device(self._device, sounddevice)
    try:
      info = sounddevice.query_devices(device_idx, 'output')
    except Exception:  # pylint: disable=broad-exception-caught
      info = {}
    native_rate = int(round(info.get('default_samplerate') or OUTPUT_RATE))
    rates_to_try = [OUTPUT_RATE]
    if native_rate and native_rate != OUTPUT_RATE:
      # Some devices (e.g. Windows WASAPI in shared mode) only take their
      # own rate.
      rates_to_try.append(native_rate)
    last_error: Exception | None = None
    for rate in rates_to_try:
      try:
        self._stream = sounddevice.RawOutputStream(
            device=device_idx,
            samplerate=rate,
            channels=1,
            dtype='int16',
            blocksize=rate * _BLOCK_MS // 1000,
            callback=self._callback,
        )
        self._stream.start()
        self._play_rate = rate
        logging.info('Speaker opened: %s (requested=%s, rate=%d Hz)',
                     info.get('name', label), self._device, rate)
        return
      except Exception as e:  # pylint: disable=broad-exception-caught
        last_error = e
        logging.warning('Could not open speaker %r at %d Hz: %s',
                        info.get('name', label), rate, e)
        self._stream = None
    if last_error is not None:
      raise last_error

  def stop(self) -> None:
    if self._stream is not None:
      self._stream.stop()
      self._stream.close()
      self._stream = None
    self.clear()

  def write(self, pcm: bytes) -> None:
    if self._play_rate != OUTPUT_RATE:
      pcm = resample_pcm16(pcm, OUTPUT_RATE, self._play_rate)
    with self._lock:
      self._buffer.extend(pcm)

  def clear(self) -> None:
    with self._lock:
      self._buffer.clear()
      self._level = 0.0

  @property
  def is_playing(self) -> bool:
    with self._lock:
      if self._buffer:
        return True
    return time.monotonic() - self._last_audio_time < _PLAYBACK_TAIL_S

  @property
  def level(self) -> float:
    return self._level if self.is_playing else 0.0

  def _callback(self, outdata, frames, time_info, status) -> None:
    del time_info, status  # Unused.
    wanted = frames * _BYTES_PER_SAMPLE
    with self._lock:
      chunk = bytes(self._buffer[:wanted])
      del self._buffer[:wanted]
    if chunk:
      self._last_audio_time = time.monotonic()
      self._level = rms_level(chunk)
    outdata[: len(chunk)] = chunk
    if len(chunk) < wanted:
      outdata[len(chunk):wanted] = b'\x00' * (wanted - len(chunk))
