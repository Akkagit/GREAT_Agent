"""Stage only referenced files. Verify a relocated, restored tree against the frozen manifest."""

import argparse
import json
import shutil
from collections import Counter
from pathlib import Path

from great_agent.pg.snapshot import SOURCES, digest


def reconcile(snapshot, instance, *, stage=False):
    inventory = json.loads((snapshot / "files.json").read_text("utf-8"))
    names = {name + ".db" for name in SOURCES}
    if not names <= inventory.keys():
        raise ValueError("missing snapshot sources")
    if stage:
        instance.mkdir(mode=0o700, exist_ok=False)
    root = instance.resolve(strict=True)
    if root.is_relative_to(snapshot.resolve()) or snapshot.resolve().is_relative_to(
        root
    ):
        raise ValueError("overlapping roots")
    counts = Counter()
    for key, expected in inventory.items():
        if key in names:
            continue
        name = Path(key)
        area = name.parts[0]
        if (
            area not in {"runs", "knowledge", "skills"}
            or name.is_absolute()
            or len(name.parts) < 2
            or ".." in name.parts
            or name.suffix.lower() in {".db", ".sqlite3"}
        ):
            raise ValueError("invalid manifest entry")
        target = (root if area == "runs" else root / "data") / name
        if target.resolve() != target:
            raise ValueError("file path redirected")
        if stage:
            source = snapshot / name
            if source.resolve(strict=True) != source.absolute() or not source.is_file():
                raise ValueError("source path redirected")
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with source.open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        if not target.is_file() or digest(target) != expected:
            raise ValueError(f"missing or corrupt {area} file")
        counts[area] += 1
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["stage", "verify"])
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("instance", type=Path)
    args = parser.parse_args()
    print(reconcile(args.snapshot, args.instance, stage=args.mode == "stage"))
