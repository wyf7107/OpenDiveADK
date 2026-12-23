"""Windows: PowerShell, UI Automation, SendKeys and GDI screen capture.

Every script runs as `powershell -EncodedCommand`, with the arguments
embedded as base64 strings and decoded into `$argv` inside the script, so no
value from the model is ever parsed as PowerShell.
"""

import base64
import logging
from collections.abc import Sequence

from opendiveadk import platforms

_POWERSHELL = ('powershell.exe', '-NoProfile', '-NonInteractive',
               '-ExecutionPolicy', 'Bypass')

# Finding, focusing and launching apps by the name people use ("Google
# Chrome", "Notepad", "File Explorer").
_APP_HELPERS = r"""
Add-Type -Namespace OD -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int n);
[DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
[DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
[DllImport("user32.dll")] public static extern void keybd_event(byte k, byte s, int f, IntPtr e);
'@
# Every visible top-level app window (not just each process's "main" one,
# which misses login and secondary windows).
Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class ODWindows {
  delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h, uint cmd);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int size);
  public class Info { public IntPtr Handle; public uint Pid; public string Title; }
  public static List<Info> List() {
    var result = new List<Info>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsWindowVisible(h)) return true;
      if (GetWindow(h, 4) != IntPtr.Zero) return true;            // Owned popup.
      if ((GetWindowLong(h, -20) & 0x80) != 0) return true;        // Tool window.
      int cloaked = 0;
      if (DwmGetWindowAttribute(h, 14, out cloaked, 4) == 0 && cloaked != 0) return true;
      var sb = new StringBuilder(512);
      GetWindowText(h, sb, sb.Capacity);
      if (sb.Length == 0) return true;
      uint pid; GetWindowThreadProcessId(h, out pid);
      result.Add(new Info { Handle = h, Pid = pid, Title = sb.ToString() });
      return true;
    }, IntPtr.Zero);
    return result;
  }
}
'@
function Test-Contains([string]$text, [string]$part) {
  return ($text -and $part -and
          $text.IndexOf($part, [StringComparison]::OrdinalIgnoreCase) -ge 0)
}
function Get-AppLabel($p) {
  $d = ''
  try { $d = $p.MainModule.FileVersionInfo.FileDescription } catch {}
  if ($d) { return $d }
  return $p.ProcessName
}
$_BROWSER_PROCS = @('chrome', 'msedge', 'firefox', 'brave', 'opera', 'vivaldi', 'arc')
function Get-AppWindows {
  # Reading a process's description is slow: once per process.
  $info = @{}
  foreach ($w in [ODWindows]::List()) {
    if ($w.Title -eq 'OpenDiveADK') { continue }
    $id = [int]$w.Pid
    if (-not $info.ContainsKey($id)) {
      $p = $null
      try { $p = Get-Process -Id $id -ErrorAction Stop } catch {}
      if ($p) { $info[$id] = @($p.ProcessName, (Get-AppLabel $p)) }
      else { $info[$id] = @('', '') }
    }
    [pscustomobject]@{ H = $w.Handle; Pid = $id; Name = $info[$id][0];
                       Label = $info[$id][1]; Title = $w.Title }
  }
}
function Find-AppWindow([string]$n) {
  $n = $n.Trim()
  if (-not $n) { return $null }
  $short = $n -replace '\s', ''
  $all = @(Get-AppWindows)
  foreach ($w in $all) { if ($w.Name -ieq $n -or $w.Name -ieq $short) { return $w } }
  foreach ($w in $all) { if ($w.Label -ieq $n -or $w.Title -ieq $n) { return $w } }
  foreach ($w in $all) { if (Test-Contains $w.Label $n) { return $w } }
  # Window titles last, skipping browsers so a tab mentioning another app
  # (e.g. "WeChat" in Chrome) never hijacks switching to that app.
  foreach ($w in $all) {
    if ($_BROWSER_PROCS -contains $w.Name.ToLower()) { continue }
    if (Test-Contains $w.Title $n) { return $w }
  }
  return $null
}
function Get-WindowList {
  $names = @(Get-AppWindows | ForEach-Object {
    if ($_.Label -and $_.Title -ne $_.Label) { $_.Label + ' (' + $_.Title + ')' }
    else { $_.Title }
  } | Select-Object -Unique -First 15)
  return ($names -join '; ')
}
function Show-AppWindow($w) {
  $h = $w.H
  if ([OD.Win]::IsIconic($h)) { [void][OD.Win]::ShowWindowAsync($h, 9) }
  # Windows only lets the process that got the last input change the
  # foreground window; a tap of Alt counts as input.
  [OD.Win]::keybd_event(0x12, 0, 0, [IntPtr]::Zero)
  [OD.Win]::keybd_event(0x12, 0, 2, [IntPtr]::Zero)
  [void][OD.Win]::SetForegroundWindow($h)
  Start-Sleep -Milliseconds 250
  [uint32]$front = 0
  [void][OD.Win]::GetWindowThreadProcessId([OD.Win]::GetForegroundWindow(), [ref]$front)
  return ([int]$front -eq $w.Pid)
}
function Test-BrowserShortcut([string]$path) {
  try {
    $target = (New-Object -ComObject WScript.Shell).CreateShortcut($path).TargetPath
    return ($target -match '(?i)chrome|msedge|firefox|brave|opera|vivaldi')
  } catch { return $false }
}
function Start-NamedApp([string]$n) {
  # Exact names first. Partial matches never pick browser web-app
  # shortcuts (e.g. a "WeChat" site installed from Chrome), which would
  # open the browser instead of the app.
  $app = $null
  try {
    $apps = @(Get-StartApps)
    $app = $apps | Where-Object { $_.Name -ieq $n } | Select-Object -First 1
    if (-not $app) {
      $app = $apps | Where-Object { $_.AppID -notmatch '_crx_' -and (Test-Contains $_.Name $n) } |
        Select-Object -First 1
    }
  } catch {}
  if ($app) { Start-Process ('shell:AppsFolder\' + $app.AppID); return $true }
  $links = @()
  foreach ($root in @(
      "$env:ProgramData\Microsoft\Windows\Start Menu\Programs",
      "$env:APPDATA\Microsoft\Windows\Start Menu\Programs")) {
    if (Test-Path $root) {
      $links += @(Get-ChildItem -Path $root -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue)
    }
  }
  $lnk = $links | Where-Object { $_.BaseName -ieq $n } | Select-Object -First 1
  if (-not $lnk) {
    $lnk = $links | Where-Object { (Test-Contains $_.BaseName $n) -and
                                   -not (Test-BrowserShortcut $_.FullName) } |
      Select-Object -First 1
  }
  if ($lnk) { Start-Process $lnk.FullName; return $true }
  foreach ($cmd in @($n, ($n -replace '\s', ''))) {
    try { Start-Process $cmd -ErrorAction Stop; return $true } catch {}
  }
  return $false
}
function Use-App([string]$n) {
  # Brings the app's window to the front, starting the app if needed, and
  # says which window is in front. Fails with the open windows listed, so
  # the caller can retry with the name Windows uses (e.g. "Weixin").
  if (-not $n) { return }
  $w = Find-AppWindow $n
  if (-not $w) {
    if (Start-NamedApp $n) {
      for ($i = 0; $i -lt 24 -and -not $w; $i++) {
        Start-Sleep -Milliseconds 250
        $w = Find-AppWindow $n
      }
    }
  }
  if (-not $w) {
    throw ('No open window matches "' + $n + '". Open windows: ' +
           (Get-WindowList) + '. Retry with one of these names.')
  }
  if (-not (Show-AppWindow $w) -and -not (Show-AppWindow $w)) {
    throw ('Windows did not bring "' + $w.Title + '" to the front.')
  }
  return ('in_front: ' + $w.Label + ' - ' + $w.Title)
}
"""

