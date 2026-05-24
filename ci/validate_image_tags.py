from __future__ import annotations

import re
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text()
images = re.findall(r"image:\s*([^\n]+)", text)
violations = [img.strip() for img in images if (":latest" in img or ":main-latest" in img)]
if violations:
    print("Disallowed floating image tags:")
    for v in violations:
        print(f" - {v}")
    raise SystemExit(1)
print("ok: all image tags are pinned")
