"""The worker's skill library: built-in scripts plus ones it saved itself.

Saved skills live in ~/.opendiveadk/skills/<name>.json and are listed to
the task agent on every task, so the model can `load_skill` a script that
worked before instead of working it out again.
"""

import dataclasses
import json
import logging
import pathlib
import re
import threading

from opendiveadk import builtin_skills
from opendiveadk import platforms
from opendiveadk import preferences

_NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
_MAX_DESCRIPTION = 300
_MAX_CONTENT = 20000


@dataclasses.dataclass(frozen=True)
class SkillRecord:
  """One skill, as listed to the task agent.

  Attributes:
    name: Unique lowercase-with-dashes name.
    description: When to use it, shown to the model in the skill list.
    content: The full instructions and script, returned by load_skill.
    builtin: True for skills shipped with the app (cannot be overwritten).
  """

  name: str
  description: str
  content: str
  builtin: bool = False


class SkillLibrary:
  """Built-in plus saved skills. Thread-safe."""

  def __init__(self, directory: pathlib.Path | None = None):
    self._directory = directory or preferences.APP_DIR / 'skills'
    self._lock = threading.Lock()
    self._builtin = {
        name: SkillRecord(name, description, content, builtin=True)
        for name, description, content in builtin_skills.for_platform(
            platforms.current_key())
    }

  def all(self) -> list[SkillRecord]:
    """Built-in skills first, then saved ones by name."""
    saved = {}
    with self._lock:
      if self._directory.is_dir():
        for path in sorted(self._directory.glob('*.json')):
          try:
            data = json.loads(path.read_text(encoding='utf-8'))
            record = SkillRecord(
                name=str(data['name']),
                description=str(data['description']),
                content=str(data['content']),
            )
          except (OSError, ValueError, KeyError):
            logging.warning('Skipping unreadable skill %s', path)
            continue
          if _NAME.match(record.name) and record.name not in self._builtin:
            saved[record.name] = record
    return [*self._builtin.values(), *saved.values()]

  def save(self, name: str, description: str, content: str) -> SkillRecord:
    """Saves or replaces a learned skill. Raises ValueError if invalid."""
    name = name.strip().lower()
    if not _NAME.match(name):
      raise ValueError(
          'Skill names are lowercase letters, digits and dashes (max 64).'
      )
    if name in self._builtin:
      raise ValueError(f'{name} is a built-in skill; pick another name.')
    description = description.strip()
    if not description or len(description) > _MAX_DESCRIPTION:
      raise ValueError(f'Description must be 1-{_MAX_DESCRIPTION} characters.')
    if not content.strip() or len(content) > _MAX_CONTENT:
      raise ValueError(f'Content must be 1-{_MAX_CONTENT} characters.')
    record = SkillRecord(name, description, content)
    with self._lock:
      self._directory.mkdir(parents=True, exist_ok=True)
      path = self._directory / f'{name}.json'
      temp_path = path.with_suffix('.tmp')
      temp_path.write_text(
          json.dumps(
              {'name': name, 'description': description, 'content': content},
              indent=2,
          ),
          encoding='utf-8',
      )
      temp_path.replace(path)
    logging.info('Saved skill %s', name)
    return record
