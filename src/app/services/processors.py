"""Обработка входящих файлов и URL для ИИ: GitHub, PDF, Excel, изображения."""
import io
import re
import logging
from typing import Optional

import httpx
from app.config import Config

logger = logging.getLogger(__name__)

GITHUB_RAW_PATTERN = re.compile(
    r"https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+)"
)
GITHUB_REPO_PATTERN = re.compile(
    r"https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/?$"
)

SYSTEM_CODE = (
    "Ты — эксперт по коду. Проанализируй код: структура, стиль, возможные ошибки и улучшения. "
    "Ответь кратко и по делу на языке пользователя (русский/английский по контексту)."
)
SYSTEM_PDF = (
    "Сделай краткое summary (резюме) текста. Основные тезисы, выводы. "
    "Язык ответа — по контексту (русский/английский)."
)
SYSTEM_EXCEL = (
    "Проанализируй структуру и данные таблицы. Опиши колонки, типы данных, выборочно значения, аномалии. "
    "Кратко. Язык — по контексту."
)
VISION_PROMPT = (
    "Опиши скриншот: что на нём изображено, интерфейс, текст, возможные проблемы. "
    "Если это код или ошибка — разбери по пунктам. Кратко."
)


async def fetch_github_content(url: str) -> Optional[str]:
    """Получить содержимое по GitHub URL (файл или несколько файлов репо)."""
    url = url.strip()
    # Один файл: blob -> raw
    m = GITHUB_RAW_PATTERN.match(url)
    if m:
        owner, repo, branch, path = m.groups()
        raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        async with httpx.AsyncClient(follow_redirects=True, timeout=15) as client:
            r = await client.get(raw)
            if r.status_code == 200:
                return r.text[:120000]  # лимит для ИИ
        return None

    # Репозиторий: список файлов через API
    m = GITHUB_REPO_PATTERN.match(url)
    if m:
        owner, repo = m.groups()
        headers = {}
        if Config.GITHUB_TOKEN:
            headers["Authorization"] = f"token {Config.GITHUB_TOKEN}"
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"https://api.github.com/repos/{owner}/{repo}/contents/",
                headers=headers,
            )
            if r.status_code != 200:
                return None
            items = r.json()
            if not isinstance(items, list):
                return None
            texts = []
            for item in items[:15]:
                if item.get("type") != "file":
                    continue
                name = item.get("name", "")
                if not (name.endswith(".py") or name.endswith(".js") or name.endswith(".ts")):
                    continue
                download_url = item.get("download_url")
                if not download_url:
                    continue
                r2 = await client.get(download_url)
                if r2.status_code == 200:
                    texts.append(f"--- {name} ---\n{r2.text[:8000]}")
                if sum(len(t) for t in texts) > 100000:
                    break
            return "\n\n".join(texts) if texts else None
    return None


def extract_pdf_text(data: bytes) -> Optional[str]:
    """Извлечь текст из PDF."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        parts = []
        for i, page in enumerate(reader.pages[:50]):
            if i >= 30:
                break
            text = page.extract_text()
            if text:
                parts.append(text)
        return "\n\n".join(parts)[:120000] if parts else None
    except Exception as e:
        logger.exception("PDF extract: %s", e)
        return None


def extract_excel_text(data: bytes) -> Optional[str]:
    """Описание структуры Excel: листы, заголовки, пример строк."""
    try:
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        parts = []
        for name in wb.sheetnames[:10]:
            ws = wb[name]
            rows = list(ws.iter_rows(max_row=20, values_only=True))
            if not rows:
                parts.append(f"Лист: {name} (пустой)")
                continue
            header = " | ".join(str(c) for c in rows[0])
            sample = "\n".join(" | ".join(str(c) for c in r) for r in rows[1:6])
            parts.append(f"Лист: {name}\nКолонки: {header}\nПример:\n{sample}")
        wb.close()
        return "\n\n".join(parts)[:30000] if parts else None
    except Exception as e:
        logger.exception("Excel extract: %s", e)
        return None


def is_github_url(text: str) -> bool:
    return bool(GITHUB_RAW_PATTERN.match(text.strip()) or GITHUB_REPO_PATTERN.match(text.strip()))
