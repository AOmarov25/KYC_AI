---
name: warmup
description: Прогрев всех 3 LLM (после рестарта или первого старта)
---

Прогрей все модели первыми запросами (JIT kernels, KV cache init).

```bash
MASTER_KEY=$(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)

# --- Direct endpoints (обход LiteLLM) ---

echo "=== Warming Reasoning (Alex1 NVFP4) ==="
curl -sS -X POST http://localhost:8001/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kus-reasoning",
    "messages": [{"role": "user", "content": "2+2=?"}],
    "max_tokens": 32,
    "temperature": 1.0,
    "top_p": 0.95,
    "extra_body": {
      "top_k": 20,
      "chat_template_kwargs": {"enable_thinking": true}
    }
  }' | jq '.choices[0].message.content'

echo ""
echo "=== Warming Coder (Alex1 FP8) ==="
curl -sS -X POST http://localhost:8002/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kus-coder",
    "messages": [{"role": "user", "content": "print hello world in python"}],
    "max_tokens": 32,
    "temperature": 0.7,
    "top_p": 0.8
  }' | jq '.choices[0].message.content'

echo ""
echo "=== Warming Chat (Alex2 llama.cpp) ==="
curl -sS -X POST http://10.200.0.2:8003/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "kus-chat",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 16,
    "temperature": 0.7
  }' | jq '.choices[0].message.content'

echo ""
echo "=== Through LiteLLM (full stack) ==="
for q in "Привет!" "Докажи что 1+1=2" "fix bug: \`\`\`py\ndef f(): return 1/0\n\`\`\`"; do
    echo "Q: $q"
    curl -sS -X POST http://localhost:4000/v1/chat/completions \
      -H "Authorization: Bearer $MASTER_KEY" \
      -H "Content-Type: application/json" \
      -d "{\"model\":\"kycai\",\"messages\":[{\"role\":\"user\",\"content\":\"$q\"}],\"max_tokens\":128}" | \
      jq '{model: .model, content: (.choices[0].message.content | .[:150])}'
    echo ""
done

echo "=== Route decisions ==="
docker logs kyc-litellm --tail 5 2>/dev/null | grep '"event": "route"'
```

## Ожидаемое поведение после warmup

| Endpoint | TTFT (1-й запрос) | TTFT (2-й) | Steady |
|----------|-------------------|------------|--------|
| Reasoning | 15-30s (CUDA graphs) | 1-3s | ~150 tok/s |
| Coder | 10-20s | 1-2s | ~90 tok/s |
| Chat | 5-10s | <1s | ~100 tok/s |

Если TTFT >60s даже на 2-м запросе — что-то не так. Смотри логи.
