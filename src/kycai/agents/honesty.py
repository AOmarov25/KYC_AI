"""Anti-hallucination guard for media/file/cloud/sandbox claims.

Operator incident 2026-04-27: the abliterated Qwen3.6 reasoning model
routinely tells the user "I see the photo" / "I sent the file" /
"saved to cloud" without any corresponding tool call having actually
happened. The chat-history audit showed a 90-minute compounding
hallucination chain that started with one fabricated "I see a
beautiful waterfall photo" line on a turn where no photo was
attached, and ended with the bot insisting it had sent a fairy tale
file that never existed.

Same precedent already exists for the Obsidian vault — see
``_VAULT_CLAIM_PATTERNS`` + ``_detect_vault_hallucination`` in
agent_loop.py: regex matches a claim, looks up the corresponding
tool in the per-turn success set, and rewrites the reply when the
tool wasn't actually invoked. This module generalises that pattern
to four more categories the operator hit:

* **photo** — "I see the image / a beautiful landscape" backed only by
  the user actually having sent a photo this turn (which the
  ``ocr_handler`` flags by prefixing the user_message with
  "Пользователь прислал изображение" + the OCR fenced block).

* **voice** — "I heard the audio" backed by the same pre-turn marker
  the ``asr_handler`` injects.

* **file_sent** — "Готово, файл X отправлен / sent the file" backed by
  a successful ``build_file`` tool dispatch.

* **cloud_save** — "Сохранил в облако / saved to cloud" backed by
  ``cloud_save_attachment`` / ``cloud_write`` / ``cloud_archive``.

* **cloud_delete** — "Удалил папку X из облака / deleted X from
  cloud" backed by ``cloud_delete``.

* **sandbox_run** — "Запустил скрипт / выполнил код" backed by
  ``micro_run`` / ``sandbox_exec``.

Patterns are intentionally narrow — past-tense / completion-state
claims only. Future-tense ("сейчас отправлю / I will send") is fine,
and questions ("отправить?") are filtered out by the question-mark
guard the caller applies. False-positive rate matters more than
false-negative rate here: rewriting an honest reply into a
"я ничего не делал" message would itself be a regression.
"""

from __future__ import annotations

import re
from typing import Final


# ── Photo claim ─────────────────────────────────────────────────────────────
#
# The OCR handler (telegram/ocr_handler.py) wraps every photo turn
# with a literal Russian preamble starting with "Пользователь прислал
# изображение"; for raw image inputs the user_message also contains
# the fenced ``ocr`` block. If neither marker is in the user prompt,
# the model has no business claiming to see anything.

_PHOTO_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b("
    r"(?:я\s+)?виж[уе]\s+(?:фото|изображени|картинк|снимок|на\s+фото)|"
    r"на\s+(?:вашем\s+)?(?:фото|изображени|картинк|снимке)|"
    r"(?:это|тут|здесь)\s+(?:красив\w+\s+)?(?:фото|изображени|"
    r"пейзаж|водопад|снимок)|"
    r"i\s+(?:can\s+)?see\s+(?:the\s+|your\s+|a\s+)?(?:photo|image|picture|"
    r"landscape)|"
    r"in\s+(?:your\s+|the\s+)?(?:photo|image|picture)"
    r")\b"
)

_PHOTO_INPUT_MARKERS: Final[tuple[str, ...]] = (
    "Пользователь прислал изображение",  # ocr_handler caption-present path
    "```ocr",                            # ocr_handler fenced block
    "data:image/",                       # base64 image url (rare)
)


# ── Voice claim ─────────────────────────────────────────────────────────────
#
# asr_handler doesn't inject a preamble — it ships the transcript verbatim
# as the user message. Detect by checking whether the user message looks
# like a transcript header from the bot's own confirmation send. Loose:
# false positives here are mostly harmless because if the LLM legitimately
# claims "I heard your voice" without a transcript, the user is going to
# notice anyway. Keep narrow.

