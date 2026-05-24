"""Unified entrypoint for the new src/kycai stack.

This replaces legacy app.main bootstrap and starts the Telegram bot from
`kycai.telegram.bot`.
"""

from kycai.telegram.bot import main

if __name__ == "__main__":
    main()
