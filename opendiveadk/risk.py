"""Decides whether a worker action runs, asks for approval, or is refused.

The model labels each action with an `effect` and a plain-English `summary`.
Static checks can raise the label (read -> change -> destructive) or block the
action outright, but never lower it. Pure Python so it is easy to test.
"""

from collections.abc import Mapping
import dataclasses
import enum
import re
from typing import Any

from opendiveadk import preferences


class Effect(enum.IntEnum):
  READ = 0
  CHANGE = 1
  DESTRUCTIVE = 2
  BLOCKED = 3


class Decision(enum.Enum):
  RUN = 'run'
  ASK = 'ask'
  DENY = 'deny'


@dataclasses.dataclass(frozen=True)
class Assessment:
  """The outcome of checking one tool call.

  Attributes:
    effect: Final effect after static checks.
    decision: What the gate does under the current approval mode.
    reason: Text for the approval card or the refusal.
  """

  effect: Effect
  decision: Decision
  reason: str


# Tools that only look, or only bring something to the front. They always run.
READ_ONLY_TOOLS = frozenset({
    'app_dictionary',
    'list_menu_items',
    'read_ui',
    'save_skill',
    'open_app',
    'open_url',
})
# Tools whose effect the model declares; unknown or missing means CHANGE.
DECLARED_EFFECT_TOOLS = frozenset({
    'run_script',
    'run_shell',
    'click_menu_item',
    'press_ui',
    'set_ui_value',
    'press_shortcut',
    'use_screen',
})

_EFFECT_NAMES = {
    'read': Effect.READ,
    'change': Effect.CHANGE,
    'destructive': Effect.DESTRUCTIVE,
}

# Never allowed, in any mode.
_BLOCKED_PATTERNS = (
    (re.compile(r'\bsudo\b'), 'uses sudo'),
    (re.compile(r'with\s+administrator\s+privileges', re.I),
     'asks for administrator privileges'),
    (re.compile(r'\b(curl|wget)\b[^|;&]*\|\s*(ba|z)?sh\b'),
     'pipes a download into a shell'),
    (re.compile(r'\b(curl|wget)\b[^|;&]*\|\s*python'),
     'pipes a download into Python'),
    (re.compile(r'\brm\s+(-\w*\s+)*(/|~|\$HOME)(\s|$)'),
     'deletes the disk or home folder'),
    (re.compile(r'\b(mkfs|diskutil\s+(erase|partition|zero))'), 'erases disks'),
    (re.compile(r'\bcsrutil\b|\bnvram\b|\bspctl\b'),
     'changes system security'),
    (re.compile(r'security\s+(find|dump)-[\w-]*password|dump-keychain'),
     'reads passwords from the keychain'),
    # Windows (PowerShell / cmd).
    (re.compile(r'-Verb\s+RunAs\b|\brunas\s+/user', re.I),
     'asks for administrator rights'),
    (re.compile(r'\b(iex|Invoke-Expression)\b.*\b(iwr|irm|Invoke-WebRequest'
                r'|Invoke-RestMethod|DownloadString|Net\.WebClient)\b'
                r'|\b(iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^|;]*\|'
                r'\s*(iex|Invoke-Expression)\b', re.I),
     'runs code downloaded from the internet'),
    (re.compile(r'\b(Format-Volume|Clear-Disk|Initialize-Disk|diskpart'
                r'|Remove-Partition|bcdedit|cipher\s+/w)\b', re.I),
     'erases or reconfigures disks'),
    (re.compile(r'\bRemove-Item\b[^;|]*\s(-Path\s+)?["\']?([a-z]:\\?|~|'
                r'\$HOME|\$env:USERPROFILE)["\']?(\s|$)', re.I),
     'deletes the disk or home folder'),
    (re.compile(r'\b(Set-ExecutionPolicy|Set-MpPreference|Disable-WindowsOptional'
                r'Feature|netsh\s+advfirewall)\b|\breg(\.exe)?\s+(add|delete)\s+'
                r'HKLM', re.I),
     'changes system security'),
    (re.compile(r'\b(Get-StoredCredential|vaultcmd|cmdkey\s+/list)\b|'
                r'Login\s+Data', re.I),
     'reads saved passwords'),
    # Linux.
    (re.compile(r'\b(pkexec|doas)\b|\bsu\s+(-|root)'),
     'asks for administrator rights'),
    (re.compile(r'\bdd\b[^;|&]*\bof=/dev/|\bwipefs\b|\bparted\b|\bfdisk\b'),
     'erases disks'),
    (re.compile(r'\bchmod\s+(-\w+\s+)*[0-7]*777\s+/(\s|$)'
                r'|:\(\)\s*\{\s*:\|:&\s*\}'),
     'damages the system'),
    (re.compile(r'secret-tool\s+lookup|\bkeyring\s+get\b'),
     'reads saved passwords'),
    # The settings folder (~/.opendiveadk) only: the app's own install
    # folder is often named opendiveadk too, and running its Python
    # (…/opendiveadk/.venv/bin/python3) is fine.
    (re.compile(r'\.opendiveadk\b'),
     "touches the assistant's own settings"),
)

