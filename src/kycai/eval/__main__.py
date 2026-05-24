"""Entry point — ``python -m kycai.eval`` runs the full golden-dataset sweep."""

from __future__ import annotations

import sys

from kycai.eval.runner import main

if __name__ == "__main__":
    sys.exit(main())
