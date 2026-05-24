"""Database layer: engine, session, models, Redis pool."""

from kycai.db.base import Base
from kycai.db.models import (
    AccessStatus,
    Embedding,
    ModelPreference,
    Referral,
    ReferralReward,
    ReferralStatus,
    User,
    UserReferralCode,
    UserAccess,
    UserPlan,
    UserProfile,
    UserRole,
    UserSettings,
)
from kycai.db.redis import check_redis, close_redis, init_redis
from kycai.db.session import (
    check_postgres,
    close_db,
    get_session,
    init_db,
)

__all__ = [
    # models
    "AccessStatus",
    # base
    "Base",
    "Embedding",
    "ModelPreference",
    "Referral",
    "ReferralReward",
    "ReferralStatus",
    "User",
    "UserReferralCode",
    "UserAccess",
    "UserPlan",
    "UserProfile",
    "UserRole",
    "UserSettings",
    # session helpers
    "check_postgres",
    # redis helpers
    "check_redis",
    "close_db",
    "close_redis",
    "get_session",
    "init_db",
    "init_redis",
]
