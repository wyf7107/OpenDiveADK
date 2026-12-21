"""Skills the worker starts with: scripts already written and tested, per OS.

They are knowledge, not tools: the worker loads one with `load_skill` and runs
its script through the general `run_script` tool. New skills the worker saves
after a success live next to these (see skills.py).
"""

import textwrap

_MAKE_DATE = textwrap.dedent("""\
    on makeDate(y, mo, d, h, mi)
      set dt to current date
      set day of dt to 1
      set year of dt to y as integer
      set month of dt to mo as integer
      set day of dt to d as integer
      set hours of dt to h as integer
      set minutes of dt to mi as integer
      set seconds of dt to 0
      return dt
    end makeDate
    """)

_ADD_EVENT = _MAKE_DATE + textwrap.dedent("""\
    on run argv
      set {t, calName, y, mo, d, h, mi, dur, loc, nts} to argv
      set startDate to my makeDate(y, mo, d, h, mi)
      set endDate to startDate + (dur as integer) * minutes
      tell application "Calendar"
        if calName is "" then
          set targetCal to first calendar whose writable is true
        else
          set targetCal to calendar calName
        end if
        tell targetCal
          make new event at end of events with properties ¬
            {summary:t, start date:startDate, end date:endDate, ¬
             location:loc, description:nts}
        end tell
        return name of targetCal
      end tell
    end run
    """)

_LIST_EVENTS = _MAKE_DATE + textwrap.dedent("""\
    on run argv
      set {y, mo, d} to argv
      set dayStart to my makeDate(y, mo, d, 0, 0)
      set dayEnd to dayStart + 1 * days
      set output to ""
      tell application "Calendar"
        repeat with cal in calendars
          set evs to (every event of cal whose start date ≥ dayStart ¬
            and start date < dayEnd)
          repeat with ev in evs
            set output to output & (start date of ev as «class isot» ¬
              as string) & tab & (summary of ev) & tab & (name of cal) ¬
              & linefeed
          end repeat
        end repeat
      end tell
      return output
    end run
    """)

_FIND_EVENTS = _MAKE_DATE + textwrap.dedent("""\
    on run argv
      set {q, y, mo, d} to argv
      set dayStart to my makeDate(y, mo, d, 0, 0)
      set dayEnd to dayStart + 1 * days
      set output to ""
      tell application "Calendar"
        repeat with cal in calendars
          set evs to (every event of cal whose start date ≥ dayStart ¬
            and start date < dayEnd and summary contains q)
          repeat with ev in evs
            set output to output & (uid of ev) & tab & (start date of ev ¬
              as «class isot» as string) & tab & (summary of ev) & tab ¬
              & (name of cal) & linefeed
          end repeat
        end repeat
      end tell
      return output
    end run
    """)

_DELETE_EVENT = textwrap.dedent("""\
    on run argv
      set {eventUid, calName} to argv
      tell application "Calendar"
        tell calendar calName
          delete (first event whose uid is eventUid)
        end tell
      end tell
    end run
    """)

_CREATE_REMINDER = _MAKE_DATE + textwrap.dedent("""\
    on run argv
      set {t, listName, hasDue, y, mo, d, h, mi} to argv
      tell application "Reminders"
        if listName is "" then
          set targetList to default list
        else
          set targetList to list listName
        end if
        if hasDue is "1" then
          set dueDate to my makeDate(y, mo, d, h, mi)
          make new reminder at end of reminders of targetList ¬
            with properties {name:t, due date:dueDate}
        else
          make new reminder at end of reminders of targetList ¬
            with properties {name:t}
        end if
        return name of targetList
      end tell
    end run
    """)

_CREATE_NOTE = textwrap.dedent("""\
    on run argv
      set {t, b} to argv
      tell application "Notes"
        make new note with properties {name:t, body:b}
      end tell
    end run
    """)

_SEND_IMESSAGE = textwrap.dedent("""\
    on run argv
      set {who, msg} to argv
      tell application "Messages"
        set svc to 1st account whose service type = iMessage
        send msg to participant who of svc
      end tell
    end run
    """)

_CHROMIUM_NEW_TAB = textwrap.dedent("""\
    on run argv
      set targetUrl to item 1 of argv
      tell application "{browser}"
        activate
        if (count of windows) is 0 then make new window
        tell front window
          if targetUrl is "" then
            make new tab at end of tabs
          else
            make new tab at end of tabs with properties {{URL:targetUrl}}
          end if
        end tell
      end tell
    end run
    """)

