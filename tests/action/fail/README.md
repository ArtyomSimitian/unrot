# A README with a broken step

Used by the `action` job in CI (not a parser fixture: those are in tests/fixtures): the GitHub Action must fail on it, with an
annotation on the line below.

```bash
echo "this works"
ls this-file-does-not-exist
```