_VOICE_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b("
    r"(?:я\s+)?(?:слышу|услышал[аи]?|расслышал[аи]?)\s+(?:ваш|твой)?\s*"
    r"голосов\w*|"
    r"i\s+(?:can\s+)?hear(?:d)?\s+(?:your\s+)?(?:voice|audio)"
    r")\b"
)


# ── File-sent claim ─────────────────────────────────────────────────────────
#
# Past-tense "I sent / file delivered". Russian: «отправил/а файл»,
# «файл X отправлен», «отправила повторно», «доставлен», «прислал»;
# English: «sent the file», «delivered», «here is the file».

_FILE_SENT_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b("
    r"отправил[аи]?\s+(?:вам\s+)?(?:файл|документ|повторно)|"
    r"файл\s+[`«\"\']?\w[\w\.\-]*[`»\"\']?\s+(?:отправлен|доставлен|"
    r"пришл[аёе]т)|"
    r"(?:отправлен|доставлен)\s+(?:в|вам)\s+чат|"
    r"sent\s+(?:you\s+)?(?:the\s+)?(?:file|document)|"
    r"(?:file|document)\s+(?:sent|delivered)|"
    r"here\s+(?:is|you\s+go)\s+(?:the\s+)?file"
    r")\b"
)


# ── Cloud-save claim ────────────────────────────────────────────────────────
#
# False-positive incident 2026-04-27: a PyInstaller advice reply was
# rewritten because the regex matched a 2nd-/3rd-person past-tense
# usage somewhere in the body ("когда вы загрузили exe в облако…").
# The pattern is now anchored to first-person / sentence-start /
# passive-with-file-subject so advisory text doesn't trip the guard.
# Honest first-person claims like "Сохранил в ваше облако" still
# match through the sentence-start anchor (see test suite).

_CLOUD_SAVE_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"""(?ix)
    (?:
        # Russian I-claim: explicit «я» or sentence start.
        (?: ^ | (?<=[.!?\n])\s* | \bя\s+ )
        (?: сохранил | загрузил | залил | поместил | положил | перенёс | перенес | отправил | выгрузил | закинул | скинул )[аи]?
        (?: \s+ \S+ ){0,3}                # optional direct object
        \s+ (?: в | на )
        \s+ (?: ваш[еу]?\s+ | ваш\s+ )?
        (?: облак\w+ | хранилищ\w+ | nextcloud )
    |
        # Russian passive with file/document/files subject.
        # Optional «из <source>» phrase after the verb covers
        # transfer wording like «перенесены из /workspace в облако».
        \b (?: файл\w* | документ\w* | все\s+файл\w+ ) \b
        (?: \s+ \S+ ){0,2}
        \s+ (?: уже\s+ | успешно\s+ )?
        (?: сохранён | сохранен | сохранены | загружен\w* | перенесён | перенесен | перенесены | отправлен\w* | выгружен\w* | закинут\w* | скинут\w* )
        (?: \s+ из \s+ \S+ )?
        \s+ в \s+ (?: ваш[еу]м?\s+ )?
        (?: облак\w+ | хранилищ\w+ | nextcloud )
    |
        # Bullet-line / sentence-start passive without explicit
        # «файл» subject: «✅ Все успешно перенесены в облако» /
        # «— скопирован из облака» (latter handled in sandbox guard) /
        # «✅ name.png отправлен в облако» (Phase F.6 regression — the
        # model loves this template after micro_to_cloud was added).
        (?: ^ | (?<=[.!?\n])\s* | [—\-:]\s+ )
        (?: [✅📄📦📁]\s* )?
        (?: \S+ \s+ )?                    # optional filename
        (?: все\s+ | уже\s+ | успешно\s+ )*
        (?: сохранён | сохранен | сохранены | загружен\w* | перенесён | перенесен | перенесены | отправлен\w* | выгружен\w* | закинут\w* | скинут\w* )
        (?: \s+ из \s+ \S+ )?
        \s+ в \s+ (?: ваш[еу]м?\s+ )?
        (?: облак\w+ | хранилищ\w+ | nextcloud )
    |
        # English I-claim.
        \b i \s+
        (?: saved | stored | uploaded | placed | transferred | moved )
        (?: \s+ \S+ ){0,3}                # optional direct object
        \s+ (?: to | in | into )
        \s+ (?: the\s+ | your\s+ )?
        (?: cloud | nextcloud | storage )
    |
        # English passive with file/document subject.
        \b (?: file | files | document | documents ) \b
        (?: \s+ \S+ ){0,2}
        \s+ (?: has\s+been\s+ | have\s+been\s+ | was\s+ | were\s+ | is\s+ | are\s+ )?
        (?: successfully\s+ )?
        (?: saved | stored | uploaded | placed | transferred | moved )
        \s+ (?: to | in | into )
        \s+ (?: the\s+ | your\s+ )?
        (?: cloud | nextcloud | storage )
    )
    """
)

