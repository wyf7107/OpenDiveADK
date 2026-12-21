"""PyInstaller entry point for the OpenDiveADK desktop app."""

import os
import sys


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


_unblock_windows_bundle()

from opendiveadk import app  # pylint: disable=wrong-import-position

if __name__ == '__main__':
  app.main()
