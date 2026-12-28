# A README with a step that is clearly broken

Used by the `action` job in CI (not a parser fixture: those are in tests/fixtures): the GitHub Action must fail on it,
also without `strict`, as pip says that there is no such release.

```bash
pip install pip==0.0.1
```
