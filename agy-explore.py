#!/usr/bin/env python3
import json
import os
import sys
import re
import sqlite3
import urllib.parse
import unicodedata
from datetime import datetime
from pathlib import Path

# Load agyp profile manager if available from experiments/
try:
    script_dir = os.path.dirname(os.path.realpath(__file__))
    exp_dir = os.path.join(script_dir, "experiments")
    if exp_dir not in sys.path:
        sys.path.insert(0, exp_dir)
    import agyp
except Exception:
    agyp = None

# ANSI Escape Codes for Beautiful Terminal Output
CLR_RESET = "\033[0m"
CLR_BOLD = "\033[1m"
CLR_DIM = "\033[2m"
CLR_RED = "\033[31m"
CLR_GREEN = "\033[32m"
CLR_YELLOW = "\033[33m"
CLR_BLUE = "\033[34m"
CLR_MAGENTA = "\033[35m"
CLR_CYAN = "\033[36m"
CLR_WHITE = "\033[37m"

BASE_DIR = os.path.expanduser("~/.gemini/antigravity-cli")

DEBUG_MODE = False

def get_all_profiles():
    if agyp:
        try:
            return agyp.list_all_profiles()
        except Exception:
            pass
    profiles = ["default"]
    pdir = Path(os.environ.get("AGY_PROFILES_DIR", "~/.config/agy-profiles")).expanduser()
    if pdir.is_dir():
        for p in sorted(pdir.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                profiles.append(p.name)
    return profiles

def get_profile_gemini_dir(profile_name):
    if agyp:
        try:
            return Path(agyp.get_gemini_cli_dir(profile_name))
        except Exception:
            pass
    if not profile_name or profile_name == "default":
        return Path(os.path.expanduser("~/.gemini/antigravity-cli"))
    pdir = Path(os.environ.get("AGY_PROFILES_DIR", "~/.config/agy-profiles")).expanduser()
    return pdir / profile_name / ".gemini" / "antigravity-cli"

def find_session_locations(conv_id):
    if agyp:
        try:
            return agyp.find_session_locations(conv_id)
        except Exception:
            pass
    found = []
    for prof in get_all_profiles():
        gdir = get_profile_gemini_dir(prof)
        db_file = gdir / "conversations" / f"{conv_id}.db"
        brain_dir = gdir / "brain" / conv_id
        if db_file.exists() or brain_dir.exists():
            found.append((prof, gdir))
    return found

def debug_log(msg):
    if DEBUG_MODE:
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        sys.stderr.write(f"{CLR_DIM}{CLR_YELLOW}[DEBUG {timestamp}] {msg}{CLR_RESET}\n")
        sys.stderr.flush()

def print_help():
    print(f"{CLR_BOLD}Explore Conversation Transcripts & Manage Sessions{CLR_RESET}")
    print("Usage:")
    print("  agy-explore                       # List conversations for the current directory")
    print("  agy-explore -a, --all             # List all conversations across all workspaces")
    print("  agy-explore <conversation_id>     # Print full conversation log")
    print("  agy-explore <path_to_jsonl_file>  # Print specific JSONL file")
    print("\nOptions:")
    print("  -a, --all               List all conversations (default shows only current directory)")
    print("  -p, --profile <name>    Filter conversations to a specific profile (default: all profiles)")
    print("  -d, --debug             Enable detailed stderr telemetry logging")
    print("  -v, --verbose           Set verbosity level (-v: show all stats/file details, -vv: show all stats plus full file contents)")
    print("  --grep <words>          Find conversations containing all specified words case-insensitively")
    print("  --turn                  Restrict --grep search to match all words within a single user-assistant turn")
    print("  --search-all            Search all fields (thoughts, tool outputs) instead of just dialogue")
    print("  --first <N>             Specify number of first prompts to show (default: 1)")
    print("  --last <M>              Specify number of last prompts to show (default: 1)")
    print("  --no-color              Disable ANSI color codes")
    print("  --no-thoughts           Exclude internal assistant thinking processes")
    print("  --no-tools              Exclude tool call/output logs")
    print("  --raw                   Display raw unrendered Markdown in conversation transcripts")
    print("\nExamples:")
    print("  agy-explore 4ba35ed8-5ef9-497c-b6d9-1a6cb3e11056 | less -R")
    sys.exit(0)

def clean_workspace_path(path_str):
    if not path_str or not isinstance(path_str, str):
        return None
    p = path_str.strip().strip("\"'")
    if p.startswith("file://"):
        p = p[7:]
    p = urllib.parse.unquote(p)
    if len(p) > 1 and p.endswith("/"):
        p = p[:-1]
    return p

def load_workspace_mappings(gemini_dir=None):
    """Builds a conversation-to-workspace mapping from fast telemetry index stores:
    1. conversation_summaries.db (SQLite bulk index)
    2. cache/conversation_metadata.json (JSON cache)
    3. cache/last_conversations.json (JSON cache)
    4. history.jsonl (Streamed JSON log)
    Note: Individual conversations/*.db files are queried lazily on-demand in
    process_conversation_session to avoid scanning hundreds of SQLite files upfront.
    """
    if gemini_dir is None:
        gemini_dir = BASE_DIR
    gemini_dir = str(gemini_dir)
    mappings = {}

    # 1. conversation_summaries.db (fast bulk index)
    summaries_db = os.path.join(gemini_dir, "conversation_summaries.db")
    if os.path.exists(summaries_db):
        try:
            conn = sqlite3.connect(summaries_db)
            cur = conn.cursor()
            cur.execute("SELECT conversation_id, workspace_uris FROM conversation_summaries")
            sum_count = 0
            for cid, ws_json in cur.fetchall():
                if cid not in mappings and ws_json:
                    try:
                        uris = json.loads(ws_json)
                        if uris and isinstance(uris, list):
                            clean_ws = clean_workspace_path(uris[0])
                            if clean_ws:
                                mappings[cid] = clean_ws
                                sum_count += 1
                    except Exception:
                        m = re.search(r"file://(/[^\s\"'\]]+)", ws_json)
                        if m:
                            clean_ws = clean_workspace_path(m.group(1))
                            if clean_ws:
                                mappings[cid] = clean_ws
                                sum_count += 1
            debug_log(f"Loaded {sum_count} additional workspace mappings from {summaries_db}")
        except Exception as ex:
            debug_log(f"Failed to read {summaries_db}: {ex}")

    # 3. cache/conversation_metadata.json
    cache_meta_path = os.path.join(gemini_dir, "cache", "conversation_metadata.json")
    if os.path.exists(cache_meta_path):
        try:
            with open(cache_meta_path, "r", encoding="utf-8") as f:
                cmd = json.load(f)
                meta_count = 0
                for cid, meta in cmd.get("conversations", {}).items():
                    if cid not in mappings:
                        uris = meta.get("summary", {}).get("WorkspaceURIs")
                        if uris and isinstance(uris, list) and uris:
                            clean_ws = clean_workspace_path(uris[0])
                            if clean_ws:
                                mappings[cid] = clean_ws
                                meta_count += 1
                debug_log(f"Loaded {meta_count} additional workspace mappings from {cache_meta_path}")
        except Exception as ex:
            debug_log(f"Failed to read {cache_meta_path}: {ex}")

    # 4. cache/last_conversations.json
    last_conv_path = os.path.join(gemini_dir, "cache", "last_conversations.json")
    if os.path.exists(last_conv_path):
        try:
            with open(last_conv_path, "r", encoding="utf-8") as f:
                last_convs = json.load(f)
                last_count = 0
                for ws, cid in last_convs.items():
                    if cid not in mappings:
                        clean_ws = clean_workspace_path(ws)
                        if clean_ws:
                            mappings[cid] = clean_ws
                            last_count += 1
                debug_log(f"Loaded {last_count} additional workspace mappings from {last_conv_path}")
        except Exception as ex:
            debug_log(f"Failed to read {last_conv_path}: {ex}")

    # 5. history.jsonl
    history_path = os.path.join(gemini_dir, "history.jsonl")
    if os.path.exists(history_path):
        try:
            line_count = 0
            hist_count = 0
            with open(history_path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    line_count += 1
                    try:
                        data = json.loads(line)
                        cid = data.get("conversationId")
                        workspace = data.get("workspace")
                        if cid and workspace and cid not in mappings:
                            clean_ws = clean_workspace_path(workspace)
                            if clean_ws:
                                mappings[cid] = clean_ws
                                hist_count += 1
                    except Exception:
                        continue
            debug_log(f"Loaded {hist_count} additional workspace mappings from {line_count} history records in {history_path}.")
        except Exception as ex:
            debug_log(f"Error loading workspace mappings from {history_path}: {ex}")

    debug_log(f"Total resolved workspace mappings for {gemini_dir}: {len(mappings)}")
    return mappings

def infer_workspace_from_transcript(log_path):
    """Infers the project workspace directory from early tool call paths in a transcript log."""
    candidates = {}
    debug_log(f"Attempting transcript heuristic workspace inference on: {log_path}")
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i > 50:
                    break
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                for tc in d.get("tool_calls", []):
                    args = tc.get("args", {})
                    # High confidence directory arguments
                    for k in ["DirectoryPath", "Cwd", "SearchDirectory", "SearchPath"]:
                        p = args.get(k)
                        if p and isinstance(p, str):
                            p = clean_workspace_path(p)
                            if p and os.path.isabs(p) and not p.startswith("/tmp") and ".gemini" not in p:
                                candidates[p] = candidates.get(p, 0) + 3
                    # File path arguments (use parent dir)
                    for k in ["AbsolutePath", "TargetFile"]:
                        p = args.get(k)
                        if p and isinstance(p, str):
                            p = clean_workspace_path(p)
                            if p and os.path.isabs(p) and not p.startswith("/tmp") and ".gemini" not in p:
                                pdir = os.path.dirname(p)
                                candidates[pdir] = candidates.get(pdir, 0) + 1
    except Exception as ex:
        debug_log(f"Error inferring workspace from transcript: {ex}")
        pass

    if candidates:
        best_ws = max(candidates.items(), key=lambda x: x[1])[0]
        debug_log(f"Heuristically inferred workspace '{best_ws}' from transcript {log_path} (candidates: {candidates})")
        return best_ws
    return None

def format_duration(seconds):
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = seconds / 60
    if minutes < 60:
        return f"{int(minutes)}m {int(seconds % 60)}s"
    hours = minutes / 60
    if hours < 24:
        return f"{int(hours)}h {int(minutes % 60)}m"
    days = hours / 24
    return f"{int(days)}d {int(hours % 24)}h"

def format_size(bytes_val):
    if bytes_val < 1024:
        return f"{bytes_val} B"
    kb = bytes_val / 1024.0
    if kb < 1024:
        return f"{kb:.1f} KB"
    mb = kb / 1024.0
    return f"{mb:.1f} MB"

def is_text_file(filepath):
    try:
        with open(filepath, "rb") as f:
            chunk = f.read(1024)
        if b'\x00' in chunk:
            return False
        chunk.decode("utf-8", errors="strict")
        return True
    except Exception:
        return False

def extract_searchable_text(step_data, search_all=False):
    parts = []
    source = step_data.get("source")
    step_type = step_data.get("type")
    
    if search_all:
        if step_data.get("content"):
            parts.append(step_data["content"])
        if step_data.get("thinking"):
            parts.append(step_data["thinking"])
        if step_data.get("tool_calls"):
            for tc in step_data["tool_calls"]:
                if tc.get("name"):
                    parts.append(tc["name"])
                if tc.get("args"):
                    parts.append(json.dumps(tc["args"]))
    else:
        is_user_input = (source == "USER_EXPLICIT" and step_type == "USER_INPUT")
        is_assistant_response = (source == "MODEL" and step_type == "PLANNER_RESPONSE")
        if (is_user_input or is_assistant_response) and step_data.get("content"):
            parts.append(step_data["content"])
            
    return " ".join(parts)

def highlight_text(text, words, highlight_color=CLR_BOLD + CLR_YELLOW, context_color=CLR_WHITE):
    if not words or not text:
        return text
    try:
        escaped_words = [re.escape(w) for w in words]
        escaped_words.sort(key=len, reverse=True)
        pattern = re.compile(rf"\b({'|'.join(escaped_words)})", re.IGNORECASE)
        replacement = f"{highlight_color}\\1{CLR_RESET}{context_color}"
        return pattern.sub(replacement, text)
    except Exception:
        return text

def get_generated_brain_files_detailed(session_uuid, gemini_dir=None):
    if gemini_dir is None:
        gemini_dir = BASE_DIR
    session_dir = os.path.join(str(gemini_dir), "brain", session_uuid)
    files_found = []
    if not os.path.isdir(session_dir):
        return files_found
        
    for root, dirs, files in os.walk(session_dir):
        # Exclude .system_generated and hidden directories (starting with .)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != ".system_generated"]
            
        for file in files:
            # Exclude metadata.json files and hidden files (starting with .)
            if file.endswith(".metadata.json") or file.startswith("."):
                continue
            full_path = os.path.join(root, file)
            rel_path = os.path.relpath(full_path, session_dir)
            
            size_bytes = 0
            mtime_str = "N/A"
            ext = os.path.splitext(file)[1].lower()
            content = None
            is_text = False
            
            try:
                stat = os.stat(full_path)
                size_bytes = stat.st_size
                mtime_str = datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M')
                
                is_text = is_text_file(full_path)
                if is_text:
                    with open(full_path, "r", encoding="utf-8", errors="replace") as tf:
                        content = tf.read()
            except Exception:
                pass
                
            files_found.append({
                "path": rel_path,
                "size": size_bytes,
                "mtime_str": mtime_str,
                "ext": ext,
                "is_text": is_text,
                "content": content
            })
            
    return sorted(files_found, key=lambda x: x["path"])

def process_conversation_session(uuid_str, prof, gdir, workspace_mappings, cwd, show_all, search_words, use_turn_matching, search_all):
    brain_dir = os.path.join(str(gdir), "brain")
    log_path = os.path.join(brain_dir, uuid_str, ".system_generated", "logs", "transcript_full.jsonl")
    if not os.path.exists(log_path):
        log_path = os.path.join(brain_dir, uuid_str, ".system_generated", "logs", "transcript.jsonl")
    if not os.path.exists(log_path):
        debug_log(f"Skipping directory {uuid_str} in profile '{prof}': no transcript log found")
        return None

    workspace = workspace_mappings.get(uuid_str)
    if not workspace or workspace == "Unknown Workspace":
        conv_db = os.path.join(str(gdir), "conversations", f"{uuid_str}.db")
        if os.path.isfile(conv_db):
            try:
                conn = sqlite3.connect(conv_db)
                cur = conn.cursor()
                cur.execute("SELECT data FROM trajectory_metadata_blob WHERE id = 'main'")
                row = cur.fetchone()
                if row and row[0]:
                    m = re.search(rb"file://(/[^\x00-\x1f\x7f-\xff\s\"'\)]+)", row[0])
                    if m:
                        clean_ws = clean_workspace_path(m.group(1).decode("utf-8", "ignore"))
                        if clean_ws:
                            workspace = clean_ws
                            workspace_mappings[uuid_str] = clean_ws
            except Exception as ex:
                debug_log(f"Failed lazy trajectory metadata read for {uuid_str}: {ex}")

    if not workspace or workspace == "Unknown Workspace":
        inferred = infer_workspace_from_transcript(log_path)
        if inferred:
            workspace = inferred
            workspace_mappings[uuid_str] = workspace
        else:
            workspace = "Unknown Workspace"

    # Filter by current directory if not showing all
    if not show_all:
        norm_workspace = os.path.realpath(workspace) if workspace != "Unknown Workspace" else None
        if norm_workspace != cwd:
            debug_log(f"Filtering out session {uuid_str} in profile '{prof}': workspace '{norm_workspace}' does not match CWD '{cwd}'")
            return None

    debug_log(f"Processing session: {uuid_str} [profile: {prof}] (workspace: {workspace})")
    mtime = os.path.getmtime(log_path)
    mtime_str = datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M:%S')

    user_prompts = []
    start_time = None
    end_time = None

    tool_call_count = 0
    thought_count = 0
    total_steps = 0
    tool_breakdown = {}

    is_matched = True
    try:
        debug_log(f"Opening transcript log file: {log_path}")
        with open(log_path, "r", encoding="utf-8") as f:
            lines = [line.strip() for line in f if line.strip()]
            total_steps = len(lines)
            debug_log(f"Read {total_steps} log entries for session {uuid_str}")

            steps_searchable = []
            for idx, line in enumerate(lines):
                try:
                    data = json.loads(line)
                except json.JSONDecodeError as ex:
                    debug_log(f"JSON decode failed on transcript line {idx + 1} of session {uuid_str}: {ex}")
                    continue
                created_at_str = data.get("created_at")

                # Convert created_at to timestamp
                t_val = None
                if created_at_str and created_at_str != "N/A":
                    try:
                        clean_t = created_at_str.replace("Z", "").split("+")[0]
                        t_val = datetime.fromisoformat(clean_t)
                    except Exception:
                        pass

                if t_val:
                    if start_time is None or t_val < start_time:
                        start_time = t_val
                    if end_time is None or t_val > end_time:
                        end_time = t_val

                source = data.get("source")
                step_type = data.get("type")
                content = data.get("content", "")

                # Track statistics
                if data.get("thinking"):
                    thought_count += 1
                if data.get("tool_calls"):
                    t_calls = data.get("tool_calls")
                    tool_call_count += len(t_calls)
                    for tc in t_calls:
                        tc_name = tc.get("name", "unknown")
                        tool_breakdown[tc_name] = tool_breakdown.get(tc_name, 0) + 1
                elif step_type in ["RUN_COMMAND", "VIEW_FILE", "LIST_DIRECTORY", "GREP_SEARCH", "COMMAND_OUTPUT"]:
                    tool_call_count += 1
                    tool_breakdown[step_type.lower()] = tool_breakdown.get(step_type.lower(), 0) + 1

                if source == "USER_EXPLICIT" and step_type == "USER_INPUT":
                    clean_content = content
                    if "<USER_REQUEST>" in content:
                        clean_content = content.split("<USER_REQUEST>")[-1].split("</USER_REQUEST>")[0].strip()

                    clean_content = clean_content.replace("\n", " ").strip()

                    user_prompts.append(clean_content)

                # Extract searchable text for matching
                steps_searchable.append((source, step_type, extract_searchable_text(data, search_all), idx + 1))

            # Match check
            matched_snippets = []
            total_matches = 0
            if search_words:
                if use_turn_matching:
                    turns_text = []
                    current_turn_parts = []
                    for src, st_type, text, step_num in steps_searchable:
                        if src == "USER_EXPLICIT" and st_type == "USER_INPUT":
                            if current_turn_parts:
                                turns_text.append(" ".join(current_turn_parts))
                                current_turn_parts = []
                        current_turn_parts.append(text)
                    if current_turn_parts:
                        turns_text.append(" ".join(current_turn_parts))

                    matched = False
                    for turn_text in turns_text:
                        turn_matched = True
                        for word in search_words:
                            if not re.search(rf"\b{re.escape(word)}", turn_text, re.IGNORECASE):
                                turn_matched = False
                                break
                        if turn_matched:
                            matched = True
                            break
                    is_matched = matched
                else:
                    session_text = " ".join([text for _, _, text, _ in steps_searchable])
                    matched = True
                    for word in search_words:
                        if not re.search(rf"\b{re.escape(word)}", session_text, re.IGNORECASE):
                            matched = False
                            break
                    is_matched = matched

                # Extract matched snippets
                if is_matched:
                    candidates = []
                    for src, st_type, text, step_num in steps_searchable:
                        desc = ""
                        if src == "USER_EXPLICIT" and st_type == "USER_INPUT":
                            desc = "User Prompt"
                        elif src == "MODEL":
                            if st_type == "PLANNER_RESPONSE":
                                desc = "Assistant Response"
                            else:
                                desc = "Assistant Thought"
                        else:
                            desc = st_type.replace("_", " ").title()

                        lines = text.splitlines()
                        for line in lines:
                            line_stripped = line.strip()
                            if not line_stripped:
                                continue
                            matched_words = {w for w in search_words if re.search(rf"\b{re.escape(w)}", line_stripped, re.IGNORECASE)}
                            if matched_words:
                                total_matches += 1
                                candidates.append({
                                    "step_num": step_num,
                                    "desc": desc,
                                    "line": line_stripped,
                                    "matched_words": matched_words,
                                    "index": len(candidates)
                                })

                    selected_candidates = []
                    uncovered_words = set(search_words)

                    # Pass 1: cover as many uncovered words as possible
                    while len(selected_candidates) < 10 and uncovered_words:
                        best_cand = None
                        best_cover_count = 0
                        for cand in candidates:
                            if cand in selected_candidates:
                                continue
                            cover_count = len(cand["matched_words"] & uncovered_words)
                            if cover_count > best_cover_count:
                                best_cover_count = cover_count
                                best_cand = cand
                            elif cover_count == best_cover_count and best_cover_count > 0:
                                if best_cand is None:
                                    best_cand = cand
                                else:
                                    cand_total = len(cand["matched_words"])
                                    best_total = len(best_cand["matched_words"])
                                    if cand_total > best_total:
                                        best_cand = cand
                                    elif cand_total == best_total:
                                        if cand["index"] < best_cand["index"]:
                                            best_cand = cand

                        if best_cand is None or best_cover_count == 0:
                            break

                        selected_candidates.append(best_cand)
                        uncovered_words -= best_cand["matched_words"]

                    # Pass 2: fill remaining slots up to 10
                    if len(selected_candidates) < 10:
                        for cand in candidates:
                            if len(selected_candidates) >= 10:
                                break
                            if cand not in selected_candidates:
                                selected_candidates.append(cand)

                    # Sort chronologically
                    selected_candidates.sort(key=lambda x: x["index"])

                    for cand in selected_candidates:
                        line_hl = highlight_text(cand["line"], search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
                        matched_snippets.append(
                            f"    {CLR_DIM}[Step {cand['step_num']} | {cand['desc']}]{CLR_RESET} {CLR_WHITE}{line_hl}{CLR_RESET}"
                        )

    except Exception as e:
        debug_log(f"Error processing {uuid_str} in profile '{prof}': {e}")
        print(f"[!] Error processing {uuid_str} in profile '{prof}': {e}")
        is_matched = False

    if not is_matched:
        debug_log(f"Session {uuid_str} did not match grep filter.")
        return None

    duration_str = "N/A"
    if start_time and end_time:
        diff_sec = (end_time - start_time).total_seconds()
        duration_str = format_duration(diff_sec)

    brain_files = get_generated_brain_files_detailed(uuid_str, str(gdir))
    debug_log(
        f"Session {uuid_str} stats: {total_steps} total steps, "
        f"{len(user_prompts)} user prompts, {tool_call_count} tool calls, {thought_count} thoughts"
    )

    return {
        "uuid": uuid_str,
        "profiles": [prof],
        "gemini_dir": str(gdir),
        "mtime": mtime,
        "mtime_str": mtime_str,
        "user_prompts": user_prompts,
        "duration": duration_str,
        "total_steps": total_steps,
        "tool_calls": tool_call_count,
        "thoughts": thought_count,
        "workspace": workspace,
        "brain_files": brain_files,
        "tool_breakdown": tool_breakdown,
        "matched_snippets": matched_snippets,
        "total_matches": total_matches
    }

def list_conversations(show_all=False, num_first=1, num_last=1, verbosity=0, search_words=None, use_turn_matching=False, search_all=False, profile_filter=None):
    all_profiles = get_all_profiles()
    if profile_filter:
        profiles_to_scan = [p for p in all_profiles if p == profile_filter]
        if not profiles_to_scan:
            print(f"{CLR_RED}[-] Error: Profile '{profile_filter}' not found. Available profiles: {', '.join(all_profiles)}{CLR_RESET}")
            return
    else:
        profiles_to_scan = all_profiles

    conversations = []
    seen_conversations = {}
    cwd = os.path.realpath(os.getcwd())
    debug_log(f"Target query CWD path: {cwd}")

    if show_all:
        prof_info = f" (profile: {profile_filter})" if profile_filter else f" across {len(profiles_to_scan)} profile(s)"
        print(f"[*] Analyzing conversation log(s) across all workspaces{prof_info}...")
    else:
        prof_info = f" [profile: {profile_filter}]" if profile_filter else ""
        print(f"[*] Analyzing conversation log(s) for current directory ({cwd}){prof_info}...")
        print(f"[*] (Use '-a' or '--all' to display all workspaces)")

    if search_words:
        mode_str = "Turn-restricted" if use_turn_matching else "Session-wide"
        words_formatted = ", ".join([f"'{w}'" for w in search_words])
        print(f"[*] Filtered by --grep query: {words_formatted} (Matching Mode: {mode_str})")

    for prof in profiles_to_scan:
        gdir = get_profile_gemini_dir(prof)
        brain_dir = os.path.join(str(gdir), "brain")
        debug_log(f"Scanning profile '{prof}' brain directory: {brain_dir}")
        if not os.path.isdir(brain_dir):
            debug_log(f"Brain directory not found for profile '{prof}' at: {brain_dir}")
            continue

        dirs = []
        for entry in os.listdir(brain_dir):
            full_path = os.path.join(brain_dir, entry)
            if os.path.isdir(full_path):
                dirs.append(entry)
        debug_log(f"Profile '{prof}': found {len(dirs)} candidate directories in brain store.")

        workspace_mappings = load_workspace_mappings(gdir)

        for uuid_str in dirs:
            if uuid_str in seen_conversations:
                if prof not in seen_conversations[uuid_str]["profiles"]:
                    seen_conversations[uuid_str]["profiles"].append(prof)
                continue

            conv_entry = process_conversation_session(
                uuid_str, prof, gdir, workspace_mappings, cwd, show_all,
                search_words, use_turn_matching, search_all
            )
            if conv_entry:
                seen_conversations[uuid_str] = conv_entry
                conversations.append(conv_entry)

    # Sort by mtime descending
    conversations.sort(key=lambda x: x["mtime"], reverse=True)
    
    if not conversations:
        print(f"{CLR_YELLOW}[!] No matching conversation logs found for current directory.{CLR_RESET}")
        print(f"[*] Use {CLR_BOLD}agy-explore -a{CLR_RESET} to list all sessions.")
        return
    
    for idx, c in enumerate(conversations, 1):
        profs_str = ", ".join(c.get("profiles", ["default"]))
        print(f"\n{CLR_BOLD}{CLR_BLUE}================================================================================{CLR_RESET}")
        print(f"{CLR_BOLD}{CLR_GREEN}[#{idx}] Conversation ID: {c['uuid']}{CLR_RESET} {CLR_DIM}(Profile: {profs_str}){CLR_RESET}")
        print(f"{CLR_BOLD}{CLR_BLUE}================================================================================{CLR_RESET}")
        print(f"  {CLR_BOLD}Profile:          {CLR_RESET} {CLR_YELLOW}{profs_str}{CLR_RESET}")
        print(f"  {CLR_BOLD}Project Directory:{CLR_RESET} {CLR_CYAN}{c['workspace']}{CLR_RESET}")
        print(f"  {CLR_BOLD}Active Duration:  {CLR_RESET} {c['duration']} (Last Activity: {c['mtime_str']})")
        user_prompts = c.get("user_prompts", [])
        print(f"  {CLR_BOLD}Statistics:       {CLR_RESET} {c['total_steps']} total steps | {len(user_prompts)} user prompts | {c['tool_calls']} tool calls executed | {c['thoughts']} reasoning cycles")
        
        # Display Tool Breakdown at Level 1+
        if verbosity >= 1 and c.get("tool_breakdown"):
            breakdown = c.get("tool_breakdown")
            breakdown_str = ", ".join([f"{name}: {count}" for name, count in sorted(breakdown.items())])
            print(f"  {CLR_BOLD}Tool Breakdown:   {CLR_RESET} {CLR_CYAN}{breakdown_str}{CLR_RESET}")
            
        brain_files = c.get("brain_files", [])
        if brain_files:
            if verbosity == 0:
                files_str = ", ".join([f["path"] for f in brain_files])
                files_str_hl = highlight_text(files_str, search_words, CLR_BOLD + CLR_YELLOW, CLR_CYAN)
                print(f"  {CLR_BOLD}Generated Files:  {CLR_RESET} {CLR_CYAN}{files_str_hl}{CLR_RESET}")
            else:
                print(f"  {CLR_BOLD}Generated Files ({len(brain_files)}):{CLR_RESET}")
                for f in brain_files:
                    path_hl = highlight_text(f['path'], search_words, CLR_BOLD + CLR_YELLOW, CLR_CYAN)
                    print(f"    {CLR_CYAN}- {path_hl} ({format_size(f['size'])}, {f['mtime_str']}){CLR_RESET}")
                
                # Display Aggregated Stats
                exts = [f["ext"] for f in brain_files]
                from collections import Counter
                counts = Counter(exts)
                ext_stats = ", ".join([f"{count} {ext if ext else 'no-ext'}" for ext, count in counts.items()])
                total_size = sum([f["size"] for f in brain_files])
                print(f"  {CLR_BOLD}Generated Files Stat:{CLR_RESET} {CLR_CYAN}{len(brain_files)} file(s) ({ext_stats}) | Total Payload: {format_size(total_size)}{CLR_RESET}")
        
        # Extract first N prompts
        if num_first == 1:
            val = f"\"{user_prompts[0]}\"" if user_prompts else "\"N/A\""
            val_hl = highlight_text(val, search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
            print(f"  {CLR_BOLD}First Prompt:     {CLR_RESET} {CLR_WHITE}{val_hl}{CLR_RESET}")
        elif num_first > 1:
            first_subset = user_prompts[:num_first]
            if first_subset:
                print(f"  {CLR_BOLD}First Prompts ({len(first_subset)}):{CLR_RESET}")
                for p in first_subset:
                    p_hl = highlight_text(p, search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
                    print(f"    {CLR_DIM}-{CLR_RESET} {CLR_WHITE}\"{p_hl}\"{CLR_RESET}")
            else:
                print(f"  {CLR_BOLD}First Prompts:    {CLR_RESET} {CLR_WHITE}\"N/A\"{CLR_RESET}")
                
        # Extract last M prompts
        if num_last == 1:
            val = f"\"{user_prompts[-1]}\"" if user_prompts else "\"N/A\""
            val_hl = highlight_text(val, search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
            print(f"  {CLR_BOLD}Last Prompt:      {CLR_RESET} {CLR_WHITE}{val_hl}{CLR_RESET}")
        elif num_last > 1:
            last_subset = user_prompts[-num_last:]
            if last_subset:
                print(f"  {CLR_BOLD}Last Prompts ({len(last_subset)}):{CLR_RESET}")
                for p in last_subset:
                    p_hl = highlight_text(p, search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
                    print(f"    {CLR_DIM}-{CLR_RESET} {CLR_WHITE}\"{p_hl}\"{CLR_RESET}")
            else:
                print(f"  {CLR_BOLD}Last Prompts:     {CLR_RESET} {CLR_WHITE}\"N/A\"{CLR_RESET}")
        
        # Output resume command instructions
        primary_prof = c.get("profiles", ["default"])[0]
        if primary_prof == "default":
            cli_cmd = f"agy --conversation {c['uuid']}"
        else:
            cli_cmd = f"agyp {primary_prof} --conversation {c['uuid']}"
        if c['workspace'] != "Unknown Workspace":
            resume_cmd = f"cd {c['workspace']} && {cli_cmd}"
        else:
            resume_cmd = cli_cmd
        print(f"  {CLR_BOLD}{CLR_YELLOW}Resume CLI:{CLR_RESET}       {CLR_BOLD}{resume_cmd}{CLR_RESET}")
        if primary_prof != "default":
            alias_cmd = f"cd {c['workspace']} && agy-{primary_prof} --conversation {c['uuid']}" if c['workspace'] != "Unknown Workspace" else f"agy-{primary_prof} --conversation {c['uuid']}"
            print(f"                    {CLR_DIM}(or: {alias_cmd}){CLR_RESET}")
            
        # Display Matched Snippets
        matched_snippets = c.get("matched_snippets", [])
        total_matches = c.get("total_matches", len(matched_snippets))
        if matched_snippets:
            print(f"  {CLR_BOLD}Matched Snippets ({total_matches}):{CLR_RESET}")
            for snip in matched_snippets:
                print(snip)
            if total_matches > len(matched_snippets):
                print(f"    {CLR_DIM}... and {total_matches - len(matched_snippets)} more matching lines ...{CLR_RESET}")
                
        # Display full file content at verbosity level 2+ (-vv), after all stats/prompts/restores are shown
        if verbosity >= 2 and brain_files:
            print(f"\n  {CLR_BOLD}Generated Files Content:{CLR_RESET}")
            for f in brain_files:
                if f['is_text'] and f['content'] is not None:
                    path_hl = highlight_text(f['path'], search_words, CLR_BOLD + CLR_YELLOW, CLR_CYAN)
                    print(f"    {CLR_CYAN}[File: {path_hl}]{CLR_RESET}")
                    print(f"    {CLR_DIM}--------------------------------------------------------------------------------{CLR_RESET}")
                    for l in f['content'].splitlines():
                        l_hl = highlight_text(l, search_words, CLR_BOLD + CLR_YELLOW, CLR_WHITE)
                        print(f"    {CLR_WHITE}{l_hl}{CLR_RESET}")
                    print(f"    {CLR_DIM}--------------------------------------------------------------------------------{CLR_RESET}")
            
    print("\n" + "="*80 + "\n")

# ==============================================================================
# Terminal Markdown Renderer (Pure-Python, Zero External Dependencies)
# ==============================================================================

_SGR_RESET = "\033[0m"
_SGR_BOLD = "\033[1m"
_SGR_DIM = "\033[2m"
_SGR_ITALIC = "\033[3m"
_SGR_UNDERLINE = "\033[4m"
_SGR_STRIKE = "\033[9m"
_SGR_RED = "\033[31m"
_SGR_GREEN = "\033[32m"
_SGR_YELLOW = "\033[33m"
_SGR_BLUE = "\033[34m"
_SGR_MAGENTA = "\033[35m"
_SGR_CYAN = "\033[36m"

_ANSI_RE = re.compile(r"\033\[[0-9;]*[A-Za-z]")
_TOKEN_RE = re.compile(r"\033\[[0-9;]*[A-Za-z]|\n|[^\S\n]+|[^\s\033]+|\033")
_AUTOLINK_RE = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TABLE_DELIM_CELL_RE = re.compile(r"^\s*:?-{1,}:?\s*$")
_FENCE_OPEN_RE = re.compile(r"^(\s*)(`{3,}|~{3,})(.*)$")
_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?)|)$")
_SETEXT_UNDERLINE_RE = re.compile(r"^\s{0,3}(=+|-+)\s*$")
_HR_RE = re.compile(r"^\s{0,3}(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$")
_BQ_LINE_RE = re.compile(r"^\s{0,3}>(.*)$")
_ALERT_HEADER_RE = re.compile(r"^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.IGNORECASE)
_UL_ITEM_RE = re.compile(r"^(\s*)([-*+])\s+(.*)$")
_OL_ITEM_RE = re.compile(r"^(\s*)(\d{1,9}[.)])\s+(.*)$")
_TASK_BODY_RE = re.compile(r"^\[( |x|X)\]\s*(.*)$")

_ALERT_STYLES = {
    "NOTE": ("ℹ️ ", "Note", _SGR_BLUE),
    "TIP": ("💡", "Tip", _SGR_GREEN),
    "IMPORTANT": ("❗", "Important", _SGR_MAGENTA),
    "WARNING": ("⚠️ ", "Warning", _SGR_YELLOW),
    "CAUTION": ("🛑", "Caution", _SGR_RED),
}


def get_terminal_width(default=100, min_width=40):
    """Determines output width from COLUMNS, stdout/stderr TTYs, or default."""
    cols_env = os.environ.get("COLUMNS")
    if cols_env:
        try:
            cols = int(cols_env)
            if cols > 0:
                return max(min_width, cols)
        except ValueError:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            cols = os.get_terminal_size(stream.fileno()).columns
            if cols > 0:
                return max(min_width, cols)
        except Exception:
            pass
    return max(min_width, default)


def strip_ansi(text):
    """Removes ANSI CSI escape sequences from text."""
    return _ANSI_RE.sub("", text)


def char_display_width(ch):
    """Returns terminal column display width (0, 1, or 2) for a Unicode character."""
    if not ch:
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def visible_width(text):
    """Returns visible display column width of text, ignoring ANSI sequences."""
    return sum(char_display_width(ch) for ch in strip_ansi(text))


def _update_sgr(cur_sgr, seq):
    """Tracks active SGR styling state across ANSI SGR escape sequences."""
    if not seq.endswith("m"):
        return cur_sgr
    if seq in ("\033[0m", "\033[m"):
        return ""
    if seq.startswith("\033[0;"):
        return "\033[" + seq[4:]
    return cur_sgr + seq


def _tokenize_ansi_words(text):
    """Splits a single-line ANSI-styled string into ('word'|'ws'|'nl', token) pairs."""
    tokens = []
    buf = []
    for match in _TOKEN_RE.finditer(text):
        part = match.group(0)
        if part == "\n":
            if buf:
                tokens.append(("word", "".join(buf)))
                buf = []
            tokens.append(("nl", "\n"))
        elif part.isspace():
            if buf:
                tokens.append(("word", "".join(buf)))
                buf = []
            tokens.append(("ws", part))
        else:
            buf.append(part)
    if buf:
        tokens.append(("word", "".join(buf)))
    return tokens


def wrap_ansi_line(text, max_width, first_prefix="", cont_prefix="", base_style="", use_color=True, break_long_words=False):
    """Wraps ANSI-styled text to max_width while preserving SGR state across line breaks."""
    active_base = base_style if use_color else ""
    if not text:
        return [first_prefix]

    tokens = _tokenize_ansi_words(text)
    if not tokens:
        return [first_prefix]

    avail_first = max(1, max_width - visible_width(first_prefix))
    avail_cont = max(1, max_width - visible_width(cont_prefix))

    lines = []
    cur_prefix = first_prefix
    cur_avail = avail_first
    cur_parts = [active_base] if active_base else []
    cur_w = 0
    cur_sgr = active_base
    has_content = False
    pending_ws = ""
    pending_ws_w = 0

    def flush_line():
        nonlocal cur_prefix, cur_avail, cur_parts, cur_w, has_content, pending_ws, pending_ws_w
        if has_content:
            line_body = "".join(cur_parts)
            if use_color and cur_sgr:
                line_body += _SGR_RESET
        else:
            line_body = ""
        lines.append(f"{cur_prefix}{line_body}")
        cur_prefix = cont_prefix
        cur_avail = avail_cont
        cur_parts = [cur_sgr] if (use_color and cur_sgr) else []
        cur_w = 0
        has_content = False
        pending_ws = ""
        pending_ws_w = 0

    def apply_sgr_from_token(tok):
        nonlocal cur_sgr
        for m in _ANSI_RE.finditer(tok):
            cur_sgr = _update_sgr(cur_sgr, m.group(0))

    def append_broken_word(word):
        nonlocal cur_w, has_content
        pos = 0
        while pos < len(word):
            m = _ANSI_RE.match(word, pos)
            if m:
                seq = m.group(0)
                cur_parts.append(seq)
                apply_sgr_from_token(seq)
                pos = m.end()
                continue
            ch = word[pos]
            cw = char_display_width(ch)
            if cur_w > 0 and cur_w + cw > cur_avail:
                flush_line()
            cur_parts.append(ch)
            cur_w += cw
            has_content = True
            pos += 1

    for kind, tok in tokens:
        if kind == "nl":
            flush_line()
            continue
        if kind == "ws":
            if has_content:
                pending_ws += tok
                pending_ws_w += visible_width(tok)
            continue

        word_w = visible_width(tok)
        if word_w == 0:
            cur_parts.append(tok)
            apply_sgr_from_token(tok)
            continue

        needed_w = (pending_ws_w if has_content else 0) + word_w
        if has_content and cur_w + needed_w > cur_avail:
            flush_line()

        if has_content and pending_ws:
            cur_parts.append(pending_ws)
            cur_w += pending_ws_w
        pending_ws = ""
        pending_ws_w = 0

        if break_long_words and word_w > cur_avail:
            append_broken_word(tok)
        else:
            cur_parts.append(tok)
            cur_w += word_w
            has_content = True
            apply_sgr_from_token(tok)

    if has_content or not lines:
        if has_content:
            line_body = "".join(cur_parts)
            if use_color and cur_sgr:
                line_body += _SGR_RESET
        else:
            line_body = ""
        lines.append(f"{cur_prefix}{line_body}")

    return lines


# ==============================================================================
# LaTeX Math Renderer (Pure-Python, Unicode & 2D Box Layout)
# ==============================================================================

_LATEX_SYMBOLS = {
    # Lowercase Greek
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "varkappa": "ϰ", "lambda": "λ", "mu": "μ",
    "nu": "ν", "xi": "ξ", "omicron": "ο", "pi": "π", "varpi": "ϖ",
    "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ",
    "upsilon": "υ", "phi": "φ", "varphi": "ϕ", "chi": "χ", "psi": "ψ",
    "omega": "ω",
    # Uppercase Greek
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
    "Omega": "Ω", "Alpha": "Α", "Beta": "Β", "Epsilon": "Ε", "Zeta": "Ζ",
    "Eta": "Η", "Iota": "Ι", "Kappa": "Κ", "Mu": "Μ", "Nu": "Ν",
    "Omicron": "Ο", "Rho": "Ρ", "Tau": "Τ", "Chi": "Χ",
    # Operators & Relations
    "pm": "±", "mp": "∓", "times": "×", "cdot": "·", "cdots": "⋯",
    "div": "÷", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
    "neq": "≠", "ne": "≠", "approx": "≈", "equiv": "≡", "sim": "∼",
    "simeq": "≃", "cong": "≅", "propto": "∝", "ll": "≪", "gg": "≫",
    "prec": "≺", "succ": "≻", "preceq": "⪯", "succeq": "⪰",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩",
    "sqcup": "⊔", "sqcap": "⊓", "setminus": "∖", "emptyset": "∅",
    "varnothing": "∅", "forall": "∀", "exists": "∃", "nexists": "∄",
    "neg": "¬", "lnot": "¬", "land": "∧", "wedge": "∧", "lor": "∨",
    "vee": "∨", "oplus": "⊕", "otimes": "⊗", "odot": "⊙", "ominus": "⊖",
    "oslash": "⊘", "circ": "∘", "bullet": "•", "star": "⋆", "ast": "∗",
    "dagger": "†", "ddagger": "‡", "infty": "∞", "partial": "∂", "nabla": "∇",
    "hbar": "ℏ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ",
    "wp": "℘", "angle": "∠", "perp": "⊥", "parallel": "∥", "triangle": "△",
    "square": "□", "Box": "□", "diamond": "◇", "checkmark": "✓", "degree": "°",
    "prime": "′", "ldots": "…", "dots": "…", "vdots": "⋮", "ddots": "⋱",
    "therefore": "∴", "because": "∵", "mid": "∣", "nmid": "∤",
    "vdash": "⊢", "models": "⊨", "top": "⊤", "bot": "⊥", "colon": ":",
    "coloneqq": "≔", "eqqcolon": "≕", "triangleq": "≜", "asymp": "≍",
    "lt": "<", "gt": ">",
    # Arrows
    "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←",
    "leftrightarrow": "↔", "Rightarrow": "⇒", "implies": "⇒",
    "Leftarrow": "⇐", "impliedby": "⇐", "Leftrightarrow": "⇔", "iff": "⇔",
    "mapsto": "↦", "longmapsto": "⟼", "longrightarrow": "⟶",
    "longleftarrow": "⟵", "longleftrightarrow": "⟷",
    "Longrightarrow": "⟹", "Longleftarrow": "⟸", "Longleftrightarrow": "⟺",
    "uparrow": "↑", "downarrow": "↓", "updownarrow": "↕",
    "Uparrow": "⇑", "Downarrow": "⇓", "nearrow": "↗", "searrow": "↘",
    "swarrow": "↙", "nwarrow": "↖", "hookrightarrow": "↪", "hookleftarrow": "↩",
    "rightharpoonup": "⇀", "rightharpoondown": "⇁", "leftharpoonup": "↼",
    "rightleftharpoons": "⇌", "leadsto": "⇝",
    # Delimiters & Escapes & Spacing
    "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋",
    "lceil": "⌈", "rceil": "⌉", "lvert": "|", "rvert": "|", "vert": "|",
    "lVert": "‖", "rVert": "‖", "Vert": "‖", "backslash": "\\",
    "{": "{", "}": "}", "|": "‖", "$": "$", "%": "%", "&": "&", "#": "#", "_": "_",
    ",": " ", ";": " ", ":": " ", " ": " ", "thinspace": " ", "enspace": " ",
    "quad": "  ", "qquad": "    ", "!": "",
}

_LATEX_BIGOPS = {
    "sum": "∑", "prod": "∏", "coprod": "∐",
    "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "bigcup": "⋃", "bigcap": "⋂", "bigoplus": "⨁", "bigotimes": "⨂",
    "bigvee": "⋁", "bigwedge": "⋀", "bigsqcup": "⨆",
    "lim": "lim", "limsup": "lim sup", "liminf": "lim inf",
    "sup": "sup", "inf": "inf", "max": "max", "min": "min",
    "argmax": "argmax", "argmin": "argmin",
}

_LATEX_INTEGRAL_OPS = {"int", "iint", "iiint", "oint"}

_LATEX_FUNCS = {
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh", "coth",
    "exp", "log", "ln", "lg", "det", "dim", "ker", "hom", "deg",
    "gcd", "lcm", "Pr", "arg", "sgn", "rank", "tr", "diag",
    "Var", "Cov", "Corr",
}

_LATEX_BINARY_CMDS = {
    "pm", "mp", "times", "cdot", "div", "leq", "le", "geq", "ge",
    "neq", "ne", "approx", "equiv", "sim", "simeq", "cong", "propto",
    "ll", "gg", "prec", "succ", "preceq", "succeq", "in", "notin", "ni",
    "subset", "subseteq", "supset", "supseteq", "cup", "cap", "sqcup", "sqcap",
    "setminus", "land", "wedge", "lor", "vee", "oplus", "otimes", "odot",
    "ominus", "oslash", "circ", "star", "to", "rightarrow", "leftarrow", "gets",
    "leftrightarrow", "Rightarrow", "implies", "Leftarrow", "impliedby",
    "Leftrightarrow", "iff", "mapsto", "longmapsto", "longrightarrow",
    "longleftarrow", "longleftrightarrow", "Longrightarrow", "Longleftarrow",
    "Longleftrightarrow", "hookrightarrow", "hookleftarrow",
    "rightleftharpoons", "leadsto", "coloneqq", "eqqcolon", "triangleq",
    "asymp", "mid", "nmid", "vdash", "models", "parallel", "perp",
    "therefore", "because",
}

_LATEX_NOT_MAP = {
    "=": "≠", "<": "≮", ">": "≯", "in": "∉", "ni": "∌",
    "equiv": "≢", "subset": "⊄", "subseteq": "⊈", "supset": "⊅",
    "supseteq": "⊉", "sim": "≁", "simeq": "≄", "cong": "≇", "approx": "≉",
    "leq": "≰", "le": "≰", "geq": "≱", "ge": "≱",
    "prec": "⊀", "succ": "⊁", "mid": "∤", "parallel": "∦",
    "exists": "∄",
}

_LATEX_ACCENTS = {
    "hat": "\u0302", "widehat": "\u0302",
    "bar": "\u0304", "overline": "\u0304",
    "tilde": "\u0303", "widetilde": "\u0303",
    "vec": "\u20D7", "dot": "\u0307", "ddot": "\u0308",
    "acute": "\u0301", "grave": "\u0300", "breve": "\u0306", "check": "\u030C",
}

_LATEX_NOOP_CMDS = {
    "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle",
    "limits", "nolimits", "bigl", "bigr", "Bigl", "Bigr",
    "biggl", "biggr", "Biggl", "Biggr", "bigm", "Bigm",
    "big", "Big", "bigg", "Bigg", "mathstrut", "strut",
    "nonumber", "notag", "allowbreak",
}

_LATEX_SKIP_ARG_CMDS = {
    "label", "hspace", "vspace", "phantom", "hphantom", "vphantom",
    "color", "kern", "mkern", "mskip",
}

_SUPERSCRIPT_MAP = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
    "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "−": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
    "′": "′", "*": "⁎",
    "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ", "g": "ᵍ",
    "h": "ʰ", "i": "ⁱ", "j": "ʲ", "k": "ᵏ", "l": "ˡ", "m": "ᵐ", "n": "ⁿ",
    "o": "ᵒ", "p": "ᵖ", "r": "ʳ", "s": "ˢ", "t": "ᵗ", "u": "ᵘ", "v": "ᵛ",
    "w": "ʷ", "x": "ˣ", "y": "ʸ", "z": "ᶻ",
    "A": "ᴬ", "B": "ᴮ", "D": "ᴰ", "E": "ᴱ", "G": "ᴳ", "H": "ᴴ", "I": "ᴵ",
    "J": "ᴶ", "K": "ᴷ", "L": "ᴸ", "M": "ᴹ", "N": "ᴺ", "O": "ᴼ", "P": "ᴾ",
    "R": "ᴿ", "T": "ᵀ", "U": "ᵁ", "V": "ⱽ", "W": "ᵂ",
    "β": "ᵝ", "γ": "ᵞ", "δ": "ᵟ", "θ": "ᶿ", "ι": "ᶥ", "φ": "ᵠ", "χ": "ᵡ",
}

_SUBSCRIPT_MAP = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄",
    "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
    "+": "₊", "-": "₋", "−": "₋", "=": "₌", "(": "₍", ")": "₎",
    "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ", "l": "ₗ",
    "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ", "t": "ₜ",
    "u": "ᵤ", "v": "ᵥ", "x": "ₓ",
    "β": "ᵦ", "γ": "ᵧ", "ρ": "ᵨ", "φ": "ᵩ", "χ": "ᵪ",
}

_BB_SPECIAL = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}
_CAL_SPECIAL = {"B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ", "I": "ℐ", "L": "ℒ", "M": "ℳ", "R": "ℛ", "e": "ℯ", "g": "ℊ", "o": "ℴ"}
_FRAK_SPECIAL = {"C": "ℭ", "H": "ℌ", "I": "ℑ", "R": "ℜ", "Z": "ℨ"}


def _to_super(text):
    """Converts short script text to Unicode superscripts if all chars map; else None."""
    norm = re.sub(r"\s*([+\-=,])\s*", r"\1", text.strip())
    if not norm:
        return ""
    res = []
    for ch in norm:
        mapped = _SUPERSCRIPT_MAP.get(ch)
        if mapped is None:
            return None
        res.append(mapped)
    return "".join(res)


def _to_sub(text):
    """Converts short script text to Unicode subscripts if all chars map; else None."""
    norm = re.sub(r"\s*([+\-=,])\s*", r"\1", text.strip())
    if not norm:
        return ""
    res = []
    for ch in norm:
        mapped = _SUBSCRIPT_MAP.get(ch)
        if mapped is None:
            return None
        res.append(mapped)
    return "".join(res)


def _apply_math_font(text, kind):
    """Maps ASCII letters/digits into Unicode mathematical font alphabets."""
    out = []
    for ch in text:
        if kind == "bb":
            if ch in _BB_SPECIAL:
                out.append(_BB_SPECIAL[ch])
            elif "A" <= ch <= "Z":
                out.append(chr(0x1D538 + ord(ch) - ord("A")))
            elif "a" <= ch <= "z":
                out.append(chr(0x1D552 + ord(ch) - ord("a")))
            elif "0" <= ch <= "9":
                out.append(chr(0x1D7D8 + ord(ch) - ord("0")))
            else:
                out.append(ch)
        elif kind == "cal":
            if ch in _CAL_SPECIAL:
                out.append(_CAL_SPECIAL[ch])
            elif "A" <= ch <= "Z":
                out.append(chr(0x1D49C + ord(ch) - ord("A")))
            elif "a" <= ch <= "z":
                out.append(chr(0x1D4B6 + ord(ch) - ord("a")))
            else:
                out.append(ch)
        elif kind == "frak":
            if ch in _FRAK_SPECIAL:
                out.append(_FRAK_SPECIAL[ch])
            elif "A" <= ch <= "Z":
                out.append(chr(0x1D504 + ord(ch) - ord("A")))
            elif "a" <= ch <= "z":
                out.append(chr(0x1D51E + ord(ch) - ord("a")))
            else:
                out.append(ch)
        elif kind == "bf":
            if "A" <= ch <= "Z":
                out.append(chr(0x1D400 + ord(ch) - ord("A")))
            elif "a" <= ch <= "z":
                out.append(chr(0x1D41A + ord(ch) - ord("a")))
            elif "0" <= ch <= "9":
                out.append(chr(0x1D7CE + ord(ch) - ord("0")))
            else:
                out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


class _MathBox:
    """2D character grid with baseline row index for LaTeX formula layout."""

    def __init__(self, lines, baseline=0):
        self.lines = lines if lines else [""]
        self.baseline = max(0, min(baseline, len(self.lines) - 1))

    @property
    def width(self):
        return max((visible_width(l) for l in self.lines), default=0)

    @property
    def height(self):
        return len(self.lines)


def _box_str(s):
    return _MathBox([s], 0)


def _pad_to_width(s, target_w, align="left"):
    vw = visible_width(s)
    pad = max(0, target_w - vw)
    if align == "right":
        return (" " * pad) + s
    if align == "center":
        left_p = pad // 2
        right_p = pad - left_p
        return (" " * left_p) + s + (" " * right_p)
    return s + (" " * pad)


def _box_hcat(boxes):
    """Horizontally concatenates _MathBox objects aligned by baseline."""
    if not boxes:
        return _box_str("")
    if all(b.height == 1 for b in boxes):
        return _box_str("".join(b.lines[0] for b in boxes))
    max_above = max(b.baseline for b in boxes)
    max_below = max(b.height - 1 - b.baseline for b in boxes)
    total_h = max_above + 1 + max_below
    widths = [b.width for b in boxes]
    out_lines = []
    for r in range(total_h):
        row_parts = []
        for idx, b in enumerate(boxes):
            b_row = r - (max_above - b.baseline)
            if 0 <= b_row < b.height:
                row_parts.append(_pad_to_width(b.lines[b_row], widths[idx], "left"))
            else:
                row_parts.append(" " * widths[idx])
        out_lines.append("".join(row_parts))
    return _MathBox(out_lines, max_above)


def _box_vcat(boxes, align="center", gap=0):
    """Vertically stacks _MathBox objects with optional alignment and blank gap rows."""
    if not boxes:
        return _box_str("")
    max_w = max((b.width for b in boxes), default=0)
    out_lines = []
    for idx, b in enumerate(boxes):
        if idx > 0 and gap > 0:
            out_lines.extend([" " * max_w] * gap)
        for line in b.lines:
            out_lines.append(_pad_to_width(line, max_w, align))
    return _MathBox(out_lines, len(out_lines) // 2)


def _box_frac(num_box, den_box):
    """Creates a 2D stacked fraction box with a horizontal fraction bar."""
    bar_w = max(num_box.width, den_box.width, 2)
    out_lines = [_pad_to_width(l, bar_w, "center") for l in num_box.lines]
    baseline = len(out_lines)
    out_lines.append("─" * bar_w)
    out_lines.extend(_pad_to_width(l, bar_w, "center") for l in den_box.lines)
    return _MathBox(out_lines, baseline)


def _delim_column(delim, height, baseline):
    """Builds vertical delimiter glyph pieces for a box of given height."""
    if delim in ("", "."):
        return [""] * height
    if height <= 1:
        return [delim]
    mid = max(1, min(height - 2, baseline)) if height >= 3 else 0
    if delim == "(":
        return ["⎛"] + ["⎜"] * (height - 2) + ["⎝"]
    if delim == ")":
        return ["⎞"] + ["⎟"] * (height - 2) + ["⎠"]
    if delim == "[":
        return ["⎡"] + ["⎢"] * (height - 2) + ["⎣"]
    if delim == "]":
        return ["⎤"] + ["⎥"] * (height - 2) + ["⎦"]
    if delim == "{":
        if height == 2:
            return ["⎧", "⎩"]
        col = ["⎪"] * height
        col[0], col[mid], col[-1] = "⎧", "⎨", "⎩"
        return col
    if delim == "}":
        if height == 2:
            return ["⎫", "⎭"]
        col = ["⎪"] * height
        col[0], col[mid], col[-1] = "⎫", "⎬", "⎭"
        return col
    if delim in ("‖", "||"):
        return ["║"] * height
    if delim == "⌊":
        return ["⎢"] * (height - 1) + ["⎣"]
    if delim == "⌋":
        return ["⎥"] * (height - 1) + ["⎦"]
    if delim == "⌈":
        return ["⎡"] + ["⎢"] * (height - 1)
    if delim == "⌉":
        return ["⎤"] + ["⎥"] * (height - 1)
    return ["│"] * height


def _box_wrap_delims(inner_box, left_d, right_d):
    """Wraps a _MathBox in tall left/right Unicode delimiters."""
    ld = "" if left_d == "." else left_d
    rd = "" if right_d == "." else right_d
    if inner_box.height <= 1:
        return _box_str(f"{ld}{inner_box.lines[0]}{rd}")
    l_col = _delim_column(ld, inner_box.height, inner_box.baseline)
    r_col = _delim_column(rd, inner_box.height, inner_box.baseline)
    w = inner_box.width
    lines = [
        f"{l_col[r]}{_pad_to_width(inner_box.lines[r], w, 'left')}{r_col[r]}"
        for r in range(inner_box.height)
    ]
    return _MathBox(lines, inner_box.baseline)


def _has_outer_parens(s):
    if not (s.startswith("(") and s.endswith(")")):
        return False
    depth = 0
    for idx, ch in enumerate(s):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and idx < len(s) - 1:
                return False
    return depth == 0


def _needs_inline_parens(s):
    """Returns True if an inline fraction operand needs outer parentheses."""
    s = s.strip()
    if not s or _has_outer_parens(s):
        return False
    depth = 0
    for idx, ch in enumerate(s):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and (ch in " +/" or (ch == "-" and idx > 0)):
            return True
    return False


_SCRIPT_AND_MARK_CHARS = set(_SUPERSCRIPT_MAP.values()) | set(_SUBSCRIPT_MAP.values()) | set(_LATEX_ACCENTS.values()) | {"′"}


def _base_char_count(s):
    return sum(1 for ch in s if ch not in _SCRIPT_AND_MARK_CHARS)


def _den_needs_inline_parens(den_s):
    """Returns True if an inline fraction denominator needs parentheses for readability."""
    s = den_s.strip()
    if not s or _has_outer_parens(s):
        return False
    if _needs_inline_parens(s) or s.startswith("-"):
        return True
    if s.isdigit() or s.startswith("√"):
        return False
    if re.match(r"^[A-Za-zΑ-Ωα-ω\u2100-\u214F\U0001D400-\U0001D7FF]+\([^()]+\)$", s):
        return False
    base_n = _base_char_count(s)
    if s.startswith("∂") and base_n <= 2:
        return False
    return base_n > 1


def _box_sqrt(inner_box, index_str="", display=True):
    """Renders a square/n-th root box either compactly (1-line) or 2D radical."""
    if inner_box.height <= 1:
        s = inner_box.lines[0].strip()
        if not index_str:
            rad = "√"
        elif index_str == "3":
            rad = "∛"
        elif index_str == "4":
            rad = "∜"
        else:
            sup_idx = _to_super(index_str)
            rad = f"{sup_idx}√" if sup_idx else f"({index_str})√"
        if not _has_outer_parens(s) and not s.isdigit() and (_needs_inline_parens(s) or _base_char_count(s) > 1):
            return _box_str(f"{rad}({s})")
        return _box_str(f"{rad}{s}")

    w = inner_box.width
    h = inner_box.height
    idx_prefix = (_to_super(index_str) or index_str) if index_str else ""
    iw = visible_width(idx_prefix)
    pad_w = max(1, iw)
    out = [(" " * pad_w) + "┌" + ("─" * w)]
    for r in range(h - 1):
        row_s = _pad_to_width(inner_box.lines[r], w, "left")
        if r == h - 2 and idx_prefix:
            out.append((" " * (pad_w - iw)) + idx_prefix + "│" + row_s)
        else:
            out.append((" " * pad_w) + "│" + row_s)
    bot_s = _pad_to_width(inner_box.lines[h - 1], w, "left")
    out.append((" " * (pad_w - 1)) + "╲│" + bot_s)
    return _MathBox(out, inner_box.baseline + 1)


def _format_inline_script(marker, script_str):
    """Formats inline superscript/subscript using Unicode glyphs when possible."""
    if not script_str:
        return ""
    conv = _to_super(script_str) if marker == "^" else _to_sub(script_str)
    if conv is not None:
        return conv
    if visible_width(script_str) == 1:
        return f"{marker}{script_str}"
    if script_str.startswith("(") and script_str.endswith(")"):
        return f"{marker}{script_str}"
    return f"{marker}({script_str})"


def _box_bigop(op_str, sub_str, sup_str, is_integral=False, display=True):
    """Renders big operators (sum, prod, int, lim) in inline or 2D display mode."""
    if sub_str:
        sub_str = re.sub(r"\s*([=+\-])\s*", r"\1", sub_str)
    if sup_str:
        sup_str = re.sub(r"\s*([=+\-])\s*", r"\1", sup_str)
    if not display:
        sub_part = _format_inline_script("_", sub_str) if sub_str else ""
        sup_part = _format_inline_script("^", sup_str) if sup_str else ""
        return _box_str(f"{op_str}{sub_part}{sup_part}")

    if is_integral:
        if not sub_str and not sup_str:
            return _box_str(op_str)
        op_w = visible_width(op_str)
        max_lim_w = max(visible_width(sup_str), visible_width(sub_str))
        lines = []
        baseline = 0
        if sup_str:
            lines.append((" " * op_w) + sup_str)
            baseline = 1
        lines.append(op_str + (" " * max_lim_w))
        if sub_str:
            lines.append((" " * op_w) + sub_str)
        return _MathBox(lines, baseline)

    parts = []
    baseline = 0
    if sup_str:
        parts.append(_box_str(sup_str))
        baseline = 1
    parts.append(_box_str(op_str))
    if sub_str:
        parts.append(_box_str(sub_str))
    stacked = _box_vcat(parts, align="center", gap=0)
    return _MathBox(stacked.lines, baseline)


def _box_matrix(rows_boxes, left_d, right_d, col_aligns=None, col_sep="  ", gap=0):
    """Aligns a 2D list of _MathBox cells into a bordered matrix/environment box."""
    if not rows_boxes:
        return _box_wrap_delims(_box_str(""), left_d, right_d)
    num_cols = max((len(r) for r in rows_boxes), default=0)
    if num_cols == 0:
        return _box_wrap_delims(_box_str(""), left_d, right_d)
    aligns = col_aligns or ["center"] * num_cols
    if len(aligns) < num_cols:
        aligns = aligns + [aligns[-1]] * (num_cols - len(aligns))

    col_w = [0] * num_cols
    for row in rows_boxes:
        for c, cell in enumerate(row):
            col_w[c] = max(col_w[c], cell.width)

    row_boxes = []
    for row in rows_boxes:
        padded_cells = []
        for c in range(num_cols):
            cell = row[c] if c < len(row) else _box_str("")
            if c > 0 and col_sep:
                padded_cells.append(_box_str(col_sep))
            padded_lines = [_pad_to_width(l, col_w[c], aligns[c]) for l in cell.lines]
            padded_cells.append(_MathBox(padded_lines, cell.baseline))
        row_boxes.append(_box_hcat(padded_cells))

    if gap == 0 and any(rb.height > 1 for rb in row_boxes):
        gap = 1
    stacked = _box_vcat(row_boxes, align="left", gap=gap)
    return _box_wrap_delims(stacked, left_d, right_d)


def _box_boxed(inner_box):
    """Wraps a _MathBox in a Unicode box border."""
    w = inner_box.width
    top = "┌" + ("─" * (w + 2)) + "┐"
    bot = "└" + ("─" * (w + 2)) + "┘"
    mid = [f"│ {_pad_to_width(l, w, 'left')} │" for l in inner_box.lines]
    return _MathBox([top] + mid + [bot], inner_box.baseline + 1)


def _tokenize_latex(src):
    """Tokenizes a LaTeX math string into (kind, value) pairs, skipping % comments."""
    tokens = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch == "%":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                tokens.append(("char", "\\"))
                i += 1
            elif src[i + 1].isalpha():
                j = i + 1
                while j < n and src[j].isalpha():
                    j += 1
                tokens.append(("cmd", src[i + 1:j]))
                i = j
            else:
                tokens.append(("cmd", src[i + 1]))
                i += 2
            continue
        if ch == "{":
            tokens.append(("lbrace", "{"))
            i += 1
        elif ch == "}":
            tokens.append(("rbrace", "}"))
            i += 1
        elif ch == "[":
            tokens.append(("lbrack", "["))
            i += 1
        elif ch == "]":
            tokens.append(("rbrack", "]"))
            i += 1
        elif ch == "^":
            tokens.append(("sup", "^"))
            i += 1
        elif ch == "_":
            tokens.append(("sub", "_"))
            i += 1
        elif ch == "&":
            tokens.append(("amp", "&"))
            i += 1
        elif ch.isspace():
            j = i
            while j < n and src[j].isspace():
                j += 1
            tokens.append(("ws", src[i:j]))
            i = j
        else:
            tokens.append(("char", ch))
            i += 1
    return tokens


class _LatexParser:
    """Recursive-descent LaTeX math parser producing 2D _MathBox layouts."""

    def __init__(self, tokens, display=False):
        self.tokens = tokens
        self.pos = 0
        self.n = len(tokens)
        self.display = display

    def _peek(self, skip_ws=True):
        idx = self.pos
        if skip_ws:
            while idx < self.n and self.tokens[idx][0] == "ws":
                idx += 1
        return self.tokens[idx] if idx < self.n else None

    def _skip_ws(self):
        while self.pos < self.n and self.tokens[self.pos][0] == "ws":
            self.pos += 1

    def _consume_braced_raw(self):
        self._skip_ws()
        if self.pos >= self.n or self.tokens[self.pos][0] != "lbrace":
            if self.pos < self.n and self.tokens[self.pos][0] in ("char", "cmd"):
                val = self.tokens[self.pos][1]
                self.pos += 1
                return val
            return ""
        self.pos += 1
        depth = 1
        parts = []
        while self.pos < self.n and depth > 0:
            kind, val = self.tokens[self.pos]
            self.pos += 1
            if kind == "lbrace":
                depth += 1
                parts.append("{")
            elif kind == "rbrace":
                depth -= 1
                if depth > 0:
                    parts.append("}")
            elif kind == "cmd":
                parts.append("\\" + val)
            else:
                parts.append(val)
        return "".join(parts)

    def _consume_braced_tokens(self):
        self._skip_ws()
        if self.pos >= self.n:
            return []
        if self.tokens[self.pos][0] != "lbrace":
            tok = self.tokens[self.pos]
            self.pos += 1
            return [tok]
        self.pos += 1
        depth = 1
        inner = []
        while self.pos < self.n and depth > 0:
            tok = self.tokens[self.pos]
            self.pos += 1
            if tok[0] == "lbrace":
                depth += 1
                inner.append(tok)
            elif tok[0] == "rbrace":
                depth -= 1
                if depth > 0:
                    inner.append(tok)
            else:
                inner.append(tok)
        return inner

    def _consume_optional_bracket_tokens(self):
        self._skip_ws()
        if self.pos >= self.n or self.tokens[self.pos][0] != "lbrack":
            return None
        self.pos += 1
        depth = 1
        inner = []
        while self.pos < self.n and depth > 0:
            tok = self.tokens[self.pos]
            self.pos += 1
            if tok[0] == "lbrack":
                depth += 1
                inner.append(tok)
            elif tok[0] == "rbrack":
                depth -= 1
                if depth > 0:
                    inner.append(tok)
            else:
                inner.append(tok)
        return inner

    def _parse_arg_box(self, display=None):
        inner_tokens = self._consume_braced_tokens()
        if not inner_tokens:
            return _box_str("")
        sub_parser = _LatexParser(inner_tokens, display=self.display if display is None else display)
        return sub_parser.parse()

    def _parse_arg_inline_str(self):
        box = self._parse_arg_box(display=False)
        return " ".join(box.lines).strip()

    def _consume_delim_glyph(self):
        self._skip_ws()
        if self.pos >= self.n:
            return ""
        kind, val = self.tokens[self.pos]
        self.pos += 1
        if kind == "char":
            return "" if val == "." else val
        if kind == "cmd":
            return _LATEX_SYMBOLS.get(val, val)
        if kind in ("lbrack", "rbrack"):
            return val
        return ""

    def _consume_text_arg(self):
        inner_tokens = self._consume_braced_tokens()
        parts = []
        idx = 0
        while idx < len(inner_tokens):
            kind, val = inner_tokens[idx]
            if kind == "ws":
                parts.append(" ")
            elif kind == "cmd":
                if val in _LATEX_SYMBOLS:
                    parts.append(_LATEX_SYMBOLS[val])
                elif val == "\\":
                    parts.append(" ")
                else:
                    parts.append(val)
            else:
                parts.append(val)
            idx += 1
        return "".join(parts)

    def _parse_scripts(self):
        """Consumes optional _ and ^ subscripts/superscripts in either order."""
        sub_str = None
        sup_str = None
        while True:
            nxt = self._peek(skip_ws=True)
            if not nxt or nxt[0] not in ("sub", "sup"):
                break
            self._skip_ws()
            kind, _ = self.tokens[self.pos]
            self.pos += 1
            val = self._parse_arg_inline_str()
            if kind == "sub":
                sub_str = val if sub_str is None else f"{sub_str}, {val}"
            else:
                sup_str = val if sup_str is None else f"{sup_str}, {val}"
        return sub_str, sup_str

    def _attach_scripts(self, base_box, sub_str, sup_str):
        if sub_str is None and sup_str is None:
            return base_box
        if base_box.height <= 1:
            s = base_box.lines[0]
            if sub_str is not None:
                s += _format_inline_script("_", sub_str)
            if sup_str is not None:
                s += _format_inline_script("^", sup_str)
            return _box_str(s)

        lines = list(base_box.lines)
        w = base_box.width
        lines = [_pad_to_width(l, w, "left") for l in lines]
        if sup_str is not None:
            lines[0] = lines[0] + _format_inline_script("^", sup_str)
        if sub_str is not None:
            lines[-1] = lines[-1] + _format_inline_script("_", sub_str)
        return _MathBox(lines, base_box.baseline)

    def _split_env_rows(self, body_tokens):
        """Splits environment body tokens into rows (by \\\\) and cells (by &)."""
        rows = []
        cur_row = []
        cur_cell = []
        env_depth = 0
        brace_depth = 0
        idx = 0
        m = len(body_tokens)
        while idx < m:
            tok = body_tokens[idx]
            kind, val = tok
            if kind == "lbrace":
                brace_depth += 1
            elif kind == "rbrace":
                brace_depth = max(0, brace_depth - 1)
            elif kind == "cmd" and val == "begin":
                env_depth += 1
            elif kind == "cmd" and val == "end":
                env_depth = max(0, env_depth - 1)

            if env_depth == 0 and brace_depth == 0:
                if kind == "amp":
                    cur_row.append(cur_cell)
                    cur_cell = []
                    idx += 1
                    continue
                if kind == "cmd" and val == "\\":
                    cur_row.append(cur_cell)
                    rows.append(cur_row)
                    cur_row = []
                    cur_cell = []
                    idx += 1
                    # Skip optional [4pt] spacing after \\
                    j = idx
                    while j < m and body_tokens[j][0] == "ws":
                        j += 1
                    if j < m and body_tokens[j][0] == "lbrack":
                        j += 1
                        while j < m and body_tokens[j][0] != "rbrack":
                            j += 1
                        if j < m and body_tokens[j][0] == "rbrack":
                            idx = j + 1
                    continue
            cur_cell.append(tok)
            idx += 1

        if cur_cell or cur_row:
            cur_row.append(cur_cell)
            rows.append(cur_row)
        while rows and all(not any(t[0] != "ws" for t in c) for c in rows[-1]):
            rows.pop()
        return rows

    def _parse_environment(self, env_name):
        """Collects tokens up to matching \\end{env_name} and lays out the environment."""
        body = []
        depth = 1
        while self.pos < self.n and depth > 0:
            tok = self.tokens[self.pos]
            self.pos += 1
            if tok[0] == "cmd" and tok[1] == "begin":
                sub_name = self._consume_braced_raw()
                depth += 1
                body.extend([("cmd", "begin"), ("lbrace", "{")] + [("char", c) for c in sub_name] + [("rbrace", "}")])
            elif tok[0] == "cmd" and tok[1] == "end":
                end_name = self._consume_braced_raw()
                depth -= 1
                if depth == 0:
                    break
                body.extend([("cmd", "end"), ("lbrace", "{")] + [("char", c) for c in end_name] + [("rbrace", "}")])
            else:
                body.append(tok)

        matrix_delims = {
            "pmatrix": ("(", ")"),
            "bmatrix": ("[", "]"),
            "Bmatrix": ("{", "}"),
            "vmatrix": ("|", "|"),
            "Vmatrix": ("‖", "‖"),
            "matrix": ("", ""),
            "smallmatrix": ("", ""),
            "array": ("", ""),
        }

        if env_name == "array":
            p_tmp = _LatexParser(body, display=self.display)
            p_tmp._consume_braced_tokens()
            body = body[p_tmp.pos:]

        rows_tokens = self._split_env_rows(body)

        if env_name in matrix_delims:
            ld, rd = matrix_delims[env_name]
            if not self.display or env_name == "smallmatrix":
                row_strs = []
                for row in rows_tokens:
                    cells_s = [_LatexParser(ct, display=False).parse().lines[0] for ct in row]
                    row_strs.append(", ".join(cells_s))
                return _box_str(f"{ld}{'; '.join(row_strs)}{rd}")
            rows_boxes = [[_LatexParser(ct, display=True).parse() for ct in row] for row in rows_tokens]
            return _box_matrix(rows_boxes, ld, rd, col_aligns=None, col_sep="  ")

        if env_name in ("cases", "dcases", "rcases"):
            ld = "" if env_name == "rcases" else "{"
            rd = "}" if env_name == "rcases" else ""
            if not self.display:
                row_strs = []
                for row in rows_tokens:
                    cells_s = [_LatexParser(ct, display=False).parse().lines[0] for ct in row]
                    row_strs.append(", ".join(c for c in cells_s if c))
                return _box_str(f"{ld} {'; '.join(row_strs)} {rd}".strip())
            rows_boxes = [[_LatexParser(ct, display=True).parse() for ct in row] for row in rows_tokens]
            return _box_matrix(rows_boxes, ld, rd, col_aligns=["left"] * 4, col_sep="  ")

        # Alignment / multi-line equation environments
        if not self.display:
            row_strs = []
            for row in rows_tokens:
                cells_s = [_LatexParser(ct, display=False).parse().lines[0] for ct in row]
                row_strs.append(" ".join(c for c in cells_s if c))
            return _box_str("; ".join(row_strs))

        rows_boxes = []
        tags = []
        for row in rows_tokens:
            row_tag = None
            cleaned_row = []
            for ct in row:
                cleaned_cell = []
                ci = 0
                while ci < len(ct):
                    if ct[ci][0] == "cmd" and ct[ci][1] == "tag":
                        tp = _LatexParser(ct[ci + 1:], display=False)
                        row_tag = tp._consume_text_arg()
                        ci += 1 + tp.pos
                        continue
                    cleaned_cell.append(ct[ci])
                    ci += 1
                cleaned_row.append(_LatexParser(cleaned_cell, display=True).parse())
            rows_boxes.append(cleaned_row)
            tags.append(row_tag)

        is_align = env_name in ("align", "align*", "aligned", "split")
        num_cols = max((len(r) for r in rows_boxes), default=1)
        if is_align and num_cols >= 2:
            aligns = ["right" if c % 2 == 0 else "left" for c in range(num_cols)]
        else:
            aligns = ["left"] * num_cols

        if any(tags):
            for idx, r_boxes in enumerate(rows_boxes):
                while len(r_boxes) < num_cols:
                    r_boxes.append(_box_str(""))
                r_boxes.append(_box_str(f"({tags[idx]})" if tags[idx] else ""))
            aligns.append("right")

        return _box_matrix(rows_boxes, "", "", col_aligns=aligns, col_sep=" ")

    def _parse_expr(self, stop_tokens=()):
        """Parses a single-row expression until EOF or a stop token."""
        boxes = []
        prev_kind = "start"  # "start", "op", "atom"
        pending_space = False

        def emit_text(s, next_kind, allow_pending_space=True):
            nonlocal prev_kind, pending_space
            if allow_pending_space and pending_space and s and not s.startswith(" "):
                boxes.append(_box_str(" "))
            boxes.append(_box_str(s))
            prev_kind = next_kind
            pending_space = False

        def emit_box(b, next_kind="atom", allow_pending_space=True):
            nonlocal prev_kind, pending_space
            if allow_pending_space and pending_space:
                boxes.append(_box_str(" "))
            boxes.append(b)
            prev_kind = next_kind
            pending_space = False

        while self.pos < self.n:
            kind, val = self.tokens[self.pos]

            if kind in stop_tokens:
                break
            if kind == "cmd" and ("cmd", val) in stop_tokens:
                break
            if kind == "cmd" and val == "\\" and "newline" in stop_tokens:
                break

            if kind == "ws":
                self.pos += 1
                continue

            if kind == "rbrace":
                self.pos += 1
                continue

            if kind == "lbrace":
                group_tokens = self._consume_braced_tokens()
                grp_box = _LatexParser(group_tokens, display=self.display).parse()
                sub_str, sup_str = self._parse_scripts()
                grp_box = self._attach_scripts(grp_box, sub_str, sup_str)
                emit_box(grp_box, "atom")
                continue

            if kind == "amp":
                self.pos += 1
                emit_text("  ", "start", allow_pending_space=False)
                continue

            if kind in ("sup", "sub"):
                # Orphan script at start or after operator
                self.pos += 1
                script_val = self._parse_arg_inline_str()
                emit_text(_format_inline_script("^" if kind == "sup" else "_", script_val), "atom", allow_pending_space=False)
                continue

            if kind == "cmd":
                self.pos += 1

                if val in _LATEX_NOOP_CMDS:
                    continue
                if val in _LATEX_SKIP_ARG_CMDS:
                    self._consume_braced_tokens()
                    continue
                if val in ("textcolor",):
                    self._consume_braced_tokens()
                    arg_box = self._parse_arg_box()
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(arg_box, sub_str, sup_str), "atom")
                    continue

                if val == "\\":
                    # Skip optional [spacing]
                    self._consume_optional_bracket_tokens()
                    emit_text("  ", "start", allow_pending_space=False)
                    continue

                if val == "not":
                    nxt = self._peek(skip_ws=True)
                    if nxt:
                        n_kind, n_val = nxt
                        if n_kind == "char" and n_val in _LATEX_NOT_MAP:
                            self.pos += 1
                            prefix = " " if prev_kind == "atom" else ""
                            emit_text(prefix + _LATEX_NOT_MAP[n_val], "op", allow_pending_space=True)
                            pending_space = True
                            continue
                        if n_kind == "cmd" and n_val in _LATEX_NOT_MAP:
                            self.pos += 1
                            prefix = " " if prev_kind == "atom" else ""
                            emit_text(prefix + _LATEX_NOT_MAP[n_val], "op", allow_pending_space=True)
                            pending_space = True
                            continue
                    emit_text("¬", "op")
                    continue

                if val in ("frac", "dfrac", "tfrac", "cfrac"):
                    use_disp = self.display if val in ("frac", "cfrac") else (val == "dfrac")
                    if use_disp:
                        num_box = self._parse_arg_box(display=True)
                        den_box = self._parse_arg_box(display=True)
                        frac_box = _box_frac(num_box, den_box)
                    else:
                        num_s = self._parse_arg_inline_str()
                        den_s = self._parse_arg_inline_str()
                        num_p = f"({num_s})" if _needs_inline_parens(num_s) else num_s
                        den_p = f"({den_s})" if _den_needs_inline_parens(den_s) else den_s
                        frac_box = _box_str(f"{num_p}/{den_p}")
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(frac_box, sub_str, sup_str), "atom")
                    nxt_after = self._peek(skip_ws=True)
                    if (
                        not use_disp
                        and nxt_after
                        and nxt_after[0] not in ("rbrace", "rbrack", "amp", "sup", "sub")
                        and nxt_after not in (("char", ")"), ("char", ","), ("char", ";"), ("char", "."), ("char", "+"), ("char", "-"), ("char", "="), ("char", "<"), ("char", ">"), ("char", "*"))
                        and (nxt_after[0] != "cmd" or nxt_after[1] not in _LATEX_BINARY_CMDS)
                    ):
                        pending_space = True
                    continue

                if val in ("binom", "dbinom", "tbinom"):
                    use_disp = self.display if val == "binom" else (val == "dbinom")
                    if use_disp:
                        top_box = self._parse_arg_box(display=True)
                        bot_box = self._parse_arg_box(display=True)
                        stacked = _box_vcat([top_box, bot_box], align="center", gap=0)
                        b_box = _box_wrap_delims(stacked, "(", ")")
                    else:
                        top_s = self._parse_arg_inline_str()
                        bot_s = self._parse_arg_inline_str()
                        b_box = _box_str(f"({top_s} choose {bot_s})")
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(b_box, sub_str, sup_str), "atom")
                    continue

                if val == "sqrt":
                    opt = self._consume_optional_bracket_tokens()
                    idx_str = _LatexParser(opt, display=False).parse().lines[0].strip() if opt else ""
                    rad_box = self._parse_arg_box(display=self.display)
                    sq_box = _box_sqrt(rad_box, idx_str, display=self.display)
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(sq_box, sub_str, sup_str), "atom")
                    continue

                if val == "left":
                    ld = self._consume_delim_glyph()
                    inner_box = self._parse_expr(stop_tokens=(("cmd", "right"),))
                    rd = ""
                    nxt = self._peek(skip_ws=True)
                    if nxt and nxt == ("cmd", "right"):
                        self._skip_ws()
                        self.pos += 1
                        rd = self._consume_delim_glyph()
                    wrapped = _box_wrap_delims(inner_box, ld, rd)
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(wrapped, sub_str, sup_str), "atom")
                    continue

                if val == "right":
                    # Stray \right without matching \left
                    rd = self._consume_delim_glyph()
                    emit_text(rd, "atom", allow_pending_space=False)
                    continue

                if val == "begin":
                    env_name = self._consume_braced_raw().strip()
                    env_box = self._parse_environment(env_name)
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(env_box, sub_str, sup_str), "atom")
                    continue

                if val == "boxed":
                    inner_box = self._parse_arg_box(display=self.display)
                    bx = _box_boxed(inner_box) if self.display else _box_str(f"[{inner_box.lines[0]}]")
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(bx, sub_str, sup_str), "atom")
                    continue

                if val in ("overbrace", "underbrace"):
                    inner_box = self._parse_arg_box(display=self.display)
                    sub_str, sup_str = self._parse_scripts()
                    if self.display:
                        w = max(inner_box.width, 3)
                        brace_bar = ("︷" if val == "overbrace" else "︸") * w
                        parts = []
                        if val == "overbrace":
                            if sup_str:
                                parts.append(_box_str(sup_str))
                            parts.append(_box_str(brace_bar))
                            parts.append(inner_box)
                            res_box = _box_vcat(parts, align="center", gap=0)
                            res_box = _MathBox(res_box.lines, len(parts) - 1 - (inner_box.height - 1 - inner_box.baseline))
                        else:
                            parts.append(inner_box)
                            parts.append(_box_str(brace_bar))
                            if sub_str:
                                parts.append(_box_str(sub_str))
                            res_box = _box_vcat(parts, align="center", gap=0)
                            res_box = _MathBox(res_box.lines, inner_box.baseline)
                        emit_box(res_box, "atom")
                    else:
                        emit_box(self._attach_scripts(inner_box, sub_str, sup_str), "atom")
                    continue

                if val in ("overset", "underset", "stackrel"):
                    arg1 = self._parse_arg_box(display=self.display)
                    arg2 = self._parse_arg_box(display=self.display)
                    if self.display:
                        if val == "underset":
                            stacked = _box_vcat([arg2, arg1], align="center", gap=0)
                            res_box = _MathBox(stacked.lines, arg2.baseline)
                        else:
                            stacked = _box_vcat([arg1, arg2], align="center", gap=0)
                            res_box = _MathBox(stacked.lines, arg1.height + arg2.baseline)
                        emit_box(res_box, "atom")
                    else:
                        emit_box(_box_str(f"{arg2.lines[0]}"), "atom")
                    continue

                if val in ("xrightarrow", "xleftarrow"):
                    self._consume_optional_bracket_tokens()
                    lbl = self._parse_arg_inline_str()
                    arrow_end = "→" if val == "xrightarrow" else "←"
                    if self.display and lbl:
                        bar = ("─" * (len(lbl) + 2)) + arrow_end if val == "xrightarrow" else arrow_end + ("─" * (len(lbl) + 2))
                        stacked = _box_vcat([_box_str(lbl), _box_str(bar)], align="center", gap=0)
                        emit_box(_MathBox(stacked.lines, 1), "op")
                        pending_space = True
                    else:
                        s_op = f"─[{lbl}]{arrow_end}" if lbl else arrow_end
                        prefix = " " if prev_kind == "atom" else ""
                        emit_text(prefix + s_op, "op", allow_pending_space=True)
                        pending_space = True
                    continue

                if val in ("text", "textrm", "mathrm", "textbf", "textit", "emph", "mathsf", "mathtt", "mbox", "hbox"):
                    txt = self._consume_text_arg()
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(_box_str(txt), sub_str, sup_str), "atom")
                    continue

                if val == "operatorname":
                    nxt = self._peek(skip_ws=True)
                    if nxt == ("char", "*"):
                        self._skip_ws()
                        self.pos += 1
                    txt = self._consume_text_arg()
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(_box_str(txt), sub_str, sup_str), "atom")
                    nxt_after = self._peek(skip_ws=True)
                    if nxt_after and nxt_after not in (("char", "("), ("lbrack", "["), ("lbrace", "{")):
                        pending_space = True
                    continue

                if val in ("mathbb", "mathcal", "mathscr", "mathfrak", "mathbf", "boldsymbol", "bm"):
                    fkind = "bb" if val == "mathbb" else ("cal" if val in ("mathcal", "mathscr") else ("frak" if val == "mathfrak" else "bf"))
                    arg_s = self._parse_arg_inline_str()
                    styled_s = _apply_math_font(arg_s, fkind)
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(_box_str(styled_s), sub_str, sup_str), "atom")
                    continue

                if val in _LATEX_ACCENTS or val == "underline":
                    inner_box = self._parse_arg_box(display=self.display)
                    if inner_box.height == 1:
                        inner_s = inner_box.lines[0].strip()
                        if val in _LATEX_ACCENTS and visible_width(inner_s) == 1:
                            res_box = _box_str(inner_s + _LATEX_ACCENTS[val])
                        elif self.display and val in ("overline", "bar") and visible_width(inner_s) > 1:
                            res_box = _MathBox(["─" * visible_width(inner_s), inner_s], 1)
                        elif self.display and val == "underline" and visible_width(inner_s) > 1:
                            res_box = _MathBox([inner_s, "─" * visible_width(inner_s)], 0)
                        elif val in ("overline", "bar"):
                            res_box = _box_str(f"bar({inner_s})")
                        elif val == "underline":
                            res_box = _box_str(f"_{inner_s}_")
                        else:
                            res_box = _box_str(f"{val}({inner_s})")
                    else:
                        if val in ("overline", "bar"):
                            res_box = _MathBox(["─" * inner_box.width] + inner_box.lines, inner_box.baseline + 1)
                        elif val == "underline":
                            res_box = _MathBox(inner_box.lines + ["─" * inner_box.width], inner_box.baseline)
                        else:
                            res_box = inner_box
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(res_box, sub_str, sup_str), "atom")
                    continue

                if val == "pmod":
                    arg_s = self._parse_arg_inline_str()
                    emit_text(f" (mod {arg_s})", "atom", allow_pending_space=False)
                    continue

                if val in ("bmod", "mod"):
                    prefix = " " if prev_kind == "atom" else ""
                    emit_text(f"{prefix}mod", "op", allow_pending_space=True)
                    pending_space = True
                    continue

                if val in _LATEX_BIGOPS:
                    op_str = _LATEX_BIGOPS[val]
                    # Consume optional \limits / \nolimits
                    nxt = self._peek(skip_ws=True)
                    while nxt in (("cmd", "limits"), ("cmd", "nolimits")):
                        self._skip_ws()
                        self.pos += 1
                        nxt = self._peek(skip_ws=True)
                    sub_str, sup_str = self._parse_scripts()
                    op_box = _box_bigop(op_str, sub_str, sup_str, is_integral=(val in _LATEX_INTEGRAL_OPS), display=self.display)
                    emit_box(op_box, "atom")
                    nxt_after = self._peek(skip_ws=True)
                    if nxt_after and nxt_after not in (("char", "("), ("char", ","), ("char", "."), ("char", ";"), ("rbrack", "]")):
                        pending_space = True
                    continue

                if val in _LATEX_FUNCS:
                    if prev_kind == "atom":
                        pending_space = True
                    sub_str, sup_str = self._parse_scripts()
                    fn_box = self._attach_scripts(_box_str(val), sub_str, sup_str)
                    emit_box(fn_box, "atom")
                    nxt_after = self._peek(skip_ws=True)
                    if nxt_after and nxt_after[0] not in ("rbrace", "rbrack") and nxt_after not in (("char", "("), ("char", ")"), ("char", ","), ("char", "."), ("lbrack", "[")):
                        pending_space = True
                    continue

                if val in _LATEX_SYMBOLS:
                    sym = _LATEX_SYMBOLS[val]
                    if val in _LATEX_BINARY_CMDS:
                        prefix = " " if prev_kind == "atom" else ""
                        emit_text(prefix + sym, "op", allow_pending_space=True)
                        pending_space = True
                    elif val in ("forall", "exists", "nexists"):
                        emit_text(sym, "op")
                        pending_space = True
                    elif val in (",", ";", ":", " ", "thinspace", "enspace", "quad", "qquad", "!"):
                        emit_text(sym, prev_kind, allow_pending_space=False)
                        pending_space = False
                    elif val in ("langle", "lfloor", "lceil", "{"):
                        sub_str, sup_str = self._parse_scripts()
                        emit_box(self._attach_scripts(_box_str(sym), sub_str, sup_str), "start")
                    elif val in ("rangle", "rfloor", "rceil", "}"):
                        sub_str, sup_str = self._parse_scripts()
                        emit_box(self._attach_scripts(_box_str(sym), sub_str, sup_str), "atom", allow_pending_space=False)
                    else:
                        sub_str, sup_str = self._parse_scripts()
                        emit_box(self._attach_scripts(_box_str(sym), sub_str, sup_str), "atom")
                    continue

                # Fallback for unknown commands
                sub_str, sup_str = self._parse_scripts()
                emit_box(self._attach_scripts(_box_str("\\" + val), sub_str, sup_str), "atom")
                continue

            # Regular characters & punctuation
            self.pos += 1
            if kind == "lbrack":
                sub_str, sup_str = self._parse_scripts()
                if sub_str is None and sup_str is None:
                    emit_text("[", "start")
                else:
                    emit_box(self._attach_scripts(_box_str("["), sub_str, sup_str), "atom")
            elif kind == "rbrack":
                sub_str, sup_str = self._parse_scripts()
                emit_box(self._attach_scripts(_box_str("]"), sub_str, sup_str), "atom", allow_pending_space=False)
            elif val in ("+", "-"):
                if prev_kind in ("start", "op"):
                    emit_text(val, "op")
                else:
                    emit_text(" " + val, "op", allow_pending_space=True)
                    pending_space = True
            elif val in ("=", "<", ">"):
                prefix = " " if prev_kind == "atom" else ""
                emit_text(prefix + val, "op", allow_pending_space=True)
                pending_space = True
            elif val in (",", ";"):
                emit_text(val, "start", allow_pending_space=False)
                pending_space = True
            elif val == "(":
                emit_text("(", "start")
            elif val == ")":
                sub_str, sup_str = self._parse_scripts()
                emit_box(self._attach_scripts(_box_str(")"), sub_str, sup_str), "atom", allow_pending_space=False)
            elif val == "*":
                nxt = self._peek(skip_ws=True)
                if prev_kind == "atom" and nxt and nxt[0] not in ("rbrace", "rbrack", "amp", "sup", "sub") and nxt not in (("char", ")"), ("char", ","), ("char", ";"), ("char", ".")):
                    emit_text(" *", "op", allow_pending_space=True)
                    pending_space = True
                else:
                    sub_str, sup_str = self._parse_scripts()
                    emit_box(self._attach_scripts(_box_str("*"), sub_str, sup_str), "atom", allow_pending_space=False)
            elif val == "'":
                emit_text("′", "atom", allow_pending_space=False)
            else:
                sub_str, sup_str = self._parse_scripts()
                emit_box(self._attach_scripts(_box_str(val), sub_str, sup_str), "atom")

        return _box_hcat(boxes)

    def parse(self):
        """Parses the full token stream, stacking top-level \\\\ breaks in display mode."""
        if not self.display:
            return self._parse_expr()
        row_boxes = []
        while self.pos < self.n:
            row = self._parse_expr(stop_tokens=("newline",))
            row_boxes.append(row)
            if self.pos < self.n and self.tokens[self.pos] == ("cmd", "\\"):
                self.pos += 1
                self._consume_optional_bracket_tokens()
            else:
                break
        if len(row_boxes) == 1:
            return row_boxes[0]
        return _box_vcat(row_boxes, align="left", gap=1 if any(r.height > 1 for r in row_boxes) else 0)


