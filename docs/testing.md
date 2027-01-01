# How unrot was tested, and how often it is wrong

In the last full test, unrot ran the READMEs of 300 Python projects that it had never seen.

**It called 43 of them broken. 32 are, 4 aren't, and 4 can be argued either way.** The other 3 failed only because of the
test's own setup. It let 110 through, and in 6 of those a command in the README doesn't work. For 144 it gave no answer (`couldn't-verify`).

**It finds about half.** 60 of the READMEs have a command for users that doesn't work and that no note names. unrot called 32 of them
broken and didn't report 28. That is no better than in the test before: with 300 other projects, it was 28 of 52. Before that it was 26 of 59, and 11 of 34.

**A second test on the same day** ran 300 other projects, and only the failures were judged: 23 called broken, of which 17 are, 4 aren't, 1 can be argued
either way, and 1 failed only because of the setup. Both tests together: 66 called broken, 49 rightly and 8 wrongly.

AI agents (Claude) judged the answers. No person checked them. 66 is also a small number: from these two tests
alone, the share of its failures that are wrong could be anything from about 1 in 18 to 1 in 4. So look at a failure
yourself before you trust it.

## The last full test in detail

December 31, 2026, version 0.1.1 before its last two small changes, without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | Only the test's setup | A note names the problem | Only a Python example is wrong |
|---|---|---|---|---|---|---|---|
| `broken` | 17 | 16 | 0 | 1 | 0 | | |
| `probably broken` | 26 | 16 | 4 | 3 | 3 | | |
| `pass` | 67 | 53 | 0 | 3 | 0 | 7 | 4 |
| `works as far as unrot can check` | 43 | 27 | 6 | 3 | 2 | 4 | 1 |

- **The 4 wrong ones:** a program for macOS only, whose README says so in a sentence. An install that needs system libraries, which the README
  tells the reader to get first, behind a link. And twice a command of the project itself that ran without the project being installed: one README gives
  that install in a sentence above the command, the other never gives it.
- **The 6 wrong passes:** unrot had set the failing line aside, because it needs a file, a key, Docker, a GPU or a value of the reader's own. Then it didn't
  see that the line can't work anyway: a script that isn't there, an option that the program doesn't have, a program that crashes as soon as it starts.
- **Of the 144 without an answer**, 22 have a command that doesn't work and that unrot didn't report, and 3 have a problem that a note names.
  61 are READMEs that unrot could have answered, 54 failed only because of the test's own setup, and for 4 nobody could tell.
- **The other 3 of the 300** are for macOS or Windows only, so there was nothing to run.
- **Python examples** are counted apart, because they aren't commands that a reader has to run. unrot leaves a note when it sees that one
  can't work, and never blames a README for it.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. Two agents judged each failure without seeing each other's answer, and one judged every other result.
Then new agents looked again at 32 of the 110 that got through. They confirmed all 6 wrong ones. Of 20 random ones that had been judged right, 18 were
right again, 1 was called wrong and 1 debatable. They also looked at 38 of the 144 without an answer: they confirmed 18 of the 22 unreported
problems, and found no new one in 16 random others. The table keeps the first answers.

**What the setup got in the way of:** the projects were the source archives from PyPI, which can lack files that the
repository has. The network blocked some sites. A step had 3 minutes, a README 8.

**The second test** ran in the same way, with version 0.1.1 as released. Its 4 wrong failures: a program for Macs only, packages from another
apt repository that the README names, a branch name that stands for the reader's own, and a line that belongs in a requirements file.
All 43 failures of the first test came back with the newer code, so its lower number of failures comes from the projects.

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
| 11, the last full test | 300 | 40 | 4 |
| 12, only the failures judged | 300 | 22 | 4 |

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
- **unrot's own tests:** about 8,900, on Python 3.11 to 3.14, for every change.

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

The last two tests measured unrot after all of these. Nothing has been changed because of them yet, so their 8 wrong failures are still there.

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
