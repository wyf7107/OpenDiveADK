"""Lists the Gemini models the user's API key can use, for the model menu."""

from collections.abc import Iterable
import dataclasses
import logging
import re

_VERSION = re.compile(r'^gemini-(\d+)(?:\.(\d+))?')


def gemini_version(name: str) -> tuple[int, int]:
  """(major, minor) of a Gemini model name; (0, 0) if it has none."""
  match = _VERSION.match(name)
  if not match:
    return (0, 0)
  return (int(match.group(1)), int(match.group(2) or 0))

# Model families that are not general chat/agent models.
_NOT_AGENT_MODELS = (
    'embedding',
    'tts',
    'image',
    'imagen',
    'veo',
    'aqa',
    'computer-use',
    'learnlm',
)


@dataclasses.dataclass(frozen=True)
class ModelChoices:
  """Model names (without the "models/" prefix) for each menu.

  Attributes:
    voice: Models that support the Live API (bidiGenerateContent).
    worker: Models that support generateContent and suit tool use.
    screen: Models for screen control: the computer-use tool is built into
      Gemini 3 and later, plus any dedicated "computer-use" models.
  """

  voice: tuple[str, ...]
  worker: tuple[str, ...]
  screen: tuple[str, ...] = ()


def classify_models(models: Iterable[object]) -> ModelChoices:
  """Splits google.genai Model objects into voice and worker choices."""
  voice, worker, screen = set(), set(), set()
  for model in models:
    name = (getattr(model, 'name', '') or '').removeprefix('models/')
    actions = set(getattr(model, 'supported_actions', None) or ())
    if not name.startswith('gemini'):
      continue
    if 'bidiGenerateContent' in actions:
      voice.add(name)
    if 'generateContent' in actions and (
        'computer-use' in name
        or (gemini_version(name)[0] >= 3
            and not any(word in name for word in _NOT_AGENT_MODELS)
            and 'live' not in name and 'native-audio' not in name)
    ):
      screen.add(name)
    if 'generateContent' in actions and not any(
        word in name for word in _NOT_AGENT_MODELS
    ) and 'live' not in name and 'native-audio' not in name:
      worker.add(name)
  return ModelChoices(
      voice=tuple(sorted(voice, reverse=True)),
      worker=tuple(sorted(worker, reverse=True)),
      screen=tuple(sorted(screen, reverse=True)),
  )


def fetch_model_choices(api_key: str) -> ModelChoices:
  """Asks the Gemini API which models the key can use.

  Returns empty choices when the list call fails (offline, bad key); the menu
  then shows only the current models.
  """
  try:
    from google import genai  # pylint: disable=g-import-not-at-top

    from google.genai import types  # pylint: disable=g-import-not-at-top

    # Live (bidiGenerateContent) models are only listed by v1beta.
    client = genai.Client(
        api_key=api_key, http_options=types.HttpOptions(api_version='v1beta')
    )
    choices = classify_models(client.models.list())
  except Exception:  # pylint: disable=broad-exception-caught
    logging.warning('Could not list Gemini models', exc_info=True)
    choices = ModelChoices(voice=(), worker=())
  return choices


def with_current(choices: tuple[str, ...], current: str) -> list[str]:
  """Returns the choices with the current model first if it is missing."""
  return list(choices) if current in choices else [current, *choices]


def best_model(choices: tuple[str, ...], prefer: str = 'flash') -> str | None:
  """Picks the newest model, preferring names containing `prefer` (speed)."""
  if not choices:
    return None
  return max(
      choices,
      key=lambda name: (prefer in name, gemini_version(name), name),
  )
