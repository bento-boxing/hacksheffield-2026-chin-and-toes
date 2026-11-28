#!/usr/bin/env bash
# Runs once after the container is created, as the vscode user (no root, no sudo).
# Every step is skipped until the file it needs exists, so the first build works on an empty repo.
set -euo pipefail
export PATH="$HOME/.elan/bin:$PATH"

# Lean toolchain manager, installed in user space. It lives in the margin-elan volume, so rebuilds skip this.
if ! command -v elan >/dev/null 2>&1; then
  curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
    | sh -s -- -y --no-modify-path --default-toolchain none
fi

# Frontend dependencies (frontend/)
if [ -f frontend/pnpm-lock.yaml ]; then
  (cd frontend && pnpm install --frozen-lockfile)
fi

# Backend dependencies, in a venv inside backend/
if [ -f backend/requirements.txt ]; then
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -r backend/requirements.txt
fi

# Lean project in lean/: installs the Lean version it pins, then mathlib's prebuilt files (several GB the first time).
# These land in lean/.lake inside the project folder, so they survive container rebuilds.
if [ -f lean/lakefile.toml ] || [ -f lean/lakefile.lean ]; then
  (cd lean && lake exe cache get)
fi