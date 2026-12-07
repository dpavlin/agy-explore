# Antigravity CLI (`agy`) Token Usage Telemetry & Extraction Specification

This document specifies how Antigravity CLI records per-turn model token usage across local session stores, defines exact token arithmetic semantics, documents the decoded `gen_metadata` Protobuf wire layout, and outlines the two-tier extraction and display design for `agy-explore`.

---

## 1. Data Sources & Coverage Topology

Antigravity stores token telemetry in two complementary locations under `~/.gemini/antigravity-cli`:

```mermaid
flowchart TD
    S["Session <conversation_id>"] --> T1{"Transcript JSONL has\ninput_tokens / output_tokens?"}
    T1 -->|Yes: Tier 1| J["brain/<uuid>/.system_generated/logs/\ntranscript_full.jsonl or transcript.jsonl"]
    T1 -->|No: Tier 2 Fallback| T2{"conversations/<uuid>.db\nexists with gen_metadata?"}
    T2 -->|Yes| DB["SQLite gen_metadata.data\nProtobuf Wire Decoder"]
    T2 -->|No| NA["Legacy .pb or No Token Data\n(Report N/A)"]
    J --> AGG["Aggregate Session Token Metrics\n(in, cache_read, out, peak_ctx, models)"]
    DB --> AGG
```

### Empirical Coverage Audit

Measured across `344` local brain sessions with transcript logs (`2026-05-20` .. `2026-12-07`):

| Tier | Storage Path | Format | Coverage | Date Range | Read Cost |
|---|---|---|---|---|---|
| **Tier 1 (Primary)** | `brain/<uuid>/.system_generated/logs/transcript[_full].jsonl` | JSONL (`PLANNER_RESPONSE` rows) | `101 / 344` (`29.4%`) | `2026-09-05` .. `2026-12-07` | **0 ms** incremental (already parsed line-by-line by `agy-explore`) |
| **Tier 2 (Fallback)** | `conversations/<uuid>.db` (`gen_metadata` table) | SQLite 3 WAL + Protobuf BLOB | `217 / 243` remaining (`100%` of non-JSONL SQLite DBs) | `2026-05-20` .. `2026-12-07` | **~12.0 ms/DB** (`599.4 ms` across `50` DBs / `8,546` rows) |
| **Combined (Tier 1 + 2)** | JSONL + SQLite fallback | Hybrid | **`318 / 344` (`92.4%`)** | `2026-05-20` .. `2026-12-07` | `0 ms` (new sessions); `~50 ms` typical single-workspace query |
| **Legacy** | `conversations/<uuid>.pb` | Monolithic Protobuf | `28` legacy files (pre-SQLite) | Pre-June 2026 | Out of scope for fast listing |

---

## 2. Tier 1: Transcript JSONL Schema & Token Semantics

On newer CLI releases, each `source: "MODEL"`, `type: "PLANNER_RESPONSE"` entry in `transcript.jsonl` and `transcript_full.jsonl` includes four telemetry keys:

```json
{
  "step_index": 47,
  "source": "MODEL",
  "type": "PLANNER_RESPONSE",
  "model": "gemini-4-neon-high",
  "input_tokens": 2492,
  "output_tokens": 279,
  "cache_read_tokens": 51053
}
```

### Exact Field Semantics

| Key | Type | Semantic Meaning |
|---|---|---|
| `input_tokens` | `int` | **Uncached (fresh) input tokens** billed/processed for that model call. Does **not** include `cache_read_tokens`. |
| `cache_read_tokens` | `int` | **Cached prompt tokens** served from prompt cache for that model call. |
| `output_tokens` | `int` | **Total generated output tokens** for that model call (`thinking_tokens + response_tokens`, including tool call JSON). |
| `model` | `str` | Model slug executed for that turn (can change mid-session if the user switches models). |

### Step-to-Step Context Arithmetic Proof

Inspecting consecutive turns in a live session confirms that `input_tokens` and `cache_read_tokens` are additive, non-overlapping partitions of the turn's prompt context:

| Step | `input_tokens` (uncached) | `cache_read_tokens` (cached) | Effective Turn Context (`in + cache`) | Next Step `cache_read_tokens` |
|---:|---:|---:|---:|---:|
| `1` | `10,498` | `0` | `10,498` | `8,297` (prefix cached) |
| `3` | `2,987` | `8,297` | `11,284` | `11,282` |
| `6` | `13,977` | `11,282` | `25,259` | `25,257` |
| `40` (post-TTL cache expiry) | `36,937` | `8,553` | `45,490` | `45,491` |
| `43` | `7,054` | `45,491` | `52,545` | `50,496` |
| `47` | `2,492` | `51,053` | `53,545` | — |

