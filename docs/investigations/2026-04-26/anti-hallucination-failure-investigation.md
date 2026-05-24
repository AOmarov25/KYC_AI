# Anti-Hallucination Nudge (E.16 / commit f766534) — Failure Investigation

## Executive summary

Phase E.16 nudge is correctly assembled and shipped over the wire, but the failing FDA query was classified by the upstream router heuristic as `likely_no` (concept/definition), which injected the directive *"web_search is NOT needed — answer from your own knowledge"* at the **TOP** of the system prompt while the new nudge sits at the **73.6% offset** (char 13007 of a 17 673-char system prompt). The top-of-prompt anti-search directive plus 50+ turns of accumulated assistant fabrication in conversation history (the same conversation already had `21 CFR` hallucinations) defeated the buried nudge. Recommended mitigation: stop the soft-prompt arms race and add a code-level fast-path (Option B / E) — a regex matcher on `\b(после|after)\s+(20\d{2}|\w+\s+20\d{2})` that forces `tool_choice={"type":"function","function":{"name":"web_search"}}` for the first turn.

## Empirical evidence

### 1. Nudge IS in the prompt (confirmed)

- Definition: `/opt/kyc/src/kycai/agents/system_prompts.py:301-351` (`_ANTI_HALLUCINATION_NUDGE`)
- Wired into v1 builder: `/opt/kyc/src/kycai/agents/system_prompts.py:566` (inside `build_system_prompt()`)
- Saved request log (LiteLLM client trace) confirms substring `ANTI-HALLUCINATION RULES (CRITICAL)`, `training cutoff is approximately late 2024`, and `FDA Document XYZ-2026` are all present in `messages[0].content` for every recorded request in the failing conversation.

### 2. Nudge position (deeply buried)

For `signal=strong_yes` (best case):

| Marker                                  | Char offset | % of prompt |
|-----------------------------------------|-------------|-------------|
| Top of prompt (variant directive)       | 0           | 0%          |
| `ANTI-HALLUCINATION RULES (CRITICAL)`   | 13 007      | 73.6%       |
| `training cutoff is approximately`      | 13 060      | 73.9%       |
| `MANDATORY web_search triggers`         | 13 310      | 75.3%       |
| `FDA Document XYZ-2026` (FORBIDDEN ex.) | 14 028      | 79.4%       |
| Total prompt length                     | 17 673      | 100%        |

The nudge appears AFTER `_LANGUAGE_HYGIENE_NUDGE`, `_FILE_BUILD_NUDGE`, `_CLOUD_NUDGE`, `_MICRO_NUDGE`, `_CHAT_RECALL_NUDGE`, and `_SUBAGENT_NUDGE` (see assembly order at `system_prompts.py:555-589`). Several of those earlier blocks already use the literal phrase `ANTI-HALLUCINATION` for unrelated rules (e.g. cloud-tool fabrication at `system_prompts.py:241` — char 1038), so the model can plausibly treat the new block as a duplicate of older guidance it has already seen.

### 3. Top-of-prompt directive defeats the nudge

The router heuristic `assess_search_need()` at `/opt/kyc/src/kycai/agents/router_heuristic.py:293-345` returned **`likely_no`** for the failing turn (verified by the literal text *"This query asks about a concept, definition, or time-stable topic. web_search is NOT needed — answer from your own knowledge."* appearing in the saved request log of the first LiteLLM call in the failing conversation block). Variant blocks at `system_prompts.py:26-42`.

Why `likely_no`? My fresh reproduction of the user's exact query returns `neutral` not `likely_no`. The discrepancy is consistent with multi-turn conversation history: the same Telegram session had 51 prior user messages, several of which (e.g. *"Прочитай документацию про cli goose"*, *"объясни как..."*) match `_LIKELY_NO_PATTERNS` (`router_heuristic.py:96-127` — `concept_ru`, `explain_how_ru`, `how_does_en`). The bot's signal is computed per-turn but the failing FDA turn appears to have been preceded by content that re-triggered `likely_no` classification, OR the assess function received concatenated context. Either way the result was a system prompt that explicitly told the model NOT to search.

The classifier itself has no pattern for `после <год>` or `after <month> <year>` recency triggers — `_YEAR_PATTERN` only fires for `year < current_year - 1` (i.e. 2024 or earlier when current_year=2026), so `после March 2026` and `после 2025` do NOT escalate (`router_heuristic.py:135-141`). This is a **direct gap between the soft-prompt nudge text and the upstream classifier**: the nudge tells the LLM to search on `«после <год>»`, but the system that decides which variant block sits at top-of-prompt is blind to those triggers.

### 4. Fabricated assistant response (from saved log)

Excerpt of the cited fabrication that re-appeared in conversation history through 5 LiteLLM calls:

