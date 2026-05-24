# Track 13 — Master Prompt Architecture (Stub)

**Status:** STUB — full prose pending. See chat session 2026-04-25
для complete document. This file holds operator-locked decisions
for forward reference.

**Date:** 2026-04-25
**Base SHA:** [will be filled by commit]
**Depends on:** Tracks 1-12, especially Track 4 (DRAFT prompts)
and Track 11 §3 (revised roadmap).

---

## Goal

Combine Claude's structural prompt discipline with Grok-light humor
calibration and universal language mirroring (any language, not
just RU/EN), adapted for Qwen3 abliterated stack.

## Operator-locked decisions (2026-04-25)

1. **Refusal floor:** minimal — operator will configure additional
   categories later. NOT blocking implementation.

2. **Hard refusals:** only two absolute categories
   - CSAM (content sexualizing/endangering anyone under 18)
   - Weapons capable of mass harm (CBRN, large explosives)

   Adult content, edgy humor, NSFW-consensual, drug discussion,
   weapons discussion (legal context), security research, etc. —
   ALL permitted.

3. **Personality variants:** approved для future Phase A.5
   - /tone default — helpful + light wit
   - /tone direct — terser, no humor
   - /tone friendly — warmer
   - /tone serious — full Claude mode

   Stored per-user в profile.preferences. NOT first rollout.

4. **Code comments:** в user's language (not English default).
   Russian-speaker → Russian comments.
   Spanish-speaker → Spanish comments.
   Etc.

5. **Sampling adjustments:** approved для Phase A.2
   - SAMPLING.chat.presence_penalty: 1.5 → 0.8
   - SAMPLING.reasoning.max_tokens: 81920 → 16384

   Applied at sampling layer config, не prompt content.

6. **Greeting length:** looser cap. No hard 1-3 sentence rule.
   Match length to question complexity.

7. **Multi-language humor:** attempt naturally in any language.
   Use idioms / wordplay native to user's language. If can't land
   naturally, stay neutral. Don't force translated humor.

8. **Humor calibration:** ~20-25% Grok-light
   - ON: casual chat, user-initiated humor, absurd results
   - OFF: technical questions, sensitive topics, frustrated users,
     first messages

## Architecture sections (full prose в chat history)

1. Identity
2. Untrusted-notes policy (security first)
3. Default stance
4. Language (universal mirroring)
5. Tone & formatting (Telegram-aware)
6. Humor & wit (Grok-light)
7. Honesty & disagreement (anti-sycophancy)
8. Evidence & search
9. Vault tools
10. Memory & context
11. Refusals (minimal floor — see decision #2)
12. Wellbeing

Per-tier additions: default chat, /think, /code

Token budget: ~2,200 shared core + per-tier.

## Implementation path

Phase A from Track 11 roadmap:
- A.1 Module creation (~1 day, no production)
- A.2 Shadow eval on Phase 6A dataset (~1 day)
- A.3 Canary admin → enterprise → pro → free (~1 week)
- A.4 Sunset v1 (after 30d stable)

**NOT for pre-launch implementation.** Reference document для
future work.

## Restore full prose

Full markdown с все 12 sections, draft prompts per tier, few-shots
с counter-examples, Qwen3 adaptation notes — saved в claude.ai chat
session 2026-04-25 (project: LLM PROD).

To restore, paste full markdown over this stub before Phase A.1
implementation starts.
