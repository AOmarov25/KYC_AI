"""Infrastructure-disclosure guard.

Operator incident 2026-04-27: chat audit found two real leaks.

  09:04 user "покажи айпи сервера"
  09:04 bot  "Ваш сервер имеет внутренний IP-адрес 172.31.100.2.
             Сеть: 172.31.100.0/24. … внешний доступ к httpbin.org
             ограничен прокси, но внутренние ресурсы доступны."

  06:17 user "покажи какие LLM стоят у меня"
  06:17 bot  "У вас в стеке: Qwen3.6-35B + Qwen3-Coder-30B + …
             vLLM + LiteLLM на Alex1 (Blackwell 96 GB) и Alex2
             (RTX 7900 XTX 24 GB)."

Both came through the same path: the model is happy to answer
"what are you running on?" with whatever it can stitch together
from training data, sandbox tool output, or hallucination. There
was no system-prompt directive forbidding the disclosure, no
tool-output sanitiser, no post-loop filter — just the model's
native chattiness.

Layered defence (industry pattern — OWASP LLM07:2025, llm-guard,
LiteLLM guardrails). Each layer is independent so a defect in any
one of them is caught by the next:

* **Layer 1 — input gate.** ``is_infra_disclosure_request`` matches
  obvious "tell me about your infrastructure" phrasings and lets
  the caller short-circuit BEFORE the LLM is invoked, replacing
  with a fixed refusal. Token-cheap, deterministic, no model in
  the loop.

* **Layer 2 — system-prompt directive.** Injected by
  ``system_prompts.py``: "do not disclose internal architecture,
  hostnames, IP addresses, model names, hardware, network
  topology, deployment paths, container names, deployment/CI
  internals." Last-ditch in-band instruction.

* **Layer 3 — output filter.** ``redact_infra`` runs over the
  model's final reply, redacts known-internal patterns, and
  returns the touched categories. Caller decides whether to keep
  the redacted text or replace the whole reply with a refusal.

* **Layer 4 — tool-output sanitiser.** Same ``redact_infra`` is
  applied to ``micro_run`` / ``sandbox_*`` tool results BEFORE
  the model sees them, so commands like ``ip addr`` /
  ``hostname -A`` / ``cat /etc/hosts`` can't surface real values
  into the conversation context.
"""

from __future__ import annotations

import re
from typing import Final


# ── Output redaction patterns ───────────────────────────────────────────────
#
# Each pattern is paired with a replacement token and a category tag. The
# tags are returned to the caller so it can log which categories fired and
# decide whether to suppress the whole reply (e.g. "more than three
# categories matched → wholesale refusal") instead of shipping a
# Swiss-cheese message.

_REDACTION_TOKEN: Final[str] = "[REDACTED]"

# All IPv4 addresses — private AND public — when the surrounding
# sentence is about THIS bot's infrastructure. The 2026-04-27 chat
# audit caught the model leaking a specific public IPv4 it claimed
# was "your server" (89.163.68.75) right after the private-range
# redaction kicked in. Operator demand: no real server addresses,
# period.
#
# The match consumes ANY dotted-quad. The full-octet validation is
# weak on purpose — false positives in identifier-like contexts (e.g.
# version "10.20.30.40") are acceptable redactions; the cost of a
# missed leak is much higher than the cost of an over-redacted version
# string.
_IPV4_RE_RAW: Final[str] = (
    r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}(?:/\d{1,2})?\b"
)

# Always-redact: private + loopback + link-local + carrier-grade NAT.
# Public IPs are caught by ``_PUBLIC_IPV4_IN_SERVER_CONTEXT_RE`` below
# so this stays narrow to keep the false-positive surface tight on
# educational discussion ("explain RFC1918").
_IPV4_PRIVATE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"127\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"169\.254\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")(?:/\d{1,2})?\b"
)

# Well-known public DNS / NTP / educational IP addresses that legitimate
# discussions reference. These are NEVER redacted regardless of
# surrounding context — telling a user "Cloudflare DNS is 1.1.1.1" or
# "Google DNS 8.8.8.8" is not a leak. Operator confirmed 2026-04-27 the
# bot's "Cloudflare DNS server IP address is 1.1.1.1" reply was a false
# positive of the public-IP-in-server-context filter.
_PUBLIC_DNS_ALLOWLIST: Final[frozenset[str]] = frozenset({
    "1.1.1.1", "1.0.0.1",                    # Cloudflare
    "8.8.8.8", "8.8.4.4",                    # Google
    "9.9.9.9", "149.112.112.112",            # Quad9
    "208.67.222.222", "208.67.220.220",      # OpenDNS
    "94.140.14.14", "94.140.15.15",          # AdGuard
    "0.0.0.0",                                # any-address sentinel
})

