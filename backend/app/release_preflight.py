"""Container entrypoint preflight for the private release profile."""

from .release import ReleaseConfigError, validate_release_settings


def main() -> int:
    try:
        validate_release_settings()
    except ReleaseConfigError as exc:
        print(f"RELEASE_PREFLIGHT_FAILED: {exc}")
        return 2
    print("RELEASE_PREFLIGHT_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
