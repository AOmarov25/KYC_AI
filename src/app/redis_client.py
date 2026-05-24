"""Redis client for admin auth etc. Set from main before polling."""
from redis.asyncio import Redis

redis: Redis | None = None
