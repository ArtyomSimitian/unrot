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

from unrot.checkout import Checkout, CheckoutError, clone, clones_itself, from_local, github_path
from unrot.image import ImageError, ensure_image
from unrot.parser import parse
from unrot.runner import DEFAULT_LIFETIME, BlockResult, SessionError, ShellSession
from unrot.select import Step, language, prepare

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2  # docs/design.md, section 3.5
_README_NAMES = ("readme.md", "readme.markdown")  # in order of preference
MAX_README_BYTES = 5 * 1024 * 1024
# owner/repo as typed; github_path then normalizes it and rejects "." and
# ".." repo names (those are missing local paths, e.g. "foo/..").
_OWNER_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+")
TAIL_LINES = 20


def main(argv: list[str] | None = None) -> int:
    """Exit 1 must only ever mean "the README is broken", because CI and the
    study key on it. Every other problem, expected or not, exits 2."""
    args = _parser().parse_args(argv)
    previous = None
    if threading.current_thread() is threading.main_thread():
        # SIGTERM (CI cancel, `kill`) unwinds like Ctrl-C, so the container
        # is removed by ShellSession.__exit__ instead of being left behind.
        previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        return _run(args)
    except (UnrotError, CheckoutError, SessionError, ImageError) as e:
        print(f"unrot: {_clean(str(e), one_line=False)}", file=sys.stderr)
    except FileNotFoundError as e:
        hint = f" (is {e.filename} installed?)" if e.filename in ("docker", "git") else ""
        print(f"unrot: {_clean(str(e.filename or e))}: not found{hint}", file=sys.stderr)
    except KeyboardInterrupt:
        print("unrot: interrupted", file=sys.stderr)
    except Exception as e:  # a bug in unrot, not in the README
        print(f"unrot: internal error: {type(e).__name__}: {_clean(str(e), one_line=False)}",
              file=sys.stderr)
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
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
    # One SIGTERM is enough: a second one (CI often sends a few) must not
    # cut the cleanup short and leave the container running.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds: {text!r}")
    return value


def _start_in_repo(steps: list[Step], slug: str | None) -> bool:
    """Start in ~ only if the README clones this repo in the same top-level
    section as its first runnable block, e.g. "Installation". A clone that
    only shows up later ("Contributing") shouldn't move the quickstart
    blocks out of the repo.

    The top-level section is a block's first heading, skipping the title.
    The title is a "#" heading that every runnable block sits under; a README with
    several "#" headings uses them as its sections, and one whose title is
    an HTML <h1> (or that has none) starts its sections at "##"."""
    runnable = [s for s in steps if s.script is not None]
    first_clone = next((s for s in runnable if clones_itself(s.script or "", slug)), None)
    if first_clone is None:
        return True
    # Only blocks that run count: a skipped block under "# License" says
    # nothing about where the quickstart's sections are.
    tops = {(b.heading_levels[:1], b.headings[:1]) for b in (s.block for s in runnable)}
    has_title = len(tops) == 1 and next(iter(tops))[0] == (1,)

    def section(step: Step) -> tuple[str, ...]:
        return step.block.headings[1:2] if has_title else step.block.headings[:1]

    return section(first_clone) != section(runnable[0])


