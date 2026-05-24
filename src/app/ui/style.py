APP_NAME = "<b>KycAI</b>"


def layout(title: str, body: str = ""):
    return (
        f"{APP_NAME}\n"
        f"────────────\n\n"
        f"<b>{title}</b>\n\n"
        f"{body}"
    )