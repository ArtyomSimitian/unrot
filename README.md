# unrot

Run a README the way a brand-new user would, and find the steps that are broken.

unrot reads the commands in your README, runs them in order in a fresh Docker
container, and tells you which line fails. The README needs no annotations and
no config. It is early: expect rough edges, and check a failure by hand before
you trust it.

## Try it

You need Linux, Python 3.11 or newer, and git. `unrot run` also needs Docker.

```sh
pip install git+https://github.com/ArtyomSimitian/unrot
unrot plan ArtyomSimitian/unrot
```

`plan` shows what would run, what wouldn't, and why. It runs nothing. `run` is
the real thing, on a folder, `owner/repo` or a GitHub URL:

<!-- unrot: skip "needs Docker" -->
```sh
unrot run .
```

The first run gets the image it runs in, which takes a few minutes: Ubuntu
24.04 with git, Python, Node, Go and Rust, about 2.8 GB on disk.

For a README whose second command is broken, it prints:

```text
BLOCK         LANG  STATUS       DETAIL
README.md:6   bash  pass         1.6s
README.md:11  bash  fail         exit 1 at line 11
README.md:17  bash  not reached  an earlier block failed

1 pass, 1 fail, 1 not reached
README: fail

Output from README.md:11 (last 20 lines):
  | cp: cannot stat '.env.example': No such file or directory
```

A block can pass, fail, be skipped (not a command, or for another system), or
be `couldn't-verify`: it needs something the container doesn't have, such as an
API key or a GPU. When the README shows a command's output, that has to match
too. unrot stops at the first failure, as a new user would.

The exit code is 0 if nothing failed, 1 if the README is broken, and 2 if unrot
itself couldn't do the job. `--json` prints everything for a script to read, and
`unrot run --help` lists the time, memory and CPU limits.

**Is it safe?** The commands run as a normal user in a container that is deleted
afterwards. They have network access and a copy of the folder you point at, with
everything in it (a `.env` file too), but nothing else from your machine. A
container is not a strong wall, though: for a README you don't
trust, use a throwaway machine, or gVisor with `--runtime runsc`.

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
        #   file: docs/INSTALL.md
        #   block-timeout: 600  # seconds per block
        #   total-timeout: 1800 # seconds per README
```

The job fails when a README step fails, or when unrot can't run. The action's
`exit-code` output (1 or 2) says which.

## When unrot guesses wrong

Put a comment right above the code block. It doesn't show on the rendered page:

```markdown
<!-- unrot: skip "needs a running Postgres" -->
<!-- unrot: run -->
<!-- unrot: background -->
```

`run` runs a block that unrot would leave out. `background` is for a server that
the next blocks talk to. If unrot blames a README that is fine, please
[open an issue](https://github.com/ArtyomSimitian/unrot/issues).

## More

- [How it works, and why](https://github.com/ArtyomSimitian/unrot/blob/main/docs/design.md)
- [License: MIT](https://github.com/ArtyomSimitian/unrot/blob/main/LICENSE)

_Testing in progress..._
