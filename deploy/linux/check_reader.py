"""Run as the second, non-root OS account. Accept synthetic fixtures only."""

import os
import runpy
import sys
from pathlib import Path

root = Path(sys.argv[1])
assert (
    __debug__
    and root.parent.parent == Path("/var/tmp")
    and root.parent.name.startswith("great-ci.")
)
assert root.stat().st_uid != os.getuid() != 0
inventory = runpy.run_path(str(root.parent / "backup_manifest.py"))["inventory"]
if sys.argv[2] == "blocked":
    try:
        inventory(root)
    except PermissionError:
        print("unreadable root rejected")
        sys.exit(0)
    raise AssertionError("silently inventoried an unreadable root")
assert not os.access(root, os.R_OK | os.X_OK) and os.access(root, os.X_OK)
if sys.argv[2] != "published":
    assert len(inventory(root)) >= 3
assert not os.access(root / "private", os.R_OK)
for area, mask, expected in [
    ("data/knowledge/blobs", "*/*.pdf", b"%PDF-1.4 synthetic"),
    ("data/skills/versions", "*.zip", None),
    ("runs", "new.log", b"synthetic"),
]:
    folder = root / area
    assert not os.access(folder, os.W_OK)
    if area == "runs" and sys.argv[2] == "published":
        assert not os.access(folder / "new.log", os.R_OK)
        continue
    (file,) = folder.glob(mask)
    if expected is None:
        import hashlib

        assert hashlib.sha256(file.read_bytes()).hexdigest() == file.stem
    else:
        assert file.read_bytes() == expected
    try:
        with file.open("ab"):
            raise AssertionError("backup identity could write")
    except PermissionError:
        pass
print("distinct non-root reader", sys.argv[2], "verified")
