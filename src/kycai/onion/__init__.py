"""Phase 27 — Darknet OSINT via /onionKyc Telegram command.

Tier-gated (Max Enterprise + admin) wrapper around the kyc-onion
container, which itself bundles vendored OnionClaw (JacobJandon) +
TorBot (DedSecInside) running through a kyc-tor SOCKS5 proxy.

Public surface (used by ``kycai.telegram.onion_commands``):

  • :class:`OnionKycClient` — async HTTP client to ``http://kyc-onion:8090``
  • :func:`is_hard_blocked` — content-policy gate (CSAM / hitman regex)
  • :func:`detect_onion_intent` — trigger-word detector for the /ask
    flow (suggests /onionKyc instead of running darknet ops in the
    main agent loop).

Architecture
------------

  Telegram /onionKyc                                       (this layer)
        ↓ tier gate + confirmation FSM
  kycai.onion.client.OnionKycClient
        ↓ HTTP POST (internal docker network)
  kyc-onion :8090 (FastAPI shim)
        ↓ subprocess / Python import
  /opt/onionclaw/  (vendored)  +  /opt/torbot/  (vendored)
        ↓ requests[socks] / stem
  kyc-tor :9050 (SOCKS5)
        ↓
  Tor network → .onion services
"""

from __future__ import annotations
