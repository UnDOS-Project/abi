#!/usr/bin/env python3
"""Package generated ABI headers and sources for kernel and userspace builds."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]


def files_below(directory, suffixes):
    return sorted(path for path in directory.rglob("*")
                  if path.is_file() and path.suffix in suffixes)


def write_archive(path, files, manifest):
    with ZipFile(path, "w") as archive:
        contents = {name: source.read_bytes() for name, source in files.items()}
        contents["abi-package.json"] = (
            json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        for name, data in sorted(contents.items()):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Directory for the ZIP archives")
    parser.add_argument("--version", required=True, help="Release tag or build identifier")
    parser.add_argument("--revision", required=True, help="Source revision")
    args = parser.parse_args()
    if not args.version.strip() or not args.revision.strip():
        parser.error("--version and --revision must not be empty")

    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".undos-abi-package-", dir=args.output) as directory:
        temporary = Path(directory)
        generated = temporary / "generated"
        subprocess.run(
            [sys.executable, ROOT / "tools/create-syscalls.py", ROOT / "IDL/syscalls.txt",
             generated / "include/undos/syscalls", generated / "include",
             generated / "kernel/syscalls"],
            check=True,
        )

        common = {
            path.relative_to(ROOT).as_posix(): path
            for path in files_below(ROOT / "include", {".h", ".hpp"})
        }
        common.update({
            path.relative_to(generated).as_posix(): path
            for path in files_below(generated / "include/undos/syscalls", {".h"})
        })
        common.update({
            path.relative_to(ROOT).as_posix(): path
            for path in files_below(ROOT / "IDL", {".txt"})
        })
        common["src/font_resource.cpp"] = ROOT / "src/font_resource.cpp"

        userspace = dict(common)
        userspace.pop("include/undos/abi_note.hpp")
        userspace["include/userspace.h"] = generated / "include/userspace.h"
        userspace["src/abi_note.S"] = ROOT / "abi_note.S"

        kernel = dict(common)
        kernel.update({
            path.relative_to(generated).as_posix(): path
            for path in files_below(generated / "kernel/syscalls", {".h", ".hpp", ".cpp"})
        })

        for target, files in (("userspace", userspace), ("kernel", kernel)):
            name = f"undos-abi-{target}.zip"
            archive = temporary / name
            write_archive(archive, files, {
                "schema_version": 1,
                "target": target,
                "version": args.version,
                "revision": args.revision,
            })
        for target in ("userspace", "kernel"):
            name = f"undos-abi-{target}.zip"
            archive = temporary / name
            archive.replace(args.output / name)
            print(f"Wrote {args.output / name}")


if __name__ == "__main__":
    main()
