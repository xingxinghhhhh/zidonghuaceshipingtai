"""Validate the explicitly injected private release configuration."""

from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    from backend.app.release import (
        RELEASE_CONFIG_VERSION,
        ReleaseConfigError,
        validate_release_settings,
    )
except ModuleNotFoundError:  # pragma: no cover - package import convenience
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.app.release import (
        RELEASE_CONFIG_VERSION,
        ReleaseConfigError,
        validate_release_settings,
    )


def main() -> int:
    try:
        validate_release_settings()
    except ReleaseConfigError as exc:
        print(f"RELEASE_CONFIG_INVALID: {exc}")
        return 2
    print(json.dumps({"status": "passed", "config_contract": RELEASE_CONFIG_VERSION}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
