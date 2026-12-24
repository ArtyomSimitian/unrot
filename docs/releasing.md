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
   for x86_64 and ARM, runs the Docker tests in it, and pushes it as a private
   package. Then open the package from your GitHub profile > Packages, go to
   Package settings > Change visibility, and make it public.

## Every release

1. Set the version with `uv version 0.1.0` (it changes `pyproject.toml` and
   `uv.lock`), and merge that once CI is green. For the first release, also
   change the README's install lines from the GitHub address to `uvx unrot`.
2. On GitHub, draft a new release from `main` with the tag `v0.1.0`, and publish
   it. (One marked as a pre-release isn't uploaded.)
3. The workflow checks that the tag is the version, publishes the image if its
   Dockerfile is new, checks that anyone can download it, and waits for your
   approval. Then it uploads to PyPI.
4. Try it on a machine that never had unrot: `uvx unrot@0.1.0 run .`

If a step fails before PyPI, fix the cause and press "Re-run failed jobs", or
delete the release and its tag and start over. If a broken version reached
PyPI, "yank" it there and release the next number.

## The image

Its tag is a hash of `src/unrot/docker/Dockerfile`, so each version of unrot asks
for exactly the image it was written for, and a tag that exists is never
replaced. Between releases, a changed Dockerfile on `main` has no published image
until someone runs the Image workflow; unrot then builds it, which only takes
longer. The same happens if ghcr.io can't be reached.