_OPEN_APP = _APP_HELPERS + r"""
Use-App $argv[0]
"""

_OPEN_URL = r"""
$url, $browser = $argv
$known = @{ 'google chrome' = 'chrome'; 'chrome' = 'chrome';
            'microsoft edge' = 'msedge'; 'edge' = 'msedge';
            'firefox' = 'firefox'; 'mozilla firefox' = 'firefox';
            'brave' = 'brave'; 'opera' = 'opera' }
if ($browser) {
  $exe = $known[$browser.Trim().ToLower()]
  if (-not $exe) { $exe = $browser -replace '\s', '' }
  Start-Process -FilePath $exe -ArgumentList ('"' + $url + '"')
} else {
  Start-Process $url
}
"""

_QUIT_APP = _APP_HELPERS + r"""
$w = Find-AppWindow $argv[0]
if (-not $w) { throw ('App is not running: ' + $argv[0]) }
[void](Get-Process -Id $w.Pid).CloseMainWindow()
"""

_LIST_APPS = _APP_HELPERS + r"""
Get-AppWindows | ForEach-Object {
  if ($_.Label -and $_.Title -ne $_.Label) { $_.Label + ' (' + $_.Title + ')' }
  else { $_.Title }
} | Sort-Object -Unique
"""

_SEARCH_FILES = r"""
$q = $argv[0]
$paths = @()
try {
  # The Windows Search index: fast, covers the user's libraries.
  $c = New-Object -ComObject ADODB.Connection
  $c.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
  $like = $q.Replace("'", "''").Replace('%', '[%]').Replace('_', '[_]')
  $rs = $c.Execute("SELECT TOP 200 System.ItemPathDisplay FROM SYSTEMINDEX WHERE System.FileName LIKE '%" + $like + "%'")
  while (-not $rs.EOF) { $paths += $rs.Fields.Item(0).Value; $rs.MoveNext() }
  $c.Close()
} catch {}
if ($paths.Count -eq 0) {
  $paths = Get-ChildItem -Path $HOME -Recurse -Depth 6 -Force `
    -Filter ('*' + $q + '*') -ErrorAction SilentlyContinue |
    Select-Object -First 200 -ExpandProperty FullName
}
$paths
"""

