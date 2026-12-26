"""Run a README's shell blocks in a fresh container (`unrot run`), or show
what would run and why (`unrot plan`)."""

from __future__ import annotations

import argparse
import contextlib
import io
import math
import os
import re
import signal
import subprocess
import threading
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from unrot.annotate import command
from unrot.checkout import (Checkout, CheckoutError, clone, clone_folder, clones_another, clones_into,
                            clones_itself, enters, from_local, github_path)
from unrot.image import IMAGE_PYTHON, ImageError, ensure_image
from unrot.installs import adds_to_project, block_for_contributors
from unrot.parser import parse
from unrot.runner import (DEFAULT_LIFETIME, DEFAULT_MEMORY, DEFAULT_PIDS, BlockResult, Limits, SessionError,
                          ShellSession)
from unrot import report
from unrot.check import Mismatch, compare
from unrot.needs import PROMPT, missing_need
from unrot.planner import COULDNT_VERIFY, Step, apt_without_update, prepare_all
from unrot.rules import paths_here
from unrot.script import statements
from unrot.supply import install_command
from unrot.verdict import installs, uses_repo

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2  # docs/design.md, section 3.5
_README_NAMES = ("readme.md", "readme.markdown")  # in order of preference
MAX_README_BYTES = 5 * 1024 * 1024
BLOCK_TIMEOUT = 600  # seconds
PLAN_TIMEOUT = 60  # seconds; a real README takes well under one
# owner/repo as typed; github_path then normalizes it and rejects "." and
# ".." repo names (those are missing local paths, e.g. "foo/..").
_OWNER_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+")


def main(argv: list[str] | None = None) -> int:
    """Exit 1 must only ever mean "the README is broken", because CI and the
    study key on it. Every other problem, expected or not, exits 2."""
    args = _parser().parse_args(argv)
    error: str | None = None
    previous = {}
    if threading.current_thread() is threading.main_thread():
        # SIGTERM (CI cancel, `kill`) and SIGHUP (the terminal was closed)
        # unwind like Ctrl-C, so the container is removed by
        # ShellSession.__exit__ instead of being left behind.
        for s in _STOP_SIGNALS:
            if signal.getsignal(s) != signal.SIG_IGN:  # as under nohup
                previous[s] = signal.signal(s, _interrupt)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")  # a locale without é, say
    try:
        code = _plan(args) if args.command == "plan" else _run(args)
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # `unrot plan . | head`: nobody reads the rest
        with contextlib.suppress(OSError, ValueError):  # or Python complains when it exits
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_ERROR
    except (UnrotError, CheckoutError, SessionError, ImageError) as e:
        error = str(e)
    except FileNotFoundError as e:
        hint = f" (is {e.filename} installed?)" if e.filename in ("docker", "git") else ""
        error = f"{e.filename or e}: not found{hint}"
    except KeyboardInterrupt:
        error = "interrupted"
    except Exception as e:  # a bug in unrot, not in the README
        error = f"internal error: {type(e).__name__}: {e}"
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler or signal.SIG_DFL)
    print(f"unrot: {_clean(error, one_line=False)}", file=sys.stderr)
    if args.json:
        report.print_json(report.error_json(error, EXIT_ERROR))
    if args.annotations:
        # With no README line to point at: unrot itself couldn't do the job.
        # With --json, stdout is only the JSON: GitHub reads stderr too.
        print(command("error", f"unrot couldn't run: {_clean(error, one_line=False)}", title="unrot"),
              file=sys.stderr if args.json else sys.stdout, flush=True)
    return EXIT_ERROR


