"""PyInstaller entry point for the OpenDiveADK desktop app."""

import os
import sys


def _enable_windows_dpi_awareness() -> None:
  """Uses physical pixels across ImageGrab, pyautogui, and WinForms."""
  if sys.platform != 'win32':
    return
  import ctypes  # pylint: disable=g-import-not-at-top

  try:
    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (-4)
    if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
      return
  except Exception:  # pylint: disable=broad-exception-caught
    pass
  try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    return
  except Exception:  # pylint: disable=broad-exception-caught
    pass
  try:
    ctypes.windll.user32.SetProcessDPIAware()
  except Exception:  # pylint: disable=broad-exception-caught
    pass


def _unblock_windows_bundle() -> None:
  """Removes Windows Mark-of-the-Web (Zone.Identifier) from bundled DLLs.

  .NET (pythonnet / pywebview) refuses to load Python.Runtime.dll when it is
  tagged with Zone.Identifier after extracting a downloaded release zip.
  """
  if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
    return
  root = getattr(sys, '_MEIPASS', None)
  if not root:
    return
  for dirpath, _, filenames in os.walk(root):
    for name in filenames:
      if name.lower().endswith(('.dll', '.pyd', '.exe')):
        try:
          os.remove(f'{os.path.join(dirpath, name)}:Zone.Identifier')
        except OSError:
          pass


_enable_windows_dpi_awareness()
_unblock_windows_bundle()

from opendiveadk import app  # pylint: disable=wrong-import-position

if __name__ == '__main__':
  app.main()
