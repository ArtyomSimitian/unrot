"""The page of a GitHub Actions run (summary.py)."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from unrot import report, summary
from unrot.checkout import Checkout
from unrot.cli import _clones_the_original, _github_annotations, _not_found, _released, main
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.published import Published
from unrot.runner import BlockResult

OK = BlockResult(0, "", None, 0.1)
SHA = "a" * 40
TARGET = report.Target("local", "me/demo", "/x", None, SHA)


def _built(md: str, *results: BlockResult, strict: bool = True, name: str = "README.md") -> report.RunReport:
    steps = prepare_all(parse(md), md)
    runnable = [s.block.index for s in steps if s.script is not None]
    ran = dict(zip(runnable, results, strict=False))
    r = report.build(name, steps, ran, markdown=md, strict=strict)
    r.target = TARGET
    return r


def _html(text: str) -> str:
    return str(MarkdownIt("commonmark", {"html": True}).enable("table").render(text))


def test_a_failure_names_the_command_and_shows_its_output() -> None:
    r = _built("```sh\npip install x\nls nope\n```\n\n```sh\necho\n```\n",
               BlockResult(2, "ls: cannot access 'nope'", 2, 0.1))
    text = summary.markdown("docs/README.md", r)
    page = _html(text)
    assert text.startswith("### \u274c Probably broken, please check: <code>docs/README.md</code>\n")
    link = f"https://github.com/me/demo/blob/{SHA}/README.md?plain=1#L3"
    assert f'<code>ls nope</code> at <a href="{link}">docs/README.md:3</a>: exit 2 at line 3</p>' in page
    assert "ls: cannot access 'nope'\n```" in text and "If the README is right, put" in text
    assert page.count("<tr>") == 3 and "not reached" in page


def test_links_go_to_the_file_in_a_folder_of_the_repo() -> None:
    r = _built("```sh\nfalse\n```\n", BlockResult(1, "", 1, 0.1), name="docs/USE.md")
    r.target = replace(TARGET, within="packages/my app")
    link = f"https://github.com/me/demo/blob/{SHA}/packages/my%20app/docs/USE.md?plain=1#L2"
    assert f'<a href="{link}">packages/my app/docs/USE.md:2</a>' in _html(
        summary.markdown("packages/my app/docs/USE.md", r))


def test_the_page_says_how_to_go_on() -> None:
    text = summary.markdown("README.md", _built("1. Do:\n\n    ```sh\n    demo\n    ```\n", BlockResult(
        None, "y" * 9000, None, 9.0, timed_out=True)))
    assert "`block-timeout` in the GitHub Action" in text and "code block. Indent it by 4 spaces" in text
    assert len(text) < 2000


def test_other_failures_are_named_too() -> None:
    md = "```sh\npip install nope\n```\n\n```sh\npip install gone\n```\n"
    first, second = (BlockResult(1, f"ERROR: No matching distribution found for {name}\n", 1, 0.1)
                     for name in ("nope", "gone"))
    text = summary.markdown("README.md", _built(md, first, second, strict=False))
    assert "Also went wrong, with one line of the output:\n\n```text\n" in text
    assert "found for nope" in text.partition("Also went wrong")[2].partition("| Block |")[0]
    assert "Also went wrong" not in summary.markdown("README.md", _built(md, first, OK, strict=False))


def test_steps_that_wait_for_the_same_one_share_a_row() -> None:
    bad = BlockResult(1, "odd\n", 1, 0.1)
    text = summary.markdown("README.md", _built("```sh\ndemo x\n```\n\n" * 5, *[bad] * 5, strict=False))
    page = _html(text)
    assert page.count("<tr>") == 3  # with the header
    assert "may depend on line 2 (exit 1 at line 6); the same for 3 more blocks, at lines 10, 14, 18" in page
    assert "\nlines 6, 10, 14, 18: odd\n" in text
    # However many they are, and however long the reason is.
    many = _built("```sh\ndemo x\n```\n\n" * 95, *[bad] * 95, strict=False)
    text = summary.markdown("README.md", many)
    assert "at lines 10, 14, " in text and ", 126 and 63 more |" in text


@pytest.mark.parametrize(("md", "results", "head"), [
    ("```sh\ntrue\n```\n", [OK], "\u2705 Works"),
    ("```sh\npip install x\n```\n\n```sh\ndocker ps\n```\n", [OK],
     "\u2705 Works as far as unrot can check"),
    ("```sh\ndocker ps\n```\n", [],
     "\u26a0\ufe0f Nothing failed for certain, but unrot couldn't verify 1 block"),
    ("## Install\n\n```sh\npip install x\n```\n\n```sh\npip install git+git://github.com/a/x.git\n```\n",
     [OK],
     "\u26a0\ufe0f What ran here works, but something else that the README shows can't"),
    ("```python\nx\n```\n", [], "\u26a0\ufe0f Nothing was checked"),
])
def test_the_headline_does_not_hide_what_was_not_checked(md, results, head) -> None:
    text = summary.markdown("README.md", _built(md, *results))
    assert text.splitlines()[0] == f"### {head}: <code>README.md</code>"
    fake = summary.headline("\u2705 README.md works.md", _built(md, *results))
    assert fake == f"{head}: <code>\u2705 README.md works.md</code>"


def test_nothing_from_the_readme_or_the_container_becomes_markup() -> None:
    evil = "</code><img src=x>|[a](http://x)`b`**c**&lt;"
    r = _built(f"```sh\nfalse '{evil}'\n```\n", BlockResult(1, f"```\n{evil}\n````\n# x\n\x1b[31m", 1, 0.1),
               name=f"{evil}.md")
    page = _html(summary.markdown(f"{evil}.md", r))
    assert "<img" not in page and "<strong>" not in page and "<h1>" not in page
    assert re.findall('href="([^"]*)"', page) == [
        f"https://github.com/me/demo/blob/{SHA}/%3C/code%3E%3Cimg%20src%3Dx%3E%7C%5Ba%5D%28http%3A//x%29%60b%60"
        "%2A%2Ac%2A%2A%26lt%3B.md?plain=1#L2"] * 2
    assert page.count("<td>") == 3  # the | stayed inside its cell
    assert "&lt;/code&gt;&lt;img src=x&gt;" in page  # and is there to be read


def test_no_link_without_a_proper_address() -> None:
    r = _built("```sh\nfalse\n```\n", BlockResult(1, "", 1, 0.1))
    for target in (None, replace(TARGET, sha=None), replace(TARGET, slug=None), replace(TARGET, slug='a/"')):
        r.target = target
        assert "<a " not in summary.markdown("README.md", r)


def test_nothing_that_github_links_by_itself() -> None:
    r = _built("```sh\nfalse www.example.com a@example.com @me\n```\n", BlockResult(1, "", 1, 0.1))
    command = next(line for line in summary.markdown("README.md", r).split("\n") if line.startswith("<code>"))
    assert "www&#46;example.com a<span>&#64;</span>example.com <span>&#64;</span>me" in command


def test_a_long_reason_stays_in_its_row() -> None:
    r = _built("```sh\nfalse\n```\n", BlockResult(1, "", 1, 0.1))
    r.blocks[0] = replace(r.blocks[0], detail="x" * 900)
    assert _html(summary.markdown("README.md", r)).count("<tr>") == 2


def test_it_is_added_to_the_file_only_with_annotations(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    page = tmp_path / "summary"
    page.write_text("before\n")
    monkeypatch.setenv(summary.ENV, str(page))
    assert main(["run", str(tmp_path)]) == 0
    assert page.read_text() == "before\n"
    assert main(["run", str(tmp_path), "--annotations"]) == 0
    assert page.read_text().startswith("before\n### \u26a0\ufe0f Nothing was checked: <code>README.md<")
    monkeypatch.setenv(summary.ENV, str(tmp_path / "no" / "folder"))
    assert main(["run", str(tmp_path), "--annotations"]) == 0


def test_a_huge_report_is_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(summary.ENV, str(tmp_path / "s"))
    monkeypatch.setattr(summary, "MAX_BYTES", 100)
    summary.write("README.md", _built("```sh\ntrue\n```\n" * 5, *[OK] * 5))
    assert "too long for this page" in (tmp_path / "s").read_text()


def test_a_job_that_checks_nothing_gets_a_warning() -> None:
    [line] = _github_annotations("README.md", _built("```python\nx\n```\n"))
    assert line.startswith("::warning file=README.md,title=unrot::Nothing was checked: ")


def test_a_readme_that_installs_the_last_release_says_so() -> None:
    md = "```sh\npip install my-tool\nmy-tool --new\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script and "installs my-tool from PyPI" in (
        _released({"my-tool"}, step.script, Published()) or "")
    assert _released({"other"}, step.script, Published()) is None
    more = "pip install \\\n  my-tool\npip install -r requirements.txt"  # that file is another matter
    assert _released({"my-tool"}, more, Published()) and not _released(
        {"my-tool"}, f"{more}\npip install my-tool==1.0", Published())
    # The copy took the place of the release.
    assert _released({"my-tool"}, "pip install my-tool\npip install -e '.[dev]'\npytest", Published()) is None
    # There is no release that was tested.
    ask = "pip install My_Tool[cli]"
    said = _released({"my-tool"}, ask, Published(), not_there=ask)
    assert said and "PyPI has no my-tool that fits" in said and "last release" not in said
    assert "last release" in (_released({"my-tool"}, ask, Published(), not_there="pip install x") or "")


@pytest.mark.parametrize(("script", "where"), [
    ("uv tool install demo", "demo from PyPI"), ("uvx demo@latest run", "demo from PyPI"),
    ("pipx install 'demo[cli]'", "demo from PyPI"), ("npm install -g @me/demo", "@me/demo from npm"),
    ("pnpm add @me/demo@latest", "@me/demo from npm"),
    ("cargo install demo_rs --locked", "demo-rs from crates.io"),
    ("go install github.com/me/demo/cmd/dm@latest", "github.com/me/demo from its repo"),
    ("uv tool install demo==1.0", ""), ("uv tool install git+https://github.com/me/demo", ""),
    ("uv tool install .", ""), ("pipx install other", ""), ("npm install -g @me/demo@next", ""),
    ("npm install -g @me/demo-cli", ""), ("npm install demo", ""), ("cargo install --path .", ""),
    ("cargo install demo-rs --version 1.0", ""),
    ("cargo install --git https://github.com/me/demo demo-rs", ""),
    ("go install github.com/me/demo@v1.2.0", ""), ("go install github.com/me/demo-x@latest", ""),
    ("go install ./cmd/dm", ""),
    # What fails may be the copy.
    ("npm install -g @me/demo\nnpm install\nnpm run build", ""), ("pipx install demo\npip install -e .", ""),
    ("cargo install demo-rs\ncargo run -- x", "")])
def test_which_release_was_tested(script: str, where: str) -> None:
    ours = Published(node={"@me/demo": ["dm"]}, go={"github.com/me/demo": "."}, rust={"demo-rs": ["dm"]})
    said = _released({"demo"}, script, ours, failed=False) or ""
    assert f"installs {where}, so what uses it ran with its last release" in said if where else not said


def test_a_folder_whose_readme_clones_the_repo_says_so(tmp_path) -> None:
    md = "```sh\ngit clone https://github.com/me/demo\n```\n"
    steps = prepare_all(parse(md), md)
    checkout = Checkout(path=tmp_path, name="pkg", slug=None, sha=None, inside="me/demo")
    assert "not your copy" in (_clones_the_original(checkout, steps) or "")
    assert _clones_the_original(Checkout(path=tmp_path, name="pkg", slug=None, sha=None), steps) is None


def test_what_the_page_says_beyond_the_lines_that_it_shows() -> None:
    long = "tee: /x/_demo: No such file or directory\n" + "  line\n" * 30
    text = summary.markdown("README.md", _built("```sh\nls\n```\n", BlockResult(1, long, 1, 0.1)))
    assert "Its last error is further up&#58; tee&#58; /x/&#95;demo&#58; No such file or directory" in text
    r = _built("```sh\ndocker ps\n```\n")
    r.not_on_path = "demo"
    says = "The README builds demo and never says how to put it on the PATH."
    assert says in summary.markdown("README.md", r)


def test_a_page_without_trouble_has_what_each_step_printed() -> None:
    r = _built("```sh\ndemo get\n```\n", BlockResult(0, "Saved ``` <b>864</b> rows\n", None, 0.1))
    page = summary.markdown("README.md", r)
    assert "What the passing steps printed last:" in page
    assert "<pre><code class=\"language-text\">line 2: Saved ``` &lt;b&gt;864&lt;/b&gt; rows" in _html(page)


def test_the_package_that_pip_does_not_find_is_the_one_it_names() -> None:
    assert _not_found("ERROR: No matching distribution found for or\n") == "or"
    assert _not_found("ERROR: something else") == ""
