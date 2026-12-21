"""Instant tools for the voice agent: common one-step actions with no model
round trip. Everything else goes to the native ADK worker (see task_agent.py).

Values from the model reach scripts only as arguments, never as script
text. The command lines come from the platform layer (macOS, Windows, Linux).
"""

import asyncio
from collections.abc import Callable, Sequence
import datetime
import subprocess
from typing import Any
import urllib.parse

from opendiveadk import platforms

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
ToolResult = dict[str, Any]

_COMMAND_TIMEOUT_S = 30
_MAX_RESULTS = 25


def _default_runner(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
  return platforms.run_command(args, _COMMAND_TIMEOUT_S)


class QuickTools:
  """Async quick tools exposed directly to the Live agent."""

  def __init__(
      self,
      runner: CommandRunner = _default_runner,
      now: Callable[[], datetime.datetime] = lambda: datetime.datetime.now(
          datetime.timezone.utc
      ).astimezone(),
      platform: platforms.Platform | None = None,
  ):
    self._runner = runner
    self._platform = platform or platforms.current()
    self._now = now

  def all_tools(self) -> list[Callable[..., Any]]:
    """Returns the bound tool methods to register on the agent."""
    return [
        self.get_current_time,
        self.open_app,
        self.quit_app,
        self.list_running_apps,
        self.open_url,
        self.search_files,
        self.set_volume,
    ]

  async def _run(self, args: Sequence[str]) -> ToolResult:
    try:
      completed = await asyncio.to_thread(self._runner, args)
    except FileNotFoundError:
      return {'ok': False, 'error': f'Command not found: {args[0]}'}
    except subprocess.TimeoutExpired:
      return {'ok': False, 'error': f'Timed out running {args[0]}'}
    result: ToolResult = {'ok': completed.returncode == 0}
    if completed.stdout.strip():
      result['output'] = completed.stdout.strip()
    if completed.returncode != 0:
      result['error'] = completed.stderr.strip() or 'Unknown error'
    return result

  async def get_current_time(self) -> ToolResult:
    """Returns the current local date, time, weekday and time zone."""
    now = self._now()
    return {
        'ok': True,
        'local_time': now.isoformat(timespec='minutes'),
        'weekday': now.strftime('%A'),
        'time_zone': now.tzname() or '',
    }

  async def open_app(self, app_name: str) -> ToolResult:
    """Opens an application, or brings it to the front if it is running.

    Args:
      app_name: Application name, e.g. "Google Chrome", "Notes", "Spotify".
    """
    return await self._run(self._platform.open_app_argv(app_name))

  async def quit_app(self, app_name: str) -> ToolResult:
    """Asks a running application to quit. Apps still prompt to save work.

    Args:
      app_name: Name of the running application.
    """
    return await self._run(self._platform.quit_app_argv(app_name))

  async def list_running_apps(self) -> ToolResult:
    """Lists the names of foreground applications that are running."""
    result = await self._run(self._platform.list_apps_argv())
    if result['ok']:
      result['apps'] = [line.strip() for line in
                        result.pop('output', '').splitlines() if line.strip()]
    return result

  async def open_url(self, url: str) -> ToolResult:
    """Opens a web page in the default browser.

    Args:
      url: An http or https URL.
    """
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme not in ('http', 'https'):
      return {'ok': False, 'error': 'Only http and https URLs are allowed.'}
    return await self._run(self._platform.open_url_argv(url))

  async def search_files(self, name_query: str) -> ToolResult:
    """Finds files by name (Spotlight, Windows Search or locate).

    Args:
      name_query: Part of the file name to look for.
    """
    result = await self._run(self._platform.search_files_argv(name_query))
    if result['ok']:
      paths = [line.strip() for line in result.pop('output', '').splitlines()
               if line.strip()]
      result['paths'] = paths[:_MAX_RESULTS]
      result['total_matches'] = len(paths)
    return result

  async def set_volume(self, level: int) -> ToolResult:
    """Sets the system output volume.

    Args:
      level: Volume from 0 (mute) to 100.
    """
    level = max(0, min(100, int(level)))
    return await self._run(self._platform.set_volume_argv(level))