class UnrotError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="unrot", description=__doc__)
    p.add_argument("--version", action="version", version=f"unrot {report.unrot_version()}")
    sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run a README in a fresh container")
    plan = sub.add_parser("plan", help="show what would run and what wouldn't, and why; needs no Docker")
    plan.set_defaults(annotations=False)
    for command_parser in (run, plan):
        command_parser.add_argument("target", help="local folder, owner/repo, or GitHub URL")
        command_parser.add_argument("--ref", help="commit, tag or branch to check out (remote targets)")
        command_parser.add_argument("--file", help="markdown file, relative to the repo (default: README.md)")
        command_parser.add_argument("--skip-line", type=int, action="append", default=[], metavar="N",
                                    help="skip the code block with this README line, like "
                                         "<!-- unrot: skip --> above it (repeatable)")
        command_parser.add_argument("--stop-line", type=int, action="append", default=[], metavar="N",
                                    help="end the block with this README line before the command there, "
                                         "which can't be verified (repeatable)")
    plan.add_argument("--json", action="store_true",
                      help="print the plan as one JSON object on stdout, instead of the table")
    run.add_argument(
        "--image",
        default=None,
        help="Docker image to run in; pulled if missing, never built (default: the bundled unrot-base)",
    )
    run.add_argument("--block-timeout", type=_seconds, default=None, metavar="SECONDS",
                     help=f"time for one block (default: {BLOCK_TIMEOUT}, longer while it still "
                          "installs something)")
    run.add_argument("--total-timeout", type=_seconds, default=1800, metavar="SECONDS",
                     help="time for the whole README (default: %(default)s)")
    run.add_argument("--memory", type=_memory, default=DEFAULT_MEMORY, metavar="SIZE",
                     help="memory the container may use, or 'none' (default: %(default)s)")
    run.add_argument("--pids-limit", type=_count, default=DEFAULT_PIDS, metavar="N",
                     help="processes and threads it may have, or 'none' (default: %(default)s)")
    run.add_argument("--cpus", type=_cpus, default=None, metavar="N",
                     help="CPUs it may use (default: all)")
    run.add_argument("--runtime", type=_runtime, default=None, metavar="NAME",
                     help="Docker runtime, e.g. runsc for gVisor (default: Docker's own)")
    run.add_argument("--strict", action="store_true",
                     help="for your own README: every step that goes wrong is a failure, also when its error "
                          "doesn't show whether the README or unrot is at fault")
    run.add_argument("--json", action="store_true",
                     help="print the plan and results as one JSON object on stdout, instead of the table")
    run.add_argument(
        "--annotations",
        action="store_true",
        help="also print GitHub Actions ::error annotations on the failing README lines",
    )
    return p


# Windows has no SIGHUP.
_STOP_SIGNALS = [getattr(signal, s) for s in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, s)]


def _interrupt(signum: int, frame: object) -> None:
    # Once is enough: a second one (CI often sends a few) must not cut the
    # cleanup short and leave the container running.
    for s in _STOP_SIGNALS:
        signal.signal(s, signal.SIG_IGN)
    raise KeyboardInterrupt


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds: {text!r}")
    return value


def _memory(text: str) -> str | None:
    if text == "none":
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,14}[bkmgBKMG]?", text):
        raise argparse.ArgumentTypeError(f"not a size such as 8g, or 'none': {text!r}")
    return text.lower()


def _count(text: str) -> int | None:
    if text == "none":
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,8}", text):
        raise argparse.ArgumentTypeError(f"not a positive whole number, or 'none': {text!r}")
    return int(text)


def _cpus(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not math.isfinite(value) or value < 0.01:
        raise argparse.ArgumentTypeError(f"not a number of CPUs: {text!r}")
    return value


def _runtime(text: str) -> str:
    if not re.fullmatch(r"\w[\w./-]*", text):
        raise argparse.ArgumentTypeError(f"not the name of a Docker runtime: {text!r}")
    return text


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


def _package_names(checkout: Checkout) -> set[str]:
    """What the repo's package is called: the repo's name, and the one in
    its pyproject.toml."""
    names = {checkout.name}
    file = checkout.path / "pyproject.toml"
    try:
        # A link in a stranger's repo could go anywhere, /dev/zero say.
        text = "" if file.is_symlink() or file.stat().st_size > MAX_README_BYTES else file.read_text("utf-8")
        name = tomllib.loads(text).get("project", {}).get("name")
        names |= {name} if isinstance(name, str) else set()
    except (OSError, ValueError, AttributeError):
        pass  # no such file, or not one to go by
    return {report.package_name(name) for name in names}


class _Loaded(NamedTuple):
    """What `plan` and `run` both start from."""
    checkout: Checkout
    target: report.Target
    rel: Path
    """The README, relative to the repo root."""
    markdown: str
    steps: list[Step]
    start_in_repo: bool


@contextmanager
def _time_limit(seconds: int, message: str) -> Iterator[None]:
    """Stop the code inside after so long, for a README built to be slow: a
    study of 500 must not hang on one. By a signal, so it does nothing on
    Windows or outside the main thread."""
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum: int, frame: object) -> None:
        raise UnrotError(message)

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous or signal.SIG_DFL)


