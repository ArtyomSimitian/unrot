# How unrot was tested, and how often it is wrong

In the last full test, unrot ran the READMEs of 300 Python projects that it had never seen.

**It called 28 of them broken. 19 are, 4 aren't, and 2 can be argued either way.** The other 3 failed only because of the
test's own setup. It let 119 through, and in 11 of those a command in the README doesn't work. For 152 it gave no answer (`couldn't-verify`).

**It finds about half of what is broken, in this test only a third.** 55 of the READMEs have a command for users that doesn't work and that no
note names. unrot called 19 of them broken and didn't report 36. In the four tests before, each with 300 other projects, it found 34 of 60, 32 of 60,
28 of 52 and 26 of 59. Together that is 139 of 286. What unrot learned between these tests helped with the projects that it was learned from, and can't be
seen in the numbers of the next ones.

AI agents (Claude) judged the answers. No person checked them. 28 is also a small number: from this test
alone, the share of its failures that are wrong could be anything from about 1 in 25 to 1 in 3. So look at a failure
yourself before you trust it.

## The last full test in detail

January 1, 2027, the code after version 0.1.2 that comes with the next release, without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | Only the test's setup | A note names the problem | Only a Python example is wrong |
|---|---|---|---|---|---|---|---|
| `broken` | 8 | 6 | 1 | 1 | 0 | | |
| `probably broken` | 20 | 13 | 3 | 1 | 3 | | |
| `pass` | 76 | 57 | 3 | 2 | 0 | 8 | 6 |
| `works as far as unrot can check` | 43 | 30 | 8 | 3 | 0 | 2 | 0 |

- **The 4 wrong ones:** two ran on a system that the README doesn't mean, as it names Python 3.14 or Debian 12 in a sentence. One had a blank for
  the reader inside an address. And one typed the lines of a program's own shell into the normal one; that README has another mistake, which unrot didn't name.
- **The 11 wrong passes:** four are commands or programs that only a sentence or a table names. Four times unrot had set the line aside, because it has a blank, a key or a file of the reader's own.
  Two are in another way to install that unrot left out. In one it saw the error and didn't know whose mistake it is.
- **Of the 152 without an answer**, 25 have a command that doesn't work and that unrot didn't report, and 2 have a problem that a note names.
  68 are READMEs that unrot could have answered, 56 failed only because of the test's own setup, and for 1 nobody could tell.
- **The last of the 300** had nothing that unrot could run.
- **Python examples** are counted apart, because they aren't commands that a reader has to run. unrot leaves a note when it sees that one
  can't work, and never blames a README for it.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. Two agents judged each failure without seeing each other's answer, and they agreed on 27 of the 28. One judged every other result.
Then new agents looked again at 25 of the 119 that got through. They confirmed 9 of the 11 wrong ones, and called none of 14 random others wrong.
They also looked at 39 of the 152 without an answer: they confirmed 22 of the 25 unreported problems, and found no new one in 14 random others.
The table keeps the first answers. To see whether the judges had become stricter, one also got 26 projects of the test before, and found nothing new in them.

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
| 13 | 300 | 41 | 5 |
| 14, the last full test | 300 | 25 | 4 |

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
- **unrot's own tests:** about 9,500, on Python 3.11 to 3.14, for every change.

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

- After round 13, its 5 wrong failures were repaired, and unrot learned about ten more kinds of errors that are wrong for everyone, such as a program that stops and asks for a package
  that the README never names. Only one of them came up in the next 300 projects, and was right.

The last test measured unrot after all of these. Since then, its 4 wrong failures were repaired, and some of what it missed is found now. What that brings in new projects hasn't been measured yet.

## What unrot still can't do

- **Run Python examples.** It only reads them, and misses many mistakes in them. Running them was tried on 207 READMEs, and it would
  have blamed 127 of them wrongly.
- **Run commands in sentences and tables**, except some installs. It only leaves a note if the project's own program has no such command.
- **Tell every time that a program refused the README's own command.** It asks the program only when that uses one of Python's usual command line libraries.
- **See what an earlier excuse hides.** When a step can't be checked, a later error may come from that, so unrot doesn't blame it. In the last full test this hid
  about 10 real problems.
- **Check steps that need Docker, a GPU, a screen or an account.**
- **Run on Windows.** It was tried on one Mac, and never on Windows.

If unrot is wrong about your README, please [open an issue](https://github.com/ArtyomSimitian/unrot/issues).
