"""The project's packages, which a README forgets to install, and a Node.js that is too new for it."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from unrot import node as node_module, report
from unrot.check import Mismatch
from unrot.cli import main
from unrot.node import (_AS_BEFORE, _AS_BUILT, _FILES_BACK, _FROM_BEFORE, _KEEP_NEW, _PUT_BACK, _REBUILD,
                        _REMEMBER, _SET_ASIDE, PROBE, Folder, Package, Repairs, _for, _is_member, _package,
                        further, installs_all, installs_here, look_around, majors, node_for, older,
                        readme_majors, too_new)
from unrot.needs import commands_in
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.retry import Budget, Ran, run_step
from unrot.runner import BlockResult, ShellSession
from unrot.supply import install_command

GYP = "npm error gyp ERR! build error\nnpm error gyp ERR! not ok"
NO_VITE = "\n> demo@1.0.0 build\n> vite build\n\nsh: 1: vite: not found"
CRASH = """/home/ubuntu/demo/node_modules/old/index.js:37
old.prototype.equal = 1;
    ^

TypeError: Cannot read properties of undefined (reading 'prototype')
    at Object.<anonymous> (/home/ubuntu/demo/node_modules/old/index.js:37:35)

Node.js v26.15.1"""


def _failed(output: str, line: int | None = 1, code: int = 1) -> BlockResult:
    return BlockResult(code, output, line, 0.1)


OK = BlockResult(0, "", None, 0.1)


class Shell:
    """What run_step needs of a session, in a project with this package.json."""

    def __init__(self, *results: BlockResult, package: dict[str, object] | None = None, node: int = 26,
                 install: str = "unrot-exit 0", ours: bool = True, log: str = "",
                 brings: bool = True, older: bool = False, ready: bool = True) -> None:
        self.results, self.install = list(results), install
        self.said: list[str] = []  # what was asked of it, in turn
        self.node, self.ours, self.log, self.brings = node, ours, log, brings
        self.tidied: list[str] = []  # what was done to the folder
        self.before_run: list[list[str]] = []  # the same, up to each run
        self.older, self.ready = older, ready
        self.package = {"folder": "/home/ubuntu/demo", "has": [], "deps": ["vite"], **(package or {})}

    def run(self, text: str, timeout: float, install_timeout: float | None) -> BlockResult:
        self.said.append(text.strip("\n"))
        self.before_run.append([*self.tidied])
        return self.results.pop(0)

    def run_server(self, text: str, line: int, timeout: float, **_: object) -> BlockResult:
        return self.run(text, timeout, None)

    def look(self, command: str, timeout: float = 30) -> str:
        if command == PROBE:
            path = "/opt/node/bin/node" if self.ours else "/home/ubuntu/.nvm/node"
            return "a job\n\nunrot-node " + json.dumps(
                {"node": f"v{self.node}.15.1", "path": path, "found": [self.package]}) + "\n"
        if command.startswith("command -v"):
            return "yes\n" if " npm " in command else ""
        if "unrot-exit" in command:
            self.said.append(command.split(" >")[0].rpartition("280 ")[2])
            return f"added 1 package\n{self.install}\n"
        if "echo kept" in command:
            return "kept\n"
        if "echo older" in command:
            return "older\n" if self.older else ""
        if "[ -e " in command:
            return "yes\n" if self.brings else ""
        for part, what in {"grep -vxFf": "as before", "cmp -s": "files back", "npm rebuild": "rebuilt",
                           'elif [ -d "$d/.unrot': "new ones kept", "mv ": "moved"}.items():
            if part in command:
                self.tidied.append(what)
                break
        if "echo ready" in command:
            return "ready\n" if self.ready else ""
        return self.log if command.startswith("tail") else ""

    def supply(self, tool: str) -> bool:
        self.said.append(f"supply {tool}")
        return True

    def use_node(self, major: int | None) -> bool:
        self.said.append(f"node {major}")
        return True

    def __getattr__(self, name: str) -> Callable[..., object]:
        """The rest finds nothing."""
        nothing = {"commands_of": (), "packages_of": (), "script_of": "", "reach": False}
        return lambda *_, **__: nothing.get(name)


def _ran(shell: Shell, *scripts: str, intro: str = "") -> tuple[Ran, list[str]]:
    """The last of these blocks, run, and the notes."""
    text = "# T\n\n" + intro + "\n\n" + "\n\n".join(f"```sh\n{s}\n```" for s in scripts) + "\n"
    steps = prepare_all(parse(text), text)
    node = Repairs(text)
    ran = run_step(shell, steps[-1], steps, Budget(100, None), text, set(), None, node)  # type: ignore[arg-type]
    return ran, node.notes


# -- Packages that aren't installed


@pytest.mark.parametrize(("output", "package", "installs"), [
    (NO_VITE, {}, "npm install"),
    ("$ vite build\n/usr/bin/bash: line 1: vite: command not found", {"has": ["bun.lock"]}, "bun install"),
    ("command not found: vite", {"manager": "yarn@4.1.0", "has": ["yarn.lock"]}, "yarn install"),
    ("Error: Cannot find module 'vite/client'\nRequire stack:", {"has": ["package-lock.json"]},
     "npm install"),
    ("Usage Error: Couldn't find the node_modules state file - running an install might help", {},
     "npm install"),
])
def test_the_projects_packages_are_installed(output: str, package: dict[str, object], installs: str) -> None:
    shell = Shell(_failed(output), OK, package=package)
    ran, notes = _ran(shell, "npm run build")
    assert ran.result.ok and shell.said[-2:] == [installs, "npm run build"]
    assert notes == [f"line 6 needs the project's own packages, and the README never says to install them: "
                     f"unrot ran `{installs}` first"]


def test_a_readme_that_mentions_the_install_in_its_text_is_told_something_else() -> None:
    _, notes = _ran(Shell(_failed(NO_VITE), OK), "npm run build", intro="Install the dependencies first.")
    assert "no command above it in the README installs them" in notes[0]


def test_the_error_of_a_server_is_in_its_whole_log() -> None:
    shell = Shell(BlockResult(1, "--- server log (/tmp/unrot-bg/1.log) ---\n    at x\n", None, 0.1,
                              server_error="exited with 1 before listening"), OK, log=NO_VITE)
    ran, notes = _ran(shell, "npm start")
    assert ran.result.ok and len(notes) == 1 and "npm install" in shell.said


@pytest.mark.parametrize(("output", "package"), [
    # bash says it of the README's own command, which no install of the project's brings.
    ("/tmp/unrot/block_1.sh: line 1: vite: command not found", {}),
    (NO_VITE, {"has": ["node_modules"]}),
    (NO_VITE, {"deps": []}),
    ("sh: 1: docker: not found", {}),
    ("Error: Cannot find module './dist/index.js'", {}),
    ("Error: Cannot find module 'other'", {}),  # the project doesn't list it
])
def test_what_an_install_wouldnt_help(output: str, package: dict[str, object]) -> None:
    shell = Shell(_failed(output), package=package)
    ran, notes = _ran(shell, "npm run build")
    assert not ran.result.ok and not notes and shell.said == ["npm run build"]


def test_what_the_packages_dont_bring_leaves_all_as_it_was() -> None:
    # `make lint` of a Python project, with a package.json for its docs.
    black = _failed("/bin/sh: 1: black: not found", code=2)
    shell = Shell(black, brings=False)
    ran, notes = _ran(shell, "make lint")
    assert ran.result.output == black.output and not notes and shell.tidied == ["as before"]
    assert shell.said == ["make lint", "npm install"]  # nothing of the README's ran that this could undo


def test_no_second_install_in_a_folder() -> None:
    # Nothing but peerDependencies, and npm is told to leave them out.
    shell = Shell(*[_failed(NO_VITE)] * 12, brings=False)
    _, notes = _ran(shell, "npm run build")
    assert not notes and shell.said.count("npm install") == 1


@pytest.mark.parametrize(("manager", "back"), [
    ("", ["files back"]), ("yarn@1.22.22", ["files back"]), ("yarn@4.1.0", [])])
def test_the_lock_files_go_before_the_step_goes_on(manager: str, back: list[str]) -> None:
    # `npm install x` or `npm pkg set` in there writes them, too, and that stays.
    shell = Shell(_failed(NO_VITE), OK, package={"manager": manager})
    ran, _ = _ran(shell, "npm run build\nnpm install x")
    assert ran.result.ok and shell.before_run == [[], back] and shell.tidied == back


def test_a_server_in_the_background_starts_again() -> None:
    lacks = _failed("Error: Cannot find module 'vite'\ncurl: (7) Failed to connect", 3, 7)
    shell = Shell(lacks, OK)
    ran, notes = _ran(shell, "npm start &\nsleep 2\ncurl localhost:3000")
    assert ran.result.ok and shell.said[-1] == "npm start &\nsleep 2\ncurl localhost:3000"
    assert notes[0].startswith("line 6 needs the project's own packages")


@pytest.mark.parametrize("script", [
    "npm start &\nmkdir a\ncurl localhost:3000", "npm start &\nnpm run api &\ncurl localhost:3000",
    "./demo &\nsleep 1\ncurl localhost:3000", "(sleep 5; echo 1 >x) &\ncd .\nmake lint"])
def test_no_repair_if_the_error_may_come_from_the_background(script: str) -> None:
    shell = Shell(_failed(NO_VITE, 3))
    ran, notes = _ran(shell, script)
    assert not ran.result.ok and not notes and shell.said == [script]


def test_the_error_after_an_install_isnt_told_as_the_first() -> None:
    first, second = _failed(NO_VITE), _failed("error TS2322")
    text = "# T\n\n```sh\nnpm run build\n```\n"
    steps, node = prepare_all(parse(text), text), Repairs(text)
    run_step(Shell(first, second), steps[0], steps, Budget(100, None), text, set(), None,  # type: ignore[arg-type]
             node)
    assert node.before == {steps[0].block.index: first} and len(node.notes) == 1
    assert not further(first, second) and further(first, _failed("x", 2))


@pytest.mark.parametrize("above", ["npm install", "cd web && yarn", "pnpm i --frozen-lockfile"])
def test_an_install_above_that_didnt_bring_them_is_the_readmes(above: str) -> None:
    shell = Shell(_failed(NO_VITE))
    assert not _ran(shell, above, "npm run build")[1] and "npm install" not in shell.said


def test_an_install_that_fails_changes_nothing() -> None:
    shell = Shell(_failed(NO_VITE), install="npm error 404\nunrot-exit 1")
    ran, notes = _ran(shell, "npm run build")
    assert ran.result.output == NO_VITE and not notes and shell.tidied == ["as before"]


@pytest.mark.parametrize(("command", "all_of_them"), [
    ("npm install", True), ("npm ci", True), ("yarn", True), ("yarn --frozen-lockfile", True),
    ("bun i", True), ("npm install demo", False),
    ("yarn build", False), ("npm run build", False), ("uv install", False)])
def test_installs_all(command: str, all_of_them: bool) -> None:
    assert installs_all(commands_in(command)[0]) is all_of_them


def test_a_workspace_is_installed_at_its_top() -> None:
    def around(workspaces: object = None, pnpm: str = "") -> str:
        found = [{"folder": "/w/apps/web", "deps": ["vite"]},
                 {"folder": "/w", "workspaces": workspaces, "pnpm": pnpm, "has": ["pnpm-lock.yaml"]}]
        shell = Shell()
        shell.look = lambda command, timeout=30: (  # type: ignore[method-assign]
            "\nunrot-node " + json.dumps({"node": "v26.1.0", "found": found}))
        folder = look_around(shell)
        assert folder is not None and folder.package.folder == "/w/apps/web"
        return folder.top.folder

    assert around(["apps/*"]) == around({"packages": ["./apps/**"]}) == "/w"
    assert around(pnpm="packages:\n  # all\n  - 'apps/*'\n\ncatalog:\n  x: 1\n") == "/w"
    assert around(["packages/*"]) == around(["apps/*", "!apps/web"]) == around() == "/w/apps/web"


def test_no_pattern_of_a_workspace_takes_long() -> None:
    top = Package("/w", workspaces=("*" * 40 + "x", "**/" * 60 + "x", "packages/*"))
    assert _is_member("/w/packages/some-package-name-here", top)
    assert not _is_member("/w/apps/some-package-name-here", top)
    assert not _is_member("/w/" + "a/" * 100_000, Package("/w", workspaces=("**/" * 60 + "x",) * 200))
    found: dict[str, object] = {"folder": "/w", "workspaces": ["a" * 201, *["x"] * 1000]}
    assert len(_package(found).workspaces or ()) < 200


@pytest.mark.parametrize("said", ["", "\nunrot-node [1]", "\nunrot-node {", '\nunrot-node {"found": [3]}',
                                  '\nunrot-node {"node": 1, "found": []}'])
def test_a_node_of_the_readmes_own_may_say_anything(said: str) -> None:
    shell = Shell()
    shell.look = lambda command, timeout=30: said  # type: ignore[method-assign]
    assert look_around(shell) is None


def _folder(tmp_path: Path) -> tuple[Path, Callable[[str], str]]:
    """A project on this machine, and what runs one of the scripts for it."""
    demo = tmp_path / "my demo"
    (demo / "packages/a").mkdir(parents=True)
    (demo / "package.json").write_text("{}")
    folder = Folder(26, True, Package(str(demo)), Package(str(demo)))

    def run(script: str) -> str:
        script = _for(script, folder).replace("/tmp/unrot-kept", str(tmp_path / "kept"))
        return subprocess.run(["bash", "--norc", "-c", script], check=False, timeout=20, text=True,
                              stdout=subprocess.PIPE).stdout
    return demo, run


def test_a_folder_may_have_any_name() -> None:
    package = Package("/w/{folders} {top}/it's")
    assert _for("{top} {folders}", Folder(26, True, package, package)) == " ".join(
        ["""'/w/{folders} {top}/it'"'"'s'"""] * 2)


def _files(demo: Path) -> set[str]:
    return {str(p.relative_to(demo)) for p in demo.rglob("*") if p.is_file()}


def test_lock_files_of_an_install_go_again(tmp_path: Path) -> None:
    demo, run = _folder(tmp_path)
    (demo / "yarn.lock").write_text("old")
    run(_REMEMBER)
    (demo / "yarn.lock").write_text("new")
    for new in "package-lock.json", "dist.js", "node_modules/x", "packages/a/node_modules/x":
        (demo / new).parent.mkdir(exist_ok=True)
        (demo / new).write_text("new")
    run(_FILES_BACK)
    assert (demo / "yarn.lock").read_text() == "old"
    assert _files(demo) == {"package.json", "yarn.lock", "dist.js", "node_modules/x",
                            "packages/a/node_modules/x"}
    run(_AS_BEFORE)
    assert _files(demo) == {"package.json", "yarn.lock"}


def test_nothing_goes_if_it_isnt_known_what_was_there(tmp_path: Path) -> None:
    demo, run = _folder(tmp_path)
    (demo / "package-lock.json").write_text("")
    run(_AS_BEFORE)
    run(_FILES_BACK)
    assert _files(demo) == {"package.json", "package-lock.json"}


def test_the_old_node_modules_come_back(tmp_path: Path) -> None:
    demo, run = _folder(tmp_path)
    (demo / "node_modules").mkdir()
    (demo / "node_modules/old").write_text("")
    for after in _KEEP_NEW, _PUT_BACK:
        run(_SET_ASIDE)
        assert not (demo / "node_modules").exists()
        run(after)
        assert _files(demo) == {"package.json", "node_modules/old"}
    run(_SET_ASIDE)
    (demo / "node_modules").mkdir()
    (demo / "node_modules/new").write_text("")
    run(_KEEP_NEW)
    assert _files(demo) == {"package.json", "node_modules/new"}


# -- A Node.js that is too new


@pytest.mark.parametrize(("versions", "good", "bad"), [
    (">=18", {18, 26}, {16}),
    (">=22.13.0 <23.0.0", {22}, {21, 23, 26}),
    ("^20.19.0 || >=22.12.0", {20, 22, 26}, {18, 21}),
    ("18 - 22", {18, 22}, {24}),
    ("<=22", {22}, {23}),
    ("<22.5", {21}, {22}),
    (">22", {24}, {22}),
    ("v22.3.1\n", {22}, {24}),
    ("20.x, *", {20}, {22}),
])
def test_an_npm_range(versions: str, good: set[int], bad: set[int]) -> None:
    allowed = majors(versions)
    assert allowed is not None and good <= allowed and bad.isdisjoint(allowed)


def test_what_isnt_a_range() -> None:
    assert majors("lts/*") is None and majors("latest") is None and majors("workspace:^") is None


def test_no_pattern_takes_long() -> None:
    # It is a stranger's README or log, and nothing stops a search that takes an hour.
    patterns = [x for x in vars(node_module).values() if isinstance(x, re.Pattern)]
    assert len(patterns) > 15
    parts = ["Node.js 18", "node](", "^18 || ", "gyp ERR! ", "Cannot find module 'a", "install the ", "a b: ",
             "TypeError: x\n", 'Expected version "', "node 26.1.1 ", "node_modules/.bin/a", "1", "x:dev: ",
             " ", "\n", "\t"]
    texts = [(part * 64_000)[:64_000] for part in parts]
    texts += [f"{part}{gap * 64_000}x" for part in parts for gap in " \n"]
    began = time.monotonic()
    for text in texts:
        for pattern in patterns:
            pattern.search(text)
        readme_majors(text)
        too_new(text)
        majors(text)
    assert time.monotonic() - began < 60


@pytest.mark.parametrize(("text", "good", "bad"), [
    ("Node.js 22+", {22, 26}, {20}),
    ("- **Node.js** (v20.x – v22.x)", {20, 22}, {18, 24, 26}),
    ("- **Node.js** v18 or later", {18, 26}, {16}),
    ("[Node.js](https://nodejs.org) 16.x", {16}, {18}),
    ("Node >=18 <23", {18, 22}, {24}),
    ("Node.js 20 or lower", {18, 20}, {22}),
    ("Node 20 and Node.js 22.x", {22}, {20, 24}),
    ("needs Node.js 18, 20 or 22", {18, 22, 26}, set()),
    ("Node.js 18.x / 20.x / 22.x", {18, 20, 22}, {16, 19, 24, 26}),
    ("Node.js 18.x, 20.x, or 22.x", {18, 20, 22}, {24}),
    ("Node.js: ^20.0.0 || ^22.0.0", {20, 22}, {21, 24}),
    ("Node.js 18.x, 20.x or later", {18, 19, 26}, {16}),
    ("Node.js 16 or lower is not supported", {17, 26}, {14, 16}),
    ("Node.js 18+ (Node.js 16 or lower is not supported)", {18, 26}, {16}),
    ("Does not work with Node.js 18 or older", {19, 26}, {16, 18}),
    ("We dropped support for Node 14", {16, 26}, {14}),
])
def test_a_version_in_the_text(text: str, good: set[int], bad: set[int]) -> None:
    allowed = readme_majors(text)
    assert allowed is not None and good <= allowed and bad.isdisjoint(allowed)


@pytest.mark.parametrize("text", [
    "Node.js", "node_modules 22", "Node.js needs 2 cores", "my-node 22", "node/22"])
def test_no_version_in_the_text(text: str) -> None:
    assert readme_majors(text) is None


def test_the_one_that_the_readme_asks_for() -> None:
    text = "- Node.js (v20.x – v22.x)"
    assert node_for(text, ">=22.13.0 <23.0.0") == 22
    assert node_for("Node.js 16.x", "^16") == 16
    assert node_for(text, "") is None and node_for(text, ">=18") is None  # the project doesn't agree
    assert node_for("Node.js 18", "<23") is None  # the README would have 26, too


@pytest.mark.parametrize(("output", "blames"), [
    (GYP, True), (CRASH, True), ("Starting\n" + CRASH.replace("\n\nNode.js v26.15.1", ""), True),
    (" ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment\n\nYour Node version is incompatible with", True),
    ('error demo@1.0.0: The engine "node" is incompatible with this module. Expected version "^22".', True),
    ("You are using Node.js 26.15.1, which is not supported", True),
    ("Error: connect ECONNREFUSED\n    at x (/a/node_modules/mysql/index.js:1:1)\n\nNode.js v26.15.1", False),
    ("TypeError: x is not a function\n    at main (/home/ubuntu/demo/index.js:1:1)\n\n"
     "Node.js v26.15.1", False),
    ("Your pnpm version is incompatible with", False),
    ("gyp ERR! stack FetchError: request to https://nodejs.org failed, reason: ECONNRESET", False),
])
def test_what_a_node_version_can_cause(output: str, blames: bool) -> None:
    assert too_new(output) is blames


@pytest.mark.parametrize(("package", "intro", "output", "tried"), [
    ({}, "", GYP, [24, 22]),
    ({"engines": ">=16"}, "", GYP, [24, 22]),
    ({"engines": ">=16"}, "Needs Node.js 22.x", GYP, [22]),
    ({"nvmrc": "v22.3.0"}, "", GYP, [22, 24]),
    ({"nvmrc": "26"}, "", GYP, [24, 22]),
    ({"engines": "^18 || ^20"}, "", GYP, [20]),
    ({"engines": ">=26"}, "", GYP, []),
    ({}, "", GYP + '\nExpected version "^22.1.0". Got "26.15.1"', [22]),
    # Only a Node.js that is long out of support has it, and the README is to say so.
    ({"engines": ">=10 <17"}, "", "code: 'ERR_OSSL_EVP_UNSUPPORTED'", []),
    ({"engines": ">=10 <17"}, "Needs Node.js 14", "code: 'ERR_OSSL_EVP_UNSUPPORTED'", [16]),
    ({}, "Needs Node.js 18", "code: 'ERR_OSSL_EVP_UNSUPPORTED'", []),
])
def test_which_ones_are_tried(package: dict[str, object], intro: str, output: str, tried: list[int]) -> None:
    folder = look_around(Shell(package=package))
    assert folder is not None and older(folder, output, intro) == tried


def test_an_older_node_that_helps() -> None:
    shell = Shell(_failed(GYP, None), _failed(GYP, None), OK)
    ran, notes = _ran(shell, "npm install && npm link")
    assert ran.result.ok
    assert shell.said == ["npm install && npm link", "node 24", "npm install && npm link", "node None",
                          "node 22", "npm install && npm link"]
    assert notes == ["line 6 fails with Node.js 26, and not with 22, so unrot went on with that: the README "
                     "doesn't say which version it needs"]


@pytest.mark.parametrize(("command", "here"), [
    ("npm install", True), ("npm install demo", True), ("yarn", True), ("npm ci && npm link", True),
    ("npm install -g ./x.tgz", False), ("(cd client && npm install)", False), ("cd client; npm ci", False),
    ("npm --prefix web install", False), ("pnpm -C web i", False), ("yarn --cwd=web install", False),
    ("npm run build", False)])
def test_node_modules_go_only_for_an_install_in_their_place(command: str, here: bool) -> None:
    assert installs_here(command) is here
    shell = Shell(_failed(GYP, None if "&&" in command else 1), OK)
    _ran(shell, command)
    assert shell.tidied == ([*(["moved"] if here else ["rebuilt"]), "new ones kept"])


def test_node_modules_with_more_in_them_stay() -> None:
    # An `npm run generate` above may have put something in there.
    for shell, script in ((Shell(_failed(GYP), older=True), "npm install x"),
                          (Shell(_failed(GYP, 2)), "npm run setup\nnpm install x")):
        ran, notes = _ran(shell, script)
        assert ran.result.output == GYP and not notes and shell.said == [script] and not shell.tidied
    shell = Shell(_failed(GYP, 2), OK)
    assert _ran(shell, "cd web\nnpm install x")[0].result.ok


def test_a_rebuild_that_is_cut_off_is_no_help() -> None:
    shell = Shell(_failed(GYP), ready=False)
    ran, notes = _ran(shell, "npm run build")
    assert ran.result.output == GYP and not notes
    assert shell.said == ["npm run build", "node 24", "node None", "node 22", "node None"]
    assert shell.tidied == ["rebuilt", "moved"] * 2


@pytest.mark.parametrize("code", [0, 1, 124, 137])
def test_a_half_built_folder_goes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    demo, run = _folder(tmp_path)
    built = demo / "node_modules/a/build/Release/a.node"
    built.parent.mkdir(parents=True)
    built.write_text("old")
    (tmp_path / "npm").write_text(f"#!/bin/sh\necho half >node_modules/a/build/Release/a.node; exit {code}\n")
    (tmp_path / "npm").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    assert ("ready" in run(_REBUILD)) is (code < 124) and built.read_text() == "half\n"
    run(_AS_BUILT)
    assert built.read_text() == "old" and not (demo / ".unrot-node_modules").exists()
    run(_AS_BUILT)
    assert built.read_text() == "old"


@pytest.mark.parametrize(("intro", "script", "reason"), [
    ("", "node --allow-net x.js", "another Node.js version"), ("", "./start.sh", "another Node.js version"),
    ("", "curl localhost:3000", "another Node.js version"), ("", "cat nothing.txt", None),
    ("Needs Node.js 24.x", "node --allow-net x.js", None)])
def test_what_an_older_node_lacks_isnt_the_readmes(intro: str, script: str, reason: str | None) -> None:
    text = f"# T\n\n{intro}\n\n```sh\nnpm install\n```\n\n```sh\n{script}\n```\n\n```\nyes\n```\n"
    steps = prepare_all(parse(text), text)[:2]
    shell, node = Shell(_failed(GYP), OK, _failed("bad option", 1, 9)), Repairs(text)
    budget = Budget(100, None)
    results = {s.block.index: run_step(shell, s, steps, budget, text, set(), None, node).result  # type: ignore[arg-type]
               for s in steps}
    at = steps[1].block.index
    assert (results[at].older_node == 24) is (reason is not None)
    b = report.build("README.md", steps, results, markdown=text).blocks[1]
    assert (b.reason == reason if reason else b.reason != "another Node.js version") and b.status != "pass"
    if reason:
        other = {at: Mismatch(13, "yes", ("no",))}
        results[at] = replace(results[at], exit_code=0, failed_line=None)
        b = report.build("README.md", steps, results, mismatches=other, markdown=text).blocks[1]
        assert (b.status, b.reason) == ("couldn't-verify", reason)


def test_a_crash_that_doesnt_come_back_isnt_nodes() -> None:
    first = _failed(CRASH)
    for second in OK, _failed("other"):
        shell = Shell(first, second)
        ran, notes = _ran(shell, "node main.js")
        assert ran.result.output == CRASH and not notes and "node 24" not in shell.said
    shell = Shell(first, first, OK)
    ran, notes = _ran(shell, "node main.js")
    assert ran.result.ok and len(notes) == 1


def test_an_older_node_that_doesnt_help() -> None:
    first = _failed(GYP)
    shell = Shell(first, _failed("other"), _failed("other"))
    ran, notes = _ran(shell, "npm install")
    assert ran.result.output == GYP and not notes and shell.said[-1] == "node None"


def test_no_second_try_that_the_limit_would_cut_off() -> None:
    shell = Shell(BlockResult(1, GYP, 1, 95))
    assert not _ran(shell, "npm install")[1] and shell.said == ["npm install"]


def test_nothing_is_put_back_in_a_shell_that_is_gone() -> None:
    gone = BlockResult(None, "", None, 0.1, timed_out=True)
    shell = Shell(_failed(GYP), gone)
    ran, notes = _ran(shell, "npm install")
    assert ran.result.timed_out and not notes and shell.said == ["npm install", "node 24", "npm install"]


def test_a_node_of_the_readmes_own_stays() -> None:
    for shell in (Shell(_failed(GYP), ours=False), Shell(_failed(GYP), node=24)):
        assert not _ran(shell, "npm install")[1] and shell.said == ["npm install"]


def test_what_the_note_says_of_the_readme() -> None:
    def note(intro: str, **package: object) -> str:
        return _ran(Shell(_failed(GYP), OK, package=package), "npm install", intro=intro)[1][0].split(": ")[1]
    assert note("Node.js 18+") == "by what the README says, 26 would do"
    assert note("Node.js 22.x") == "the README asks for an older one"
    assert note("", engines="^22") == "the project's settings ask for that, but the README doesn't say so"


def test_a_package_manager_in_the_version_that_the_project_names() -> None:
    def says(tool: str, manager: str) -> str:
        return (install_command(tool, f'"packageManager": "{manager}\n') or "").split(" || ")[0].split()[-1]
    assert says("yarn", "yarn@4.18.0") == "@yarnpkg/cli-dist@4.18.0"
    assert says("yarn", "yarn@1.22.22") == "yarn@1.22.22"
    assert says("pnpm", "pnpm@10.33.0") == "pnpm@10.33.0"
    assert says("bunx", "bun@1.3.10") == "bun@1.3.10"
    assert says("yarn", "pnpm@10.33.0") == "yarn" == says("yarn", "yarn@4.0.0;rm -rf /")
    assert says("yarn", f"yarn@{'4' * 5000}.0.0") == "yarn"


# -- In a container


def _project(folder: Path, readme: str, package: dict[str, object]) -> str:
    (folder / "README.md").write_text(readme)
    (folder / "package.json").write_text(json.dumps({"name": "demo", "version": "1.0.0", **package}))
    (folder / "index.js").write_text("console.log(require('is-number')(1))\n")
    return str(folder)


@pytest.mark.docker
def test_packages_that_the_readme_forgets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = _project(tmp_path, "# Demo\n\n```sh\nnpm run build\n```\n", {
        "dependencies": {"is-number": "7.0.0"}, "scripts": {"build": "node index.js"}})
    assert main(["run", target]) == 0
    assert "the README never says to install them: unrot ran `npm install` first" in capsys.readouterr().out
    main(["run", target, "--strict", "--json"])
    told = json.loads(capsys.readouterr().out)
    assert told["blocks"][0]["status"] != "pass" and "unrot ran" not in str(told["notes"])


@pytest.mark.docker
def test_what_the_readmes_own_commands_write_stays(tmp_path: Path,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    target = _project(tmp_path, "# Demo\n\n```sh\nnpm run setup\n```\n\n```sh\nnpm run hello\n```\n\n```sh\n"
                      "npm start &\nsleep 2\ncurl -f http://localhost:3000/\n```\n", {
        "dependencies": {"is-number": "7.0.0"},
        "scripts": {"setup": "node index.js && npm pkg set scripts.hello='echo hi'",
                    "start": "node server.js"}})
    (tmp_path / "server.js").write_text(
        "require('is-number'); require('http').createServer((q, s) => s.end('ok')).listen(3000)\n")
    assert main(["run", target, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"


@pytest.mark.docker
def test_which_node_modules_the_step_made_itself(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        shell.run("mkdir -p demo && cd demo && mkdir node_modules\n")
        package = Package("/home/ubuntu/demo")
        asks = _for(_FROM_BEFORE, Folder(26, True, package, package))
        assert "older" not in shell.look(asks)
        shell.run("touch node_modules/x\n")
        assert "older" in shell.look(asks)


@pytest.mark.docker
def test_another_node_and_the_first_one_again(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        before = shell.run("node --version\n").output
        assert shell.use_node(22)
        r = shell.run("node --version; sudo node --version; npm --version >/dev/null\n")
        assert r.ok and r.output.count("v22.") == 2
        assert shell.use_node(24) and shell.run("node --version\n").output.startswith("v24.")
        assert shell.use_node(None) and shell.run("node --version\n").output == before
        assert not shell.use_node(3) and shell.run("node --version\n").output == before


@pytest.mark.docker
def test_the_yarn_that_the_project_names(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        shell.run("mkdir -p demo/src && cd demo/src\n"
                  """echo '{"packageManager": "yarn@4.9.1"}' >../package.json\n""")
        assert shell.supply("yarn") and shell.run("yarn --version\n").output.startswith("4.9.1")
