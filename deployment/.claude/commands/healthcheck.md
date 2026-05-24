---
name: healthcheck
description: Быстрая проверка всех компонентов KycAI (Alex1 + Alex2)
---

Проверь здоровье всех сервисов:

```bash
#!/bin/bash
MASTER_KEY=$(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env 2>/dev/null | cut -d= -f2)

echo "=== Alex1 containers ==="
docker ps --filter "name=kyc-" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

echo ""
echo "=== Alex1 endpoints ==="
for svc in "Reasoning:8001" "Coder:8002" "LiteLLM:4000"; do
    NAME="${svc%:*}"
    PORT="${svc#*:}"
    STATUS=$(curl -fsS -o /dev/null -w "%{http_code}" --max-time 5 "http://localhost:$PORT/health" 2>/dev/null || echo "FAIL")
    [[ "$STATUS" == "200" ]] && echo "  ✅ $NAME ($PORT): OK" || echo "  ❌ $NAME ($PORT): $STATUS"
done

# LiteLLM health/readiness (более детальный)
echo ""
echo "=== LiteLLM readiness ==="
curl -sS http://localhost:4000/health/readiness 2>/dev/null | jq .

echo ""
echo "=== Alex2 endpoint (через private link) ==="
STATUS=$(curl -fsS -o /dev/null -w "%{http_code}" --max-time 5 "http://10.200.0.2:8003/health" 2>/dev/null || echo "FAIL")
[[ "$STATUS" == "200" ]] && echo "  ✅ Chat (8003): OK" || echo "  ❌ Chat (8003): $STATUS"

# Alex2 container state
echo ""
echo "=== Alex2 state ==="
ssh alex2 "docker ps --filter 'name=kyc-' --format 'table {{.Names}}\t{{.Status}}'" 2>/dev/null || echo "SSH to alex2 failed"

echo ""
echo "=== GPU usage (Alex1) ==="
nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader

echo ""
echo "=== VRAM (Alex2) ==="
ssh alex2 "rocm-smi --showmeminfo vram" 2>/dev/null | head -20

echo ""
echo "=== Disk usage ==="
df -h /data/models /

echo ""
echo "=== LiteLLM models ==="
if [[ -n "$MASTER_KEY" ]]; then
    curl -sS http://localhost:4000/v1/models \
        -H "Authorization: Bearer $MASTER_KEY" 2>/dev/null | jq '.data[].id'
fi

echo ""
echo "=== Recent LiteLLM routes ==="
docker logs kyc-litellm --tail 20 2>/dev/null | grep -E 'route|error' | tail -5
```

Если что-то красное — посмотри логи:
- `docker logs kyc-vllm-reasoning --tail 50`
- `docker logs kyc-vllm-coder --tail 50`
- `docker logs kyc-litellm --tail 50`
- `ssh alex2 "docker logs kyc-llamacpp-chat --tail 50"`
