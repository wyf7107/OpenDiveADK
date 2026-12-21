"""Microphone capture and speaker playback as raw 16-bit mono PCM.

Gemini Live takes 16 kHz PCM in and returns 24 kHz PCM out. PortAudio calls
the stream callbacks on its own thread; chunks are handed to asyncio with
call_soon_threadsafe. `sounddevice` is imported lazily so the level helper
can be tested without PortAudio.
"""

import array
import asyncio
from collections.abc import Callable
import math
import threading
import time
from typing import Any

INPUT_RATE = 16000
OUTPUT_RATE = 24000
_BLOCK_MS = 40
_BYTES_PER_SAMPLE = 2
# Playback counts as "still playing" for this long after the buffer drains,
# so the mic does not reopen on the speaker's echo tail.
_PLAYBACK_TAIL_S = 0.35


def rms_level(pcm: bytes) -> float:
  """Returns the loudness of 16-bit PCM as 0.0 to 1.0 (scaled for display)."""
  usable = len(pcm) - len(pcm) % _BYTES_PER_SAMPLE
  if not usable:
    return 0.0
  samples = array.array('h', pcm[:usable])
  mean_square = sum(sample * sample for sample in samples) / len(samples)
  # Speech RMS rarely exceeds ~1/4 of full scale; stretch it for the UI.
  return min(1.0, math.sqrt(mean_square) / 32768.0 * 4.0)


class Microphone:
  """Streams microphone audio to `on_chunk` on the asyncio loop."""

  def __init__(
      self,
      loop: asyncio.AbstractEventLoop,
      on_chunk: Callable[[bytes], None],
  ):
    self._loop = loop
    self._on_chunk = on_chunk
    self._stream: Any = None

  def start(self) -> None:
    import sounddevice  # pylint: disable=g-import-not-at-top

    self._stream = sounddevice.RawInputStream(
        samplerate=INPUT_RATE,
        channels=1,
        dtype='int16',
        blocksize=INPUT_RATE * _BLOCK_MS // 1000,
        callback=self._callback,
    )
    self._stream.start()

  def stop(self) -> None:
    if self._stream is not None:
      self._stream.stop()
      self._stream.close()
      self._stream = None

  def _callback(self, indata, frames, time_info, status) -> None:
    del frames, time_info, status  # Unused.
    self._loop.call_soon_threadsafe(self._on_chunk, bytes(indata))


class Speaker:
  """Plays PCM chunks as they arrive; `clear()` stops speech immediately."""

  def __init__(self):
    self._buffer = bytearray()
    self._lock = threading.Lock()
    self._last_audio_time = 0.0
    self._level = 0.0
    self._stream: Any = None

  def start(self) -> None:
    import sounddevice  # pylint: disable=g-import-not-at-top

    self._stream = sounddevice.RawOutputStream(
        samplerate=OUTPUT_RATE,
        channels=1,
        dtype='int16',
        blocksize=OUTPUT_RATE * _BLOCK_MS // 1000,
        callback=self._callback,
    )
    self._stream.start()

  def stop(self) -> None:
    if self._stream is not None:
      self._stream.stop()
      self._stream.close()
      self._stream = None
    self.clear()

  def write(self, pcm: bytes) -> None:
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