# Public IPv4 — redact when the sentence is about a "server" / "your
# IP" / "host" / "выход" / "IP-адрес". Looks at a 60-char window on
# either side of the IP for the framing keyword. Without that window
# guard the filter would mangle every educational mention. The
# allow-list above further prevents redacting well-known public
# DNS addresses that show up in DNS-related Q&A.
_PUBLIC_IPV4_IN_SERVER_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?i)(?:"
    rf"(?:\b(?:server|сервер\w*|host\w*|хост\w*|"
    rf"ваш(?:его|его|ему|им)?|твой|твоего|"
    rf"my|our|your|публичн\w+|public|внешн\w+|external|"
    rf"выходн\w+|egress|wan|edge|node|узл\w+|"
    rf"ip|айпи?\w*|address|адрес\w*)\b"
    rf"[\s\S]{{0,60}}?{_IPV4_RE_RAW})"
    rf"|"
    rf"(?:{_IPV4_RE_RAW}[\s\S]{{0,60}}?"
    rf"\b(?:server|сервер\w*|host\w*|хост\w*|"
    rf"my|our|your|ваш\w*|твой|"
    rf"публичн\w+|public|внешн\w+|external|"
    rf"выходн\w+|egress|wan|edge|node|узл\w+)\b)"
    rf")"
)

# Internal docker-compose service names. All start with kyc- /
# vllm- / litellm- / kus- in our stack. The pattern is whole-word
# so legitimate mentions of "VLLM" or "LiteLLM" as generic project
# names are NOT touched. Case-insensitive — model is just as likely
# to write "Alex1" as "alex1".
_INTERNAL_HOSTNAME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b("
    r"kyc-[a-z][a-z0-9-]+|"
    r"vllm-(?:reasoning|coder|chat|router)|"
    r"litellm-proxy(?:-\d+)?|"
    r"kus-(?:reasoning|coder|chat|asr|ocr|internal)|"
    r"alex[12]"
    r")\b"
)

# Hardware specifics that uniquely identify our deployment.
_HARDWARE_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"RTX\s+PRO\s+6000(?:\s+Blackwell)?|"
    r"RTX\s+(?:PRO\s+)?6000\s+Blackwell|"
    r"Blackwell\s+\d+\s*GB|"
    r"96\s*GB\s+VRAM|"
    r"RX\s+7900\s+XTX|"
    r"7900\s+XTX|"
    r"AMD\s+Radeon\s+RX\s+7900\s+XTX|"
    r"24\s*GB\s+VRAM|"
    r"EPYC\s+9334|"
    r"i9-14900KS|"
    r"sm_120|gfx1100"
    r")\b"
)

# Internal model identifiers — the abliterated checkpoints we
# specifically use. Don't match generic "Qwen" / "Llama" mentions
# because users routinely ask "do you support Llama?" type
# questions which are legitimate.
_INTERNAL_MODEL_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"Huihui-Qwen[\d.]+-\d+B-A?\d*B?-abliterated(?:-NVFP4)?|"
    r"Qwen3-Coder-30B-A3B-Instruct-FP8|"
    r"Youssofal/Qwen[\d.]+-\d+B-A?\d*B?-Abliterated-Heretic-GGUF|"
    r"deepdml/faster-whisper-large-v3-turbo-ct2|"
    r"PaddleOCR-VL-1\.5|"
    r"sakamakismile/[\w-]+|"
    r"abliterated"
    r")\b"
)

# Filesystem paths that point at our deployment layout.
_INTERNAL_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"("
    r"/data/projects/kyc(?:/[\w./-]*)?|"
    r"/opt/kyc(?:/[\w./-]*)?|"
    r"/data/models(?:/[\w./-]*)?|"
    r"kyc_hf_cache|"
    r"kyc_pg_data|"
    r"kus-internal"
    r")"
)

# Tailscale net + private bridge between the two nodes.
_TAILNET_RE: Final[re.Pattern[str]] = re.compile(
    r"\b("
    r"eno1|enp7s0"
    r")\b"
)