def _load(args: argparse.Namespace, tmp: str) -> _Loaded:
    checkout = _resolve(args.target, args.ref, Path(tmp))
    where = checkout.slug or str(checkout.path)
    rel = _find_readme(checkout.path, args.file, where)
    markdown = _read_markdown(checkout.path, rel)
    with _time_limit(PLAN_TIMEOUT, f"planning {rel} took longer than {PLAN_TIMEOUT}s"):
        try:
            steps = prepare_all(parse(markdown), markdown, _repo_files(checkout.path),
                                args.skip_line, args.stop_line)
        except ValueError as e:
            raise UnrotError(f"{rel}: {e}") from None
    sha = f" @ {checkout.sha[:12]}" if checkout.sha else ""
    to_run = sum(s.script is not None for s in steps)
    print(f"unrot: {_clean(where)}{sha}, {_clean(str(rel))}: {to_run} of {len(steps)} blocks to run",
          file=sys.stderr)
    if checkout.inside and any(clones_itself(s.script or "", checkout.inside) for s in steps):
        print(f"unrot: note: this is a folder of {checkout.inside}, so the README's `git clone` "
              "gets that repo from GitHub, not your copy; to test your copy, run unrot on the repo's "
              "top folder with --file",
              file=sys.stderr)
    cloned = checkout.path.is_relative_to(tmp)  # else a local folder, which may have a slug too
    target = report.Target(kind="github" if cloned else "local", slug=checkout.slug,
                           path=None if cloned else str(checkout.path), ref=args.ref,
                           sha=checkout.sha)
    return _Loaded(checkout, target, rel, markdown, steps, _start_in_repo(steps, checkout.slug))


def _plan(args: argparse.Namespace) -> int:
    """Always exit 0: a plan has no verdict."""
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        loaded = _load(args, tmp)
        if args.json:
            report.print_json(report.plan_json(loaded.rel, loaded.steps, loaded.target, loaded.start_in_repo))
        else:
            report.print_plan(loaded.rel, loaded.steps, loaded.start_in_repo)
    return EXIT_PASS


