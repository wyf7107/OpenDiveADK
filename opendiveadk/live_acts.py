"""Live acts: the voice model sees the screen and acts on it directly.

One model does the on-screen work: the Live voice model receives the screen
as a low-rate video stream and acts with mouse and keyboard tools, pointing
by coordinates on the frames it sees. A simple action costs one tool call
inside the stream, with no other model in the loop.

- ScreenStream sends JPEG frames of the screen (without the bot) into the
  Live session: when the screen changes (checked every second) and right
  after each action, so idle screens cost nothing.
- LiveActions are the tools the voice model calls: click, type_at, hover,
  drag, type_text, press_keys, scroll, switch_app, run_script. They reuse the
  mouse and keyboard code (DesktopComputer) and the scripts (GeneralTools). Each
  action reports whether the screen changed, so misses are caught at once.
- Off-screen or long tasks still go to the worker through do_task.
"""

import asyncio
import json
import logging
import re
import textwrap
import time
from collections.abc import Awaitable, Callable
from typing import Any

from opendiveadk import confirmation
from opendiveadk import keys as key_mapping
from opendiveadk import platforms
from opendiveadk import preferences
from opendiveadk import risk
from opendiveadk import screenshots
from opendiveadk import worker_common

# How often an unchanged screen is checked for changes.
FRAME_INTERVAL_S = 1.0
# Frame width sent to the model. Wider than the Live API's usual 768-1024
# so small text and icons stay legible: the model points by coordinates.
FRAME_WIDTH = 1280
FRAME_QUALITY = 70
# Wait for the UI to react before the frame that shows an action's result.
_AFTER_ACTION_S = 0.35
# Model coordinates are on a 0-1000 grid of the frame, like computer use.
GRID = 1000
# Repeat guard (LiveActions._repeat_guard).
_SAME_SPOT_PX = 25
_REPEAT_WINDOW_S = 8.0
_STUCK_WINDOW_S = 30.0


