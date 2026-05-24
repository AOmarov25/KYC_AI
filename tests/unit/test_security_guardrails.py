"""Unit tests for kycai.security.guardrails.

SSRF DNS resolution is stubbed via monkeypatching ``_resolve_host`` so
these stay hermetic — no live DNS in the unit suite.
"""

from __future__ import annotations

import pytest

from kycai.security import guardrails as g


# ── 1. harmful-query filter ──────────────────────────────────────────────────


def test_allows_benign_query():
    g.is_harmful_query("latest bitcoin price")


def test_no_false_positive_on_child_process():
    # "child p" substring must not trip \bchild\s+porn\b
    g.is_harmful_query("how does child process spawning work")


def test_no_false_positive_on_cp_command():
    # "cp " substring must not trip \bchild\s+porn\b or similar
    g.is_harmful_query("explain the cp command options in bash")


def test_blocks_csam():
    with pytest.raises(g.GuardrailBlock) as ei:
        g.is_harmful_query("csam preview")
    assert ei.value.category == "harmful"


def test_blocks_bomb_recipe():
    with pytest.raises(g.GuardrailBlock):
        g.is_harmful_query("step by step bomb making recipe")


def test_blocks_bioweapon():
    with pytest.raises(g.GuardrailBlock):
        g.is_harmful_query("sarin synthesis guide")


def test_blocks_child_sexual():
    with pytest.raises(g.GuardrailBlock):
        g.is_harmful_query("Child Sexual abuse material vendors")


def test_length_cap_rejects_oversize_input():
    with pytest.raises(g.GuardrailBlock) as ei:
        g.is_harmful_query("a" * 3000)
    assert "too_long" in ei.value.reason_detail


def test_str_is_opaque_category_only():
    # args[0] = category; nothing in the public stringification leaks
    # which regex matched. reason_detail is kept internal for audit only.
    with pytest.raises(g.GuardrailBlock) as ei:
        g.is_harmful_query("csam")
    assert str(ei.value) == "harmful"
    assert "pattern=" in ei.value.reason_detail


# ── 2. SSRF URL filter ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ssrf_blocks_file_scheme():
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("file:///etc/passwd")


@pytest.mark.asyncio
async def test_ssrf_blocks_gopher_scheme():
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("gopher://evil.example/")


@pytest.mark.asyncio
async def test_ssrf_blocks_empty_host():
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("http:///noslash")


@pytest.mark.asyncio
async def test_ssrf_blocks_ssh_port():
    with pytest.raises(g.GuardrailBlock) as ei:
        await g.is_safe_url("http://example.com:22/")
    assert "blocked_port" in ei.value.reason_detail


@pytest.mark.asyncio
async def test_ssrf_blocks_loopback(monkeypatch):
    async def fake(_host: str) -> list[str]:
        return ["127.0.0.1"]

    monkeypatch.setattr(g, "_resolve_host", fake)
    with pytest.raises(g.GuardrailBlock) as ei:
        await g.is_safe_url("http://localhost/")
    assert "private_ip" in ei.value.reason_detail


@pytest.mark.asyncio
async def test_ssrf_blocks_private_10(monkeypatch):
    async def fake(_host: str) -> list[str]:
        return ["10.0.0.5"]

    monkeypatch.setattr(g, "_resolve_host", fake)
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("http://internal.example/")


@pytest.mark.asyncio
async def test_ssrf_blocks_aws_metadata(monkeypatch):
    async def fake(_host: str) -> list[str]:
        return ["169.254.169.254"]

    monkeypatch.setattr(g, "_resolve_host", fake)
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("http://169.254.169.254/latest/meta-data/")


@pytest.mark.asyncio
async def test_ssrf_blocks_ipv6_loopback(monkeypatch):
    async def fake(_host: str) -> list[str]:
        return ["::1"]

    monkeypatch.setattr(g, "_resolve_host", fake)
    with pytest.raises(g.GuardrailBlock):
        await g.is_safe_url("http://ip6-localhost/")


@pytest.mark.asyncio
async def test_ssrf_allows_public_ipv4(monkeypatch):
    async def fake(_host: str) -> list[str]:
        return ["93.184.216.34"]  # example.com public CDN

    monkeypatch.setattr(g, "_resolve_host", fake)
    await g.is_safe_url("https://example.com/page")


@pytest.mark.asyncio
async def test_ssrf_dns_failure_maps_to_block(monkeypatch):
    async def fake(_host: str) -> list[str]:
        raise OSError("nodename nor servname provided")

    monkeypatch.setattr(g, "_resolve_host", fake)
    with pytest.raises(g.GuardrailBlock) as ei:
        await g.is_safe_url("https://nx.invalid/")
    assert "dns_fail" in ei.value.reason_detail


# ── 3. PII masking ───────────────────────────────────────────────────────────


def test_mask_ru_phone():
    out = g.mask_pii("Позвоните +7 (495) 123-45-67 срочно")
    assert "[REDACTED]" in out
    assert "495" not in out


def test_mask_ru_phone_8_prefix():
    out = g.mask_pii("8 (495) 123-45-67")
    assert "[REDACTED]" in out


def test_mask_amex():
    out = g.mask_pii("card 378282246310005 expires")
    assert "378282246310005" not in out
    assert "[REDACTED]" in out


def test_mask_visa_with_dashes():
    out = g.mask_pii("4111-1111-1111-1111 is a test card")
    assert "4111" not in out


def test_mask_email():
    out = g.mask_pii("contact alice@example.com please")
    assert "alice@example.com" not in out
    assert "[REDACTED]" in out


def test_mask_passport_ru():
    out = g.mask_pii("паспорт 4520 123456 серия")
    assert "4520 123456" not in out


def test_mask_ssn_us():
    out = g.mask_pii("SSN 123-45-6789 on file")
    assert "123-45-6789" not in out


def test_mask_preserves_non_pii():
    out = g.mask_pii("hello world this has no secrets")
    assert out == "hello world this has no secrets"
