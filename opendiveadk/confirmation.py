"""Human-in-the-loop approval for sensitive actions (sending, deleting, ...).

Tools call `await confirmer.request(...)` and only proceed on True. The UI
implementation shows an Allow / Deny card on the bot; tests use a stub.
"""

import abc
import asyncio
import dataclasses
import itertools
import logging
from typing import Callable


class Confirmer(abc.ABC):
  """Asks the user to approve an action."""

  @abc.abstractmethod
  async def request(self, title: str, detail: str) -> bool:
    """Returns True if the user approved the action."""


class AutoDenyConfirmer(Confirmer):
  """Denies everything. Safe default when no UI is attached."""

  async def request(self, title: str, detail: str) -> bool:
    del title, detail  # Unused.
    return False


@dataclasses.dataclass(frozen=True)
class ConfirmationPrompt:
  """A pending approval shown to the user.

  Attributes:
    prompt_id: Identifier the UI echoes back with the decision.
    title: Short summary, e.g. "Send iMessage".
    detail: Exactly what will happen, e.g. recipient and message text.
  """

  prompt_id: str
  title: str
  detail: str


class UiConfirmer(Confirmer):
  """Shows a prompt in the UI and waits for `resolve()` from the UI thread.

  Must be used from a single asyncio event loop. `resolve` is thread-safe.
  """

  def __init__(
      self,
      show_prompt: Callable[[ConfirmationPrompt], None],
      hide_prompt: Callable[[str], None],
      timeout_s: float,
  ):
    self._show_prompt = show_prompt
    self._hide_prompt = hide_prompt
    self._timeout_s = timeout_s
    self._pending: dict[str, asyncio.Future[bool]] = {}
    self._ids = itertools.count(1)
    self._loop: asyncio.AbstractEventLoop | None = None

  async def request(self, title: str, detail: str) -> bool:
    self._loop = asyncio.get_running_loop()
    prompt = ConfirmationPrompt(
        prompt_id=f'confirm-{next(self._ids)}', title=title, detail=detail
    )
    future: asyncio.Future[bool] = self._loop.create_future()
    self._pending[prompt.prompt_id] = future
    logging.info(
        'Approval card: %s | %s', title, detail.splitlines()[0][:160]
        if detail else '')
    self._show_prompt(prompt)
    try:
      return await asyncio.wait_for(future, timeout=self._timeout_s)
    except asyncio.TimeoutError:
      return False
    finally:
      self._pending.pop(prompt.prompt_id, None)
      self._hide_prompt(prompt.prompt_id)

  def resolve(self, prompt_id: str, approved: bool) -> None:
    """Records the user's decision. Safe to call from any thread."""
    if self._loop is None:
      return
    self._loop.call_soon_threadsafe(self._set_result, prompt_id, approved)

  def deny_all(self) -> None:
    """Denies every pending prompt, e.g. when the session ends."""
    for prompt_id in list(self._pending):
      self.resolve(prompt_id, False)

  def _set_result(self, prompt_id: str, approved: bool) -> None:
    future = self._pending.get(prompt_id)
    if future is not None and not future.done():
      future.set_result(approved)
