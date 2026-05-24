# Third-Party Licenses

This directory aggregates the license terms of third-party models and
components KYCai redistributes or interacts with in a way that requires
attribution. Each file is a verbatim copy of the upstream license text
plus a short header that names the component and how KYCai uses it.

## Current files

| File                                       | Component                               | KYCai usage                                                                 |
|--------------------------------------------|-----------------------------------------|-----------------------------------------------------------------------------|
| [KATANEMO_COMMUNITY_LICENSE.md][kat]       | Arch-Router-1.5B (`katanemo/Arch-Router-1.5B`) | Routing classifier served as `kus-router` via vLLM (Phase B.0 onwards). Operator holds a separate commercial license from DigitalOcean; the Community License text is retained per §3.b.iii ("Notice text file"). |

[kat]: ./KATANEMO_COMMUNITY_LICENSE.md

## Attribution ("Built with DigitalOcean")

Per §3.b.i(B) of the Katanemo Community License, any product
redistributing or integrating Katanemo Materials must prominently
display **"Built with DigitalOcean"** on a related website, UI,
blogpost, about page, or product documentation.

KYCai surfaces this attribution in:

- the Telegram `/help` command footer (`src/kycai/telegram/info_commands.py`),
- the onboarding README footer (`docs/onboarding/README.md`),
- the vLLM Compose service comments (`docker-compose.models.v2.yml` at
  the `vllm-router` service definition).

If you add a new user-visible surface that is powered by Arch-Router's
decisions, include the same attribution string there as well.