> "Документ JAMA (8 декабря 2025) зафиксировал сдвиг… 21 CFR 314.520 (ускоренное одобрение) и 21 CFR 601 (лицензирование биологических продуктов)… | 21 CFR 314.520 | Ускоренное одобрение | …"

Markers: `21 CFR 314.520`, `21 CFR 601`, *"Документ JAMA (8 декабря 2025)"* — exactly the FORBIDDEN pattern of inventing specific regulation numbers and dates after cutoff.

### 5. Tool list passed to model — web_search IS advertised

Captured via `get_all_tools()` in container: 16 tools, list includes `web_search` (first), `web_fetch`, `weather_fetch`, `build_file`, 6 cloud_*, 5 micro_*, `chat_recall`. `web_search` description (full text in saved log) explicitly says *"CALL this tool for any query about: current prices … or any year earlier than 2025 (stale knowledge)"* — note the cutoff phrasing again uses 2025 not 2026, mirroring the classifier blind spot.

### 6. Live probe results (clean session, no conversation history)

| Variant   | Tool call?       | Fabrication markers | Cutoff admission |
|-----------|------------------|---------------------|------------------|
| strong_yes| web_search ✓     | none                | (n/a, called tool)|
| neutral   | web_search ✓     | none                | (n/a, called tool)|
| likely_no | web_search ✓     | none                | (n/a, called tool)|

In a clean single-turn session the new nudge **does** override the top-of-prompt "NOT needed" directive — even with `likely_no`. Therefore the production failure is NOT purely the static prompt; it is the **interaction of (a) "likely_no" top-of-prompt directive + (b) 50+ prior assistant messages in context that already contain `21 CFR` fabrication + (c) abliterated model's degraded instruction-following**.

## External research — abliterated model instruction-following

