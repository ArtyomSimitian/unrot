# How unrot was tested, and how often it is wrong

In the last test, unrot ran the READMEs of 200 Python projects that it had never seen.

**It called 15 of them broken. 11 are, 1 isn't, and 3 can be argued either way.** It let 92 through. In 3 of
those, a command in the README doesn't work, and in 12 more a Python example doesn't: unrot doesn't run
Python examples. For 91 it gave no answer (`couldn't-verify`), and 2 are projects for macOS and Windows only.

**It misses more than it finds.** 55 of the READMEs have a real problem. unrot called 11 of them broken, named the problem in a note in 8 more,
and didn't report it in 36.

AI agents (Claude) judged the answers. No person checked them. 15 is also a small number: from this test
alone, the share of its failures that are wrong could be anything from almost none to a third. So look at a failure
yourself before you trust it.

## The last test in detail

December 2026, commit [`d6648ad`](https://github.com/ArtyomSimitian/unrot/commit/d6648ad1e9624092caf0518595268c3e9e128a6b),
without `--strict`.

| unrot said | READMEs | Right | Wrong | Debatable | A note names the problem |
|---|---|---|---|---|---|
| `broken` | 5 | 4 | 1 | 0 | |
| `probably broken` | 10 | 7 | 0 | 3 | |
| `pass` | 52 | 33 | 9 | 5 | 5 |
| `works as far as unrot can check` | 40 | 27 | 6 | 4 | 3 |

- **The wrong blame:** a `pip` line that the README gives only for macOS, and unrot ran it on Linux.
- **The 3 wrong passes that aren't about Python examples:** a program that installs but can't start, and two READMEs that
  name commands which don't exist, one in a sentence and one in a table.
- **A pass is often only about the install.** For 62 of the 92 that got through, installing was all that unrot could try.
- **Of the 91 without an answer**, 21 have a real problem that unrot didn't report, 39 are READMEs that unrot could have answered,
  30 failed only because of the test's own setup, and for 1 nobody could tell.

**How the projects were picked:** at random from PyPI, before any run. They have a GitHub address, 8 or more releases, one
of them in 2025 or 2026, and at least two shell blocks in the README. No earlier test had used them.

**How they were judged:** each agent got the README, the code and what unrot printed, and decided what a new user on Linux
would meet. Two agents judged each failure without seeing each other's answer, and one judged every other result.
Then new agents looked again at 48 of the 92 that got through. Of 24 random ones that had been judged right, none turned out wrong and 1 debatable.
Of the 15 wrong ones, they confirmed 13, called 1 debatable and 1 right. Of the 9 debatable ones, they called 2 wrong and 3 right. The table
keeps the first answers.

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
| 8, the last test | 200 | 15 | 1 |

"Wrongly" counts only what the judges agreed on, without the debatable ones. unrot also blames fewer READMEs than it did, partly because it now
says `couldn't-verify` or leaves a note where it used to say `broken`. So the last row doesn't prove that it got better at telling a README's mistakes from its own.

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

The last test was only for measuring. Nothing in unrot was changed because of it yet.

## What unrot still can't do

- **Run Python examples.** It only reads them, and misses many mistakes in them. Running them was tried on 207 READMEs, and it would
  have blamed 127 of them wrongly.
- **Check commands in sentences and tables**, except some installs.
- **Tell every time that a program refused the README's own command.** After Python examples, this is the largest group among the problems that it missed in the last test.
- **Check steps that need Docker, a GPU, a screen or an account.**
- **Run on Windows.** It was tried on one Mac, and never on Windows.

If unrot is wrong about your README, please [open an issue](https://github.com/ArtyomSimitian/unrot/issues).
