"""Tools sub-package — search, voice, sandbox; all gated by plan."""

from kycai.config.plans import get_plan


class FeatureNotAvailableError(Exception):
    """Raised when a feature is not available in the user's plan."""


def check_feature(plan: str, feature: str) -> None:
    """Raise FeatureNotAvailableError if *feature* is disabled for *plan*.

    Also raises for unknown features (defence against typos).
    """
    cfg = get_plan(plan)
    if feature not in cfg:
        raise FeatureNotAvailableError(
            f"Unknown feature {feature!r}. Known features: {sorted(cfg.keys())}"
        )
    if not cfg[feature]:
        raise FeatureNotAvailableError(
            f"Feature {feature!r} is not available in the {plan!r} plan."
        )


__all__ = [
    "FeatureNotAvailableError",
    "check_feature",
]