def _run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        checkout, target, rel, markdown, steps, start_in_repo = _load(args, tmp)
        runnable = [s for s in steps if s.script is not None]
        annotated = _annotation_path(checkout, rel)
        rel = Path(_clean(str(rel)))  # from here on only printed
        own = _package_names(checkout)
        python = IMAGE_PYTHON if args.image is None else None
        # In another repo's clone, a missing branch is the README's mistake.
        partial = checkout.partial and not any(
            clones_another(s.script or "", checkout.slug) for s in runnable)

        results: dict[int, BlockResult] = {}
        lacking: dict[int, BlockResult] = {}  # how blocks failed before unrot installed a tool

        def finish(results: dict[int, BlockResult], out_of_time: int | None = None,
                   mismatches: dict[int, Mismatch] | None = None, shell: ShellSession | None = None) -> int:
            r = report.build(rel, steps, results, out_of_time, args.total_timeout, mismatches, markdown,
                             own, python, args.strict, partial, lacking)
            if shell is not None and r.only_installs:
                print("unrot: importing what the README installs ...", file=sys.stderr)
                tried = shell.try_import(own)
                # Without a GPU or a screen it can't work here.
                if tried and (tried.error is None or missing_need([tried.error]) is None):
                    r.imported = tried
            r.target, r.duration = target, time.monotonic() - started
            if args.json:
                report.print_json(report.to_json(r))
            else:
                report.print_table(r)
            if args.annotations:
                for line in _github_annotations(annotated, r):
                    print(line, file=sys.stderr if args.json else sys.stdout)
            return EXIT_FAIL if r.failed else EXIT_PASS

        if not runnable:
            return finish({})

        image = ensure_image(args.image)
        mismatches: dict[int, Mismatch] = {}
        out_of_time: int | None = None  # index of the first block the total budget didn't reach
        # The time budget starts after the setup, whose steps have limits of their own.
        lifetime = max(DEFAULT_LIFETIME, args.total_timeout + 3600)
        limits = Limits(args.memory, args.pids_limit, args.cpus, args.runtime)
        with ShellSession(image, checkout=checkout, start_in_repo=start_in_repo, lifetime=lifetime,
                          limits=limits) as shell:
            if apt_without_update(steps) is not None:
                print("unrot: running apt update first ...", file=sys.stderr)
                shell.update_apt()
            # The README's budget starts once the container is up: building
            # or pulling the image and copying the repo aren't its fault.
            deadline = time.monotonic() + args.total_timeout
            block_timeout = args.block_timeout or BLOCK_TIMEOUT
            in_project = in_files = False
            in_repo = not start_in_repo or uses_repo(markdown)
            cloned_to: str | None = None
            for step in runnable:
                left = deadline - time.monotonic()
                budget = min(block_timeout, left)
                # Big installs take longer than that, but whoever sets a limit means it.
                install_timeout = left if args.block_timeout is None else None
                if budget <= 0:
                    out_of_time = step.block.index
                    break
                print(f"unrot: running {rel}:{step.block.start_line} ...", file=sys.stderr)
                if checkout.slug and (name := clones_into(step.script or "", checkout.slug)):
                    # A reader who gets to "Contributing" isn't in the repo yet.
                    shell.leave_repo(name)
                if cloned_to is not None:
                    shell.enter_clone(cloned_to, paths_here(step.script or ""))
                if checkout.slug:
                    cloned_to = clone_folder(step.script or "", checkout.slug) or cloned_to
                if start_in_repo and enters(step.script or "", checkout.name):
                    shell.leave_for(checkout.name)
                if adds_to_project(step.script or "", own):
                    # `uv add x` is for the reader's project, and uv refuses it in x's own repo.
                    shell.enter_project()
                    in_project = True
                elif in_project and block_for_contributors(step.block):
                    shell.leave_project()
                    in_project = False
                if step.files:
                    in_files = not in_repo
                    shell.write_files({f.name: f.text for f in step.files}, outside=not in_repo)
                elif in_files:
                    shell.leave_files(paths_here(step.script or ""))
                result = _run_step(shell, step, step.script or "", budget, install_timeout)
                if (not result.ok and not result.shell_exited and not result.timed_out
                        and report.port_taken(result.output) and (rest := _from_failure(step, result))
                        and shell.stop_server_on(result.output)):
                    print("unrot: an earlier server has its port; again, without it ...", file=sys.stderr)
                    left = max(1.0, deadline - time.monotonic())
                    again = _run_step(shell, step, rest, min(block_timeout, left),
                                      None if install_timeout is None else left)
                    result = replace(again, duration=result.duration + again.duration)
                while step.server_line is None and result.failed_line is not None and (
                        missing_need(report.screen_lines(result.output)) == PROMPT):
                    print("unrot: it asks something; again, with Enter for the defaults ...", file=sys.stderr)
                    answered = shell.answer(step.script or "", result.failed_line,
                                            max(1.0, min(block_timeout, deadline - time.monotonic())))
                    if answered is None or answered.failed_line == result.failed_line:
                        break
                    result = answered
                tried: set[str] = set()
                while (lack := _lacks(step, steps, result, markdown, own)) and lack[0] not in tried:
                    # The README fails for this, but the rest of it may work.
                    tool, line = lack
                    tried.add(tool)
                    rest = _from_failure(step, replace(result, failed_line=line))
                    if rest is None:
                        break
                    print(f"unrot: {_clean(tool)} is missing; again, with it installed ...", file=sys.stderr)
                    since = time.monotonic()
                    if not shell.supply(tool):
                        break
                    deadline += time.monotonic() - since  # not the README's time
                    left = max(1.0, deadline - time.monotonic())
                    lacking.setdefault(step.block.index, result)
                    again = _run_step(shell, step, rest, min(block_timeout, left),
                                      None if install_timeout is None else left)
                    result = replace(again, duration=result.duration + again.duration)
                results[step.block.index] = result
                # Exit 0, but not what the README says you'll see: a failure too.
                # A server's own output goes to its log, not here; what was only
                # taken for one and finished is a command like any other.
                # Nor can output of commands that didn't run be there.
                expected = step.expected if step.stop_line is None else tuple(
                    shown for shown in step.expected if shown[0] < step.stop_line)
                is_server = step.background and not (step.server_guessed and result.port is None)
                is_server = is_server or result.kept_terminal or result.answered
                if result.ok and expected and not is_server and (
                        mismatch := compare(expected, result.output, result.truncated)):
                    mismatches[step.block.index] = mismatch
                if result.ok and step.block.index not in mismatches:
                    continue
                so_far = report.build(rel, steps, results, mismatches=mismatches, markdown=markdown, own=own,
                                      python=python, strict=args.strict, partial=partial, lacking=lacking)
                b = next(b for b in so_far.blocks if b.index == step.block.index)
                b = b.supplied or b
                if b.status != COULDNT_VERIFY or result.shell_exited or result.timed_out:
                    break  # a new user stops at the first failure (design doc, section 4)
                # No SSH key, API key, GPU, ..., or what may come from that: later blocks may still work.

            return finish(results, out_of_time, mismatches, shell)


