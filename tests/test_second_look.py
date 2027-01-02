"""The AI check, with a stand-in for Claude: no key, no network, no cost."""

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic

from unrot import report, second_look
from unrot.cli import _find_readme, _github_annotations, _is_link, main
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult
from unrot.second_look import (NO_ANSWER, NO_PROBLEM, NOT_ASKED, PROBLEM, AiError, Look, connect, look,
                               take_key)

README = """\
# Demo

```sh
pip install demo
```

```sh
demo --fast now
```

## Contributing

```sh
make test
```
"""
OUTPUT = "error: unrecognized arguments: --fast\n"
FOUND = {"problem": True, "line": 8, "reason": "There is no --fast option.", "source": "cli.py",
         "quote": 'add_argument("--quick")'}


class FakeClaude:
    """Answers the real client's requests, one reply after the other."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx2.Headers] = []
        transport = httpx2.MockTransport(self._answer)
        self.client = Anthropic(api_key="sk-test", max_retries=0, base_url="https://api.anthropic.com",
                                http_client=httpx2.Client(transport=transport))

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/count_tokens"):
            return httpx2.Response(200, json={"input_tokens": 1000 + len(request.content) // 3})
        self.requests.append(json.loads(request.content))
        self.headers.append(request.headers)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx2.Response):
            return reply
        if isinstance(reply, tuple):
            return httpx2.Response(reply[0], json={"type": "error", "error": reply[1]})
        return httpx2.Response(200, json=reply)


def message(content: list[dict[str, Any]], stop: str, **usage: int) -> dict[str, Any]:
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": second_look.MODEL,
            "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 100, **usage}}


def answer(**changes: Any) -> dict[str, Any]:
    return message([{"type": "text", "text": json.dumps(FOUND | changes)}], "end_turn")


def use(name: str, **given: Any) -> dict[str, Any]:
    return message([{"type": "thinking", "thinking": "", "signature": "abc"},
                    {"type": "tool_use", "id": "toolu_1", "name": name, "input": given}], "tool_use")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(second_look, "RETRY_AFTER", (0.0, 0.0))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "demo"
    root.mkdir()
    (root / "README.md").write_text(README)
    (root / "cli.py").write_text('import argparse\nparser.add_argument("--quick")\n')
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    (root / ".env").write_text("PASSWORD=hunter2\n")
    return root


Ask = Callable[..., Look]


@pytest.fixture
def ask(repo: Path) -> Ask:
    def run(claude: FakeClaude, limit: float = 0.5, readme: str = README, output: str = OUTPUT) -> Look:
        steps = prepare_all(parse(readme), readme)
        results = {steps[0].block.index: BlockResult(exit_code=0, failed_line=None, output="ok\n",
                                                         duration=1.0),
                   steps[1].block.index: BlockResult(exit_code=2, failed_line=1, output=output,
                                                         duration=1.0)}
        r = report.build("README.md", steps, results, markdown=readme)
        return look(claude.client, limit, readme, r.blocks, steps, repo)
    return run


def test_a_problem_with_proof(ask: Ask) -> None:
    claude = FakeClaude(use("search_files", text="--fast", folder=""), answer())
    found = ask(claude)
    assert (found.status, found.line, found.source) == (PROBLEM, 8, "cli.py")
    first, second = claude.requests
    assert first["model"] == "claude-sonnet-5-6"
    assert "8: demo --fast now" in first["messages"][0]["content"]
    assert "unrecognized arguments" in first["messages"][0]["content"]
    # The conversation only grows, and thinking goes back as it came.
    assert second["messages"][0] == first["messages"][0]
    assert second["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "abc"}
    assert second["messages"][2]["content"][0]["tool_use_id"] == "toolu_1"


def test_the_only_tools_are_for_reading(ask: Ask) -> None:
    claude = FakeClaude(answer())
    ask(claude)
    assert [t["name"] for t in claude.requests[0]["tools"]] == ["list_files", "read_file", "search_files"]


def test_nothing_found(ask: Ask) -> None:
    assert ask(FakeClaude(answer(problem=False, line=0, source="", quote=""))).status == NO_PROBLEM


@pytest.mark.parametrize("source, quote", [
    ("README", "demo --fast now"), ("output", "unrecognized  arguments: --fast"),
    ("./cli.py", "import argparse")])
def test_where_a_proof_can_stand(ask: Ask, source: str, quote: str) -> None:
    assert ask(FakeClaude(answer(source=source, quote=quote))).status == PROBLEM


@pytest.mark.parametrize("changes", [
    {"quote": 'add_argument("--slow")'}, {"quote": "import"}, {"quote": ""}, {"source": "gone.py"},
    {"source": ".env", "quote": "PASSWORD=hunter2"}, {"source": "../demo/cli.py"}, {"source": "output"}])
def test_a_proof_that_does_not_exist(ask: Ask, changes: dict[str, str]) -> None:
    found = ask(FakeClaude(answer(**changes)))
    assert found.status == NO_ANSWER and "proof" in found.note and found.line is None


@pytest.mark.parametrize("line", [0, -1, 1, 5, 7, 14, 999])
def test_a_line_that_is_no_command_for_users(ask: Ask, line: int) -> None:
    found = ask(FakeClaude(answer(line=line)))
    assert found.status == NO_ANSWER and "in a command for users" in found.note


@pytest.mark.parametrize("text, line, at", [
    ("Run `demo --fast` once.", 8, 8), ("First:\n`$ demo --fast now`", 9, 9),
    ("First:\n`demo --fast`", 8, None),
    ("| a | b |\n|---|---|\n| x | `demo --fast` |", 10, 10),
    ("Call `demo.fast()`, or `demo`.", 8, None), ("Run demo --fast.", 8, None),
    ("x\n\n## Contributing\n\nRun `demo --fast`.", 12, None)])
def test_a_command_in_a_sentence(ask: Ask, text: str, line: int, at: int | None) -> None:
    readme = README.replace("```sh\ndemo --fast now\n```", f"\n{text}")
    assert ask(FakeClaude(answer(line=line)), readme=readme).line == at


@pytest.mark.parametrize("file", ["now", "YOUR_FILE"])
def test_code_and_shown_output_are_no_commands(ask: Ask, file: str) -> None:
    readme = README.replace("```sh\ndemo --fast now\n```",
                            f"```console\n$ demo --fast {file}\nall fine\n```\n\n"
                            "```python\nimport demo\n```")
    assert ask(FakeClaude(answer(line=8)), readme=readme).status == PROBLEM
    assert ask(FakeClaude(answer(line=9)), readme=readme).status == NO_ANSWER
    assert ask(FakeClaude(answer(line=13)), readme=readme).status == NO_ANSWER


@pytest.mark.parametrize("block, line, at", [
    ("$ demo \\\n>   --fast\nall fine", 9, 8), ("$ demo \\\n>   --fast\nall fine", 10, None),
    ("% demo YOUR_FILE\nall fine", 9, None), ("user@host:~$ demo YOUR_FILE\nall fine", 9, None),
    ("demo \\\n  --fast", 9, 8), ("cat > a.py <<EOF\nimport demo\nEOF", 8, 8),
    ("cat > a.py <<EOF\nimport demo\nEOF", 9, None), ("cat > a.py <<EOF\nimport demo\nEOF", 10, None)])
def test_a_finding_stands_where_its_command_starts(ask: Ask, block: str, line: int, at: int | None) -> None:
    readme = README.replace("demo --fast now", block)
    for text in (readme, readme.replace("\n", "\r\n"), readme.replace("\n", "\r")):
        assert ask(FakeClaude(answer(line=line)), readme=text).line == at


def test_a_block_in_a_quote(ask: Ask) -> None:
    readme = README.replace("```sh\ndemo --fast now\n```", "> ```sh\n> # note\n> demo --fast now\n> ```")
    assert ask(FakeClaude(answer(line=8)), readme=readme).line is None
    assert ask(FakeClaude(answer(line=9)), readme=readme).line == 9


def test_output_is_read_as_a_terminal_shows_it(ask: Ask) -> None:
    claude = FakeClaude(answer(source="output", quote='error: no "fast" option'))
    assert ask(claude, output='\x1b[1merror\x1b[0m: no "fast" option\n').status == PROBLEM
    assert 'error: no "fast" option' in claude.requests[0]["messages"][0]["content"]


def test_what_unrot_removed_is_no_proof(ask: Ask) -> None:
    claude = FakeClaude(answer(source="output", quote="token [key removed by unrot]"))
    assert ask(claude, output=f"token ghp_{'a' * 36}\n").status == NO_ANSWER


def test_what_the_tools_give(ask: Ask) -> None:
    claude = FakeClaude(use("list_files", folder=""), use("read_file", path="cli.py", first_line=1),
                        use("read_file", path=".env", first_line=1),
                        use("read_file", path="../x", first_line=1), use("run", command="ls"),
                        use("read_file", path="cli.py"), answer())
    ask(claude)
    given = [m["content"][0] for m in claude.requests[-1]["messages"][2::2]]
    assert given[0]["content"] == "README.md\ncli.py"
    assert "--quick" in given[1]["content"]
    assert all(g["content"].startswith("Can't read") for g in given[2:4])
    assert [g.get("is_error", False) for g in given] == [False] * 4 + [True] * 2
    assert "hunter2" not in json.dumps(claude.requests)


def test_keys_in_the_output_are_not_sent(ask: Ask) -> None:
    claude = FakeClaude(answer())
    ask(claude, output=f"token ghp_{'a' * 36}\n")
    assert "ghp_" not in json.dumps(claude.requests)


def test_a_key_in_the_error_that_the_report_quotes_is_not_sent(repo: Path) -> None:
    readme = "```sh\npython app.py | tee log\n```\n"
    steps = prepare_all(parse(readme), readme)
    output = ('Traceback (most recent call last):\n  File "app.py", line 1, in <module>\n'
              f"ValueError: {'long ' * 38}ghp_{'a' * 36}\n")
    result = BlockResult(exit_code=0, failed_line=None, output=output, duration=1.0)
    r = report.build("README.md", steps, {steps[0].block.index: result}, markdown=readme)
    assert "ghp_" in r.blocks[0].detail or r.blocks[0].bad_line
    claude = FakeClaude(answer(problem=False))
    look(claude.client, 0.5, readme, r.blocks, steps, repo)
    assert "ghp_" not in json.dumps(claude.requests)
    assert "printed an error: ValueError" in claude.requests[0]["messages"][0]["content"]


def test_what_a_command_prints_of_the_users_env_file(ask: Ask, repo: Path) -> None:
    (repo / ".env").write_text("export DB=\"hunter2 and more\"\n"
                               "MODE=production\nPORT=8000\nK=s3cretvalue # mine\n")
    claude = FakeClaude(answer())
    ask(claude, output="db hunter2 and more, production, port 8000, s3cretvalue\n")
    sent = claude.requests[0]["messages"][0]["content"]
    assert "db [key removed by unrot], production, port 8000, [key removed by unrot]" in sent


def test_a_folder_without_git(ask: Ask, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".git").rename(repo.parent / "gone")
    found = ask(FakeClaude(answer(problem=False)))
    assert not found.saw_files
    report.print_table(_report(found))
    assert "isn't a git repository" in capsys.readouterr().out
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # and nothing added yet
    found = ask(FakeClaude(answer(problem=False)))
    assert not found.saw_files
    report.print_table(_report(found))
    out = capsys.readouterr().out
    assert "not your files: git names none here that it may open." in out and "isn't a git" not in out


def test_cost(ask: Ask) -> None:
    usage = dict(input_tokens=1000, cache_creation_input_tokens=2000, cache_read_input_tokens=10_000,
                 output_tokens=500)
    reply = answer()
    reply["usage"] = usage
    assert ask(FakeClaude(reply)).cost == pytest.approx(0.002 + 0.005 + 0.001 + 0.005)


@pytest.mark.parametrize(("limit", "readme", "last"), [
    (0.3, README, "answer now"),
    # What is sent costs the most, and there is only money for one question.
    (0.5, README + "\n## More\n\n" + "Some words about it. \n" * 9000, "fails for a new user"),
])
def test_the_spending_limit_holds(ask: Ask, limit: float, readme: str, last: str) -> None:
    """Even if every reply is as long as it may be, and nothing is cached."""
    claude = FakeClaude(use("list_files", folder=""))
    asked = claude._answer
    counted = 0

    def dear(request: httpx2.Request) -> httpx2.Response:
        nonlocal counted
        if request.url.path.endswith("/count_tokens"):
            counted += 1
            return asked(request)
        body = json.loads(request.content)
        reply = asked(request).json()
        reply["usage"] = {"input_tokens": 0, "output_tokens": body["max_tokens"],
                          "cache_creation_input_tokens": 1000 + len(request.content) // 3}
        return httpx2.Response(200, json=reply)

    transport = httpx2.MockTransport(dear)
    claude.client = Anthropic(api_key="sk-test", http_client=httpx2.Client(transport=transport))
    found = ask(claude, limit=limit, readme=readme)
    assert found.status == NO_ANSWER and f"spending limit of ${limit:.2f}" in found.note
    assert 0.2 < found.cost <= limit and counted
    assert last in json.dumps(claude.requests[-1]["messages"][-1])


def test_a_lost_reply_counts_toward_the_limit(ask: Ask) -> None:
    claude = FakeClaude(httpx2.ReadTimeout("slow"))
    found = ask(claude, limit=0.15)
    assert [r["max_tokens"] for r in claude.requests] == [8000, pytest.approx(4700, abs=700)]
    assert found.cost == 0 and "got lost" in found.note


def test_what_lost_replies_may_have_cost_is_shown(ask: Ask) -> None:
    def shown(*replies: Any) -> tuple[Look, str]:
        found = ask(FakeClaude(*replies))
        return found, report.ai_lines(found, "README.md")[0]
    slow = httpx2.ReadTimeout("slow")
    found, says = shown(slow)
    assert 0.2 < found.lost < 0.5 and "took too long" in says
    assert f"$0.00, and up to ${found.lost:.2f} more for replies that got lost" in says
    # Also next to an answer, and after Ctrl-C.
    for replies in ((slow, answer()), (KeyboardInterrupt(),)):
        assert "more for replies that got lost" in shown(*replies)[1]
    # Without a connection nothing was sent.
    found, says = shown(httpx2.ConnectError("no network"))
    assert found.lost == 0 and says.endswith("$0.00): no answer: couldn't reach Anthropic's API")


def test_a_busy_api_is_asked_again(ask: Ask) -> None:
    busy = (529, {"type": "overloaded_error", "message": "Overloaded"})
    assert ask(FakeClaude(busy, httpx2.ConnectError("no network"), answer())).status == PROBLEM


def test_a_busy_api_is_asked_again_for_the_count_too(ask: Ask) -> None:
    claude, counted = FakeClaude(answer()), 0
    asked = claude._answer

    def busy(request: httpx2.Request) -> httpx2.Response:
        nonlocal counted
        counted += request.url.path.endswith("/count_tokens")
        if counted == 1 and not claude.requests:
            return httpx2.Response(529, json={"type": "error", "error": {
                "type": "overloaded_error", "message": "Overloaded"}})
        return asked(request)

    claude.client = Anthropic(api_key="sk-test", max_retries=0,
                              http_client=httpx2.Client(transport=httpx2.MockTransport(busy)))
    assert ask(claude, limit=0.07).status == PROBLEM and counted == 2


def test_it_ends_after_a_while(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(second_look, "TOTAL_TIMEOUT", 0.0)
    assert "minutes" in ask(FakeClaude(answer())).note


def test_the_time_limit_holds_within_a_reply(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    now, searches = [0.0], []

    def search(self: Any, text: str, folder: str) -> str:
        searches.append(text)
        now[0] += second_look.TOTAL_TIMEOUT / 2
        return "nothing"

    monkeypatch.setattr("time.monotonic", lambda: now[0])
    monkeypatch.setattr("unrot.files.ProjectFiles.search", search)
    reply = use("search_files", text="x", folder="")
    reply["content"] += [reply["content"][1] | {"id": f"toolu_{n}"} for n in range(2, 9)]
    assert "minutes" in ask(FakeClaude(reply, answer())).note
    assert len(searches) == 2


def test_too_many_private_values_mean_no_output(ask: Ask, repo: Path) -> None:
    (repo / ".env").write_text("".join(f"A=value-{n:05}\n" for n in range(3000)))
    claude = FakeClaude(answer())
    ask(claude, output="error: value-00001\n")
    sent = claude.requests[0]["messages"][0]["content"]
    assert "value-0" not in sent and "error:" not in sent and "Lines 8-8: " in sent


@pytest.mark.parametrize("target, file, sent", [
    ("notes.local.md", None, False), ("notes.local.md", "README.md", False), ("docs/README.md", None, True),
    ("secrets.yml", None, False)])
def test_a_readme_that_is_a_link(repo: Path, target: str, file: str | None, sent: bool) -> None:
    (repo / ".gitignore").write_text("*.local.md\n")
    (repo / "docs").mkdir()
    (repo / target).write_text(README)
    (repo / "README.md").unlink()
    (repo / "README.md").symlink_to(target)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    rel = _find_readme(repo, file, "here")
    assert str(rel) == target and _is_link(repo, file, rel)
    claude = FakeClaude(answer(problem=False))
    steps = prepare_all(parse(README), README)
    found = look(claude.client, 0.5, README, report.build("README.md", steps, {}).blocks, steps, repo,
                 linked=str(rel))
    assert bool(claude.requests) == sent
    assert found.status == (NO_PROBLEM if sent else NO_ANSWER) and (sent or "link to" in found.note)


@pytest.mark.parametrize("file", [None, "README.md", "./README.md"])
def test_a_readme_that_is_no_link(repo: Path, file: str | None) -> None:
    assert not _is_link(repo, file, _find_readme(repo, file, "here"))


def test_a_linked_readme_without_git(repo: Path) -> None:
    (repo / ".git").rename(repo.parent / "gone")
    steps = prepare_all(parse(README), README)
    blocks = report.build("README.md", steps, {}).blocks
    for linked, status in ("docs/README.md", NO_PROBLEM), ("secrets/README.txt", NO_ANSWER):
        assert look(FakeClaude(answer(problem=False)).client, 0.5, README, blocks, steps, repo,
                    linked=linked).status == status


def test_the_report_says_when_the_output_was_kept_back(
        ask: Ask, repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("unrot.files.MAX_VALUES", 1)
    (repo / ".env").write_text("A=value-0001\nB=value-0002\n")
    claude = FakeClaude(answer(problem=False))
    found = ask(claude, output="it printed value-0001\n")
    assert "it printed" not in claude.requests[0]["messages"][0]["content"]
    report.print_table(_report(found))
    assert "Claude didn't see what the commands printed" in capsys.readouterr().out
    assert "didn't see" in report.to_json(_report(found))["ai"]["note"]
    (repo / ".git").rename(repo.parent / "gone")
    report.print_table(_report(ask(FakeClaude(answer(problem=False)))))
    assert "Claude saw only the README, not your files" in capsys.readouterr().out


def test_a_linked_readme_that_is_all_git_tracks(repo: Path) -> None:
    (repo / "sub").mkdir()
    (repo / "sub" / "notes.local.md").write_text(README)
    (repo / "sub" / "README.md").symlink_to("notes.local.md")
    subprocess.run(["git", "-C", str(repo), "add", "sub/README.md"], check=True)
    steps = prepare_all(parse(README), README)
    claude = FakeClaude(answer(problem=False))
    found = look(claude.client, 0.5, README, report.build("README.md", steps, {}).blocks, steps, repo / "sub",
                 linked="notes.local.md")
    assert found.status == NO_ANSWER and not claude.requests


def test_a_readme_too_long_for_the_limit_costs_nothing(ask: Ask) -> None:
    claude = FakeClaude(answer())
    found = ask(claude, readme=README + "word " * 200_000)
    assert (found.cost, claude.requests) == (0, []) and "too little" in found.note


def test_it_does_not_read_forever(ask: Ask) -> None:
    found = ask(FakeClaude(use("list_files", folder="")), limit=100)
    assert "still reading" in found.note


@pytest.mark.parametrize("reply, note", [
    ((401, {"type": "authentication_error", "message": "invalid x-api-key"}), "refused the API key"),
    ((429, {"type": "rate_limit_error", "message": "slow down"}), "rate limit"),
    ((400, {"type": "invalid_request_error", "message": "Your credit balance is too low"}),
     "balance is too low"),
    ((529, {"type": "overloaded_error", "message": "Overloaded"}), "error 529"),
    ((404, {"type": "not_found_error", "message": f"model: {second_look.MODEL}"}), "update unrot"),
    ((404, {"type": "not_found_error", "message": "Not found"}), "error 404"),
    (httpx2.ConnectError("no network"), "couldn't reach"),
    (message([], "refusal"), "declined"),
    (message([{"type": "text", "text": "{"}], "max_tokens"), "cut off"),
    (message([{"type": "text", "text": "It works."}], "end_turn"), "couldn't be read"),
    (message([], "schema_enforcement_failed"), "schema_enforcement_failed"),
    (message([{"type": "text", "text": "[" * 20_000}], "end_turn"),
     "a login page|couldn't be read"),  # the second since Python 3.14
    (httpx2.Response(200, html="<h1>Log in</h1>"), "a login page"),
    (httpx2.Response(200, json={}), "a login page"),
    (KeyboardInterrupt(), "interrupted"),
])
def test_no_answer_never_raises(ask: Ask, reply: Any, note: str) -> None:
    found = ask(FakeClaude(reply))
    assert found.status == NO_ANSWER and re.search(note, found.note)


def test_an_answer_that_broke_the_form_is_asked_for_again(ask: Ask) -> None:
    claude = FakeClaude(message([], "schema_enforcement_failed"), answer())
    assert ask(claude).status == PROBLEM
    assert claude.requests[0]["messages"] == claude.requests[1]["messages"]


# -- the key -------------------------------------------------------------------


def test_the_key_leaves_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for wanted, got in ((True, "sk-test"), (False, None)):
        monkeypatch.setenv("ANTHROPIC_API_KEY", " sk-test\n")
        assert take_key(wanted) == got
        assert "ANTHROPIC_API_KEY" not in os.environ


@pytest.mark.parametrize("key", ["", "  ", "sk-…", "sk a"])
def test_no_key_stops_before_anything_runs(
        repo: Path, key: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    assert main(["run", "--ai", str(repo)]) == 2
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err and "to run" not in err and "sk" not in err
    assert "Max plan" in err or key.strip()


def test_without_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "anthropic", None)
    with pytest.raises(AiError, match="pip install .anthropic>=2.25"):
        connect("sk-test")


@pytest.mark.parametrize("version, fine", [("2.25.0", True), ("2.31.1", True),
                                           ("0.40.0", False), ("3.0.0", False)])
def test_the_version_of_the_package(version: str, fine: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("anthropic.__version__", version)
    if fine:
        connect("sk-test")
    else:
        with pytest.raises(AiError, match="2.25 or newer"):
            connect("sk-test")


def test_the_package_s_own_settings_do_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://other.example")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer x")
    monkeypatch.setenv("ANTHROPIC_LOG", "debug")
    client = connect("sk-test")
    assert client.base_url == "https://api.anthropic.com"
    assert client.max_retries == 0  # unrot counts what each request may cost
    assert "Bearer x" not in str(client.default_headers) and "ANTHROPIC_LOG" not in os.environ


def test_the_key_goes_only_into_the_header(ask: Ask) -> None:
    claude = FakeClaude(answer())
    ask(claude)
    assert "sk-test" in str(claude.headers[0].raw) and "sk-test" not in json.dumps(claude.requests)


def test_bad_limits(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for value in ("0", "-1", "nan", "inf", "much"):
        assert main(["run", "--ai", "--ai-limit", value, str(repo)]) == 2


# -- the report ----------------------------------------------------------------


def _report(ai: Look | None) -> report.RunReport:
    steps = prepare_all(parse(README), README)
    result = BlockResult(exit_code=0, failed_line=None, output="", duration=1.0)
    r = report.build("README.md", steps, {steps[0].block.index: result}, markdown=README)
    r.ai = ai
    return r


def test_a_finding_stands_next_to_the_verdict(capsys: pytest.CaptureFixture[str]) -> None:
    found = Look(PROBLEM, 0.123, 8, "No \x1b[31m--fast\noption.", "cli.py", "add_argument")
    plain, r = _report(None), _report(found)
    report.print_table(r)
    out = capsys.readouterr().out
    assert "AI check (Claude Sonnet 5.6, $0.12): line 8 is probably broken, please check" in out
    assert "Why: No --fast option." in out and "Proof, from cli.py: add_argument" in out
    assert f"README: {plain.verdict}" in re.sub("works as .*", "works-so-far", out)
    data, before = report.to_json(r), report.to_json(plain)
    assert data.pop("ai") == {"model": "claude-sonnet-5-6", "status": "problem", "line": 8,
                              "reason": "No --fast option.", "source": "cli.py", "quote": "add_argument",
                              "note": "", "cost_usd": 0.123}
    assert before.pop("ai") is None
    assert data == before


@pytest.mark.parametrize("ai, said", [
    (Look(NO_PROBLEM, 0.1), "found no command that fails"),
    (Look(NO_PROBLEM, 0.004), "under $0.01"),
    (Look(NOT_ASKED, note="a rule"), "AI check: not needed, a rule."),
    (Look(NO_ANSWER, note="too long"), "no answer: too long")])
def test_no_finding(ai: Look, said: str, capsys: pytest.CaptureFixture[str]) -> None:
    report.print_table(_report(ai))
    assert said in capsys.readouterr().out


def test_a_long_text_starts_no_line_of_its_own(capsys: pytest.CaptureFixture[str]) -> None:
    """The end of a shortened text stands on a line of its own elsewhere."""
    evil = ["x" * limit + "::error::forged".ljust(limit - limit // 4 - 6) + "." for limit in (1000, 300, 500)]
    report.print_table(_report(Look(PROBLEM, 0.1, 8, evil[0], "cli.py", evil[1])))
    report.print_table(_report(Look(NO_ANSWER, note=evil[2])))
    out = capsys.readouterr().out
    assert out.count(" ... ::error::forged") == 3 and "\n::" not in out


def test_a_finding_is_a_warning_on_its_line() -> None:
    found = Look(PROBLEM, 0.1, 8, "No such\n::error::option.", "cli.py", "100%\r\n::error::x")
    lines = _github_annotations("docs/README.md", _report(found))
    assert len(lines) == 1 and "\n" not in lines[0]
    assert lines[0].startswith("::warning file=docs/README.md,line=8,title=unrot AI check::Found by AI")
    assert _github_annotations("README.md", _report(Look(NOT_ASKED, note="no"))) == []
    [line] = _github_annotations("README.md", _report(Look(NO_ANSWER, note="no\n::error::key")))
    assert line.startswith("::warning title=unrot AI check::No answer from Claude: no ") and "\n" not in line


# -- unrot run -----------------------------------------------------------------


@pytest.mark.docker
@pytest.mark.parametrize("readme, asked", [
    ("```sh\necho hello\nls gone.txt\n```\n", True), ("```sh\necho hello\n```\n", False),
    ("```sh\npip install --no-such-option x\n```\n", False)])
def test_run_asks_only_when_the_rules_have_no_answer(
        repo: Path, base_image: str, readme: str, asked: bool, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "README.md").write_text(readme + "\n```sh\nenv | base64 -w0\nenv\n```\n")
    claude = FakeClaude(answer(line=3, source="output", quote="No such file or directory"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setattr("unrot.cli.connect", lambda key: claude.client)
    code = main(["run", "--ai", "--json", str(repo)])
    out, err = capsys.readouterr()
    data = json.loads(out)
    assert bool(claude.requests) == asked == ("sends the README" in err)
    assert code == (data["verdict"] == "fail")
    if asked:
        assert data["verdict"] == "couldn't-verify" and data["ai"]["status"] == "problem"
    else:
        assert data["ai"]["status"] == "not asked"
    assert "sk-secret" not in out + err
