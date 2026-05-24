"""Filesystem skills loader with keyword matching.

Skills are markdown files in a directory with YAML frontmatter:
  ---
  name: skill-name
  description: Short description
  keywords: [word1, word2, рус_слово]
  tier: free  # or "pro" / "zeroclaw" / "enterprise"
  applies_to: [default_chat, /ask, /think, /code]  # optional; default = all
  ---
  # Skill Content
  ...
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


# Applies-to context tokens. Matches against the caller's active context
# (default_chat for plain text messages; /ask, /think, /code for explicit
# slash commands). "*" is the implicit default when frontmatter omits the
# field — skill applies everywhere.
ALL_CONTEXTS: tuple[str, ...] = ("default_chat", "/ask", "/think", "/code")

# Plan-tier inclusion order (lowest → highest). A user on a higher tier
# inherits access to all lower-tier skills. Keeps free users out of
# paid skills while avoiding a combinatorial allow-list.
_PLAN_ORDER: tuple[str, ...] = ("free", "pro", "zeroclaw", "enterprise")


def _plan_allows(user_plan: str, skill_tier: str) -> bool:
    """Return True iff *user_plan* grants access to a *skill_tier* skill."""
    try:
        u = _PLAN_ORDER.index(user_plan)
    except ValueError:
        u = 0  # unknown plan → treat as free
    try:
        s = _PLAN_ORDER.index(skill_tier)
    except ValueError:
        s = 0  # unknown skill tier → treat as free
    return u >= s


@dataclass
class SkillMeta:
    """Parsed skill metadata from frontmatter."""

    name: str
    description: str
    keywords: list[str]
    tier: str
    filepath: str
    # Phase A' — optional per-skill context gate. Empty list = applies
    # everywhere (backwards-compat for skills written before the field
    # existed). Matched against the caller's context arg in
    # :meth:`SkillRegistry.match`.
    applies_to: list[str] = field(default_factory=list)


class SkillRegistry:
    """Load and match skills from a directory of markdown files."""

    def __init__(self, skills_dir: str) -> None:
        self._dir = skills_dir
        self.skills: list[SkillMeta] = []
        self._load_all()

    def _load_all(self) -> None:
        if not os.path.isdir(self._dir):
            return
        for fname in sorted(os.listdir(self._dir)):
            if not fname.endswith(".md"):
                continue
            path = os.path.join(self._dir, fname)
            meta = self._parse_frontmatter(path)
            if meta is not None:
                self.skills.append(meta)

    def _parse_frontmatter(self, filepath: str) -> SkillMeta | None:
        with open(filepath, encoding="utf-8") as f:
            text = f.read()

        match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.DOTALL)
        if not match:
            return None

        raw = match.group(1)
        name = self._extract_field(raw, "name") or os.path.splitext(os.path.basename(filepath))[0]
        description = self._extract_field(raw, "description") or ""
        keywords = self._extract_list(raw, "keywords")
        tier = self._extract_field(raw, "tier") or "free"
        applies_to = self._extract_list(raw, "applies_to")

        return SkillMeta(
            name=name,
            description=description,
            keywords=keywords,
            tier=tier,
            filepath=filepath,
            applies_to=applies_to,
        )

    @staticmethod
    def _extract_field(raw: str, field_name: str) -> str | None:
        m = re.search(rf"^{field_name}:\s*(.+)$", raw, re.MULTILINE)
        if m:
            return m.group(1).strip().strip("\"'")
        return None

    @staticmethod
    def _extract_list(raw: str, field_name: str) -> list[str]:
        m = re.search(rf"^{field_name}:\s*\[(.+?)\]", raw, re.MULTILINE)
        if m:
            return [item.strip().strip("\"'") for item in m.group(1).split(",")]
        return []

    def match(
        self,
        message: str,
        *,
        plan: str = "pro",
        max_skills: int = 2,
        context: str | None = None,
    ) -> list[SkillMeta]:
        """Return skills whose keywords match words in *message*.

        ``plan`` — user's billing tier; gates ``pro``/``zeroclaw``/
        ``enterprise`` skills away from free users. Tier inclusion is a
        subset check (``free`` ⊂ ``pro`` ⊂ ``zeroclaw`` ⊂ ``enterprise``).

        ``context`` — caller-supplied execution context
        (``"default_chat"``, ``"/ask"``, ``"/think"``, ``"/code"``). When
        provided, skills whose ``applies_to`` list is non-empty AND does
        not include this context are dropped. ``None`` disables the gate.
        """
        words = set(self._tokenize(message))
        scored: list[tuple[int, SkillMeta]] = []

        for skill in self.skills:
            if not _plan_allows(plan, skill.tier):
                continue
            if context is not None and skill.applies_to and context not in skill.applies_to:
                continue
            hits = sum(1 for kw in skill.keywords if kw.lower() in words)
            if hits > 0:
                scored.append((hits, skill))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [s for _, s in scored[:max_skills]]

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        """Lowercase + word-boundary split so "идиомы?" matches "идиомы".

        Uses ``re.findall(r"\\w+", ...)`` which keeps Unicode letters and
        digits, drops punctuation. Simple whitespace-split (the v1
        implementation) missed hits on trailing punctuation which is
        common in Russian questions.
        """
        return re.findall(r"\w+", text.lower(), flags=re.UNICODE)

    def get_content(self, skill: SkillMeta) -> str:
        """Return the body of a skill file (everything after frontmatter)."""
        with open(skill.filepath, encoding="utf-8") as f:
            text = f.read()
        match = re.match(r"^---\s*\n.*?\n---\s*\n", text, re.DOTALL)
        if match:
            return text[match.end() :]
        return text