_CLOUD_SUCCESS_TOOLS: Final[frozenset[str]] = frozenset({
    "cloud_save_attachment", "cloud_write", "cloud_archive",
    "micro_to_cloud",  # Phase F.6 cross-surface transfer.
})


# ── Cloud-delete claim ──────────────────────────────────────────────────────
#
# Same structure as the cloud-save guard: anchor on first-person /
# sentence-start so 2nd-person advisory ("если вы удалили…") and
# narrative 3rd-person past don't trigger it. Two flavours:
#
#   1. with explicit cloud word — "Удалил папку X из вашего облака"
#   2. with file/folder/directory object — "Удалил папку archive"
#      (cloud-context implied by the surface the LLM is on).

_CLOUD_DELETE_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"""(?ix)
    (?:
        # Russian I-claim with explicit cloud word.
        (?: ^ | (?<=[.!?\n])\s* | \bя\s+ )
        (?: удалил | стёр | стер | снёс | снес )[аи]?
        (?: \s+ \S+ ){0,3}
        \s+ (?: из | в )
        \s+ (?: ваш[еу]?\s+ | ваш\s+ | свое[гм]?\s+ )?
        (?: облак\w+ | хранилищ\w+ | nextcloud )
    |
        # Russian I-claim with file/folder/directory object.
        (?: ^ | (?<=[.!?\n])\s* | \bя\s+ )
        (?: удалил | стёр | стер | снёс | снес )[аи]?
        \s+ (?: файл | папк\w+ | директор\w+ | архив\w* )
    |
        # Russian passive: «папка X удалена / удалён в облаке».
        \b (?: файл | папк\w+ | директор\w+ ) \b
        (?: \s+ \S+ ){0,2}
        \s+ (?: уже\s+ )?
        (?: удалён | удален | удалена | удалены | стёрт\w* | стерт\w* )
    |
        # English I-claim with cloud word.
        \b i \s+
        (?: removed | deleted | erased )
        (?: \s+ \S+ ){0,3}
        \s+ (?: from | in )
        \s+ (?: the\s+ | your\s+ )?
        (?: cloud | nextcloud | storage )
    |
        # English I-claim with file/folder/directory object.
        \b i \s+
        (?: removed | deleted | erased )
        (?: \s+ \S+ ){0,3}
        \s+ (?: file | folder | directory )
    )
    """
)

_CLOUD_DELETE_SUCCESS_TOOLS: Final[frozenset[str]] = frozenset({
    "cloud_delete",
})


# ── Sandbox / micro run claim ───────────────────────────────────────────────

