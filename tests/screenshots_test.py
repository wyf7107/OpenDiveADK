"""Tests for screenshot shrinking (needs Pillow)."""

import os

# These tests check the macOS command lines and wording; platforms_test.py
# covers Windows and Linux.
os.environ['OPENDIVEADK_PLATFORM'] = 'macos'


import io
import random
import unittest

try:
  from PIL import Image  # pylint: disable=g-import-not-at-top
  from PIL import ImageDraw  # pylint: disable=g-import-not-at-top
  from opendiveadk import screenshots  # pylint: disable=g-import-not-at-top
  HAVE_PIL = True
except ImportError:
  HAVE_PIL = False


def _fake_retina_screen():
  """A 3024x1964 'desktop' with windows, text and a photo-like wallpaper."""
  rng = random.Random(0)
  image = Image.new('RGB', (3024, 1964))
  pixels = image.load()
  for y in range(0, 1964, 2):
    for x in range(0, 3024, 2):
      color = (x * 255 // 3024, y * 255 // 1964, rng.randrange(256))
      for dy in (0, 1):
        for dx in (0, 1):
          pixels[x + dx, y + dy] = color
  draw = ImageDraw.Draw(image)
  for i in range(6):
    left, top = 100 + i * 300, 120 + i * 150
    draw.rectangle([left, top, left + 1400, top + 900], fill='white',
                   outline='gray', width=4)
    for row in range(30):
      draw.text((left + 40, top + 60 + row * 26), f'Line {row} of window {i}',
                fill='black')
  return image


@unittest.skipUnless(HAVE_PIL, 'Pillow not installed')
class ShrinkPngTest(unittest.TestCase):

  def test_fits_box_keeps_aspect_and_is_small(self):
    screen = _fake_retina_screen()
    full = io.BytesIO()
    screen.save(full, format='PNG')
    data = screenshots.shrink_png(screen)
    with Image.open(io.BytesIO(data)) as small:
      self.assertEqual(small.format, 'PNG')
      self.assertLessEqual(small.width, 1280)
      self.assertLessEqual(small.height, 800)
      self.assertAlmostEqual(small.width / small.height, 3024 / 1964,
                             places=2)
    self.assertLess(len(data), len(full.getvalue()) / 4)

  def test_small_image_not_enlarged(self):
    data = screenshots.shrink_png(Image.new('RGB', (640, 400), 'white'))
    with Image.open(io.BytesIO(data)) as small:
      self.assertEqual(small.size, (640, 400))


@unittest.skipUnless(HAVE_PIL, 'Pillow not installed')
class MaskAndCompareTest(unittest.TestCase):

  def _png(self, image):
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()

  def test_mask_scales_points_to_pixels(self):
    image = Image.new('RGB', (2880, 1800), 'white')  # Retina 2x of 1440x900.
    masked = screenshots.mask_region(image, (1200, 600, 200, 300), (1440, 900))
    self.assertEqual(masked.getpixel((2500, 1300)), (128, 128, 128))
    self.assertEqual(masked.getpixel((2300, 1300)), (255, 255, 255))
    self.assertEqual(image.getpixel((2500, 1300)), (255, 255, 255))
    self.assertIs(screenshots.mask_region(image, None, (1440, 900)), image)

  def test_tolerant_comparison(self):
    base = Image.new('RGB', (1280, 800), 'white')
    ImageDraw.Draw(base).rectangle([100, 100, 600, 400], fill='navy')
    caret = base.copy()
    ImageDraw.Draw(caret).line([700, 300, 700, 318], fill='black')  # Cursor.
    moved = Image.new('RGB', (1280, 800), 'white')
    ImageDraw.Draw(moved).rectangle([500, 300, 1000, 600], fill='navy')
    sig = screenshots.signature
    self.assertTrue(screenshots.looks_same(sig(self._png(base)),
                                           sig(self._png(caret))))
    self.assertFalse(screenshots.looks_same(sig(self._png(base)),
                                            sig(self._png(moved))))
    self.assertFalse(screenshots.looks_same(None, sig(self._png(base))))

  def test_small_real_changes_count(self):
    """A hover toolbar or highlighted row is small but real."""
    base = Image.new('RGB', (2880, 1800), 'white')
    ImageDraw.Draw(base).rectangle([100, 100, 2000, 1500], fill='#eeeeee')
    toolbar = base.copy()
    ImageDraw.Draw(toolbar).rectangle([1500, 900, 1740, 960], fill='#5f6368')
    highlight = base.copy()
    ImageDraw.Draw(highlight).rectangle([100, 700, 2000, 780], fill='#d3e3fd')
    sig = screenshots.signature
    self.assertFalse(screenshots.looks_same(sig(self._png(base)),
                                            sig(self._png(toolbar))))
    self.assertFalse(screenshots.looks_same(sig(self._png(base)),
                                            sig(self._png(highlight))))


if __name__ == '__main__':
  unittest.main()
