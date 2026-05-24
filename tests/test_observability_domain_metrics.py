from kycai.observability import metrics


def test_telegram_metric_helpers_no_crash() -> None:
    metrics.observe_telegram_handler(
        handler="h",
        update_type="Message",
        status="ok",
        latency_ms=12.5,
    )
    metrics.observe_telegram_handler_error(
        handler="h",
        update_type="Message",
        error_type="ValueError",
    )


def test_zeroclaw_metric_helpers_no_crash() -> None:
    metrics.observe_zeroclaw_operation(operation="provision", status="ok", latency_ms=42.0)
    metrics.observe_zeroclaw_error(operation="provision", error_type="RuntimeError")
