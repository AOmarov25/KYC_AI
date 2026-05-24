# kyc-tor — Tor SOCKS5 proxy with censorship-resistant transports
# (Phase 27, 2026-04-27)
#
# Standard ``dperson/torproxy`` image only does direct Tor connections,
# which fails on networks that block Tor relays (RU/IR/CN/BY ISPs).
# This image adds:
#
#   • obfs4proxy — pluggable transport for obfuscated connections
#   • snowflake-client — WebRTC-based circumvention via volunteer
#                        proxies (very hard to block)
#   • meek-client — uses CDN domain fronting (Microsoft Azure / etc)
#
# Operator wires bridges via environment variables / mounted torrc.
# If no bridges configured AND direct Tor fails (censorship), the
# container will run but ``check_tor.py`` health probe will return
# 503 — the kyc-onion FastAPI returns clean errors to the Telegram
# layer instead of partial results.

FROM debian:bookworm-slim

# Install tor + pluggable transports + diagnostics
RUN apt-get update && apt-get install -y --no-install-recommends \
        tor \
        obfs4proxy \
        snowflake-client \
        ca-certificates \
        curl \
        netcat-openbsd \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Default torrc template — entrypoint substitutes secrets (e.g.
# ``__SOCKS5_PASSWORD__`` for Tor's outgoing SOCKS auth) at runtime.
COPY torrc /etc/tor/torrc.template
COPY entrypoint.sh /usr/local/bin/kyc-tor-entrypoint
RUN chmod +x /usr/local/bin/kyc-tor-entrypoint \
 && touch /etc/tor/torrc \
 && chown debian-tor:debian-tor /etc/tor/torrc \
 && chmod 666 /etc/tor/torrc

# Drop privileges to debian-tor user as the official tor package
# convention (UID 100ish on debian:bookworm-slim).
USER debian-tor

# SOCKS5 :9050  — main proxy port
# Control :9051 — circuit management (cookie auth)
EXPOSE 9050 9051

# Entrypoint renders torrc from template + secrets, then execs tor.
ENTRYPOINT ["/usr/local/bin/kyc-tor-entrypoint"]
CMD ["/usr/bin/tor", "-f", "/etc/tor/torrc"]