def render_latex_inline(expr):
    """Renders an inline LaTeX math expression to a single-line Unicode string."""
    if not expr:
        return ""
    tokens = _tokenize_latex(expr)
    box = _LatexParser(tokens, display=False).parse()
    return " ".join(l.strip() for l in box.lines if l.strip()).strip() or " ".join(box.lines).strip()


def render_latex_display(expr, use_color=True, width=100, base_style="", indent=""):
    """Renders a display LaTeX math expression into 2D Unicode box lines."""
    if not expr or not expr.strip():
        return []
    tokens = _tokenize_latex(expr)
    box = _LatexParser(tokens, display=True).parse()
    lines = [l.rstrip() for l in box.lines]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return []

    bar_style = (base_style or _SGR_DIM) if use_color else ""
    math_style = ((_SGR_DIM + _SGR_GREEN) if (_SGR_DIM in base_style) else _SGR_GREEN) if use_color else ""
    reset = _SGR_RESET if use_color else ""
    out = []
    for line in lines:
        if use_color:
            out.append(f"{indent}  {bar_style}│{reset} {math_style}{line}{reset}")
        else:
            out.append(f"{indent}  │ {line}")
    return out


def _count_preceding_backslashes(text, idx):
    cnt = 0
    k = idx - 1
    while k >= 0 and text[k] == "\\":
        cnt += 1
        k -= 1
    return cnt