# Irreversible or consequential actions.
_DESTRUCTIVE_PATTERNS = re.compile(
    r'\b(delete|remove|erase|empty\s+(the\s+)?trash|move\s+.*\bto\s+(the\s+)?trash'
    r'|send|reply|forward|post|submit|purchase|buy|pay|quit|shut\s*down|restart'
    r'|log\s*out|sleep|force|kill|killall|pkill|overwrite|unmount|eject'
    r'|Remove-Item|Stop-Process|Stop-Computer|Restart-Computer'
    r'|Clear-RecycleBin|Send-MailMessage|CloseMainWindow)\b',
    re.I,
)
_SHELL_DESTRUCTIVE = re.compile(
    r'(^|[\s;&|])(rm|rmdir|kill|killall|pkill|shutdown|reboot|launchctl'
    r'|systemctl\s+(stop|disable|poweroff|reboot)|del|erase|rd)\b'
    r'|\bgit\s+(push|reset\s+--hard|clean)'
    r'|\b(Remove-Item|Stop-Process|Stop-Computer|Restart-Computer'
    r'|Clear-RecycleBin|Clear-Content|Remove-ItemProperty|taskkill)\b',
    re.I,
)

# Signs that a "read" script changes something.
_SCRIPT_WRITES = re.compile(
    r'\b(make\s+new|delete|duplicate|move|save|close|quit|click|keystroke'
    r'|key\s+code|perform\s+action|do\s+shell\s+script|activate|launch|open'
    r'|send|set\s+(the\s+)?\w+(\s+\w+)?\s+of\b|set\s+value|set\s+volume'
    r'|\.make\(|\.delete\(|\.click\(|\.keystroke\(|\.open\(|\.activate\(\)'
    # PowerShell and bash.
    r'|\b(Set|New|Remove|Move|Copy|Rename|Start|Stop|Restart|Add|Clear|Out'
    r'|Send|Invoke)-\w+|\.(Invoke|Select|Toggle|SetValue|Expand|Send)\('
    r'|SendKeys|SendWait|\b(xdotool|wmctrl|xdg-open|gsettings\s+set|pactl'
    r'|amixer|notify-send|gio\s+launch|gtk-launch)\b|(?<![<>=!])>(?!=))',
    re.I,
)
_SHELL_WRITES = re.compile(
    r'(?<![<>=!])>(?!=)|\b(rm|mv|cp|mkdir|rmdir|touch|chmod|chown|ln|kill'
    r'|killall|open|osascript|defaults\s+write|tee|dd|truncate|pip|brew|npm'
    r'|git\s+(commit|push|checkout|reset|clean|add)|sed\s+-i|curl\s+.*-o'
    r'|wget|launchctl|networksetup|pmset|tmutil'
    # Linux and Windows.
    r'|xdg-open|xdotool|wmctrl|gsettings\s+set|pactl|amixer|systemctl|apt'
    r'|apt-get|dnf|yum|pacman|snap|flatpak|winget|choco|scoop|del|erase|copy'
    r'|move|ren|md|rd|start)\b'
    r'|\b(Set|New|Remove|Move|Copy|Rename|Start|Stop|Restart|Add|Clear|Out'
    r'|Send|Invoke|Install|Uninstall|Enable|Disable)-\w+',
    re.I,
)
_UI_DESTRUCTIVE_LABELS = re.compile(
    r'\b(delete|remove|erase|empty|send|quit|close|discard|don.t save|purchase'
    r'|buy|pay|submit|sign\s*out|log\s*out|restart|shut\s*down|trash)\b',
    re.I,
)