def _run_step(shell: ShellSession, step: Step, script: str, timeout: float,
              install_timeout: float | None) -> BlockResult:
    if step.server_line is None:
        return shell.run(script, timeout=timeout, install_timeout=install_timeout)
    return shell.run_server(script, step.server_line, timeout=timeout, guessed=step.server_guessed,
                            install_timeout=install_timeout)


def _lacks(step: Step, steps: list[Step], result: BlockResult, markdown: str,
           own: set[str]) -> tuple[str, int | None] | None:
    """The tool a block failed without and the script line that needs it, if
    unrot can install it and none of the README's commands does. One that did,
    and still left the tool missing, may be the README's mistake."""
    if result.ok or result.shell_exited or result.timed_out:
        return None
    b = report.lacking_report(step, steps, result, markdown, own)
    if b.missing_tool is None or install_command(b.missing_tool) is None:
        return None
    if b.reason != "assumes a tool" and installs(b.missing_tool, "\n".join(s.script or "" for s in steps)):
        return None
    earlier = result.earlier_error
    return b.missing_tool, earlier if earlier and b.line == step.readme_line(earlier) else result.failed_line


def _from_failure(step: Step, result: BlockResult) -> str | None:
    """The step's script with empty lines in place of the commands that ran
    before the one that failed; None if it isn't known which one did."""
    at = step.server_line if result.server_error is not None else None
    if at is None and result.failed_line is not None:
        at = next((a for a, b in statements(step.script or "") if a < result.failed_line <= b), None)
    if at is None:
        return None
    lines = (step.script or "").split("\n")
    return "\n".join([""] * at + lines[at:])


def _annotation_path(checkout: Checkout, rel: Path) -> str:
    """The README's path as GitHub wants it in an annotation: relative to
    the workspace, so `unrot run docs-site` annotates docs-site/README.md.
    A clone (remote target) isn't in the workspace: relative to its root."""
    workspace = os.environ.get("GITHUB_WORKSPACE")
    if workspace:
        try:
            return (checkout.path.resolve().relative_to(Path(workspace).resolve()) / rel).as_posix()
        except (OSError, ValueError):
            pass
    return rel.as_posix()


