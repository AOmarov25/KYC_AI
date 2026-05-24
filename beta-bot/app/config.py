from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    bot_token: str
    channel_id: int
    admin_ids: set[int]
    database_url: str
    kyc_secret: str
    kyc_api_base: str
    kyc_code_max_uses: int
    kyc_code_days: int
    webhook_base_url: str
    webhook_path: str
    webhook_host: str
    webhook_port: int
    telegram_proxy_url: str | None
    channel_url: str
    main_bot_url: str



def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(','):
        part = part.strip()
        if not part:
            continue
        ids.add(int(part))
    return ids



def load_settings() -> Settings:
    return Settings(
        bot_token=os.environ['BOT_TOKEN'],
        channel_id=int(os.environ['CHANNEL_ID']),
        admin_ids=_parse_admin_ids(os.environ.get('ADMIN_IDS', '')),
        database_url=os.environ['DATABASE_URL'],
        kyc_secret=os.environ['KYC_SECRET'],
        kyc_api_base=os.environ.get('KYC_API_BASE', 'https://api.kycai.net').rstrip('/'),
        kyc_code_max_uses=int(os.environ.get('KYC_CODE_MAX_USES', '1')),
        kyc_code_days=int(os.environ.get('KYC_CODE_DAYS', '30')),
        webhook_base_url=os.environ['WEBHOOK_BASE_URL'].rstrip('/'),
        webhook_path=os.environ['WEBHOOK_PATH'],
        webhook_host=os.environ.get('WEBHOOK_HOST', '0.0.0.0'),
        webhook_port=int(os.environ.get('WEBHOOK_PORT', '8011')),
        telegram_proxy_url=(os.environ.get('TELEGRAM_PROXY_URL') or None),
        channel_url=os.environ['CHANNEL_URL'],
        main_bot_url=os.environ['MAIN_BOT_URL'],
    )