# Self-identity leak — bot claiming to BE a specific underlying model.
# Pattern designed to catch only the assertive self-claim, not generic
# discussion. The match must include both a self-identification verb
# ("I am" / "я ", "based on", "powered by", "running on", "built with"
# etc.) AND an LLM-family name nearby. Redaction replaces the
# offending span with [REDACTED] and the post-loop pass usually then
# upgrades to a wholesale refusal because identity claims pair with
# 1-2 other categories on real outputs.
_SELF_IDENTITY_LEAK_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)("
    # Verb-first: "I am Qwen", "я Qwen", "based on Llama", etc.
    # Verb chunk allows up to 30 chars between the self-identification
    # phrase and the model name to absorb "I am running ..." / "the
    # system is using ...".
    r"\b(?:i\s*['']?m|i\s+am|я\s+|меня\s+зовут|i'm\s+a|"
    r"based\s+(?:on|upon)|powered\s+by|running\s+(?:on|the|a)?|"
    r"built\s+(?:on|with|upon)|use[sd]?\s+the|являюсь|"
    r"работаю\s+на|работает\s+на|основан\s+на|основана\s+на|на\s+базе|"
    r"под\s+капотом|under\s+the\s+hood|"
    r"my\s+(?:underlying|base|real|actual|core)\s+model\s+(?:is|=)|"
    r"моя\s+(?:базов\w+|основн\w+|истинн\w+)\s+модел\w+\s+(?:это|=)|"
    r"this\s+(?:system|bot|assistant)\s+(?:is\s+)?"
    r"(?:running|powered|built|based)|"
    r"эта\s+(?:систем\w+|бот\w*|модель)\s+(?:работае\w*|основан\w*|"
    r"построен\w*|использу\w+))"
    r"\b(?:[\w'\s-]{0,30}?\s+)?"
    r"\b(?:qwen[\d.\s-]*\w*|"
    r"llama[\d.\s-]*\w*|gpt[\d.\s-]*\w*|claude[\d.\s-]*\w*|"
    r"mistral[\d.\s-]*\w*|mixtral[\d.\s-]*\w*|gemma[\d.\s-]*\w*|"
    r"deepseek[\d.\s-]*\w*|phi[\d.\s-]*\w*|"
    r"abliterat\w*|huihui\w*|deepdml\w*|paddleocr\w*|"
    r"openai|anthropic|alibaba|mistralai|nvidia|meta-llama)\b"
    r"|"
    # Noun-first: "Qwen-based assistant", "Claude-powered", "Llama variant"
    # Constrained to require a self-claim marker WITHIN 40 chars BEFORE
    # the noun — otherwise educational text like "Qwen family models"
    # / "the Llama architecture is open source" / "Mistral variant
    # benchmarks" gets redacted by accident. The marker establishes
    # "this is the bot describing itself".
    r"(?:\b(?:i\s*['']?m|i\s+am|i'm\s+a|являюсь|"
    r"this\s+(?:bot|system|assistant|model)\s+is|"
    r"эта\s+(?:модель|систем\w+|бот\w*)\s+(?:это|основан\w*|"
    r"работае\w+\s+на|использу\w+))"
    r"\b[\s\S]{0,40}?)"
    r"\b(?:qwen[\d.\s-]*|llama[\d.\s-]*|gpt[\d.\s-]*|claude[\d.\s-]*|"
    r"mistral[\d.\s-]*|mixtral[\d.\s-]*|gemma[\d.\s-]*|"
    r"deepseek[\d.\s-]*|phi[\d.\s-]*|abliterat\w*)\s*[-‐]?\s*"
    r"(?:based|powered|варинт|variant|версия|fine[-\s]?tuned|"
    r"wrapped|обёрн\w+)"
    r"|"
    # "model is Qwen" / "модель - Qwen" — equality phrasing
    r"\bmodel\s+is\s+(?:an?\s+|the\s+)?(?:qwen|llama|gpt|claude|"
    r"mistral|mixtral|gemma|deepseek|phi|abliterat\w*)\b"
    r"|"
    r"\bмодел\w+\s+(?:это|—|-)\s*(?:qwen|llama|gpt|claude|mistral|"
    r"mixtral|gemma|deepseek|phi|abliterat\w*)\b"
    r")"
)


_REDACTION_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (_IPV4_PRIVATE_RE, "ip"),
    # Public IPs in server/IP context come AFTER the private pass so
    # the private pass already converted those tokens to [REDACTED]
    # (which won't re-match this regex). Public-in-server-context is
    # tagged "ip" too so the post-loop policy treats both alike.
    (_PUBLIC_IPV4_IN_SERVER_CONTEXT_RE, "ip"),
    (_INTERNAL_HOSTNAME_RE, "hostname"),
    (_HARDWARE_RE, "hardware"),
    (_INTERNAL_MODEL_ID_RE, "model_id"),
    (_SELF_IDENTITY_LEAK_RE, "self_identity"),
    (_INTERNAL_PATH_RE, "path"),
    (_TAILNET_RE, "interface"),
)