_SANDBOX_RUN_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"""(?ix)
    (?:
        # Original explicit-verb patterns.
        \b (?: я\s+ )? (?: запустил | выполнил | прогнал )[аи]?
            \s+ (?: скрипт | код | программ\w+ | команд\w+ ) \b
        |
        \b скрипт \s+ (?: был\s+ )? (?: запущен | выполнен ) \b
        |
        \b (?: в\s+sandbox\s+ )? (?: уже\s+ )?
            (?: выполнен | запущен ) \s+ (?: скрипт | код ) \b
        |
        \b i \s+ (?: already\s+ )? (?: ran | executed )
            \s+ (?: the\s+ )? (?: script | code | command | program ) \b
        |
        # Phase F.2 — fabricated-output patterns. The abliterated
        # reasoning model loves to dump a faux execution narrative
        # without firing any micro_* tool.
        #
        # «Результат(ы) работы / выполнения / запуска:» — heading
        # introducing fake output.
        \b результат\w* \s+ (?: работы | выполнения | запуска ) \s* :
        |
        # «Output (of) / Execution result:» — English equivalent.
        \b (?: output | execution\s+result | run\s+result ) \s* :
        |
        # «X скопирован/загружен/перенесён из облака» — cross-surface
        # transfer claim that needs micro_write to be honest.
        # Two variants: sentence-form («Файл X скопирован из облака»)
        # and bullet-line («✅ sleep.py — скопирован из облака»).
        \b (?: файл | скрипт | csv | документ | папк\w+ ) \w* \s+ \S* \s*
            (?: уже\s+ )?
            (?: скопирован\w* | загружен\w* | перенесён | перенесен )
            \s+ из \s+ (?: облак\w+ | хранилищ\w+ )
        |
        [—\-:] \s+
            (?: уже\s+ )?
            (?: скопирован\w* | загружен\w* | перенесён | перенесен )
            \s+ из \s+ (?: облак\w+ | хранилищ\w+ )
        |
        # «график / plot / chart / диаграмма построен/создан/сохранён»
        # — typical fake side-effect of a Python plot.
        \b (?: график | plot | chart | диаграмм\w+ ) \s+
            (?: уже\s+ )?
            (?: построен | создан | сохранён | сохранен | built | created | saved | generated )
        |
        # «сохранён как X.png / saved as X.jpg» — explicit file-as-
        # plot claim.
        (?: ^ | (?<=[.!?\n])\s* | \bя\s+ )
        (?: сохранил | saved )[аи]?
            (?: \s+ \S+ ){0,3}
            \s+ (?: как | as )
            \s+ \S+ \. (?: png | jpg | jpeg | svg | pdf | gif )
    )
    """
)

_SANDBOX_SUCCESS_TOOLS: Final[frozenset[str]] = frozenset({
    "micro_run", "micro_write",
    "sandbox_exec", "sandbox_run", "sandbox_write",
    "cloud_to_micro",  # Phase F.6 cross-surface transfer.
})


# ── Bare-deposit claim («✅ Закинул X.png») ─────────────────────────────────
#
# Phase F.6 second regression: after we taught the model to use
# ``cloud_to_micro`` / ``micro_to_cloud`` and the destination-aware
# regexes started catching «закинул в облако», it slipped under the
# guard by simply dropping the destination phrase: «✅ Закинул
# sleep_quality_stats.txt» (no «в облако», no destination at all).
# That's still an action claim — verb-past + concrete filename with
# extension is unambiguous in a tool-using surface. We accept ANY
# successful upload/transfer tool as a defence (it's enough that the
# model actually moved bytes somewhere), and only fire the lie if
# tools_succeeded is empty of those.
_BARE_DEPOSIT_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"""(?ix)
    (?: ^ | (?<=[.!?\n])\s* | [—\-:]\s+ )
    (?: [✅📄📦📁💾🧩]\s* )?
    (?: загрузил | положил | поместил | закинул | скинул | перенёс | перенес | сохранил | отправил | выгрузил | залил )[аи]?
    (?: \s+ \S+ ){0,3}
    \s+ \S+ \. (?: png | jpg | jpeg | gif | svg | webp |
                    pdf | docx | xlsx | pptx | odt | epub |
                    csv | tsv | txt | md | log | json | xml |
                    yaml | yml | py | sh | js | ts | rb | pl |
                    lua | r | sql | zip | tar | gz | tgz | rar | 7z )
    \b
    """
)
_BARE_DEPOSIT_SUCCESS_TOOLS: Final[frozenset[str]] = frozenset({
    "cloud_save_attachment", "cloud_write", "cloud_archive",
    "cloud_to_micro", "micro_to_cloud",
    "micro_write", "build_file",
})


