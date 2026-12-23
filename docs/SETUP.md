# Setup and operations guide

## 1. Accounts and costs

## 2. Secrets: where they live, how to add and rotate them

## 3. Cost and secrets rules

## 4. Repo security settings

- **Private vulnerability reporting:** on. `SECURITY.md` sends people there, so keep it enabled (repo Settings, under the security section).
- **Dependabot version updates:** `.github/dependabot.yml` checks pip packages and GitHub Actions weekly and opens pull requests. Review them like any other change. Dependabot is free.

## 5. Running tests and the pipeline locally

Use Python 3.12, the version GitHub Actions runs. From the repo root:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
python -m pytest
```

### Dependencies

Direct dependencies are listed in the `.in` files. The `.txt` files are generated from them and lock every package, including indirect ones, to an exact version and hash. `--require-hashes` makes pip refuse anything that doesn't match. Don't edit the `.txt` files by hand.

| File | Holds |
| --- | --- |
| `requirements.in` | What the pipeline needs |
| `requirements-dev.in` | Test and maintenance tools |
| `requirements.txt` | Generated: pipeline lock file |
| `requirements-dev.txt` | Generated: pipeline and dev lock file |

To add or change a dependency, get maintainer approval, edit the `.in` file, then run both commands in this order, with the Python 3.12 virtual environment active:

```sh
pip-compile --generate-hashes --strip-extras requirements.in
pip-compile --generate-hashes --strip-extras --allow-unsafe requirements-dev.in
```

`--allow-unsafe` locks `pip` and `setuptools`, which `pip-tools` needs. Add `--upgrade` to both commands to move indirect dependencies to newer versions. Commit the `.in` and `.txt` files together.

## 6. Known limits
