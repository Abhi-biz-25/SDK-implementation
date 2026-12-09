#!/usr/bin/env bash
# Fresh sandbox copy of the SQL project (the original is never touched).
set -euo pipefail
SRC="$(cd "$(dirname "$0")/../.." && pwd)/SQL_Music_Store_Analysis"
DST="$HOME/agent_sandbox/sql_music"
rm -rf "$DST"; mkdir -p "$DST"
rsync -a --exclude .git --exclude .DS_Store "$SRC"/ "$DST"/
(cd "$DST" && git init -q && git add -A && git -c user.email=a@b -c user.name=sandbox commit -qm baseline)
echo "sandbox ready: $DST  (git diff / git status shows what the agent changed)"
