# Contributing

Thanks for helping. For a wrong entry, see [CORRECTIONS.md](CORRECTIONS.md). For a security problem, see [SECURITY.md](SECURITY.md).

## Good to know first

- **Open an issue before a large change.** A new source, outlet or dependency needs a maintainer's approval.
- **Don't edit `data/` or `logs/`.** The workflows write them.
- **Never name a company that isn't published** in an issue, commit or pull request.

## Running the tests

You need Python 3.12 or newer. The tests use no network, account or key.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
python -m pytest
```

The site and the scheduler have their own tests, which need Node.js:

```sh
node --test tests/site.test.mjs scheduler/scheduler.test.mjs
```

## Code

- Plain, readable Python with type hints. Prefer the standard library.
- Every change comes with tests, and tests never touch the network.
- Everything fetched from the web is untrusted: check it before you use it.
- Invent the companies in tests.

[How entries are chosen and checked](docs/METHOD.md) explains the rules that the code enforces.
