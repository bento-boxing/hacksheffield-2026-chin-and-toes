"""Start the demo clean: empty margin's data folder (sessions, student memory, TA inbox, run log).

Rehearsals leave sessions, mistake counts ("Pattern spotted, seen 6x") and old TA escalations behind. This removes
exactly what margin writes into `config.DATA_DIR` (MARGIN_DATA_DIR): the `sessions/` folder, `profiles.json` and
`runlog.jsonl`. It refuses to run on a folder that does not look like a margin data folder, and never touches
anything outside it or anything it did not write.

    cd backend
    .venv/bin/python tools/reset_demo.py            # asks first
    .venv/bin/python tools/reset_demo.py --yes      # no question
    MARGIN_DATA_DIR=/tmp/margin-demo .venv/bin/python tools/reset_demo.py --yes

Alternative: start the server with a fresh folder, e.g. MARGIN_DATA_DIR=$(mktemp -d) (see docs/api.md).
"""

import argparse
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from margin import config  # noqa: E402

OURS = ("sessions", "profiles.json", "runlog.jsonl")
# What margin writes into sessions/: <id>.json, <id>.corrupt, <id>/ (uploaded pages), .tmp-* (atomic writes).
SESSION_ENTRY = re.compile(r"^(s-[0-9a-f]{8}(\.json|\.corrupt)?|\.tmp-.*)$")


class Refused(Exception):
    pass


def plan_reset(data_dir: Path) -> list[Path]:
    """The paths that would be removed. Raises Refused if the folder is not clearly margin's."""
    d = Path(data_dir).expanduser()
    if d.is_symlink():
        raise Refused(f"{d} is a symbolic link: refusing")
    d = d.resolve()
    if not d.exists():
        return []
    if not d.is_dir():
        raise Refused(f"{d} is not a folder")
    if d == Path(d.anchor) or d == Path.home().resolve() or config.REPO_DIR.resolve().is_relative_to(d):
        raise Refused(f"{d} is a protected folder (the root, your home, or a folder holding the repo): refusing")
    targets = [d / name for name in OURS if (d / name).exists() or (d / name).is_symlink()]
    for t in targets:
        if t.is_symlink():
            raise Refused(f"{t} is a symbolic link: refusing")
        if t.resolve().parent != d:
            raise Refused(f"{t} is outside {d}: refusing")
    sessions = d / "sessions"
    if sessions in targets:
        if not sessions.is_dir():
            raise Refused(f"{sessions} is not a folder: refusing")
        foreign = [p.name for p in sessions.iterdir() if not SESSION_ENTRY.match(p.name)]
        if foreign:
            raise Refused(f"{sessions} holds files margin did not write ({', '.join(sorted(foreign)[:5])}): "
                          "refusing")
    return targets


def reset(data_dir: Path) -> list[Path]:
    targets = plan_reset(data_dir)
    for t in targets:
        if t.is_dir():
            shutil.rmtree(t)
        else:
            t.unlink()
    return targets


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--yes", action="store_true", help="do not ask")
    ap.add_argument("--data-dir", default=None, help="default: MARGIN_DATA_DIR / config.DATA_DIR")
    args = ap.parse_args()
    d = Path(args.data_dir) if args.data_dir else Path(config.DATA_DIR)
    try:
        targets = plan_reset(d)
    except Refused as e:
        print(f"reset_demo: {e}", file=sys.stderr)
        return 2
    if not targets:
        print(f"reset_demo: {d} is already clean")
        return 0
    print("reset_demo: will remove", ", ".join(str(t) for t in targets))
    if not args.yes and input("go ahead? [y/N] ").strip().lower() != "y":
        print("reset_demo: nothing removed")
        return 1
    reset(d)
    others = [p.name for p in Path(d).iterdir()] if Path(d).exists() else []
    print("reset_demo: done" + (f" (left alone: {', '.join(others)})" if others else ""))
    print("reset_demo: restart the server so nothing it holds in memory comes back")
    return 0


if __name__ == "__main__":
    sys.exit(main())