_SAFARI_NEW_TAB = textwrap.dedent("""\
    on run argv
      set targetUrl to item 1 of argv
      tell application "Safari"
        activate
        if (count of windows) is 0 then make new document
        tell front window
          set newTab to make new tab at end of tabs
          if targetUrl is not "" then set URL of newTab to targetUrl
          set current tab to newTab
        end tell
      end tell
    end run
    """)


_TERMINAL_LAST_LINES = textwrap.dedent("""\
    on run argv
      set n to (item 1 of argv) as integer
      set toClipboard to (item 2 of argv) is "1"
      tell application "Terminal"
        set allText to history of selected tab of front window
      end tell
      set ls to paragraphs of allText
      -- Ignore blank lines at the end (below the prompt).
      repeat while (count of ls) > 0 and (item -1 of ls) is ""
        if (count of ls) is 1 then
          set ls to {}
        else
          set ls to items 1 thru -2 of ls
        end if
      end repeat
      if (count of ls) is 0 then return ""
      set startIndex to (count of ls) - n + 1
      if startIndex < 1 then set startIndex to 1
      set AppleScript's text item delimiters to linefeed
      set out to (items startIndex thru -1 of ls) as text
      if toClipboard then set the clipboard to out
      return out
    end run
    """)


def _skill_text(how: str, script: str) -> str:
  return f'{textwrap.dedent(how).strip()}\n\nScript:\n{script}'


# (name, description, content)
MAC_SKILLS = (
    (
        'calendar-add-event',
        'Add an event to the macOS Calendar app.',
        _skill_text(
            """
            Call run_script with language "applescript", effect "change" and
            args: [title, calendar_name ("" = first writable calendar), year,
            month, day, hour, minute, duration_minutes, location, notes].
            All args are strings; times are local. Returns the calendar name.
            """,
            _ADD_EVENT,
        ),
    ),
    (
        'calendar-list-events',
        'List Calendar events that start on a given day.',
        _skill_text(
            """
            Call run_script with language "applescript", effect "read" and
            args: [year, month, day]. Output lines are
            "start<TAB>title<TAB>calendar".
            """,
            _LIST_EVENTS,
        ),
    ),
    (
        'calendar-delete-event',
        'Delete (remove) a Calendar event by title and day.',
        _skill_text(
            """
            Two steps. 1) Find it: run_script, effect "read", with the FIND
            script and args [title_contains, year, month, day]. Output lines
            are "uid<TAB>start<TAB>title<TAB>calendar". If several match, ask
            the user which one. 2) Delete it: run_script, effect
            "destructive", with the DELETE script and args [uid, calendar].

            FIND script:
            """,
            _FIND_EVENTS + '\nDELETE script:\n' + _DELETE_EVENT,
        ),
    ),
    (
        'reminders-create',
        'Create a reminder in the macOS Reminders app, with an optional due'
        ' time.',
        _skill_text(
            """
            Call run_script with language "applescript", effect "change" and
            args: [title, list_name ("" = default list), has_due ("1" or "0"),
            year, month, day, hour, minute]. With has_due "0" pass "0" for
            the date parts. Returns the list name.
            """,
            _CREATE_REMINDER,
        ),
    ),
    (
        'notes-create',
        'Create a note in the macOS Notes app.',
        _skill_text(
            """
            Call run_script with language "applescript", effect "change" and
            args: [title, body]. The body may use basic HTML.
            """,
            _CREATE_NOTE,
        ),
    ),
    (
        'messages-send-imessage',
        'Send an iMessage with the Messages app.',
        _skill_text(
            """
            First read the recipient and text back to the user. Then call
            run_script with language "applescript", effect "destructive" and
            args: [recipient (phone with country code, or Apple ID email),
            message].
            """,
            _SEND_IMESSAGE,
        ),
    ),
    (
        'browser-new-tab',
        'Open a new tab (optionally with a URL) in Google Chrome, another'
        ' Chromium browser, or Safari.',
        _skill_text(
            """
            Call run_script with language "applescript", effect "change" and
            args: [url] ("" for a blank tab). For Chrome, Brave Browser,
            Microsoft Edge or Chromium use the CHROMIUM script with {browser}
            replaced by the exact app name. For Safari use the SAFARI script.
            Simpler alternative: press_shortcut key "t" with ["command"] in
            that app.

            CHROMIUM script:
            """,
            _CHROMIUM_NEW_TAB.replace('{{', '{').replace('}}', '}')
            + '\nSAFARI script:\n'
            + _SAFARI_NEW_TAB,
        ),
    ),
    (
        'terminal-copy-last-lines',
        'Read or copy the last N lines of text from the front Terminal'
        ' window (no selecting or clicking needed).',
        _skill_text(
            """
            Call run_script with language "applescript", effect "change"
            and args: [n, "1"] to copy the last n non-empty lines to the
            clipboard (use [n, "0"] and effect "read" to only read them).
            Returns the text. It reads Terminal's own scroll history, so do
            not select or copy by hand, and do not re-check the clipboard.
            Note: if the assistant itself runs in Terminal, the front window
            may be its own log; bring the right window to the front first.
            """,
            _TERMINAL_LAST_LINES,
        ),
    ),
)

