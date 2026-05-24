from kycai.telegram.info_commands import create_info_router


def test_info_router_created():
    router = create_info_router()
    assert router.name == "info"
