#!/bin/sh
# SPDX-License-Identifier: MIT
# Starts the Davinci3D MCP server (stdio) for the Claude Code plugin.
#
# The plugin carries no server code: Claude Code may copy an installed plugin into its cache, so
# the server runs from a Davinci3D clone with `uv run --project <clone>/server davinci3d` (the same
# command as the repo's .mcp.json; uv keeps the virtualenv in <clone>/server/.venv).
# The clone is the first of these that holds server/pyproject.toml for "davinci3d":
#   1. the plugin option "Davinci3D folder" (/plugin configure davinci3d@davinci3d)
#   2. the DAVINCI3D_SERVER_DIR environment variable
#   3. the clone this plugin is loaded from in place (marketplace added from a local folder, or
#      --plugin-dir): <clone>/plugins/claude/davinci3d -> <clone>
#   4. Claude Code's own clone of a git-hosted davinci3d marketplace (~/.claude/plugins/marketplaces/*)
# Each may name the clone or its server/ folder. Only the server may write to stdout.

set -u

die() {
  printf 'davinci3d plugin: %s\n' "$*" >&2
  exit 1
}

# A plugin option that was never set arrives empty or as its literal ${user_config.x} text.
opt() {
  case "${1-}" in
    '' | '${'*) return 1 ;;
    '~') printf '%s' "$HOME" ;;
    '~/'*) printf '%s/%s' "$HOME" "${1#'~/'}" ;;
    *) printf '%s' "$1" ;;
  esac
}

is_server() {
  [ -f "$1/pyproject.toml" ] && grep -q '^name = "davinci3d"' "$1/pyproject.toml" 2>/dev/null
}

# Prints the absolute server folder for a clone or server/ path; fails if it is neither.
server_in() {
  [ -n "$1" ] || return 1
  if is_server "$1/server"; then (cd "$1/server" && pwd -P); return; fi
  if is_server "$1"; then (cd "$1" && pwd -P); return; fi
  return 1
}

SERVER=
tried=
for cand in \
  "$(opt "${DAVINCI3D_PLUGIN_SERVER_DIR-}")" \
  "$(opt "${DAVINCI3D_SERVER_DIR-}")" \
  "${CLAUDE_PLUGIN_ROOT:+$CLAUDE_PLUGIN_ROOT/../../..}"; do
  [ -n "$cand" ] || continue
  tried="$tried $cand"
  SERVER=$(server_in "$cand") && break
  SERVER=
done
if [ -z "$SERVER" ]; then
  plugins=${CLAUDE_CODE_PLUGIN_CACHE_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins}
  for m in "$plugins"/marketplaces/*; do
    [ -d "$m/plugins/claude/davinci3d" ] || continue
    SERVER=$(server_in "$m") && break
    SERVER=
  done
fi
[ -n "$SERVER" ] || die "cannot find the Davinci3D server (looked in:${tried:- nothing}). Set the plugin's \"Davinci3D folder\" option (/plugin configure davinci3d@davinci3d) or export DAVINCI3D_SERVER_DIR=/path/to/Davinci3D, then run /mcp to reconnect."

UV=${DAVINCI3D_UV:-}
[ -n "$UV" ] || UV=$(command -v uv 2>/dev/null) || UV=
for c in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
  [ -n "$UV" ] && break
  [ -x "$c" ] && UV=$c
done
[ -n "$UV" ] || die "uv not found on PATH or in ~/.local/bin, ~/.cargo/bin, /opt/homebrew/bin, /usr/local/bin. Install it (https://docs.astral.sh/uv/) or set DAVINCI3D_UV."

if v=$(opt "${DAVINCI3D_PLUGIN_PROJECTS-}"); then export DAVINCI3D_PROJECTS="$v"; fi
if v=$(opt "${DAVINCI3D_PLUGIN_BLENDER-}"); then export BLENDER_PATH="$v"; fi
unset DAVINCI3D_PLUGIN_SERVER_DIR DAVINCI3D_PLUGIN_PROJECTS DAVINCI3D_PLUGIN_BLENDER

exec "$UV" run --project "$SERVER" davinci3d
