"""Screen-and-click control of the whole desktop for ADK's ComputerUseToolset.

Used only as a fallback for apps the dedicated tools cannot script. On macOS
it needs the Screen Recording and Accessibility permissions for the app
running this code.
ComputerUseToolset already scales the model's 1000x1000 coordinates to
`screen_size()`, so every x/y here is in screen points.
"""

import asyncio
import enum
import logging
import time
from typing import Literal

from google.adk.tools.computer_use import base_computer
import pyautogui

from opendiveadk import keys as key_mapping
from opendiveadk import platforms
from opendiveadk import screenshots
from opendiveadk import window_guard

_SEARCH_URL = 'https://www.google.com'
_SETTLE_S = 0.15
_SCROLL_CLICKS = 10
_PIXELS_PER_SCROLL_CLICK = 50

class DesktopEnvironment(str, enum.Enum):
  """Computer-use environment for a whole desktop (not just a browser)."""

  ENVIRONMENT_DESKTOP = 'ENVIRONMENT_DESKTOP'


class DesktopComputer(base_computer.BaseComputer):
  """Controls the real desktop (macOS, Windows or Linux) by screen and input."""

  def __init__(self, guard: window_guard.WindowGuard | None = None,
               platform: platforms.Platform | None = None):
    self._platform = platform or platforms.current()
    # Hides the assistant's own window when an action targets the area
    # under it, so clicks reach the app (see window_guard.py).
    self._guard = guard or window_guard.WindowGuard()
    # Moving the mouse into a screen corner aborts the current action.
    pyautogui.FAILSAFE = True
    # pyautogui sleeps this long after every call; actions here are already
    # followed by a settle delay, so the extra pause only slows things down.
    pyautogui.PAUSE = 0
    self._size: tuple[int, int] | None = None
    self._logged_screen = False

  async def screen_size(self) -> tuple[int, int]:
    if self._size is None:
      width, height = await asyncio.to_thread(pyautogui.size)
      self._size = (int(width), int(height))
    return self._size

  async def environment(self) -> 'DesktopEnvironment':
    # ADK maps this by name onto google.genai types.Environment, which has a
    # desktop environment that ADK's own enum does not list yet.
    return DesktopEnvironment.ENVIRONMENT_DESKTOP

  async def current_state(self) -> base_computer.ComputerState:
    return base_computer.ComputerState(screenshot=await self._screenshot())

  async def open_web_browser(self) -> base_computer.ComputerState:
    return await self.navigate(_SEARCH_URL)

  async def search(self) -> base_computer.ComputerState:
    return await self.navigate(_SEARCH_URL)

  async def navigate(self, url: str) -> base_computer.ComputerState:
    await asyncio.to_thread(platforms.run_command,
                            self._platform.open_url_argv(url), 30)
    await asyncio.sleep(1.0)
    return base_computer.ComputerState(
        screenshot=await self._screenshot(), url=url
    )

  async def click_at(
      self, x: int, y: int, clicks: int = 1, button: str = 'left'
  ) -> base_computer.ComputerState:
    """Clicks at (x, y); clicks=2 double-clicks, 3 selects a line.

    button='right' opens context menus.
    """
    with self._guard.clear((x, y)) as hidden:
      if hidden:
        await asyncio.sleep(0.15)  # Let the window disappear first.
      await asyncio.to_thread(
          pyautogui.click, x, y, clicks=max(1, min(int(clicks), 3)),
          interval=0.05, button='right' if button == 'right' else 'left')
    return await self._settled_state()

  async def hover_at(self, x: int, y: int) -> base_computer.ComputerState:
    await asyncio.to_thread(pyautogui.moveTo, x, y)
    return await self._settled_state()

  async def type_text_at(
      self,
      x: int,
      y: int,
      text: str,
      press_enter: bool = True,
      clear_before_typing: bool = True,
  ) -> base_computer.ComputerState:
    with self._guard.clear((x, y)) as hidden:
      if hidden:
        await asyncio.sleep(0.15)
      await asyncio.to_thread(pyautogui.click, x, y)
    if clear_before_typing:
      await asyncio.to_thread(pyautogui.hotkey, self._platform.mod_key, 'a')
      await asyncio.to_thread(pyautogui.press, 'backspace')
    await self._paste_text(text)
    if press_enter:
      await asyncio.to_thread(pyautogui.press, 'enter')
    return await self._settled_state()

  async def type_text(
      self, text: str, press_enter: bool = False
  ) -> base_computer.ComputerState:
    await self._paste_text(text)
    if press_enter:
      await asyncio.to_thread(pyautogui.press, 'enter')
    return await self._settled_state()

  async def scroll_document(
      self, direction: Literal['up', 'down', 'left', 'right']
  ) -> base_computer.ComputerState:
    width, height = await self.screen_size()
    return await self.scroll_at(
        width // 2,
        height // 2,
        direction,
        _SCROLL_CLICKS * _PIXELS_PER_SCROLL_CLICK,
    )

  async def scroll_at(
      self,
      x: int,
      y: int,
      direction: Literal['up', 'down', 'left', 'right'],
      magnitude: int,
  ) -> base_computer.ComputerState:
    clicks = max(1, int(magnitude) // _PIXELS_PER_SCROLL_CLICK)
    await asyncio.to_thread(pyautogui.moveTo, x, y)
    if direction == 'up':
      await asyncio.to_thread(pyautogui.scroll, clicks)
    elif direction == 'down':
      await asyncio.to_thread(pyautogui.scroll, -clicks)
    elif direction == 'left':
      await asyncio.to_thread(pyautogui.hscroll, -clicks)
    else:
      await asyncio.to_thread(pyautogui.hscroll, clicks)
    return await self._settled_state()

  async def wait(self, seconds: int) -> base_computer.ComputerState:
    await asyncio.sleep(seconds)
    return await self.current_state()

  async def go_back(self) -> base_computer.ComputerState:
    await asyncio.to_thread(*self._back_forward_keys('back'))
    return await self._settled_state()

  async def go_forward(self) -> base_computer.ComputerState:
    await asyncio.to_thread(*self._back_forward_keys('forward'))
    return await self._settled_state()

  async def key_combination(
      self, keys: list[str]
  ) -> base_computer.ComputerState:
    await asyncio.to_thread(
        pyautogui.hotkey, *key_mapping.to_pyautogui_keys(keys, self._platform)
    )
    return await self._settled_state()

  async def drag_and_drop(
      self, x: int, y: int, destination_x: int, destination_y: int
  ) -> base_computer.ComputerState:
    with self._guard.clear((x, y), (destination_x, destination_y)) as hidden:
      if hidden:
        await asyncio.sleep(0.15)
      await asyncio.to_thread(pyautogui.moveTo, x, y)
      await asyncio.to_thread(
          pyautogui.dragTo, destination_x, destination_y, 0.25, button='left'
      )
    return await self._settled_state()

  def _back_forward_keys(self, which: str) -> tuple:
    """Browser back/forward: Command+[ / ] on macOS, Alt+Left / Right else."""
    if self._platform.mod_key == 'command':
      return (pyautogui.hotkey, 'command', '[' if which == 'back' else ']')
    return (pyautogui.hotkey, 'alt', 'left' if which == 'back' else 'right')

  async def _settled_state(self) -> base_computer.ComputerState:
    await asyncio.sleep(_SETTLE_S)
    return await self.current_state()

  async def _paste_text(self, text: str) -> None:
    """Types via the clipboard so any Unicode works, then restores it."""
    await asyncio.to_thread(_paste_with_clipboard, self._platform, text)

  async def _screenshot(self) -> bytes:
    width, height = await self.screen_size()
    data, capture_size = await asyncio.to_thread(
        _capture_png_with_size, self._platform, width, height,
        self._guard.rect_tuple()
    )
    if not self._logged_screen:
      self._logged_screen = True
      logging.info(
          'Screen geometry: pyautogui=%dx%d, capture=%dx%d',
          width, height, capture_size[0], capture_size[1],
      )
    return data


  async def detailed_screenshot(
      self) -> tuple[bytes, tuple[float, float, float, float]]:
    """A sharp JPEG of the front app window, and where it is on screen.

    Returns (jpeg, box), box = (left, top, right, bottom) as fractions of
    the screen. Cropping to the window makes a small dialog fill the image
    (on a 5120 px screen a login window is a few percent of it), which
    makes finding a button faster and more accurate. Falls back to the
    whole screen when the window is unknown or nearly fills the screen.
    """
    width, height = await self.screen_size()
    rect = await asyncio.to_thread(self._platform.front_window_rect)
    return await asyncio.to_thread(
        _capture_detailed_jpeg, self._platform, width, height,
        self._guard.rect_tuple(), rect)


def _capture_detailed_jpeg(
    platform: platforms.Platform,
    width: int,
    height: int,
    hide_rect: tuple[float, float, float, float] | None = None,
    front_rect: tuple[int, int, int, int] | None = None,
) -> tuple[bytes, tuple[float, float, float, float]]:
  image, excluded = platform.grab_screen()
  if not excluded:
    image = screenshots.mask_region(image, hide_rect, (width, height))
  box = screenshots.crop_box(front_rect, (width, height))
  if box != (0.0, 0.0, 1.0, 1.0):
    image = image.crop((round(box[0] * image.width),
                        round(box[1] * image.height),
                        round(box[2] * image.width),
                        round(box[3] * image.height)))
  return screenshots.detailed_jpeg(image), box


def _paste_with_clipboard(platform: platforms.Platform, text: str) -> None:
  """Pastes `text` with the OS paste shortcut, then restores the clipboard."""
  try:
    previous = platform.clipboard_read()
  except Exception:  # pylint: disable=broad-exception-caught
    previous = None
  platform.clipboard_write(text)
  pyautogui.hotkey(platform.mod_key, 'v')
  time.sleep(0.08)  # Let the app read the clipboard before restoring it.
  if previous is not None:
    platform.clipboard_write(previous[1])


def _capture_png_with_size(
    platform: platforms.Platform,
    width: int,
    height: int,
    hide_rect: tuple[float, float, float, float] | None = None,
) -> tuple[bytes, tuple[int, int]]:
  """Captures the main display as a compact PNG and returns (png, raw_size)."""
  started = time.monotonic()
  image, excluded = platform.grab_screen()
  capture_size = image.size
  if not excluded:
    image = screenshots.mask_region(image, hide_rect, (width, height))
  data = screenshots.shrink_png(image)
  # Debug, not info: the screen stream captures every second.
  logging.debug(
      'Screenshot: %d KB in %.2f s', len(data) // 1024,
      time.monotonic() - started,
  )
  return data, capture_size


def _capture_png(
    platform: platforms.Platform,
    width: int,
    height: int,
    hide_rect: tuple[float, float, float, float] | None = None,
) -> bytes:
  data, _ = _capture_png_with_size(platform, width, height, hide_rect)
  return data
