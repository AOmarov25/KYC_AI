"""Integration: vLLM endpoints are reachable + healthy + serve inference.

Runs against the live Alex1 stack via the kus-internal network. We reach vllm
services through litellm-proxy's DNS (so tests don't need host port binds).
"""

from __future__ import annotations

import subprocess

import pytest

pytestmark = pytest.mark.integration


def _exec_in_proxy(cmd: str) -> str:
    """Run `cmd` inside kyc-litellm-proxy-1 (it's on the kus-internal network)."""
    result = subprocess.run(
        ["docker", "exec", "kyc-litellm-proxy-1", "sh", "-c", cmd],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout + result.stderr


@pytest.mark.parametrize("host", ["vllm-reasoning:8000", "vllm-coder:8000"])
def test_vllm_health_via_internal_network(host):
    out = _exec_in_proxy(
        f'python3 -c "import urllib.request; '
        f"urllib.request.urlopen('http://{host}/health', timeout=10); print('OK')\""
    )
    assert "OK" in out, f"{host} unreachable: {out}"


@pytest.mark.parametrize("served_model", ["kus-reasoning", "kus-coder"])
def test_vllm_models_endpoint(served_model):
    host = "vllm-reasoning:8000" if served_model == "kus-reasoning" else "vllm-coder:8000"
    out = _exec_in_proxy(
        'python3 -c "'
        "import urllib.request, json; "
        f"r=urllib.request.urlopen('http://{host}/v1/models', timeout=10).read(); "
        "print(','.join(m['id'] for m in json.loads(r)['data']))\""
    )
    assert served_model in out, f"{host} didn't list {served_model}: {out}"


def test_prefix_caching_enabled_on_reasoning():
    """vllm-reasoning must have prefix caching ON after MTP decision (REFACTOR_AUDIT)."""
    out = _exec_in_proxy(
        'python3 -c "'
        "import urllib.request, re; "
        "r=urllib.request.urlopen('http://vllm-reasoning:8000/metrics', timeout=10).read().decode(); "
        "print('PREFIX_ON' if 'prefix_cache_queries_total' in r else 'PREFIX_OFF')\""
    )
    assert "PREFIX_ON" in out


def test_mtp_disabled_on_reasoning():
    """MTP should NOT be emitting metrics (measured 0% acceptance, disabled)."""
    out = _exec_in_proxy(
        'python3 -c "'
        "import urllib.request; "
        "r=urllib.request.urlopen('http://vllm-reasoning:8000/metrics', timeout=10).read().decode(); "
        "print('MTP_ON' if 'vllm:spec_decode_' in r else 'MTP_OFF')\""
    )
    assert "MTP_OFF" in out
