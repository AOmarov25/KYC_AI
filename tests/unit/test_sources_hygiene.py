"""Phase 5.5 Bug B — Sources block must not contain search-engine URLs
or tracking params.
"""

from __future__ import annotations

import pytest

from kycai.agents.agent_loop import _is_search_url, _strip_tracking


@pytest.mark.parametrize(
    "url",
    [
        "https://wap.yandex.com/search?text=cinemas+kazan",
        "https://yandex.com/search?text=foo",
        "https://www.google.com/search?q=test",
        "https://duckduckgo.com/?q=phase+5+5",
        "https://duckduckgo.com/html?q=foo",
        "https://www.bing.com/search?q=news",
        "https://search.yahoo.com/search?p=phase+5",
    ],
)
def test_search_urls_classified_as_search(url: str) -> None:
    assert _is_search_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://en.wikipedia.org/wiki/Kazan",
        "https://coinmarketcap.com/currencies/bitcoin/",
        "https://yandex.ru/pogoda/kazan",  # content page on yandex, not /search
        "https://www.coingecko.com/en/coins/ethereum",
        "https://github.com/anthropics/anthropic-sdk-python",
        "https://www.gismeteo.ru/weather-kazan-4364/",
    ],
)
def test_content_urls_classified_as_content(url: str) -> None:
    assert _is_search_url(url) is False


@pytest.mark.parametrize(
    "raw, expected",
    [
        (
            "https://example.com/page?utm_source=email&utm_campaign=q4&id=42",
            "https://example.com/page?id=42",
        ),
        (
            "https://site.com/x?fbclid=abc&gclid=xyz&yclid=w",
            "https://site.com/x",
        ),
        (
            "https://site.com/x?a=1&b=2",
            "https://site.com/x?a=1&b=2",
        ),
        (
            "https://site.com/noquery",
            "https://site.com/noquery",
        ),
        (
            "https://site.com/x?utm_medium=cpc&mc_eid=zzz",
            "https://site.com/x",
        ),
    ],
)
def test_tracking_stripped(raw: str, expected: str) -> None:
    assert _strip_tracking(raw) == expected
