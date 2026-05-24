from pathlib import Path

from kycai.zeroclaw.dependency_cache import DependencyCache


def test_put_get_and_sha(tmp_path: Path) -> None:
    cache = DependencyCache(str(tmp_path), max_bytes=1024)
    blob = b"wheel-content"
    pooled = cache.put_bytes(manager="pip", package_ref="requests==2.32.0", content=blob)
    assert pooled.exists()
    fetched = cache.get_path(manager="pip", package_ref="requests==2.32.0")
    assert fetched is not None
    assert fetched.read_bytes() == blob


def test_traversal_sanitized(tmp_path: Path) -> None:
    cache = DependencyCache(str(tmp_path), max_bytes=1024)
    cache.put_bytes(manager="npm", package_ref="../../etc/passwd", content=b"x")
    assert (tmp_path / "index" / "npm").exists()


def test_cleanup_lru(tmp_path: Path) -> None:
    cache = DependencyCache(str(tmp_path), max_bytes=5)
    cache.put_bytes(manager="pip", package_ref="a", content=b"1234")
    cache.put_bytes(manager="pip", package_ref="b", content=b"5678")
    removed = cache.cleanup_lru()
    assert removed >= 1