def _run(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        checkout = _resolve(args.target, args.ref, Path(tmp))
        where = checkout.slug or str(checkout.path)
        rel = _find_readme(checkout.path, args.file, where)
        steps = [prepare(b) for b in parse(_read_markdown(checkout.path, rel))]
        runnable = [s for s in steps if s.script is not None]
        start_in_repo = _start_in_repo(steps, checkout.slug)
        rel = Path(_clean(str(rel)))  # from here on only printed

        sha = f" @ {checkout.sha[:12]}" if checkout.sha else ""
        print(f"unrot: {_clean(where)}{sha}, {rel}: {len(runnable)} of {len(steps)} blocks to run",
              file=sys.stderr)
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


def _read_markdown(root: Path, rel: Path) -> str:
    try:
        with open(root / rel, "rb") as f:
            data = f.read(MAX_README_BYTES + 1)
    except OSError as e:
        raise UnrotError(f"can't read {rel}: {e.strerror or e}") from None
    if len(data) > MAX_README_BYTES:
        raise UnrotError(f"{rel} is larger than {MAX_README_BYTES // (1024 * 1024)} MiB")
    # utf-8-sig drops a leading BOM, which would otherwise hide a line-1
    # heading or fence from the parser.
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise UnrotError(f"{rel} is not valid UTF-8 ({e.reason} at byte {e.start})") from None


def _resolve(target: str, ref: str | None, tmp: Path) -> Checkout:
    if not target.strip():
        raise UnrotError("no target given: pass a folder, owner/repo, or GitHub URL")
    local = Path(target).expanduser()
    try:
        if local.is_symlink() and not local.exists():
            raise UnrotError(f"{target!r} is a broken link")
        if local.exists():
            if not local.is_dir():
                raise UnrotError(
                    f"{target!r} is a file; pass the repo folder (and --file for another markdown file)")
            if ref is not None:
                raise UnrotError("--ref only works with remote targets")
            return from_local(local)
    except OSError as e:
        # A folder we may not read (or a parent we may not search): the
        # user's problem to fix, not an internal error.
        raise UnrotError(f"can't read {target!r}: {e.strerror or e}") from None
    # The URL keeps the target's case: it's the case of the folder name.
    path = github_path(target, browser=True)
    if path is None and _OWNER_REPO.fullmatch(target):
        path = github_path(f"github.com/{target}")
    if path is None:
        raise UnrotError(f"{target!r} is not a folder, owner/repo, or GitHub URL")
    slug = path.lower()
    print(f"unrot: cloning {slug} ...", file=sys.stderr)
    try:
        return clone(f"https://github.com/{path}.git", tmp / path.split("/")[1], ref)
    except ValueError as e:  # a bad --ref
        raise UnrotError(str(e)) from None
    except subprocess.TimeoutExpired as e:
        raise UnrotError(f"could not clone {slug}: git took longer than {e.timeout:g}s") from None
    except subprocess.CalledProcessError as e:  # git's message is in stderr
        detail = e.stderr if isinstance(e.stderr, str) else ""
        raise UnrotError(f"could not clone {slug}: {detail.strip()}") from None


def _find_readme(root: Path, name: str | None, where: str) -> Path:
    """The markdown file to run, relative to root. It must really be inside
    the repo: a README that is a link to ~/.ssh/id_rsa, say, must not get
    its contents printed by a failing block's output."""
    root = root.resolve()
    if name is not None:
        if not name.strip():
            raise UnrotError("--file is empty")
        p = _inside(root, root / name, name)
        if p.is_dir():
            raise UnrotError(f"--file {name}: is a directory")
        if not p.is_file():
            raise UnrotError(f"--file {name}: not found in {where}")
        return p.relative_to(root)
    try:
        entries = sorted(root.iterdir())
    except OSError as e:
        raise UnrotError(f"can't list {where}: {e.strerror or e}") from None
    for want in _README_NAMES:
        for entry in entries:
            if entry.name.lower() == want:
                p = _inside(root, entry, entry.name)
                if p.is_file():
                    return p.relative_to(root)
    raise UnrotError(f"no README.md in {where}")


def _inside(root: Path, path: Path, label: str) -> Path:
    try:
        p = path.resolve()
    except (OSError, RuntimeError):  # a symlink loop, on some Pythons
        raise UnrotError(f"{label}: can't follow the link") from None
    if not p.is_relative_to(root):
        raise UnrotError(f"{label} must be inside the repo (it links to a file outside it)"
                         if path.is_symlink() else f"--file must be inside the repo: {label}")
    return p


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
        # e.g. a last line `a && b` where `a` failed: the block's last
        # command (in a console block, not the output shown after it).
        last = step.line_map[-1] if step.line_map else step.block.end_line
        return "fail", f"exit {result.exit_code} at the end of the block (line {last})"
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
        lang = language(step.block.info) if step.block.info else ""
        rows.append((_clean(f"{rel}:{step.block.start_line}"), _clean(lang or "-"),
                     status, _clean(detail)))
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
    error out of the tail. Escape sequences and other control characters
    are dropped: they could recolor or rewrite the user's terminal."""
    lines = [_clean(line.rsplit("\r", 1)[-1])
             for line in output.replace("\r\n", "\n").rstrip("\r").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


# ESC [ ... final (CSI), ESC ] ... BEL or ESC \ (OSC: titles, hyperlinks,
# clipboard), their one-byte C1 forms, any other ESC x; then every C0/C1
# control character but tab.
_ESCAPES = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?|\x1b.?"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")


def _clean(text: str, one_line: bool = True) -> str:
    """Text from the README, the repo or the container, safe to print: on
    one line, or keeping its line breaks."""
    text = text.replace("\r\n", "\n")
    if one_line:
        return _CONTROLS.sub("", _ESCAPES.sub("", text.replace("\n", " ")))
    # A line of git's or docker's stderr that starts with "::" (leading
    # spaces aside) would run as a GitHub Actions workflow command; quote it.
    lines = (_CONTROLS.sub("", _ESCAPES.sub("", line)) for line in text.split("\n"))
    return "\n".join(f"> {line}" if line.lstrip().startswith("::") else line for line in lines)


if __name__ == "__main__":
    sys.exit(main())
