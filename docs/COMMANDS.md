# Commands

Every command Syrion has, and what it does. Run them in PowerShell from `services\runtime`:

```powershell
cd C:\path\to\Syrion-Personal-Assistant\services\runtime
uv run syrion doctor
```

Put `uv run` in front of every `syrion` command below. Words in CAPITALS are yours to fill in; put
quotes around a path or name with spaces. Add `--help` to any command to see its options, for
example `uv run syrion backup --help`.

## uv

| Command | What it does |
|---|---|
| `uv sync` | Installs or updates Syrion's Python packages. Close Syrion and its tray first |
| `uv run COMMAND` | Runs a command in Syrion's Python environment, updating that first if needed |
| `uv run --no-sync COMMAND` | The same, without updating first |

**"The process cannot access the file" (os error 32)** means uv tried to update Syrion while it
was running. Close the tray icon, then:

```powershell
uv run --no-sync syrion runtime quit
uv sync
uv run syrion runtime start
```

## Everyday use

| Command | What it does |
|---|---|
| `syrion runtime start` | Starts Syrion with no window |
| `syrion runtime quit` | Closes Syrion |
| `syrion runtime restart` | Closes Syrion and starts it again |
| `syrion runtime status` | Shows whether Syrion is running |
| `syrion doctor` | Checks everything Syrion needs and how to fix what is missing (`--json` for scripts) |
| `syrion update` | Makes a backup, then gets the latest version from GitHub (`--yes` doesn't ask) |
| `syrion update --check` | Only shows what is new |
| `syrion ask "TEXT"` | Sends one message to the local model (`--model NAME`, `--think`) |
| `syrion models` | Lists the models and whether Ollama has them |
| `syrion system` | Shows CPU, RAM, disk and GPU use, and which models fit |

## Setup and settings

| Command | What it does |
|---|---|
| `syrion setup` | Sets Syrion up step by step, skipping what is done (`--yes` takes every default) |
| `syrion startup on` | Starts Syrion and its tray when you sign in, and adds a Start menu entry |
| `syrion startup off` | Undoes that |
| `syrion startup show` | Shows whether it is on |
| `syrion config export FILE` | Writes your settings to a new file, without secrets |
| `syrion config import FILE` | Shows what a settings file changes, then asks (`--yes` doesn't ask) |

## Backups

| Command | What it does |
|---|---|
| `syrion backup set PATH` | Chooses the backup folder |
| `syrion backup show` | Shows the folder and the newest backup |
| `syrion backup create` | Makes a backup now; the daily clean-up never deletes it |
| `syrion backup list` | Lists the backups, newest first |
| `syrion backup verify FILE` | Checks that a backup is good |
| `syrion backup restore FILE` | Replaces Syrion's data with a backup. Close Syrion first |

## Folders and notes

| Command | What it does |
|---|---|
| `syrion roots add PATH` | Lets file tools read a folder (`--restricted` forbids it instead) |
| `syrion roots list` | Lists those folders and their IDs (`--json` for scripts) |
| `syrion roots remove ID` | Stops using one |
| `syrion vault set PATH` | Uses this folder as your Obsidian vault |
| `syrion vault show` | Shows the vault and whether its source is on |
| `syrion vault clear` | Forgets the vault; its files stay |
| `syrion jobs set PATH` | Uses this copy of Job Finder |
| `syrion jobs show` | Shows it and whether its source is on |
| `syrion jobs clear` | Forgets it; its files stay |
| `syrion projects set PATH` | Uses this folder of code projects |
| `syrion projects show` | Shows it and whether its source is on |
| `syrion projects clear` | Forgets it; its files stay |
| `syrion import chats FILE` | Brings a ChatGPT or Claude export into the vault (`--dry-run` only shows) |
| `syrion notes backups` | Lists the copies kept of notes Syrion changed (30 days) |
| `syrion notes restore ID` | Puts one back in the vault |
| `syrion sources list` | Shows each source and whether it is on |
| `syrion sources on NAME` | Switches a source on |
| `syrion sources off NAME` | Switches a source off |
| `syrion search status` | Shows what Chat may search and what the index holds |
| `syrion search on NAME` | Lets Chat search a source |
| `syrion search off NAME` | Stops Chat searching a source |
| `syrion search rebuild` | Builds the search index again |

## Mail

See [MAIL_SETUP.md](MAIL_SETUP.md) to make the decoy account and its Google client first.

| Command | What it does |
|---|---|
| `syrion mail connect FILE` | Signs in to the decoy Gmail account in the browser, read-only; FILE is the Desktop app client JSON |
| `syrion mail status` | Shows the account, whether the Mail source is on, the last check and the counts |
| `syrion mail keep DAYS` | Keeps mail for 7 to 365 days (30 at first) |
| `syrion mail disconnect` | Ends the sign-in at Google and deletes every message Syrion kept |

## Calendar

See [CALENDAR_SETUP.md](CALENDAR_SETUP.md) to turn on the Calendar API and share the calendars first.

| Command | What it does |
|---|---|
| `syrion calendar connect [FILE]` | Signs in to the decoy account for its own Syrion calendar and free/busy; reuses Mail's client when FILE is left out |
| `syrion calendar status` | Shows the account, the Syrion calendar and the calendars checked for clashes |
| `syrion calendar disconnect` | Ends the sign-in at Google and forgets the Syrion calendar; the events stay in Google |

## Apps

| Command | What it does |
|---|---|
| `syrion apps list` | Lists what Chat may open by name |
| `syrion apps find TEXT` | Finds apps in the Start menu |
| `syrion apps add NAME PATH` | Adds an app |
| `syrion apps add-site NAME URL` | Adds a website |
| `syrion apps add-file NAME PATH` | Adds a document or folder |
| `syrion apps remove NAME` | Takes one off the list |
| `syrion apps browser` | Shows the browser websites open in; add `default`, `chrome`, `edge` or `firefox` to choose |

## Voice

| Command | What it does |
|---|---|
| `syrion voice setup` | Downloads the voice models (`--model NAME` picks another) |
| `syrion voice status` | Shows whether they are installed |
| `syrion voice wake on` | Opens Chat when you say "Syrion" near the PC |
| `syrion voice wake off` | Stops listening for it |
| `syrion voice wake status` | Shows whether it is on |

## Phone (relay)

| Command | What it does |
|---|---|
| `syrion relay setup` | Makes the relay's device token and prints its hash |
| `syrion relay enable --url URL` | Starts using the relay |
| `syrion relay disable` | Stops using the relay |
| `syrion relay status` | Shows the relay settings |
| `syrion relay check` | Checks that the relay's site matches the release |
| `syrion relay devices` | Lists paired devices |
| `syrion relay revoke DEVICE` | Unpairs a device |
| `syrion relay r2 allow` | Lets a phone approve high-risk actions |
| `syrion relay r2 deny` | Stops that (the default) |

## Keys and cloud models

| Command | What it does |
|---|---|
| `syrion keys set NAME` | Saves a key for `groq`, `gemini` or `github`; it asks for it and never shows it |
| `syrion keys list` | Shows which keys are set |
| `syrion keys remove NAME` | Deletes a saved key |
| `syrion cloud limits` | Shows the daily limits and today's use |
| `syrion cloud limits set MODEL` | Changes a model's limits (`--requests`, `--tokens`, `--no-token-limit`, `--spend-cap`) |
| `syrion cloud limits reset MODEL` | Goes back to Syrion's defaults |

## Security and emergency

| Command | What it does |
|---|---|
| `syrion stop` | Emergency stop: cancels pending work and refuses new actions. Syrion stays open; resume in the dashboard with your passkey |
| `syrion status` | Shows whether an emergency stop is active |
| `syrion tray` | Shows the tray icon and turns on the Ctrl+Alt+Shift+S emergency stop shortcut |
| `syrion passkey enroll` | Prints a one-time code to add a passkey |
| `syrion passkey list` | Lists passkeys |
| `syrion passkey revoke ID` | Removes a passkey and ends its sessions |
| `syrion audit verify` | Checks that the audit log hasn't been changed |

## For developers

| Command | What it does |
|---|---|
| `uv run syrion-runtime` | Runs Syrion in this window, to see errors as they happen |
| `uv run pytest` | Runs the tests |
| `uv run ruff check src tests` | Checks code style |
| `uv run ruff format src tests` | Formats the code |
| `uv run mypy src` | Checks types |

More: [runtime settings and checks](../services/runtime/README.md), [setup, updates and
backups](DEPLOYMENT.md), [contributing](../CONTRIBUTING.md).
