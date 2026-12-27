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

See `Docs/SYSCALLS_IDL.md` in the UnDOS workspace for the IDL reference.
