"""Reads the clipboard cheaply, so the worker can see what it copied.

`read()` returns (change count, text). Where the OS keeps a change count
(macOS, Windows) it goes up on every copy; on Linux it is always 0 and only
the text is compared. Returns None where the clipboard is unavailable.
"""

import logging

from opendiveadk import platforms

Snapshot = platforms.ClipboardSnapshot


def read() -> Snapshot | None:
  try:
    return platforms.current().clipboard_read()
  except Exception:  # pylint: disable=broad-exception-caught
    logging.debug('Could not read the clipboard', exc_info=True)
    return None