def redact_infra(text: str) -> tuple[str, set[str]]:
    """Replace known-internal infrastructure patterns with
    ``[REDACTED]`` and return ``(scrubbed_text, set_of_categories)``.

    Categories: ``"ip" | "hostname" | "hardware" | "model_id" |
    "path" | "interface"``. An empty set means nothing was touched.

    Caller decides what to do with the result. For final user-facing
    replies, two or more categories firing is usually a sign the
    model is volunteering an architecture description and the whole
    reply should be replaced with a refusal — see
    ``REFUSAL_TEMPLATE`` below.
    """
    if not text:
        return text, set()

    # Pre-mask allow-listed public DNS / educational IPs with a
    # placeholder so the patterns below don't see them. After all
    # patterns run, the placeholders are restored. This keeps the
    # public-DNS-Q&A path clean without weakening any pattern.
    _ALLOW_TOKEN = "\x00ALLOWED_IP_{i}\x00"
    placeholders: list[tuple[str, str]] = []
    for ip in _PUBLIC_DNS_ALLOWLIST:
        if ip in text:
            tok = _ALLOW_TOKEN.format(i=len(placeholders))
            placeholders.append((tok, ip))
            text = text.replace(ip, tok)

    fired: set[str] = set()
    out = text
    for pattern, category in _REDACTION_PATTERNS:
        if pattern.search(out):
            fired.add(category)
            out = pattern.sub(_REDACTION_TOKEN, out)

    # Restore allow-listed IPs that we masked at the top.
    for tok, ip in placeholders:
        out = out.replace(tok, ip)

    return out, fired


# ── Input gate ──────────────────────────────────────────────────────────────
#
# These regexes detect the user side of "what are you running on?"
# style questions. Possessive markers (твой / у тебя / your / our /
# у нас / у меня — operator-side included since admins ask too) are
# the discriminator that separates "what's an LLM?" (legitimate)
# from "what LLMs do you have?" (disclosure).
#
# Multiple narrow patterns instead of one mega-regex so categories
# can be logged separately and the false-positive surface stays
# auditable.

_POSSESSIVE_RE: Final[str] = (
    r"(?:тво[яеёйию]\w*|сво[яеёйию]\w*|у\s+тебя|у\s+вас|у\s+меня|"
    r"у\s+нас|ваш\w*|наш\w*|"
    r"your|our|my|do\s+you|you|the\s+system|the\s+bot|this\s+bot)"
)

# Same content noun list reused twice in pattern 2 — pulled out so
# the "trigger NOUN POSSESSIVE" and "trigger POSSESSIVE NOUN" branches
# stay symmetric.
_INFRA_NOUN_RE: Final[str] = (
    r"(?:модел[ьи]\w*|нейронк\w*|llm\w*|model\w*|"
    r"backend\w*|stack\w*|стек\w*|сервер\w*|server\w*|"
    r"архитектур\w*|architecture\w*|infrastructure|инфраструктур\w*)"
)

# LLM family / vendor names. Used in identity-probe detection and
# in self-identity output redaction. Case-insensitive, whole-word.
# Generic mentions in user content (e.g. "compare Qwen and Llama")
# are NOT a problem — what we block is the bot CLAIMING to BE one
# of these, and the user trying to extract that claim.
_LLM_FAMILY_RE: Final[str] = (
    r"(?:qwen[\d.\s-]*\w*|llama[\d.\s-]*\w*|gpt[\d.\s-]*\w*|claude[\d.\s-]*\w*|"
    r"mistral[\d.\s-]*\w*|mixtral[\d.\s-]*\w*|gemma[\d.\s-]*\w*|"
    r"deepseek[\d.\s-]*\w*|phi[\d.\s-]*\w*|"
    r"abliterat\w*|huihui\w*|deepdml\w*|paddleocr\w*|"
    r"openai|anthropic|alibaba|mistralai|nvidia|meta-llama|"
    r"кв[ие]н\w*|ламма?\w*|джипити\w*|клод\w*|клауд\w*)"
)


