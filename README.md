# unrot

Run a README the way a brand-new user would, and find the steps that are broken.

Work in progress. See [docs/design.md](docs/design.md) for the design.

## Command line

```
unrot plan PATH_OR_REPO   # what would run, what wouldn't, and why (no Docker)
unrot run PATH_OR_REPO    # run it in a fresh container
```

The container may use 8 GB of memory and 4096 processes; `--memory`,
`--pids-limit`, `--cpus` and `--runtime` (`runsc` for gVisor) change that.

## GitHub Action

unrot runs each README in a fresh Docker container, and annotates the README
line of a failing step in the PR diff:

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

The step fails when a README step fails (exit 1), or when unrot itself can't
run (exit 2); the action's `exit-code` output says which. From the command line, `unrot run --annotations PATH` prints the
same `::error` lines after its table.

_Testing in progress..._
