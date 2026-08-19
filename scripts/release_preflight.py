"""Run the release configuration and Compose syntax preflight."""

from __future__ import annotations

import argparse
import subprocess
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


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-file", action="append", default=[])
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--project-name")
    return parser.parse_args()


def main() -> int:
    args = _args()
    try:
        validate_release_settings()
    except ReleaseConfigError as exc:
        print(f"RELEASE_PREFLIGHT_FAILED: {exc}")
        return 2
    if args.compose_file:
        command = ["docker", "compose"]
        if args.project_name:
            command.extend(["-p", args.project_name])
        if args.env_file:
            command.extend(["--env-file", str(args.env_file.resolve())])
        for compose_file in args.compose_file:
            command.extend(["-f", str(Path(compose_file).resolve())])
        command.extend(["config", "--quiet"])
        result = subprocess.run(command, capture_output=True, check=False)
        if result.returncode != 0:
            print("RELEASE_PREFLIGHT_FAILED: docker compose configuration is invalid")
            return 2
    print(f"RELEASE_PREFLIGHT_OK: {RELEASE_CONFIG_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
