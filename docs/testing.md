# How unrot was tested, and how often it is wrong

In the last full test, unrot ran the READMEs of 300 Python projects that it had never seen.

**It called 34 of them broken. 23 are, 7 aren't, and 4 can be argued either way.** It let 115 through, and in 10 of those a command in the
README doesn't work. For 143 it gave no answer (`couldn't-verify`).

**It finds about half of what is broken, in this test fewer.** 61 of the READMEs have a command for users that doesn't work and that no
note names. unrot called 23 of them broken and didn't report 38. In the five tests before, each with 300 other projects, it found 19 of 55, 34 of 60, 32 of 60,
28 of 52 and 26 of 59. Together that is 162 of 347. What unrot learned between these tests helped with the projects that it was learned from, and can't be
seen in the numbers of the next ones. The real share is probably lower, because the judges overlook problems, too (see the AI check [below](#other-tests)).

AI agents (Claude) judged the answers. No person checked them. 34 is also a small number: from this test
alone, the share of its failures that are wrong could be anything from about 1 in 11 to more than 1 in 3. So look at a failure
yourself before you trust it.

## The last full test in detail

January 2, 2027, the code after version 0.1.2 that comes with the next release, without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | A note names the problem | Only a Python example is wrong |
|---|---|---|---|---|---|---|
| `broken` | 19 | 15 | 1 | 3 | | |
| `probably broken` | 15 | 8 | 6 | 1 | | |
| `pass` | 72 | 57 | 3 | 2 | 7 | 3 |
| `works as far as unrot can check` | 43 | 29 | 7 | 5 | 1 | 1 |

- **The 7 wrong ones:** two projects say that they don't support Linux, or that nobody tested it there. One README says in a comment that the command doesn't work at the moment. One is for an app that the reader
  already has, with what the build lacked. One has the reader set a variable, which unrot didn't have. And two steps are only for people who work on the project.
- **The 10 wrong passes:** four times unrot had set the line aside, because it has a blank, a key or a file of the reader's own. Three times the released package is at fault: it lacks code or doesn't name what it needs.
  Two are in another way to install that unrot left out, and one is a command that only a sentence names.
- **Of the 143 without an answer**, 28 have a command that doesn't work and that unrot didn't report, and 2 have a problem that a note names.
  80 are READMEs that unrot could have answered, 28 failed only because of the test's own setup, for 3 nobody could tell, and in 2 only a Python example is wrong.
  The 28 are too few: a later check of 40 of these READMEs found problems in 12 that the judges had let through.
- **The last 8 of the 300** had nothing that unrot could run.
- **Python examples** are counted apart, because they aren't commands that a reader has to run. unrot leaves a note when it sees that one
  can't work, and never blames a README for it.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. They could try a command in a container of their own. Two agents judged each failure without seeing each other's answer, and they agreed on 32 of the 34. One judged every other result.
This time no new agents looked at those again.

**What the setup got in the way of:** the network blocked some sites. A step had 7 minutes, a README 15. For the first time unrot got the projects from GitHub, and not as
source archives from PyPI, which can lack files. So these numbers aren't quite comparable with those of the earlier tests.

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
| 14 | 300 | 25 | 4 |
| 15, the last full test | 300 | 34 | 7 |

"Wrongly" counts only what the judges agreed on, without the debatable ones. unrot also blames fewer READMEs than it did, partly because it now
says `couldn't-verify` or leaves a note where it used to say `broken`. So the last rows don't prove how much better it got at telling a README's mistakes from its own.

## Other tests

- **As a project's owner, with `--strict`:** 171 well-kept Python projects. 82 failed: 13 for a real problem, 35 for something true that
  most owners would shrug at (mostly a tool such as uv that the README doesn't explain), 19 wrongly. About the other 15 the judges differed, or they
  came from the test's setup, or weren't judged (1). That is why the GitHub Action isn't strict unless you ask for it.
- **READMEs broken on purpose:** one ordinary change in each of 24 projects, such as a renamed command or function. unrot noticed 1, and
  1 more when the README's `pip install` got the changed code instead of the last release. Of the 22 others, 7 were in shell commands, and
  the rest mostly in Python examples or in the text.
- **The AI check, `--ai`:** 104 READMEs that unrot gave no answer for, from the last two full tests (January 1 and 2, 2027). The 40 of the second test were picked at random.
  Claude named a problem in 49: 38 are right, 8 are true but small or only for some readers, 3 can be argued either way, and none was wrong. It found none in 54, and
  overlooked one in 4 of those. About 7 others the judges weren't sure. For 1 README it reached the spending limit. unrot's own check of the proof kept 44 of the 49. The average cost was 9 cents a README.
  Other AI agents checked every answer, mostly by running the commands. No person did. Small and debatable ones aside, 10 of the 16 problems from the second test were new: the judges had read those READMEs and let them through.
- **Other languages:** 100 popular JavaScript, Go and Rust projects (December 27, 2026). unrot gave no answer for 83. Of the other 17, it was wrong about 2.
  On January 2, 2027, it ran 150 others that nobody had looked at before, of which 147 finished. unrot answered 46 of them (31%): 18 of 50 for
  JavaScript, 14 of 50 for Go and 14 of 47 for Rust. 36 answers were right, 2 wrong (both let a README pass), 5 debatable, and 3 came only from the
  test's network, which blocks some sites. It called 8 READMEs broken: 5 are, and the other 3 are those of the network. Of 36 random READMEs without an
  answer, 24 could have had one, and 1 is broken. Some causes were repaired after the test, which these numbers don't show.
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

- After round 14, its 4 wrong failures were repaired. To give fewer READMEs no answer, unrot learned to understand more ways to write a command, to run a step again once the
  setup is done, and to set the project's own tests aside. With that, and with the projects taken from GitHub, 143 of the next 300 had no answer, and 152 before.

The last test measured unrot after all of these. Since then, its 7 wrong failures were repaired, and unrot reports a README that runs a file which the project doesn't have. What that brings in new projects hasn't been measured yet.

## What unrot still can't do

- **Run Python examples.** It only reads them, and misses many mistakes in them. Running them was tried on 207 READMEs, and it would
  have blamed 127 of them wrongly.
- **Run commands in sentences and tables**, except some installs. It only leaves a note if the project's own program has no such command.
- **Tell every time that a program refused the README's own command.** It asks the program only when that uses one of Python's usual command line libraries.
- **See what an earlier excuse hides.** When a step can't be checked, a later error may come from that, so unrot doesn't blame it. In the last full test this hid
  14 real problems.
- **Check steps that need Docker, a GPU, a screen or an account.**
- **Run on Windows.** It was tried on one Mac, and never on Windows.

If unrot is wrong about your README, please [open an issue](https://github.com/ArtyomSimitian/unrot/issues).
