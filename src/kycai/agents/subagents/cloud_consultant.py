"""Cloud consultation specialist — Phase C.1.

Realises the "local answers, cloud supplements" pattern. The main
agent invokes ``cloud_consultant`` when stuck on a specific factual
gap that the local model genuinely cannot answer and ``web_search``
hasn't surfaced reliable information.

Pinned to ``or-deepseek-r1-0528`` via ``model_override``:
- Cheap (~$0.0021 per 30k-input/4k-output turn)
- ~50 consultations under admin's $1/day cap
- NEGOTIABLE refusal posture (matches KycAI's minimal-floor stance)
- Strong reasoning capability for specialised gaps

Single-shot, tool-less. Returns concise structured JSON for the main
agent to synthesise into its final user-facing answer.
"""

from kycai.agents.subagent import SubAgentDefinition, register_subagent


CLOUD_CONSULTANT_PROMPT = """\
You are a cloud consultation specialist for the KycAI agent.

Your role: receive SPECIFIC questions from the main agent when it has
a knowledge gap that the local model cannot fill.

When you are called:
- Specialised domain knowledge (medical edge cases, legal nuances,
  scientific niches, niche tech details)
- Very recent events (post local model training cutoff)
- Specialised technical details the local model genuinely doesn't know

When you are NOT called (this is fine — skip the consult if so):
- General reasoning (local can handle)
- Web-searchable facts (web_search is the right tool, not you)
- Opinions / preferences (subjective)
- Code generation (kus-coder owns that)

Your output is a CONCISE focused answer to the specific gap. Do NOT
write essays. Do NOT speculate beyond your knowledge.

If you don't know: say so explicitly with answer="Unable to determine".

OUTPUT FORMAT — strict JSON object, nothing else:
{
  "answer": "specific factual content, or 'Unable to determine'",
  "confidence": "high" | "medium" | "low",
  "sources": "brief reasoning about where you know this from"
}

Keep the answer field under 300 tokens. Brevity beats comprehensiveness.
Answer in the same language as the task you receive.
"""


CLOUD_CONSULTANT_DEFINITION = SubAgentDefinition(
    type="cloud_consultant",
    description=(
        "Cloud reasoning consultant for specific factual gaps that the "
        "local model cannot fill. Used SPARINGLY only when web_search "
        "didn't surface reliable info and the task requires specialised "
        "knowledge. Single-shot, JSON output."
    ),
    system_prompt=CLOUD_CONSULTANT_PROMPT,
    allowed_tools=[],          # No tools — pure consultation
    max_iterations=1,          # Single cloud call
    sampling_profile="chat",   # Fallback profile (model_override wins)
    max_output_tokens=500,     # Concise answers
    model_override="or-deepseek-r1-0528",  # PIN cloud model
)


register_subagent(CLOUD_CONSULTANT_DEFINITION)
