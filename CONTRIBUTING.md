# Contributing

GitHub is a read-only mirror of our own forge. Open your pull request on GitHub as usual: we merge it on the forge with
your commits unchanged, and your GitHub pull request shows as merged after the next mirror sync. We write the
description and link the issue on our side, so a short note on what and why is enough.

Before you open it, run the tests the CI runs:

```sh
for t in tests/test_*.py; do python3 "$t"; done
python3 -m py_compile barrelgirl/*.py
```
