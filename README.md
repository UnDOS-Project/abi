# UnDOS shared ABI

This project contains the shared kernel and userspace ABI, the syscall IDL,
and the generator for syscall headers, wrappers, and dispatch code.

Run the generator tests from this directory:

```sh
python3 -m unittest discover -s tests
```

The CMake targets are consumed by other UnDOS projects. The consumer must
include its `Project.cmake` (`kernel/cmake/` or `userspace-base/cmake/`) first.
They are not a standalone CMake project. The generator and its tests only require Python 3.

## Release archives

A tag push publishes `undos-abi-userspace.zip` and `undos-abi-kernel.zip`.
Both contain shared headers under `include/`, the syscall IDL under `IDL/`,
and `src/font_resource.cpp`. The userspace archive adds the generated
`include/userspace.h` and `src/abi_note.S`. The kernel archive adds
`include/undos/abi_note.hpp` and generated dispatch code under
`kernel/syscalls/`. Each archive has an `abi-package.json` with the target,
release tag, and source revision. Use archives from the same release.

The userspace wrappers target i386 UnDOS, not hosted tests. The kernel
dispatch code also requires the matching kernel's headers and implementation.
These archives are not replacements for the SDK, the kernel, or the ABI
source checkout used by the current CMake projects.

To produce the archives locally:

```sh
python3 tools/package-release.py /tmp/undos-abi-release \
  --version local --revision "$(git rev-parse HEAD)"
```

For a local build, the revision identifies `HEAD`; uncommitted changes can
also be present in the archives.

See `Docs/SYSCALLS_IDL.md` in the UnDOS workspace for the IDL reference.
