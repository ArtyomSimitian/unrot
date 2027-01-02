"""Run a README's shell blocks in a fresh container (`unrot run`), or show
what would run and why (`unrot plan`)."""

from __future__ import annotations

import argparse
import contextlib
import difflib
import errno
import fnmatch
import io
import itertools
import math
import os
import posixpath
import re
import shlex
import signal
import subprocess
import threading
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, NoReturn

from unrot import causes
from unrot.advice import (files_elsewhere, lacks_what_it_runs, outside_blocks, project_files,
                          python_or_python3)
from unrot.annotate import command
from unrot.apps import AppStart, app_starts, installed_as
from unrot.checkout import (COPY, NEW_CLONE, Checkout, CheckoutError, Copy, clone, clone_folder,
                            cloned_slugs, clones_another, clones_into, clones_itself, copy_size,
                            enters_from_above, from_local, git_parts, github_page, github_path, has_remote,
                            hidden_beside, lacks_parts, left_alone, makes_branches, makes_repo, new_beside,
                            not_its_repo, past_the_copy, shares_history, state_matters, top_folder)
from unrot.fix import (EXTRA_TIME, MOST_TRIES, Corrected, Failure, Proposal, failure, misplaced,
                       other_error, outcome, proposals, same_script)
from unrot.image import IMAGE_PYTHON, ImageError, ensure_image, find_docker, still
from unrot.installs import (adds_to_project, block_for_contributors, example_for_users, for_a_project_of,
                            gets_go_program, for_contributors, installs_release, said_for_contributors)
from unrot.parser import heading_lines, inline_code, parse
from unrot.registry import MOST_NAMES, Asked, cant_work, to_ask
from unrot.release import OwnProgram
from unrot.published import Published, built_here, other_index, published, read_settings, with_neighbours
from unrot.refused import (TIMEOUT as REFUSED_TIMEOUT, Call, brought_otherwise, has_module, inline_calls,
                           may_know_better, not_there)
from unrot.runner import (DEFAULT_LIFETIME, DEFAULT_MEMORY, DEFAULT_PIDS, BlockResult, Limits, SessionError,
                          ShellSession)
from unrot import report, summary
from unrot.check import ASKS_MANUAL, Mismatch, compare, compare_help, no_manual, only_asks_help, package_name
from unrot.evidence import LINK, NO_REPO, PACKAGE, allows, pip_installs, python_for
from unrot.needs import ONLY_THE_READER, commands_in, missing_need
from unrot.node import IMAGE_NODE, Repairs, further, node_for
from unrot.planner import COULDNT_VERIFY, Step, apt_without_update, prepare_all
from unrot.rules import YOUR_FILE, commands_by_line, paths_here, written_by
from unrot.retry import BLOCK_TIMEOUT, UV_PIP, Budget, Ran, from_failure, run_step
from unrot.script import PUTS_WORDS, history_expansion, language, split_lines
from unrot.second_look import (DEFAULT_LIMIT, KEY, MODEL_NAME, NO_ANSWER, NOT_ASKED, PROBLEM, AiError, Look,
                               connect, look, take_key)
from unrot.shown import ShownFiles
from unrot.suggest import BrokeOff, Search, as_json, search, text
from unrot.supply import install_command
from unrot.verdict import (NEEDS_VENV, PRINTED_ERROR, SHOWN_FIRST, UNCLEAR_ERROR, WORKS_SO_FAR, installs,
                           installs_repo, says_in_repo, sets_up_repo, uses_repo)
from unrot.usage import (APART_TIMEOUT, READ_TIMEOUT, START_TIMEOUT, Example, Extras, Start, cant_start,
                         example_imports, examples_notes, for_another_version, invalid_examples, left_out,
                         names_called, old_release_note, picks_version, programs_not_run, python_examples,
                         runs_apart, undefined_names, what_it_needs)

EXIT_PASS, EXIT_FAIL, EXIT_ERROR = 0, 1, 2  # docs/design.md, section 3.5
_README_NAMES = ("readme.md", "readme.markdown")  # in order of preference
_OTHER_MARKUP = (".rst", ".adoc", ".asciidoc", ".org", ".html")
MAX_README_BYTES = 5 * 1024 * 1024
# From how many bytes or files on to say that copying the repo takes a while: 5 to 10 seconds.
BIG_COPY, MANY_FILES = 200_000_000, 20_000
STILL_RUNNING = 60  # seconds after which to say that a block isn't done yet, and again
PLAN_TIMEOUT = 60  # seconds; a real README takes well under one
# owner/repo as typed; github_path then normalizes it and rejects "." and
# ".." repo names (those are missing local paths, e.g. "foo/..").
_OWNER_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+")


def main(argv: list[str] | None = None) -> int:
    """Exit 1 must only ever mean "the README failed", because CI and the
    study key on it. Every other problem, expected or not, exits 2."""
    argv = sys.argv[1:] if argv is None else argv
    # None if it was closed (`>&-`), and printing to it is an error.
    sys.stdout = sys.stdout or open(os.devnull, "w")
    sys.stderr = sys.stderr or open(os.devnull, "w")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")  # a locale without é, say
    error: str | None = None
    try:
        args = _arguments(argv)
    except _UsageError as e:
        return _say_error(str(e), "--json" in argv, "--annotations" in argv)
    previous = {}
    if threading.current_thread() is threading.main_thread():
        # SIGTERM (CI cancel, `kill`) and SIGHUP (the terminal was closed)
        # unwind like Ctrl-C, so the container is removed by
        # ShellSession.__exit__ instead of being left behind.
        for s in _STOP_SIGNALS:
            if signal.getsignal(s) != signal.SIG_IGN:  # as under nohup
                previous[s] = signal.signal(s, _interrupt)
    find_docker()
    if args.command == "plan":
        take_key(False)
    try:
        code = {"plan": _plan, "run": _run, "fix": _fix}[args.command](args)
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # `unrot plan . | head`: nobody reads the rest
        _close_output()
        if args.json:  # it was the other stream
            report.print_json(report.error_json("nobody reads what it prints", EXIT_ERROR))
            _close_output()
        return EXIT_ERROR
    except (UnrotError, CheckoutError, SessionError, ImageError, AiError) as e:
        error = str(e)
    except FileNotFoundError as e:
        missing = {"docker": causes.NO_DOCKER, "git": causes.NO_GIT}
        error = missing.get(str(e.filename), f"{e.filename or e}: not found")
    except KeyboardInterrupt:
        error = "interrupted"
    except Exception as e:
        if isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT):
            error = f"can't write the output or a temporary file: {e.strerror}"
        else:  # a bug in unrot, not in the README
            error = f"internal error: {type(e).__name__}: {e}"
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler or signal.SIG_DFL)
    return _say_error(error, args.json, args.annotations)


def _say_error(error: str, as_json: bool, annotations: bool) -> int:
    try:  # of its own: the JSON comes also if nobody can read stderr
        print(f"unrot: {_clean(error, one_line=False)}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        _close_output()
    try:
        if as_json:
            report.print_json(report.error_json(error, EXIT_ERROR))
        if annotations:
            # With no README line to point at: unrot itself couldn't do the job.
            # With --json, stdout is only the JSON: GitHub reads stderr too.
            print(command("error", f"unrot couldn't run: {_clean(error, one_line=False)}", title="unrot"),
                  file=sys.stderr if as_json else sys.stdout)
        sys.stdout.flush()
    except (OSError, ValueError):  # a full disk, say, which may be the error itself
        _close_output()
    return EXIT_ERROR


def _close_output() -> None:
    """Drop what can't be printed, or Python tries again as it exits, and
    makes up an exit code of its own."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            with contextlib.suppress(OSError, ValueError):
                os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())


class UnrotError(Exception):
    pass


class _UsageError(Exception):
    """The command line can't be read; the message says what to type."""


class _Once(argparse.Action):
    """An option for one file: argparse forgets the first of two without a word."""

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: object,
                 option_string: str | None = None) -> None:
        if getattr(namespace, self.dest) is not None:
            raise _UsageError(f"one file at a time: {option_string} is there twice")
        setattr(namespace, self.dest, values)


class _Parser(argparse.ArgumentParser):
    """argparse prints its whole usage and one terse line. This one says
    what is wrong through _say_error, like every other error."""

    def options(self, command: str) -> list[str]:
        """The long options of one of its commands."""
        sub = next(a.choices[command] for a in self._actions if isinstance(a.choices, dict))
        return [o for action in sub._actions for o in action.option_strings if o.startswith("--")]

    def error(self, message: str) -> NoReturn:
        if message.endswith("are required: target"):
            message = (f"`{self.prog}` needs a folder or a repo.\n"
                       f"For the project in this folder: {self.prog} .\n"
                       f"For one on GitHub: {self.prog} owner/repo")
        raise _UsageError(f"{message}\nAll options: {self.prog} --help")


_COMMANDS = ("run", "plan", "fix")
_EXAMPLES = """\
examples:
  unrot plan .                 what would run from this folder's README, and why
  unrot run --strict .         run it: for your own README
  unrot run expressjs/express  run the README of a project on GitHub
  unrot fix .                  find a line that repairs the step that fails

What a step can come to, and the exit codes: https://github.com/ArtyomSimitian/unrot#reading-the-report
"""


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = _parser()
    if argv[:1] == ["help"]:
        argv = [*argv[1:2], "--help"]
    if not argv:
        parser.print_help(sys.stderr)
        raise SystemExit(EXIT_ERROR)
    if argv[0].startswith("-") and (command := next((a for a in argv if a in _COMMANDS), None)) and (
            argv[0] not in ("-h", "--help", "--version")):
        at = argv.index(command)
        raise _UsageError("options go after the command: "
                          + shlex.join(["unrot", command, *argv[:at], *argv[at + 1:]]))
    if argv[0] not in _COMMANDS and not argv[0].startswith("-"):
        near = difflib.get_close_matches(argv[0], _COMMANDS, n=1)
        raise _UsageError(
            f"there is no command '{argv[0]}'; did you mean `unrot {near[0]}`?" if near else
            f"say what to do with '{argv[0]}': `unrot plan {argv[0]}` shows what would run, "
            f"`unrot run {argv[0]}` runs it")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        option = next((a for a in unknown if a.startswith("-")), None)
        if option is None:
            raise _UsageError(f"one folder or repo at a time: what is '{unknown[0]}' for?")
        if "--" in argv and option not in argv[:argv.index("--")]:
            raise _UsageError(f"nothing after `--` is read as an option: put {option} in front of the `--`"
                              f"\nAll options: unrot {args.command} --help")
        name = option.partition("=")[0]
        other = next((c for c in _COMMANDS if c != args.command and name in parser.options(c)), "")
        near = difflib.get_close_matches(name, parser.options(args.command), n=1)
        raise _UsageError((f"{name} is for `unrot {other}`, not `unrot {args.command}`"
                           if other else f"there is no option {name}"
                           + (f"; did you mean {near[0]}?" if near else ""))
                          + f"\nAll options: unrot {args.command} --help")
    return args


def _parser() -> _Parser:
    p = _Parser(prog="unrot", epilog=_EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter,
                description="Run a README the way a brand-new user would, in a fresh Docker container, "
                            "and find the steps that are broken.")
    p.add_argument("--version", action="version", version=f"unrot {report.unrot_version()}")
    sub = p.add_subparsers(dest="command", required=True, metavar="{run,plan,fix}")
    # No abbreviations: a new option could change what an old script's `--no` means.
    run = sub.add_parser("run", help="run a README's commands and say which ones fail", allow_abbrev=False,
                         description="Run a README's commands in a fresh Docker container. "
                                     "Exit code: 0 if nothing failed, 1 if the README is broken or probably "
                                     "broken, 2 if unrot couldn't do the job.")
    plan = sub.add_parser("plan", help="show what would run, what wouldn't, and why; needs no Docker",
                          allow_abbrev=False,
                          description="Show what `unrot run` would do with each code block. Runs nothing.")
    fix = sub.add_parser("fix", help="find a line that repairs the step that fails, and test it",
                         allow_abbrev=False,
                         description="Run a README as `unrot run` does. If a step fails, look for a line "
                                     f"that repairs it, by fixed rules, and test up to {MOST_TRIES}, "
                                     f"each in a new container, in {EXTRA_TIME // 60} minutes more. It only "
                                     "prints what works: the README stays as it is. Exit code: that of "
                                     "`unrot run`.")
    plan.set_defaults(annotations=False)
    fix.set_defaults(annotations=False, ai=False, ai_limit=None, show_output=False)
    for command_parser in (run, fix):
        command_parser.add_argument(
            "--strict", action="store_true",
            help="for your own README: most steps that go wrong count as failures, also when the "
                 "error doesn't show whether the README or unrot is at fault")
    run.add_argument(report.SHOW_OUTPUT, action="store_true",
                     help=f"also print the last {report.TAIL_LINES} lines that each passing step printed "
                          f"(--json has up to {report.JSON_TAIL_LINES})")
    for command_parser in (run, plan, fix):
        command_parser.add_argument("target", help="a folder (. is this one), owner/repo, or a GitHub URL")
        command_parser.add_argument("--file", action=_Once if command_parser is fix else "store",
                                    help="another Markdown file than README.md, relative to the folder")
        command_parser.add_argument("--ref", help="branch, tag or commit, for a repo on GitHub")
    ai = run.add_argument_group("a second look by AI")
    ai.add_argument("--ai", action="store_true",
                    help="when unrot couldn't verify the README, ask Claude for a second look: sends the "
                         "README, output and the project files it opens to Anthropic, needs an API key in "
                         f"{KEY} (billed on its own: a Claude Pro or Max plan doesn't include it)")
    ai.add_argument("--ai-limit", type=_dollars, default=None, metavar="DOLLARS",
                    help=f"the most --ai may spend on the README (default: {DEFAULT_LIMIT:.2f})")
    for command_parser in (run, fix):
        limits = command_parser.add_argument_group("limits")
        limits.add_argument("--block-timeout", type=_seconds, default=None, metavar="SECONDS",
                            help=f"time for one code block (default: {BLOCK_TIMEOUT}, longer while it still "
                                 "installs something)")
        limits.add_argument("--total-timeout", type=_seconds, default=1800, metavar="SECONDS",
                            help="time for the whole README (default: %(default)s)")
        limits.add_argument("--memory", type=_memory, default=DEFAULT_MEMORY, metavar="SIZE",
                            help="memory the container may use, or 'none' (default: %(default)s)")
        limits.add_argument("--cpus", type=_cpus, default=None, metavar="N",
                            help="CPUs it may use (default: all)")
        limits.add_argument("--pids-limit", type=_count, default=DEFAULT_PIDS, metavar="N",
                            help="processes and threads it may have, or 'none' (default: %(default)s)")
    for command_parser in (run, plan, fix):
        less = command_parser.add_argument_group("leaving steps out, for a README you can't add comments to")
        less.add_argument("--skip-line", type=int, action="append", default=[], metavar="N",
                          help="skip the code block that has README line N; can be given more than once")
        less.add_argument("--stop-line", type=int, action="append", default=[], metavar="N",
                          help="stop the code block that has README line N before the command there, "
                               "which then counts as couldn't-verify; can be given more than once")
    for command_parser in (run, fix):
        container = command_parser.add_argument_group("the container")
        container.add_argument("--image", default=None,
                               help="Docker image to run in; pulled if missing (default: unrot's own)")
        container.add_argument("--runtime", type=_runtime, default=None, metavar="NAME",
                               help="Docker runtime, e.g. runsc for gVisor (default: Docker's own)")
    scripts = run.add_argument_group("for scripts and CI")
    scripts.add_argument("--json", action="store_true",
                         help="print the plan and results as one JSON object on stdout, instead of the table")
    scripts.add_argument("--annotations", action="store_true",
                         help="also print GitHub Actions annotations: ::error on the README lines that fail, "
                              "::warning on those that may")
    fix.add_argument_group("for scripts and CI").add_argument(
        "--json", action="store_true",
        help="print the results of `unrot run --json`, and the tries, as one JSON object on stdout")
    plan.add_argument_group("for scripts and CI").add_argument(
        "--json", action="store_true",
        help="print the plan as one JSON object on stdout, instead of the table")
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
        raise argparse.ArgumentTypeError(f"give a number of seconds, such as 600, not '{text}'") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"give a number of seconds above 0, not '{text}'")
    return value