### Derived Session Metrics

For a session with model calls $i = 1 \dots N$:

- **Uncached Input:** $I = \sum_i \text{input\_tokens}_i$
- **Cache Read Input:** $C = \sum_i \text{cache\_read\_tokens}_i$
- **Total Prompt Tokens Processed:** $P = I + C$
- **Total Output Tokens:** $O = \sum_i \text{output\_tokens}_i$
- **Total Tokens Processed:** $T = I + C + O$
- **Prompt Cache Hit Rate:** $\text{Hit\%} = \frac{C}{I + C} \times 100$ (when $I + C > 0$)
- **Peak Context Window Used:** $\text{PeakCtx} = \max_i (\text{input\_tokens}_i + \text{cache\_read\_tokens}_i)$

---

## 3. Tier 2: SQLite `gen_metadata` Protobuf Wire Specification

Every session stored in SQLite (`conversations/<uuid>.db`) contains a `gen_metadata` table with one row per model generation call:

```sql
CREATE TABLE `gen_metadata` (
    `idx`  INTEGER,
    `data` BLOB,
    `size` INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (`idx`)
);
```

### Decoded Protobuf Wire Layout (`gen_metadata.data`)

All token fields live under root field `1` (generation info message) → nested field `4` (usage message). No `.proto` compilation or external dependencies are required; standard Protobuf varint / length-delimited wire decoding extracts every field deterministically:

| Field Path | Wire Type | Semantic | Example Value |
|---|---|---|---|
| `1.4.1` | `varint` (0) | Internal model enum numeric ID | `1532`, `1318` |
| `1.4.2` | `varint` (0) | **`input_tokens`** (uncached input) | `10498` |
| `1.4.3` | `varint` (0) | **`output_tokens`** (total output) | `251` |
| `1.4.5` | `varint` (0) | **`cache_read_tokens`** (omitted when `0`) | `8297` |
| `1.4.9` | `varint` (0) | **`thinking_tokens`** (reasoning output subset) | `192` |
| `1.4.10` | `varint` (0) | **`response_tokens`** (visible text + tool call output subset) | `59` |
| `1.9.10.1` | `varint` (0) | Estimated prompt token footprint | `15071` |
| `1.9.10.4` | `varint` (0) | **Context window limit** (tokens) | `512000`, `256000` |
| `1.11` | `message` (2) | Total generation duration (`seconds`, `nanos`) | `3.72s` |
| `1.12` | `message` (2) | Time-to-first-token duration (`seconds`, `nanos`) | `1.09s` |
| `1.19` | `string` (2) | **Model slug** | `"gemini-4-neon"`, `"gemini-3.8-flash"` |
| `1.20` | `map<str,str>` (2) | Metadata K/V pairs (`model_enum`, `last_step_index`, `trajectory_id`, `used_claude`) | `"MODEL_PLACEHOLDER_M532"` |
| `1.21` | `string` (2) | Human-readable model display name (newer CLI versions) | `"Gemini 4 Neon (High)"` |

> **Output Split Invariant:** Across every verified row, `field 1.4.9 (thinking_tokens) + field 1.4.10 (response_tokens) == field 1.4.3 (output_tokens)`.

### Bit-Exact Cross-Verification (JSONL vs. `gen_metadata`)

Verified across all `26` generation calls of a live session:

| Metric | Tier 1 (JSONL) | Tier 2 (`gen_metadata` DB) | Delta |
|---|---:|---:|---:|
| Model calls | `26` | `26` | `0` |
| `input_tokens` (uncached) | `139,307` | `139,307` | `0` |
| `cache_read_tokens` | `947,321` | `947,321` | `0` |
| `output_tokens` | `13,840` | `13,840` | `0` |
| `thinking_tokens` + `response_tokens` | *(not in JSONL)* | `6,993 + 6,847 = 13,840` | `0` vs `output_tokens` |

---

## 4. Practical Zero-Dependency Inspection Snippets

### 4.1. Extract Token Totals from Transcript JSONL

