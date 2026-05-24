---
name: deploy-alex2
description: Bootstrap + запуск Chat на Alex2 через SSH (Phase 5)
---

Разверни Chat на Alex2 (ROCm) через SSH.

# Phase 5 — Deploy Alex2

## Предусловия
- [ ] SSH работает: `ssh -o ConnectTimeout=5 alex2 hostname`
- [ ] GGUF файл скопирован: `ssh alex2 "ls -lah /data/kyc/models/gguf/*.gguf"`
- [ ] ROCm работает: `ssh alex2 "rocminfo | grep gfx1100"`
- [ ] Bundle на Alex2: `ssh alex2 "ls ~/kycai-deployment/alex2/"`

## Выполнение

```bash
# 1. Build llama.cpp (20-40 мин, в tmux!)
ssh alex2 "tmux new -d -s llamacpp-build"
ssh alex2 "tmux send -t llamacpp-build 'cd ~/kycai-deployment/alex2 && docker compose -f docker-compose.alex2.yml build 2>&1 | tee ~/build.log' Enter"

# 2. Следи за прогрессом (каждые 5-10 мин)
ssh alex2 "tail -30 ~/build.log"

# 3. Когда image готов:
ssh alex2 "docker images | grep kycai/llamacpp-rocm"

# 4. Smoke test бинарника
ssh alex2 "docker run --rm kycai/llamacpp-rocm:latest /workspace/llama.cpp/build/bin/llama-cli --version"

# 5. Старт
ssh alex2 "cd ~/kycai-deployment/alex2 && docker compose -f docker-compose.alex2.yml up -d"

# 6. Логи
ssh alex2 "docker logs -f kyc-llamacpp-chat 2>&1" | head -60
# Ctrl+C когда увидишь "HTTP server listening on http://0.0.0.0:8003"

# 7. Health локально
ssh alex2 "curl -fsS http://localhost:8003/health && echo OK"

# 8. Health с Alex1 через private link
curl -fsS http://10.200.0.2:8003/health && echo "Alex2 reachable from Alex1"

# 9. Inference test
ssh alex2 "curl -sS -X POST http://localhost:8003/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{\"model\":\"kus-chat\",\"messages\":[{\"role\":\"user\",\"content\":\"Say hi\"}],\"max_tokens\":16}' | jq .choices[0].message.content"

# 10. VRAM check
ssh alex2 "rocm-smi --showmeminfo vram"
# Should be ~20 GB used
```

## Критерий приёмки
- Docker image `kycai/llamacpp-rocm:latest` собран
- `curl http://10.200.0.2:8003/health` с Alex1 работает
- Inference test возвращает ответ
- `rocm-smi` показывает ~20 GB VRAM used

## Troubleshooting

| Error | Fix |
|-------|-----|
| build: "No space" | `ssh alex2 "docker system prune -af"` |
| "hipcc not found" | Попробуй другой base: `rocm/pytorch:rocm7.2.0_ubuntu24.04_py3.12_pytorch_release_2.9.1` |
| "failed to init HIP" | Проверь env `HSA_OVERRIDE_GFX_VERSION=11.0.0` |
| Connection refused 10.200.0.2:8003 | `ssh alex2 "sudo ufw allow from 10.200.0.1 to any port 8003"` |
| "GGUF model not found" | Проверь путь в compose совпадает с `ls /data/kyc/models/gguf/` |

Показывай мне результат каждого шага.
