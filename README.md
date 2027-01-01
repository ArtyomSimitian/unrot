# unrot

Run a README the way a brand-new user would, and find the steps that are broken.

unrot reads the commands in your README, runs them in order in a fresh Docker
container, and tells you which line fails. You don't have to add anything to your
README or write any config. It is early: expect rough edges, and check a failure
by hand before you trust it. [How it was tested, and how often it is wrong](https://github.com/ArtyomSimitian/unrot/blob/main/docs/testing.md)

![Demo: a README says to run todo ls, but the command is now called todo list. unrot runs the README and reports that line 10 fails.](https://raw.githubusercontent.com/ArtyomSimitian/unrot/main/docs/demo.svg)

## Try it

You need Linux, Python 3.11 or newer, git, and for `unrot run` also
[Docker](https://docs.docker.com/get-docker/). Ubuntu and Debian need the package
`python3-venv` too, for the first line below. (It was tried on one Mac with
Docker Desktop, and never on Windows.)

```sh
python3 -m venv ~/.unrot
source ~/.unrot/bin/activate
pip install unrot
unrot plan ArtyomSimitian/unrot
```

In a new terminal, run the `source` line again: until then, the shell says
`command not found: unrot`. If you have [uv](https://docs.astral.sh/uv/),
`uv tool install unrot` gives you `unrot` in every terminal instead of the first three lines.

`plan` shows what would run, what wouldn't, and why. It runs nothing. `run` is
the real thing. In your project's folder:

<!-- unrot: skip "needs Docker" -->
```sh
unrot run --strict .
```

`--strict` is for your own README: most steps that go wrong count as failures then. unrot
prints a line for each code block, then what the failing one said:

```text
BLOCK         LANG  STATUS       DETAIL
README.md:6   bash  pass         1.9s
README.md:12  bash  fail         exit 1 at line 12
README.md:18  bash  not reached  an earlier block failed

1 pass, 1 fail, 1 not reached
README: probably broken, please check
An error like this can be the README's mistake or unrot's: read the output to tell.

Output from README.md:12 (last 20 lines):
  | cp: cannot stat '.env.example': No such file or directory

If the README is right, put <!-- unrot: skip "why" --> on a line of its own above line 11, where the code block starts. The steps after it then run without it.
```

- **The first run takes a few minutes longer**, as it gets the image that READMEs
  run in: Ubuntu 24.04 with git, Python, Node, Go and Rust, about 2.8 GB on disk.
- **For one package of a bigger repo**, give its folder: `unrot run --strict packages/app`. The
  steps start there, with the rest of the repo around it, so `../core` works.
- **For somebody else's README**, give `owner/repo` or a GitHub link, and leave out
  `--strict`. A step then only fails if its error shows that the README is wrong,
  such as a package that doesn't exist. Often the answer is `couldn't-verify`.
- **To see that a step did what you expect**, and not only that it passed: when nothing went wrong, the
  report ends with the last line that the steps printed, but not for installers. `--show-output` prints the last 20 lines of each.
- **To update unrot**, add `--upgrade` to the `pip install` line, or run `uv tool upgrade unrot`.

## Reading the report

| A block's status | What it means |
|---|---|
| `pass` | Its commands worked. If the README shows their output, that appeared too (versions, dates, paths and extra lines may differ; [some isn't compared](#what-it-cant-check)). Or a command failed with just the error that the README shows for it. |
| `fail` | It went wrong, or a line that didn't run can't work for anyone, such as an option that your program doesn't have. unrot stops at a step that goes wrong, as a new user would, so fix it and run again to see what comes next. |
| `couldn't-verify` | It needs something the container doesn't have, such as an API key, or its error doesn't show whose mistake it is. The next blocks still run, unless it took all the time or ended the shell. |
| `skipped` | Not a shell command, only for another system, a second way to do the same, an uninstall that would get in the way, or left out by [a comment](#when-unrot-guesses-wrong). |
| `not reached` | An earlier block failed, or ended the run. |

| The README is | What it means | Exit code |
|---|---|---|
| `pass` | Every step for users works. A step for contributors that couldn't be checked is in a note. | 0 |
| `works as far as unrot can check` | The same, but for a list of steps that only you can check, such as one with an API key. | 0 |
| `couldn't-verify` | Nothing failed for certain, but some steps went wrong or couldn't be checked, or what ran works, but another install command in the README or the program itself can't. | 0 |
| `probably broken, please check` | A step failed, with an error that could also be unrot's own mistake. | 1 |
| `broken` | A step failed with an error that is usually the README's mistake, such as a package that doesn't exist. | 1 |

Exit code 2 means that unrot couldn't do its job, for example because Docker isn't running.

unrot presses Enter when a program such as an installer asks something, and keeps a
web server running for the steps after it. If the README uses a tool such as uv or Poetry without
saying how to get it or that it is needed, unrot installs the tool, goes on and leaves a note
(with `--strict`, that is a failure). The same goes for a `!` in double quotes, which only a script can run (`echo "#!/bin/bash"`
says "event not found" at a terminal), for a tool that is only there in a new terminal, if the README
doesn't say to open one, for a virtual environment that uv needs and the README doesn't mention, and for a step that begins in another folder than where the last one ended, as if a `cd ..` was
forgotten (with `--strict`, a failure unless a heading stands in between). `--json` prints everything for a script to read, and `unrot run --help`
lists the limits: 10 minutes for a block (longer while it still installs
something), 30 minutes in total and 8 GB of memory. A step that is cut off by the total time is
`couldn't-verify` (a failure with `--strict`), as nobody can tell whether it works.

## Finding a line that works

When a step fails, `unrot fix` looks for a line that repairs it (new: it comes with the release after 0.1.2):

<!-- unrot: skip "needs Docker" -->
```sh
unrot fix --strict .
```

It runs the README like `unrot run`. Then it works out possible corrections from the error, the program's
`--help`, your project's files and PyPI, puts each into a copy of the README, and runs that copy from the
start in a new container. It prints one that works:

```text
In README.md, line 12 fails: bash: cd: server: No such file or directory
The command: cd server

Suggestion, tested in a fresh container:
- cd server
+ cd app/server
Why: where the project has that folder.
Line 12 now works.

Read it before you use it: running isn't proof that it's what you meant.
```

- **It never changes your README**, and no AI is involved unless you add `--ai`. Only you know what the line
  should say.
- **"Did you mean"** stands above a line that is only a guess, from a similar name for example. unrot
  then lists every guess that ran.
- **"Gets past the error"** means that the command now stops at something else that unrot doesn't have, such as a
  GPU or an API key. Nobody has seen it work.
- It corrects one step per run, with several lines if it lacks one thing after the other, 5 tries and 30 more minutes at most.
- **If a package broke your project with a new release**, it suggests a limit such as `pip install 'mcp<2'`, from
  the version that was the newest when yours came out. Better put that limit into your project's dependencies.
- **Mostly it finds nothing.** On 49 broken READMEs that its rules had never seen, it found the right line for 4 and
  a wrong one for 2. Some of the others can't be repaired by any line of the README.

**With `--ai`, Claude looks for a line when unrot's own rules have none.** It reads the README, the output and your
project's files, and what it proposes runs in a copy of the README like any other line. The report marks it as
Claude's. It needs an API key, and what is sent and what it costs is as [below](#a-second-look-by-ai-optional):

<!-- unrot: skip "needs an API key" -->
```sh
unrot fix --ai .
```

It can only propose plain commands. unrot doesn't try a line that hides an error, drops the command, deletes something or
downloads from an address that your project doesn't name, and it warns about a package that your project
doesn't mention. Still, read the line: that it runs doesn't prove that it's right.

## What it can't check

- **Steps that need Docker, a GPU, a screen or an account.** They come out as
  `couldn't-verify`. unrot never passes your API keys on to a README.
- **A repo that isn't public yet**, except your own: if the README clones the repo that is the folder's
  `origin`, it gets your copy, with what you haven't pushed. A `git pull` leaves that as it is. A clone with
  `sudo` or of another branch comes from GitHub, and so does `git+https://...` with uv. A note then says so.
- **Output that the README shows** for a block that installs something, in a comment, or as JSON. Nor
  a decimal number in any output, which could be a version: `0.95` passes for `0.10`.
- **Code that isn't a shell command**, such as a Python example, and commands inside a sentence,
  except an install command if no code block has one. It only reads the rest, and a note says
  what it finds: a function that your installed package doesn't have, or a package that isn't on PyPI or npm.
- **A `pip install` without a virtual environment.** It works in the container, but Ubuntu and Debian
  themselves refuse it. `python3 -m venv` works there too, but Ubuntu and Debian first need the package
  `python3-venv`.
- **READMEs that aren't Markdown.** For another Markdown file, use `--file docs/INSTALL.md`.

## Is it safe?

The commands run in a container that is deleted afterwards, as a user who can
`sudo` inside it. They get a copy of the folder you point at. If that is a part of a
bigger git repo, they get the rest of the repo too: `.git` and the files that git tracks.
unrot then says so, and which repo it is. It copies the folder alone if git tracks nothing
in it, or if the repo is your whole home folder. The commands don't get your other files or
your environment variables. They can reach the internet, your local
network and servers on your machine. For a README you don't trust, use a
throwaway machine, and not one in the cloud that has a role or a service account.
unrot blocks the address where such a machine gives its credentials to any program
that asks (169.254.169.254), or says in a note that it couldn't. On Google Cloud nothing
is blocked, as that address is the DNS server there too. Elsewhere it stops ordinary
packages, but a README that uses `sudo` and raw sockets could still get past it.

The copy has your uncommitted changes, but not the files that git ignores, such as
`.env` or `node_modules`: a new user doesn't have them either. What your own global
gitignore names is left out too. The copy includes `.git`, and so your stashes,
your unpushed branches and commits that you have undone. In a folder that isn't
a git repository, everything is copied.

unrot doesn't limit how much disk space the commands use. If you set a proxy with a
password in `~/.docker/config.json`, Docker passes it to the container. And unrot finds
mistakes, not tricks: a README written to fool it can pass.

## A second look by AI (optional)

When unrot's answer is `couldn't-verify`, `--ai` asks Claude to read the README, the output and
your project's files, and to point at one command that fails. Install it in the same environment as above:

<!-- unrot: skip "needs an API key" -->
```sh
pip install --upgrade "unrot[ai]"
export ANTHROPIC_API_KEY=your-key
unrot run --ai .
```

If unrot has an answer of its own, Claude isn't asked. With `--strict` that is nearly always so, as an unclear
error is a failure there: leave it out for a second look at one.

- You need an API key from the [Claude Console](https://platform.claude.com/settings/keys).
  API use is set up and billed on its own: a Claude Pro or Max plan doesn't include it.
- It stops at 50 cents per README (`--ai-limit` changes that), and the report shows the cost.
- The README, what the commands print, file names and the files Claude opens are sent to Anthropic. It can only
  open files that git tracks, and not those that usually hold secrets, such as `.env`. Well-known kinds of keys
  are blanked, but if a command prints another secret, that is sent.
- What it finds is marked as AI, needs a quote as proof, and never changes unrot's own answer or
  the exit code. It can be wrong, so check it.

## GitHub Action

unrot marks the README line of a failing step in the pull request, and puts its report on the
page of the run. Save this as `.github/workflows/readme.yml`:

```yaml
name: README
on:
  push:
    branches: [main]  # your default branch
  pull_request:
  schedule:
    - cron: "17 6 * * 1"  # every Monday: a README also breaks when something it installs changes
  workflow_dispatch:      # a button to run it by hand
permissions:
  contents: read
jobs:
  unrot:
    runs-on: ubuntu-latest  # Linux: unrot needs Docker
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false  # keep the token out of the container
      - uses: ArtyomSimitian/unrot@v0.1.2
        # continue-on-error: true  # at first, if a failure shouldn't turn the job red
        # with:
        #   path: .             # the folder that a reader starts in
        #   file: docs/INSTALL.md  # relative to path; default README.md. For two files, use the step twice
        #   block-timeout: 600  # seconds per block, installs included; default 600, longer while it installs
        #   total-timeout: 1800 # seconds per README
        #   strict: true        # also fail the job for errors that don't show whose mistake it is
        #   ai: true            # a second look by AI, see above
        #   anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
        #   ai-limit: 0.50      # dollars per run
```

The job fails when the README is `broken` or `probably broken`, or when unrot can't run. The action's
`exit-code` output (1 or 2) says which. A step whose error doesn't show whose mistake it is only gets a warning on its
line, and the job stays green. Some of these are real problems, so read them. `strict: true` makes most of them failures,
as `--strict` does on your own machine: it finds more, but also blames more READMEs that are fine. A step that needs an
account, or that may have failed only because of an earlier one, gets no warning: the report on the run's page lists it.
Getting the image adds about a minute to each run.

If your README clones your repo, it gets the code of the pull request. If it installs your project from PyPI
(`pip install your-project`), npm or the like, that is what is tested: your last release, not the code in the pull request. A step that needs an unreleased version fails until you release it.

For `ai`, add your API key as a repository secret (Settings, then Secrets and variables, then Actions). What
the AI finds is a warning on the README line and doesn't fail the job. Claude is asked, and paid for, in every run in
which unrot couldn't verify the README. With `strict: true` that is rare. Pull requests from forks and from
Dependabot don't get your secrets, so the AI check is skipped there. Don't use `pull_request_target` to get around that:
it would run a stranger's commands next to your secrets.

## When unrot guesses wrong

Put one of these comments right above the code block, with no text or heading in between. It doesn't
show on the rendered page:

```markdown
<!-- unrot: skip "needs a running Postgres" -->
<!-- unrot: run -->
<!-- unrot: background -->
```

If the block is in a list, indent the comment as far as the block, and in a quote, start it with `>`.
Otherwise it ends the list or the quote, and later blocks may be read as something else.

`run` runs a shell block that unrot would leave out. `background` is for a server that
the next blocks talk to. A comment that unrot doesn't know leaves the block out, and the
report says so. It also names a comment that no block gets. If unrot blames a README that is fine, please
[open an issue](https://github.com/ArtyomSimitian/unrot/issues).

## More

- [How it was tested, and how often it is wrong](https://github.com/ArtyomSimitian/unrot/blob/main/docs/testing.md)
- [How it works, and why](https://github.com/ArtyomSimitian/unrot/blob/main/docs/design.md)
- [License: MIT](https://github.com/ArtyomSimitian/unrot/blob/main/LICENSE)

_Testing in progress..._
