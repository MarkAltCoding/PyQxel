#!/usr/bin/env bash
# Publish a new version of the Mac app: set the version everywhere it is written, commit,
# tag, and push. The tag starts the Release workflow (.github/workflows/release.yml), which
# builds the .dmg and the signed update and attaches them to a GitHub release; installed
# apps then offer "Update and restart" within a few hours, or on their next launch.
#
#   scripts/release.sh 0.2.0
#
# The version is set in one place, web/package.json, which the server (app/version.py),
# the web app (__APP_VERSION__), and the native app (tauri.conf.json points at it) read;
# the Rust package's copy is kept in step. The release's notes come from
# docs/releases/vMAJOR.MINOR.PATCH.md, which must exist and no longer be a draft.
#
# It refuses a version that is not newer than the current one, uncommitted changes, and
# any branch but main, so a release is always exactly what main holds.

set -euo pipefail

cd "$(dirname "$0")/.."
version="${1:-}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Usage: scripts/release.sh MAJOR.MINOR.PATCH, e.g. scripts/release.sh 0.2.0" >&2
    exit 1
fi

current="$(python3 -c 'import json; print(json.load(open("web/package.json"))["version"])')"
newer="$(python3 -c '
import sys
parse = lambda text: tuple(int(part) for part in text.split("."))
print(parse(sys.argv[1]) > parse(sys.argv[2]))' "$version" "$current")"
if [[ "$newer" != True ]]; then
    echo "$version is not newer than the current version, $current." >&2
    exit 1
fi
if [[ "$(git branch --show-current)" != main ]]; then
    echo "Release from main." >&2
    exit 1
fi
# The editor settings file is kept local and may differ; anything else must be committed.
if [[ -n "$(git status --porcelain -- . ':!.vscode/settings.json')" ]]; then
    echo "Commit or stash your changes first." >&2
    exit 1
fi
notes="docs/releases/v$version.md"
if [[ ! -s "$notes" ]]; then
    echo "Write the release notes first, in $notes: what changed since $current." >&2
    exit 1
fi
if head -n 1 "$notes" | grep -qi '^draft'; then
    echo "$notes is still marked as a draft; finish it and remove the Draft line." >&2
    exit 1
fi
if git rev-parse "v$version" >/dev/null 2>&1; then
    echo "The tag v$version already exists." >&2
    exit 1
fi
git pull --ff-only --quiet

# The version, in web/package.json and its lock file's copy, and the Rust package's.
python3 - "$version" <<'PY'
import re, sys
version = sys.argv[1]
# Each file is edited in place, keeping its formatting.
for path, pattern, replacement, times in [
    ("web/package.json", r'(?m)^  "version": "[^"]+"', f'  "version": "{version}"', 1),
    ("web/package-lock.json", r'(?m)^(  |      )"version": "[^"]+"', rf'\g<1>"version": "{version}"', 2),
    ("web/src-tauri/Cargo.toml", r'(?m)^version = "[^"]+"', f'version = "{version}"', 1),
    ("web/src-tauri/Cargo.lock", r'(name = "pyqxel"\nversion = )"[^"]+"', rf'\g<1>"{version}"', 1),
]:
    text = open(path).read()
    updated, count = re.subn(pattern, replacement, text, count=times)
    if count != times:
        sys.exit(f"Could not find the version in {path}.")
    open(path, "w").write(updated)
PY

# The API schema states the version too, and a test fails when the committed one differs.
venv/bin/python -m app.jobs.openapi >/dev/null
(cd web && npm run --silent gen:api >/dev/null)
# What this release's apps rely on: tests/test_api_contract.py holds later versions to it.
cp web/openapi.json tests/released-openapi.json

git add web/package.json web/package-lock.json web/src-tauri/Cargo.toml web/src-tauri/Cargo.lock \
    web/openapi.json web/src/api/schema.d.ts tests/released-openapi.json
git commit --quiet -m "Release $version"
git tag "v$version"
git push --quiet origin main "v$version"

echo "Released $version. The build takes about 15 minutes; follow it with:"
echo "  gh run list --workflow release.yml --limit 1"
