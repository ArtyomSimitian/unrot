"""Starts unrot, as `unrot` or `python -m unrot`. Loading the rest of it takes up to half a second, and Ctrl+C
in that time must end it without a traceback, too."""

import sys


def main() -> int:
    try:
        from unrot.cli import main as run
        return run()
    except KeyboardInterrupt:  # cli.main() catches its own, to clean up
        return 130


if __name__ == "__main__":
    sys.exit(main())