def _match_math_span(text, start):
    """Matches inline/display LaTeX math delimiters at start: \\(...\\), \\[...\\], $$...$$, $...$."""
    n = len(text)
    if start >= n:
        return None

    if text.startswith("\\(", start):
        j = start + 2
        while j < n - 1:
            if text[j:j + 2] == "\\)" and _count_preceding_backslashes(text, j) % 2 == 0:
                expr = text[start + 2:j]
                if expr.strip():
                    return (expr, j + 2, False)
                return None
            j += 1
        return None

    if text.startswith("\\[", start):
        j = start + 2
        while j < n - 1:
            if text[j:j + 2] == "\\]" and _count_preceding_backslashes(text, j) % 2 == 0:
                expr = text[start + 2:j]
                if expr.strip():
                    return (expr, j + 2, True)
                return None
            j += 1
        return None

    if text.startswith("$$", start):
        j = start + 2
        while j < n - 1:
            if text[j:j + 2] == "$$" and _count_preceding_backslashes(text, j) % 2 == 0:
                expr = text[start + 2:j]
                if expr.strip():
                    return (expr, j + 2, True)
                return None
            j += 1
        return None

    if text[start] == "$":
        if start > 0 and text[start - 1].isalnum():
            return None
        if start + 1 >= n or text[start + 1].isspace() or text[start + 1] == "$":
            return None

        j = start + 1
        close_idx = None
        while j < n:
            ch = text[j]
            if ch == "\n":
                return None
            if ch == "\\":
                j += 2
                continue
            if ch == "$":
                if j + 1 < n and text[j + 1] == "$":
                    return None
                close_idx = j
                break
            j += 1

        if close_idx is None or close_idx <= start + 1 or text[close_idx - 1].isspace():
            return None

        after = text[close_idx + 1] if close_idx + 1 < n else ""
        if after.isdigit():
            return None
        if after.isalpha() or after == "_":
            inner = text[start + 1:close_idx]
            has_math_ops = any(c in inner for c in "\\^_=+<>")
            ordinal_var = (
                len(inner) == 1
                and inner.isalpha()
                and re.match(r"^(?:th|st|nd|rd|s)(?![A-Za-z0-9_])", text[close_idx + 1:]) is not None
            )
            if not (has_math_ops or ordinal_var):
                return None

        return (text[start + 1:close_idx], close_idx + 1, False)

    return None


