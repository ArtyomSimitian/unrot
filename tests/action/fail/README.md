# A README with a broken step

Used by the `action` job in CI (not a parser fixture: those are in tests/fixtures): the GitHub Action must put a warning
on the line below, and with `strict: true` an error, which fails the job. ls doesn't say whose mistake it is.

```bash
echo "this works"
ls this-file-does-not-exist
```
