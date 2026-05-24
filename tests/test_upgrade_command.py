from kycai.telegram.subscription import create_subscription_router


def test_subscription_router_created():
    router = create_subscription_router()
    assert router.name == "subscription"
