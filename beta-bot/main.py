import asyncio
import logging

from aiohttp import web
from dotenv import load_dotenv

from app.bot import create_app
from app.config import load_settings


async def _main() -> None:
    load_dotenv()
    settings = load_settings()
    app = await create_app(settings)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, settings.webhook_host, settings.webhook_port)
    await site.start()
    logging.info('Webhook server started on %s:%s', settings.webhook_host, settings.webhook_port)
    while True:
        await asyncio.sleep(3600)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    asyncio.run(_main())
