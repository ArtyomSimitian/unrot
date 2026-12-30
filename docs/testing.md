# How unrot was tested, and how often it is wrong

In the last test, unrot ran the READMEs of 300 Python projects that it had never seen.

**It called 33 of them broken. 26 are, 1 isn't, and 3 can be argued either way.** The other 3 failed only because of the
test's own setup. It let 123 through, and in 7 of those a command in the README doesn't work. For 144 it gave no answer (`couldn't-verify`).

**It still misses more than it finds.** 59 of the READMEs have a command for users that doesn't work and that no note names. unrot called 26 of them
broken and didn't report 33. In the test before, with 200 other projects, it was 11 of 34.

AI agents (Claude) judged the answers. No person checked them. 33 is also a small number: from this test
alone, the share of its failures that are wrong could be anything from almost none to about 1 in 6. So look at a failure
yourself before you trust it.

## The last test in detail

December 2026, commit [`a5e2a6e`](https://github.com/ArtyomSimitian/unrot/commit/a5e2a6e),
without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | Only the test's setup | A note names the problem | Only a Python example is wrong |
|---|---|---|---|---|---|---|---|
| `broken` | 13 | 10 | 0 | 2 | 1 | | |
| `probably broken` | 20 | 16 | 1 | 1 | 2 | | |
| `pass` | 76 | 58 | 1 | 0 | 0 | 15 | 2 |
| `works as far as unrot can check` | 47 | 32 | 6 | 3 | 0 | 5 | 1 |

- **The wrong blame:** a program for desktops with sound, whose README says so. The test's container has no sound library.
- **The 7 wrong passes:** two READMEs name a program or a package that isn't the one they install, one lists option values that the program
  refuses, and one leaves out a step. In two, the command ends without an error but its output shows that it did nothing. One script needs a user that nobody creates.
- **Of the 144 without an answer**, 26 have a command that doesn't work and that unrot didn't report, 7 have a problem that a note names, and
  in 2 only a Python example is wrong. 56 are READMEs that unrot could have answered, 52 failed only because of the test's own
  setup, and for 1 nobody could tell.
- **Python examples** are counted apart, because they aren't commands that a reader has to run. unrot leaves a note when it sees that one
  can't work, and never blames a README for it.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. Two agents judged each failure without seeing each other's answer, and one judged every other result.
Then new agents looked again at 37 of the 123 that got through. Of 24 random ones that had been judged right, all were right again.
Of the 7 wrong ones, they confirmed 6 and called 1 debatable, and of the 3 debatable ones they called 1 wrong and 1 right. They also looked at 40 of the 144
without an answer: they confirmed 23 of the 26 unreported problems, and found no new one in 14 random others. The table keeps the first answers.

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
| 9, the last test | 300 | 30 | 1 |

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
- **unrot's own tests:** about 7,800, on Python 3.11 to 3.14, for every change.

## What was fixed because of it

- A README isn't blamed any more for a tool that it uses without explaining it, except with `--strict`. unrot installs the tool and leaves a note.
- An error that doesn't show whose mistake it is gives `couldn't-verify`. `broken` is only for kinds of errors that turned out to be
  the README's fault more often, and the others give `probably broken`.
- Steps for contributors, for another system, or with something only the reader has, such as a key, rarely decide the answer now. The one wrong failure of the last test shows that it still happens.
- unrot finds more real problems: programs that crash as soon as they start, other ways to install that can't work, dead
  links, and Python examples that don't fit the package. The last ones only get a note.
- After the test with 200 projects, unrot learned to ask the installed program itself whether it knows a command that couldn't be run, to ask PyPI and npm
  whether the packages exist in install lines that weren't run, and to work inside the environment that `uv` makes.

The last test measured unrot after all of these. Since then its one wrong failure and one of those from the setup give `couldn't-verify`,
and three programs that crash whenever they start, which it had only excused, are called broken. No new test has measured that.

## What unrot still can't do

- **Run Python examples.** It only reads them, and misses many mistakes in them. Running them was tried on 207 READMEs, and it would
  have blamed 127 of them wrongly.
- **Check commands in sentences and tables**, except some installs.
- **Tell every time that a program refused the README's own command.** It asks the program only when that uses one of Python's usual command line libraries.
- **See what an earlier excuse hides.** When a step can't be checked, a later error may come from that, so unrot doesn't blame it. In the last test this hid
  several programs that crash as soon as they start, whatever the reader does before.
- **Check steps that need Docker, a GPU, a screen or an account.**
- **Run on Windows.** It was tried on one Mac, and never on Windows.

If unrot is wrong about your README, please [open an issue](https://github.com/ArtyomSimitian/unrot/issues).