def _dollars(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0
    if not math.isfinite(value) or value < 0.01:
        raise argparse.ArgumentTypeError(f"not an amount in dollars, such as 0.50: {text!r}")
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
    """What the repo's package is called: the repo's name, also on GitHub, and the
    one in its pyproject.toml. For a folder of a bigger repo, only the folder's."""
    names = (checkout.name, "" if checkout.top else (checkout.slug or "").partition("/")[2],
             _project(checkout, "name"))
    return {package_name(name) for name in names if name}


def _in_a_folder_of(checkout: Checkout, step: Step, steps: list[Step]) -> bool:
    """Whether a step names a file in one of the repo's folders, as in
    `uv run examples/demo.py`: a reader does that in the repo, unless the
    README has them write a file of that name. Or something beside the folder: `../core`."""
    if checkout.top and any(map(_repo_has(checkout), _paths_up(step))):
        return True
    paths = {p.removeprefix("./") for p in paths_here(step.script or "")}
    paths -= {f.name.removeprefix("./") for s in steps for f in s.files}
    ours = _repo_files(checkout.path)  # not through a link that leads out of the repo
    try:
        return any("/" in p and ".." not in p and ours(p) and (checkout.path / p).is_file() for p in paths)
    except OSError:
        return False  # a name that is too long, say


def _project(checkout: Checkout, key: str) -> str:
    """A text in the [project] table of the repo's pyproject.toml, or ""."""
    return _setting(checkout, "pyproject.toml", "project", key)


def _requires_python(checkout: Checkout) -> str:
    return (_project(checkout, "requires-python")
            or _setting(checkout, "pyproject.toml", "tool", "poetry", "dependencies", "python"))


def _setting(checkout: Checkout, name: str, *keys: str) -> str:
    """A text in one of the repo's TOML or JSON files, or "": no name or version is long."""
    value: object = read_settings(checkout.path / name)
    for key in keys:
        value = value.get(key, {}) if isinstance(value, dict) else {}
    return value if isinstance(value, str) and len(value) <= 200 else ""


def _own_package(checkout: Checkout) -> str:
    """What the repo's own files call its package, or ""."""
    return package_name(
        _project(checkout, "name") or _setting(checkout, "pyproject.toml", "tool", "poetry", "name")
        or _setting(checkout, "package.json", "name").rpartition("/")[2]
        or _setting(checkout, "Cargo.toml", "package", "name"))


def _as_cloned(checkout: Checkout, steps: list[Step]) -> tuple[Checkout, str | None, bool]:
    """The checkout, with the slug under which its README clones it, if that
    isn't its own: a fork's README names the original, and a new project may have
    no remote yet. The name alone doesn't say so, as another project can have
    it (the one that this wraps, say): the two must share a commit, or
    there is nothing to compare, neither at GitHub nor a remote here. Nor is a folder
    that is no Git repo: a package's source has less in it than its repo.
    And that slug, if it is or may be the same project, and whether they share no
    commit: a fork that is behind doesn't have the original's last one."""
    cloned = list(dict.fromkeys(slug for s in steps for slug in cloned_slugs(s.script or "")))
    copies = [slug for slug in cloned if slug.startswith(f"{COPY}/")]
    if copies and not checkout.slug:
        checkout = replace(checkout, slug=copies[0])  # for the git wrapper
    cloned = [slug for slug in cloned if slug not in copies]
    if checkout.inside or checkout.slug in cloned:
        return checkout, None, False
    # Of a folder's README, too, it is the whole repo that this is about.
    repo = checkout
    if checkout.top is not None:
        repo = replace(checkout, path=checkout.top, name=checkout.top_name, top=None)
    package, here = _own_package(repo), package_name(repo.name)
    names = {package_name(checkout.slug.split("/")[1])} if checkout.slug else {package, here}
    found = [(slug, name) for slug in cloned if (name := package_name(slug.split("/")[1])) in names]
    if len(found) != 1:
        return checkout, None, False
    slug, name = found[0]
    if name != (package or name) or not (repo.path / ".git").exists():
        return checkout, slug, False
    same = shares_history(repo.path, slug)
    if same is False or same is None and has_remote(repo.path):
        return checkout, slug, same is False
    return replace(checkout, also=slug) if checkout.slug else replace(checkout, slug=slug), slug, False


_CD = re.compile(r"\s*cd\s+(?:\./)?([\w.-]+)")


def _named_by_readme(checkout: Checkout, steps: list[Step]) -> Checkout:
    """The checkout under the name that a clone gets, if a step goes there (`cd demo`) and none to the name
    that the user's folder has: /workspace, say, or demo-fix."""
    here, name = checkout.top_name or checkout.name, checkout.github_name
    entered = {m[1] for s in steps if (m := _CD.match(s.script or ""))}
    if name not in entered or here in entered:
        return checkout
    return replace(checkout, top_name=name) if checkout.top else replace(checkout, name=name)


class _Loaded(NamedTuple):
    """What `plan` and `run` both start from."""
    checkout: Checkout
    target: report.Target
    rel: Path
    """The README, relative to the checkout's folder."""
    markdown: str
    steps: list[Step]
    start_in_repo: bool
    clone_note: str | None
    """What the README's clone of the project under another owner's name got."""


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


def _judging() -> AbstractContextManager[None]:
    """For report.build(), which a README or its output may be built to slow down too."""
    return _time_limit(PLAN_TIMEOUT, f"judging the results took longer than {PLAN_TIMEOUT}s")


def _load(args: argparse.Namespace, tmp: str) -> _Loaded:
    return _planned(args, tmp, *_read(args, tmp))


def _read(args: argparse.Namespace, tmp: str) -> tuple[Checkout, Path, str]:
    """The project, where its README is, and the text of that."""
    checkout = _resolve(args, Path(tmp))
    where = str(checkout.path) if checkout.top else checkout.slug or str(checkout.path)
    rel = _find_readme(checkout.path, args.file, where)
    return checkout, rel, _read_markdown(checkout.path, rel)


def _planned(args: argparse.Namespace, tmp: str, checkout: Checkout, rel: Path, markdown: str) -> _Loaded:
    """What to run of that text of the README, which `unrot fix` changes."""
    where = str(checkout.path) if checkout.top else checkout.slug or str(checkout.path)
    with _time_limit(PLAN_TIMEOUT, f"planning {_clean(str(rel))} took longer than {PLAN_TIMEOUT}s"):
        try:
            ours = published(checkout.path)
            steps = prepare_all(parse(markdown), markdown, _copied_files(checkout),
                                args.skip_line, args.stop_line, _package_names(checkout),
                                _go_programs(checkout.path), ours.programs, _publishes(checkout, ours))
            steps = _with_main_files(steps, checkout, markdown)
        except ValueError as e:
            raise UnrotError(f"{_clean(str(rel))}: {e}") from None
    # Else a local folder, which may have a slug too. On a Mac, `tmp` is behind a link.
    cloned = checkout.path.is_relative_to(Path(tmp).resolve())
    # A folder is run as it is, so the commit it is on would say too little.
    yours = "in your copy of" if checkout.top else "your copy of"
    what = (f"{where} @ {checkout.sha[:12]}" if cloned and checkout.sha
            else f"{checkout.path} ({yours} {checkout.slug})" if checkout.slug else where)
    to_run = sum(s.script is not None for s in steps)
    part = sum(s.script is not None and s.unverified is not None for s in steps)
    print(f"unrot: {_clean(what)}, {_clean(str(rel))}: {to_run} of {len(steps)} blocks to run"
          f"{f' ({part} not to the end)' if part else ''}",
          file=sys.stderr)
    target = report.Target(kind="github" if cloned else "local", slug=checkout.slug,
                           path=None if cloned else str(checkout.path), ref=args.ref,
                           sha=checkout.sha, within=checkout.within)
    if not cloned:
        checkout = _named_by_readme(checkout, steps)
    tested, other, behind = _as_cloned(checkout, steps)
    mine = f"the copy of {checkout.slug}" if cloned else "your copy"
    note = None if other is None else (
        f"the README clones {other} from GitHub, so what comes after that is tested there, not in {mine}"
        + (f"; if this is a fork of it, it may be behind: update it (git pull https://github.com/{other}), "
           f"and unrot takes {mine} instead" if behind else "")
        if tested is checkout or not any(cloned_slugs(s.script or "", as_root=False) for s in steps) else
        f"the README clones {other}: that is the same project, so unrot takes {mine} instead")
    return _Loaded(tested, target, rel, markdown, steps, _start_in_repo(steps, tested.slug), note)


def _clones_the_original(checkout: Checkout, steps: list[Step]) -> str | None:
    """What to know if the README of a folder in a repo clones that repo."""
    if not checkout.inside or not any(clones_itself(s.script or "", checkout.inside) for s in steps):
        return None
    return (f"this is a folder of {checkout.inside}, so the README's `git clone` gets that repo from GitHub, "
            "not your copy; to test your copy, run unrot on the repo's top folder with --file")


# Leftovers of tools, which no README step is about.
_CACHES = re.compile(r"__pycache__|\..*_cache|\.DS_Store|\.idea|\.vscode|\.coverage|.*\.(?:pyc|log|egg-info)")


def _shown_on_github(checkout: Checkout, name: str | None) -> str | None:
    """GitHub shows .github/README.md rather than the one at the top, which is
    the one that unrot runs."""
    if name is not None or not (checkout.path / ".git").exists():
        return None
    at_top, shown = ([p for p in _entries(checkout.path / where) if p.name.lower() in _README_NAMES]
                     for where in ("", ".github"))
    if not at_top or not shown or shown[0].resolve() == at_top[0].resolve():
        return None
    return (f"GitHub shows .github/{shown[0].name} on the project's page, but unrot takes the one at the "
            f"top: for the other, add --file .github/{shown[0].name}")


def _left_behind(checkout: Checkout) -> str | None:
    """What of the folder a new user doesn't have, so the README didn't get it."""
    names = sorted(n for n in checkout.ignored if not _CACHES.fullmatch(n.rpartition("/")[2]))
    if not names:
        return None
    return f"left out what git ignores in your folder, as a new user doesn't have it: {_some(names)}"


def _from_github(checkout: Checkout, ran: list[Step], shell: ShellSession) -> str | None:
    """What to know if one of the steps that ran got the project from GitHub itself."""
    slugs = {checkout.slug, checkout.also}
    if not any(past_the_copy(s.script or "", slugs, "") for s in ran):
        return None
    branch = shell.copy_branch()
    lines = [str(s.block.start_line) for s in ran if past_the_copy(s.script or "", slugs, branch)]
    if not lines:
        return None
    return (f"the step{'s' * (len(lines) > 1)} at line{'s' * (len(lines) > 1)} {', '.join(lines)} "
            f"get{'s' * (len(lines) == 1)} this project from GitHub, not your copy (unrot only stands in for "
            "a plain `git clone` and pip): what you haven't pushed isn't tested there")


def _links_to_github(checkout: Checkout, step: Step) -> bool:
    """Whether a step downloads a file of this project from GitHub."""
    script = (step.script or "").lower()
    return checkout.slug is not None and re.search(
        rf"raw\.githubusercontent\.com/{re.escape(checkout.slug)}/|github\.com/{re.escape(checkout.slug)}/"
        r"(?:raw|archive|tarball|zipball)/", script) is not None


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def _not_copied(checkout: Checkout, steps: list[Step]) -> str | None:
    """What of the repo around a folder the README didn't get, though a reader may."""
    if checkout.top is not None:
        notes = []
        if new := [n for n in new_beside(checkout) if not _CACHES.fullmatch(n.rpartition("/")[2])]:
            notes.append(f"left out what is new outside {checkout.within} and not in git yet (if a step "
                         f"needs it, `git add` it): {_some(new)}")
        if hidden := hidden_beside(checkout):
            notes.append(f"left out the files outside {checkout.within} in which git is told to ignore your "
                         f"changes (skip-worktree or assume-unchanged), or that it has encrypted, as they "
                         f"may hold secrets: {_some(hidden)}")
        return "; ".join(notes) or None
    if not any(re.search(r"(?<![\w.])\.\./", s.script or "") for s in steps):
        return None
    top = top_folder(checkout.path)
    if top in (None, checkout.path) or (why := left_alone(checkout.path, top)) is None:
        return None
    return (f"only this folder was copied, not the repo around it ({top}), as {why}: a step that uses "
            "`../` may not find what is there")


def _copying(checkout: Checkout) -> str | None:
    """What to say before the copy: always that more goes along than the folder that was
    given, and how much it is if that takes a while."""
    size, files = copy_size(checkout)
    much = f" ({size / 1e9:.1f} GB, {files:,} files)" if size >= BIG_COPY or files >= MANY_FILES else ""
    if checkout.top is not None:
        return (f"copying the repo around {checkout.within} into the container too: {checkout.top}, "
                f"what git tracks there and its history{much}")
    return f"copying the folder into the container{much}" if much else None


def _metadata_open(shell: ShellSession | None) -> str | None:
    if shell is None or shell.metadata_open is None:
        return None
    return ("on a cloud machine, the README's commands could ask for its credentials (169.254.169.254): "
            + shell.metadata_open)


def _picks(name: str, script: str) -> set[bool]:
    """For each line that installs this package from PyPI: whether it picks a version, as `demo==1.0` does."""
    lines = split_lines(script.replace("\\\n", " "))
    return {picks_version(name, line) for line in lines if pip_installs(name, line)}


def _not_found(output: str) -> str:
    """The package that pip says it can't find: in `pip install demo or demo2` that is `or`."""
    found = re.findall(r"^ERROR: No matching distribution found for (\S+)",
                       "\n".join(report.screen_lines(output)), re.MULTILINE)
    return found[-1] if found else ""


def _released(own: set[str], script: str, ours: Published, failed: bool = True,
              not_there: str = "") -> str | None:
    """What to know if a step fails after one of these commands that ran installed the project
    from PyPI, npm or the like: the README may be about a version that isn't out yet. If none `failed`
    for certain, only if no command may have worked with the repo's own copy. `not_there`: what pip
    didn't find, or the command that failed because a package doesn't exist."""
    found = next(((n, "PyPI") for n in sorted(own) if failed and _picks(n, script) == {False}
                  and not installs_repo(script)), None)
    if found is None and not _BY_FOLDER.search(script):
        found = installs_release(script, own, ours)
    if found and any(package_name(re.split(r"[\[=<>~!]", w)[0]) == package_name(found[0])
                     for w in not_there.split()):
        return (f"{found[1]} has no {found[0]} that fits: if you haven't released it yet, the step works "
                "once you do")
    return found and (f"the README installs {found[0]} from {found[1]}, so what uses it ran with its last "
                      "release, not your copy: what is only in your copy works once you release it")


def _went_wrong_at(r: report.RunReport) -> int:
    """How many blocks there are up to the last one that failed, or whose error isn't clear."""
    if r.failed:
        return len(r.blocks)
    return max((n for n, b in enumerate(r.blocks, 1)
                if b.reason == UNCLEAR_ERROR and b.exit_code and not b.for_contributors), default=0)


def _old_release(checkout: Checkout, steps: list[Step], python: int | None,
                 shell: ShellSession) -> str | None:
    """What to know if the README installed an older release of the project from
    PyPI, as the newest needs another Python. Only asks if the repo does too."""
    name, requires = _own_package(checkout), _requires_python(checkout)
    if not name or not requires or python is not None and allows(requires, python) or any(
            picks_version(name, s.script or "") for s in steps):
        return None
    old = shell.old_release(name)
    return old_release_note(old) if old else None


def _ask_registries(r: report.RunReport, steps: list[Step], shell: ShellSession,
                    another: Callable[[], ShellSession], markdown: str, ours: Published,
                    own: set[str], elsewhere: bool) -> None:
    """Ask PyPI and npm for what the install commands name that didn't run to their end. A step that ran out
    of time may have taken the container with it, just when others weren't reached: then from `another`."""
    asked: list[Asked] = []
    with contextlib.suppress(UnrotError), _judging():
        asked = to_ask(r, steps, inline_code(markdown) + inline_code(markdown, tables=True), markdown, ours,
                       own, elsewhere)
    names = sorted({p.question for a in asked for p in a.packages})[:MOST_NAMES]
    if names:
        print(f"unrot: asking PyPI or npm whether they have {', '.join(names)} ...", file=sys.stderr)
    said = ""
    if names and shell.container_id is not None:
        said = shell.ask_registries(names)
    elif names:
        with contextlib.suppress(SessionError), another() as fresh:
            said = fresh.ask_registries(names)
    if asked:
        with contextlib.suppress(UnrotError), _judging():
            cant_work(r, steps, asked, said, markdown, own)


def _ask_parsers(r: report.RunReport, steps: list[Step], shell: ShellSession, markdown: str,
                 names: set[str], worked: list[str], left: Callable[[], float], folder: Path | None) -> None:
    """Take in which lines that weren't run the project's own programs wouldn't take from anyone, and note
    which commands of a sentence or a table they don't have."""
    lines: list[Call] = []
    beside: list[Call] = []
    wanted: dict[str, int] = {}
    held = any(b.status == COULDNT_VERIFY and not b.for_contributors for b in r.blocks)
    codes = [c for tables in (False, True) for c in inline_code(markdown, tables=tables)
             if " " in c.text and not for_contributors(c.headings)]
    has = shell.commands_of(names, in_folder=True) if (held or codes) and left() > 0 else ()
    with contextlib.suppress(UnrotError), _judging():
        lines = report.lines_not_tried(r, steps, has, names) if held else []
        beside = [] if report.left_to_install(r, steps, names) else [
            c for c in inline_calls(codes, has) if c not in lines]
        wanted = report.programs_to_find(r, steps, markdown, names) if held else {}
    if wanted and left() > 0 and shell.packages_of(names):
        lacking = shell.lacks(wanted)
        r.notes += [f"line {at}: there is no command `{program}` after the README's installs"
                    + (f", only {', '.join(f'`{p}`' for p in has[:5])}" if has else "")
                    for program, at in wanted.items() if program in lacking][:3]
    if not lines and not beside:
        return
    print("unrot: asking its programs' parsers about the commands that didn't run ...", file=sys.stderr)
    refusals = shell.refusals(lines + beside, min(2 * REFUSED_TIMEOUT, max(1.0, left())))
    with contextlib.suppress(UnrotError), _judging():
        refusals = [x for x in refusals if not may_know_better(x, markdown, [s.block for s in steps], names,
                                                               worked)
                    and not (x.kind == "module" and folder and has_module(folder, x.call))]
        for refusal in refusals:
            if refusal.call in lines:
                report.refuses(r, refusal, steps)
        r.notes += not_there([x for x in refusals if x.call in beside and x.kind == "command"])


def _try_starts(r: report.RunReport, steps: list[Step], shell: ShellSession, markdown: str,
                names: set[str], examples: list[Example], ran: list[str], worked: list[str],
                left: Callable[[], float]) -> None:
    """Load what the README shows of the project's own package and no step ran: its programs, and the
    modules that its Python examples import. And start what an app of the reader's is to start. It is the
    last question, as one that hangs takes the shell with it."""
    programs: dict[str, int | None] = {}
    modules: dict[str, int] = {}
    apart: dict[str, tuple[int, str]] = {}
    apps: list[AppStart] = []
    unsaid: list[str] = []
    has = shell.commands_of(names) if r.steps_work else ()
    with contextlib.suppress(UnrotError), _judging():
        blocks = [s.block for s in steps if not block_for_contributors(s.block) and not left_out(s.block)
                  and not (s.skip_reason or "").endswith("not commands")]  # but a folder tree, say
        inline = [c for c in inline_code(markdown) if not for_contributors(c.headings)]
        programs = dict([*programs_not_run(has, ran, blocks, inline, names).items()][:MOST_PROGRAMS])
        modules = example_imports(examples) if r.steps_work else {}
        called = names_called(ran)
        now = [b for b in blocks if not for_another_version(b)]
        apart = {p: it for p, it in runs_apart(now, names).items() if p not in called}
        apps = [a for a in app_starts(now, names, markdown, installed_as(names, (
            s.script or "" for s in steps if not block_for_contributors(s.block)))) if not a.ran_in(worked)
                ][:MOST_APPS]
        if not (programs or apart or called & {*has} or programs_not_run(
                has, [], [s.block for s in steps], inline_code(markdown), names)):
            unsaid = [*has[:MOST_PROGRAMS]]

    def load(programs: Collection[str], modules: Collection[str], package: str = "",
             app: AppStart | None = None) -> Start | None:
        starts = shell.try_start(names, programs, modules, min(
            APART_TIMEOUT if package else START_TIMEOUT, max(1.0, left())), package, app)
        with contextlib.suppress(UnrotError), _judging():
            return next((x for x in starts if missing_need([x.error]) is None
                         and cant_start(x, markdown, names, alone=bool(package))), None)
        return None

    if (programs or modules or apart or apps or unsaid) and left() > 0:
        print(f"unrot: checking that what {report.about(r.readme, 'the README')} installs can start ...",
              file=sys.stderr)
    if (programs or modules) and left() > 0 and (start := load(programs, modules)):
        again: Start | None = start
        if any(report.may_have_changed(n, steps, r.blocks) for n in {*names, start.package} - {""}):
            # What is there may be a contributor's clone. Does the reader's release fail in the same way?
            users = [s.script or "" for s in steps if not block_for_contributors(s.block)]
            release = installed_as(names, users) or next(
                (n for n in sorted(names) if any(pip_installs(n, s) for s in users)), "")
            again = load([start.program], [start.module], release) if release and left() > 0 else None
        elif shell.enter_venv_with(module=start.module.partition(".")[0]):
            # `uv add demo x`: the reader's Python is that one, and may have what the other lacks.
            again = load([start.program] if start.program else [], [start.module])
            shell.leave_venv()
        if again and again.error.partition(" (")[0] == start.error.partition(" (")[0]:
            report.wont_start(r, start, steps, programs.get(start.program) or modules.get(start.module))
    if unsaid and not r.failed and left() > 0 and (start := load(unsaid, [])) and not any(
            report.may_have_changed(n, steps, r.blocks) for n in {*names, start.package} - {""}):
        r.notes.append(f"the README installs a program that it never has anyone run, `{start.program}`, and "
                       f"that can't start: it needs {what_it_needs(start)}")
    for app in apps:
        if not r.failed and left() > 0 and (start := load([], [], app.package, app)) and not (
                start.refused and any(b.start_line <= app.line <= b.end_line and brought_otherwise(b)
                                      for b in blocks)):
            report.wont_start(r, start, steps, app.line, alone=True, started=True)
    if apart and {*apart}.isdisjoint(a.program for a in apps) and not r.failed and left() > 0:
        # `uvx` gives each program an environment of its own. One is enough.
        program, (at, package) = next(iter(apart.items()))
        if start := load([program], [], package):
            report.wont_start(r, start, steps, at, alone=True)


def _advice(target: report.Target, markdown: str, steps: list[Step], image: str | None = None) -> list[str]:
    """What a step can't show. How a line does on another machine is only for its owner, and
    another `image` than unrot's may not have `python` either."""
    with contextlib.suppress(UnrotError), _judging():
        return outside_blocks(markdown, steps) + (
            python_or_python3(markdown, steps) if target.kind == "local" and image is None else [])
    return []


# With another branch or version of the project there may be other files.
_ANOTHER_STATE = re.compile(r"\bgit (?:checkout|switch|reset|pull|fetch|worktree|lfs)\b"
                            r"|\bgit clone\b[^\n]*\s(?:-b|--branch|--sparse|--no-checkout|-n)(?=[\s=])")


def _lacks_files(checkout: Checkout, r: report.RunReport, steps: list[Step], own: Collection[str],
                 markdown: str) -> None:
    """Take in which steps are to run a file that the project, which the README has its reader clone, doesn't
    have."""
    scripts = [s.script or "" for s in steps if s.script is not None]
    cloned = [package_name(name) for text in scripts for name in report.repos_cloned(text)]
    ours = {*map(package_name, own), package_name(checkout.name)} | (
        {package_name(checkout.slug.rpartition("/")[2])} if checkout.slug else set())
    if checkout.top or checkout.partial or not cloned or not ours.issuperset(cloned) or any(
            map(_ANOTHER_STATE.search, scripts)):
        return
    with contextlib.suppress(OSError):
        files = project_files(checkout.path, checkout.ignored)
        git_ignores = _ignores(checkout.path)
        if files:
            report.lacks_file(r, steps, lambda command, said: None if (
                path := lacks_what_it_runs(command, said, markdown, files)) is None or git_ignores(path)
                else path)


def _ignores(root: Path) -> Callable[[str], bool]:
    """Whether a path may be one that the project's .gitignore is about: a step or a tool makes that one."""
    with contextlib.suppress(OSError):
        said = (root / ".gitignore").read_text("utf-8", "replace")[:100_000].splitlines()
        patterns = [line.strip().strip("/") for line in said if line.strip() and line[0] not in "#!"]
        return lambda path: any(fnmatch.fnmatch(part, p) for p in patterns
                                for part in (path, *path.split("/"), posixpath.dirname(path)))
    return lambda path: False


def _files_elsewhere(checkout: Checkout, r: report.RunReport, steps: list[Step]) -> list[str]:
    """The notes on paths that the steps which didn't work name, and that are wrong."""
    with contextlib.suppress(UnrotError, OSError), _judging():
        wrong = [(s, report.screen_lines(b.output)[-report.TAIL_LINES:] if b.output else None)
                 for s, b in zip(steps, r.blocks, strict=True) if b.status in ("fail", COULDNT_VERIFY)
                 and (b.output or (b.reason or "").startswith(YOUR_FILE))]
        if wrong and not checkout.top:  # else its paths may be from either folder
            return files_elsewhere(wrong, project_files(checkout.path, checkout.ignored),
                                   _repo_files(checkout.path))
    return []


def _plan(args: argparse.Namespace) -> int:
    """Always exit 0: a plan has no verdict."""
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        loaded = _load(args, tmp)
        advice = _advice(loaded.target, loaded.markdown, loaded.steps)
        more = advice + [note for note in (
                                  _shown_on_github(loaded.checkout, args.file),
                                  _clones_the_original(loaded.checkout, loaded.steps),
                                  _left_behind(loaded.checkout), lacks_parts(loaded.checkout.path),
                                  _not_copied(loaded.checkout, loaded.steps), loaded.clone_note) if note]
        if args.json:
            report.print_json(report.plan_json(loaded.rel, loaded.steps, loaded.target, loaded.start_in_repo,
                                               more))
        else:
            report.print_plan(loaded.rel, loaded.steps, loaded.start_in_repo, more)
    return EXIT_PASS


def _run(args: argparse.Namespace, loaded: _Loaded | None = None,
         take: Callable[[report.RunReport, ShellSession | None, dict[int, str]], None] | None = None) -> int:
    """`unrot fix` runs what it has `loaded`, and has the report go to `take`, while the container is still
    there, instead of printing it. With the folders in which the steps ended that went wrong."""
    started = time.monotonic()
    key = take_key(args.ai)
    claude = connect(key) if key is not None else None
    if args.ai_limit is not None and claude is None:
        raise UnrotError("--ai-limit needs --ai")
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        checkout, target, rel, markdown, steps, start_in_repo, clone_note = loaded or _load(args, tmp)
        runnable = [s for s in steps if s.script is not None]
        inside = _clones_the_original(checkout, steps)
        annotated = _annotation_path(checkout, rel)
        linked = str(rel) if _is_link(checkout.path, args.file, rel) else None
        rel = Path(_clean(str(rel)))  # from here on only printed
        the_readme = report.about(rel, "the README")
        own = _package_names(checkout)
        ours, has_go = published(checkout.path), _go_programs(checkout.path)
        around, built = _published_around(checkout), built_here(checkout.path)

        # `make install` there may be for that one.
        other = next((s.block.start_line for s in steps if clones_another(s.block.text, checkout.slug)
                      or _UNPACKS.search(s.block.text)), None)

        def builds(tool: str, line: int) -> bool:
            return (other is None or line < other) and (tool in ours.programs or built(tool))

        # As for the packages, below.
        program = None if args.strict or take is not None else OwnProgram(
            checkout.slug or "", own, ours, markdown, checkout.path, built, has_go)
        python = IMAGE_PYTHON if args.image is None else None
        # What the README leaves out of a Node.js project, a strict run and `unrot fix` have it say.
        node = Repairs(markdown) if args.image is None and not args.strict and take is None else None
        lacks_python: int | None = None  # the one that the README asks for, if it couldn't be installed
        # In another repo, a missing branch is the README's mistake.
        copy = NEW_CLONE if any(
            clones_another(s.script or "", checkout.slug) or makes_repo(s.script or "") for s in runnable
        ) else Copy(partial=checkout.partial, newest=checkout.newest,
                    made=makes_branches("\n".join(s.script or "" for s in runnable)))
        copy = replace(copy, origin=checkout.slug if target.kind == "local" else None)
        knows_copy = False

        results: dict[int, BlockResult] = {}
        ran_late: list[str] = []
        ran_again: set[int] = set()  # the blocks of that, by index
        went_back: list[int] = []  # lines of steps that begin elsewhere than where the ones above ended
        made_again: list[int] = []  # those of them that begin with a `mkdir`
        terminals: list[str] = []
        in_venv: dict[str, list[int]] = {}  # what only worked in a virtual environment, and where
        only_in_new: dict[int, report.Terminal] = {}  # with --strict, instead of a note
        as_root: list[int] = []
        ended: dict[int, str] = {}  # the folder in which a step went wrong, for `unrot fix`
        lacking: dict[int, list[BlockResult]] = {}  # how blocks failed before unrot installed a tool

        def finish(results: dict[int, BlockResult], out_of_time: int | None = None,
                   mismatches: dict[int, Mismatch] | None = None, shell: ShellSession | None = None,
                   left: Callable[[], float] = lambda: 0) -> report.RunReport:
            if (typed := _events(steps, results, markdown)) and args.strict:
                results = {**results, **{i: as_typed for i, (_, _, as_typed) in typed.items()}}
            no_man = {i: line for i, ran in results.items() if ran.ok and (line := no_manual(ran.output))}
            # It exits with 0, but nobody can say whether there is such a page.
            results = {**results, **{i: replace(results[i], extra_line=results[i].extra_line or line)
                                     for i, line in no_man.items()}}
            with _judging():
                r = report.build(rel, steps, results, out_of_time, args.total_timeout, mismatches, markdown,
                                 own, python, args.strict, copy, lacking, ours.programs, lacks_python,
                                 _publishes(checkout, ours), builds=builds, folders=ours.has,
                                 terminals=only_in_new, late=ran_again,
                                 got=program.got if program else ())
            if shell is not None and (tools := report.tools_for_your_files(steps, markdown)):
                report.without_tools(r, tools, shell.lacks(tools.values()))
            with contextlib.suppress(UnrotError), _judging():
                report.name_own_code(r, _in_repo(checkout, steps), own)
                if not r.failed:
                    _lacks_files(checkout, r, steps, own, markdown)
            if shell is not None and not r.failed:
                beside = published(checkout.top).packages if checkout.top else ()
                _ask_registries(r, steps, shell, lambda: ShellSession(image, limits=limits), markdown,
                                replace(around, packages={*around.packages, *beside}), own,
                                any(other_index(f) for f in (checkout.path, checkout.top) if f))
            old_release = shell and _old_release(checkout, runnable, python, shell)
            if shell is not None and r.only_installs:
                print(f"unrot: checking that what {the_readme} installs can be imported ...", file=sys.stderr)
                tried = shell.try_import(own)
                # Without a GPU or a screen it can't work here.
                if tried and (tried.error is None or missing_need([tried.error]) is None):
                    r.imported = tried
            # For another Python, pip may have brought an old release.
            if shell is not None and left() > 0 and (
                    python is None or allows(_requires_python(checkout), python)):
                names = (own | {_own_package(checkout)}) - {""}
                examples: list[Example] = []
                script = "\n".join(s.script or "" for s in runnable)
                with contextlib.suppress(UnrotError), _judging():
                    shown = [s.block for s in steps if s.script is None and example_for_users(s.block)]
                    examples = python_examples(shown)
                    r.notes += invalid_examples(b for b in shown if not left_out(b))
                    r.notes += undefined_names(examples, markdown)
                # The examples are for the newest release, not for `demo==1.0`, another way to install it.
                if old_release or any(
                        len(_picks(name, script)) == 2 and not shell.is_newest(name) for name in names):
                    examples = []
                if examples:
                    print("unrot: comparing the Python examples with its source ...", file=sys.stderr)
                    told = shell.check_examples(names, examples, min(READ_TIMEOUT, max(1.0, left())))
                    with contextlib.suppress(UnrotError), _judging():
                        r.notes += examples_notes(told, examples, markdown)
                ran = [s.script or "" for s in steps if s.block.index in results]
                worked = [s.script or "" for s in steps if (it := results.get(s.block.index)) and it.ok]
                if not old_release and not r.failed:
                    _ask_parsers(r, steps, shell, markdown, names, worked, left,
                                 checkout.top or checkout.path)
                if not old_release and not r.failed:
                    _try_starts(r, steps, shell, markdown, names, examples, ran, worked, left)
            if python is not None and python != IMAGE_PYTHON:
                r.notes.append(f"ran with Python 3.{python}, which the README asks for")
            if lacks_python is not None:
                r.notes.append(f"couldn't install Python 3.{lacks_python}, which the README asks for, so "
                               f"this ran with Python 3.{python}")
            r.notes += [old_release] if old_release else []
            r.notes += _advice(target, markdown, steps, args.image)
            r.notes += _files_elsewhere(checkout, r, steps)
            r.notes += report.only_prepared(r, steps)
            r.notes += ran_late
            if as_root:
                r.notes.append(f"line{'s' * (len(as_root) > 1)} {', '.join(map(str, sorted(as_root)))} only "
                               f"work{'s' * (len(as_root) == 1)} as root: unrot put `sudo` in front")
            if went_back:
                r.notes.append(f"line{'s' * (len(went_back) > 1)} {', '.join(map(str, went_back))}: the "
                               "steps above end in another folder, so unrot went back to where one of them "
                               "began. If all is for one terminal, a `cd` back is missing" + (
                                   f", and line{'s' * (len(made_again) > 1)} "
                                   f"{', '.join(map(str, made_again))} may need `mkdir -p`, as the folder "
                                   "can be there by then" if made_again else ""))
            if node is not None:
                r.notes += [*node.notes, *(
                    f"line {line} still failed then. That may come from the repair, so its first error "
                    "is shown" for line in node.unmended.values())]
            r.notes += program.notes if program is not None else []
            r.notes += [*terminals, *(_venv_note(what, lines) for what, lines in in_venv.items())]
            r.notes += [_event_note(*typed[i][:2], args.strict)
                        for s in steps if (i := s.block.index) in typed]
            if no_man:
                r.notes.append("what `man` shows isn't checked: unrot's container has no manual pages")
            r.notes += [note for note in (
                    _shown_on_github(checkout, args.file), inside, _left_behind(checkout),
                    lacks_parts(checkout.path), _not_copied(checkout, runnable),
                    _metadata_open(shell)) if note]
            if target.kind == "local" and not old_release and (
                    released := _released(own, "\n".join(
                        s.script or "" for s, b in [*zip(steps, r.blocks, strict=True)][:_went_wrong_at(r)]
                        if b.status not in ("skipped", "not reached")), ours, r.failed, next(
                            (_not_found(b.output or "") or b.command or "" for b in r.blocks
                             if b.status == "fail" and b.evidence_reason == PACKAGE.what), ""))):
                r.notes.append(released)
            if target.kind == "local" and shell is not None and (past := _from_github(
                    checkout, [s for s in runnable if s.block.index in results], shell)):
                r.notes.append(past)
            if target.kind == "local" and any(
                    b.status == "fail" and b.evidence_reason == LINK.what and _links_to_github(checkout, s)
                    for s, b in zip(steps, r.blocks, strict=True)):
                r.notes.append(f"if {checkout.slug} isn't public yet, or you haven't pushed that file, the "
                               "link to it works once you have")
            if target.kind == "local" and not (checkout.slug or checkout.inside) and any(
                    b.status == "fail" and b.evidence_reason == NO_REPO.what for b in r.blocks):
                r.notes.append("if that repository is this project and isn't public yet, set it as the "
                               "folder's `origin` (git remote add origin <its address>): the README then "
                               "gets your copy")
            if clone_note and any("fatal: " not in results[s.block.index].output for s in runnable
                                  if s.block.index in results and cloned_slugs(s.script or "")):
                r.notes.append(clone_note)
            if take is not None:
                r.target, r.duration = target, time.monotonic() - started
                take(r, shell, ended)
                return r
            if claude is not None and r.verdict == COULDNT_VERIFY and not r.steps_work:
                if shell is not None:
                    shell.close()  # the README's time is over, also for what it left running
                print(f"unrot: asking {MODEL_NAME} for a second look; this sends {the_readme}, all that the "
                      "commands printed, file names and the project files it opens to Anthropic ...",
                      file=sys.stderr)
                r.ai = look(claude, args.ai_limit or DEFAULT_LIMIT, markdown, r.blocks, steps, checkout.path,
                            cloned=target.kind == "github", linked=linked,
                            beside=[checkout.top / name for name in checkout.beside] if checkout.top else ())
            elif claude is not None:
                r.ai = Look(NOT_ASKED, note=_NOT_ASKED.get(r.verdict, "unrot's own rules had an answer"))
            r.target, r.duration = target, time.monotonic() - started
            return r

        def show(r: report.RunReport) -> int:
            if take is not None:  # it has the report, and prints what it makes of it
                return EXIT_FAIL if r.failed else EXIT_PASS
            if not args.json:
                report.print_table(r, args.show_output)
            if args.annotations:
                for line in _github_annotations(annotated, r):
                    print(line, file=sys.stderr if args.json else sys.stdout)
                summary.write(annotated, r)
            if args.json:  # last: what goes wrong before it prints an object of its own
                report.print_json(report.to_json(r))
            return EXIT_FAIL if r.failed else EXIT_PASS

        if not runnable:
            return show(finish({}))

        image = ensure_image(args.image)
        mismatches: dict[int, Mismatch] = {}
        out_of_time: int | None = None  # index of the block that the total budget cut off, or didn't reach
        # The time budget starts after the setup, whose steps have limits of their own.
        lifetime = max(DEFAULT_LIFETIME, args.total_timeout + 3600)
        limits = Limits(args.memory, args.pids_limit, args.cpus, args.runtime)
        if target.kind == "local" and (copying := _copying(checkout)) is not None:
            print(f"unrot: {_clean(copying)} ...", file=sys.stderr)
        with ShellSession(image, checkout=checkout, start_in_repo=start_in_repo, lifetime=lifetime,
                          limits=limits) as shell:
            if python is not None and (
                    asks := python_for(markdown, _project(checkout, "requires-python"), python)) is not None:
                print(f"unrot: installing Python 3.{asks}, which {the_readme} asks for ...", file=sys.stderr)
                if shell.use_python(asks):
                    python = asks
                else:
                    lacks_python = asks
            engines = _setting(checkout, "package.json", "engines", "node")
            if args.image is None and (major := node_for(markdown, engines)) is not None:
                print(f"unrot: installing Node.js {major}, which {the_readme} asks for ...", file=sys.stderr)
                terminals.append(
                    f"ran with Node.js {major}, which the README asks for" if shell.use_node(major) else
                    f"couldn't install Node.js {major}, which the README asks for, so this ran with Node.js "
                    f"{IMAGE_NODE}")
            if apt_without_update(steps) is not None:
                print("unrot: running apt update first ...", file=sys.stderr)
                shell.update_apt()
            # The README's budget starts once the container is up: building
            # or pulling the image and copying the repo aren't its fault.
            budget = Budget(args.total_timeout, args.block_timeout)

            def still_running(step: Step) -> contextlib.AbstractContextManager[None]:
                return still(f"running {rel}:{step.block.start_line}", STILL_RUNNING, budget.step()[0])

            def judged(results: dict[int, BlockResult], mismatches: dict[int, Mismatch],
                       late: Collection[int]) -> dict[int, report.BlockReport]:
                with _judging():
                    r = report.build(rel, steps, results, mismatches=mismatches, markdown=markdown, own=own,
                                     python=python, strict=args.strict, copy=copy, lacking=lacking,
                                     programs=ours.programs, lacks_python=lacks_python, folders=ours.has,
                                     terminals=only_in_new, late=late,
                                     got=program.got if program else ())
                return {b.index: b for b in r.blocks}

            def fails(step: Step, results: dict[int, BlockResult]) -> bool:
                b = judged(results, mismatches, ran_again)[step.block.index]
                return "fail" in (b.status, b.supplied.status if b.supplied else None)

            in_project: str | None = None  # the tool whose project of the reader's the shell went to
            beside_uv: str | None = None  # npm, go or cargo, if one has a project in the same folder
            in_folder = False  # a `cd your-project` went to the reader's project
            in_files = False
            has = _repo_has(checkout)
            back_for_repo = False  # a step after that worked on the repo
            made: set[str] = set()  # the files that the README wrote since then
            at_root = False  # a block used what is in the repo's top folder
            # Blocks that call a tool that isn't there yet, and from which script line on, if not all.
            too_early: list[tuple[str, Step, int]] = []
            before_setup: set[int] = set()  # those of them that lack a module, not a program
            in_repo = not start_in_repo or uses_repo(markdown)
            cloned_to: str | None = None
            began: list[str] = []  # the folders in which the steps began
            left: tuple[str, str] | None = None  # by a step that failed: where it began, and where it ended
            headings = heading_lines(markdown)

            def in_terminal(step: Step, ran: Ran) -> None:
                """Notes that a step only worked as in a new terminal or in a virtual environment, if the
                README doesn't say so."""
                if ran.in_venv is not None and not _says_venv(step, markdown, ran.in_venv[0]):
                    what, line = ran.in_venv
                    if args.strict and ran.without_it is not None:
                        only_in_new[step.block.index] = report.Terminal(
                            what, line, ran.without_it, NEEDS_VENV)
                        return
                    in_venv.setdefault(what, []).append(line)
                if ran.new_terminal is None or _says_new_terminal(step, markdown):
                    return
                if args.strict and ran.without_it is not None:
                    tool, _, line = ran.new_terminal
                    only_in_new[step.block.index] = report.Terminal(tool, line, ran.without_it)
                else:
                    terminals.append(_terminal_note(ran.new_terminal))

            def run_late(tool: str, step: Step, first: int, why: str, last: bool) -> bool:
                """Runs a step again, or its rest, now that the tool is there. `last`: after all the others.
                Then how that goes counts, though it blames nothing (report.build, `late`). Before that it
                only does if it works, or needs what only the reader has. False if the shell is gone."""
                nonlocal results, mismatches
                print(f"unrot: running {rel}:{step.block.start_line} again, now with {tool} ...",
                      file=sys.stderr)
                if step.files:
                    shell.write_files(step.files, outside=not in_repo, needs=_needs(step))
                with still_running(step):
                    # No more repairs of a Node.js project.
                    ran = run_step(shell, step, steps, budget, markdown, own, ours, program=program)
                if first:  # the output above that line is of the first time
                    ran = replace(ran, since=max(ran.since, step.readme_line(first),
                                                 key=lambda line: report.place_in(step, line)))
                if ran.result.shell_exited or ran.result.timed_out and not ran.result.went_on:
                    return False
                i, mismatch = step.block.index, _differs(step, ran)
                now = {**results, i: ran.result}
                differ = {**mismatches, i: mismatch} if mismatch else mismatches
                before, after = judged(results, mismatches, ran_again), judged(now, differ, {*ran_again, i})
                worse = any(b.status == "fail" != before[n].status or b.status == COULDNT_VERIFY
                            and before[n].reason in ONLY_THE_READER and b.reason not in ONLY_THE_READER
                            for n, b in after.items())
                works = ran.result.ok and not mismatch or after[i].reason in ONLY_THE_READER
                # Not if it still is SHOWN_FIRST: the setup didn't bring that module.
                if not ran.lacked and not worse and (works or last and after[i].reason != SHOWN_FIRST):
                    results, mismatches = now, differ
                    if node is not None:
                        node.unmended.pop(i, None)
                    if last:
                        ran_again.add(i)
                    as_root.extend(ran.as_root)
                    in_terminal(step, ran)
                    ran_late.append(f"line {step.block.start_line} uses {tool}{why}")
                return True

            for n, step in enumerate(runnable):
                # A reader who took the way to install it that unrot left out had the tool by then.
                ready = [late for late in too_early if late[1].block.index not in before_setup
                         and _left_its_install(*late[:2])]
                ready = [late for late in ready if not shell.lacks({late[0]})]
                too_early = [late for late in too_early if late not in ready]
                if budget.left() > 0 and not all(run_late(*late, _OTHER_WAY, last=False) for late in ready):
                    break
                if budget.left() <= 0:
                    out_of_time = step.block.index
                    break
                yours = target.kind == "local" and not {checkout.slug, checkout.also}.isdisjoint(
                    cloned_slugs(step.script or "", as_root=False))
                print(f"unrot: running {rel}:{step.block.start_line}: {_first_command(step)} ..."
                      + (" (it gets your copy, not GitHub's)" if yours else ""), file=sys.stderr)
                if checkout.slug and (name := clones_into(step.script or "", checkout.slug)):
                    # A reader who gets to "Contributing" isn't in the repo yet.
                    shell.leave_repo(name)
                if cloned_to is not None:
                    shell.enter_clone(cloned_to, paths_here(step.script or ""), checkout.within)
                if checkout.slug:
                    cloned_to = clone_folder(step.script or "", checkout.slug) or cloned_to
                if start_in_repo and (to := enters_from_above(step.script or "", checkout)) is not None:
                    shell.leave_for(to[0], [] if at_root else _needs(step, to[1]), to[2])
                else:
                    at_root = at_root or _uses_root(checkout, step)
                in_new_terminal = n > 0 and _NEW_TERMINAL.search("\n".join(split_lines(markdown)[
                    runnable[n - 1].block.end_line:step.block.start_line - 1])) is not None
                # A new section starts afresh, and so does "In another terminal:". Else a reader stays
                # where the last block left them.
                if not args.strict or in_new_terminal or _new_section(
                        runnable[:n], step, began, shell.folder(), headings):
                    if (back := _back(shell, step, began, left)) is not None:
                        if _makes_again(step, runnable[:n]):
                            made_again.append(step.block.start_line)
                        step, left = back, None
                        went_back.append(step.block.start_line)
                if in_project == "uv" and beside_uv and _CALLS_TOOL[beside_uv].search(
                        _before_cd(step)) and _for_repo(step, has):
                    in_project = beside_uv  # `npm install` and `npm run build`, say
                if adds_to_project(step.script or "", own):
                    # `uv add x` is for the reader's project, and uv refuses it in x's own repo.
                    shell.enter_project()
                    in_project = "uv"
                elif (tool := _readers_tool(step, around, own, has_go, has, first=not results)) is not None:
                    # npm and Go take the repo for the project that gets it, too.
                    shell.enter_project_of(tool)
                    in_project, beside_uv, back_for_repo = in_project or tool, tool, False
                elif in_project and said_for_contributors(step.block) or (
                        in_project == "uv" and _in_a_folder_of(checkout, step, steps)):
                    shell.leave_project()
                    in_project = None
                elif in_project not in (None, "uv") and not (step.files and back_for_repo):
                    for_repo = _for_repo(step, has)
                    runs_it = for_a_project_of(step.script or "", around, own, has_go) is not None
                    uses = _uses_project(step, made, for_repo or back_for_repo, runs_it)
                    shell.pick_project(uses, [p for p in _needs(step)
                                              if p.removeprefix("./") not in _shown(step)])
                    back_for_repo = back_for_repo or for_repo and made.isdisjoint(uses)
                if step.readers_folder:
                    shell.make_project(re.search(r"\b(?:uv|poetry|pdm) add\b", step.script or "") is not None)
                    in_folder = True
                elif in_folder:
                    # As if the `cd your-project` hadn't run, for what only the repo has.
                    shell.leave_project_for(_needs(step), said_for_contributors(step.block)
                                            or _in_a_folder_of(checkout, step, steps))
                if in_project:
                    # `cargo build` after the README's own `cargo run` is as likely about the repo.
                    made |= _shown(step) - {"src/main.rs"} | _writes(step)
                if step.files:
                    in_files = not in_repo
                    shell.write_files(step.files, outside=not in_repo, needs=_needs(step))
                elif in_files:
                    shell.leave_files(_needs(step), said_for_contributors(step.block))
                if in_new_terminal:
                    shell.open_terminal()
                began.append(shell.folder())
                if left and left[1] != began[-1]:
                    left = None  # the README has gone on from there
                aside = (not in_repo and in_project is None and not says_in_repo(markdown)
                         and not said_for_contributors(step.block)
                         and gets_go_program(step.script or "", ours, has_go)
                         and not any(_at_work_in_repo(s, has) for i, s in enumerate(runnable)
                                     if i < n or not said_for_contributors(s.block)))
                if aside:
                    shell.step_aside()
                with still_running(step):
                    ran = run_step(shell, step, steps, budget, markdown, own, ours, node, program)
                if aside:
                    shell.step_aside(back=True)
                result = ran.result
                in_terminal(step, ran)
                as_root += ran.as_root
                if ran.lacked:
                    lacking[step.block.index] = ran.lacked
                results[step.block.index] = result
                gone = result.shell_exited or result.timed_out and not result.went_on
                if node is not None and not result.ok and (
                        unmended := node.before.get(step.block.index)) is not None and (
                        not fails(step, {**results, step.block.index: unmended})) and (
                        fails(step, results) or not (
                            gone or result.timed_out or further(unmended, result))):
                    # The README isn't to blame for what may come from unrot's repair, or from running twice.
                    results[step.block.index] = result = unmended
                    ran = replace(ran, result=unmended, since=0)
                    node.unmended[step.block.index] = step.block.start_line
                if take is not None and not result.ok:
                    ended[step.block.index] = shell.folder()
                if result.timed_out and budget.left() <= 0:
                    out_of_time = step.block.index
                    break
                if mismatch := _differs(step, ran):
                    mismatches[step.block.index] = mismatch
                if result.ok and step.block.index not in mismatches:
                    continue
                if not (copy.newest or knows_copy) and state_matters(step.script or "", result.output):
                    had, knows_copy = shell.copy_state(), True
                    copy = replace(copy, changed=had.changed, new=had.new, branches=had.branches)
                with _judging():
                    so_far = report.build(
                        rel, steps, results, mismatches=mismatches, markdown=markdown, own=own,
                        python=python, strict=args.strict, copy=copy, lacking=lacking,
                        programs=ours.programs, lacks_python=lacks_python, folders=ours.has,
                        terminals=only_in_new, late=ran_again)
                b = next(b for b in so_far.blocks if b.index == step.block.index)
                b = b.supplied or b
                its_own = b.missing_tool is not None and _left_its_install(b.missing_tool, step)
                if b.status != COULDNT_VERIFY and not its_own or gone:
                    break  # a new user stops at the first failure (design doc, section 4)
                if _comes_back(step.script or ""):  # but it didn't get that far
                    shell.back_to(began[-1:], (), anyway=True)
                left = began[-1], shell.folder()
                if ran.lacked and b.missing_tool and not shell.lacks({b.missing_tool}):
                    continue  # it has run with the tool that unrot installed
                needs = b.missing_tool
                if needs is None and b.reason == SHOWN_FIRST and (
                        modules := _NO_MODULE.findall(result.output)):
                    needs = modules[-1]
                    before_setup.add(step.block.index)
                if needs and report.did_nothing(step, b):
                    too_early.append((needs, step, 0))
                elif needs and b.reason == SHOWN_FIRST and result.failed_line and (
                        result.earlier_error is None and (rest := from_failure(step, result))):
                    # The commands above it ran: `curl -LO https://x.dev/a.csv`, then `demo a.csv`.
                    too_early.append((needs, replace(step, script=rest[0]), rest[1] + 1))
                # No SSH key, API key, GPU, ..., or what may come from that: later blocks may still work.

            else:
                # "See it at work: `demo run`", above "Install".
                # Also what apt, dpkg, cargo and the like have installed since.
                tools = {tool for tool, step, _ in too_early if step.block.index not in before_setup}
                absent = shell.lacks(tools) if tools else ()
                for tool, step, first in too_early:
                    if budget.left() <= 0 or (
                            tool in absent if step.block.index not in before_setup
                            else not _set_up_after(step, runnable, results, own)):
                        continue
                    why = _why_late(tool, step, runnable, bool(lacking))
                    if not run_late(tool, step, first, why, last=True):
                        break

            done = finish(results, out_of_time, mismatches, shell, budget.left)
        # Not before the container is gone: an interrupt until then is an error, with an output of its own.
        return show(done)


def _fix(args: argparse.Namespace) -> int:
    """Run the README, then copies of it with one correction each. The README itself stays as it is."""
    with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
        checkout, rel, markdown = _read(args, tmp)
        loaded = _planned(args, tmp, checkout, rel, markdown)
        own = _package_names(checkout)
        reports: list[report.RunReport] = []
        chances: list[tuple[Failure, list[Proposal]]] = []
        until = 0.0

        def look(failed: Failure, shell: ShellSession, ended: dict[int, str]) -> list[Proposal]:
            with contextlib.suppress(UnrotError), _time_limit(EXTRA_TIME // 3, "too slow"):
                return proposals(failed, InFolder(shell, ended.get(failed.block.index, "")))
            return []

        def take(r: report.RunReport, shell: ShellSession | None, ended: dict[int, str]) -> None:
            nonlocal until
            reports.append(r)
            until = time.monotonic() + EXTRA_TIME
            with _judging():
                failed = failure(r, loaded.steps, own, checkout.slug)
                if failed is None and not r.failed:
                    chances.extend(misplaced(r, loaded.steps, markdown, _files_of(checkout.path), own,
                                             checkout.slug))
            if failed is not None:
                chances.append((failed, []))
            if failed is not None and shell is not None:
                print(f"unrot: line {failed.line} goes wrong; looking for a correction ...", file=sys.stderr)
                chances[:] = [(failed, look(failed, shell, ended))]

        def again(failed: Failure, corrected: Corrected) -> tuple[report.RunReport, list[Proposal]] | None:
            added = corrected.line - failed.line

            def moved(lines: list[int]) -> list[int]:
                return [n + added if n >= failed.line else n for n in lines]

            changed = argparse.Namespace(**{
                **vars(args), "total_timeout": min(args.total_timeout, until - time.monotonic()),
                "skip_line": moved(args.skip_line), "stop_line": moved(args.stop_line)})
            with contextlib.redirect_stderr(io.StringIO()):
                plan = _planned(changed, tmp, checkout, rel, corrected.markdown)
            # Not if the plan leaves out the command now, or the line that is new.
            step = next((s for s in plan.steps if s.block.index == failed.block.index), None)
            if step is None or len(plan.steps) != len(loaded.steps) or (
                    step.block.start_line != failed.block.start_line) or not {
                        *range(failed.line, corrected.line + 1)} <= {*step.line_map}:
                return None
            old = next(s for s in loaded.steps if s.block.index == failed.block.index)
            if same_script(old.script or "", step.script or ""):
                return None
            told: list[report.RunReport] = []
            more: list[Proposal] = []

            def then(r: report.RunReport, shell: ShellSession | None, ended: dict[int, str]) -> None:
                told.append(r)
                with _judging():
                    now = failure(r, plan.steps, own, checkout.slug)
                    helped = outcome(reports[0], r, failed, corrected)
                # It may lack one thing after the other.
                if shell and not helped and now and now.block.index == failed.block.index and (
                        now.line == corrected.line and other_error(failed, now)):
                    more.extend(look(now, shell, ended))

            _run(changed, plan, then)
            return told[0], more

        def tried(failed: Failure, corrected: Corrected) -> tuple[report.RunReport, list[Proposal]] | None:
            try:
                return again(failed, corrected)
            except (UnrotError, CheckoutError, SessionError, ImageError) as e:
                raise BrokeOff(str(e)) from None

        code = _run(args, loaded, take)
        r = reports[0]
        shown: Failure | None = None
        result = Search()
        most = MOST_TRIES
        for failed, found in chances:
            search_of = search(r, failed, markdown, found, tried, lambda: until - time.monotonic(),
                               lambda what: print(f"unrot: {what}", file=sys.stderr), most)
            most -= search_of.runs
            # A file that isn't there may well be the reader's own, if nothing else runs.
            if search_of.helped or failed.block.reason != YOUR_FILE or r.failed:
                shown, result = failed, search_of
                break
            result.tries += search_of.tries
            result.left += search_of.left
            result.broke = result.broke or search_of.broke
        if args.json:
            report.print_json(as_json(r, shown, result))
        else:
            for line in text(r, shown, result, markdown):
                print(line)
        return code


@dataclass(frozen=True)
class InFolder:
    """What the rules of `unrot fix` ask, from the folder where the step ended: the next ones go on."""
    shell: ShellSession
    folder: str

    def look(self, command: str, timeout: float = 30) -> str:
        there = f"cd {shlex.quote(self.folder)} && {{ {command}\n}}" if self.folder else command
        return self.shell.look(there, timeout)

    def commands_of(self, names: Collection[str]) -> tuple[str, ...]:
        return self.shell.commands_of(names)

    def extras_of(self, name: str) -> Extras | None:
        return self.shell.extras_of(name)

    def on_pypi(self, requirement: str) -> tuple[str, ...]:
        return self.shell.on_pypi(requirement)


_NOT_ITS_OWN = frozenset({".git", "node_modules", ".venv", "venv", "site-packages", ".tox"})


def _files_of(folder: Path) -> set[str]:
    """The project's files, from its folder."""
    found: set[str] = set()
    for at, folders, files in os.walk(folder):
        folders[:] = [f for f in folders if f not in _NOT_ITS_OWN]
        found |= {(Path(at) / f).relative_to(folder).as_posix() for f in files}
        if len(found) > MANY_FILES:
            break
    return found


_UNPACKS = re.compile(r"\b(?:tar\s+-?-?\w*x|unzip\s|git submodule\b)")  # the source of something else, maybe

MOST_PROGRAMS = 5  # to load, of a project that has many
MOST_APPS = 2  # to start as an app does, each in an environment of its own

_NOT_ASKED = {
    WORKS_SO_FAR: "every step that unrot could check works, and the rest needs something only the reader has",
    "none": "no command was run",
}


_PLAIN = re.compile(r"(?:\./)?\w[\w.-]*(?:/\w[\w.-]*)*/?")  # a folder below this one
# What a tool wants in the folder that it is given.
_OF_PROJECT = {"cmake": "CMakeLists.txt", "meson": "meson.build"}


# `cd build || mkdir build`: the README knows that the folder may not be there. Each blank line above it in
# only one way (`*+`), or 30 comments with blank lines between them take minutes.
_MAY_BE_GONE = re.compile(r"(?:\s*+#.*\n)*\s*+(?:\(\s*+)?cd\s[^\n;&]*\|\|")


# With a folder or a file that needn't be there.
_MAKES = re.compile(r"rm |virtualenv |python[\d.]* -m (?:venv|virtualenv) |git (?:init|clone) |uv venv ")


def _begins_where(script: str) -> list[str]:
    """What is in the folder in which a step begins that goes to another at once: `web/` for `cd web`,
    and for `mkdir build`, `cd build`, `../configure` or `cmake ..` what that finds above."""
    commands = [c for c in commands_in(script) if c.words]
    if _MAY_BE_GONE.match(script):
        return []
    if commands and commands[0].name == "cd":
        to = commands[0].args()
        return [to[0].rstrip("/") + "/"] if len(to) == 1 and _PLAIN.fullmatch(to[0]) else []
    made: list[str] = []
    while commands and commands[0].name in ("rm", "mkdir"):
        made = [a for a in commands.pop(0).args() if not a.startswith("-")]
    if len(made) != 1 or not _PLAIN.fullmatch(made[0]) or not commands or (
            commands[0].name != "cd" or commands[0].args() != made):
        return []
    found: list[str] = []
    own: list[str] = []  # what the step makes, or takes away
    for c in commands[1:]:
        if c.name == "cd":
            break
        makes = _MAKES.match(" ".join([c.name, *c.args()])) is not None
        own += [a.rstrip("/") for a in (c.args() if makes else written_by(c))]
        for p in (c.name, *c.args()):
            if (p == ".." or p.startswith("../")) and not any(f"{p}/".startswith(f"{o}/") for o in own):
                path = posixpath.normpath(f"{made[0]}/{p}")
                found += [_OF_PROJECT[c.name]] if path == "." and c.name in _OF_PROJECT else (
                    [] if path.startswith(".") else [path])
    return found


def _makes_again(step: Step, before: list[Step]) -> bool:
    """Whether a step begins with a `mkdir` of a folder that an earlier one made."""
    def made(script: str | None) -> list[set[str]]:
        return [{a.rstrip("/") for a in c.args()} if c.name == "mkdir" and "-p" not in c.args() else set()
                for c in commands_in(script or "") if c.words]
    first = next(iter(made(step.script)), set())
    return any(not first.isdisjoint(names) for s in before for names in made(s.script))


def _comes_back(script: str) -> bool:
    """Whether a step ends in the folder where it began, after it went to one below."""
    at, moves = ".", [c for c in commands_in(script) if c.name in ("cd", "pushd", "popd") and not c.subshell]
    for c in moves:
        if len(c.args()) != 1 or not re.fullmatch(r"(?!/)[\w./-]*\w[\w./-]*|(?:\.\./?)+", c.args()[0]):
            return False
        at = posixpath.normpath(f"{at}/{c.args()[0]}")
    return bool(moves) and at == "."


def _back(shell: ShellSession, step: Step, began: list[str], left: tuple[str, str] | None) -> Step | None:
    """The step, once the shell has gone back to where the README means it to begin, if it isn't there: a
    second section's `cd web` is for the project's folder, not for `web`. Only if what the step begins with
    isn't where the shell is, but is where an earlier step began. After a step that failed,
    anything that this one needs counts: the README may not mean it to end there."""
    script = step.script or ""
    needs = _begins_where(script)
    # Django makes a `mysite` in `mysite`: what comes after the `cd mysite` tells which one is meant.
    inside = _needs(step, needs[0].rstrip("/")) if needs and needs[0].endswith("/") else []
    if needs and (shell.back_to(began, inside) or shell.back_to(began, needs)):
        # A reader sees that the folder is there, and goes on.
        return replace(step, script=re.sub(r"\A((?:\s*+#.*\n)*\s*mkdir) (?!-)", r"\1 -p ", script))
    written = {p for c in commands_in(script) for p in written_by(c)}
    if left and left[0] != left[1] == shell.folder() and shell.back_to([left[0]], [
            p for p in _needs(step) if p not in written]):
        return step
    return None


# How a README tells its reader to open one.
_NEW_TERMINAL = re.compile(
    r"\b(?:in|from|into|open(?:ing)?|start(?:ing)?|launch(?:ing)?) (?:up )?(?:a |your )?"
    r"(?:(?:brand[- ])?new|fresh|another|second|separate) (?:\w+ )?"
    r"(?:terminal|shell|console|(?:command|bash|shell) prompt|(?:bash|zsh|login) session)s?\b"
    r"|\bterminal #?[2-9]\b|\bin (?:your|the) other (?:terminal|shell)\b"
    r"|\b(?:re-?(?:open|start|load|launch|source|fresh)|clos|exit)(?:e|ed|ing)? (?:and \w+ )?"
    r"(?:the |your |this |all )?(?:(?:current|open|login|bash) )?"
    r"(?:terminal|shell|bash|zsh|command prompt|bashrc)s?\b"
    r"|\b(?:source|reload)[ \t:`'\"*\[(]{1,9}(?:your )?[`'\"*]{0,9}(?:~/|\$HOME|\.bash|\.profile)"
    r"|\b(?:source|reload) (?:(?:your |the )?(?:shell|bash)(?:'s)? (?:config|profile|rc|startup)"
    r"|your profile)"
    r"|\b(?:reboot|(?:restart|reboot) (?:the|your) (?:computer|machine|system))\b"
    r"|\b(?:re-?login|log(?:ging)? (?:out and|off and|back in|in again))\b|\bexec (?:\$SHELL|bash|zsh)\b"
    r"|(?:新|重启|重開|重开|重新启动|重新打开|另一个)[^\n。]{0,6}(?:终端|終端|命令行|ターミナル)", re.I)


def _says_new_terminal(step: Step, markdown: str) -> bool:
    """Whether the README says so above the end of a step, or in the text right below it."""
    lines, end = split_lines(markdown), step.block.end_line
    below = itertools.takewhile(lambda line: not _ENDS_TEXT.match(line), lines[end + 1:])
    if _NEW_TERMINAL.search("\n".join([*lines[:end + 1], *below])) is not None:
        return True
    # What goes into ~/.bashrc only runs in a new terminal: `eval "$(demo init bash)"`.
    above = list(itertools.takewhile(lambda line: not _ENDS_TEXT.match(line),
                                     reversed(lines[:step.block.start_line - 2])))
    return _FOR_STARTUP.search("\n".join(reversed(above))) is not None


_FOR_STARTUP = re.compile(
    r"\b(?:add|put|append|paste|insert|place|include)\b[^.\n]{0,60}?"
    r"\b(?:to|in|into|at the end of|inside)\b[^\n]{0,40}?"
    r"(?:\.(?:bashrc|bash_profile|profile)\b|\b(?:shell|bash)(?:'s)? "
    r"(?:config|profile|rc|startup|init))", re.I)


_ENDS_TEXT = re.compile(r"\s*(?:```|~~~|#{1,6}\s)")


def _terminal_note(new_terminal: tuple[str, str, int]) -> str:
    tool, file, line = new_terminal
    when = "in a new terminal" if file == ".bashrc" else "after the next login"
    return (f"line {line} uses {tool}, which is only there {when}, as an earlier step "
            f"changed ~/{file}. unrot ran it as if in one; the README should say so")


# Not "the `DEBUG` environment variable activates logging", nor "`uv sync` creates a virtual environment".
_ACTIVATES_VENV = re.compile(
    r"/activate\b|\bdirenv\b|\b(?:inside|within|from) (?:\w+ ){0,2}virtual ?env"
    r"|\bactivat\w*[^\n]{0,40}\b(?:venv|environment)\b(?! var)"
    r"|\b(?:venv|environment)\b(?! var)[^\n]{0,20}\bactiv(?:e\b|at)", re.IGNORECASE)
_NAMES_VENV = re.compile(rf"\buv venv\b|-m venv\b|\bvirtual ?env|{_ACTIVATES_VENV.pattern}", re.IGNORECASE)
_OTHER_VENV = re.compile(r"(?:\buv|-m) venv +(?!\.venv\b)[\w.]")  # `uv venv env`


def _says_venv(step: Step, markdown: str, what: str) -> bool:
    """Whether the README has its reader activate a virtual environment above the end of a step, or right
    below it. For `uv pip` it's enough to speak of one: uv finds the `.venv` in the folder."""
    lines, end = split_lines(markdown), step.block.end_line
    below = itertools.takewhile(lambda line: not _ENDS_TEXT.match(line), lines[end + 1:])
    text = "\n".join([*lines[:end + 1], *below])
    says = _NAMES_VENV if what == UV_PIP and not _OTHER_VENV.search(text) else _ACTIVATES_VENV
    return says.search(text) is not None


def _venv_note(what: str, lines: list[int]) -> str:
    where = f"line{'s' * (len(lines) > 1)} {', '.join(map(str, lines))}"
    if what == UV_PIP:
        return (f"{where}: {UV_PIP} needs a virtual environment, active or in `.venv`, and the README "
                "doesn't see to that. unrot made one and went on in it; the README should say so")
    return (f"{where}: {report.clean(what)} is only in the project's virtual environment (`.venv`), which "
            "the README doesn't say to activate. unrot ran it as if in there; the README should say so, "
            "or use `uv run`")


def _events(steps: list[Step], results: dict[int, BlockResult],
            markdown: str) -> dict[int, tuple[int, str, BlockResult]]:
    """The blocks that worked only as unrot doesn't type them, see history_expansion(): the README line, what
    a terminal looks for, and how the block ends there. Not for a block marked
    `sh`, which may be for a shell that has no such thing, nor if the README turns it off."""
    if "set +H" in markdown or "set +o histexpand" in markdown:
        return {}
    found = {}
    for s in steps:
        ran = results.get(s.block.index)
        if ran is not None and ran.ok and language(s.block.info) != "sh" and (
                event := history_expansion(s.script or "")) is not None:
            line, what = event[0] + 1, event[1]
            says = (f"At a terminal, {what} stands for words of an earlier command." if PUTS_WORDS.match(what)
                    else f"bash: {what}: event not found")
            found[s.block.index] = s.readme_line(line), what, replace(
                ran, exit_code=1, failed_line=line, output=f"{ran.output}{says}\n")
    return found


def _event_note(line: int, event: str, strict: bool) -> str:
    return (f"line {line} has `{report.clean(event)}` in double quotes. bash at a terminal looks for an "
            "earlier command there, and "
            + ("puts in words of it" if PUTS_WORDS.match(event) else 'mostly stops with "event not found"')
            + ". unrot ran it as in a script"
            + (", where it works" if strict else "") + "; the README should put the `!` in single quotes")


def _new_section(before: list[Step], step: Step, began: list[str], now: str, headings: list[int]) -> bool:
    """Whether a heading stands between this step and the one before it that left the shell where it is."""
    left_here = next((s.block.end_line for s, at in zip(reversed(before), reversed(began), strict=True)
                      if at != now), 0)
    return any(left_here < line < step.block.start_line for line in headings)


_OTHER_WAY = ", which unrot installed another way, further down, so it ran again after that"


def _left_its_install(tool: str, step: Step) -> bool:
    """Whether unrot left this step's own way to install the tool out, for another one further down."""
    lines = split_lines(step.block.text)
    return installs(tool, "\n".join(lines[at - step.block.start_line] for at, _ in step.left_out
                                    if 0 <= at - step.block.start_line < len(lines)))


_NO_MODULE = re.compile(r"No module named ['\"]?([\w.]+)")


def _set_up_after(step: Step, steps: list[Step], results: dict[int, BlockResult],
                  own: Collection[str]) -> bool:
    """Whether a step for users below this one has set up the repo, or installed its package."""
    worked = [s.script or "" for s in steps if s.block.index > step.block.index
              and (result := results.get(s.block.index)) is not None and result.ok
              and not block_for_contributors(s.block)]
    return any(sets_up_repo(script) or any(installs(name, script) for name in own) for script in worked)


def _why_late(tool: str, step: Step, steps: list[Step], supplied: bool) -> str:
    """Why a step ran again at the end, when the tool was there. `supplied`: unrot has installed a tool."""
    if _left_its_install(tool, step):
        return _OTHER_WAY
    if supplied and install_command(tool) and not any(installs(tool, s.script or "") for s in steps):
        return ", which unrot could install only later, so it ran again at the end"
    return " before the README installs it, so it ran again at the end"


def _differs(step: Step, ran: Ran) -> Mismatch | None:
    """Exit 0, but not what the README says you'll see: a failure too.
    A server's own output goes to its log, not here; what was only
    taken for one and finished is a command like any other.
    Nor can output of commands that didn't run be there, or of
    those before the one that had to run again."""
    result, since = ran.result, report.place_in(step, ran.since)
    expected = tuple(shown for shown in step.expected if shown[0] >= since
                     and (step.stop_line is None or shown[0] < report.place_in(step, step.stop_line)))
    is_server = step.background and not (
        (step.server_guessed or step.server_may_end) and result.port is None)
    if result.kept_terminal and (
            result.at_line is None or report.place_in(step, step.readme_line(result.at_line)) >= since):
        is_server = True  # and nothing ran next to it
    if not result.ok or not expected or is_server or result.answered:
        return None
    if no_manual(result.output) is not None:  # only what stands above the first command that asks for one
        until = next((step.readme_line(i) for i, text in enumerate((step.script or "").split("\n"), 1)
                      if ASKS_MANUAL.search(text)), 0)
        expected = tuple(shown for shown in expected if shown[0] < until)
    mismatch = compare(expected, result.output, result.truncated)
    if mismatch is not None and not result.truncated and only_asks_help(step.script or ""):
        return compare_help(expected, result.output)
    return mismatch


def _first_command(step: Step) -> str:
    """What to call a block while it runs."""
    lines = (ln.strip() for ln in (step.script or "").split("\n"))
    line = report.clean(next((ln for ln in lines if ln and not ln.startswith("#")), ""))
    return line if len(line) <= 70 else f"{line[:67].rstrip()}..."


def _needs(step: Step, to: str | None = None) -> list[str]:
    """What the step may need to find in its folder. `to`: in the repo that it
    begins with a `cd` to, or in this folder of it (checkout.enters)."""
    script = step.script or ""
    modules = re.findall(r"\bpython3? -m ([A-Za-z_]\w*)", script)
    needs = [*paths_here(script, to is not None), *(_paths_up(step) if to is None else ()),
             *(f"{m}{end}" for m in modules for end in (".py", "/__main__.py"))]
    return [f"{to}/{p}" for p in needs] if to else needs


def _paths_up(step: Step) -> list[str]:
    """What a step names above the folder it starts in: `../core/run.py`."""
    return re.findall(r"(?<![^\s=\"'(])(?:\.\./)+[\w.-][\w./-]*", _before_cd(step))


_AT_ROOT = re.compile(
    r"(?:^|\s)\.{1,2}/|\s\.(?=\s|$)|^[^\S\n]*(?:(?:cargo|go) (?:build|run|test)|pytest|tox)\b", re.MULTILINE)


# At the start of a command, after what it sets.
_CALLS = r"(?:^|&&|;)[ \t]*(?:\w+=\S{0,1000}[ \t]+){0,20}"
# What works with the project in the folder where it is typed: with the repo's, for all we know.
_BY_FOLDER = re.compile(
    _CALLS + r"(?:(?:npm|yarn|pnpm|bun)(?:[ \t]+(?:run|ci|start|test|build|dev|serve|lint|link)\b"
    r"|(?:[ \t]+(?:install|i))?(?:[ \t]+-\S+)*[ \t]*(?:$|&&|;|#))"
    r"|(?:make|just|task|tox|nox|pytest|flask|uvicorn|gunicorn|streamlit|alembic|docker-compose"
    r"|docker (?:compose|build)|pre-commit|poetry|pdm|hatch|uv (?:run|sync)|maturin"
    r"|(?:cargo|go) (?:build|run|test|bench|check)|cargo (?:clippy|fmt|install --path)"
    r"|go (?:vet|generate|install \.\S*))(?=\s|$))",
    re.MULTILINE)
# What adds to the project there, or tidies up what was added, and the file that this goes into.
_ADDS = {"package.json": re.compile(_CALLS + r"(?:npm|yarn|pnpm|bun) (?:i|install|add) +[^\s#&;]",
                                    re.MULTILINE),
         "go.mod": re.compile(_CALLS + r"go (?:get|mod tidy)\b", re.MULTILINE),
         "Cargo.toml": re.compile(_CALLS + r"cargo add\b", re.MULTILINE)}
_RUNS_ADDED = re.compile(
    _CALLS + r"(?:npx|bunx|pnpx|yarn|(?:npm|pnpm) exec|bun x)(?: -\S+)* (@?[A-Za-z][\w./-]*)", re.MULTILINE)
_INLINE_NODE = re.compile(_CALLS + r"node (?:-(?:e|p|-eval|-print|-input-type\S*)\b|<<)", re.MULTILINE)
# Of the code there as a whole: `go run .`, `cargo run --release`, not `cargo run --example x`.
_BUILDS_ALL = re.compile(
    _CALLS + r"(?:go (?:run|build)(?: -o [^\s-]\S*| -\S+)*(?: \.)?[ \t]*(?:$|&&|;|#)"
    r"|cargo (?:run|build|check)\b(?![^\n]* (?:-p|--(?:package|example|bin|manifest-path|workspace))\b))",
    re.MULTILINE)


_CALLS_TOOL = {"npm": re.compile(_CALLS + r"(?:npm|yarn|pnpm|bun)\b", re.MULTILINE),
               "go": re.compile(_CALLS + r"go\b", re.MULTILINE),
               "cargo": re.compile(_CALLS + r"cargo\b", re.MULTILINE)}
# What runs the program of the project in the folder, and the file that has it.
_RUNS_MAIN = {
    "npm": ("index.js", re.compile(_CALLS + r"node \.[ \t]*(?:$|&&|;|#)", re.MULTILINE)),
    "go": ("main.go", re.compile(_CALLS + r"go run \.[ \t]*(?:$|&&|;|#)", re.MULTILINE)),
    "cargo": ("src/main.rs", re.compile(
        _CALLS + r"cargo run(?: (?:-r|--release|-q|--quiet))*[ \t]*(?:$|&&|;|#)", re.MULTILINE))}


def _before_cd(step: Step) -> str:
    """The commands of a step for the folder it starts in."""
    return re.split(r"(?:^|&&|;)\s*(?:cd|pushd)\s", step.script or "", maxsplit=1, flags=re.MULTILINE)[0]


def _shown(step: Step) -> set[str]:
    return {f.name.removeprefix("./") for f in step.files if not f.is_env}


def _writes(step: Step) -> set[str]:
    """The files that a step's commands write to: `cat > main.go <<EOF`."""
    return {p.removeprefix("./") for _, line in commands_by_line(split_lines(_before_cd(step)))
            for c in line for p in c.writes if not p.startswith(("/", "~", "$"))}


def _for_repo(step: Step, has: Callable[[str], bool]) -> bool:
    """Whether a step, or one line of it, works on the project in its folder, names what
    the repo `has`, or adds to projects in two languages: no new one is both."""
    shown = _shown(step)
    return (not shown and _BY_FOLDER.search(_before_cd(step)) is not None
            or any(has(p) for p in _needs(step) if p.removeprefix("./") not in shown)
            or sum(adds.search(step.script or "") is not None for adds in _ADDS.values()) > 1)


def _uses_project(step: Step, made: set[str], for_repo: bool, runs_it: bool) -> list[str]:
    """What a step uses if it is for the project of the reader's that an earlier one added
    the package to: that has one of these, then. `made`: what the README wrote since. If
    this step or an earlier one is `for_repo`, only a file that it names or builds counts."""
    script = _before_cd(step)
    uses = [p for p in (p.removeprefix("./") for p in _needs(step)) if p in made or p not in {
        *_ADDS, "src/main.rs"}]
    uses += [p for p in made if re.search(rf"(?<![\w./-])(?:\./)?{re.escape(p)}(?![\w/-])", script)]
    if _BUILDS_ALL.search(script):
        uses += [p for p in made if p.endswith((".go", ".rs"))]
    if for_repo:
        return uses
    uses += [f"node_modules/{p}{name}" for name in _RUNS_ADDED.findall(script) for p in ("", ".bin/")]
    uses += ["node_modules"] if _INLINE_NODE.search(script) else []
    uses += [file for file, adds in _ADDS.items() if adds.search(script)]
    return uses + ([*_ADDS] if runs_it or _shown(step) or _writes(step) else [])


def _readers_tool(step: Step, ours: Published, own: set[str], has_go: Callable[[str], bool],
                  has: Callable[[str], bool], first: bool) -> str | None:
    """"npm", "go" or "cargo" if a step adds the repo's package to a project of
    the reader's, or is the `first` and runs it as published: a later `npx x` may be
    meant to run what they built, or to find what an earlier step made. Not if
    another line of it needs the repo: "or from source: npm run build"."""
    found = for_a_project_of(step.script or "", ours, own, has_go)
    if found is None or said_for_contributors(step.block) or found[1] and not first or _for_repo(step, has):
        return None
    return found[0]


def _publishes(checkout: Checkout, ours: Published) -> bool:
    """Whether the README may be for people who install a package, not only for an app's own
    folder. The docs or an example of a library are, though that folder has no package."""
    return not ours.nothing or checkout.top is not None and not published(checkout.top).nothing


def _published_around(checkout: Checkout) -> Published:
    """What a reader adds to a project of their own, also by the README of a neighbour."""
    ours = published(checkout.path)
    return with_neighbours(ours, checkout.path, checkout.top) if checkout.top else ours


def _repo_has(checkout: Checkout) -> Callable[[str], bool]:
    """Whether a path is one of the repo's, also outside the folder that the README is of."""
    return _copied_files(checkout) if checkout.top else _repo_files(checkout.path)


def _in_repo(checkout: Checkout, steps: list[Step]) -> Callable[[str], str | None]:
    """Which file of the repo a path in the container is, seen from its top folder, if any. None
    for one that the README writes itself: what is wrong in that is the README's."""
    has = _copied_files(checkout)
    written = {posixpath.basename(f.name) for s in steps for f in s.files}
    for s in steps:
        for _, line in commands_by_line(split_lines(s.script or "")):
            written.update(posixpath.basename(p) for c in line for p in (
                *written_by(c), *(c.args() if c.name in ("sed", "patch") else ())))
    name = checkout.top_name or checkout.name
    inside = re.compile(rf"/(?:home/[^/]+|root)/{re.escape(name)}/(.+)", re.IGNORECASE)

    def file(path: str) -> str | None:
        m = inside.fullmatch(posixpath.normpath(path))
        if m is None or posixpath.basename(path) in written:
            return None
        return m[1] if has(posixpath.relpath(m[1], checkout.within or ".")) else None

    return file


def _with_main_files(steps: list[Step], checkout: Checkout, markdown: str) -> list[Step]:
    """With the program that the README shows for the steps that run it without naming it, in
    the project of the reader's that an earlier one added the repo's package to: `cargo add
    demo`, `src/main.rs`, `cargo run`. Up to the first step that works on the repo."""
    if not any(runs.search(s.script or "") for s in steps for _, runs in _RUNS_MAIN.values()):
        return steps
    ours, own = _published_around(checkout), _package_names(checkout)
    has_go, has = _go_programs(checkout.path), _repo_has(checkout)
    shown = ShownFiles([s.block for s in steps if not s.in_prose], markdown.replace("\r\n", "\n"))
    out: list[Step] = []
    tool: str | None = None
    for s in steps:
        if s.script is not None:
            adds = for_a_project_of(s.script, ours, own, has_go)
            now = adds[0] if adds is not None and not adds[1] else tool
            if now is not None and not said_for_contributors(s.block) and not _shown(s):
                name, runs = _RUNS_MAIN[now]
                file = shown.main_file(name, s.block.start_line) if runs.search(_before_cd(s)) else None
                s = replace(s, files=(*s.files, file)) if file is not None else s
            if adds is not None and not adds[1]:
                tool = _readers_tool(s, ours, own, has_go, has, first=False)
            elif said_for_contributors(s.block) or _for_repo(s, has):
                tool = None
        out.append(s)
    return out


def _at_work_in_repo(step: Step, has: Callable[[str], bool]) -> bool:
    """Whether a step works in the repo's folder, or names anything that is there."""
    script = step.script or ""
    return (_AT_ROOT.search(script) is not None or _for_repo(step, has)
            or any(has(a.removeprefix("./")) for c in commands_in(script) for a in c.args()))


def _uses_root(checkout: Checkout, step: Step) -> bool:
    """Whether a step works with what is in the repo's top folder, so that a
    reader is there by then."""
    if _AT_ROOT.search(step.script or ""):
        return True
    return any(map(_repo_files(checkout.path), _needs(step)))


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


# Why a block that isn't a failure still gets a warning: a command went wrong, and nothing excuses it.
# "exit code" is a contributor's step whose error is clear.
_WENT_WRONG = (UNCLEAR_ERROR, PRINTED_ERROR, "exit code", "assumes a tool", report.OUT_OF_TIME)


def _github_annotations(file: str, r: report.RunReport) -> list[str]:
    """One ::error per failed block, on the README line the table blames,
    with the last few lines of its output, or for `output differs` the diff
    (the tail may not show the difference). A block that went wrong without
    showing whose mistake it is gets a ::warning, as it doesn't fail the run.
    No others: a skipped block, or one that may only have failed because of an
    earlier one, is in the table, and a PR diff full of warnings
    would hide the one line that matters. It has to make sense by itself:
    GitHub also shows it on a page without the README. What the AI check
    found is a warning too."""
    lines = []
    if r.verdict == "none":
        # A job that checks nothing would stay green for ever.
        lines.append(command("warning", report.nothing_checked(r), file=file, title="unrot"))
    for b in r.blocks:
        unsure = b.status == COULDNT_VERIFY and b.reason in _WENT_WRONG
        if b.status != "fail" and not unsure:
            continue
        if b.diff is not None:
            evidence = [_clean(line) for line in b.diff]
        else:
            evidence = report.last_lines(b, ANNOTATION_TAIL_LINES)
        what = f"`{report.short(b.command, 200)}`" if b.command else "This step"
        why = _clean(report.about_row(r.readme, report.why(b)))
        fails = f"{'fails' if b.sure else 'probably fails'} for a new user: "
        if b.limit == report.TOTAL_LIMIT:  # also with --strict: nobody knows more
            fails = "wasn't tried: " if b.output is None else "was "
        elif unsure:
            fails = "failed: " if why.startswith("exit ") else ""
        if unsure:
            why += " (a step for contributors)" if b.for_contributors else ""
        message = [f"{what} {fails}{why}", *evidence]
        where = report.place(r, b)
        if stopped := report.what_stopped(b):
            message.append(stopped)
        if b.limit == report.TOTAL_LIMIT:
            pass  # that's all there is to say
        elif unsure:
            message.append(f"{where} It doesn't fail the job." if where else report.about(
                r.readme, "This can be the README's mistake or unrot's, so it doesn't fail the job."))
        elif where:
            message.append(where)
        if report.can_skip(r, b):
            message.append(report.about(r.readme, "If the README is right")
                           + f", put {report.SKIP_COMMENT} above this code block.{report.in_front(b)}")
        ends = "wasn't finished" if b.limit == report.TOTAL_LIMIT else "may fail" if unsure else "fails"
        lines.append(command("warning" if unsure else "error", "\n".join(message), file=file,
                             line=b.line or b.start_line,
                             title=f"{'README step' if report.is_readme(r.readme) else 'Step'} "
                                   f"{ends} (unrot)"))
    if r.ai is not None and r.ai.status == PROBLEM:
        message = [f"Found by AI ({MODEL_NAME}), so please check: this step probably fails for a new user.",
                   _clean(r.ai.reason), f"Proof, from {_clean(r.ai.source)}: {_clean(r.ai.quote)}"]
        lines.append(command("warning", "\n".join(message), file=file, line=r.ai.line or 1,
                             title="unrot AI check"))
    if r.ai is not None and r.ai.status == NO_ANSWER:
        lines.append(command("warning", f"No answer from Claude: {_clean(r.ai.note)}\n"
                             + report.about(r.readme, "The README's own result doesn't change."),
                             title="unrot AI check"))
    return lines


def _read_markdown(root: Path, rel: Path) -> str:
    try:
        with open(root / rel, "rb") as f:
            data = f.read(MAX_README_BYTES + 1)
    except OSError as e:
        raise UnrotError(f"can't read {_clean(str(rel))}: {e.strerror or e}") from None
    if len(data) > MAX_README_BYTES:
        raise UnrotError(f"{_clean(str(rel))} is larger than {MAX_README_BYTES // (1024 * 1024)} MiB")
    # utf-8-sig drops a leading BOM, which would otherwise hide a line-1
    # heading or fence from the parser.
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        if b"\0" in data:  # UTF-16, or no text at all
            raise UnrotError(f"{_clean(str(rel))} is not valid UTF-8 "
                             f"({e.reason} at byte {e.start})") from None
        print(f"unrot: note: {_clean(str(rel))} is not valid UTF-8 ({e.reason} at byte {e.start}); "
              "the bad bytes are replaced", file=sys.stderr)
        text = data.decode("utf-8-sig", errors="replace")
    return re.sub(r"\r\n?", "\n", text)  # the parser's line ends, also for what looks for `x$` in the text


def _from_browser(args: argparse.Namespace) -> bool:
    """Take the branch and the file from a link such as
    github.com/owner/repo/blob/main/docs/INSTALL.md, unless the options say.
    Returns whether the branch is a guess: `a/b` is a name for one as well."""
    page = github_page(args.target)
    if page is None:
        return False
    repo, shows, rest = page
    ref, _, path = rest.partition("/")
    if args.ref is not None and f"{rest}/".startswith(f"{args.ref}/"):
        ref, path = args.ref, rest[len(args.ref) + 1:]
    if shows == "blob" and path or shows == "tree" and ref and not path:
        guessed = args.ref is None and bool(path)
        args.target = repo
        args.ref = ref if args.ref is None else args.ref
        args.file = args.file or path or None
        return guessed
    # A branch may have a slash in its name, so tree/a/b could also be the folder b on branch a.
    name = f" --ref {ref}" if shows == "tree" and ref else ""
    raise UnrotError(f"that link goes to a page inside a repo. For the repo itself: "
                     f"unrot {args.command} {repo}{name}")


def _not_a_target(args: argparse.Namespace) -> str:
    """Why the target is neither a folder nor a repo, and what to type instead."""
    target, use = args.target, f"unrot {args.command}"
    if m := re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+)[@#]([\w./-]+)", target):
        return f"to pick a branch, tag or commit, use --ref: {use} {m[1]} --ref {m[2]}"
    if m := re.fullmatch(r"(?:https?://)?(?:www\.)?github\.com/([\w-]+)/?", target, re.IGNORECASE):
        return f"{target} is an account, not a repo; add the repo's name: {use} {m[1]}/<repo>"
    if re.match(r"https?://|\w+@[\w.-]+:", target):
        return ("unrot can only download from GitHub. Clone it yourself, then run unrot on the folder: "
                f"{use} path/to/folder")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+/(?:tree|blob)/.+", target):
        return f"there is no '{target}' here. For the page on GitHub: {use} github.com/{target}"
    path = Path(target)
    if path.suffix.lower() in (".md", ".markdown"):
        return f"there is no file '{target}' here. Give the project's folder (. is this one)"
    near = _nearest(path.name, [p.name for p in _entries(path.parent) if p.is_dir()])
    return (f"there is no folder '{target}' here" + (f"; did you mean {path.parent / near}?" if near else ".")
            + " Give a folder (. is this one), owner/repo, or a GitHub URL.")


def _entries(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _nearest(name: str, names: list[str]) -> str | None:
    """The one of the names that was probably meant, if any."""
    same = [n for n in names if n.lower() == name.lower()]
    return next(iter(same or difflib.get_close_matches(name, names, n=1, cutoff=0.75)), None)


def _file_as_target(args: argparse.Namespace, file: Path) -> Path:
    """`unrot run docs/INSTALL.md`: the project's folder, where its reader
    starts, with the file as --file."""
    if file.suffix.lower() not in (".md", ".markdown") or args.file is not None or not file.is_file():
        raise UnrotError(f"'{args.target}' is a file; give the project's folder, and a Markdown file in it "
                         f"with --file: unrot {args.command} path/to/project --file docs/INSTALL.md")
    folder = file.parent.resolve()
    top = top_folder(folder) or folder
    if top != folder:
        top = folder if not_its_repo(folder, top) else _project_of(folder, top)
    args.file = str((folder / file.name).relative_to(top))
    if top != folder:
        own = [str(file.parent), *([] if file.name.lower() in _README_NAMES else ["--file", file.name])]
        print(f"unrot: starting in the project's top folder, {_clean(str(top))}. If {_clean(args.file)} is "
              f"about its own folder, run: unrot {args.command} {_clean(shlex.join(own))}", file=sys.stderr)
    return top


def _is_there(path: Path) -> bool:
    """path.exists(), but a folder we may not look into is an OSError. From
    Python 3.14 on, exists() just says no."""
    try:
        path.stat()
    except ValueError:  # a NUL in the name
        return False
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP):
            return False
        raise
    return True


def _project_of(folder: Path, top: Path) -> Path:
    """Where the reader of a file in a repo starts: at the top. But a folder in there with a README and
    nothing that git tracks is a project of its own, such as a stranger's zip: it
    doesn't get the repo that it was unpacked in."""
    for inner in reversed([d for d in (folder, *folder.parents) if d != top and d.is_relative_to(top)]):
        # Also a README that unrot can't test: README.rst.
        if any(Path(name).stem.lower() == "readme" for name in os.listdir(inner)) and left_alone(inner, top):
            print(f"unrot: git tracks nothing in {_clean(str(inner))}, so the repo around it is left out. If "
                  "it belongs to that repo, `git add` it first", file=sys.stderr)
            return inner
    return top


def _resolve(args: argparse.Namespace, tmp: Path) -> Checkout:
    if not args.target.strip():
        raise UnrotError("no target given: pass a folder, owner/repo, or GitHub URL")
    local = Path(os.path.expanduser(args.target))  # Path's own raises for a ~user who isn't there
    try:
        if local.is_symlink() and not local.exists():
            raise UnrotError(f"'{args.target}' is a broken link")
        if _is_there(local):
            if not local.is_dir():
                local = _file_as_target(args, local)
            if args.ref is not None:
                raise UnrotError("--ref only works with owner/repo or a GitHub URL. In a local folder, "
                                 "check out the branch first.")
            everything = (Path(os.path.expanduser("~")).resolve(), Path("/"))
            if args.command != "plan" and local.resolve() in everything:
                raise UnrotError("that is your home folder or the whole disk. unrot would copy all of it, "
                                 "keys too, for the README's commands to use. Give the project's folder.")
            checkout = from_local(local)
            if args.command != "plan":
                git_parts(checkout.top or checkout.path)  # says it now if that can't be done
            return checkout
    except OSError as e:
        # A folder we may not read (or a parent we may not search): the
        # user's problem to fix, not an internal error.
        raise UnrotError(f"can't read '{args.target}': {e.strerror or e}") from None
    typed = args.target
    guessed = _from_browser(args)
    # The URL keeps the target's case: it's the case of the folder name.
    path = github_path(args.target, browser=True)
    short = path is None and _OWNER_REPO.fullmatch(args.target.rstrip("/")) is not None
    if short:
        path = github_path(f"github.com/{args.target}")
    if path is None:
        raise UnrotError(_not_a_target(args))
    no_folder = f"no folder '{typed}' here, and " if short and typed == args.target else ""
    if no_folder and path.lower().endswith((".md", ".markdown")):
        raise UnrotError(f"there is no file or folder '{typed}' here")
    slug = path.lower()
    print(f"unrot: cloning {slug} ...", file=sys.stderr)
    try:
        return clone(f"https://github.com/{path}.git", tmp / path.split("/")[1], args.ref)
    except ValueError as e:  # a bad --ref
        raise UnrotError(str(e)) from None
    except subprocess.TimeoutExpired as e:
        raise UnrotError(f"could not clone {slug}: git took longer than {e.timeout:g}s") from None
    except subprocess.CalledProcessError as e:  # git's message is in stderr
        said = e.stderr.strip() if isinstance(e.stderr, str) else ""
        if "checkout" in e.cmd and re.search(r"invalid reference|not our ref|not a tree|did not match", said):
            hint = ("" if not guessed else ". If the branch has a slash in its name, give the link and also "
                    "--ref with that name")
            raise UnrotError(f"{slug} has no branch, tag or commit '{args.ref}'{hint}") from None
        if causes.no_such_repo(said):
            raise UnrotError(f"there is {no_folder}no public repo github.com/{slug}. Check the spelling. "
                             "If it's private, clone it yourself and run unrot on the folder.") from None
        if causes.offline(said):
            said = f"can't reach github.com. Check the connection (or the proxy or VPN).\nGit said: {said}"
        raise UnrotError(f"could not clone {slug}: {said}") from None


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
            near = _nearest_file(root, name)
            raise UnrotError(f"--file {name}: not found in {where}"
                             + (f"; did you mean --file {shlex.quote(near)}?" if near else ""))
        if p.suffix.lower() in _OTHER_MARKUP:
            raise UnrotError(f"--file {name}: unrot can only read Markdown")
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
    # Names go into the messages below: one with line breaks could fake a report.
    files = [n for e in entries if (n := e.name).isprintable() and e.is_file()]
    if other := next((n for n in files if re.fullmatch(r"readme\..*\.(?:md|markdown)", n.lower())), None):
        raise UnrotError(f"no README.md in {where}; for {other}, add --file {shlex.quote(other)}")
    if other := next((n for n in files if n.lower().split(".")[0] == "readme" and "." in n), None):
        raise UnrotError(f"no README.md in {where} (only {other}, which isn't Markdown, and unrot reads "
                         "nothing else). If another file has the commands in Markdown, name it with --file.")
    if other := next((n for n in files if n.lower() == "readme"), None):
        raise UnrotError(f"no README.md in {where}; if {other} is Markdown, add --file {other}")
    # GitHub shows these two on the repo's page as well.
    for folder in (".github", "docs"):
        with contextlib.suppress(OSError):
            for name in sorted(os.listdir(root / folder)):
                if name.lower() in _README_NAMES:
                    raise UnrotError(f"no README.md in {where}; for the one in {folder}, "
                                     f"add --file {folder}/{name}")
    raise UnrotError(f"no README.md in {where}. Give the project's top folder, or name another Markdown "
                     "file with --file.")


def _nearest_file(root: Path, name: str) -> str | None:
    """The Markdown file that a wrong --file probably means: another case or
    spelling, or the folder is missing."""
    found = {p.relative_to(root).as_posix(): p.name for folder in (root, root / "docs", root / ".github")
             for p in _entries(folder) if p.suffix.lower() in (".md", ".markdown") and p.name.isprintable()}
    same = [path for path, file in found.items() if file.lower() == Path(name).name.lower()]
    return next(iter(same), None) or _nearest(name, list(found))


def _is_link(root: Path, name: str | None, rel: Path) -> bool:
    """Whether _find_readme() followed a link to get to this file."""
    root = root.resolve()
    if name is not None:
        return os.path.normpath(root / name) != str(root / rel)
    entries = [e for e in root.iterdir() if e.name.lower() in _README_NAMES]
    return root / rel not in entries and any(os.path.realpath(e) == str(root / rel) for e in entries)


_MAX_PATH = 4096  # Linux's; resolving a path takes quadratic time


def _copied_files(checkout: Checkout) -> Callable[[str], bool]:
    """Whether the README finds a path that it names in the copy, seen from the
    folder where it starts."""
    here = _repo_files(checkout.path, checkout.ignored)
    if checkout.top is None:
        return here
    top = checkout.top.resolve()

    def exists(name: str) -> bool:
        if here(name):
            return True
        if len(name) > _MAX_PATH:
            return False
        try:
            p = (checkout.path / name).resolve()
            return p.relative_to(top).as_posix() in checkout.beside and p.exists()
        except (OSError, RuntimeError, ValueError):
            return False

    return exists


def _repo_files(root: Path, ignored: Collection[str] = ()) -> Callable[[str], bool]:
    """Whether the repo has a path a README names, but for those that git
    ignores; never looks outside it."""
    root = root.resolve()

    def exists(name: str) -> bool:
        if len(name) > _MAX_PATH:
            return False
        try:
            p = (root / name).resolve()
            inside = p.relative_to(root)
            return p.exists() and not any(str(part) in ignored for part in (inside, *inside.parents))
        except (OSError, RuntimeError, ValueError):  # a link loop, a NUL byte, a name too long
            return False

    return lru_cache(maxsize=None)(exists)  # each step asks about every file that the README has shown


def _go_programs(root: Path) -> Callable[[str], bool]:
    """Whether one of the repo's folders has a Go program, or may have one."""
    def has_go(folder: str) -> bool:
        try:
            files = [p for p in (root / folder).iterdir() if p.suffix == ".go"]
            if len(files) > _MOST_GO_FILES or any(p.is_symlink() or not p.is_file() for p in files):
                return True
            for p in files:
                with open(p, encoding="utf-8", errors="replace") as f:
                    package = _GO_PACKAGE.search(f.read(_MOST_OF_GO))
                if package is None or package[1] == "main":
                    return True
        except (OSError, ValueError):
            return True
        return False

    return lru_cache(has_go)


_MOST_GO_FILES, _MOST_OF_GO = 1000, 20_000
_GO_PACKAGE = re.compile(r"^package (\w+)", re.MULTILINE)


def _inside(root: Path, path: Path, label: str) -> Path:
    try:
        p = path.resolve()
    except (OSError, RuntimeError):  # a symlink loop, on some Pythons
        raise UnrotError(f"{label}: can't follow the link") from None
    if not p.is_relative_to(root):
        raise UnrotError(f"{label} must be inside the folder you give (it links to a file outside it)"
                         if path.is_symlink() else f"--file must be inside the folder you give: {label}")
    return p


_clean = report.clean


if __name__ == "__main__":
    sys.exit(main())
