# Releasing unrot

A release puts the image on ghcr.io and the package on PyPI. Both happen in
`.github/workflows/release.yml`, started by publishing a GitHub release. No
password or token is stored anywhere: PyPI trusts that workflow in this repo.

Two things can't be undone: a package made public on ghcr.io can't be made
private again, and a version number used on PyPI can't be used again, even
after deleting it.

## Once, before the first release

1. **PyPI.** Sign in at <https://pypi.org>, turn on two-factor
   authentication, open <https://pypi.org/manage/account/publishing/> and add a
   pending publisher under GitHub: project `unrot`, owner `ArtyomSimitian`,
   repository `unrot`, workflow `release.yml`, environment `pypi`. This doesn't
   reserve the name; only the first release does.
2. **A last check before PyPI.** In the repo's Settings > Environments, create
   `pypi` and add yourself under "Required reviewers". Every release then waits
   for your click before it goes to PyPI. If you skip this, a release goes to
   PyPI without asking.
3. **The image.** In Actions > Image, press "Run workflow". It builds the image
   for x86_64 and ARM, runs the Docker tests in it, and pushes it. GitHub's docs
   disagree about whether the new package is private or public like the repo, so
   treat this step as making it public. If it is private, open it from your GitHub
   profile > Packages, go to Package settings > Change visibility, and make it
   public. If you skip this step, the release does the same.

## Every release

1. In a pull request, set the version with `uv version 0.1.0` (it changes
   `pyproject.toml` and `uv.lock`) and change the README as below. PyPI shows the
   README of that moment and never a later one. Merge it once CI is green.
2. On GitHub, draft a new release from `main` with the tag `v0.1.0`, and publish
   it. (One marked as a pre-release isn't uploaded, and not when you take the mark
   away later either.)
3. The workflow checks that the tag is the version, publishes the image if its
   Dockerfile is new, checks that anyone can download it, and waits for your
   approval. Then it uploads to PyPI.
4. Try it on a machine that never had unrot: `uvx unrot@0.1.0 run .`
5. After the first release, take the `skip` comment (below) out of the README in
   another pull request. Its CI is the first to run the new install lines.

**The README.** In every release, the version in the GitHub Action example
(`uses: ArtyomSimitian/unrot@v0.1.0`). In the first one, also:

- In that example, the comment "there is no release yet: ..." goes.
- "Try it": `pip install unrot` in the code block, and `uv tool install unrot` in
  the text below it.
- "To update unrot": `--upgrade` instead of `--force-reinstall`.
- "A second look by AI": `pip install --upgrade "unrot[ai]"`.
- Right above the code block in "Try it", a line of its own:
  `<!-- unrot: skip "not on PyPI until this release is out" -->`. CI runs this
  README with `--strict`, and `pip install unrot` can't work before the upload:
  without the comment CI is red. With it nothing in the README runs, so CI is
  green with a warning that nothing was checked.

**If the workflow fails**, open the job that is red:

- The cause is outside the code: the image isn't public yet, the `pypi` environment
  or the publisher on PyPI isn't set up, or a server was down. Fix that and press
  "Re-run failed jobs".
- The cause is in the code, the version or the workflow: a re-run takes the same
  commit again, so it can't help. Merge the fix, delete the release and its tag,
  and publish it again. If GitHub refuses the tag (with "immutable releases" on, a
  name can't be used twice), take the next number.
- PyPI got one of the two files but not the other: it doesn't take the first one
  again, so release the next number.

If a broken version reached PyPI, "yank" it there and release the next number.

## The image

Its tag is a hash of `src/unrot/docker/Dockerfile`, so each version of unrot asks
for exactly the image it was written for, and a tag that exists is never
replaced. Between releases, a changed Dockerfile on `main` has no published image
until someone runs the Image workflow; unrot then builds it, which only takes
longer. The same happens if ghcr.io can't be reached.
