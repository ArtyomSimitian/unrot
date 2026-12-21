"""`unrot run PATH_OR_REPO`: run a README's shell blocks in a fresh container."""

from __future__ import annotations

import argparse
import math
import re
import signal
import subprocess
import threading
import sys
import tempfile
import time
from pathlib import Path

from unrot.checkout import Checkout, clone, clones_itself, from_local, github_slug
from unrot.image import ImageError, ensure_image
from unrot.parser import parse
from unrot.runner import DEFAULT_LIFETIME, BlockResult, SessionError, ShellSession
from unrot.select import Step, prepare

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2  # C3
_README_NAMES = ("readme.md", "readme.markdown")
# owner/repo, but not "." / ".." segments (those are missing local paths).
_OWNER_REPO = re.compile(r"^(?!\.\.?/)[\w.-]+/(?!\.\.?$)[\w.-]+$")
TAIL_LINES = 20


def main(argv: list[str] | None = None) -> int:
    """Exit 1 must only ever mean "the README is broken", because CI and the
    study key on it. Every other problem, expected or not, exits 2."""
    args = _parser().parse_args(argv)
    if threading.current_thread() is threading.main_thread():
        # SIGTERM (CI cancel, `kill`) unwinds like Ctrl-C, so the container
        # is removed by ShellSession.__exit__ instead of being left behind.
        signal.signal(signal.SIGTERM, _interrupt)
    try:
        return _run(args)
    except UnrotError as e:
        print(f"unrot: {e}", file=sys.stderr)
    except FileNotFoundError as e:
        print(f"unrot: {e.filename or e}: not found (is Docker installed?)", file=sys.stderr)
    except (SessionError, ImageError) as e:
        print(f"unrot: {e}", file=sys.stderr)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip() if isinstance(e.stderr, str) else ""
        print(f"unrot: command failed: {' '.join(map(str, e.cmd))}"
              + (f"\n{detail}" if detail else ""), file=sys.stderr)
    except KeyboardInterrupt:
        print("unrot: interrupted", file=sys.stderr)
    except Exception as e:  # a bug in unrot, not in the README
        print(f"unrot: internal error: {type(e).__name__}: {e}", file=sys.stderr)
    return EXIT_ERROR


class UnrotError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="unrot", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run a README in a fresh container")
    run.add_argument("target", help="local folder, owner/repo, or GitHub URL")
    run.add_argument("--ref", help="commit, tag or branch to check out (remote targets)")
    run.add_argument("--file", help="markdown file to run, relative to the repo (default: README.md)")
    run.add_argument(
        "--image",
        default=None,
        help="Docker image to run in; pulled if missing, never built (default: the bundled unrot-base)",
    )
    run.add_argument("--block-timeout", type=_seconds, default=600, metavar="SECONDS")
    run.add_argument("--total-timeout", type=_seconds, default=1800, metavar="SECONDS")
    return p


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds: {text!r}")
    return value


def _section(headings: tuple[str, ...], title: tuple[str, ...]) -> tuple[str, ...]:
    return headings[len(title):][:1]


def _start_in_repo(runnable: list[Step], slug: str | None) -> bool:
    """Start in ~ only if the README clones this repo in the same top-level
    section as its first runnable block, e.g. "Installation". A clone that
    only shows up later ("Contributing") shouldn't move the quickstart
    blocks out of the repo. The top-level section is the first heading
    under the title, where the title is a heading every block sits under."""
    first_clone = next((s for s in runnable if clones_itself(s.script or "", slug)), None)
    if first_clone is None:
        return True
    paths = [s.block.headings for s in runnable]
    title = paths[0][:1] if paths[0] and all(p[:1] == paths[0][:1] for p in paths) else ()
    return _section(first_clone.block.headings, title) != _section(paths[0], title)


