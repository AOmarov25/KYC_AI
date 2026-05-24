# tests/test_enterprise_plan.py
from kycai.config.plans import PLANS, get_plan


def test_enterprise_plan_exists():
    assert "enterprise" in PLANS


def test_enterprise_plan_unlimited():
    p = get_plan("enterprise")
    assert p["rpd"] == 0  # unlimited
    assert p["rpm"] == 0  # unlimited
    assert p["tpd"] == 0  # unlimited
    assert p["can_use_coder"] is True
    assert p["rag"] is True
    assert p["voice"] is True
    assert p["sandbox"] is True
    assert p["max_history_messages"] == 500