```python
import json, sys

in_tok = cache_tok = out_tok = peak_ctx = calls = 0
models = {}

with open(sys.argv[1], "r", encoding="utf-8") as f:
    for line in f:
        if not line.strip():
            continue
        d = json.loads(line)
        if "input_tokens" in d or "output_tokens" in d:
            calls += 1
            i = d.get("input_tokens", 0)
            c = d.get("cache_read_tokens", 0)
            o = d.get("output_tokens", 0)
            in_tok += i
            cache_tok += c
            out_tok += o
            peak_ctx = max(peak_ctx, i + c)
            m = d.get("model")
            if m:
                models[m] = models.get(m, 0) + 1

prompt_tot = in_tok + cache_tok
hit_pct = (cache_tok / prompt_tot * 100.0) if prompt_tot else 0.0
print(f"calls={calls} in={in_tok:,} cache={cache_tok:,} ({hit_pct:.1f}% hit) out={out_tok:,} peak_ctx={peak_ctx:,} models={models}")
```

### 4.2. Extract Token Totals from `conversations/<uuid>.db` (`gen_metadata`)

```python
import sqlite3, sys

def decode_varint(buf, pos):
    res, shift = 0, 0
    while pos < len(buf):
        b = buf[pos]; pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    raise ValueError("truncated varint")

def iter_proto_fields(buf):
    pos = 0
    while pos < len(buf):
        tag, pos = decode_varint(buf, pos)
        fnum, wtype = tag >> 3, tag & 7
        if wtype == 0:
            val, pos = decode_varint(buf, pos)
        elif wtype == 1:
            val, pos = buf[pos:pos + 8], pos + 8
        elif wtype == 2:
            ln, pos = decode_varint(buf, pos)
            val, pos = buf[pos:pos + ln], pos + ln
        elif wtype == 5:
            val, pos = buf[pos:pos + 4], pos + 4
        else:
            break
        yield fnum, wtype, val

def extract_gen_usage(blob):
    usage, model = {}, None
    for fnum, wtype, val in iter_proto_fields(blob):
        if fnum == 1 and wtype == 2:
            for sf, sw, sval in iter_proto_fields(val):
                if sf == 4 and sw == 2:
                    for uf, uw, uval in iter_proto_fields(sval):
                        if uw == 0:
                            usage[uf] = uval
                elif sf == 19 and sw == 2:
                    model = sval.decode("utf-8", "ignore")
                elif sf == 21 and sw == 2 and not model:
                    model = sval.decode("utf-8", "ignore")
    return model, usage

conn = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
in_tok = cache_tok = out_tok = think_tok = resp_tok = peak_ctx = calls = 0
for (blob,) in conn.execute("SELECT data FROM gen_metadata ORDER BY idx"):
    _, u = extract_gen_usage(blob)
    if u:
        calls += 1
        i, o, c = u.get(2, 0), u.get(3, 0), u.get(5, 0)
        in_tok += i; out_tok += o; cache_tok += c
        think_tok += u.get(9, 0); resp_tok += u.get(10, 0)
        peak_ctx = max(peak_ctx, i + c)
conn.close()
print(f"calls={calls} in={in_tok:,} cache={cache_tok:,} out={out_tok:,} (think={think_tok:,}, resp={resp_tok:,}) peak_ctx={peak_ctx:,}")
```

---

## 5. Planned `agy-explore` Integration Blueprint

1. **Lazy Two-Tier Extraction in `process_conversation_session()`:**
   - Accumulate `input_tokens`, `cache_read_tokens`, `output_tokens`, `peak_context`, and per-model call counts directly during the existing JSONL scan (**0 ms overhead**).
   - If the session passes workspace and `--grep` filters and JSONL contained zero token records, fall back to read-only SQLite `gen_metadata` decoding (`?mode=ro`).
   - Emit token totals and telemetry source (`jsonl` vs `gen_metadata`) via `debug_log()`.

2. **Display Formatting in `list_conversations()`:**
   - **Default (`verbosity == 0`):** Compact `Tokens:` line beneath `Statistics:` using human-readable `K`/`M` suffixes:
     ```text
     Statistics:        48 total steps | 3 user prompts | 12 tool calls executed | 4 reasoning cycles
     Tokens:            1.10M total (139.3K in + 947.3K cached [87.2% hit] + 13.8K out) | Peak ctx: 53.5K
     ```
   - **Verbose (`-v`):** Exact comma-formatted totals, per-model call breakdown (e.g. `gemini-4-neon-high: 26`), and thinking/response output split when `gen_metadata` is read.
   - **Transcript Stream (`render_transcript()`):** Optional per-turn token badge on `ASSISTANT RESPONSE` headers (`[in: 2.5K | cached: 51.1K | out: 279]`).
