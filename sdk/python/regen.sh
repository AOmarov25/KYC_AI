#!/usr/bin/env bash
# Regenerate the KUSai Python SDK from the current /api/v1 OpenAPI spec.
#
# Assumes openapi-python-client is available via `uvx` (the repo's uv
# setup covers this). Runs from anywhere — all paths are anchored to
# the repo root.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SDK_DIR="$REPO_ROOT/sdk/python/kusai-python"
SPEC_FILE="$(mktemp /tmp/kusai-openapi-XXXXXX.json)"
CONFIG_FILE="$(mktemp /tmp/kusai-sdk-config-XXXXXX.yml)"

trap 'rm -f "$SPEC_FILE" "$CONFIG_FILE"' EXIT

# 1. Dump the /api/v1 spec with a SDK-friendly title.
cd "$REPO_ROOT"
uv run --python 3.14 --with-editable '.[dev]' \
    --with structlog --with prometheus-client --with ddgs \
    --with 'httpx[http2]' --with aiohttp_socks --with trafilatura \
    python3 - <<PYEOF
import json
from kycai.main import create_app
app = create_app()
spec = app.openapi()
spec['info']['title'] = 'KUSai API'
spec['info']['version'] = 'v1'
spec['paths'] = {p: ops for p, ops in spec['paths'].items() if p.startswith('/api/v1')}
with open("$SPEC_FILE", 'w') as f:
    json.dump(spec, f, indent=2)
print(f'wrote {len(spec["paths"])} /api/v1 paths to $SPEC_FILE')
PYEOF

# 2. Config override — project + package names.
cat > "$CONFIG_FILE" <<YAMLEOF
project_name_override: "kusai-python"
package_name_override: "kusai"
use_path_prefixes_for_title_model_names: false
YAMLEOF

# 3. Wipe old SDK tree and regenerate.
rm -rf "$SDK_DIR"
cd "$REPO_ROOT/sdk/python"
uvx --python 3.13 openapi-python-client generate \
    --path "$SPEC_FILE" \
    --config "$CONFIG_FILE" \
    --meta setup \
    --overwrite

# 4. Post-processing fixups.
#    (a) `from __future__ import annotations` on every .py.
#    (b) `except A, B:` → `except (A, B):` (openapi-python-client 0.28.3 bug).
cd "$SDK_DIR"
find kusai -name '*.py' | while read -r f; do
    if ! grep -q 'from __future__ import annotations' "$f"; then
        { echo 'from __future__ import annotations'; echo ''; cat "$f"; } > "$f.tmp"
        mv "$f.tmp" "$f"
    fi
done
find kusai -name '*.py' -exec sed -i \
    's/except TypeError, ValueError, AttributeError, KeyError:/except (TypeError, ValueError, AttributeError, KeyError):/g' {} \;

# 5. Re-wrap the entry __init__.py with the KUSai quickstart docstring.
cat > kusai/__init__.py <<'PYEOF'
"""KUSai Python SDK — generated from the /api/v1 OpenAPI spec.

Quick start
-----------

    >>> from kusai import AuthenticatedClient
    >>> from kusai.api.vault_notes import (
    ...     list_notes_api_v1_notes_get as list_notes,
    ... )
    >>> client = AuthenticatedClient(
    ...     base_url="https://api.kusai.ai",
    ...     token="ck_live_...",  # from POST /api/v1/api-keys
    ... )
    >>> notes = list_notes.sync(client=client)
    >>> for n in notes.notes:
    ...     print(n.title)

Every operation module exposes four callables:
``sync`` / ``sync_detailed`` for blocking use, ``asyncio`` /
``asyncio_detailed`` for ``async def`` callers. ``_detailed`` variants
return the full httpx Response (status code + headers + parsed body);
the non-detailed ones return just the parsed body.
"""

from __future__ import annotations

from .client import AuthenticatedClient, Client

__version__ = "0.1.0"

__all__ = (
    "AuthenticatedClient",
    "Client",
    "__version__",
)
PYEOF

echo "OK: SDK regenerated at $SDK_DIR"
