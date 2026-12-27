# unrot

Run a README the way a brand-new user would, and find the steps that are broken.

unrot reads the commands in your README, runs them in order in a fresh Docker
container, and tells you which line fails. The README needs no annotations and
no config. It is early: expect rough edges, and check a failure by hand before
you trust it.

![Demo: a README says to run todo ls, but the command is now called todo list. unrot runs the README and reports that line 10 fails.](https://raw.githubusercontent.com/ArtyomSimitian/unrot/main/docs/demo.svg)

## Try it

You need Linux, Python 3.11 or newer, and git. `unrot run` also needs Docker.
(It was tried on one Mac with Docker Desktop, and never on Windows.)

```sh
python3 -m venv ~/.unrot
source ~/.unrot/bin/activate
pip install git+https://github.com/ArtyomSimitian/unrot
unrot plan ArtyomSimitian/unrot
```

`plan` shows what would run, what wouldn't, and why. It runs nothing. `run` is
the real thing, on a folder, `owner/repo` or a GitHub URL. From your repo's
folder:

<!-- unrot: skip "needs Docker" -->
```sh
unrot run --strict .
```

With `--strict`, every step that goes wrong counts as a failure. Leave it out for
someone else's README: a step then counts only if its error shows that the README
is wrong, such as a package that doesn't exist. Anything less clear, which can just as
well be unrot's mistake, is `couldn't-verify`.

The first run gets the image it runs in, which takes a few minutes: Ubuntu
24.04 with git, Python, Node, Go and Rust, about 2.8 GB on disk.

For a README whose second command is broken, it prints:

```text
BLOCK         LANG  STATUS       DETAIL
README.md:6   bash  pass         1.6s
README.md:11  bash  fail         exit 1 at line 11 [unclear]
README.md:17  bash  not reached  an earlier block failed

1 pass, 1 fail, 1 not reached
README: probably broken, please check
An error like this can be the README's mistake or unrot's: read the output to tell.

Output from README.md:11 (last 20 lines):
  | cp: cannot stat '.env.example': No such file or directory
```

A block can pass, fail, be skipped (not a command, or for another system), or
be `couldn't-verify`: it needs something the container doesn't have, such as an
API key or a GPU, or its error doesn't show whose mistake it is. When the
README shows a command's output, that has to appear too, though versions,
dates, paths and extra lines may differ. unrot stops at the first failure, as a
new user would, but usually carries on after a `couldn't-verify`. If everything it could check
works and only such steps are left, the README "works as far as unrot can check",
with a list of those steps. If something
fails, the README is "broken" when the error is of a kind that unrot rarely gets wrong,
such as a package or an option that doesn't exist, and "probably broken, please check"
when it could also be unrot's own mistake, such as a package that doesn't build. A README that
uses a tool such as uv without saying how to get it fails too; unrot then installs
the tool and runs the rest. When a command
asks something, unrot presses Enter for the default. A web server stays up for the
steps after it.

The exit code is 0 if nothing failed (even if some of it couldn't be verified),
1 if the README is broken or probably broken, and 2 if unrot itself couldn't do the job. `--json` prints everything for a script to read, and
`unrot run --help` lists the limits you can change: by default 10 minutes per
block (longer while it is still installing something), 30 minutes in total and 8 GB of
memory.

A folder is copied as it is, files that git ignores included. To see what a new
user gets, run unrot on a clean clone or on `owner/repo`.

**Is it safe?** The commands run in a container that is deleted afterwards, as a
user who can `sudo` inside it. They get a copy of the folder you point at (a
`.env` file in it too), but not your other files or your environment variables.
They can reach the internet, your local network and servers on your machine. For
a README you don't trust, use a throwaway machine.

## A second look by AI (optional)

When unrot's answer is `couldn't-verify`, `--ai` asks Claude to read the README, the output and
your project's files, and to point at one command that fails. Install it in the same environment as above:

<!-- unrot: skip "needs an API key" -->
```sh
pip install --force-reinstall "unrot[ai] @ git+https://github.com/ArtyomSimitian/unrot"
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

unrot marks the README line of a failing step in the pull request:

```yaml
name: README
on: [push, pull_request]
permissions:
  contents: read
jobs:
  unrot:
    runs-on: ubuntu-latest  # Linux: unrot needs Docker
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false  # keep the token out of the container
      - uses: ArtyomSimitian/unrot@main  # pin a commit SHA for real use
        # with:
        #   path: .             # repo folder, relative to the workspace
        #   file: docs/INSTALL.md  # relative to path; default README.md
        #   block-timeout: 600  # seconds per block, installs included; default 600, longer while it installs
        #   total-timeout: 1800 # seconds per README
        #   ai: true            # a second look by AI, see above
        #   anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
        #   ai-limit: 0.50      # dollars per run
```

The action uses `--strict`. The job fails when a README step fails, or when unrot can't run. The action's
`exit-code` output (1 or 2) says which.

For `ai`, add your API key as a repository secret (Settings, then Secrets and variables, then Actions). What
the AI finds is a warning on the README line and doesn't fail the job. As the action uses `--strict`, unrot
nearly always has an answer of its own, and then Claude isn't asked. Pull requests from forks and from
Dependabot don't get your secrets, so the AI check is skipped there. Don't use `pull_request_target` to get around that:
it would run a stranger's commands next to your secrets.

## When unrot guesses wrong

Put one of these comments right above the code block. It doesn't show on the
rendered page:

```markdown
<!-- unrot: skip "needs a running Postgres" -->
<!-- unrot: run -->
<!-- unrot: background -->
```

`run` runs a shell block that unrot would leave out. `background` is for a server that
the next blocks talk to. If unrot blames a README that is fine, please
[open an issue](https://github.com/ArtyomSimitian/unrot/issues).

## More

- [How it works, and why](https://github.com/ArtyomSimitian/unrot/blob/main/docs/design.md)
- [License: MIT](https://github.com/ArtyomSimitian/unrot/blob/main/LICENSE)

_Testing in progress..._
