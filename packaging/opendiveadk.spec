# -*- mode: python -*-
# PyInstaller build for OpenDiveADK: an app folder on Windows and Linux, an
# .app bundle on macOS. Run from the repository root:
#   pyinstaller packaging/opendiveadk.spec --noconfirm --clean
# Builds are per OS: build each on its own OS (see .github/workflows).

import pathlib
import sys

from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.hooks import copy_metadata

ROOT = pathlib.Path(SPECPATH).resolve().parent  # noqa: F821 (PyInstaller)
APP_NAME = 'OpenDiveADK'
VERSION = '0.1.10'

hiddenimports = [
    *collect_submodules('opendiveadk'),
    # ADK and the Gemini SDK import parts of themselves lazily.
    *collect_submodules('google.adk', filter=lambda name: '.tests' not in name),
    *collect_submodules('google.genai', filter=lambda name: '.tests' not in name),
    *collect_submodules('webview'),
    'keyring.backends',
    'sounddevice',
    'pyperclip',
]
if sys.platform == 'darwin':
  hiddenimports += ['keyring.backends.macOS', 'Quartz', 'AppKit']
elif sys.platform == 'win32':
  hiddenimports += ['keyring.backends.Windows', 'clr']
else:
  hiddenimports += ['keyring.backends.SecretService']

datas = [
    (str(ROOT / 'opendiveadk' / 'ui'), 'opendiveadk/ui'),
    *collect_data_files('google.adk'),
    *collect_data_files('google.genai'),
    *collect_data_files('webview'),
]
# Packages that read their own version or entry points at run time.
for dist in ('google-adk', 'google-genai', 'keyring', 'pywebview'):
  try:
    datas += copy_metadata(dist)
  except Exception:  # pylint: disable=broad-exception-caught
    pass

icon = None
if sys.platform == 'darwin' and (ROOT / 'packaging' / 'icon.icns').exists():
  icon = str(ROOT / 'packaging' / 'icon.icns')
elif sys.platform == 'win32' and (ROOT / 'packaging' / 'icon.ico').exists():
  icon = str(ROOT / 'packaging' / 'icon.ico')

a = Analysis(  # noqa: F821
    [str(ROOT / 'packaging' / 'launch.py')],
    pathex=[str(ROOT)],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=['tkinter', 'matplotlib', 'IPython', 'pytest'],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    # No console window on Windows and macOS; on Linux, logs still go to the
    # terminal when started from one.
    console=False,
    icon=icon,
    upx=False,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name=APP_NAME,
    upx=False,
)

if sys.platform == 'darwin':
  app = BUNDLE(  # noqa: F821
      coll,
      name=f'{APP_NAME}.app',
      icon=icon,
      bundle_identifier='io.github.wyf7107.opendiveadk',
      version=VERSION,
      info_plist={
          'CFBundleName': APP_NAME,
          'CFBundleDisplayName': APP_NAME,
          'CFBundleShortVersionString': VERSION,
          'CFBundleVersion': VERSION,
          # A floating helper: no Dock icon or menu bar of its own.
          'LSUIElement': True,
          'NSHighResolutionCapable': True,
          'NSMicrophoneUsageDescription':
              'OpenDiveADK listens to your voice to carry out what you ask.',
          'NSAppleEventsUsageDescription':
              'OpenDiveADK controls apps with AppleScript when you ask it to.',
      },
  )
