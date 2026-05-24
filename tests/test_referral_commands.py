from kycai.telegram.referral_commands import _format_referral_message, create_referral_router


def test_referral_router_created() -> None:
    router = create_referral_router()
    assert router.name == "referral"


def test_format_referral_message_contains_counters() -> None:
    text = _format_referral_message("ABC123", pending=2, qualified=1, reward_days_total=10)
    assert "ABC123" in text
    assert "Pending" in text
    assert "Qualified" in text
    assert "10" in text