_OUTLOOK_ADD_EVENT = textwrap.dedent("""\
    $subject, $year, $month, $day, $hour, $minute, $duration, $location, $body = $argv
    $outlook = New-Object -ComObject Outlook.Application
    $item = $outlook.CreateItem(1)
    $item.Subject = $subject
    $item.Start = Get-Date -Year $year -Month $month -Day $day -Hour $hour -Minute $minute -Second 0
    $item.Duration = [int]$duration
    $item.Location = $location
    $item.Body = $body
    $item.Save()
    'saved'
    """)

_OUTLOOK_LIST_EVENTS = textwrap.dedent("""\
    $start = Get-Date -Year $argv[0] -Month $argv[1] -Day $argv[2] -Hour 0 -Minute 0 -Second 0
    $end = $start.AddDays(1)
    $outlook = New-Object -ComObject Outlook.Application
    $items = $outlook.GetNamespace('MAPI').GetDefaultFolder(9).Items
    $items.IncludeRecurrences = $true
    $items.Sort('[Start]')
    $filter = "[Start] >= '" + $start.ToString('g') + "' AND [Start] < '" + $end.ToString('g') + "'"
    foreach ($i in $items.Restrict($filter)) {
      $i.Start.ToString('yyyy-MM-dd HH:mm') + "`t" + $i.Subject + "`t" + $i.Location
    }
    """)

_BROWSER_TAB_HOW = """
    No script needed. 1) read_ui with the browser's name (e.g. "Google
    Chrome", "Microsoft Edge", "Firefox") and look for controls with role
    {role} whose name contains the wanted page title (match loosely).
    2) press_ui with that exact role and name. If there is no match, say
    the closest tab names. To open a new tab instead, press_shortcut key
    "t" with ["control"].
    """

WINDOWS_SKILLS = (
    (
        'browser-switch-tab',
        'Switch to an existing browser tab by its title (Chrome, Edge,'
        ' Firefox).',
        textwrap.dedent(_BROWSER_TAB_HOW.format(role='"TabItem"')).strip(),
    ),
    (
        'outlook-add-event',
        'Add an event to the Outlook calendar (classic Outlook desktop).',
        _skill_text(
            """
            Call run_script with effect "change" and args: [subject, year,
            month, day, hour, minute, duration_minutes, location, body]. All
            args are strings; times are local.
            """,
            _OUTLOOK_ADD_EVENT,
        ),
    ),
    (
        'outlook-list-events',
        'List Outlook calendar events that start on a given day.',
        _skill_text(
            """
            Call run_script with effect "read" and args: [year, month, day].
            Output lines are "start<TAB>subject<TAB>location".
            """,
            _OUTLOOK_LIST_EVENTS,
        ),
    ),
    (
        'clipboard-set-text',
        'Put given text on the clipboard.',
        _skill_text(
            """
            Call run_script with effect "change" and args: [text].
            """,
            'Set-Clipboard -Value $argv[0]\n',
        ),
    ),
)

LINUX_SKILLS = (
    (
        'browser-switch-tab',
        'Switch to an existing browser tab by its title (Chrome, Firefox).',
        textwrap.dedent(_BROWSER_TAB_HOW.format(role='"page tab"')).strip(),
    ),
    (
        'clipboard-set-text',
        'Put given text on the clipboard.',
        _skill_text(
            """
            Call run_script with effect "change" and args: [text].
            """,
            'if command -v wl-copy >/dev/null && [[ -n "$WAYLAND_DISPLAY" ]];'
            ' then printf %s "$1" | wl-copy; else printf %s "$1" |'
            ' xclip -selection clipboard; fi\n',
        ),
    ),
)


def for_platform(key: str) -> tuple[tuple[str, str, str], ...]:
  """The built-in skills for 'macos', 'windows' or 'linux'."""
  return {'macos': MAC_SKILLS, 'windows': WINDOWS_SKILLS,
          'linux': LINUX_SKILLS}.get(key, ())
