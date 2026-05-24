# Runbook — SearXNG down

**Alert**: `SearXNGDown` (Prometheus rule in [prometheus/rules/phase_5_3_web_search.yml](../../../prometheus/rules/phase_5_3_web_search.yml))

## Blast radius

- `/ask` and `/search` calls still succeed — provider chain falls through
  to Brave → DDG → Tavily. Latency rises; coverage drops (no multi-engine
  aggregation).
- `/code` largely unaffected (router heuristic sets coding queries to
  `likely_no`; tool calls rarely fire).
- Dashboards: `kycai_search_provider_wins_total` should show `brave`
  or `ddg` where `searxng:*` used to dominate.

## Quick checks

```bash
# 1. Container state
docker compose ps searxng

# 2. Recent logs (look for panics, DNS errors, Valkey unreachable)
docker compose logs --tail=100 searxng

# 3. Direct health probe
curl -sS 'http://127.0.0.1:8888/search?q=test&format=json' | jq '.results | length'
#    >= 3  → healthy, false alarm
#    0     → engines timing out (see "DNS sinkhole" below)
#    curl fails → container down

# 4. Valkey dependency
docker compose ps valkey
docker exec kyc-valkey valkey-cli ping
```

## Common causes + fixes

### 1. Engines time out, results=0

Host systemd-resolved sinkholes public DNS into TEST-NET-2 (198.18.0.0/15).
The compose file sets `dns: [1.1.1.1, 8.8.8.8]` to bypass — verify still
present:

```bash
docker inspect kyc-searxng --format '{{.HostConfig.Dns}}'
# expect: [1.1.1.1 8.8.8.8]
```

If absent (someone edited compose), restore via `git log -p docker-compose.yml`.

### 2. Valkey unhealthy → SearXNG OOMs on cache writes

```bash
docker compose logs --tail=50 valkey
docker compose restart valkey
# wait 5 s
docker compose restart searxng
```

### 3. Image tag incompatible with mounted `settings.yml`

If you just bumped `searxng/searxng:<new-tag>` in compose, upstream may
have renamed a setting key. Check:

```bash
docker compose logs searxng 2>&1 | grep -i 'unknown setting\|yaml error'
```

Roll back the tag, open an issue, move to the previous known-good tag.

### 4. Capabilities over-hardened

If you tightened `cap_drop` beyond our set `{CHOWN, SETGID, SETUID, DAC_OVERRIDE}`
and the entrypoint's volume chown fails, boot hangs silently.

```bash
docker inspect kyc-searxng --format '{{.HostConfig.CapDrop}} / {{.HostConfig.CapAdd}}'
```

Restore the four-cap baseline in compose.

## Graceful degradation

If SearXNG stays down >1h and the fallback latency is hurting, consider
temporarily reordering providers so Brave runs first:

```bash
# In .env
SEARCH_PROVIDER_ORDER=brave,searxng,ddg,tavily

# Restart telegram-bot to pick up the env change
docker compose restart telegram-bot
```

Revert once SearXNG is restored; Brave charges per-query above 2000/mo.

## Escalation

If none of the above resolves within 30 min:
- Ping the search-infra owner in `#kycai-ops`
- Capture `docker compose logs searxng > /tmp/searxng-down-$(date +%s).log`
- Create incident in the tracker, attach log + timeline