def _run(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        checkout = _resolve(args.target, args.ref, Path(tmp))
        readme = _find_readme(checkout.path, args.file)
        steps = [prepare(b) for b in parse(_read_markdown(readme))]
        runnable = [s for s in steps if s.script is not None]
        start_in_repo = _start_in_repo(runnable, checkout.slug)

        rel = readme.relative_to(checkout.path)
        where = checkout.slug or str(checkout.path)
        sha = f" @ {checkout.sha[:12]}" if checkout.sha else ""
        print(f"unrot: {where}{sha}, {rel}: {len(runnable)} of {len(steps)} blocks to run", file=sys.stderr)
        if not runnable:
            _print_table(rel, steps, {}, None)
            return EXIT_PASS

        image = ensure_image(args.image)
        results: dict[int, BlockResult] = {}
        out_of_time: int | None = None  # index of the first block the total budget didn't reach
        lifetime = max(DEFAULT_LIFETIME, args.total_timeout + 300)
        with ShellSession(image, checkout=checkout, start_in_repo=start_in_repo, lifetime=lifetime) as shell:
            # The README's budget starts once the container is up: building
            # or pulling the image and copying the repo aren't its fault.
            deadline = time.monotonic() + args.total_timeout
            for step in runnable:
                budget = min(args.block_timeout, deadline - time.monotonic())
                if budget <= 0:
                    out_of_time = step.block.index
                    break
                print(f"unrot: running {rel}:{step.block.start_line} ...", file=sys.stderr)
                result = shell.run(step.script or "", timeout=budget)
                results[step.block.index] = result
                if not result.ok:
                    break  # a new user stops at the first failure (design doc, section 4)

        failed = _print_table(rel, steps, results, out_of_time, args.total_timeout)
        return EXIT_FAIL if failed else EXIT_PASS


def _read_markdown(path: Path) -> str:
    # utf-8-sig drops a leading BOM, which would otherwise hide a line-1
    # heading or fence from the parser.
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise UnrotError(f"{path.name} is not valid UTF-8 ({e.reason} at byte {e.start})") from None


def _resolve(target: str, ref: str | None, tmp: Path) -> Checkout:
    local = Path(target).expanduser()
    if local.exists():
        if not local.is_dir():
            raise UnrotError(
                f"{target!r} is a file; pass the repo folder (and --file for another markdown file)")
        if ref:
            raise UnrotError("--ref only works with remote targets")
        return from_local(local)
    slug = github_slug(target) or (target.lower() if _OWNER_REPO.match(target) else None)
    if slug is None:
        raise UnrotError(f"{target!r} is not a folder, owner/repo, or GitHub URL")
    print(f"unrot: cloning {slug} ...", file=sys.stderr)
    try:
        return clone(f"https://github.com/{slug}.git", tmp / slug.split("/")[1], ref)
    except Exception as e:  # git's message is in stderr
        detail = getattr(e, "stderr", "") or str(e)
        raise UnrotError(f"could not clone {slug}: {detail.strip()}") from e


def _find_readme(root: Path, name: str | None) -> Path:
    if name:
        p = (root / name).resolve()
        if not p.is_relative_to(root.resolve()):
            raise UnrotError(f"--file must be inside the repo: {name}")
        if not p.is_file():
            raise UnrotError(f"{name} not found in {root}")
        return p
    for p in sorted(root.iterdir()):
        if p.is_file() and p.name.lower() in _README_NAMES:
            return p
    raise UnrotError(f"no README.md in {root}")


def _status(step: Step, result: BlockResult | None, out_of_time: bool,
            total_timeout: float) -> tuple[str, str]:
    if step.script is None:
        return "skipped", step.skip_reason or ""
    if out_of_time:
        # Running out of the README's total time is a failure, not a pass.
        return "fail", f"README timeout: --total-timeout {total_timeout:g}s used up before this block"
    if result is None:
        return "not reached", "an earlier block failed"
    if result.ok:
        return "pass", f"{result.duration:.1f}s"
    if result.timed_out:
        return "fail", f"timed out after {result.duration:.0f}s"
    if result.shell_exited:
        where = f" at line {step.readme_line(result.failed_line)}" if result.failed_line is not None else ""
        return "fail", f"shell exited with {result.exit_code}{where}"
    if result.failed_line is None:
        # Non-zero exit without a failing command bash could point at,
        # e.g. a last line `a && b` where `a` failed: the block's end.
        return "fail", f"exit {result.exit_code} at the end of the block (line {step.block.end_line})"
    return "fail", f"exit {result.exit_code} at line {step.readme_line(result.failed_line)}"


def _print_table(rel: Path, steps: list[Step], results: dict[int, BlockResult],
                 out_of_time: int | None, total_timeout: float = 0) -> bool:
    """Print the table; return True if any block failed."""
    if not steps:
        print(f"No code blocks in {rel}.")
        return False
    rows = []
    failed = False
    failure: tuple[Step, BlockResult] | None = None
    counts: dict[str, int] = {}
    for step in steps:
        result = results.get(step.block.index)
        status, detail = _status(step, result, step.block.index == out_of_time, total_timeout)
        counts[status] = counts.get(status, 0) + 1
        rows.append((f"{rel}:{step.block.start_line}", step.block.lang or "-", status, detail))
        if status == "fail":
            failed = True
            if result is not None:
                failure = (step, result)

    widths = [max(len(r[i]) for r in rows + [("BLOCK", "LANG", "STATUS", "")]) for i in range(3)]
    print(f"{'BLOCK':<{widths[0]}}  {'LANG':<{widths[1]}}  {'STATUS':<{widths[2]}}  DETAIL")
    for row in rows:
        print(f"{row[0]:<{widths[0]}}  {row[1]:<{widths[1]}}  {row[2]:<{widths[2]}}  {row[3]}")
    print()
    order = ["pass", "fail", "skipped", "not reached"]
    print(", ".join(f"{counts[k]} {k}" for k in order if k in counts))
    if "pass" not in counts and "fail" not in counts:
        print("Nothing was verified: no block could be run.")

    if failure:
        step, result = failure
        tail = _screen_lines(result.output)[-TAIL_LINES:]
        print(f"\nOutput from {rel}:{step.block.start_line} (last {TAIL_LINES} lines):")
        for line in tail or ["(no output)"]:
            print(f"  | {line}")
    return failed


def _screen_lines(output: str) -> list[str]:
    """Lines as a terminal would show them: a progress bar that redraws
    itself with \r leaves only its last state, so it can't push the real
    error out of the tail."""
    lines = []
    for line in output.rstrip("\n").split("\n"):
        lines.append(line.rstrip("\r").rsplit("\r", 1)[-1])
    return [] if lines == [""] else lines


if __name__ == "__main__":
    sys.exit(main())