def _match_code_span(text, start):
    """If text[start:] starts an inline backtick code span, returns (code_content, end_pos)."""
    bt_end = start
    while bt_end < len(text) and text[bt_end] == "`":
        bt_end += 1
    bt_len = bt_end - start
    if bt_len == 0:
        return None
    i = bt_end
    while i < len(text):
        if text[i] == "`":
            run_end = i
            while run_end < len(text) and text[run_end] == "`":
                run_end += 1
            if run_end - i == bt_len:
                code = text[bt_end:i].replace("\n", " ")
                if len(code) >= 2 and code.startswith(" ") and code.endswith(" ") and code.strip(" ") != "":
                    code = code[1:-1]
                return (code, run_end)
            i = run_end
        else:
            i += 1
    return None


def _parse_link_at(text, start):
    """Parses [label](url) or ![alt](url) at start, returning (is_img, label, url, end_pos) or None."""
    is_img = text.startswith("![", start)
    if not is_img and not text.startswith("[", start):
        return None
    label_start = start + (2 if is_img else 1)
    i = label_start
    depth = 1
    while i < len(text):
        ch = text[i]
        if ch == "$" or text.startswith("\\(", i) or text.startswith("\\[", i):
            m_span = _match_math_span(text, i)
            if m_span:
                i = m_span[1]
                continue
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "`":
            span = _match_code_span(text, i)
            if span:
                i = span[1]
                continue
            while i < len(text) and text[i] == "`":
                i += 1
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1

    if depth != 0 or i + 1 >= len(text) or text[i + 1] != "(":
        return None

    label = text[label_start:i]
    j = i + 2
    while j < len(text) and text[j] in " \t":
        j += 1

    url_chars = []
    if j < len(text) and text[j] == "<":
        j += 1
        while j < len(text) and text[j] != ">":
            if text[j] == "\n":
                return None
            if text[j] == "\\" and j + 1 < len(text):
                url_chars.append(text[j + 1])
                j += 2
            else:
                url_chars.append(text[j])
                j += 1
        if j >= len(text) or text[j] != ">":
            return None
        j += 1
    else:
        paren_depth = 0
        while j < len(text):
            ch = text[j]
            if ch == "\\" and j + 1 < len(text):
                url_chars.append(text[j + 1])
                j += 2
                continue
            if ch == "(":
                paren_depth += 1
                url_chars.append(ch)
            elif ch == ")":
                if paren_depth == 0:
                    break
                paren_depth -= 1
                url_chars.append(ch)
            elif ch in " \t\r\n":
                break
            else:
                url_chars.append(ch)
            j += 1

    while j < len(text) and text[j] in " \t\r\n":
        j += 1

    # Skip optional quoted title ("...", '...', or (...))
    if j < len(text) and text[j] in ('"', "'", "("):
        quote = ")" if text[j] == "(" else text[j]
        j += 1
        while j < len(text) and text[j] != quote:
            if text[j] == "\\" and j + 1 < len(text):
                j += 2
            else:
                j += 1
        if j >= len(text) or text[j] != quote:
            return None
        j += 1
        while j < len(text) and text[j] in " \t\r\n":
            j += 1

    if j >= len(text) or text[j] != ")":
        return None

    return (is_img, label, "".join(url_chars), j + 1)