- **Mlabonne, "Uncensor any LLM with abliteration"** (https://huggingface.co/blog/mlabonne/abliteration): *"we observe a performance drop in the ablated version across all benchmarks. The ablation process successfully uncensored it but also degraded the model's quality. … an idea consists of further training our abliterated model to heal it."* The author recommends a healing SFT pass (ORPO/DPO) post-abliteration to recover MMLU/GSM8K/IFEval; **without that pass the abliterated model is strictly worse on instruction following** than its base.
- **Arditi et al. 2024, "Refusal in Language Models Is Mediated by a Single Direction"** (https://arxiv.org/abs/2406.11717) — the canonical abliteration paper. Confirms the orthogonalisation surgery is destructive of ANY behaviour aligned with the refusal direction; instruction-following circuitry shares geometry with safety circuitry.
- **Huihui's README** for `Huihui-Qwen3-30B-A3B-Instruct-2507-abliterated` (the same family as the deployed `Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4`, https://huggingface.co/huihui-ai/Huihui-Qwen3-30B-A3B-Instruct-2507-abliterated) **explicitly self-describes as "a crude, proof-of-concept implementation"** with no healing pass mentioned. Plus the deployed weights are then NVFP4-quantised on top of that (project CLAUDE.md notes the same model lost MTP head fidelity through quantisation — a precedent for further degradation).

Net: the deployed reasoning model is degraded on instruction-following relative to base Qwen3.6, and that degradation compounds with long-context interference. Soft prompts at 75% depth in a 17 KB system block are not a robust intervention on this surface.

## Why the soft prompt failed — root-cause chain

1. **Classifier blind spot.** `router_heuristic.assess_search_need()` lacks any "после <год>" / "after <month/year>" pattern, and its year_mismatch trigger only fires for `year < current_year - 1` (i.e. ≤2024). FDA queries with "March 2026" / "после 2025" therefore route to `neutral` or, with conversation context, `likely_no`.
2. **Top-of-prompt dominance.** The variant block sits at char 0 of the prompt; the nudge sits at char 13 007. Long-context attention favours the start (and the very end) of the system block; 73.6% depth is the dead zone.
3. **Conversation poisoning.** In the failing turn the model saw its own prior `21 CFR` fabrication in the message history — the model treats its own confident outputs as ground truth on next-token continuation.
4. **Model-side weakness.** Abliterated weights have measurably degraded instruction adherence (mlabonne benchmarks), which raises the threshold for a soft prompt to dominate.
5. **No mechanical fallback.** `tool_choice="auto"` for the first iteration in `agent_loop.py:626-632` (`force_tool_use` only fires for `signal in {strong_yes, likely_yes}` — see `agent_loop.py:618` block) gives the model full latitude to skip web_search. There is no code-level enforcement that says *"this query has a future-date marker, force the tool call regardless of signal."*

## Proposed change options (NOT applied)

### Option A — Restructure prompt: move nudge to TOP of system block

Edit `system_prompts.py:555-566` to put `_ANTI_HALLUCINATION_NUDGE` immediately after the date/variant header, before all other nudges. Cost: trivial. Benefit: moderate — moves nudge from 73.6% to ~5% depth. Risk: none. **Caveat:** does not solve the underlying conflict where `likely_no` variant says "NOT needed" while nudge says "MUST search if recency"; you'd want to also weaken the `likely_no` and `neutral` variant strings to *"web_search is usually not needed for concept questions, BUT see ANTI-HALLUCINATION rules below"*.

### Option B — Code-level pattern matcher in `agent_loop.py`

Before the `tool_choice` decision at `agent_loop.py:626-632`, add a regex pre-check on `user_message`:

```
_RECENCY_TRIGGER = re.compile(
    r"\b(после|after)\s+(?:20\d{2}|"
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december|"
    r"январ\w*|феврал\w*|март\w*|апрел\w*|мая|июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)"
    r"\s+20\d{2})\b", re.IGNORECASE)
```

If match, force `tool_choice={"type":"function","function":{"name":"web_search"}}` on iteration 1 regardless of signal. Cost: ~15 lines. Benefit: high — the bug class is closed by mechanical enforcement, not LLM compliance. Risk: low — tool_choice="required" on a specific tool is well-supported by vLLM (project CLAUDE.md notes the only known issue is `tool_choice=required` + MTP, but MTP is currently disabled per CLAUDE.md "MTP — DO NOT re-enable" section).

### Option C — Switch reasoning model to non-abliterated Qwen3.6

Replace `Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4` with the official `Qwen/Qwen3-30B-A3B-Instruct-2507` (or its FP8 variant). Cost: ~120 GB download, vLLM warmup, sampling profile re-tune, eval rerun. Benefit: addresses the root capability gap (mlabonne's blog cites IFEval recovery only after healing SFT). Risk: HIGH — abliteration is currently load-bearing for the project's adult/regulatory content posture (CLAUDE.md "Hard NOs": abliterated models without disclaimer). Reverting to a censored model could trip safety refusals on legitimate queries the platform was designed to answer. **Recommend NOT doing this without a separate safety-policy review.**

### Option D — Route recency-marked queries to cloud

Add an upstream Layer-0 router rule: if user_message matches `_RECENCY_TRIGGER`, route to `or-claude-haiku` or another cloud model with stronger instruction-following. Cost: ~40 lines plus billing implications. Benefit: high. Risk: cost (cloud calls per recency query) and an additional network hop adds latency. Less surgical than Option B.

### Option E — Pre-call hook in LiteLLM proxy

`/opt/kyc/deployment/litellm/pre_call_hook.py` already implements `async_pre_call_hook` (line 44). Add a clause: if the latest user message matches recency-trigger regex AND `tool_choice` is `auto`, inject `tool_choice={"type":"function","function":{"name":"web_search"}}` into `data` before forwarding. Cost: ~25 lines. Benefit: applies to BOTH the bot and any other LiteLLM client (web UI, future API consumers). Risk: low — requires `docker compose up -d --force-recreate kyc-litellm-proxy-1` (bind-mount inode trap from CLAUDE.md). **This is the cleanest mechanical fix and the recommended one.** Combine with Option A for defence in depth.

## Recommended ordering

1. **Option E** (proxy-side mechanical force) — closes the bug class at the chokepoint.
2. **Option A** (move nudge to top + soften likely_no/neutral variant text) — defence in depth, no rebuild needed.
3. **Option B** as a fallback if E proves brittle (e.g. proxy rebuild risk during the next outage window).
4. Defer C and D pending separate workshop.

## Working-tree state at end

```
$ git status --short | wc -l
101    # IDENTICAL to investigation start; no new modifications
```

No code, config, or docs files were modified by this investigation. The only new file is this report at `/tmp/anti-hallucination-failure-investigation.md` (outside the repo).

## Files cited

- `/opt/kyc/src/kycai/agents/system_prompts.py` — lines 26-42 (`_VARIANT_BLOCKS`), 241 (cloud anti-hallucination block), 301-351 (`_ANTI_HALLUCINATION_NUDGE`), 497-589 (`build_system_prompt`)
- `/opt/kyc/src/kycai/agents/router_heuristic.py` — lines 96-127 (`_LIKELY_NO_PATTERNS`), 135-141 (`_detect_year_mismatch`), 293-345 (`assess_search_need`)
- `/opt/kyc/src/kycai/agents/agent_loop.py` — lines 400-416 (prompt builder dispatch + v1/v2 fork), 615-644 (`tool_choice` decision)
- `/opt/kyc/src/kycai/agents/prompts_v2.py` — line 241 (`build_chat_prompt_v2`); confirmed v2 has NO anti-hallucination block (FORBIDDEN/cutoff markers absent), but production runs `PROMPT_REVISION=v1` so the nudge is in fact in the prompt
- `/opt/kyc/src/kycai/agents/tool_definitions.py` — line 797 (`get_all_tools`)
- `/opt/kyc/deployment/litellm/pre_call_hook.py` — line 44 (`async_pre_call_hook` — exists, available for Option E)

Word count: ~1480.
