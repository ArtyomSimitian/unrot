# How unrot was tested, and how often it is wrong

In the last full test, unrot ran the READMEs of 300 Python projects that it had never seen.

**It called 43 of them broken. 34 are, 5 aren't, and 2 can be argued either way.** The other 2 failed only because of the
test's own setup. It let 117 through, and in 6 of those a command in the README doesn't work. For 139 it gave no answer (`couldn't-verify`).

**It finds a bit more than half.** 60 of the READMEs have a command for users that doesn't work and that no note names. unrot called 34 of them
broken and didn't report 26. In the tests before, each with 300 other projects, it was 32 of 60, 28 of 52 and 26 of 59. So it may be getting
better, but the numbers are too small to prove it.

AI agents (Claude) judged the answers. No person checked them. 43 is also a small number: from this test
alone, the share of its failures that are wrong could be anything from about 1 in 25 to 1 in 4. So look at a failure
yourself before you trust it.

## The last full test in detail

December 31, 2026, the code after version 0.1.2 that comes with the next release, without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | Only the test's setup | A note names the problem | Only a Python example is wrong |
|---|---|---|---|---|---|---|---|
| `broken` | 18 | 17 | 0 | 1 | 0 | | |
| `probably broken` | 25 | 17 | 5 | 1 | 2 | | |
| `pass` | 68 | 51 | 1 | 2 | 0 | 10 | 4 |
| `works as far as unrot can check` | 49 | 36 | 5 | 1 | 0 | 5 | 2 |

- **The 5 wrong ones:** two needed something that the README names in a sentence and that unrot didn't get, a system library and a newer Python.
  One was a line for a requirements file, not a command. One was only a warning of pip's, and the install worked. And one ran in the
  project's folder, where the source code got in the way of the installed package.
- **The 6 wrong passes:** five times unrot had set the failing line aside, because it needs a key, a file or a value of the reader's own, and didn't
  see that the line can't work anyway. Once it took a command for a comment.
- **Of the 139 without an answer**, 20 have a command that doesn't work and that unrot didn't report, 4 have a problem that a note names, and in 2 only a Python
  example is wrong. 65 are READMEs that unrot could have answered, 45 failed only because of the test's own setup, and for 3 nobody could tell.
- **The last of the 300** had nothing that unrot could run.
- **Python examples** are counted apart, because they aren't commands that a reader has to run. unrot leaves a note when it sees that one
  can't work, and never blames a README for it.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. Two agents judged each failure without seeing each other's answer, and they agreed on all 43. One judged every other result.
Then new agents looked again at 21 of the 117 that got through. They confirmed all 6 wrong ones, and of 15 random others they called 1 debatable and none wrong.
They also looked at 35 of the 139 without an answer: they confirmed 13 of the 20 unreported problems, and found no new one in 15 random others.
The table keeps the first answers.

**What the setup got in the way of:** the projects were the source archives from PyPI, which can lack files that the
repository has. The network blocked some sites. A step had 3 minutes, a README 8.

## Earlier rounds

All of these were random projects from PyPI too, and new ones every time. What a round found was fixed after it, so each row is
an older unrot. From the second row on, failures that came only from the test's setup are left out.

| Round | READMEs | `broken` or `probably broken` | Wrongly |
|---|---|---|---|
| 1 | 500 | 94 | 22 |
| 2 | 1,000 | 138 | 21 |
| 3 | 400 | 44 | 4 |
| 4 | 600 | 88 | 12 |
| 5 | 400 | 59 | 11 |
| 6 | 400 | 52 | 6 |
| 7 | 400 | 39 | 7 |
| 8 | 200 | 15 | 1 |
| 9 | 300 | 30 | 1 |
| 10 | 300 | 36 | 4 |
| 11 | 300 | 40 | 4 |
| 12, only the failures judged | 300 | 22 | 4 |
| 13, the last full test | 300 | 41 | 5 |

"Wrongly" counts only what the judges agreed on, without the debatable ones. unrot also blames fewer READMEs than it did, partly because it now
says `couldn't-verify` or leaves a note where it used to say `broken`. So the last rows don't prove how much better it got at telling a README's mistakes from its own.

## Other tests

- **As a project's owner, with `--strict`:** 171 well-kept Python projects. 82 failed: 13 for a real problem, 35 for something true that
  most owners would shrug at (mostly a tool such as uv that the README doesn't explain), 19 wrongly. About the other 15 the judges differed, or they
  came from the test's setup, or weren't judged (1). That is why the GitHub Action isn't strict unless you ask for it.
- **READMEs broken on purpose:** one ordinary change in each of 24 projects, such as a renamed command or function. unrot noticed 1, and
  1 more when the README's `pip install` got the changed code instead of the last release. Of the 22 others, 7 were in shell commands, and
  the rest mostly in Python examples or in the text.
- **Other languages:** 100 popular JavaScript, Go and Rust projects. unrot gave no answer for 83. Of the other 17, it was wrong about 2.
- **Attacks:** AI agents wrote hostile projects to get out of the container or at an API key. They found no way when unrot is used as its README
  says. Through the GitHub Action they got out if the workflow set certain variables, such as `PYTHONPATH`. That was fixed. A README that is written to fool unrot can still fake a pass.
- **unrot's own tests:** about 9,400, on Python 3.11 to 3.14, for every change.

## What was fixed because of it

- A README isn't blamed any more for a tool that it uses without explaining it, except with `--strict`. unrot installs the tool and leaves a note.
- An error that doesn't show whose mistake it is gives `couldn't-verify`. `broken` is only for kinds of errors that turned out to be
  the README's fault more often, and the others give `probably broken`.
- Steps for contributors, for another system, or with something only the reader has, such as a key, rarely decide the answer now. The wrong failures of the last tests show that it still happens.
- unrot finds more real problems: programs that crash as soon as they start, other ways to install that can't work, dead
  links, and Python examples that don't fit the package. The last ones only get a note.
- After the test with 200 projects, unrot learned to ask the installed program itself whether it knows a command that couldn't be run, to ask PyPI and npm
  whether the packages exist in install lines that weren't run, and to work inside the environment that `uv` makes.
- After the first test with 300 projects, unrot learned to start the programs that a README only shows in the settings of an AI app (MCP servers), as that app
  would. On projects of older tests that found about 20 more that can't start for anyone.
- After the second test with 300 projects, its 4 wrong failures and a crash of unrot itself were repaired, and so were about 45 smaller mistakes that two audits had found.

- After rounds 11 and 12, and an audit of the released version, unrot learned to find more programs that can't start, to stop excusing an option that the program
  refuses, to install what the README asks for in a sentence more often, and to name a path that is elsewhere in the project.

The last test measured unrot after all of these. Its 5 wrong failures have been repaired since then. No new test has measured that yet.

## What unrot still can't do

- **Run Python examples.** It only reads them, and misses many mistakes in them. Running them was tried on 207 READMEs, and it would
  have blamed 127 of them wrongly.
- **Run commands in sentences and tables**, except some installs. It only leaves a note if the project's own program has no such command.
- **Tell every time that a program refused the README's own command.** It asks the program only when that uses one of Python's usual command line libraries.
- **See what an earlier excuse hides.** When a step can't be checked, a later error may come from that, so unrot doesn't blame it. In the last full test this hid
  about 8 real problems.
- **Check steps that need Docker, a GPU, a screen or an account.**
- **Run on Windows.** It was tried on one Mac, and never on Windows.

If unrot is wrong about your README, please [open an issue](https://github.com/ArtyomSimitian/unrot/issues).