def _find_closing_delim(text, start, delim):
    """Finds closing emphasis/strikethrough delimiter respecting escapes, code spans, and flanking."""
    dlen = len(delim)
    dch = delim[0]
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "$" or text.startswith("\\(", i) or text.startswith("\\[", i):
            m_span = _match_math_span(text, i)
            if m_span:
                i = m_span[1]
                continue
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "`":
            span = _match_code_span(text, i)
            if span:
                i = span[1]
                continue
            while i < len(text) and text[i] == "`":
                i += 1
            continue
        if ch == "[" or text.startswith("![", i):
            link = _parse_link_at(text, i)
            if link:
                i = link[3]
                continue
        if ch == dch:
            run_end = i
            while run_end < len(text) and text[run_end] == dch:
                run_end += 1
            rlen = run_end - i

            candidate = None
            if rlen == dlen:
                candidate = i
            elif dch == "*" and dlen == 2 and rlen == 3:
                candidate = run_end - 2
            elif dch == "*" and dlen == 1 and rlen == 3:
                candidate = run_end - 1

            if candidate is not None and candidate > start:
                prev_ok = not text[candidate - 1].isspace()
                next_idx = candidate + dlen
                next_ok = True
                if dch == "_":
                    next_ok = next_idx >= len(text) or not text[next_idx].isalnum()
                if prev_ok and next_ok:
                    return candidate
            i = run_end
            continue
        i += 1
    return None