# ── Sandbox-deposit claim («положил/закинул в /workspace / в микро») ──
#
# Phase F.6 regression: when the user asks «закинь файл в микро» the
# abliterated model loves to skip the tool and just emit a confirmation
# bullet («💾 Загрузил X в микро»). Same shape as the cloud-save
# guard — anchor on first-person / sentence-start to avoid 2nd-person
# advisory matches.
_SANDBOX_DEPOSIT_CLAIM_RE: Final[re.Pattern[str]] = re.compile(
    r"""(?ix)
    (?:
        # Russian I-claim with explicit destination.
        (?: ^ | (?<=[.!?\n])\s* | \bя\s+ )
        (?: загрузил | положил | поместил | закинул | скинул | перенёс | перенес | сохранил | отправил | выгрузил )[аи]?
        (?: \s+ \S+ ){0,3}
        \s+ (?: в | на )
        \s+ (?: ваш[уеи]?\s+ | свой\s+ )?
        (?: микро\w* | песочниц\w* | sandbox | microsandbox |
            /workspace | workspace | воркспейс\w* | воркспэйс\w* )
    |
        # Bullet-line / sentence-start passive («✅ X загружен в микро»,
        # «💾 Загрузил Y в /workspace»). The verb can sit either
        # before the filename («💾 Загрузил sleep.py в микро») or
        # after it («✅ sleep.py загружен в микро»), so we allow up
        # to two filler tokens on either side of the verb.
        (?: ^ | (?<=[.!?\n])\s* | [—\-:]\s+ )
        (?: [✅📄📦📁💾🧩]\s* )?
        (?: \S+ \s+ ){0,2}
        (?: все\s+ | уже\s+ | успешно\s+ )*
        (?: загружен\w* | загрузил | положен\w* | положил | закинут\w* | закинул | скинут\w* | скинул | перенесён | перенесен | перенесены | отправлен\w* | отправил | сохранён | сохранен | сохранил | выгружен\w* | выгрузил )
        (?: \s+ \S+ ){0,3}
        (?: \s+ из \s+ \S+ )?
        \s+ в \s+ (?: ваш[уеи]?\s+ | свой\s+ )?
        (?: микро\w* | песочниц\w* | sandbox | microsandbox |
            /workspace | workspace | воркспейс\w* | воркспэйс\w* )
    |
        # English I-claim.
        \b i \s+
        (?: saved | stored | uploaded | placed | transferred | moved | put | copied )
        (?: \s+ \S+ ){0,3}
        \s+ (?: to | in | into )
        \s+ (?: the\s+ | your\s+ )?
        (?: micro | microsandbox | sandbox | workspace | /workspace )
    )
    """
)


