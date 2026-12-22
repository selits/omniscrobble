---
name: release-cut
description: >-
  Guides cutting a Semantic Versioning release of Omniscrobble (branching,
  version bumping, asset/docs synchronization, full verification, PR merge,
  annotated git tag, and Obsidian roadmap updates). Use when preparing or
  cutting a release tag such as v4.2.0 or v4.3.0.
---

# Release Cut Skill

Follow this 6-step procedure whenever cutting a Semantic Versioning release (`vX.Y.Z`). Never commit or push directly to `main` without explicit user approval.

## Steps

### 1. Branch from Up-to-Date `main`
- [ ] Verify clean working tree on `main` and pull latest:

  ```bash
  git checkout main && git pull --ff-only --prune
  git checkout -b release/vX.Y.Z
  ```

### 2. Bump Version References
- [ ] Update `APP_VERSION` in `app/main.py` to `"X.Y.Z"`.
- [ ] Update the version assertion in `tests/test_dashboard_demo.py:test_dashboard_footer_and_repo_link`.
- [ ] Check whether any version badges or release-note references in `README.md` or docs need updating.

### 3. Synchronize Docs, OpenAPI Baseline, & Static Assets
- [ ] Run the `documentation-verification` checklist across `docs/API.md`, `docs/ARCHITECTURE.md`, `CONFIGURATION.md`, `.env.example`, and `docs/FEATURES.md`.
- [ ] Regenerate assets if any source changed:

  ```bash
  .venv/bin/python scripts/build_dashboard_bundle.py
  .venv/bin/python scripts/generate_static_demo.py
  .venv/bin/python scripts/update_openapi_baseline.py
  ```

### 4. Run Full Verification Gates
- [ ] Run unified CI checks:

  ```bash
  ./scripts/check_ci_quality.sh
  ```

- [ ] Run the full test suite (record any host browser skips explicitly):

  ```bash
  .venv/bin/pytest
  ```

- [ ] Verify zero secrets/leaks via Gitleaks:

  ```bash
  docker run --rm -v "$(pwd):/path" zricethezav/gitleaks:latest detect --source="/path" --verbose
  ```

### 5. Open Release PR, Merge, & Cut Annotated Tag
- [ ] Present diff summary and proposed commit message; wait for user confirmation before committing/pushing.
- [ ] Open PR (`release/vX.Y.Z` → `main`), verify CI passes, and wait for merge.
- [ ] After merge, switch to `main`, pull, and create an annotated tag:

  ```bash
  git checkout main && git pull --ff-only --prune
  git tag -a vX.Y.Z -m "Release vX.Y.Z"
  git push origin vX.Y.Z
  ```

- [ ] Verify the automated `Release & Multi-Arch Container Build` workflow succeeds and publishes the GitHub Release on `/releases` (if a release is missing, publish manually via `gh release create vX.Y.Z --title "Omniscrobble vX.Y.Z"`).

### 6. Update Obsidian Roadmap & Companion Plans
- [ ] Update `MASTER_PLAN.md` in the Obsidian vault to reflect the released version and merged PRs.
- [ ] Mark completed companion plans as `completed` / archived so remaining open plans stay accurate.
