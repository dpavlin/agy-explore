# agy-explore

`agy-explore` is an advanced terminal-based conversation transcript explorer and session management utility designed for the **Antigravity CLI** agent platform.

It aggregates statistics, active time spans, workspace directories, tool executions, and prompt contexts across all your agent sessions, providing a beautiful color-coded interactive visualization in your terminal.

## Key Features

- 👤 **Prompt Identity Mapping:** Parses and displays customizable subsets of the first and last prompts in full uncropped detail to instantly identify what the session was about (using the `--first` and `--last` options).
- ⚙️ **No Truncation Streams:** Allows you to read raw tool execution results and assistant plans in full detail without arbitrary line constraints.
- 📝 **Terminal Markdown Rendering:** Automatically renders headings, bold/italic/strikethrough text, code fences, tables, blockquotes, alerts, task lists, links, and LaTeX math formulas (`$...$`, `$$...$$`, `\(...\)`, `\[...\]`, ```` ```math ````) with ANSI styling when viewing a conversation session (with `--raw` / `--no-markdown` available for raw output).
- ⏱️ **Time Span Calculations:** Displays active duration ranges (in seconds, minutes, hours, or days) along with the last activity timestamp.
- 🛠️ **Detailed Session Statistics:** Aggregates logs to show step counts, tool execution rates, and assistant reasoning/thinking iterations.
- 📂 **Workspace Detection:** Automatically maps conversation IDs to their active local directories.
- 🔄 **Active Pointer Restoration (`--restore`):** Modifies the CLI session pointers cache seamlessly, allowing you to instantly switch active contexts in the target workspace.

---

## Installation

Simply copy or link `agy-explore.py` into your system path (e.g. `~/.local/bin/` or `/usr/local/bin/`) and mark it as executable:

```bash
cp agy-explore.py ~/.local/bin/agy-explore
chmod +x ~/.local/bin/agy-explore
```

Note: The `cp` command above renames the file to `agy-explore` (without `.py`) in your bin directory for cleaner command-line usage. Alternatively, you can symlink it:

```bash
ln -s "$(pwd)/agy-explore.py" ~/.local/bin/agy-explore
```

Now you can type `agy-` in your terminal and press `<TAB>` for automatic tab completion!

---

## Command Usage

### 1. Catalog Conversations for Current Directory
To display a highly data-dense, structured overview of past conversations filtered by the current workspace:
```bash
agy-explore
```

### 2. Catalog All Conversations Across All Workspaces
To list all past conversations globally across all projects/directories:
```bash
agy-explore -a
# or: agy-explore --all
```

### 3. Display Custom Prompt Subsets in Full
To list conversations and view the first 2 and last 2 user prompts in full uncropped detail:
```bash
agy-explore -a --first 2 --last 2
```

### 4. Stream a Conversation Log to `less`
To read a specific conversation session with terminal-rendered Markdown, full ANSI color highlighting, and tool detail:
```bash
agy-explore <conversation_id> | less -R -S
```
Pass `--raw` (or `--no-markdown`) to view the unrendered raw Markdown instead.

### 5. Restore an Active Session Pointer
To mark a past conversation as the active pointer for its project workspace (updates `last_conversations.json` pointer):
```bash
agy-explore --restore <conversation_id>
```

---

## CLI Options

- `-a`, `--all`: List all conversations globally (by default, only current directory sessions are listed).
- `-d`, `--debug`: Enable detailed real-time diagnostic logging (emitted to `sys.stderr` for easy redirection).
- `-v`, `--verbose`: Set progressive verbosity level:
  - `-v`: Detailed list of generated files (relative paths, formatted sizes, modification times), tool breakdown counts, and aggregated statistics.
  - `-vv`: Adds the full text content of all generated text/markdown files, printed cleanly after all stats/prompts/restores are shown.
- `--grep <words>`: Find conversations containing all specified words case-insensitively. Can accept multiple unquoted words.
- `--turn`: Restrict `--grep` search to match all query words within a single user-assistant turn instead of the entire session.
- `--first <N>`: Specify the number of first prompts to show for each conversation (default: `1`).
- `--last <M>`: Specify the number of last prompts to show for each conversation (default: `1`).
- `--no-color`: Disable ANSI color terminal sequences.
- `--no-thoughts`: Exclude assistant internal reasoning blocks to see only final user/assistant dialog.
- `--no-tools`: Exclude raw tool execution logs.
- `--raw`, `--no-markdown`: Display raw unrendered Markdown when streaming a conversation session.

---

## Multi-Account Profile Management (`experiments/agyp.py`)

This repository also includes a lightweight Google account profile manager and wrapper for `agy`:

- **Zero Dependencies:** Pure Python standard library (`json`, `base64`, `os`, `pathlib`, `urllib`).
- **Full Account Isolation:** Decouples sessions from the system desktop GNOME Keyring by overriding `DBUS_SESSION_BUS_ADDRESS=""` and isolating `$HOME` to `~/.config/agy-profiles/<name>`.
- **Concurrent Safe:** Run multiple terminals with different Google logins simultaneously without token collision.

```bash
# Quick usage:
./experiments/agyp.py list                  # List all accounts
./experiments/agyp.py import-current work   # Import active login
./experiments/agyp.py login personal        # Authenticate second account
./experiments/agyp.py work models           # Run agy under 'work' account
```

See [experiments/README.md](experiments/README.md) for full documentation and empirical verification logs.

---

## Technical Details & Architecture

- **Binary Backend:** Integrates natively with `~/.local/bin/agy` (Antigravity CLI).
- **Database Architecture:** Detailed specification of catalog (`conversation_summaries.db`) and session execution state (`conversations/<uuid>.db`) databases in [docs/database_architecture.md](docs/database_architecture.md).
- **Grep Matching Engine:** Detailed specification of greedy coverage and snippet selection logic in [docs/grep_matching.md](docs/grep_matching.md).
- **Log Files Location:** Reads from `~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript.jsonl` and `~/.gemini/antigravity-cli/history.jsonl`.
- **Cache File Location:** Manages pointers in `~/.gemini/antigravity-cli/cache/last_conversations.json`.