def _render_inline(text, use_color=True, active_style=""):
    """Renders inline Markdown (escapes, code, links, images, emphasis, strikethrough)."""
    if not text:
        return ""
    reset_to_active = (_SGR_RESET + active_style) if use_color else ""
    out = []
    i = 0
    n = len(text)

    while i < n:
        ch = text[i]

        # 0. Escaped-delimiter LaTeX math spans \(...\) and \[...\]
        if text.startswith("\\(", i) or text.startswith("\\[", i):
            m_span = _match_math_span(text, i)
            if m_span:
                rendered_math = render_latex_inline(m_span[0])
                if use_color:
                    math_style = (_SGR_DIM + _SGR_GREEN) if (_SGR_DIM in active_style) else _SGR_GREEN
                    out.append(f"{_SGR_RESET}{math_style}{rendered_math}{reset_to_active}")
                else:
                    out.append(rendered_math)
                i = m_span[1]
                continue

        # 1. Backslash escapes
        if ch == "\\" and i + 1 < n and not text[i + 1].isspace():
            out.append(text[i + 1])
            i += 2
            continue

        # 2. Inline code spans
        if ch == "`":
            span = _match_code_span(text, i)
            if span:
                code, end_pos = span
                if use_color:
                    code_style = (_SGR_DIM + _SGR_CYAN) if (_SGR_DIM in active_style) else _SGR_YELLOW
                    out.append(f"{_SGR_RESET}{code_style}{code}{reset_to_active}")
                else:
                    out.append(f"`{code}`")
                i = end_pos
                continue
            bt_end = i
            while bt_end < n and text[bt_end] == "`":
                bt_end += 1
            out.append(text[i:bt_end])
            i = bt_end
            continue

        # 2b. Dollar LaTeX math spans ($...$ and $$...$$)
        if ch == "$":
            m_span = _match_math_span(text, i)
            if m_span:
                rendered_math = render_latex_inline(m_span[0])
                if use_color:
                    math_style = (_SGR_DIM + _SGR_GREEN) if (_SGR_DIM in active_style) else _SGR_GREEN
                    out.append(f"{_SGR_RESET}{math_style}{rendered_math}{reset_to_active}")
                else:
                    out.append(rendered_math)
                i = m_span[1]
                continue

        # 3. HTML comments, <br>, and autolinks
        if ch == "<":
            if text.startswith("<!--", i):
                end_cmt = text.find("-->", i + 4)
                if end_cmt != -1:
                    i = end_cmt + 3
                    continue
            m_br = _BR_RE.match(text, i)
            if m_br:
                out.append("\n")
                i = m_br.end()
                continue
            m_auto = _AUTOLINK_RE.match(text, i)
            if m_auto:
                url = m_auto.group(1)
                if use_color:
                    link_style = (_SGR_DIM + _SGR_CYAN + _SGR_UNDERLINE) if (_SGR_DIM in active_style) else (_SGR_UNDERLINE + _SGR_CYAN)
                    out.append(f"{link_style}{url}{reset_to_active}")
                else:
                    out.append(url)
                i = m_auto.end()
                continue

        # 4. Images and links
        if ch == "[" or text.startswith("![", i):
            link = _parse_link_at(text, i)
            if link:
                is_img, label, url, end_pos = link
                if is_img:
                    if use_color:
                        img_style = (_SGR_DIM + _SGR_MAGENTA) if (_SGR_DIM in active_style) else _SGR_MAGENTA
                        rendered_alt = _render_inline(label, use_color=True, active_style=img_style)
                        tag = f"[Image: {rendered_alt}]" if label.strip() else "[Image]"
                        out.append(f"{img_style}{tag}{reset_to_active}")
                        if url.strip():
                            out.append(f" {_SGR_DIM}({url}){reset_to_active}")
                    else:
                        rendered_alt = _render_inline(label, use_color=False)
                        tag = f"[Image: {rendered_alt}]" if label.strip() else "[Image]"
                        out.append(f"{tag} ({url})" if url.strip() else tag)
                else:
                    if use_color:
                        link_style = (_SGR_DIM + _SGR_CYAN + _SGR_UNDERLINE) if (_SGR_DIM in active_style) else (_SGR_UNDERLINE + _SGR_CYAN)
                        rendered_label = _render_inline(label, use_color=True, active_style=link_style)
                        plain_label = strip_ansi(rendered_label).strip()
                        out.append(f"{link_style}{rendered_label}{reset_to_active}")
                        if url.strip() and plain_label != url.strip():
                            out.append(f" {_SGR_DIM}({url}){reset_to_active}")
                    else:
                        rendered_label = _render_inline(label, use_color=False)
                        if url.strip() and rendered_label.strip() != url.strip():
                            out.append(f"{rendered_label} ({url})")
                        else:
                            out.append(rendered_label)
                i = end_pos
                continue

        # 5. Strikethrough ~~...~~
        if text.startswith("~~", i) and not text.startswith("~~~", i):
            if i + 2 < n and not text[i + 2].isspace():
                close_pos = _find_closing_delim(text, i + 2, "~~")
                if close_pos is not None:
                    inner = text[i + 2:close_pos]
                    if use_color:
                        rendered_inner = _render_inline(inner, use_color=True, active_style=active_style + _SGR_STRIKE)
                        out.append(f"{_SGR_STRIKE}{rendered_inner}{reset_to_active}")
                    else:
                        rendered_inner = _render_inline(inner, use_color=False)
                        out.append(f"~~{rendered_inner}~~")
                    i = close_pos + 2
                    continue

        # 6. Emphasis (* / _)
        if ch in ("*", "_"):
            run_end = i
            while run_end < n and text[run_end] == ch:
                run_end += 1
            rlen = run_end - i

            prev_alnum = i > 0 and text[i - 1].isalnum()
            next_ws = run_end >= n or text[run_end].isspace()

            can_open = (not next_ws) and (ch == "*" or not prev_alnum)
            if can_open and rlen <= 3:
                chosen_dlen = None
                chosen_close = None

                if rlen == 3:
                    c3 = _find_closing_delim(text, i + 3, ch * 3)
                    if c3 is not None:
                        chosen_dlen, chosen_close = 3, c3
                    else:
                        c1 = _find_closing_delim(text, i + 1, ch)
                        c2 = _find_closing_delim(text, i + 2, ch * 2)
                        if c1 is not None and c2 is not None:
                            if _find_closing_delim(text[:c1], i + 3, ch * 2) is not None:
                                chosen_dlen, chosen_close = 1, c1
                            elif _find_closing_delim(text[:c2], i + 3, ch) is not None:
                                chosen_dlen, chosen_close = 2, c2
                            else:
                                chosen_dlen, chosen_close = (1, c1) if c1 >= c2 else (2, c2)
                        elif c1 is not None:
                            chosen_dlen, chosen_close = 1, c1
                        elif c2 is not None:
                            chosen_dlen, chosen_close = 2, c2
                else:
                    c = _find_closing_delim(text, i + rlen, ch * rlen)
                    if c is not None:
                        chosen_dlen, chosen_close = rlen, c

                if chosen_dlen is not None and chosen_close is not None:
                    inner = text[i + chosen_dlen:chosen_close]
                    if chosen_dlen == 3:
                        sgr = _SGR_BOLD + _SGR_ITALIC
                    elif chosen_dlen == 2:
                        sgr = _SGR_BOLD
                    else:
                        sgr = _SGR_ITALIC

                    if use_color:
                        rendered_inner = _render_inline(inner, use_color=True, active_style=active_style + sgr)
                        out.append(f"{sgr}{rendered_inner}{reset_to_active}")
                    else:
                        out.append(_render_inline(inner, use_color=False))
                    i = chosen_close + chosen_dlen
                    continue

            out.append(text[i:run_end])
            i = run_end
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _split_table_row(line):
    """Splits a GFM pipe table row into trimmed cells, respecting escapes and inline code spans."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]

    cells = []
    cur = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "$" or s.startswith("\\(", i) or s.startswith("\\[", i):
            m_span = _match_math_span(s, i)
            if m_span:
                cur.append(s[i:m_span[1]])
                i = m_span[1]
                continue
        if ch == "\\" and i + 1 < n and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            span = _match_code_span(s, i)
            if span:
                cur.append(s[i:span[1]])
                i = span[1]
                continue
        if ch == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _is_table_delimiter(line):
    """Validates a GFM table delimiter row and returns column alignments or None."""
    if "|" not in line:
        return None
    cells = _split_table_row(line)
    if not cells:
        return None
    alignments = []
    for cell in cells:
        if not _TABLE_DELIM_CELL_RE.match(cell):
            return None
        c = cell.strip()
        left = c.startswith(":")
        right = c.endswith(":")
        if left and right:
            alignments.append("center")
        elif right:
            alignments.append("right")
        else:
            alignments.append("left")
    return alignments


def _pad_cell(text, width, align):
    """Pads a single rendered table cell line to width according to alignment."""
    vw = visible_width(text)
    pad = max(0, width - vw)
    if align == "right":
        return (" " * pad) + text
    if align == "center":
        left_pad = pad // 2
        right_pad = pad - left_pad
        return (" " * left_pad) + text + (" " * right_pad)
    return text + (" " * pad)


def _render_table(header_line, delim_line, body_lines, use_color, width, base_style):
    """Renders a GFM pipe table with Unicode box borders and column-width wrapping."""
    header_cells = _split_table_row(header_line)
    alignments = _is_table_delimiter(delim_line) or []
    body_rows = [_split_table_row(r) for r in body_lines]

    num_cols = max([len(header_cells), len(alignments)] + [len(r) for r in body_rows] + [1])
    header_cells = header_cells + [""] * (num_cols - len(header_cells))
    alignments = alignments + ["left"] * (num_cols - len(alignments))
    body_rows = [r + [""] * (num_cols - len(r)) for r in body_rows]

    hdr_style = (_SGR_BOLD + base_style) if use_color else ""
    rendered_hdr = [_render_inline(c, use_color=use_color, active_style=hdr_style) for c in header_cells]
    rendered_body = [
        [_render_inline(c, use_color=use_color, active_style=base_style) for c in row]
        for row in body_rows
    ]

    # Compute natural column widths
    col_w = [1] * num_cols
    for c in range(num_cols):
        hdr_lines = rendered_hdr[c].split("\n")
        col_w[c] = max([col_w[c]] + [visible_width(l) for l in hdr_lines])
        for row in rendered_body:
            for l in row[c].split("\n"):
                col_w[c] = max(col_w[c], visible_width(l))

    # Shrink widest columns iteratively if table exceeds available width
    budget = max(num_cols, width - (3 * num_cols + 1))
    while sum(col_w) > budget and max(col_w) > 1:
        max_w = max(col_w)
        second_w = max([w for w in col_w if w < max_w] or [1])
        widest_indices = [idx for idx, w in enumerate(col_w) if w == max_w]
        excess = sum(col_w) - budget
        step = max(1, min(max_w - second_w, (excess + len(widest_indices) - 1) // len(widest_indices)))
        for idx in widest_indices:
            if sum(col_w) <= budget:
                break
            col_w[idx] = max(1, col_w[idx] - step)

    wrapped_hdr = [
        wrap_ansi_line(rendered_hdr[c], col_w[c], base_style=hdr_style, use_color=use_color, break_long_words=True)
        for c in range(num_cols)
    ]
    wrapped_body = [
        [
            wrap_ansi_line(row[c], col_w[c], base_style=base_style, use_color=use_color, break_long_words=True)
            for c in range(num_cols)
        ]
        for row in rendered_body
    ]

    b_style = (base_style or _SGR_DIM) if use_color else ""
    b_end = _SGR_RESET if use_color else ""
    pipe = f"{b_style}│{b_end}" if use_color else "│"

    top_border = f"{b_style}┌" + "┬".join("─" * (w + 2) for w in col_w) + f"┐{b_end}"
    mid_border = f"{b_style}├" + "┼".join("─" * (w + 2) for w in col_w) + f"┤{b_end}"
    bot_border = f"{b_style}└" + "┴".join("─" * (w + 2) for w in col_w) + f"┘{b_end}"

    out = [top_border]

    def emit_row(wrapped_cells):
        row_h = max(len(cell_lines) for cell_lines in wrapped_cells)
        for line_idx in range(row_h):
            parts = []
            for c in range(num_cols):
                cell_line = wrapped_cells[c][line_idx] if line_idx < len(wrapped_cells[c]) else ""
                parts.append(_pad_cell(cell_line, col_w[c], alignments[c]))
            out.append(f"{pipe} " + f" {pipe} ".join(parts) + f" {pipe}")

    emit_row(wrapped_hdr)
    if wrapped_body:
        out.append(mid_border)
        for row in wrapped_body:
            emit_row(row)
    out.append(bot_border)
    return out


def _starts_block_in_list(lines, idx):
    """Returns True if lines[idx] starts a new block construct that ends list-item continuation."""
    line = lines[idx]
    if not line.strip():
        return True
    if _UL_ITEM_RE.match(line) or _OL_ITEM_RE.match(line):
        return True
    if _ATX_HEADING_RE.match(line) or _HR_RE.match(line) or _BQ_LINE_RE.match(line):
        return True
    m_fence = _FENCE_OPEN_RE.match(line)
    if m_fence and not (m_fence.group(2).startswith("`") and "`" in m_fence.group(3)):
        return True
    if re.match(r"^\s*(?:\$\$|\\\[)", line):
        return True
    if "|" in line and idx + 1 < len(lines) and _is_table_delimiter(lines[idx + 1]) is not None:
        if len(_split_table_row(line)) == len(_is_table_delimiter(lines[idx + 1])):
            return True
    return False


def render_markdown(text, use_color=True, width=None, base_style=""):
    """Renders Markdown text into clean ANSI-styled terminal output."""
    if not text:
        return ""
    width = get_terminal_width() if width is None else max(40, width)
    if not use_color:
        base_style = ""

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines = []
    indent_stops = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        # 1. Blank lines (collapse consecutive blank lines)
        if not line.strip():
            if out_lines and out_lines[-1] != "":
                out_lines.append("")
            i += 1
            continue

        # 2. Fenced code blocks (supports leading indent for list items)
        m_fence = _FENCE_OPEN_RE.match(line)
        if m_fence:
            leading_ws, fence_str, info = m_fence.groups()
            fence_char = fence_str[0]
            fence_len = len(fence_str)
            if not (fence_char == "`" and "`" in info):
                close_re = re.compile(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$")
                code_lines = []
                j = i + 1
                while j < n:
                    if close_re.match(lines[j]):
                        j += 1
                        break
                    code_lines.append(lines[j])
                    j += 1

                # Strip up to fence's leading whitespace from code lines
                ws_len = len(leading_ws)
                if ws_len > 0:
                    dedented = []
                    for cl in code_lines:
                        strip_n = 0
                        while strip_n < ws_len and strip_n < len(cl) and cl[strip_n] in (" ", "\t"):
                            strip_n += 1
                        dedented.append(cl[strip_n:])
                    code_lines = dedented

                vis_indent = leading_ws[:min(len(leading_ws), 8)]
                lang = info.strip()
                if lang.lower() == "math":
                    out_lines.extend(
                        render_latex_display(
                            "\n".join(code_lines),
                            use_color=use_color,
                            width=width,
                            base_style=base_style,
                            indent=vis_indent,
                        )
                    )
                    i = j
                    continue

                max_code_w = max([visible_width(cl) for cl in code_lines] or [0])
                avail_box_w = max(24, width - len(vis_indent))
                rule_w = max(24, min(avail_box_w, max(max_code_w + 2, len(lang) + 6, 36)))

                if use_color:
                    b_style = base_style or _SGR_DIM
                    l_style = (_SGR_BOLD + base_style) if base_style else (_SGR_BOLD + _SGR_CYAN)
                    c_prefix = base_style
                    c_suffix = _SGR_RESET if base_style else ""
                    if lang:
                        hdr_label = f" {lang} "
                        dashes = max(3, rule_w - 2 - len(hdr_label))
                        top_bar = f"{vis_indent}{b_style}╭─{_SGR_RESET}{l_style}{hdr_label}{_SGR_RESET}{b_style}{'─' * dashes}{_SGR_RESET}"
                    else:
                        top_bar = f"{vis_indent}{b_style}╭{'─' * max(4, rule_w - 1)}{_SGR_RESET}"
                    bot_bar = f"{vis_indent}{b_style}╰{'─' * max(4, rule_w - 1)}{_SGR_RESET}"
                    out_lines.append(top_bar)
                    for cl in code_lines:
                        out_lines.append(f"{vis_indent}{b_style}│{_SGR_RESET} {c_prefix}{cl}{c_suffix}")
                    out_lines.append(bot_bar)
                else:
                    if lang:
                        hdr_label = f" {lang} "
                        dashes = max(3, rule_w - 2 - len(hdr_label))
                        top_bar = f"{vis_indent}╭─{hdr_label}{'─' * dashes}"
                    else:
                        top_bar = f"{vis_indent}╭{'─' * max(4, rule_w - 1)}"
                    bot_bar = f"{vis_indent}╰{'─' * max(4, rule_w - 1)}"
                    out_lines.append(top_bar)
                    for cl in code_lines:
                        out_lines.append(f"{vis_indent}│ {cl}")
                    out_lines.append(bot_bar)

                i = j
                continue

        # 2b. Display LaTeX math blocks ($$...$$ and \[...\])
        m_disp_open = re.match(r"^(\s*)(\$\$|\\\[)\s*(.*)$", line)
        if m_disp_open:
            leading_ws, open_delim, first_rest = m_disp_open.groups()
            vis_indent = leading_ws[:min(len(leading_ws), 8)]
            stripped = line.strip()
            m_single = _match_math_span(stripped, 0)
            if m_single and m_single[2] and m_single[1] == len(stripped):
                out_lines.extend(
                    render_latex_display(
                        m_single[0],
                        use_color=use_color,
                        width=width,
                        base_style=base_style,
                        indent=vis_indent,
                    )
                )
                i += 1
                continue
            close_delim = "$$" if open_delim == "$$" else "\\]"
            if close_delim not in first_rest:
                math_lines = [first_rest] if first_rest else []
                j = i + 1
                found_close = False
                while j < n:
                    cur_l = lines[j]
                    cur_s = cur_l.strip()
                    m_bf = _FENCE_OPEN_RE.match(cur_l)
                    if m_bf and not (m_bf.group(2).startswith("`") and "`" in m_bf.group(3)):
                        break
                    if cur_s == close_delim:
                        found_close = True
                        j += 1
                        break
                    if cur_s.startswith(open_delim) and len(cur_s) > len(open_delim):
                        m_other = _match_math_span(cur_s, 0)
                        if m_other and m_other[2] and m_other[1] == len(cur_s):
                            break
                    if cur_s.endswith(close_delim) and _count_preceding_backslashes(cur_s, len(cur_s) - len(close_delim)) % 2 == 0:
                        tail = cur_s[:-len(close_delim)].rstrip()
                        if tail:
                            math_lines.append(tail)
                        found_close = True
                        j += 1
                        break
                    math_lines.append(cur_l)
                    j += 1
                if found_close:
                    out_lines.extend(
                        render_latex_display(
                            "\n".join(math_lines),
                            use_color=use_color,
                            width=width,
                            base_style=base_style,
                            indent=vis_indent,
                        )
                    )
                    i = j
                    continue

        # 3. Headings (ATX and Setext)
        m_atx = _ATX_HEADING_RE.match(line)
        heading_level = None
        heading_text = None
        next_idx = i + 1

        if m_atx:
            heading_level = len(m_atx.group(1))
            raw_h = (m_atx.group(2) or "").strip()
            heading_text = re.sub(r"\s+#+\s*$", "", raw_h)
        elif (
            i + 1 < n
            and _SETEXT_UNDERLINE_RE.match(lines[i + 1])
            and not _HR_RE.match(line)
            and not _BQ_LINE_RE.match(line)
            and not _UL_ITEM_RE.match(line)
            and not _OL_ITEM_RE.match(line)
            and not ("|" in line and _is_table_delimiter(lines[i + 1]) is not None)
        ):
            m_setext = _SETEXT_UNDERLINE_RE.match(lines[i + 1])
            heading_level = 1 if m_setext.group(1).startswith("=") else 2
            heading_text = line.strip()
            next_idx = i + 2

        if heading_level is not None:
            indent_stops.clear()
            if out_lines and out_lines[-1] != "":
                out_lines.append("")

            if use_color:
                if base_style:
                    h_style = _SGR_BOLD + base_style
                    bar_style = base_style
                elif heading_level == 1:
                    h_style = _SGR_BOLD + _SGR_MAGENTA
                    bar_style = _SGR_DIM + _SGR_MAGENTA
                elif heading_level == 2:
                    h_style = _SGR_BOLD + _SGR_CYAN
                    bar_style = _SGR_DIM + _SGR_CYAN
                elif heading_level == 3:
                    h_style = _SGR_BOLD + _SGR_BLUE
                    bar_style = ""
                elif heading_level == 4:
                    h_style = _SGR_BOLD + _SGR_UNDERLINE
                    bar_style = ""
                elif heading_level == 5:
                    h_style = _SGR_BOLD
                    bar_style = ""
                else:
                    h_style = _SGR_BOLD + _SGR_DIM
                    bar_style = ""
            else:
                h_style = ""
                bar_style = ""

            rendered_h = _render_inline(heading_text, use_color=use_color, active_style=h_style)
            wrapped_h = wrap_ansi_line(rendered_h, width, base_style=h_style, use_color=use_color)
            out_lines.extend(wrapped_h)
            if heading_level in (1, 2):
                bar_char = "═" if heading_level == 1 else "─"
                bar_len = min(width, max([visible_width(l) for l in wrapped_h] + [12]))
                if use_color:
                    out_lines.append(f"{bar_style}{bar_char * bar_len}{_SGR_RESET}")
                else:
                    out_lines.append(bar_char * bar_len)

            i = next_idx
            continue

        # 4. Horizontal Rules
        if _HR_RE.match(line):
            indent_stops.clear()
            rule = "─" * min(width, 80)
            if use_color:
                r_style = base_style or _SGR_DIM
                out_lines.append(f"{r_style}{rule}{_SGR_RESET}")
            else:
                out_lines.append(rule)
            i += 1
            continue

        # 5. GFM Pipe Tables
        if "|" in line and i + 1 < n:
            alignments = _is_table_delimiter(lines[i + 1])
            if alignments is not None and len(_split_table_row(line)) == len(alignments):
                indent_stops.clear()
                body_lines = []
                j = i + 2
                while j < n:
                    bline = lines[j]
                    if not bline.strip() or "|" not in bline:
                        break
                    if _ATX_HEADING_RE.match(bline) or _HR_RE.match(bline) or _BQ_LINE_RE.match(bline):
                        break
                    m_bf = _FENCE_OPEN_RE.match(bline)
                    if m_bf and not (m_bf.group(2).startswith("`") and "`" in m_bf.group(3)):
                        break
                    body_lines.append(bline)
                    j += 1
                out_lines.extend(_render_table(line, lines[i + 1], body_lines, use_color, width, base_style))
                i = j
                continue

        # 6. Blockquotes and GitHub Alerts
        m_bq = _BQ_LINE_RE.match(line)
        if m_bq:
            indent_stops.clear()
            bq_lines = []
            j = i
            while j < n:
                mb = _BQ_LINE_RE.match(lines[j])
                if not mb:
                    break
                inner_l = mb.group(1)
                if inner_l.startswith(" "):
                    inner_l = inner_l[1:]
                bq_lines.append(inner_l)
                j += 1

            m_alert = _ALERT_HEADER_RE.match(bq_lines[0]) if bq_lines else None
            if m_alert:
                alert_key = m_alert.group(1).upper()
                icon, title, alert_sgr = _ALERT_STYLES[alert_key]
                body_text = "\n".join(bq_lines[1:])
                if use_color:
                    bar_sgr = base_style or alert_sgr
                    bar_pfx = f"{bar_sgr}│{_SGR_RESET} "
                    out_lines.append(f"{bar_pfx}{_SGR_BOLD}{bar_sgr}{icon} {title}{_SGR_RESET}")
                else:
                    bar_pfx = "│ "
                    out_lines.append(f"{bar_pfx}{icon} {title}")
                rendered_body = render_markdown(body_text, use_color=use_color, width=max(20, width - 2), base_style=base_style)
                if rendered_body:
                    for rl in rendered_body.split("\n"):
                        out_lines.append(f"{bar_pfx}{rl}" if rl else bar_pfx.rstrip())
            else:
                if use_color:
                    bar_sgr = base_style or (_SGR_DIM + _SGR_CYAN)
                    bar_pfx = f"{bar_sgr}│{_SGR_RESET} "
                else:
                    bar_pfx = "│ "
                rendered_body = render_markdown("\n".join(bq_lines), use_color=use_color, width=max(20, width - 2), base_style=base_style)
                if rendered_body:
                    for rl in rendered_body.split("\n"):
                        out_lines.append(f"{bar_pfx}{rl}" if rl else bar_pfx.rstrip())
                else:
                    out_lines.append(bar_pfx.rstrip())

            i = j
            continue

        # 7. Lists (Unordered, Task, Ordered)
        m_ul = _UL_ITEM_RE.match(line)
        m_ol = None if m_ul else _OL_ITEM_RE.match(line)
        if m_ul or m_ol:
            if m_ul:
                raw_ws, _, item_body = m_ul.groups()
                is_ordered = False
                ord_marker = ""
            else:
                raw_ws, ord_marker, item_body = m_ol.groups()
                is_ordered = True

            raw_indent = len(raw_ws.expandtabs(4))
            if not indent_stops:
                indent_stops = [raw_indent]
            else:
                while len(indent_stops) > 1 and indent_stops[-1] > raw_indent:
                    indent_stops.pop()
                if raw_indent > indent_stops[-1]:
                    indent_stops.append(raw_indent)
            level = len(indent_stops) - 1
            vis_indent = "  " * (level + 1)

            m_task = None if is_ordered else _TASK_BODY_RE.match(item_body)
            if m_task:
                checked = m_task.group(1).lower() == "x"
                item_body = m_task.group(2)
                box_ch = "☑" if checked else "☐"
                if use_color:
                    box_style = base_style if base_style else (_SGR_GREEN if checked else _SGR_DIM)
                    marker = f"{box_style}{box_ch}{_SGR_RESET}"
                else:
                    marker = box_ch
            elif is_ordered:
                if use_color:
                    m_style = base_style or _SGR_CYAN
                    marker = f"{m_style}{ord_marker}{_SGR_RESET}"
                else:
                    marker = ord_marker
            else:
                bullet = ("•", "◦", "▪")[level % 3]
                if use_color:
                    m_style = base_style or _SGR_CYAN
                    marker = f"{m_style}{bullet}{_SGR_RESET}"
                else:
                    marker = bullet

            first_prefix = f"{vis_indent}{marker} "
            cont_prefix = " " * visible_width(first_prefix)

            # Collect continuation lines belonging to the same list item
            item_parts = [item_body.strip()]
            j = i + 1
            while j < n:
                if _starts_block_in_list(lines, j):
                    break
                item_parts.append(lines[j].strip())
                j += 1

            combined_item = " ".join(p for p in item_parts if p)
            rendered_item = _render_inline(combined_item, use_color=use_color, active_style=base_style)
            out_lines.extend(
                wrap_ansi_line(
                    rendered_item,
                    width,
                    first_prefix=first_prefix,
                    cont_prefix=cont_prefix,
                    base_style=base_style,
                    use_color=use_color,
                )
            )
            i = j
            continue

        # 8. Paragraph lines (preserve single newlines between stacked lines, wrap each line to width)
        indent_stops.clear()
        rendered_line = _render_inline(line, use_color=use_color, active_style=base_style)
        out_lines.extend(
            wrap_ansi_line(
                rendered_line,
                width,
                base_style=base_style,
                use_color=use_color,
            )
        )
        i += 1

    while out_lines and out_lines[0] == "":
        out_lines.pop(0)
    while out_lines and out_lines[-1] == "":
        out_lines.pop()

    return "\n".join(out_lines)


def render_transcript(file_path, use_color=True, show_thoughts=True, show_tools=True, render_md=True):
    c_reset = CLR_RESET if use_color else ""
    c_bold = CLR_BOLD if use_color else ""
    c_dim = CLR_DIM if use_color else ""
    c_red = CLR_RED if use_color else ""
    c_green = CLR_GREEN if use_color else ""
    c_yellow = CLR_YELLOW if use_color else ""
    c_blue = CLR_BLUE if use_color else ""
    c_magenta = CLR_MAGENTA if use_color else ""
    c_cyan = CLR_CYAN if use_color else ""
    term_width = get_terminal_width()

    debug_log(f"Starting rendering for transcript file: {file_path}")
    print(f"{c_bold}{c_cyan}[*] Streaming transcript: {file_path}{c_reset}\n")

    step_count = 0
    pending_tool_calls = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line_num, line in enumerate(f, 1):
            if not line.strip():
                continue
            step_count += 1
            try:
                step = json.loads(line)
            except json.JSONDecodeError as e:
                debug_log(f"JSON decode failed on transcript line {line_num}: {e}")
                print(f"{c_red}[!] JSON decode error at line {line_num}: {e}{c_reset}")
                continue

            source = step.get("source")
            step_type = step.get("type")
            time = step.get("created_at", "N/A")
            content = step.get("content", "").strip()
            thinking = step.get("thinking", "").strip()
            tool_calls = step.get("tool_calls", [])

            if source == "USER_EXPLICIT" and step_type == "USER_INPUT":
                pending_tool_calls.clear()
                req = content
                if "<USER_REQUEST>" in content:
                    req = content.split("<USER_REQUEST>")[-1].split("</USER_REQUEST>")[0].strip()
                rendered_req = render_markdown(req, use_color=use_color, width=term_width) if render_md else req
                print(f"{c_bold}{c_blue}================================================================================{c_reset}")
                print(f"{c_bold}{c_blue}👤 USER INPUT | Timestamp: {time}{c_reset}")
                print(f"{c_bold}{c_blue}================================================================================{c_reset}")
                print(f"{rendered_req}\n")

            elif source == "MODEL":
                if step_type == "PLANNER_RESPONSE":
                    if show_thoughts and thinking:
                        print(f"{c_dim}{c_yellow}--------------------------------------------------------------------------------{c_reset}")
                        print(f"{c_dim}{c_yellow}🤖 ASSISTANT INTERNAL THOUGHTS{c_reset}")
                        print(f"{c_dim}{c_yellow}--------------------------------------------------------------------------------{c_reset}")
                        if render_md:
                            thought_base = (c_dim + c_yellow) if use_color else ""
                            rendered_thinking = render_markdown(thinking, use_color=use_color, width=term_width, base_style=thought_base)
                            print(f"{rendered_thinking}\n")
                        else:
                            print(f"{c_dim}{c_yellow}{thinking}{c_reset}\n")

                    if content:
                        rendered_content = render_markdown(content, use_color=use_color, width=term_width) if render_md else content
                        print(f"{c_bold}{c_green}--------------------------------------------------------------------------------{c_reset}")
                        print(f"{c_bold}{c_green}🤖 ASSISTANT RESPONSE | Timestamp: {time}{c_reset}")
                        print(f"{c_bold}{c_green}--------------------------------------------------------------------------------{c_reset}")
                        print(f"{rendered_content}\n")

                    if tool_calls:
                        for tc in tool_calls:
                            tc_name = tc.get("name") or "tool"
                            pending_tool_calls.append(tc_name)
                        if show_tools:
                            print(f"{c_bold}{c_magenta}🛠️ TOOL CALLS REQUESTED:{c_reset}")
                            for tc in tool_calls:
                                tc_name = tc.get("name")
                                tc_args = json.dumps(tc.get("args"), indent=2)
                                print(f"  {c_bold}Tool: {tc_name}{c_reset}")
                                print(f"  Arguments:\n{c_dim}{tc_args}{c_reset}\n")

                elif step_type == "GENERIC" or step_type in [
                    "RUN_COMMAND", "VIEW_FILE", "LIST_DIRECTORY", "GREP_SEARCH",
                    "COMMAND_OUTPUT", "CODE_ACTION", "READ_URL_CONTENT",
                    "SEARCH_WEB", "ASK_QUESTION"
                ]:
                    tool_label = pending_tool_calls.pop(0) if pending_tool_calls else step_type
                    if show_tools:
                        if step_type != "GENERIC" and step_type.lower() != tool_label.lower():
                            display_label = f"{tool_label} ({step_type})"
                        else:
                            display_label = tool_label
                        print(f"{c_bold}{c_cyan}⚙️ TOOL EXECUTION OUTPUT | {display_label} | Timestamp: {time}{c_reset}")
                        print(f"{c_cyan}{content}{c_reset}\n")

            elif source == "SYSTEM" and step_type == "ERROR_MESSAGE":
                err_text = step.get("error") or content
                if err_text:
                    print(f"{c_bold}{c_red}⚠️ SYSTEM ERROR | Timestamp: {time}{c_reset}")
                    print(f"{c_red}{err_text}{c_reset}\n")
    debug_log(f"Successfully rendered {step_count} transcript steps.")

def main():
    global DEBUG_MODE
    args = sys.argv[1:]
    
    if "--help" in args or "-h" in args:
        print_help()
        
    use_color = "--no-color" not in args
    show_thoughts = "--no-thoughts" not in args
    show_tools = "--no-tools" not in args
    render_md = ("--raw" not in args) and ("--no-markdown" not in args)
    show_all = "-a" in args or "--all" in args
    
    # Parse verbosity levels dynamically
    verbosity = 0
    for arg in args:
        if arg == "-v":
            verbosity = max(verbosity, 1)
        elif arg == "-vv":
            verbosity = max(verbosity, 2)
        elif arg == "-vvv":
            verbosity = max(verbosity, 3)
        elif arg == "-vvvv":
            verbosity = max(verbosity, 4)
        elif arg == "--verbose":
            verbosity = max(verbosity, 1)
        elif arg.startswith("-") and not arg.startswith("--"):
            clean_arg = arg[1:]
            if "v" in clean_arg:
                v_count = clean_arg.count("v")
                verbosity = max(verbosity, v_count)
                
    DEBUG_MODE = "-d" in args or "--debug" in args
    
    num_first = 1
    num_last = 1
    
    if "--first" in args:
        try:
            idx = args.index("--first")
            if idx + 1 < len(args):
                num_first = int(args[idx + 1])
            else:
                print(f"{CLR_RED}[-] Error: --first requires a numeric argument.{CLR_RESET}")
                sys.exit(1)
        except ValueError:
            print(f"{CLR_RED}[-] Error: --first requires a numeric argument.{CLR_RESET}")
            sys.exit(1)
            
    if "--last" in args:
        try:
            idx = args.index("--last")
            if idx + 1 < len(args):
                num_last = int(args[idx + 1])
            else:
                print(f"{CLR_RED}[-] Error: --last requires a numeric argument.{CLR_RESET}")
                sys.exit(1)
        except ValueError:
            print(f"{CLR_RED}[-] Error: --last requires a numeric argument.{CLR_RESET}")
            sys.exit(1)
            
    profile_filter = None
    if "-p" in args or "--profile" in args:
        try:
            p_idx = args.index("-p") if "-p" in args else args.index("--profile")
            if p_idx + 1 < len(args):
                profile_filter = args[p_idx + 1]
            else:
                print(f"{CLR_RED}[-] Error: --profile requires a profile name.{CLR_RESET}")
                sys.exit(1)
        except ValueError:
            pass

    debug_log(f"Starting agy-explore. Arguments: {args}")
    debug_log(f"Options parsed - show_all: {show_all}, profile: {profile_filter}, use_color: {use_color}, show_thoughts: {show_thoughts}, show_tools: {show_tools}, render_md: {render_md}, debug: {DEBUG_MODE}, num_first: {num_first}, num_last: {num_last}, verbosity: {verbosity}")
    
    # Parse grep options and search terms
    search_words = []
    use_turn_matching = "--turn" in args or "--grep-turn" in args
    search_all = "--search-all" in args or "--all-fields" in args
    
    if "--grep" in args:
        idx = args.index("--grep")
        grep_terms = []
        for arg in args[idx+1:]:
            if arg.startswith("-"):
                break
            grep_terms.append(arg)
        for term in grep_terms:
            search_words.extend([w.strip() for w in term.split() if w.strip()])
            
        debug_log(f"Grep search enabled. Words: {search_words}, Turn-matching: {use_turn_matching}")
        list_conversations(
            show_all=show_all,
            num_first=num_first,
            num_last=num_last,
            verbosity=verbosity,
            search_words=search_words,
            use_turn_matching=use_turn_matching,
            search_all=search_all,
            profile_filter=profile_filter
        )
        sys.exit(0)

    # Robustly parse positional arguments while excluding options and their values
    pos_args = []
    skip_next = False
    for i, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if arg in ["--first", "--last", "-p", "--profile"]:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        pos_args.append(arg)

    if not pos_args:
        debug_log("No positional arguments. Cataloging active conversations.")
        list_conversations(
            show_all=show_all,
            num_first=num_first,
            num_last=num_last,
            verbosity=verbosity,
            profile_filter=profile_filter
        )
        sys.exit(0)

    target = pos_args[0]

    # Check if target is a file path
    debug_log(f"Evaluating target argument: '{target}'")
    if os.path.exists(target):
        debug_log(f"Target '{target}' exists as a local file. Rendering transcript.")
        render_transcript(target, use_color, show_thoughts, show_tools, render_md=render_md)
        sys.exit(0)

    # Check if target matches a conversation across profiles
    locations = find_session_locations(target)
    if profile_filter:
        locations = [(p, g) for p, g in locations if p == profile_filter]

    for prof, gdir in locations:
        gdir_str = str(gdir)
        brain_path = os.path.join(gdir_str, "brain", target, ".system_generated", "logs", "transcript_full.jsonl")
        if not os.path.exists(brain_path):
            brain_path = os.path.join(gdir_str, "brain", target, ".system_generated", "logs", "transcript.jsonl")
        debug_log(f"Checking profile '{prof}' brain transcript path: '{brain_path}'")
        if os.path.exists(brain_path):
            debug_log(f"Target matches brain path in profile '{prof}'. Rendering transcript: {brain_path}")
            render_transcript(brain_path, use_color, show_thoughts, show_tools, render_md=render_md)
            sys.exit(0)

        # Check binary state files
        pb_path = os.path.join(gdir_str, "conversations", f"{target}.pb")
        db_path = os.path.join(gdir_str, "conversations", f"{target}.db")
        debug_log(f"Checking profile '{prof}' conversations path: '{pb_path}' or '{db_path}'")
        if os.path.exists(pb_path) or os.path.exists(db_path):
            found_path = pb_path if os.path.exists(pb_path) else db_path
            debug_log(f"Target matches state file '{found_path}' in profile '{prof}'. Redirecting.")
            print(f"{CLR_YELLOW}[!] Found binary state file at {found_path} (Profile: {prof}).{CLR_RESET}")
            print(f"[*] Redirecting automatically to the JSONL log file under brain directory...")
            redirect_path = os.path.join(gdir_str, "brain", target, ".system_generated", "logs", "transcript_full.jsonl")
            if not os.path.exists(redirect_path):
                redirect_path = os.path.join(gdir_str, "brain", target, ".system_generated", "logs", "transcript.jsonl")
            debug_log(f"Redirecting to: {redirect_path}")
            if os.path.exists(redirect_path):
                render_transcript(redirect_path, use_color, show_thoughts, show_tools, render_md=render_md)
                sys.exit(0)
            else:
                debug_log(f"Redirect transcript file path does not exist: {redirect_path}")
                print(f"{CLR_RED}[-] Error: Log file {redirect_path} does not exist.{CLR_RESET}")
                sys.exit(1)

    print(f"{CLR_RED}[-] Error: Could not resolve '{target}' to an existing file or conversation ID in any profile.{CLR_RESET}")
    print("Run without arguments to list all active conversations.")
    sys.exit(1)

if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except Exception:
            pass
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)

