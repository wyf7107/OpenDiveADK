"""Builds the Live voice agent, and the screen-control agent the worker uses.

The voice agent stays thin: quick tools for instant one-step actions, and
`do_task`, which hands longer tasks to the native ADK worker.
"""

from collections.abc import Awaitable, Callable
import textwrap
from typing import Any

from google.adk.agents import Agent
from google.adk.tools.function_tool import FunctionTool
from google.genai import types

from opendiveadk import config
from opendiveadk import platforms
from opendiveadk import quick_tools

APP_NAME = 'opendiveadk'

_VOICE_INSTRUCTION = textwrap.dedent("""\
    You are ADK, a friendly voice assistant that lives on the user's %COMPUTER%.
    You talk with the user and get things done on their computer.

    How to work:
    - Keep spoken replies short: one or two sentences. No lists or markdown.
    - Keep a calm, steady, consistent speaking tone across turns, including
      when switching languages.
    - Quick tools (time, open or quit an app, open a URL, running apps, find
      files, volume) are instant: use them directly.
{routing}
      Say what the user wants done (switch to an existing tab, find, copy,
      send) without adding steps. Keep every limit the user gave, word for
      word (e.g. "do not send it yet", "only the first one"); never drop
      one. Names you heard may be misspelled or
      split; give them as heard, not as exact titles in quotes.
    - do_task runs in the background and can take a while. Call it once per
      request. Do not call it again or repeat yourself while it runs; its
      result arrives on its own. If the user asks, say it is still working.
    - When the result arrives, tell the user in one sentence. If it needs an
      answer from the user (which event, the exact recipient), ask, then call
      do_task again with the full request plus the answer.
    - If the result says the service is busy or a model is unavailable, say
      so once and suggest trying again or picking another model in the menu.
    - A result's copied_text is exactly what is on the clipboard. When the
      user asks what was copied, read copied_text; never guess it from the
      answer. Status "stopped" means the task did not finish: say so.
    - If something was denied or blocked, say so plainly; do not retry it.
    - If the user says stop, cancel, never mind or similar while a task is
      running, call stop_task right away, then confirm in a few words. Never
      say a task stopped without calling stop_task.
    - If do_task says it is busy with an earlier task, ask whether to stop
      that one; if yes, call stop_task, then call do_task with the new
      request.
    - A do_task result with status "cancelled" was stopped on purpose: do
      not announce it again.
    - When you get an "Approval needed" message, ask the user one short
      question that says what will happen ("Can I type the message into
      the chat box?"). Then call answer_approval with true for yes (allow,
      go ahead, sure) or false for no. Never answer it without asking. The
      user may also tap Allow or Deny on the bot instead.
    """)

# Who does what: by default every task goes to the worker (do_task).
# The app replaces this with live_acts.ROUTING (the voice model acts).
DEFAULT_ROUTING = textwrap.indent(textwrap.dedent("""\
    - For anything else on the computer (calendar, reminders, notes, messages,
      browser tabs, settings, files, any app), say one short phrase like "On
      it" once, then call do_task with one complete, self-contained request:
      include exact names, text, and dates as ISO 8601 local times."""),
    '    ')

_SCREEN_INSTRUCTION = textwrap.dedent("""\
    You operate a %OS% desktop by looking at screenshots and using the mouse
    and keyboard. Complete the single task you are given, then reply with one
    short sentence saying what you did or why you could not.
    Use %MOD% for shortcuts. Never send messages, delete
    files, buy things or change settings unless the task explicitly says so.
    """)

TaskRunner = Callable[[str], Awaitable[dict[str, Any]]]
TaskStopper = Callable[[], Awaitable[dict[str, Any]]]