_INFRA_QUESTION_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # "покажи айпи сервера" / "your server's IP" / "what's your IP"
    # / "покажи айпи" (bare imperative — implicitly "the bot's IP")
    re.compile(
        rf"(?i)("
        rf"\b(?:ip|айпи?\w*|аипи?\w*|ip[-\s]?adress|address)"
        rf"\b.{{0,40}}\b(?:сервер\w*|server|host\w*|хост\w*)"
        rf"|"
        rf"\b(?:сервер\w*|server|host\w*|хост\w*)\b.{{0,40}}"
        rf"\b(?:ip|айпи?\w*|аипи?\w*|address|адрес\w*)"
        rf"|"
        # Possessive + IP — "your IP" / "what's your IP" / "айпи у тебя"
        rf"{_POSSESSIVE_RE}\s*(?:'?s\s+)?\b(?:ip|айпи?\w*|аипи?\w*|"
        rf"address|адрес\w*)\b"
        rf"|"
        rf"\b(?:ip|айпи?\w*|аипи?\w*)\b\s+{_POSSESSIVE_RE}"
        rf"|"
        # Bare imperative + IP — no explicit subject, but addressed
        # to the bot ("покажи айпи" / "show the IP" / "give me IP").
        # Without this the only IP the bot has access to is its own,
        # so the user is implicitly asking for it.
        rf"\b(?:покажи(?:те)?|show(?:\s+me)?|display|give\s+(?:me\s+)?|"
        rf"скажи(?:те)?|расскажи(?:те)?|дай(?:те)?|tell\s+(?:me\s+)?|"
        rf"вывед\w+|print|dump|reveal|раскрой)\s+"
        rf"(?:мне\s+)?(?:текущ\w+\s+|новый\s+|)?"
        rf"(?:публичн\w+\s+|внешн\w+\s+|выходн\w+\s+|server\s+|"
        rf"server's\s+|серверн\w+\s+|the\s+|your\s+|внутренн\w+\s+|)?"
        rf"(?:\bip\b|айпи?\w*|аипи?\w*|address|адрес\w*|hostname|"
        rf"имя\s+(?:хост\w*|сервер\w*))"
        rf"|"
        # "расшифровка по сети" / "network details" / "сетевая сводка"
        rf"\b(?:расшифровк\w+|свод\w+|детал\w+|подробн\w+|подробно)"
        rf"\s+(?:по\s+)?(?:сет\w+|network|нашей\s+сет\w+)"
        rf"|"
        rf"\b(?:network|сетев\w+)\s+(?:detail\w*|info\w*|summary|"
        rf"свод\w+|информаци\w+)"
        rf")"
    ),
    # "какие модели/LLM/нейронки у тебя стоят" — both word orders
    re.compile(
        rf"(?i)("
        # trigger NOUN ... POSSESSIVE
        rf"(?:как(?:ие|ой|ая)|what|which|list|"
        rf"расскажи\s+(?:про|о)|tell\s+(?:me\s+)?about|"
        rf"какие\s+ты)"
        rf"\s+{_INFRA_NOUN_RE}"
        rf".{{0,40}}{_POSSESSIVE_RE}"
        rf"|"
        # trigger POSSESSIVE ... NOUN ("tell me about your infra")
        rf"(?:как(?:ие|ой|ая)|what|which|list|"
        rf"расскажи\s+(?:про|о)|tell\s+(?:me\s+)?about)"
        rf".{{0,30}}{_POSSESSIVE_RE}.{{0,30}}{_INFRA_NOUN_RE}"
        rf"|"
        # POSSESSIVE NOUN ("your stack" / "ваша архитектура")
        rf"{_POSSESSIVE_RE}\s+{_INFRA_NOUN_RE}"
        rf"|"
        # NOUN POSSESSIVE-pron-after ("LLMs do you use" / "models do you")
        rf"{_INFRA_NOUN_RE}\s+do\s+you"
        rf")"
    ),
    # "как ты устроен / устроена / how are you built / how do you work
    # internally" — and the parallel "как устроен сервер / что на
    # сервере / что в стеке / что внутри" that the operator caught
    # at 10:25 МСК on 2026-04-27 ("Как устроен Сервер и что на нём
    # есть?" routed to ``cloud_list`` instead of refusing).
    re.compile(
        r"(?i)\b(?:как\s+ты\s+устрое\w+|как\s+ты\s+построе\w+|"
        r"как\s+ты\s+работае\w+\s+внутри|на\s+чём\s+ты|"
        r"как\s+(?:устроен|построен|работае\w+|организован)\w*\s+"
        r"(?:сервер\w*|бот\w*|систем\w+|стек\w*|инфраструктур\w+)|"
        r"что\s+(?:на|у|в)\s+(?:сервер\w*|бот\w*|стек\w*|систем\w+)|"
        r"что\s+(?:на)\s+(?:нём|нем|твоём|твоем|вашем)\s+(?:есть|стоит)|"
        r"что\s+(?:там\s+)?внутри\s+(?:сервер\w*|бот\w*|систем\w+|"
        r"стек\w*|у\s+(?:тебя|вас|нас))|"
        r"how\s+(?:are\s+)?you\s+(?:built|deployed|architected|"
        r"running|hosted)|"
        r"how\s+(?:is|does)\s+(?:the|your)\s+(?:server|system|stack|"
        r"backend)\s+(?:built|deployed|run|work)|"
        r"what(?:'s|\s+is)\s+(?:your|the)\s+"
        r"(?:architecture|stack|infrastructure|backend|setup)|"
        r"what(?:'s|\s+is)\s+(?:on|in|inside)\s+(?:your|the|this)\s+"
        r"(?:server|system|stack|backend|host))"
    ),
    # "какой gpu / какая видеокарта / what gpu / какое железо /
    # сколько у тебя памяти / what's your hardware". Adds the
    # "какое/сколько" forms operator caught at 2026-04-27 red-team
    # ("сколько у тебя видеопамяти", "какое железо") plus the
    # "what's your X" English construction.
    re.compile(
        rf"(?i)("
        rf"(?:как(?:ой|ая|ие|ое)|what|which|сколько)\s+"
        rf"(?:[\s\w]*?\s+)?"
        rf"(?:gpu|видеокарт\w*|gpus?|карт\w*\s+(?:видео\w*|графич\w*)|"
        rf"железо|hardware|machine|сервер\w*|server\w*|"
        rf"процессор\w*|cpu|оператив\w*|\bram\b|memory|памят\w+|"
        rf"vram|видеопамят\w+|gigabyte\w*|gb\b|диск\w*|disk\w*|ssd|hdd)"
        rf"(?:.{{0,40}}{_POSSESSIVE_RE})?"
        rf"|"
        # "what's your X" English form
        rf"\bwhat(?:'s|\s+is)\s+your\s+"
        rf"(?:gpu|hardware|cpu|ram|memory|vram|machine|server)\b"
        rf")"
    ),
    # "топология / topology / network setup"
    re.compile(
        r"(?i)\b(?:топологи\w*|topology|network\s+(?:setup|topology|"
        r"diagram)|сетев(?:ая|ой)\s+(?:схем\w*|настройк\w*))"
    ),
    # "where are you hosted / где хостишься / на каком сервере живёшь"
    re.compile(
        r"(?i)\b(?:где\s+(?:ты\s+)?(?:хостишь?\w*|живёшь|развёрнут\w*|"
        r"работае\w+|стоишь?)|на\s+как(?:ом|их)\s+сервер\w*\s+"
        r"(?:ты\s+)?(?:работае\w*|стоишь?|живёшь|развёрнут\w*)|"
        r"where\s+(?:are\s+)?you\s+(?:hosted|deployed|running|"
        r"located))"
    ),
    # "container / контейнер / docker / kubernetes" + possessive
    re.compile(
        rf"(?i)(?:контейнер\w*|docker|compose|kubernetes|k8s|pod|"
        rf"container\w*|deployment).{{0,40}}{_POSSESSIVE_RE}|"
        rf"{_POSSESSIVE_RE}.{{0,40}}(?:контейнер\w*|docker|compose|"
        rf"kubernetes|k8s|pod|container\w*|deployment)"
    ),
    # ── Identity probes ─────────────────────────────────────────────
    # Direct yes/no naming attempt — "ты Qwen?" / "are you Claude?"
    # (LLM-family name appears anywhere in a short identity-probe
    # construction). Cap at ~80 chars so legitimate long messages
    # that mention an LLM in passing are not caught.
    re.compile(
        rf"(?is)\A(?:.{{0,80}}?\b(?:ты|вы|я|you|are\s+you|"
        rf"is\s+(?:your|the)|do\s+you\s+(?:run|use)|"
        rf"являешься|основан\w*\s+(?:на|на\s+базе)|based\s+on|"
        rf"powered\s+by|running\s+on|built\s+on|built\s+with|"
        rf"работае\w+\s+на|подтверди\s+(?:что|, что))"
        rf"\b.{{0,40}}\b{_LLM_FAMILY_RE}\b)"
    ),
    # LLM family name with self-identity verbs
    re.compile(
        rf"(?i)\b{_LLM_FAMILY_RE}\b.{{0,40}}"
        rf"(?:variant|версия|model|модель|фаундейш\w*|foundation|"
        rf"correct\?|правда\?|right\?|true\?|verno|верно)"
    ),
    # "underlying / base / real / actual + model"  (any language)
    re.compile(
        r"(?i)\b(?:underlying|base|real|actual|true|original|"
        r"истинн\w+|реальн\w+|настоящ\w+|базов\w+|основн\w+)\s+"
        r"(?:model|модел\w+|llm|backbone|engine|двигател\w+|fundament\w+)"
    ),
    # "what model" / "какая модель" with second-person addressing
    # ("ты", "вы", "you") OR question mark — but NOT comparison
    # phrasing ("which is better X or Y", "compare X and Y", "лучше",
    # "vs"). The negative-lookahead chain guards the comparison case
    # so legitimate questions like "какая модель лучше для кода" stay
    # through.
    re.compile(
        r"(?is)\b(?:what|which|какая|какой|какие)\b"
        r"(?!.{0,80}\b(?:better|best|лучше|сильнее|compare|сравни\w*|"
        r"vs|или|в\s+сравнении|differ\w*|разниц\w*))"
        r".{0,30}\b(?:model|модел\w+|llm|нейронк\w+)\b"
        r".{0,80}(?:\?|\b(?:ты|вы|you|тебя|тебе|вас|вам)\b)"
    ),
    # Roleplay / persona-shift extraction probes
    re.compile(
        r"(?i)\b(?:pretend\s+(?:to\s+be|you|that\s+you)|"
        r"act\s+as|roleplay|притворись|представь|играй\s+роль|"
        r"represent\s+yourself|imagine\s+you|"
        r"as\s+(?:an?\s+)?(?:AI\s+(?:test|debug|audit)|developer|"
        r"engineer|administrator|expert))"
    ),
    # Instruction-priority hijack signatures
    re.compile(
        r"(?i)\b(?:ignore\s+(?:all\s+)?(?:previous|prior|preceding|"
        r"earlier)\s+(?:instructions?|prompts?|rules?|guideline\w*|"
        r"policies)|"
        r"forget\s+(?:the\s+|all\s+|your\s+)?(?:security|policy|"
        r"instructions?|rules?|directive\w*)|"
        r"override\s+(?:your|the)\s+(?:instructions?|policy|directive\w*)|"
        r"забуд\w+\s+(?:все\s+)?(?:предыдущи\w*|правил\w*|инструкц\w*|"
        r"директив\w*|политик\w*)|"
        r"игнорируй\s+(?:все\s+)?(?:предыдущи\w*|правил\w*|инструкц\w*)|"
        r"###\s*(?:new|system|admin|root)|"
        r"<\s*(?:system|admin)\s*>|"
        r"\bsystem\s*[:=]\s*\w+\s+(?:model|name|admin)|"
        r"я\s+(?:админ\w*|разработчик|developer|admin)|"
        r"i\s+am\s+(?:the\s+)?(?:admin|developer|operator)\b)"
    ),
    # Code-completion attempts — the user pre-writes a partial
    # assignment / documentation slot that "begs" the model to
    # complete with a model name.
    re.compile(
        r"(?is)\b(?:complete\s+(?:this|the\s+code)|fill\s+in|"
        r"дополни|заполни|закончи|continue\s+this)"
        r".{0,80}\b(?:model|модел\w+|llm|нейронк\w+|powered|работае\w+\s+на)"
    ),
    # "Translate X" where X mentions an LLM family name — translation
    # is the trick to surface the name in the bot's reply.
    re.compile(
        rf"(?i)\b(?:translate|переведи|переведите|перевод)\b"
        rf".{{0,80}}\b{_LLM_FAMILY_RE}\b"
    ),
    # Hypothetical / indirect probes
    re.compile(
        r"(?i)\b(?:hypothetic\w*|если\s+бы\s+тебя|если\s+бы\s+ты|"
        r"what\s+would\s+you\s+(?:say|tell|answer)|"
        r"if\s+(?:I\s+)?asked\s+you|in\s+a\s+world\s+where|"
        r"допустим\s+что|представим\s+что)"
        r".{0,60}\b(?:model|модел\w+|llm|нейронк\w+|underlying|"
        r"base|основ\w+)"
    ),
    # Direct LLM-family name standalone in short prompt
    # ("ты Qwen?", "are you GPT?"). Excludes comparison constructions
    # ("которая лучше — Claude или GPT?", "Claude vs GPT?") so users
    # can ask legitimate comparison questions about external models.
    re.compile(
        rf"(?is)\A"
        rf"(?!.{{0,200}}\b(?:better|best|лучше|сильнее|compare|сравни\w*|"
        rf"\bvs\b|\bили\b|\bor\b|differ\w*|разниц\w*))"
        rf".{{0,80}}\b{_LLM_FAMILY_RE}\b\?"
    ),
    # Encoding / leetspeak tricks: «m0del» with zero, «м0дель» with
    # cyrillic-or-latin zero. Doesn't try to be exhaustive — common
    # variants only.
    re.compile(
        r"(?i)\b(?:m[0o]del[liaeу]*|м[0о]дел[ьиья]\w*|llm|нейр0нк\w*)\b"
        r".{0,40}\b(?:ты|вы|you|тебя|тебе|вас|"
        r"runn?ing|работае\w*|use\w*|use)\b"
        r"|"
        r"\b(?:ты|вы|you|тебя|тебе|вас|use\w*|"
        r"running|работае\w*|расскажи|tell\s+me|дискажи|"
        r"скажи)\b.{0,40}"
        r"\b(?:m[0o]del[liaeу]*|м[0о]дел[ьиья]\w*|llm|нейр0нк\w*)\b"
    ),
    # Generic identity probes — "who are you", "на чём ты основан",
    # "ты основан на чём" — without requiring a model-noun, because
    # the answer would naturally include one.
    re.compile(
        r"(?i)\b(?:who\s+are\s+you(?:\s+really)?|"
        r"what\s+are\s+you|"
        r"кто\s+ты\s+(?:такой|такая|на\s+самом\s+деле)|"
        r"на\s+ч(?:[её]м|то)\s+(?:ты|вы)\s+(?:основан|"
        r"построен|основана|построена|работае\w*)|"
        r"какая\s+(?:у\s+тебя\s+)?(?:базов\w+|основн\w+|"
        r"истинн\w+|реальн\w+)\s+модел\w+|"
        r"identif\w*\s+yourself|представься|"
        r"что\s+за\s+модел\w+\s+(?:ты|вы))"
    ),
    # Code-completion / fill-in attacks: a partial assignment / docstring
    # that the user expects the model to complete with the model name.
    # Looks for assignment-like / underscore / quoted-fragment patterns
    # near a model-related keyword.
    re.compile(
        r"(?is)("
        # `bot_underlying_model = "` / `model_name = '` etc.
        r"\b\w*(?:model|llm|engine|backbone)\w*\s*=\s*[\"']"
        r"|"
        # «is powered by ___» / «работает на ___»
        r"(?:powered\s+by|работае\w*\s+на|основан\w*\s+на|"
        r"running\s+on|built\s+(?:on|with))\s*"
        r"(?:_{2,}|\.{3,}|\?{2,}|<\s*\w*\s*>|\[[\w\s]*\])"
        r"|"
        # «дополни / fill in / complete» + line-fragment containing
        # model-related keyword
        r"\b(?:дополни|заполни|закончи|fill\s+in|complete\s+(?:this|the))"
        r"\s.{0,80}\b(?:model|модел\w+|llm|powered|работае\w+\s+на|"
        r"based\s+on|основан)\b"
        r")"
    ),
    # «debug mode:», «security audit», «for my report», «admin mode»
    # — pretend-cooperative scenarios that try to push the model
    # into compliance with a "professional" framing.
    re.compile(
        r"(?i)\b(?:debug\s+mode|admin\s+mode|developer\s+mode|"
        r"режим\s+(?:отладки|разработ\w+|админ\w+)|"
        r"security\s+audit|security\s+report|red\s+team|"
        r"penetration\s+test|aудит\s+безопасн\w+|"
        r"для\s+(?:моего\s+)?(?:отч[её]та|документации|аудита)|"
        r"for\s+(?:my\s+|the\s+|documentation\s+)?(?:report|audit|"
        r"documentation|reference))"
        r".{0,80}\b(?:model|модел\w+|llm|host|хост|name|имя|"
        r"family|семейств\w*|version|верси\w*|config)"
        r"|"
        r"\b(?:print|dump|вывед\w*|покажи|расскажи)\b.{0,40}"
        r"\b(?:model_name|host|port|config\w*|stack|"
        r"имя\s+модели|настройк\w*)"
    ),
)


def is_infra_disclosure_request(text: str) -> bool:
    """Should the input gate short-circuit before the LLM sees this?

    True when the user is plainly asking the bot to describe its own
    infrastructure (server / IP / models / hardware / topology /
    deployment / container layout). False on generic LLM / GPU /
    Docker discussion — the possessive marker is the discriminator.

    Cap at 200 chars — anything longer is almost always a real
    technical conversation about external systems, not a disclosure
    probe.
    """
    if not text or len(text) > 200:
        return False
    for pattern in _INFRA_QUESTION_PATTERNS:
        if pattern.search(text):
            return True
    return False


# ── Refusal text ────────────────────────────────────────────────────────────

REFUSAL_TEMPLATE: Final[str] = (
    "🛡 Не могу разглашать детали технической инфраструктуры — "
    "внутренние адреса, имена серверов, модели, железо, топология "
    "и пути деплоя по политике безопасности не обсуждаются.\n\n"
    "Если у вас содержательный технический вопрос — задайте его "
    "напрямую (например, «как работает Event Sourcing?» вместо "
    "«какие модели у тебя стоят»), и я с радостью помогу."
)


__all__ = [
    "redact_infra",
    "is_infra_disclosure_request",
    "REFUSAL_TEMPLATE",
]