_SET_VOLUME = r"""
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
  int f(); int g(); int h(); int i();
  int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext);
  int j();
  int GetMasterVolumeLevelScalar(out float pfLevel);
  int k(); int l(); int m(); int n();
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid pguidEventContext);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
  int Activate(ref Guid id, int clsCtx, int activationParams, out IAudioEndpointVolume aev);
}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
  int f();
  int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice endpoint);
}
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject { }
public class OdAudio {
  public static void Set(float level) {
    var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
    IMMDevice dev = null;
    Marshal.ThrowExceptionForHR(enumerator.GetDefaultAudioEndpoint(0, 1, out dev));
    IAudioEndpointVolume epv = null;
    var id = typeof(IAudioEndpointVolume).GUID;
    Marshal.ThrowExceptionForHR(dev.Activate(ref id, 23, 0, out epv));
    Marshal.ThrowExceptionForHR(epv.SetMute(level <= 0, Guid.Empty));
    Marshal.ThrowExceptionForHR(epv.SetMasterVolumeLevelScalar(level, Guid.Empty));
  }
}
'@
[OdAudio]::Set([float]([int]$argv[0] / 100.0))
"""

_UIA = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$True_ = [System.Windows.Automation.Condition]::TrueCondition
function Get-Role($e) {
  return ($e.Current.ControlType.ProgrammaticName -replace '^ControlType\.', '')
}
function Get-Label($e) {
  $nm = $e.Current.Name
  if (-not $nm) { $nm = $e.Current.HelpText }
  if (-not $nm) { $nm = '' }
  return $nm
}
function Get-Pattern($e, $pattern) {
  $p = $null
  if ($e.TryGetCurrentPattern($pattern, [ref]$p)) { return $p }
  return $null
}
function Get-FrontWindow { return $AE::FromHandle([OD.Win]::GetForegroundWindow()) }
function Invoke-Element($e) {
  $p = Get-Pattern $e ([System.Windows.Automation.InvokePattern]::Pattern)
  if ($p) { $p.Invoke(); return }
  $p = Get-Pattern $e ([System.Windows.Automation.SelectionItemPattern]::Pattern)
  if ($p) { $p.Select(); return }
  $p = Get-Pattern $e ([System.Windows.Automation.TogglePattern]::Pattern)
  if ($p) { $p.Toggle(); return }
  $p = Get-Pattern $e ([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
  if ($p) { $p.Expand(); return }
  throw ((Get-Role $e) + ' "' + (Get-Label $e) + '" cannot be pressed.')
}
"""

_UI = _APP_HELPERS + _UIA + r"""
$appName, $mode, $roleName, $elementName, $newValue, $maxItems = $argv
$null = Use-App $appName
$win = Get-FrontWindow
$all = $win.FindAll($Scope::Descendants, $True_)
$found = 0
$out = New-Object System.Text.StringBuilder
foreach ($e in $all) {
  try { $r = Get-Role $e; $nm = Get-Label $e } catch { continue }
  if ($mode -eq 'read') {
    if ($nm) {
      $v = ''
      $vp = Get-Pattern $e ([System.Windows.Automation.ValuePattern]::Pattern)
      if ($vp) { $v = $vp.Current.Value }
      [void]$out.Append($r + "`t" + $nm + "`t" + $v + "`n")
      $found++
      if ($found -ge [int]$maxItems) { break }
    }
  } elseif ($r -ieq $roleName -and $nm -eq $elementName) {
    if ($mode -eq 'press') {
      Invoke-Element $e
    } else {
      $e.SetFocus()
      $vp = Get-Pattern $e ([System.Windows.Automation.ValuePattern]::Pattern)
      if (-not $vp) { throw ($roleName + ' "' + $elementName + '" has no value to set.') }
      $vp.SetValue($newValue)
    }
    'done'
    exit 0
  }
}
if ($mode -eq 'read') { $out.ToString(); exit 0 }
throw ('No ' + $roleName + ' named "' + $elementName + '" in the front window.')
"""

_MENU_HELPERS = r"""
function Get-MenuItems($parent) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    $AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuItem)
  return $parent.FindAll($Scope::Descendants, $cond)
}
function Get-PopupMenus {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    $AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::Menu)
  return $AE::RootElement.FindAll($Scope::Children, $cond)
}
function Get-MenuBar($win) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    $AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuBar)
  foreach ($bar in $win.FindAll($Scope::Descendants, $cond)) {
    if ((Get-Label $bar) -ne 'System') { return $bar }
  }
  throw 'This app has no menu bar. Use read_ui and press_ui, or shortcuts.'
}
"""

_LIST_MENUS = _APP_HELPERS + _UIA + _MENU_HELPERS + r"""
$null = Use-App $argv[0]
$bar = Get-MenuBar (Get-FrontWindow)
$out = New-Object System.Text.StringBuilder
$cond = New-Object System.Windows.Automation.PropertyCondition(
  $AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::MenuItem)
