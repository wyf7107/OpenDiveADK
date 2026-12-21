# Contributing to OpenDiveADK

Thanks for helping! Bug reports, fixes and new platform support are all
welcome.

## Reporting a bug

Open an issue with:

- your OS and version (and, on Linux, the desktop and whether it is X11);
- what you said or asked for, and what happened instead;
- the relevant part of `~/.opendiveadk/opendiveadk.log`. Check it for
  anything private (it contains what you said and app names) before you
  paste it.

## Making a change

1. Fork the repository and create a branch.
2. Set up a development install:

   ```sh
   python -m venv .venv
   source .venv/bin/activate      # Windows: .venv\Scripts\activate
   pip install -e .
   ```

3. Make your change, with tests. Run them:

   ```sh
   python -m unittest discover -s tests -p "*_test.py"
   ```

4. Open a pull request that says what changed and how you tested it, on
   which OS.

## Guidelines

- **General, not per task.** Prefer improving a general capability (seeing
  the screen, clicking, scripts, the accessibility tree) over adding a tool
  for one specific app or task.
- **Speed matters.** Every extra model call costs seconds. Avoid steps that
  only re-check a result.
- **All three OSes.** OS-specific code belongs in `opendiveadk/platforms/`.
  If you add a capability, add it for macOS, Windows and Linux, or say in the
  pull request which OS still needs it.
- **Values are data.** Pass anything that comes from the model to scripts as
  arguments (argv, `$argv`, `$1`), never by pasting it into script text.
- **Safety rules** live in `opendiveadk/risk.py`; changes there need tests in
  `tests/risk_test.py` or `tests/platforms_test.py`.

By contributing, you agree that your contributions are licensed under the
Apache License 2.0.
