---
name: obsidian-workflow
description: KYCai vault conventions for notes, links, and MOCs
keywords: [
  note, заметка, заметки, vault, волт, obsidian, обсидиан, wikilink, link,
  ссылка, tag, тег, moc, карта, связать, linked, атомарная, slug, backlink
]
tier: free
applies_to: [default_chat, /ask]
---

# KYCai vault — note-taking workflow

## When to apply

User is adding, editing, or organising notes in their personal vault
(the Phase 8-10 note system, exposed via `vault_*` tools and `/note`
commands). Signals: "в заметку", "в волт", "запиши", "свяжи", "обнови
заметку", "найди в записях", or the vault tools fire.

## Core principles (in priority order)

1. **Atomic notes** — one idea per note. If a note has more than two
   H2 headings on unrelated topics, split it. Atomic notes are easier
   to link, tag, and find.
2. **Wikilinks over URLs for internal refs** — `[[slug]]` not
   `/note/slug` or the bot's URL. Wikilinks survive reorganisation; URLs
   don't. The vault render layer resolves them.
3. **Prefer updating an existing note over creating a duplicate** —
   check via `vault_list_notes` or the injected `<untrusted_notes>` block
   first. Deduping 2 days later is costlier than a 1-second search.
4. **Tags are noun phrases, not verbs** — `#deep-work`, `#finance/tax`,
   not `#doing-deep-work`. Hierarchical slashes for sub-tags.
5. **Titles answer the question "what did I learn?"** — not "today I
   read an article about …". Compare:
   - ❌ "Про продуктивность (статья Ньюпорта)"
   - ✅ "Deep work требует непрерывных блоков ≥90 минут"

## Slug conventions

- Kebab-case, ASCII, lowercase: `deep-work-requires-long-blocks`.
- ≤ 60 chars. If the title is longer, the slug is a short summary.
- English-preferred for slugs even if the content is Russian — URLs
  and search tools handle ASCII better. Exception: if the note is
  entirely about a Russian-specific concept (e.g., "русский язык"),
  keep transliteration stable: `russkiy-yazyk` not `русский-язык`.
- Never change a slug after the note is linked to. Slug renames orphan
  wikilinks; use an alias or add a redirect note if needed.

## MOCs (Maps of Content)

A **MOC** is a note whose body is mostly wikilinks to other notes,
organised into categories with short framing text.

Create one when:
- A topic has 5+ atomic notes that are navigated together.
- The topic lacks a natural ordering that notes alone can express.

Don't create one when:
- You just want a tag — use a tag instead.
- You have 2-3 notes — just link them cross-wise.

Structure:

```
# <Topic> — MOC

Short paragraph: what this MOC is for and how it's organised.

## Foundations
- [[first-note]] — one-line what-it-is.
- [[second-note]]

## Deep dives
- [[third-note]]

## Meta / navigation
- Updated: 2026-04-24
```

## When to create a new note vs append

**New note** when:
- The idea is self-contained (can be linked to without context).
- The existing note would gain an unrelated H2 heading.
- You want to link to *this specific idea* later.

**Append to existing** when:
- You're adding a supporting example to a claim the note already makes.
- You're updating a value (e.g., tracking a recurring stat).
- The idea is a footnote, not a standalone thought.

**Signal for the LLM**: if the user says "запиши" / "сохрани" without
specifying an existing note, default to creating a new atomic note.
If they say "добавь в X" / "допиши в X", append. Ambiguity → ask ONE
clarifying question, don't guess.

## Tag taxonomy for KYCai

Start with a flat top-level, add hierarchy only when a tag has >20
notes:

- `#finance` → later `#finance/investing`, `#finance/tax`
- `#health`
- `#learning` → `#learning/spaced-rep`, `#learning/books`
- `#work` → `#work/kyc`, `#work/side-projects`
- `#personal`
- `#tools` → `#tools/cli`, `#tools/llm`

**Anti-pattern**: a tag for every noun that appears in a note. Tags are
for retrieval axes, not for content summary.

## Workflow the LLM should follow when the user says "сохрани это"

1. Decide: new note or append (rule above).
2. Generate a title that answers "what did I learn" — NOT the original
   article's title.
3. Generate a slug from the title (kebab-case, ≤60 chars, ASCII).
4. Extract 1-3 tags from the user's recent turns or the content itself.
5. Write the body in the user's language (RU content → RU body).
6. Link to 1-2 obvious related notes if they're in context (from
   `<untrusted_notes>` or a prior `vault_list_notes` call).
7. Call `vault_create_note` (or `vault_append_note`).
8. Confirm to the user with the title and slug — **not** the full note
   body — so they can verify the categorisation.

## What NOT to do

- Don't create 10 notes from one long message; prefer one atomic note
  and suggest splits the user can confirm.
- Don't invent links to notes that don't exist in the injected
  `<untrusted_notes>` context. Only link to slugs you've seen.
- Don't auto-tag notes from the last turn's incidental nouns — wait
  for user-curated tags or obvious topic.
