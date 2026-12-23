"""Makes screenshots small enough to send to the model every step.

A full Retina screenshot as PNG is several megabytes, which makes every
computer-use step slow (and can stall the request). The model reads UIs fine
at about 1280x800 with a 256-color palette, which is typically a few hundred
kilobytes. Click coordinates do not depend on the image size: ADK scales the
model's 0-999 grid to `screen_size()`.
"""

import io

from PIL import Image

MAX_SIZE = (1280, 800)


def shrink_png(image: Image.Image, max_size: tuple[int, int] = MAX_SIZE) -> bytes:
  """Returns a compact PNG of `image`, fitted inside `max_size`."""
  scale = min(max_size[0] / image.width, max_size[1] / image.height, 1.0)
  if scale < 1.0:
    # reduce() averages whole pixel blocks (fast); resize() finishes the job.
    factor = int(1 / scale)
    if factor >= 2:
      image = image.reduce(factor)
    size = (
        max(1, round(image.width * min(1.0, max_size[0] / image.width,
                                       max_size[1] / image.height))),
        max(1, round(image.height * min(1.0, max_size[0] / image.width,
                                        max_size[1] / image.height))),
    )
    if size != image.size:
      image = image.resize(size, Image.Resampling.BILINEAR)
  image = image.convert('RGB')
  paletted = image.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
  buffer = io.BytesIO()
  # Light compression: much faster to encode, still small for a palette PNG.
  paletted.save(buffer, format='PNG', compress_level=3)
  return buffer.getvalue()


def mask_region(
    image: Image.Image,
    rect: tuple[float, float, float, float] | None,
    screen_size: tuple[int, int],
) -> Image.Image:
  """Paints a screen rectangle (points) gray in a screenshot (pixels).

  Used to hide the assistant's own floating window: the model should not
  look at it, and its animation would make every screenshot look changed.
  """
  if rect is None or screen_size[0] <= 0:
    return image
  scale = image.width / screen_size[0]
  x, y, width, height = rect
  box = (
      max(0, int(x * scale)),
      max(0, int(y * scale)),
      min(image.width, int((x + width) * scale)),
      min(image.height, int((y + height) * scale)),
  )
  if box[0] >= box[2] or box[1] >= box[3]:
    return image
  image = image.copy()
  image.paste((128, 128, 128) if image.mode == 'RGB' else
              (128, 128, 128, 255), box)
  return image


def crop_box(rect: tuple[int, int, int, int] | None,
             screen: tuple[int, int],
             padding: int = 24) -> tuple[float, float, float, float]:
  """The locator crop as screen fractions; the whole screen if unhelpful."""
  full = (0.0, 0.0, 1.0, 1.0)
  if rect is None or screen[0] <= 0 or screen[1] <= 0:
    return full
  x, y, w, h = rect
  left = max(0, x - padding)
  top = max(0, y - padding)
  right = min(screen[0], x + w + padding)
  bottom = min(screen[1], y + h + padding)
  if right - left < 100 or bottom - top < 100:
    return full
  if (right - left) * (bottom - top) > 0.8 * screen[0] * screen[1]:
    return full  # A (nearly) maximized window: no gain from cropping.
  return (left / screen[0], top / screen[1], right / screen[0],
          bottom / screen[1])


def detailed_jpeg(image: Image.Image, max_size: tuple[int, int] = (2560, 1440),
                  quality: int = 85) -> bytes:
  """A sharp JPEG of a full screenshot, for pinpointing small UI elements.

  The video frames and worker screenshots are about 1280 px wide; on a 5K or
  ultrawide screen that shrinks text about 4x, which makes grounding slow
  and less accurate. JPEG keeps this larger image quick to upload.
  """
  image = image.convert('RGB')
  scale = min(max_size[0] / image.width, max_size[1] / image.height, 1.0)
  if scale < 1.0:
    image = image.resize((max(1, round(image.width * scale)),
                          max(1, round(image.height * scale))),
                         Image.Resampling.LANCZOS)
  buffer = io.BytesIO()
  image.save(buffer, format='JPEG', quality=quality)
  return buffer.getvalue()


def to_jpeg(png: bytes, max_width: int = 1024, quality: int = 60) -> bytes:
  """A JPEG video frame from a screenshot PNG (Live API takes JPEG frames)."""
  with Image.open(io.BytesIO(png)) as image:
    image = image.convert('RGB')
    if image.width > max_width:
      height = max(1, round(image.height * max_width / image.width))
      image = image.resize((max_width, height), Image.Resampling.BILINEAR)
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=quality)
    return buffer.getvalue()


_SIGNATURE_SIZE = (256, 160)
# A pixel of the small grayscale copy counts as changed above this gray-level
# difference (palette and scaling noise stay below it).
_PIXEL_DELTA = 10
# At most this many changed pixels still count as the same screen: a blinking
# text cursor touches about 4. A toolbar that appears on hover, a highlighted
# row or a new selection touches dozens to thousands.
_MAX_CHANGED_PIXELS = 12


def signature(png: bytes) -> bytes | None:
  """A small grayscale copy used to tell whether the screen changed."""
  try:
    with Image.open(io.BytesIO(png)) as image:
      return image.convert('L').resize(
          _SIGNATURE_SIZE, Image.Resampling.BOX).tobytes()
  except Exception:  # pylint: disable=broad-exception-caught
    return None


def changed_pixels(first: bytes, second: bytes) -> int:
  """How many pixels of two signatures differ noticeably."""
  return sum(1 for a, b in zip(first, second) if abs(a - b) > _PIXEL_DELTA)


def looks_same(first: bytes | None, second: bytes | None) -> bool:
  """True if two signatures show the same screen (ignoring a cursor blink).

  Counts changed pixels instead of averaging, so small but real changes
  (hover toolbars, highlights, a checked box) are not averaged away.
  """
  if first is None or second is None or len(first) != len(second):
    return False
  return changed_pixels(first, second) <= _MAX_CHANGED_PIXELS
