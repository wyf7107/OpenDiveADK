"""Keeps the assistant's own floating window out of the way of its clicks.

The bot window floats on top of every app, often right where a Send button
is. Even its transparent area catches clicks, so a click meant for the app
lands on the bot. Before a pointer action, DesktopComputer asks this guard
whether the target point is over the bot; if so the window is hidden for
that action and shown again right after.
"""

from collections.abc import Callable
import contextlib
import dataclasses
import logging
from typing import Iterator

# Points around the window that also count as "over it".
_MARGIN = 6


@dataclasses.dataclass(frozen=True)
class Rect:
  """A screen rectangle in points, origin at the top-left of the screen.

  Attributes:
    x: Left edge.
    y: Top edge.
    width: Width.
    height: Height.
  """

  x: float
  y: float
  width: float
  height: float

  def contains(self, px: float, py: float, margin: float = _MARGIN) -> bool:
    return (
        self.x - margin <= px <= self.x + self.width + margin
        and self.y - margin <= py <= self.y + self.height + margin
    )


class WindowGuard:
  """Hides the bot window while an action targets a point under it.

  All callables are optional so the guard is a no-op without a window
  (tests, or screen control without the app).
  """

  def __init__(
      self,
      get_rect: Callable[[], Rect | None] = lambda: None,
      hide: Callable[[], None] = lambda: None,
      show: Callable[[], None] = lambda: None,
  ):
    self._get_rect = get_rect
    self._hide = hide
    self._show = show

  def covers(self, x: float, y: float) -> bool:
    try:
      rect = self._get_rect()
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Could not read the bot window position', exc_info=True)
      return False
    return rect is not None and rect.contains(x, y)

  def rect_tuple(self) -> tuple[float, float, float, float] | None:
    """The window's (x, y, width, height) in points, or None."""
    try:
      rect = self._get_rect()
    except Exception:  # pylint: disable=broad-exception-caught
      return None
    return None if rect is None else (rect.x, rect.y, rect.width, rect.height)

  @contextlib.contextmanager
  def clear(self, *points: tuple[float, float]) -> Iterator[bool]:
    """Hides the window during the block if any point is under it.

    Yields whether the window was hidden.
    """
    hidden = any(self.covers(x, y) for x, y in points)
    if hidden:
      logging.info('Hiding the bot window: an action targets the area under it')
      self._hide()
    try:
      yield hidden
    finally:
      if hidden:
        self._show()
