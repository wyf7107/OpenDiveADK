"""The Gemini API key: from the environment, or saved on first run.

Order: GOOGLE_API_KEY, then GEMINI_API_KEY, then the system keychain
(macOS Keychain, Windows Credential Manager, Secret Service on Linux) via
`keyring`. Where no keychain works, the key is kept in a file only the user
can read (~/.opendiveadk/api_key). The key is never logged.
"""

import logging
import os
import pathlib

from opendiveadk import preferences

SERVICE = 'OpenDiveADK'
USERNAME = 'GOOGLE_API_KEY'
_ENV_NAMES = ('GOOGLE_API_KEY', 'GEMINI_API_KEY')
# Where the key in use came from, set by load() and save(). Reading the
# keychain can show an OS prompt, so it is not re-read for the menu.
_current_source = ''


def _key_file() -> pathlib.Path:
  return preferences.APP_DIR / 'api_key'


def _keyring():
  try:
    import keyring  # pylint: disable=g-import-not-at-top
  except ImportError:
    return None
  return keyring


def current_source() -> str:
  """Where the key in use came from: 'env', 'keychain', 'file' or ''."""
  return _current_source


def _read_keychain() -> str:
  keyring = _keyring()
  if keyring is None:
    return ''
  try:
    return (keyring.get_password(SERVICE, USERNAME) or '').strip()
  except Exception:  # pylint: disable=broad-exception-caught
    logging.debug('No usable keychain', exc_info=True)
    return ''


def _read_file() -> str:
  try:
    return _key_file().read_text(encoding='utf-8').strip()
  except OSError:
    return ''


def load() -> str:
  """Finds the key and puts it in GOOGLE_API_KEY for the Gemini client.

  Returns the key, or '' if there is none yet.
  """
  global _current_source
  for name in _ENV_NAMES:
    value = os.environ.get(name, '').strip()
    if value:
      os.environ['GOOGLE_API_KEY'] = value
      _current_source = 'env'
      return value
  value = _read_keychain()
  _current_source = 'keychain' if value else ''
  if not value:
    value = _read_file()
    _current_source = 'file' if value else ''
  if value:
    os.environ['GOOGLE_API_KEY'] = value
  return value


def save(key: str) -> str:
  """Stores a key the user typed in and starts using it.

  Returns where it was stored: 'keychain' or 'file'.

  Raises:
    ValueError: The key is empty or obviously not a key.
  """
  global _current_source
  key = key.strip()
  if len(key) < 20 or any(ch.isspace() for ch in key):
    raise ValueError('That does not look like an API key.')
  where = 'file'
  keyring = _keyring()
  if keyring is not None:
    try:
      keyring.set_password(SERVICE, USERNAME, key)
      where = 'keychain'
    except Exception:  # pylint: disable=broad-exception-caught
      logging.info('No usable keychain; saving the key to a private file')
  if where == 'file':
    path = _key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create it readable by the user only, before writing the key.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
      f.write(key)
  else:
    try:
      _key_file().unlink()
    except OSError:
      pass
  for name in _ENV_NAMES[1:]:
    os.environ.pop(name, None)
  os.environ['GOOGLE_API_KEY'] = key
  _current_source = where
  return where


def forget() -> None:
  """Removes a saved key (the environment is left alone)."""
  keyring = _keyring()
  if keyring is not None:
    try:
      keyring.delete_password(SERVICE, USERNAME)
    except Exception:  # pylint: disable=broad-exception-caught
      pass
  try:
    _key_file().unlink()
  except OSError:
    pass
