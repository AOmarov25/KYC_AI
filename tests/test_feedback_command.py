from kycai.telegram.feedback import create_feedback_router


def test_feedback_router_created():
    router = create_feedback_router()
    assert router.name == "feedback"
