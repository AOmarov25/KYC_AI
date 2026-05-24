# Incident: Model hallucination / weird outputs / sudden quality drop

## Symptom

- Users report nonsensical answers, repetitive output, gibberish, wrong language,
  or reasoning chain that trails off into unrelated text.
- Automated eval (if any) shows quality score drop.
- No crash, no 500 — model is "happy", just wrong.

## Why this is hard

Unlike latency or OOM, there is no single metric that screams "hallucinating".
Sources of sudden quality drop, in rough order of likelihood:

1. **Sampling config drift** — someone bumped `temperature` or `top_p` in
   litellm-config.yaml or sampling.py without matching the model card.
2. **Model file corruption** — bad disk or half-downloaded weights.
3. **Wrong chat template** — `enable_thinking` / `preserve_thinking` flipped.
4. **Wrong model loaded** — pulled an updated revision; auto-resolve on a
   model path changed the weights under us.
5. **KV cache dtype mismatch** — `--kv-cache-dtype fp8` on a model that doesn't
   support it can give garbled output long before it OOMs.

## Diagnosis

```bash
# 1. What's the current effective sampling? Compare to pyproject-documented:
docker exec kyc-litellm-proxy-1 cat /app/config.yaml | grep -A6 "model_name: kus-"

# 2. What model is actually loaded? (check by id on /v1/models)
curl -s http://localhost:4000/v1/models -H "Authorization: Bearer $(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)" \
  | python3 -c "import json,sys;[print(m['id'],m.get('created')) for m in json.load(sys.stdin)['data']]"

# 3. Model weights integrity (checksum expected vs actual)
docker run --rm -v kyc_hf_cache:/hf-cache alpine sh -c \
  "sha256sum /hf-cache/hub/models--sakamakismile--Huihui-Qwen3.6-35B-A3B-abliterated-NVFP4/blobs/* | head -5"
# Compare to snapshot from a known-good run — we store these in
# /data/models/backups/pre-refactor-20260419/ after QW-9

# 4. Chat template extras — is thinking correctly enabled for reasoning?
docker exec kyc-litellm-proxy-1 grep -A3 chat_template_kwargs /app/config.yaml

# 5. A/B test against a reference prompt
for MODEL in kus-chat kus-reasoning kus-coder; do
  curl -sS -X POST http://localhost:4000/v1/chat/completions \
    -H "Authorization: Bearer $(grep ^LITELLM_MASTER_KEY /data/projects/kyc/.env | cut -d= -f2)" \
    -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"What is the capital of France?\"}],\"max_tokens\":20,\"temperature\":0.1}" \
    | python3 -c "import json,sys;d=json.load(sys.stdin);print('$MODEL:', d['choices'][0]['message'].get('content') or d['choices'][0]['message'].get('reasoning_content',''))"
done
# Paris should be mentioned by all 3 at T=0.1. If one is wildly off — that's the culprit.
```

## Recovery

### Fast rollback (1 min)

If the problem appeared after a config edit, reset the LiteLLM config:

```bash
cd /data/projects/kyc
git log --oneline -10 litellm-config.yaml src/kycai/llm/sampling.py deployment/litellm/complexity_router.py
# Find the last-known-good commit, then:
git checkout <good-sha> -- litellm-config.yaml
docker compose up -d --force-recreate litellm-proxy
```

### Full rollback (slower, includes model weights)

Follow the procedure in `/data/models/backups/pre-refactor-20260419/ROLLBACK.md`
— that restores config AND triggers a re-prefetch if cache is bad.

### Scope-limited fixes

| Cause | Action |
|---|---|
| Bad sampling — too hot / cold | Restore `temperature/top_p` per `src/kycai/llm/sampling.py` (Qwen-official values). Recreate litellm-proxy. |
| `enable_thinking` flipped | Reasoning must have `enable_thinking: true`; chat must have `enable_thinking: false`. Fix in `litellm-config.yaml`, recreate proxy. |
| Corrupted weights | Delete `kyc_hf_cache` model dir → re-run `deployment/scripts/prefetch_models.py --only reasoning` (or the affected model) |
| Wrong model ID resolved | Pin to a specific revision in `docker-compose.models.v2.yml` commands — add `--revision <sha>` to the vllm serve args |
| Complexity router misrouting | Run `docker exec kyc-litellm-proxy-1 python3 /app/complexity_router.py` — 5/5 must pass. If they don't, revert `complexity_router.py`. |

## Verification that recovery worked

Run unit + integration test suite:

```bash
cd /data/projects/kyc
source /tmp/kyc-test-venv/bin/activate
pytest tests/unit/ -q                    # 65 cases, all must pass
RUN_INTEGRATION=1 pytest tests/integration/test_litellm_routing.py -q
```

Plus send the reference A/B prompt from §Diagnosis step 5.

## Post-mortem template

```markdown
# PM: Model quality drop YYYY-MM-DD

Detection: {user report|automated eval|test failure} — N reports over T minutes
Scope: {all models|specific tier}
Root cause: {config|weights|template|sampling|other}
Last-known-good commit: <sha>
Recovery: {fast rollback|scoped fix|full rollback}
Duration of degradation: HH:MM
Action items:
  [ ] automate sampling drift detection (compare config to pyproject canonical)
  [ ] store model-card parameter hash in CI
  [ ] user-facing disclaimer for abliterated variants (see CLAUDE.md Hard NOs)
```
