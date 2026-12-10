# Releasing Pokepod

A release is a git tag (`v0.1.0a1`) with a GitHub release that carries its notes. `pokepod update` finds releases through
GitHub's public releases list and moves an install to a tag, so a release is what makes a version something a person can
install, pin and go back to.

## Versions

- One place writes the version: `version` in `pyproject.toml`. `pokepod --version`, Settings, `pokepod doctor` and the
  telemetry all read the installed package's version, which comes from there.
- Format is [PEP 440](https://peps.python.org/pep-0440/): `0.1.0a1` (alpha), `0.1.0b1` (beta), `0.1.0rc1`, then `0.1.0`.
  While the project is alpha, every release is an alpha and is published as a GitHub pre-release.
- A tag is the version with a `v` in front: `v0.1.0a1`.

## Cutting one

1. Merge what is going in. Work from `main`.
2. In `CHANGELOG.md`, move what is under `## [Unreleased]` into a new `## [VERSION] - YYYY-MM-DD` section. Group the
   entries by area, say what changed in plain words, and link the pull requests (`#123`). Nothing here is hype: a person
   reads it to decide whether to update.
3. Run `scripts/release VERSION --dry-run`. It checks the changelog section exists, the version is not older than the one
   in `pyproject.toml`, the tree is clean, you are on `main` and the tag is new, then lists what it would do.
4. Run `scripts/release VERSION`. It sets the version in `pyproject.toml` (committing it if it changed), tags
   `vVERSION`, pushes the branch and the tag, and publishes the GitHub release with the changelog section as the notes,
   marked as a pre-release when the version has an `a`, `b` or `rc` in it.
5. Check it: `pokepod update --check` from an install on an older version should now say a newer version is available.

## What an update does for a person

`pokepod update` (or Settings > Updates) shows its steps and waits: back up the database and config, fetch tags, move the
checkout to the release, reinstall the code with the tool that installed it (pip, pipx or uv), apply the database steps
(`pokepod upgrade`) and run `pokepod doctor`. It refuses when the checkout has changes that are not committed. If a step
fails it prints how to go back (`git checkout` the previous ref, reinstall, restore the backup with
`pokepod reinstall --restore`). `pokepod update --to v0.1.0a1` moves to a given release, which is also how to go back.

## Keeping upgrades safe

`tests/test_upgrade_from_old.py` builds installs with the code of older commits in throwaway folders, upgrades them with the
current code and checks nothing is lost. Run it before a release (`pytest -m slow tests/test_upgrade_from_old.py`), and add
a commit to its list when a release changes how data is stored.
