import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    # ================= BOT =================
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")

    # ================= CHANNEL & LINKS =================
    CHANNEL_USERNAME: str = os.getenv("CHANNEL_USERNAME", "").lstrip("@")  # канал для проверки подписки
    NEWS_CHANNEL_USERNAME: str = os.getenv("NEWS_CHANNEL_USERNAME", "kycai_news").lstrip("@")  # ссылка в CTA
    CHAT_URL: str = os.getenv("CHAT_URL", "https://t.me/kycai_chat").strip()
    SUPPORT_USERNAME: str = os.getenv("SUPPORT_USERNAME", "TimGFF").lstrip("@")
    WELCOME_IMAGE_PATH: str = os.getenv("WELCOME_IMAGE_PATH", "").strip()
    WELCOME_IMAGE_FILE_ID: str = os.getenv("WELCOME_IMAGE_FILE_ID", "").strip()
    BUISNESS_STATE: str = os.getenv("BUISNESS_STATE", "").strip().lower()
    BUSINESS_STATE: str = os.getenv("BUSINESS_STATE", "").strip().lower()
    ACCESS_CODE_SALT: str = os.getenv("ACCESS_CODE_SALT", "kycai-access-code-salt").strip()
    ACCESS_CODE_ATTEMPTS_LIMIT: int = int(os.getenv("ACCESS_CODE_ATTEMPTS_LIMIT", "5"))
    ACCESS_CODE_ATTEMPTS_WINDOW_MIN: int = int(os.getenv("ACCESS_CODE_ATTEMPTS_WINDOW_MIN", "10"))

    # ================= REFERRAL =================
    BOT_USERNAME: str = os.getenv("BOT_USERNAME", "").lstrip("@")
    REFERRAL_BONUS: float = float(os.getenv("REFERRAL_BONUS", "50"))

    # ================= DATABASE =================
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    REDIS_URL: str = os.getenv("REDIS_URL", "")

    # ================= ROLES =================
    ADMIN_IDS: list[int] = [
        int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()
    ]

    MODERATOR_IDS: list[int] = [
        int(x) for x in os.getenv("MODERATOR_IDS", "").split(",") if x.strip()
    ]
    ADMIN_PASSWORD: str = os.getenv("ADMIN_PASSWORD", "").strip()
    ADMIN_2FA_ENABLED: bool = os.getenv("ADMIN_2FA_ENABLED", "0").strip().lower() in ("1", "true", "yes")

    # ================= AI SERVICE =================
    AI_API_KEY: str = os.getenv("AI_API_KEY", "").strip()
    AI_API_BASE: str = os.getenv("AI_API_BASE", "https://api.openai.com/v1").strip()
    AI_MODEL: str = os.getenv("AI_MODEL", "gpt-4o-mini")
    AI_MODEL_VISION: str = os.getenv("AI_MODEL_VISION", "gpt-4o")
    FILE_MAX_PDF_MB: int = int(os.getenv("FILE_MAX_PDF_MB", "20"))
    FILE_MAX_EXCEL_MB: int = int(os.getenv("FILE_MAX_EXCEL_MB", "10"))
    FILE_MAX_IMAGE_MB: int = int(os.getenv("FILE_MAX_IMAGE_MB", "10"))
    GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "").strip()

    # ================= BROADCAST =================
    BROADCAST_BLOCK_RATE_LIMIT_PCT: float = float(os.getenv("BROADCAST_BLOCK_RATE_LIMIT_PCT", "25"))

    # ================= VALIDATION =================
    @classmethod
    def validate(cls):
        if not cls.BOT_TOKEN:
            raise ValueError("❌ BOT_TOKEN not found in .env")

        if not cls.CHANNEL_USERNAME:
            raise ValueError("❌ CHANNEL_USERNAME not found in .env")

        if not cls.DATABASE_URL:
            raise ValueError("❌ DATABASE_URL not found in .env")

        if not cls.REDIS_URL:
            raise ValueError("❌ REDIS_URL not found in .env")

    @classmethod
    def business_state(cls) -> str:
        return cls.BUISNESS_STATE or cls.BUSINESS_STATE or "open"

    @classmethod
    def closed_test_enabled(cls) -> bool:
        return cls.business_state() == "closed-test"
