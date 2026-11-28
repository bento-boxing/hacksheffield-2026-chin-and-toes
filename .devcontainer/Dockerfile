# Development container for margin (handwritten proof checker). Not used to run the app in production.
FROM mcr.microsoft.com/devcontainers/base:bookworm

# Root-only setup happens here at build time, because the running container
# has no sudo (see runArgs in devcontainer.json).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       # GitHub command-line tool (reads run results, pushes with the token)
       gh \
       # Python for the backend: FastAPI agents, Lean client, counterexample search
       python3 \
       # lets the backend's dependencies go in a project-local .venv (Debian blocks system-wide pip installs)
       python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    # Mount points for the Claude login and the Lean toolchain volumes, owned by vscode so the volumes are too
    && mkdir -p /home/vscode/.claude /home/vscode/.elan \
    && chown vscode:vscode /home/vscode/.claude /home/vscode/.elan