def _same_action(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
  """Same kind and options, with points compared within _SAME_SPOT_PX."""
  if len(a) != len(b) or a[0] != b[0]:
    return False
  for x, y in zip(a[1:], b[1:]):
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
      if abs(x - y) > _SAME_SPOT_PX:
        return False
    elif x != y:
      return False
  return True

INSTRUCTION_TEMPLATE = textwrap.dedent("""\

    You can see the user's screen and act on it yourself:
    - Screen frames arrive whenever the screen changes and right after each
      of your actions. The latest frame is the current screen. Your own
      round logo window is not in the frames.
    - Point by coordinates on the latest frame, on a 0-1000 grid: x from
      left (0) to right (1000), y from top (0) to bottom (1000). Always also
      pass `target` with a clear description of the exact UI element and app
      (e.g. "first chat row in WeChat", "WeChat search box", "Send button")
      when calling click, type_at, or hover so the high-precision screen model
      grounds the exact center of the element.
    - Your tools, the same building blocks a person uses:
      - click (left or right button; 1, 2 or 3 clicks: 2 opens or selects a
        word, 3 selects a whole line or message);
      - type_at: click a field and type into it in one step;
      - hover: reveal what only shows on hover (message actions, tooltips,
        submenus); drag: select text or move items;
      - type_text, press_keys (shortcuts, Return, Esc, arrows), scroll;
      - switch_app to bring an app to the front; run_script for %SCRIPT%
        (app data, settings, files).
    - Break any task into these steps. Hidden controls: hover over (or
      right-click) the item first, then click what appeared. Menus and
      dialogs: click the option, then confirm in the dialog if asked.
    - Prefer keyboard shortcuts (%MOD%+T new tab, %MOD%+L address bar,
      %MOD%+F find, Return to submit) over hunting with the mouse.
    - After each action, check its result: screen_changed false means it
      missed or was already done. Look at the new frame, adjust the point
      and try once more, or use the keyboard. Never say you opened, switched
      to, or clicked something without actually calling the tool first and
      confirming the result and the new frame show it.
    - Do several quick actions in a row without talking in between; say one
      short phrase when you start and one sentence when done.
    - Typing or pasting is not sending. Only press Return or click Send
      when the user asked to send.
    """)


def instruction(platform: platforms.Platform | None = None) -> str:
  """The live-acts instruction in this OS's words."""
  return (platform or platforms.current()).render(INSTRUCTION_TEMPLATE)


INSTRUCTION = instruction()

# Replaces the default "send every task to do_task" rule (agent.py).
ROUTING = textwrap.indent(textwrap.dedent("""\
    - You can see the screen and act on it yourself (see the tools below).
      Do everything on the current screen yourself, right away: switching
      tabs or apps, clicking, filling forms and fields, menus, dialogs,
      selecting files, scrolling, reading what is shown. That is much faster
      than do_task.
    - Call do_task only for work that is not on screen and needs scripts
      or several apps (calendar events, reminders, notes, files, settings),
      for long tasks of many steps, or after two failed tries yourself.
      Then say one short phrase like "On it" once and give do_task one
      complete, self-contained request: include exact names, text, and
      dates as ISO 8601 local times."""), '    ')


def _preview(result: dict[str, Any], limit: int = 160) -> str:
  """One line of an action result for the log (output or error)."""
  text = result.get('error') or result.get('output') or (
      'ok' if result.get('ok', True) else 'failed')
  return str(text).replace('\n', ' ')[:limit]


class ScreenStream:
  """Streams the screen into the Live session as JPEG frames."""

  def __init__(
      self,
      capture: Callable[[], Awaitable[bytes]],
      send_frame: Callable[[bytes], None],
      interval_s: float = FRAME_INTERVAL_S,
  ):
    self._capture = capture
    self._send_frame = send_frame
    self._interval_s = interval_s
    self._last_signature: bytes | None = None
    self._wake = asyncio.Event()
    self._force = False
    self.frames_sent = 0

  def push_now(self) -> None:
    """Sends a frame right away, even if the screen looks the same."""
    self._force = True
    self._wake.set()

  async def send_once(self, force: bool = False) -> bool:
    """Captures the screen and sends it if it changed (or if forced)."""
    png = await self._capture()
    current = screenshots.signature(png)
    if not force and screenshots.looks_same(current, self._last_signature):
      return False
    self._last_signature = current
    jpeg = await asyncio.to_thread(screenshots.to_jpeg, png, FRAME_WIDTH,
                                   FRAME_QUALITY)
    self._send_frame(jpeg)
    self.frames_sent += 1
    logging.debug('Frame %d sent (%d KB)', self.frames_sent, len(jpeg) // 1024)
    return True

  async def run(self) -> None:
    """Runs until cancelled."""
    await self.send_once(force=True)
    while True:
      try:
        await asyncio.wait_for(self._wake.wait(), timeout=self._interval_s)
      except asyncio.TimeoutError:
        pass
      self._wake.clear()
      force, self._force = self._force, False
      try:
        await self.send_once(force=force)
      except asyncio.CancelledError:
        raise
      except Exception:  # pylint: disable=broad-exception-caught
        logging.warning('Screen frame failed', exc_info=True)
        await asyncio.sleep(self._interval_s)


Locator = Callable[[bytes, str], Awaitable[tuple[float, float] | None]]

_LOCATE_PROMPT = (
    'Locate the exact UI element described by the user on this screenshot.\n'
    'Target: {target}\n'
    'Return ONLY JSON: {{"found": true, "box_2d": [ymin, xmin, ymax, xmax]}} '
    'with coordinates on a 0 to 1000 grid (0,0 is top-left; 1000,1000 is '
    'bottom-right). If the element or app is not visible on screen, return '
    '{{"found": false}}.'
)


def parse_located_box(text: str) -> tuple[bool, tuple[float, float] | None]:
  """Parses JSON from `screen_model` into (found, (x, y) on 0-1000 grid)."""
  cleaned = text.strip()
  if cleaned.startswith('```'):
    cleaned = re.sub(r'^```(?:json)?\s*|\s*```$', '', cleaned).strip()
  data = json.loads(cleaned)
  if not isinstance(data, dict) or not data.get('found'):
    return False, None
  box = data.get('box_2d')
  if isinstance(box, list) and len(box) == 4:
    ymin, xmin, ymax, xmax = (float(v) for v in box)
    if 0 <= ymin <= ymax <= GRID and 0 <= xmin <= xmax <= GRID:
      return True, ((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)
  if 'x' in data and 'y' in data:
    x, y = float(data['x']), float(data['y'])
    if 0 <= x <= GRID and 0 <= y <= GRID:
      return True, (x, y)
  return False, None


# The locator must never hold the conversation: past this, the voice
# model's own point is used (it is close enough for most targets).
LOCATOR_TIMEOUT_S = 6.0
# Ground clicks only when the voice model's frames are this many times
# smaller than the screen (5K and ultrawide screens): on ordinary screens
# its own points are accurate and the extra model call only costs time.
LOCATOR_MIN_DOWNSCALE = 2.0
# Shortest request deadline the Gemini API accepts.
_LOCATOR_HTTP_TIMEOUT_MS = 10_000


def to_screen_grid(point: tuple[float, float],
                   box: tuple[float, float, float, float]
                   ) -> tuple[float, float]:
  """A 0-1000 point on a cropped image -> the 0-1000 grid of the screen."""
  left, top, right, bottom = box
  return (GRID * left + point[0] * (right - left),
          GRID * top + point[1] * (bottom - top))


def _image_mime(data: bytes) -> str:
  return 'image/jpeg' if data[:2] == b'\xff\xd8' else 'image/png'


def make_screen_locator(
    api_key: str, model_getter: Callable[[], str]
) -> Locator:
  """Returns an async locator backed by the dedicated `screen_model`.

  Fast by design: minimal thinking (the cheapest level the model accepts,
  learned once per model), no automatic function calling, and a hard time
  limit enforced by the caller.
  """
  client_holder: list[Any] = []

  def _call(image: bytes, target: str, model: str, thinking):
    from google.genai import types  # pylint: disable=g-import-not-at-top

    return client_holder[0].models.generate_content(
        model=model,
        contents=[
            types.Part.from_bytes(data=image, mime_type=_image_mime(image)),
            _LOCATE_PROMPT.format(target=target),
        ],
        config=types.GenerateContentConfig(
            response_mime_type='application/json',
            temperature=0.0,
            thinking_config=(types.ThinkingConfig(**thinking)
                             if thinking is not None else None),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True),
            # The API refuses deadlines under 10 s; the caller stops waiting
            # after LOCATOR_TIMEOUT_S anyway.
            http_options=types.HttpOptions(timeout=_LOCATOR_HTTP_TIMEOUT_MS),
        ),
    )

  def _locate_sync(image: bytes, target: str
                   ) -> tuple[bool, tuple[float, float] | None]:
    from google import genai  # pylint: disable=g-import-not-at-top

    if not client_holder:
      client_holder.append(genai.Client(api_key=api_key))
    model = model_getter()
    for _ in range(3):  # At most one retry per rejected thinking setting.
      thinking = worker_common.thinking_settings(
          preferences.THINKING_FAST, model)
      try:
        resp = _call(image, target, model, thinking)
        break
      except Exception as e:  # pylint: disable=broad-exception-caught
        if thinking is None or not worker_common.is_thinking_rejection(e):
          raise
        worker_common.reject_thinking(model, thinking)
    else:
      return False, None
    return parse_located_box(resp.text or '')

  async def locate(image: bytes, target: str) -> tuple[float, float] | None:
    started = time.monotonic()
    found, point = await asyncio.to_thread(_locate_sync, image, target)
    logging.info(
        'Screen locator (%s) for %r in %.2fs: %s',
        model_getter(), target, time.monotonic() - started,
        f'{point[0]:.0f},{point[1]:.0f}' if found and point else 'not found',
    )
    return point if found else None

  return locate


class LiveActions:
  """Mouse, keyboard and script tools for the Live voice model."""

  def __init__(
      self,
      computer: Any,
      store: preferences.PreferenceStore,
      confirmer: confirmation.Confirmer,
      run_script_tool: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
      on_action: Callable[[], None] = lambda: None,
      on_progress: worker_common.ProgressFn = lambda caption: None,
      capture: Callable[[], Awaitable[bytes]] | None = None,
      platform: platforms.Platform | None = None,
      locator: Locator | None = None,
      locator_capture: Callable[[], Awaitable[Any]] | None = None,
  ):
    self._platform = platform or platforms.current()
    self._computer = computer
    self._store = store
    self._confirmer = confirmer
    self._run_script_tool = run_script_tool
    self._on_action = on_action
    self._on_progress = on_progress
    # Screenshot PNG, to tell the model whether an action changed anything.
    self._capture = capture
    self._locator = locator
    # A sharper screenshot for the locator (falls back to `capture`).
    self._locator_capture = locator_capture or capture
    self._screen_allowed = False
    # (key, screen_changed, time) of the last checked action.
    self._last: tuple[tuple[Any, ...], bool | None, float] | None = None
    self.actions = 0

  # ---- Helpers -------------------------------------------------------------

  async def _allowed(self) -> bool:
    """Asks once per session before using the mouse and keyboard (Ask)."""
    if (self._screen_allowed
        or self._store.get().approval_mode == preferences.APPROVAL_TURBO):
      return True
    self._screen_allowed = await self._confirmer.request(
        'Use your mouse and keyboard?',
        'The assistant will click and type on your screen for this session.')
    return self._screen_allowed

  async def _to_screen(self, x: float, y: float) -> tuple[int, int]:
    width, height = await self._computer.screen_size()
    px = round(min(max(float(x), 0.0), GRID) / GRID * (width - 1))
    py = round(min(max(float(y), 0.0), GRID) / GRID * (height - 1))
    return px, py

  async def _locator_helps(self) -> bool:
    """Whether the screen is much larger than the frames the model sees."""
    width, _ = await self._computer.screen_size()
    return width / FRAME_WIDTH >= LOCATOR_MIN_DOWNSCALE

  async def _resolve_point(
      self, x: float, y: float, target: str
  ) -> tuple[float, float] | None:
    """Uses `screen_model` to ground `target`, or falls back to (x, y).

    Only on screens much larger than the video frames, and never for longer
    than LOCATOR_TIMEOUT_S: a slow or failed lookup uses the voice model's
    own point. Returns None only when the locator says the target is not on
    screen.
    """
    desc = target.strip() if target else ''
    if (not desc or self._locator is None or self._locator_capture is None
        or not await self._locator_helps()):
      return float(x), float(y)
    try:
      captured = await self._locator_capture()
      # A capture may be (image, crop box as screen fractions) or bytes.
      image, box = (captured if isinstance(captured, tuple)
                    else (captured, (0.0, 0.0, 1.0, 1.0)))
      located = await asyncio.wait_for(self._locator(image, desc),
                                       timeout=LOCATOR_TIMEOUT_S)
      if located is None:
        return None
      return to_screen_grid(located, box)
    except asyncio.TimeoutError:
      logging.warning(
          'Screen locator took over %.0f s for %r; using %.0f,%.0f',
          LOCATOR_TIMEOUT_S, desc, x, y)
    except Exception:  # pylint: disable=broad-exception-caught
      logging.warning(
          'Screen locator failed for %r; falling back to %.0f,%.0f',
          desc, x, y, exc_info=True,
      )
    return float(x), float(y)

  async def _signature(self) -> bytes | None:
    if self._capture is None:
      return None
    try:
      return screenshots.signature(await self._capture())
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Capture failed', exc_info=True)
      return None

  async def _act(self, caption: str, action: Callable[[], Awaitable[Any]],
                 needs_screen: bool = True,
                 verify: bool = True,
                 key: tuple[Any, ...] | None = None) -> dict[str, Any]:
    """Runs one action and reports what it did.

    needs_screen: asks once per session for mouse and keyboard use (Ask).
    verify: compares the screen before and after, for every action meant
      to change something (clicks, keys, app switches, changing scripts),
      so a call that "succeeded" without effect is never reported as done.
    key: identifies the action for the repeat guard (see _repeat_guard).
    """
    if needs_screen and not await self._allowed():
      return {'ok': False, 'error': 'The user did not allow mouse and'
                                    ' keyboard control.'}
    guarded = self._repeat_guard(key) if key else None
    if guarded is not None:
      logging.info('Live action skipped (%s): %s', guarded.get('skipped')
                   and 'repeat of one that worked' or 'repeat did nothing',
                   caption)
      return guarded
    self.actions += 1
    started = time.monotonic()
    logging.info('Live action %d: %s', self.actions, caption)
    self._on_progress(caption)
    before = await self._signature() if verify else None
    try:
      result = await action()
    except Exception as e:  # pylint: disable=broad-exception-caught
      logging.warning('Live action failed: %s', caption, exc_info=True)
      return {'ok': False, 'error': f'{type(e).__name__}: {e}'}
    await asyncio.sleep(_AFTER_ACTION_S)
    self._on_action()  # A fresh frame shows the result.
    result = dict(result) if isinstance(result, dict) else {'ok': True}
    if before is not None:
      # Say plainly whether anything happened, so the model never reports
      # success for a click that missed.
      changed = not screenshots.looks_same(before, await self._signature())
      result['screen_changed'] = changed
      if not changed:
        result['note'] = (
            'Nothing visible changed: the point missed, or it was already in'
            ' that state (already open or selected). Do not say it worked.'
            ' Look closely at the new frame: if it is already done, say so;'
            ' otherwise adjust the point to the center of the element and'
            ' try once more, or use the keyboard (switch_app first if the'
            ' app is behind other windows).')
    if key:
      self._last = (key, result.get('screen_changed'), time.monotonic())
    logging.info('Live action %d took %.2f s%s: %s', self.actions,
                 time.monotonic() - started,
                 '' if result.get('screen_changed', True)
                 else ' (screen unchanged)',
                 _preview(result))
    return result

  # ---- Tools ---------------------------------------------------------------

  def _repeat_guard(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
    """Stops repeats of the action that just ran, for every kind of action.

    - Repeating an action that just worked (the voice model sometimes calls
      a tool twice) would double it: typing twice, toggling twice. It is
      skipped and reported as already done.
    - Repeating one that changed nothing will change nothing again: it is
      refused, so the model looks at the screen instead of looping.
    Points within _SAME_SPOT_PX count as the same spot.
    """
    if self._last is None:
      return None
    last_key, changed, when = self._last
    if not _same_action(key, last_key):
      return None
    age = time.monotonic() - when
    # Pressing a key again on purpose is normal (next item, next field) and
    # its effect can be too small to see, so keys are never held back.
    # Scrolling again on purpose is normal too, unless it changed nothing.
    if key[0] == 'keys':
      return None
    repeatable = key[0] == 'scroll'
    if changed is not False and not repeatable and age < _REPEAT_WINDOW_S:
      return {'ok': True, 'skipped': True, 'note': (
          'This same action ran a moment ago and worked, so it was not'
          ' repeated. Look at the frame; do not do it again.')}
    if changed is False and age < _STUCK_WINDOW_S:
      return {'ok': False, 'error': (
          'Refused: this same action just changed nothing. It is probably'
          ' already done (already open or selected) or not clickable there.'
          ' Look at the frame and tell the user what you see, or try a'
          ' different element or way.')}
    return None

  async def click(self, x: float, y: float, clicks: int = 1,
                  button: str = 'left', target: str = '') -> dict[str, Any]:
    """Clicks a point of the latest frame.

    Args:
      x: 0 (left edge) to 1000 (right edge) on the latest frame.
      y: 0 (top edge) to 1000 (bottom edge) on the latest frame.
      clicks: 1 to click, 2 to double-click (open, select a word), 3 to
        select a whole line or message.
      button: "left", or "right" to open a context menu.
      target: Short description of the exact UI element and app to click
        (e.g. "first chat row in WeChat"), used for high-precision grounding.
    """
    point = await self._resolve_point(x, y, target)
    if point is None:
      return {'ok': False, 'error': (
          f'Could not find {target!r} on screen. Make sure the app is open'
          ' and visible (call switch_app first if needed).')}
    gx, gy = point
    px, py = await self._to_screen(gx, gy)
    label = f' {target!r}' if target.strip() else ''
    return await self._act(
        f'{"Right-c" if button == "right" else "C"}licking{label} at'
        f' {gx:.0f},{gy:.0f}',
        lambda: self._computer.click_at(px, py, clicks=clicks, button=button),
        key=('click', f'{button}x{clicks}', px, py))

  async def hover(self, x: float, y: float, target: str = '') -> dict[str, Any]:
    """Moves the mouse to a point of the latest frame without clicking.

    Reveals what only shows on hover: message actions, tooltips, submenus.

    Args:
      x: 0-1000 on the latest frame.
      y: 0-1000 on the latest frame.
      target: Short description of the UI element to hover over.
    """
    point = await self._resolve_point(x, y, target)
    if point is None:
      return {'ok': False, 'error': f'Could not find {target!r} on screen.'}
    gx, gy = point
    px, py = await self._to_screen(gx, gy)
    label = f' {target!r}' if target.strip() else ''
    return await self._act(f'Hovering{label} at {gx:.0f},{gy:.0f}',
                           lambda: self._computer.hover_at(px, py),
                           key=('hover', px, py))

  async def drag(self, from_x: float, from_y: float, to_x: float,
                 to_y: float) -> dict[str, Any]:
    """Drags between points of the latest frame (select text, move items).

    Args:
      from_x: 0-1000, where to press.
      from_y: 0-1000, where to press.
      to_x: 0-1000, where to release.
      to_y: 0-1000, where to release.
    """
    fx, fy = await self._to_screen(from_x, from_y)
    tx, ty = await self._to_screen(to_x, to_y)
    return await self._act(
        'Dragging', lambda: self._computer.drag_and_drop(fx, fy, tx, ty),
        key=('drag', fx, fy, tx, ty))

  async def type_at(self, x: float, y: float, text: str,
                    press_enter: bool = False,
                    target: str = '') -> dict[str, Any]:
    """Clicks a text field and types into it, in one step.

    Replaces what the field already contains.

    Args:
      x: 0-1000, the field on the latest frame.
      y: 0-1000, the field on the latest frame.
      text: The exact text to type.
      press_enter: Press Return afterwards: to submit a search or confirm a
        recipient. Never to send a message unless the user asked to send.
      target: Short description of the text field and app (e.g. "WeChat search
        box"), shown to the user.
    """
    # Text fields are large targets: the voice model's own point is
    # accurate enough, so no grounding call (it cost 13-42 s per message).
    gx, gy = float(x), float(y)
    px, py = await self._to_screen(gx, gy)
    label = f' {target!r}' if target.strip() else ''
    return await self._act(
        f'Typing{label} at {gx:.0f},{gy:.0f}',
        lambda: self._computer.type_text_at(
            px, py, text, press_enter=press_enter, clear_before_typing=True),
        key=('type_at', text, f'enter={press_enter}', px, py))

  async def type_text(self, text: str, press_enter: bool = False
                      ) -> dict[str, Any]:
    """Types text where the cursor is (click the field first).

    Args:
      text: The exact text to type.
      press_enter: Press Return afterwards. Only when the user asked to send
        or submit.
    """
    return await self._act(
        'Typing', lambda: self._computer.type_text(text, press_enter),
        key=('type', text, f'enter={press_enter}'))

  async def press_keys(self, keys: list[str]) -> dict[str, Any]:
    """Presses a key or shortcut, e.g. ["%MODKEY%", "t"], ["return"], ["esc"].

    Args:
      keys: Modifiers first, then the key: %MODKEYS%.
    """
    names = key_mapping.to_pyautogui_keys(list(keys), self._platform)
    return await self._act(
        'Pressing ' + '+'.join(names),
        lambda: self._computer.key_combination(list(keys)),
        key=('keys', '+'.join(names)))

  async def scroll(self, direction: str, x: float = 500, y: float = 500
                   ) -> dict[str, Any]:
    """Scrolls the area at a point of the latest frame.

    Args:
      direction: up, down, left or right.
      x: 0-1000 on the latest frame (default: center).
      y: 0-1000 on the latest frame (default: center).
    """
    if direction not in ('up', 'down', 'left', 'right'):
      return {'ok': False, 'error': 'direction must be up, down, left, right'}
    px, py = await self._to_screen(x, y)
    return await self._act(
        f'Scrolling {direction}',
        lambda: self._computer.scroll_at(px, py, direction, 400),
        key=('scroll', direction, px, py))

  async def switch_app(self, app_name: str) -> dict[str, Any]:
    """Brings an app to the front (opens it if needed).

    Args:
      app_name: The app's name, e.g. "Google Chrome", "Slack".
    """
    async def run():
      completed = await asyncio.to_thread(
          platforms.run_command, self._platform.open_app_argv(app_name), 30)
      if completed.returncode != 0:
        return {'ok': False,
                'error': completed.stderr.strip() or 'Could not open it.'}
      result: dict[str, Any] = {'ok': True}
      # Windows reports which window ended up in front, so a wrong match
      # is visible to the model instead of a silent "ok".
      for line in (completed.stdout or '').splitlines():
        if line.startswith('in_front: '):
          result['in_front'] = line[len('in_front: '):].strip()
      return result

    return await self._act(f'Switching to {app_name}', run,
                           needs_screen=False,
                           key=('switch', app_name.strip().lower()))

  async def run_script(self, script: str, effect: str, summary: str
                       ) -> dict[str, Any]:
    """Runs a %SCRIPT% script, e.g. to read app data or change settings.

    Args:
      script: %SCRIPT% source.
      effect: read, change or destructive, honestly.
      summary: A few words the user sees, e.g. "Switch to the Gmail tab".
    """
    args = {'script': script, 'effect': effect, 'summary': summary}
    assessment = risk.assess('run_script', args,
                             self._store.get().approval_mode)
    if assessment.decision == risk.Decision.DENY:
      return {'ok': False, 'error': assessment.reason}
    if assessment.decision == risk.Decision.ASK and not (
        await worker_common.ask_user(
            self._confirmer, 'run_script', args, assessment.reason)):
      return {'ok': False, 'error': 'The user denied this. Do not retry.'}
    changing = str(effect).lower() != 'read'
    return await self._act(summary or 'Running a script',
                           lambda: self._run_script_tool(args),
                           needs_screen=False,
                           verify=changing,
                           key=('script', script) if changing else None)

  def tools(self) -> list[Callable[..., Awaitable[dict[str, Any]]]]:
    """The tools to give the voice agent."""
    return [self.click, self.type_at, self.hover, self.drag, self.type_text,
            self.press_keys, self.scroll, self.switch_app, self.run_script]


def _render_tool_docs(platform: platforms.Platform) -> None:
  """Puts this OS's words in the tool descriptions the model reads."""
  words = {
      '%MODKEY%': 'cmd' if platform.mod_key == 'command' else 'ctrl',
      '%MODKEYS%': ('cmd, shift, option, ctrl' if platform.mod_key == 'command'
                    else 'ctrl, shift, alt, win'),
  }
  for method in (LiveActions.press_keys, LiveActions.run_script):
    doc = platform.render(method.__doc__ or '')
    for token, value in words.items():
      doc = doc.replace(token, value)
    method.__doc__ = doc


_render_tool_docs(platforms.current())