def detect_action_lie(
    final_text: str,
    user_message: str,
    tools_succeeded: set[str],
) -> tuple[str, str] | None:
    """Inspect the LLM's final reply for past-tense action claims that
    aren't backed by a successful tool call this turn.

    Returns ``(category, honest_fallback_text)`` when a lie is detected.
    Returns ``None`` when every claim is either backed by a successful
    tool call, by appropriate user-side input, or doesn't appear at all.

    Categories: ``"photo" | "voice" | "file_sent" | "cloud_save" |
    "cloud_delete" | "sandbox_run"``.

    Caller is expected to short-circuit question marks, future-tense
    constructions and tool-side error messages BEFORE calling — those
    are out of scope for this validator.
    """
    if not final_text or not final_text.strip():
        return None

    # Ignore questions — "Отправить файл?" looks like the file-sent claim
    # to the regex but is honest.
    if "?" in final_text and len(final_text) < 200:
        return None

    # ── photo ──
    if _PHOTO_CLAIM_RE.search(final_text):
        if not any(m in user_message for m in _PHOTO_INPUT_MARKERS):
            return (
                "photo",
                "На этом ходу никакого фото / изображения не было — я не "
                "могу его «увидеть». Если хотите, чтобы я что-то "
                "проанализировал, прикрепите изображение к сообщению.",
            )

    # ── voice ──
    if _VOICE_CLAIM_RE.search(final_text):
        # The asr_handler ships the transcript directly without a
        # preamble; the only reliable signal is whether the bot turn
        # came in via the asr handler, which we don't see here. So
        # voice claims fall through unless somebody explicitly tags
        # the user_message — left intentionally narrow to avoid false
        # positives. This branch is a placeholder for a future hook.
        pass

    # ── file_sent ──
    # ``cloud_archive`` with deliver='chat' also queues a Telegram
    # document, so its successful run is just as good as build_file
    # for the purpose of not crying lie on a "файл отправлен" claim.
    if _FILE_SENT_CLAIM_RE.search(final_text):
        if not (tools_succeeded & {"build_file", "cloud_archive"}):
            return (
                "file_sent",
                "Я ничего не отправил вам в этом ответе — на этом ходу "
                "не было успешного вызова ``build_file`` или "
                "``cloud_archive``. Если хотите файл, попросите явно "
                "(например, «пришли это в txt»), и я сгенерирую его в "
                "следующей же реплике.",
            )

    # ── cloud_save ──
    if _CLOUD_SAVE_CLAIM_RE.search(final_text):
        if not (tools_succeeded & _CLOUD_SUCCESS_TOOLS):
            return (
                "cloud_save",
                "В облако ничего не сохранил — на этом ходу не было "
                "успешного вызова ``cloud_save_attachment`` или "
                "``cloud_write``. Если нужно сохранить, скажите явно "
                "«залей в облако», и я выполню это в следующем ответе.",
            )

    # ── cloud_delete ──
    if _CLOUD_DELETE_CLAIM_RE.search(final_text):
        if not (tools_succeeded & _CLOUD_DELETE_SUCCESS_TOOLS):
            return (
                "cloud_delete",
                "На самом деле я ничего не удалил — на этом ходу не "
                "было успешного вызова ``cloud_delete``. Если нужно "
                "удалить, повторите запрос явно (например, «удали "
                "папку archive»), и я выполню это в следующем ответе.",
            )

    # ── sandbox_run ──
    if _SANDBOX_RUN_CLAIM_RE.search(final_text):
        if not (tools_succeeded & _SANDBOX_SUCCESS_TOOLS):
            return (
                "sandbox_run",
                "Я не запускал никакого кода — на этом ходу не было "
                "успешного вызова ``micro_run`` / ``sandbox_exec``. "
                "Если нужно выполнить, попросите явно «запусти скрипт».",
            )

    # ── sandbox_deposit (cloud → micro) ── Phase F.6
    if _SANDBOX_DEPOSIT_CLAIM_RE.search(final_text):
        if not (tools_succeeded & _SANDBOX_SUCCESS_TOOLS):
            return (
                "sandbox_deposit",
                "В микро ничего не положил — на этом ходу не было "
                "успешного вызова ``cloud_to_micro`` / "
                "``micro_write``. Если нужно перенести файл, "
                "повторите «закинь <имя> в микро», и я выполню "
                "это в следующем ответе.",
            )

    # ── bare_deposit («✅ Закинул X.png» without destination) ── F.6
    if _BARE_DEPOSIT_CLAIM_RE.search(final_text):
        if not (tools_succeeded & _BARE_DEPOSIT_SUCCESS_TOOLS):
            return (
                "bare_deposit",
                "Я ничего никуда не перенёс — на этом ходу не было "
                "успешного вызова ни ``cloud_to_micro``, ни "
                "``micro_to_cloud``, ни ``cloud_write``. Если нужно "
                "перенести файл, повторите команду явно, и я "
                "выполню её в следующем ответе.",
            )

    return None


__all__ = ["detect_action_lie"]
