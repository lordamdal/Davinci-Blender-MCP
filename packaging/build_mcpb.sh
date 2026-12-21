#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Builds dist/davinci3d-mcp-<version>.mcpb: the MCP Bundle (MCPB) that Claude Desktop and other
# MCPB hosts install with one click, and that the MCP Registry lists (server.json).
#
# The bundle holds:
#   manifest.json            packaging/manifest.json (server type "uv")
#   pyproject.toml, uv.lock  a small uv project, made here, that installs server/ in editable mode
#                            with the package versions pinned in server/uv.lock
#   .python-version          from server/
#   server/                  the MCP server: the files git tracks, without tests
#   addon/                   the Blender add-on (headless Blender loads it from here)
#   LICENSE, THIRD_PARTY_NOTICES.md, README.md
# The host starts it with `uv run --directory <bundle> --frozen davinci3d`; uv makes the
# virtualenv in <bundle>/.venv on the first start.
#
# Needs git, uv and Node.js (npx runs the MCPB CLI). Usage, from anywhere:
#   packaging/build_mcpb.sh
# Then put the printed sha256 in server.json (packages[0].fileSha256) and attach exactly this
# file to the GitHub release: a rebuild gives a different hash (the zip stores file times).
set -euo pipefail

MCPB_CLI="@anthropic-ai/mcpb@2.1.2"

ROOT=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$ROOT"

VERSION=$(sed -n 's/^version = "\([^"]*\)"$/\1/p' server/pyproject.toml | head -n 1)
[ -n "$VERSION" ] || { echo "build_mcpb: cannot read the version in server/pyproject.toml" >&2; exit 1; }
grep -q "^  \"version\": \"$VERSION\",\$" packaging/manifest.json ||
  { echo "build_mcpb: packaging/manifest.json does not say version $VERSION (server/pyproject.toml does)" >&2; exit 1; }

NAME="davinci3d-mcp-$VERSION.mcpb"
OUT="$ROOT/dist/$NAME"
STAGE="$ROOT/dist/stage"
rm -rf "$STAGE" "$OUT"
mkdir -p "$STAGE"

# Tracked files only, so local designs, virtualenvs and caches never get in.
git ls-files -z -- server addon LICENSE THIRD_PARTY_NOTICES.md README.md ':!:server/tests' |
  tar --null -T - -cf - | tar -xf - -C "$STAGE"
cp packaging/manifest.json "$STAGE/manifest.json"
cp server/.python-version "$STAGE/.python-version"

# The root uv project. Its lock is made from server/uv.lock's versions, so the bundle runs the
# same packages as a clone does.
pins=$(cd server && uv export --frozen --no-hashes --no-emit-project --no-dev --format requirements-txt |
  grep -v -e '^#' -e '^[[:space:]]' -e '^$' | sed 's/.*/    "&",/')
cat > "$STAGE/pyproject.toml" <<EOF
# Made by packaging/build_mcpb.sh: the MCP Bundle's uv project. It runs the server in server/.
[project]
name = "davinci3d-mcpb"
version = "$VERSION"
requires-python = ">=3.13"
dependencies = ["davinci3d"]

[tool.uv]
package = false
constraint-dependencies = [
$pins
]

[tool.uv.sources]
davinci3d = { path = "server", editable = true }
EOF
uv lock --quiet --directory "$STAGE"

npx -y "$MCPB_CLI" validate "$STAGE/manifest.json"
npx -y "$MCPB_CLI" pack "$STAGE" "$OUT"
rm -rf "$STAGE"

if command -v sha256sum >/dev/null 2>&1; then
  SHA=$(sha256sum "$OUT" | cut -d ' ' -f 1)
else
  SHA=$(shasum -a 256 "$OUT" | cut -d ' ' -f 1)
fi
echo
echo "bundle:     $OUT"
echo "sha256:     $SHA"
echo "release:    https://github.com/lordamdal/davinci3d/releases/download/v$VERSION/$NAME"
