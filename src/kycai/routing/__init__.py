"""Auto-routing package for Phase 7C — bge-m3-zeroshot-driven model selection.

Intentionally minimal: importing this package must NOT transitively import
``auto_router_hook``. Reason: LiteLLM's callback loader
(``importlib.util.spec_from_file_location`` in
``litellm.proxy.types_utils.utils.get_instance_fn``) executes
``auto_router_hook.py`` without registering it in ``sys.modules`` under its
package-qualified name. When Stage-5 code inside that module later does
``from kycai.routing.model_registry import …``, Python falls back to
loading the parent package — and an eager ``from .auto_router_hook import …``
here would trigger a mid-flight re-entrant load of the still-executing
module body, raising either
``Duplicated timeseries in CollectorRegistry`` (Prometheus counters
re-registered) or ``cannot import name 'AutoRouterHook' … (unknown location)``
(class not yet defined).

All internal callers use submodule-qualified imports
(``from kycai.routing.auto_router_hook import …``,
``from kycai.routing.model_registry import …``) so the historical
package-level re-exports aren't load-bearing.
"""
