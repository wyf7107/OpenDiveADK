"""Runtime settings for OpenDiveADK, read from environment variables.

All settings have defaults so the app runs with only GOOGLE_API_KEY set.
"""

import dataclasses
import os


def _env_bool(name: str, default: bool) -> bool:
  raw = os.environ.get(name)
  if raw is None:
    return default
  return raw.strip().lower() in ('1', 'true', 'yes', 'on')


@dataclasses.dataclass(frozen=True)
class Settings:
  """Assistant settings.

  Attributes:
    live_model: Default Gemini Live model for the voice conversation. The
      bot's menu can change it; the choice is saved in preferences.
    worker_model: Default model for script-only tasks.
    computer_use_model: Gemini computer-use model for the GUI fallback agent.
    voice_name: Prebuilt voice for spoken replies.
    enable_computer_use: Whether to expose the screenshot-and-click fallback.
    barge_in: If True, the mic stays open while the assistant speaks so you can
      interrupt it. Only enable this with headphones; otherwise the assistant
      hears itself through the speakers.
    confirm_timeout_s: How long to wait for the user to approve a sensitive
      action before treating it as denied.
    debug: Opens the web inspector for the UI.
  """

  live_model: str = 'gemini-3.8-live'
  worker_model: str = 'gemini-flash-latest'
  computer_use_model: str = 'gemini-flash-latest'
  voice_name: str = 'Puck'
  enable_computer_use: bool = True
  barge_in: bool = False
  confirm_timeout_s: float = 60.0
  debug: bool = False


def load_settings() -> Settings:
  """Builds Settings from ASSISTANT_* environment variables."""
  defaults = Settings()
  return Settings(
      live_model=os.environ.get('ASSISTANT_LIVE_MODEL', defaults.live_model),
      worker_model=os.environ.get(
          'ASSISTANT_WORKER_MODEL', defaults.worker_model
      ),
      computer_use_model=os.environ.get(
          'ASSISTANT_COMPUTER_USE_MODEL', defaults.computer_use_model
      ),
      voice_name=os.environ.get('ASSISTANT_VOICE', defaults.voice_name),
      enable_computer_use=_env_bool(
          'ASSISTANT_COMPUTER_USE', defaults.enable_computer_use
      ),
      barge_in=_env_bool('ASSISTANT_BARGE_IN', defaults.barge_in),
      confirm_timeout_s=float(
          os.environ.get(
              'ASSISTANT_CONFIRM_TIMEOUT_S', defaults.confirm_timeout_s
          )
      ),
      debug=_env_bool('ASSISTANT_DEBUG', defaults.debug),
  )
