from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import aiohttp


@dataclass
class KycCodeResponse:
    code: str
    code_id: str
    max_uses: int
    expires_at: datetime | None


class KycApiClient:
    def __init__(self, base_url: str, secret: str, max_uses: int, days: int, proxy_url: str | None = None):
        self._base_url = base_url.rstrip('/')
        self._secret = secret
        self._max_uses = max_uses
        self._days = days
        self._proxy_url = proxy_url

    async def create_code(self, referral_code: str | None = None) -> KycCodeResponse:
        url = f'{self._base_url}/api/v1/admin/codes/new'
        params = {
            'secret': self._secret,
            'max_uses': str(self._max_uses),
            'days': str(self._days),
        }
        if referral_code:
            params['referral_code'] = referral_code
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params, proxy=self._proxy_url) as resp:
                payload = await resp.json()
                if resp.status >= 400:
                    raise RuntimeError(f'KYC API error {resp.status}: {payload}')

        expires_at_raw = payload.get('expires_at')
        expires_at = None
        if expires_at_raw:
            expires_at = datetime.fromisoformat(expires_at_raw.replace('Z', '+00:00'))

        return KycCodeResponse(
            code=payload['code'],
            code_id=payload['code_id'],
            max_uses=int(payload['max_uses']),
            expires_at=expires_at,
        )

    async def validate_referral(self, referral_code: str) -> bool:
        """Preflight-check a referral code against the main bot.

        Returns True when the main bot recognises the code, False
        when it doesn't, and re-raises on transport / 5xx errors so
        the caller can surface "service unavailable" rather than
        silently accepting unknown codes.
        """
        url = f'{self._base_url}/api/v1/admin/referrals/validate'
        params = {'secret': self._secret, 'code': referral_code}
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params, proxy=self._proxy_url) as resp:
                payload = await resp.json()
                if resp.status >= 500:
                    raise RuntimeError(f'KYC API error {resp.status}: {payload}')
                if resp.status >= 400:
                    return False
        return bool(payload.get('exists'))
