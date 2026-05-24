#!/bin/sh
# kyc-tor entrypoint — renders /etc/tor/torrc from
# /etc/tor/torrc.template at container start, substituting any
# ``__VARNAME__`` placeholders with values from the environment.
#
# Currently used placeholders (all optional — no-op if env var unset):
#   __SOCKS5_PASSWORD__ — Tor's outgoing Socks5ProxyPassword auth,
#                         when an upstream SOCKS5 chain is needed.
#                         Phase 27 C6 dropped this in favour of running
#                         Tor directly on Alex2's clean ISP, but the
#                         substitution path stays for future use.

set -eu

TEMPLATE=/etc/tor/torrc.template
RENDERED=/etc/tor/torrc

if [ ! -f "$TEMPLATE" ]; then
    echo "kyc-tor entrypoint: $TEMPLATE missing — using existing torrc as-is"
else
    : "${TOR_SOCKS5_PASSWORD:=}"
    sed "s|__SOCKS5_PASSWORD__|${TOR_SOCKS5_PASSWORD}|g" \
        "$TEMPLATE" > "$RENDERED"
    chmod 644 "$RENDERED"
fi

exec "$@"
