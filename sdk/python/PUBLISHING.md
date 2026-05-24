# Publishing the KUSai Python SDK

**Status**: NOT auto-published. This is the manual flow an operator runs
when a release is cut.

## Prerequisites

* You are on `master` at a tagged release commit.
* `make test-all` is green.
* `sdk/python/kusai-python/pyproject.toml` has the correct `version`.
* You have a PyPI API token (or a private-index credential) in
  `~/.pypirc` or the environment.

## Flow

### 1. Bump the version

Edit `sdk/python/kusai-python/pyproject.toml` → `[project]` → `version`.
Follow [semver](https://semver.org):

* **patch** (0.1.0 → 0.1.1): regeneration with no breaking schema changes
* **minor** (0.1.0 → 0.2.0): new endpoints added, no signature changes
* **major** (0.1.0 → 1.0.0): breaking response shape / auth / removed endpoints

Mirror the bump in `sdk/python/kusai-python/kusai/__init__.py` →
`__version__`.

Commit the bump on master:

```bash
git add sdk/python/kusai-python/pyproject.toml \
        sdk/python/kusai-python/kusai/__init__.py
git commit -m "chore(sdk): bump to vX.Y.Z"
```

### 2. Build the artefacts

```bash
cd sdk/python/kusai-python
rm -rf dist/ build/ *.egg-info
uvx --python 3.12 --from build python -m build
ls dist/
# → kusai_python-X.Y.Z-py3-none-any.whl
# → kusai_python-X.Y.Z.tar.gz
```

Both files must be present. `twine check dist/*` is a free sanity pass.

### 3. Test-install locally

```bash
uv run --python 3.12 --with 'dist/kusai_python-X.Y.Z-py3-none-any.whl' \
    python -c "from kusai import AuthenticatedClient; print(AuthenticatedClient.__module__)"
```

Should print `kusai.client` — confirms the wheel installs and the SDK root
module resolves.

### 4. Upload to the index

**To TestPyPI first** (recommended for first-time pushes or major
versions):

```bash
uvx --from twine twine upload --repository testpypi dist/*
```

Verify on <https://test.pypi.org/project/kusai-python/>.

**To PyPI** (production):

```bash
uvx --from twine twine upload dist/*
```

### 5. Tag the release

```bash
git tag -a sdk-vX.Y.Z -m "KUSai Python SDK vX.Y.Z"
# push ONLY the tag, not the branch, unless the user explicitly asked:
# git push origin sdk-vX.Y.Z
```

### 6. Announce

Update the customer-facing docs (Phase 11.5 or later) with:

* link to the new PyPI page,
* changelog entry (schema diffs since last version),
* any auth / rate-limit changes worth calling out.

## Rollback

If a published release is broken:

1. `pip install kusai-python==<previous-good-version>` — customers can pin.
2. `uvx --from twine twine yank --repository pypi kusai-python X.Y.Z` — PyPI
   keeps the artefact but hides it from pip's default resolution.
3. Fix the underlying issue, bump to X.Y.(Z+1), re-publish.

Never delete a published version — pinned downstream installs break
immediately. Always yank + re-release.

## What NOT to do

* Don't publish from a local branch that differs from master.
* Don't publish without bumping the version — PyPI rejects re-uploads.
* Don't publish without running `make test-all` first.
* Don't publish until the Phase 11.5 deployment plumbing is done — the
  SDK pointing at `https://api.kusai.ai` won't work if api-blue/green /
  bot isn't actually serving `/api/v1`. See
  `logs/phase-11B-preflight-diagnosis.md` and the Phase 11 closure
  report.
