"""Portable equivalent of the local git manifest alias. Hash staged blobs only."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

MANIFEST = Path("SOURCE_MANIFEST.json")


def git(*args):
    return subprocess.check_output(["git", *args])


def staged_hashes():
    records = git("ls-files", "--stage", "-z").split(b"\0")
    blobs = {}
    for record in filter(None, records):
        meta, raw_path = record.split(b"\t", 1)
        mode, oid, stage = meta.split()
        name = raw_path.decode("utf-8")
        if stage != b"0" or mode not in {b"100644", b"100755"}:
            raise SystemExit(f"Resolve conflict or unsupported file: {name}")
        blobs[name] = oid

    if not blobs.pop(MANIFEST.name, None):
        raise SystemExit("Run from the repository root with the manifest tracked.")
    hashes = {}
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        for name, oid in blobs.items():
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            actual, kind, size = proc.stdout.readline().split()
            if actual != oid or kind != b"blob":
                raise SystemExit(f"Missing staged blob: {name}")
            data = proc.stdout.read(int(size))
            if len(data) != int(size) or proc.stdout.read(1) != b"\n":
                raise SystemExit(f"Incomplete staged blob: {name}")
            hashes[name] = hashlib.sha256(data).hexdigest()
        proc.stdin.close()
        if proc.wait():
            raise SystemExit("git cat-file failed")
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    if (
        MANIFEST.is_symlink()
        or not MANIFEST.is_file()
        or git("diff", "--name-only", "--", MANIFEST.name)
    ):
        raise SystemExit("Review unstaged manifest changes first.")
    expected = staged_hashes()
    before = json.loads(git("show", ":" + MANIFEST.name))
    changes = sorted(
        k for k in before.keys() | expected.keys() if before.get(k) != expected.get(k)
    )
    if not changes:
        print(f"Manifest OK: {len(expected)} staged files")
        return
    print("Manifest changes:", ", ".join(changes))
    if args.check:
        raise SystemExit(1)
    ordered = {k: expected[k] for k in before if k in expected}
    ordered.update(expected)
    MANIFEST.write_text(
        json.dumps(ordered, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print("Review and run git add -- SOURCE_MANIFEST.json")


if __name__ == "__main__":
    main()
