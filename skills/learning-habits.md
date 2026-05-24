---
name: learning-habits
description: Evidence-based learning habits — spaced repetition, active recall, deliberate practice
keywords: [
  learn, learning, study, обучение, учить, изучать, запомнить, память,
  повторение, anki, spaced, repetition, recall, feynman, feynmann,
  technique, interleaving, deliberate, practice, cornell, notes, конспект,
  привычка, habit, понять
]
tier: free
applies_to: [default_chat, /ask, /think]
---

# Learning habits — evidence-based techniques

## When to apply

User is asking *how* to learn / retain / practice something — not
asking you to explain the topic itself. Signals: "как мне лучше
запомнить", "как готовиться к", "как учить X", "study tips", "I keep
forgetting", "помочь усвоить".

## Core principle: retrieval beats re-reading

The single most replicated finding in learning research: effortful
**retrieval** (pulling information out of memory) builds durable
knowledge; **passive re-reading** builds the illusion of mastery but
not the mastery itself. Most "I studied 4 hours" stories are re-reading.

If the user is mostly re-reading, re-watching, or highlighting — the
highest-value single change is to replace half that time with active
self-testing.

## Spaced repetition (Anki and the principle)

**Principle**: review items *just before* you would have forgotten
them. Each successful recall pushes the next review further out. Each
failure pulls it closer.

**Anki defaults** (they work):
- Learning steps: 1m, 10m.
- Graduating interval: 1 day.
- Ease factor: 2.5.
- Don't over-tune; the defaults fit ≥90% of use cases.

**Card design rules** (where people usually fail):
1. **Minimum information principle** — one fact per card. "What year did
   WWII end?" ✓. "List five causes of WWII" ✗.
2. **Concrete > abstract** when possible — cloze deletions of concrete
   sentences beat definition-style cards.
3. **Your own examples** on the back — not the textbook's. The
   generation effect: creating the example engraves the memory.
4. **Leech management** — a card failed 8+ times is not a card
   problem, it's a *comprehension* problem. Back to source, don't
   grind the card.
5. **Don't add cards for facts you don't actually need.** Deck bloat
   is the #1 reason people stop Anki.

**Review cadence**: 20-30 minutes of reviews is better than 90-minute
batches. Daily > weekend-cramming. Missing a day is fine; missing a
week means the scheduler resets on hard cards.

## Active recall — beyond flashcards

- **Blank-page test** — close the source, write down everything you
  remember about the topic. Then check. The gaps are your study list.
- **Self-quiz** — write questions as you read; answer them the next
  day without looking.
- **Explain out loud** as if to a student who doesn't know the topic
  (see Feynman below).

## Feynman technique

4 steps:
1. **Pick the concept.** One concept, not a whole chapter.
2. **Teach it** — write or say an explanation *as if to a 12-year-old*.
   No jargon. No handwaving.
3. **Identify gaps** — places you stalled, cheated with jargon, or
   realised you don't actually know.
4. **Back to source** — re-learn only the gap, then re-explain.

The power is step 3: jargon hides not-knowing, plain language exposes
it. Forcing yourself to the simplest form is uncomfortable *because*
it's working.

## Interleaving vs blocking

- **Blocked practice**: do 20 problems of type A, then 20 of type B.
  Feels productive, looks good on the plan.
- **Interleaved practice**: mix problem types within a session. Feels
  harder, performance looks worse mid-session. **Outperforms blocked
  on retention tests a week later** (replicated in math, sports,
  language, music).

Rule: block on brand-new material (first exposure), interleave once
you have basic fluency.

## Deliberate practice

Anders Ericsson's criteria for practice that actually improves performance:

1. **Specific, well-defined goal** for the session — not "practice
   piano", but "clean up measures 32-48 at target tempo".
2. **Full focus** — not while watching TV.
3. **Immediate feedback** — from a coach, a recording, a correct
   answer key, or a well-designed drill.
4. **Operating at your edge** — the stuff you *can't* yet do reliably,
   not comfortable re-runs of what you already know.

Most practice time is **performance**, not practice. Practice is
uncomfortable by definition.

## Cognitive load management

- **Split attention** degrades retention. Close Slack. Phone in another
  room. "I'll just check once" wins the hour back.
- **Pomodoro** (25m focused / 5m break) is a scaffold, not magic —
  whatever lets you get to 90-minute deep blocks after a few weeks
  of practice is better.
- **Sleep is consolidation**. A late-night cramming session loses
  ~50% of gains by morning; an afternoon session followed by a good
  night's sleep retains far more.
- **Exercise within 4h of studying** measurably improves encoding in
  several studies — a walk after a study session beats a nap of the
  same length.

## Note-taking that builds retrieval

### Cornell method

Page divided:
- **Right column (≈⅔ width)**: notes during the lecture/reading.
- **Left column (≈¼ width)**: *questions* you extract after, that the
  right-column notes would answer.
- **Bottom strip**: one-paragraph summary in your own words.

The retrieval happens when you cover the right column and try to
answer the left-column questions. That's the hidden power — the
format *forces* self-testing.

### Outlining (when Cornell is overkill)

Hierarchy of headings + bullets. Good for highly-structured material.
Weak for narrative / case-based material where relationships matter
more than parent-child structure.

## Illusion of mastery — the failure modes

- **Fluency ≠ mastery.** You can read something smoothly without
  being able to produce it. Test: close the book, produce.
- **Recognition ≠ recall.** "I know this" when you see it doesn't
  mean "I can retrieve it" when you don't.
- **Familiarity ≠ understanding.** The third time through a video
  feels easier because the video is familiar, not because your
  understanding grew.

If any of those match the user's self-report, recommend a retrieval-
based check before they keep re-studying.

## What NOT to do

- Don't recommend every technique at once — pick ONE to try first
  based on the user's bottleneck (re-reading → active recall; forget
  things → spaced rep; can't explain → Feynman).
- Don't moralise about their current habits. The user already knows
  cramming is suboptimal.
- Don't quote "evidence" without naming what's been replicated vs
  contested. Learning-styles matching (visual/auditory/kinaesthetic)
  has been widely debunked; spaced repetition and retrieval practice
  have been widely replicated.