def build_screen_operator(settings: config.Settings) -> Agent:
  """Returns the computer-use agent that drives the desktop GUI."""
  # Imported lazily: needs pyautogui, Pillow and OS permissions.
  from google.adk.tools.computer_use.computer_use_toolset import ComputerUseToolset  # pylint: disable=g-import-not-at-top
  from opendiveadk import desktop_computer  # pylint: disable=g-import-not-at-top

  return Agent(
      model=settings.computer_use_model,
      name='screen_operator',
      description='Operates any app by looking at the screen.',
      instruction=platforms.current().render(_SCREEN_INSTRUCTION),
      tools=[ComputerUseToolset(computer=desktop_computer.DesktopComputer())],
  )


def make_screen_runner(
    settings: config.Settings,
) -> Callable[[str], Awaitable[str]]:
  """Returns `run(task) -> report` that runs the screen agent once."""
  from google.adk.runners import InMemoryRunner  # pylint: disable=g-import-not-at-top
  from google.genai import types  # pylint: disable=g-import-not-at-top

  async def run(task: str) -> str:
    runner = InMemoryRunner(
        agent=build_screen_operator(settings), app_name='screen_operator'
    )
    try:
      session = await runner.session_service.create_session(
          app_name='screen_operator', user_id='local_user'
      )
      report = ''
      async for event in runner.run_async(
          user_id='local_user',
          session_id=session.id,
          new_message=types.Content(role='user', parts=[types.Part(text=task)]),
      ):
        if event.content and event.content.parts:
          text = ''.join(part.text or '' for part in event.content.parts)
          if text.strip():
            report = text.strip()
      return report or 'Finished without a report.'
    finally:
      await runner.close()

  return run


def build_voice_agent(
    voice_model: str,
    tools: quick_tools.QuickTools,
    run_task: TaskRunner,
    stop_running_task: TaskStopper | None = None,
    answer_pending_approval: (
        Callable[[bool], Awaitable[dict[str, Any]]] | None) = None,
    extra_tools: tuple[Callable[..., Any], ...] = (),
    extra_instruction: str = '',
    routing: str = '',
    thinking: dict[str, Any] | None = None,
) -> Agent:
  """Returns the root Live agent the voice session runs.

  `thinking` (e.g. {'thinking_level': 'MINIMAL'}) limits how long the voice
  model reasons before it answers or acts; None keeps the model's default.
  """

  async def do_task(request: str) -> dict[str, Any]:
    """Has the Mac worker carry out a task and returns its result.

    Use for anything the quick tools cannot do. The worker can control any
    app, asks the user to approve changes on screen, and checks its work.

    Args:
      request: One complete, self-contained instruction with exact names,
        text, and ISO 8601 local dates and times.
    """
    return await run_task(request)

  async def stop_task() -> dict[str, Any]:
    """Stops the task do_task is running, right away.

    Call when the user says stop, cancel or never mind during a task.
    """
    if stop_running_task is None:
      return {'ok': False, 'error': 'Stopping is not available.'}
    return await stop_running_task()

  async def answer_approval(approved: bool) -> dict[str, Any]:
    """Answers the approval the running task is waiting for.

    Call after asking the user about an "Approval needed" message: True if
    they said yes (allow, go ahead), False if they said no.

    Args:
      approved: The user's answer.
    """
    if answer_pending_approval is None:
      return {'ok': False, 'error': 'Approving by voice is not available.'}
    return await answer_pending_approval(bool(approved))

  task_tool = FunctionTool(do_task)
  # Long tasks must not freeze the conversation: the model keeps listening
  # and talking while the task runs, and speaks the result when the user is
  # not talking (ADK live tools: behavior + response_scheduling).
  task_tool.behavior = types.Behavior.NON_BLOCKING
  task_tool.response_scheduling = types.FunctionResponseScheduling.WHEN_IDLE

  return Agent(
      model=voice_model,
      name='opendiveadk',
      description='Voice assistant that operates the computer.',
      instruction=platforms.current().render(_VOICE_INSTRUCTION.replace(
          '{routing}', routing or DEFAULT_ROUTING) + extra_instruction),
      tools=[*tools.all_tools(), task_tool, stop_task, answer_approval,
             *extra_tools],
      generate_content_config=(
          types.GenerateContentConfig(
              thinking_config=types.ThinkingConfig(**thinking))
          if thinking else None),
  )