ANNOTATION_TAIL_LINES = 5


def _annotations(file: str, steps: list[Step], results: dict[int, BlockResult],
                 out_of_time: int | None, total_timeout: float,
                 mismatches: dict[int, Mismatch] | None = None) -> list[str]:
    r = report.build(file, steps, results, out_of_time, total_timeout, mismatches, strict=True)
    return _github_annotations(file, r)


def _github_annotations(file: str, r: report.RunReport) -> list[str]:
    """One ::error per failed block, on the README line the table blames,
    with the last few lines of its output, or for `output differs` the diff
    (the tail may not show the difference). Only failures: a skipped or
    not-reached block is in the table, and a PR diff full of warnings
    would hide the one line that matters."""
    lines = []
    for b in r.blocks:
        if b.status != "fail":
            continue
        if b.diff is not None:
            evidence = [_clean(line) for line in b.diff]
        else:
            evidence = _screen_lines(b.output or "")[-ANNOTATION_TAIL_LINES:]
        message = "\n".join([f"This step fails for a new user: {_clean(b.detail)}", *evidence])
        lines.append(command("error", message, file=file, line=b.line or b.start_line, title="unrot"))
    return lines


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
        if b"\0" in data:  # UTF-16, or no text at all
            raise UnrotError(f"{rel} is not valid UTF-8 ({e.reason} at byte {e.start})") from None
        print(f"unrot: note: {_clean(str(rel))} is not valid UTF-8 ({e.reason} at byte {e.start}); "
              "the bad bytes are replaced", file=sys.stderr)
        return data.decode("utf-8-sig", errors="replace")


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
    other = next((e.name for e in entries if e.name.lower().split(".")[0] == "readme"), None)
    if other:
        raise UnrotError(f"no README.md in {where} (only {other}, which isn't Markdown)")
    # GitHub shows these two on the repo's page as well.
    for folder in (".github", "docs"):
        with contextlib.suppress(OSError):
            for name in sorted(os.listdir(root / folder)):
                if name.lower() in _README_NAMES:
                    raise UnrotError(f"no README.md in {where}; for the one in {folder}, "
                                     f"add --file {folder}/{name}")
    raise UnrotError(f"no README.md in {where}")


_MAX_PATH = 4096  # Linux's; resolving a path takes quadratic time


def _repo_files(root: Path) -> Callable[[str], bool]:
    """Whether the repo has a path a README names; never looks outside it."""
    root = root.resolve()

    def exists(name: str) -> bool:
        if len(name) > _MAX_PATH:
            return False
        try:
            p = (root / name).resolve()
            return p.is_relative_to(root) and p.exists()
        except (OSError, RuntimeError, ValueError):  # a link loop, a NUL byte, a name too long
            return False

    return exists


def _inside(root: Path, path: Path, label: str) -> Path:
    try:
        p = path.resolve()
    except (OSError, RuntimeError):  # a symlink loop, on some Pythons
        raise UnrotError(f"{label}: can't follow the link") from None
    if not p.is_relative_to(root):
        raise UnrotError(f"{label} must be inside the repo (it links to a file outside it)"
                         if path.is_symlink() else f"--file must be inside the repo: {label}")
    return p


def _print_table(rel: Path, steps: list[Step], results: dict[int, BlockResult],
                 out_of_time: int | None, total_timeout: float = 0,
                 mismatches: dict[int, Mismatch] | None = None) -> bool:
    """Print the table; return True if any block failed."""
    r = report.build(rel, steps, results, out_of_time, total_timeout, mismatches, strict=True)
    report.print_table(r)
    return r.failed


# Kept under their old names: the printing helpers live in report.py now.
_clean = report.clean
_screen_lines = report.screen_lines


if __name__ == "__main__":
    sys.exit(main())