def _text_of(args: Mapping[str, Any]) -> str:
  parts = []
  for key in ('script', 'command', 'task', 'url', 'app_name', 'value', 'name'):
    value = args.get(key)
    if isinstance(value, str):
      parts.append(value)
  for key in ('path', 'args', 'modifiers'):
    value = args.get(key)
    if isinstance(value, list):
      parts.extend(str(item) for item in value)
  return '\n'.join(parts)


def is_destructive_label(text: str) -> bool:
  """True if a UI label or description reads like an irreversible action.

  E.g. "Delete", "the Send button", "Empty Trash", "Discard draft".
  """
  return bool(_UI_DESTRUCTIVE_LABELS.search(text or ''))


def classify(tool_name: str, args: Mapping[str, Any]) -> tuple[Effect, str]:
  """Returns the effect of a call and why it was raised, if it was."""
  text = _text_of(args)
  for pattern, why in _BLOCKED_PATTERNS:
    if pattern.search(text):
      return Effect.BLOCKED, f'Blocked: it {why}.'

  if tool_name in READ_ONLY_TOOLS:
    return Effect.READ, ''
  if tool_name not in DECLARED_EFFECT_TOOLS:
    return Effect.CHANGE, f'Unknown tool {tool_name}.'

  declared = _EFFECT_NAMES.get(str(args.get('effect', '')).lower())
  effect = declared if declared is not None else Effect.CHANGE
  why = '' if declared is not None else 'No effect was declared.'

  if tool_name == 'run_script':
    script = str(args.get('script', ''))
    if effect == Effect.READ and _SCRIPT_WRITES.search(script):
      effect, why = Effect.CHANGE, 'The script looks like it changes something.'
    if _DESTRUCTIVE_PATTERNS.search(script):
      effect, why = Effect.DESTRUCTIVE, 'The script deletes, sends or quits.'
  elif tool_name == 'run_shell':
    command = str(args.get('command', ''))
    if effect == Effect.READ and _SHELL_WRITES.search(command):
      effect, why = Effect.CHANGE, 'The command looks like it changes something.'
    if _SHELL_DESTRUCTIVE.search(command):
      effect, why = Effect.DESTRUCTIVE, 'The command deletes or stops things.'
  elif tool_name in ('click_menu_item', 'press_ui'):
    effect = max(effect, Effect.CHANGE)
    label = ' '.join(str(item) for item in args.get('path', []) or []) + ' ' + (
        str(args.get('name', ''))
    )
    if _UI_DESTRUCTIVE_LABELS.search(label):
      effect, why = Effect.DESTRUCTIVE, f'It clicks "{label.strip()}".'
  elif tool_name in ('set_ui_value', 'use_screen'):
    effect = max(effect, Effect.CHANGE)
  elif tool_name == 'press_shortcut':
    effect = max(effect, Effect.CHANGE)
    combo = {str(m).lower() for m in args.get('modifiers', []) or []}
    key = str(args.get('key', '')).lower()
    if ('command' in combo or 'cmd' in combo) and key in ('q', 'delete',
                                                          'backspace'):
      effect, why = Effect.DESTRUCTIVE, 'The shortcut quits or deletes.'
    elif combo & {'alt', 'option'} and key == 'f4':
      effect, why = Effect.DESTRUCTIVE, 'The shortcut closes the app.'
  return effect, why


def assess(
    tool_name: str, args: Mapping[str, Any], approval_mode: str
) -> Assessment:
  """Classifies a call and applies the approval mode."""
  effect, why = classify(tool_name, args)
  summary = str(args.get('summary', '')).strip() or tool_name
  if effect == Effect.BLOCKED:
    return Assessment(effect, Decision.DENY, why)
  if effect == Effect.READ:
    return Assessment(effect, Decision.RUN, summary)
  if approval_mode == preferences.APPROVAL_TURBO:
    return Assessment(effect, Decision.RUN, summary)
  reason = summary if not why else f'{summary}\n({why})'
  return Assessment(effect, Decision.ASK, reason)