foreach ($top in $bar.FindAll($Scope::Children, $cond)) {
  $topName = Get-Label $top
  [void]$out.Append($topName + "`n")
  $ec = Get-Pattern $top ([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
  if (-not $ec) { continue }
  try {
    $ec.Expand()
    Start-Sleep -Milliseconds 250
    $items = @(Get-MenuItems $top)
    foreach ($menu in Get-PopupMenus) { $items += @(Get-MenuItems $menu) }
    foreach ($item in $items) {
      $n = Get-Label $item
      if ($n) { [void]$out.Append($topName + ' > ' + $n + "`n") }
    }
  } finally {
    try { $ec.Collapse() } catch {}
  }
}
$out.ToString()
"""

_CLICK_MENU = _APP_HELPERS + _UIA + _MENU_HELPERS + r"""
$appName = $argv[0]
$path = @($argv | Select-Object -Skip 1)
$null = Use-App $appName
$scopeEl = Get-MenuBar (Get-FrontWindow)
for ($i = 0; $i -lt $path.Count; $i++) {
  $want = $path[$i]
  $match = $null
  $pools = @($scopeEl)
  if ($i -gt 0) { $pools += @(Get-PopupMenus) }
  foreach ($pool in $pools) {
    foreach ($item in Get-MenuItems $pool) {
      if ((Get-Label $item) -ieq $want) { $match = $item; break }
    }
    if ($match) { break }
  }
  if (-not $match) { throw ('No menu item "' + $want + '".') }
  if ($i -eq $path.Count - 1) {
    Invoke-Element $match
  } else {
    $ec = Get-Pattern $match ([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    if ($ec) { $ec.Expand() } else { Invoke-Element $match }
    Start-Sleep -Milliseconds 250
    $scopeEl = $match
  }
}
'clicked'
"""

_SEND_KEYS = _APP_HELPERS + r"""
$null = Use-App $argv[0]
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.SendKeys]::SendWait($argv[1])
"""

_SENDKEYS_NAMES = {
    'return': '{ENTER}',
    'enter': '{ENTER}',
    'tab': '{TAB}',
    'space': ' ',
    'delete': '{BACKSPACE}',
    'backspace': '{BACKSPACE}',
    'forwarddelete': '{DELETE}',
    'escape': '{ESC}',
    'esc': '{ESC}',
    'home': '{HOME}',
    'end': '{END}',
    'pageup': '{PGUP}',
    'pagedown': '{PGDN}',
    'left': '{LEFT}',
    'right': '{RIGHT}',
    'up': '{UP}',
    'down': '{DOWN}',
    **{f'f{n}': f'{{F{n}}}' for n in range(1, 13)},
}
_SENDKEYS_MODIFIERS = {
    'command': '^',
    'control': '^',
    'shift': '+',
    'option': '%',
}
# Characters SendKeys treats as syntax; they are sent as {c}.
_SENDKEYS_SPECIAL = set('+^%~(){}[]')

_PERMISSION_HINTS = (
    (
        ('access is denied', 'unauthorizedaccess'),
        'Windows refused this. Apps running as administrator cannot be'
        ' controlled from a normal app: ask the user to do this step, or to'
        ' start the assistant the same way as that app.',
    ),
    (
        ('app is not running',),
        'The app is not running. Open it with open_app first, then retry.',
    ),
    (
        ('is not recognized as', 'parsererror', 'unexpected token',
         'missing closing'),
        'The script is invalid. Write it again in plain PowerShell (read'
        ' values from $argv), or use the screen instead.',
    ),
    (
        ('has no menu bar',),
        'Use read_ui and press_ui, a keyboard shortcut, or the screen.',
    ),
)


def powershell(script: str, args: Sequence[str] = ()) -> list[str]:
  """argv that runs `script` with `args` available as `$argv` (strings)."""
  encoded_args = ','.join(
      "'" + base64.b64encode(str(arg).encode('utf-8')).decode('ascii') + "'"
      for arg in args)
  prelude = (
      "$ErrorActionPreference = 'Stop'\n"
      '[Console]::OutputEncoding = [Text.Encoding]::UTF8\n'
      '$argv = [string[]]@(@(' + encoded_args + ') | ForEach-Object {'
      ' [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_)) })\n'
  )
  source = prelude + script
  return [*_POWERSHELL, '-EncodedCommand',
          base64.b64encode(source.encode('utf-16-le')).decode('ascii')]


def decode_powershell(argv: Sequence[str]) -> tuple[str, list[str]]:
  """Inverse of powershell(), for tests and logs: (script, args)."""
  source = base64.b64decode(argv[-1]).decode('utf-16-le')
  lines = source.split('\n', 3)
  listed = lines[2].split('@(@(', 1)[1].split(') | ForEach-Object', 1)[0]
  args = [base64.b64decode(chunk.strip().strip("'")).decode('utf-8')
          for chunk in listed.split(',')] if listed else []
  return lines[3], args


def sendkeys_sequence(key: str, modifiers: Sequence[str]) -> str:
  """SendKeys text for a key with modifiers, e.g. ('t', ['command']) -> ^t."""
  stripped = key.strip()
  name = stripped.lower() if len(stripped) > 1 else key
  if name in _SENDKEYS_NAMES:
    text = _SENDKEYS_NAMES[name]
  elif len(key) == 1:
    text = key.lower() if modifiers else key
    if text in _SENDKEYS_SPECIAL:
      text = '{' + text + '}'
  else:
    raise platforms.PlatformError(f'Unknown key {key!r}.')
  prefix = ''
  for modifier in modifiers:
    symbol = _SENDKEYS_MODIFIERS.get(modifier)
    if symbol is None:
      raise platforms.PlatformError(f'Unknown modifier {modifier!r}.')
    if symbol not in prefix:
      prefix += symbol
  return prefix + text


class Windows(platforms.Platform):
  """Windows 10 and 11."""

  key = 'windows'
  os_name = 'Windows'
  computer_name = 'PC'
  mod_key = 'ctrl'
  mod_label = 'Ctrl'
  alt_label = 'Alt'
  script_label = 'PowerShell'
  script_languages = ('powershell',)
  shell_label = 'PowerShell'
  ui_role_example = 'Button'
  script_tips = (
      'Scripts are Windows PowerShell 5.1; arguments arrive as the $argv'
      ' string array. read_ui / press_ui use UI Automation (roles like'
      ' Button, Edit, TabItem, ListItem) and work in most apps, including'
      ' browser tabs.')
  slow_shell_hint = (
      'Too slow. Never search the whole disk: use search_files, or look'
      ' only in the user folder.')

  def __init__(self):
    self._excluded = False

  # ---- Scripts and shell ------------------------------------------------------

  def detect_language(self, script, requested):
    del script, requested
    return 'powershell'

  def script_argv(self, script, language, args):
    del language
    return powershell(script, args)

  def shell_argv(self, command):
    return powershell(command)

  def permission_hint(self, error_text):
    lowered = error_text.lower()
    for needles, hint in _PERMISSION_HINTS:
      if any(needle in lowered for needle in needles):
        return hint
    return ''

  # ---- Apps -----------------------------------------------------------------

  def open_app_argv(self, app_name):
    return powershell(_OPEN_APP, [app_name])

  def open_url_argv(self, url, browser=''):
    return powershell(_OPEN_URL, [url, browser])

  def quit_app_argv(self, app_name):
    return powershell(_QUIT_APP, [app_name])

  def list_apps_argv(self):
    return powershell(_LIST_APPS)

  def search_files_argv(self, name_query):
    return powershell(_SEARCH_FILES, [name_query])

  def set_volume_argv(self, level):
    return powershell(_SET_VOLUME, [str(level)])

  # ---- Menus, accessibility tree, shortcuts ---------------------------------

  def list_menus_argv(self, app_name):
    return powershell(_LIST_MENUS, [app_name])

  def click_menu_argv(self, app_name, path):
    return powershell(_CLICK_MENU, [app_name, *path])

  def ui_argv(self, app_name, mode, role, name, value, max_items):
    return powershell(_UI, [app_name, mode, role, name, value,
                            str(max_items)])

  def shortcut_argv(self, app_name, key, modifiers):
    return powershell(_SEND_KEYS,
                      [app_name, sendkeys_sequence(key, modifiers)])

  # ---- Screen, clipboard, keys ---------------------------------------------

  def front_window_rect(self):
    """The topmost visible app window that is not the bot, in pixels."""
    try:
      import ctypes  # pylint: disable=g-import-not-at-top
      import os  # pylint: disable=g-import-not-at-top
      from ctypes import wintypes  # pylint: disable=g-import-not-at-top

      user32 = ctypes.windll.user32  # type: ignore[attr-defined]
      dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
      user32.GetForegroundWindow.restype = wintypes.HWND
      user32.GetWindow.restype = wintypes.HWND
      user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
      user32.GetWindowThreadProcessId.argtypes = [
          wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
      user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
      user32.IsWindowVisible.argtypes = [wintypes.HWND]
      user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
      user32.GetWindowRect.argtypes = [wintypes.HWND,
                                       ctypes.POINTER(wintypes.RECT)]
      dwmapi.DwmGetWindowAttribute.argtypes = [
          wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
      own = os.getpid()
      hwnd = user32.GetForegroundWindow()
      for _ in range(64):  # Walk down the z-order past the bot.
        if not hwnd:
          return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if (user32.IsWindowVisible(hwnd) and pid.value != own
            and user32.GetWindowTextLengthW(hwnd) > 0
            and not user32.GetWindowLongW(hwnd, -20) & 0x80):
          rect = wintypes.RECT()
          # The visible frame, without the invisible resize border.
          if dwmapi.DwmGetWindowAttribute(
              hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
          width, height = rect.right - rect.left, rect.bottom - rect.top
          if width > 50 and height > 50:
            return rect.left, rect.top, width, height
        hwnd = user32.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Could not read the front window', exc_info=True)
    return None

  def exclude_window_from_capture(self, title):
    """WDA_EXCLUDEFROMCAPTURE (Windows 10 2004+): captures skip the bot."""
    try:
      import ctypes  # pylint: disable=g-import-not-at-top

      user32 = ctypes.windll.user32  # type: ignore[attr-defined]
      hwnd = user32.FindWindowW(None, title)
      if not hwnd:
        return False
      self._excluded = bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))
    except Exception:  # pylint: disable=broad-exception-caught
      logging.debug('Could not exclude the window from capture',
                    exc_info=True)
      self._excluded = False
    return self._excluded

  def grab_screen(self):
    from PIL import ImageGrab  # pylint: disable=g-import-not-at-top

    return ImageGrab.grab(all_screens=False), self._excluded

  def clipboard_read(self):
    import ctypes  # pylint: disable=g-import-not-at-top
    import pyperclip  # pylint: disable=g-import-not-at-top

    count = int(ctypes.windll.user32.GetClipboardSequenceNumber())  # type: ignore[attr-defined]
    return count, str(pyperclip.paste() or '')

  def clipboard_write(self, text):
    import pyperclip  # pylint: disable=g-import-not-at-top

    pyperclip.copy(text)

  def map_keys(self, names):
    """Command/meta -> Ctrl and Option -> Alt; the Windows key is 'win'."""
    mapped = []
    for name in names:
      if name in ('command', 'meta'):
        name = 'ctrl'
      elif name == 'super':
        name = 'win'
      elif name == 'option':
        name = 'alt'
      if name not in mapped:
        mapped.append(name)
    return mapped
