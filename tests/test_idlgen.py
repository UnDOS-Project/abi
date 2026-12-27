"""Focused regression coverage for public scalar aliases in syscall generation."""

from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

ABI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ABI / "tools"))

from idlgen.ast_nodes import CType
from idlgen.codegen_headers import generate_headers
from idlgen.codegen_kernel import generate_kernel
from idlgen.codegen_userspace import generate_userspace
from idlgen.parser import parse_idl
from idlgen.resolver import ResolverError, resolve_aliases


class ScalarAliasTests(unittest.TestCase):
    def test_fixed_arrays_are_emitted_in_struct_headers(self):
        module = parse_idl("""
            flags Access : uint32_t { Read; Write; };
            struct Header {
                handles: array<c<uint32_t>, 4>;
                access: array<flags<Access>, 4>;
            };
        """)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_headers(module, directory)
            header = (Path(directory) / "__struct_Header.h").read_text()
            self.assertIn("uint32_t handles[4];", header)
            self.assertIn("enum Access access[4];", header)

    def test_empty_output_buffers_reach_handler_without_empty_mapping(self):
        module = parse_idl("""
            syscall V1 TEST Output [1] { values: OUT buffer<c<uint32_t>>; };
            syscall V1 TEST Input [2] { values: IN buffer<c<uint32_t>>; };
            syscall V1 TEST Text [3] { value: OUT string; };
        """)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_kernel(module, directory, "undos/syscalls")
            dispatch = (Path(directory) / "handler_syscall.cpp").read_text()
            output = dispatch.split("static kstd::error_code Dispatch_Output_V1(")[1].split(
                "static kstd::error_code Dispatch_Input_V1(")[0]
            self.assertNotIn("valuesLength == 0", output)
            self.assertIn("headerCopy.values != nullptr && headerCopy.valuesLength > 0", output)
            self.assertIn("valuesLength > UNDOS_MAX_MAPPED_BUFFER_SIZE / sizeof(uint32_t)", output)
            self.assertIn("if (!mapped) return mapped.error();", output)
            mapping = output.index("if (headerCopy.values != nullptr && headerCopy.valuesLength > 0)")
            self.assertLess(output.index("args.values_capacity = headerCopy.valuesLength;"), mapping)
            self.assertGreater(output.rindex("args.values_len = headerCopy.valuesLength;"), mapping)
            # Small output buffers go through a stub-local buffer and are copied back.
            self.assertIn("headerCopy.valuesLength * sizeof(uint32_t) <= UNDOS_INLINE_COPY_MAX", output)
            self.assertIn("KE_VMM_CopyToUserspace(address_space, headerCopy.values, valuesInline", output)
            self.assertIn("size_t values_capacity", (Path(directory) / "__kernel_types.h").read_text())
            self.assertIn("if (headerCopy.valuesLength == 0) return kernel::KernelError::InvalidArgument;",
                          dispatch.split("static kstd::error_code Dispatch_Input_V1(")[1])
            self.assertIn("if (headerCopy.valueLength == 0) return kernel::KernelError::InvalidArgument;",
                          dispatch.split("static kstd::error_code Dispatch_Text_V1(")[1])

    def test_input_buffers_forward_element_counts_to_handlers(self):
        module = parse_idl("""
            syscall V1 TEST Input [1] {
                values: IN buffer<c<uint32_t>>;
            };
        """)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            root = Path(directory)
            generate_kernel(module, str(root), "undos/syscalls")
            dispatch = (root / "handler_syscall.cpp").read_text()
            assignment = "args.values_len = headerCopy.valuesLength;"
            self.assertIn(assignment, dispatch)
            self.assertIn("headerCopy.valuesLength > UNDOS_MAX_MAPPED_BUFFER_SIZE / sizeof(uint32_t)",
                          dispatch)
            self.assertLess(dispatch.index(assignment),
                            dispatch.index("handle_Input_V1(kstd::move(args))"))
            self.assertIn("size_t values_len", (root / "__kernel_types.h").read_text())

    def test_borrowed_maps_request_access_by_field_direction(self):
        module = parse_idl("""
            syscall V1 TEST Mapped [1] {
                inText: IN MAP string;
                outText: OUT string;
                inBuffer: IN buffer<c<uint32_t>>;
                inArray: IN dynarray<c<uint32_t>>;
                outBuffer: OUT buffer<c<uint32_t>>;
            };
        """)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_kernel(module, directory, "undos/syscalls")
            dispatch = (Path(directory) / "handler_syscall.cpp").read_text()
            calls = [line for line in dispatch.splitlines() if "KE_VMM_MapBorrowed(" in line]
            expected = {
                "inText": "Read", "outText": "Write", "inBuffer": "Read",
                "inArray": "Read", "outBuffer": "Write",
            }
            self.assertEqual(len(calls), len(expected))
            for name, access in expected.items():
                call = next(line for line in calls if f"headerCopy.{name})" in line)
                self.assertIn(f"address_space, kernel::vmm::UserAccess::{access})", call)
            # No unchecked three-argument mapping remains.
            for call in calls:
                self.assertNotRegex(call, r"address_space\)\)?[;{ ]*$")

    def test_kernel_errors_are_converted_only_at_public_dispatch(self):
        module = parse_idl("""
            syscall V1 TEST Example [1] {
                value: OUT c<uint32_t>;
            };
        """)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            root = Path(directory)
            generate_kernel(module, str(root), "undos/syscalls")
            declarations = (root / "syscalls.hpp").read_text()
            self.assertIn("kstd::error_code handle_Example_V1(", declarations)
            dispatch = (root / "handler_syscall.cpp").read_text()
            self.assertIn("static kstd::error_code Dispatch_Example_V1(", dispatch)
            self.assertIn("return kernel::KernelError::InvalidSize;", dispatch)
            self.assertIn("return kernel::KernelError::NoCurrentThread;", dispatch)
            self.assertIn("return kernel::KernelError::NoCurrentProcess;", dispatch)
            self.assertIn("const kstd::error_code ret = handle_Example_V1(", dispatch)
            self.assertIn("return KE_VMM_CopyToUser(as, userPtr, kernelPtr, length);", dispatch)
            self.assertIn("KE_VMM_CopyFromUser(address_space, &headerCopy, userData", dispatch)
            self.assertIn("if (const auto error = KE_VMM_CopyToUserspace(", dispatch)
            self.assertIn("; error) return error;", dispatch)
            self.assertNotIn("kernel::KernelError handle_", declarations)
            self.assertNotIn("static kernel::KernelError Dispatch_", dispatch)
            self.assertIn("case 1: return kernel::KErrorToSysReturnCode(Dispatch_Example_V1(", dispatch)
            self.assertNotIn("return SyscallReturnCode_INVALID_", dispatch)

    def test_scalar_aliases_preserve_names_and_flatten_typedefs(self):
        module = parse_idl("""
            using SECOND = HANDLE;
            using HANDLE = c<uint32_t>;
            using HANDLES = buffer<HANDLE>;
            flags Access : SECOND { Read; };
            struct Holder { handle: HANDLE; };
            syscall V1 TEST Example [1] {
                input: IN SECOND;
                output: OUT HANDLE;
                handles: IN HANDLES;
                fixed: IN array<HANDLE, 2>;
            };
        """)
        resolve_aliases(module)
        fields = module.syscalls[0].fields
        self.assertEqual(fields[0].ftype.ctype, "SECOND")
        self.assertEqual(fields[1].ftype.ctype, "HANDLE")
        self.assertEqual(fields[2].ftype.elem_type.ctype, "HANDLE")
        self.assertEqual(fields[3].ftype.elem_type.ctype, "HANDLE")
        self.assertEqual(module.flags[0].underlying, "uint32_t")
        self.assertEqual(module.usings[0].aliased.ctype, "uint32_t")
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            root = Path(directory)
            headers = root / "undos/syscalls"
            headers.mkdir(parents=True)
            generate_headers(module, str(headers))
            generate_userspace(module, str(root))
            generate_kernel(module, str(root), "undos/syscalls")
            aliases = (headers / "__aliases.h").read_text()
            self.assertIn("typedef uint32_t HANDLE;", aliases)
            self.assertIn("typedef uint32_t SECOND;", aliases)
            self.assertNotIn("typedef uint32_t HANDLES;", aliases)
            wire = (headers / "__syscall_Example_V1.h").read_text()
            self.assertIn("#include <undos/syscalls/__aliases.h>", wire)
            self.assertIn("SECOND input;", wire)
            self.assertIn("HANDLE output;", wire)
            self.assertIn("const HANDLE* handles;", wire)
            self.assertIn("HANDLE fixed[2];", wire)
            wrapper = (root / "userspace.h").read_text()
            self.assertIn("SECOND input, HANDLE* output, const HANDLE* handles", wrapper)
            kernel = (root / "__kernel_types.h").read_text()
            self.assertIn("#include <undos/syscalls/__aliases.h>", kernel)
            self.assertIn("HANDLE output;", kernel)
            generated = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
            generate_headers(module, str(headers))
            generate_userspace(module, str(root))
            generate_kernel(module, str(root), "undos/syscalls")
            self.assertEqual(generated, {path: path.read_bytes()
                                        for path in root.rglob("*") if path.is_file()})
            # The typedef header must be usable by ordinary C and C++ callers.
            source = '#include <undos/syscalls/__aliases.h>\n'
            source += 'typedef char handle_size[sizeof(HANDLE) == 4 ? 1 : -1];\n'
            source += 'HANDLE echo(HANDLE value) { return value; }\n'
            for compiler, language, standard in (("cc", "c", "c11"), ("c++", "c++", "c++20")):
                subprocess.run([compiler, "-x", language, f"-std={standard}",
                                "-Wall", "-Wextra", "-Werror", "-pedantic-errors",
                                "-fsyntax-only", f"-I{root}", "-"],
                               input=source, text=True, check=True)

    def test_gfx_handle_aliases_preserve_signatures_and_32_bit_wire_fields(self):
        idl_dir = ABI / "IDL"
        module = parse_idl((idl_dir / "syscalls.txt").read_text(),
                           base_dir=str(idl_dir))
        resolve_aliases(module)

        expected = {
            "CreateDC": {"handle": "HANDLER"},
            "CreateBitmap": {"handle": "HANDLER"},
            "CreateCompatibleBitmap": {"dc": "HANDLER", "handle": "HANDLER"},
            "CreateDIBSection": {"handle": "HANDLER"},
            "DeleteObject": {"object": "HANDLER"},
            "SelectObject": {"dc": "HANDLER", "object": "HANDLER"},
            "GetBitmapBits": {"bitmap": "HANDLER"},
            "SetBitmapBits": {"bitmap": "HANDLER"},
            "SetDrawColors": {"dc": "HANDLER"},
            "BeginFontUpload": {"upload": "FONT_UPLOAD_TOKEN"},
            "AppendFontUpload": {"upload": "FONT_UPLOAD_TOKEN"},
            "CommitFontUpload": {
                "upload": "FONT_UPLOAD_TOKEN",
                "face": "FONT_RESOURCE",
            },
            "CloseFontResource": {
                "resourceOrUpload": "FONT_RESOURCE_OR_UPLOAD_TOKEN",
            },
            "AcquireFont": {"font": "FONT_HANDLE"},
            "CloseFont": {"font": "FONT_HANDLE"},
            "SelectFont": {
                "dc": "HANDLER",
                "font": "FONT_HANDLE",
                "previousFont": "FONT_HANDLE",
            },
            "GetFontMetrics": {"font": "FONT_HANDLE"},
            "MeasureText": {"font": "FONT_HANDLE"},
            "DrawText": {"dc": "HANDLER"},
        }
        by_name = {syscall.name: syscall for syscall in module.syscalls}
        expected_numbers = {
            "CreateDC": 300,
            "CreateBitmap": 306,
            "CreateCompatibleBitmap": 308,
            "CreateDIBSection": 366,
            "DeleteObject": 307,
            "SelectObject": 302,
            "GetBitmapBits": 341,
            "SetBitmapBits": 342,
            "SetDrawColors": 344,
            "BeginFontUpload": 346,
            "AppendFontUpload": 347,
            "CommitFontUpload": 348,
            "CloseFontResource": 349,
            "AcquireFont": 357,
            "CloseFont": 358,
            "SelectFont": 359,
            "GetFontMetrics": 360,
            "MeasureText": 361,
            "DrawText": 362,
        }
        for name, fields in expected.items():
            syscall = by_name[name]
            self.assertEqual(syscall.number, expected_numbers[name])
            actual = {field.name: field.ftype.ctype for field in syscall.fields
                      if field.name in fields}
            self.assertEqual(actual, fields)
        for syscall in module.syscalls:
            if syscall.category != "GFX":
                continue
            for field in syscall.fields:
                if field.name in {"dc", "dstDC", "srcDC"}:
                    self.assertEqual(field.ftype.ctype, "HANDLER",
                                     f"{syscall.name}.{field.name}")
                elif field.name in {"font", "previousFont"}:
                    self.assertEqual(field.ftype.ctype, "FONT_HANDLE",
                                     f"{syscall.name}.{field.name}")

        with tempfile.TemporaryDirectory(prefix="undos-gfx-idl-") as directory:
            root = Path(directory)
            headers = root / "include/undos/syscalls"
            headers.mkdir(parents=True)
            (root / "kernel").mkdir()
            generate_headers(module, str(headers))
            generate_userspace(module, str(root / "include"))
            generate_kernel(module, str(root / "kernel"), "undos/syscalls")

            wrapper = (root / "include/userspace.h").read_text()
            kernel = (root / "kernel/__kernel_types.h").read_text()
            for name, fields in expected.items():
                syscall = by_name[name]
                wire = (headers / f"__syscall_{name}_V1.h").read_text()
                for field, alias in fields.items():
                    self.assertIn(f"{alias} {field};", wire)
                    self.assertIn(f"{alias} {field};", kernel)
                    parameter = f"{alias}* {field}" if next(
                        item for item in syscall.fields if item.name == field
                    ).direction == "OUT" else f"{alias} {field}"
                    self.assertIn(parameter, wrapper)

            alias_header = (headers / "__aliases.h").read_text()
            for alias in ("HANDLER", "FONT_HANDLE", "FONT_RESOURCE",
                          "FONT_UPLOAD_TOKEN", "FONT_RESOURCE_OR_UPLOAD_TOKEN"):
                self.assertIn(f"typedef uint32_t {alias};", alias_header)

            size_checks = [
                f"static_assert(sizeof({alias}) == 4);"
                for alias in ("HANDLER", "FONT_HANDLE", "FONT_RESOURCE",
                              "FONT_UPLOAD_TOKEN", "FONT_RESOURCE_OR_UPLOAD_TOKEN")
            ]
            for name, fields in expected.items():
                syscall = by_name[name]
                for field in fields:
                    size_checks.append(
                        f"static_assert(sizeof(((struct __SYS_GFX_{name.upper()}_V1*)0)->{field}) == 4);"
                    )
            source = '#include <undos/syscalls/syscalls.h>\n' + "\n".join(size_checks) + "\n"
            subprocess.run(
                ["c++", "-x", "c++", "-std=c++20", "-Wall", "-Wextra", "-Werror",
                 "-pedantic-errors", "-fsyntax-only", f"-I{root / 'include'}", "-"],
                input=source, text=True, check=True,
            )

    def test_system_font_faces_use_committed_font_resource(self):
        idl_dir = ABI / "IDL"
        module = parse_idl((idl_dir / "syscalls.txt").read_text(),
                           base_dir=str(idl_dir))
        resolve_aliases(module)

        expected = {
            "CommitFontUpload": {"face": ("OUT", "FONT_RESOURCE")},
            "SetSystemFont": {
                "regularFace": ("IN", "FONT_RESOURCE"),
                "boldFace": ("IN", "FONT_RESOURCE"),
            },
        }
        expected_numbers = {"CommitFontUpload": 348, "SetSystemFont": 363}
        by_name = {syscall.name: syscall for syscall in module.syscalls}
        for name, fields in expected.items():
            syscall = by_name[name]
            self.assertEqual(syscall.number, expected_numbers[name])
            actual = {field.name: field for field in syscall.fields}
            for field_name, (direction, alias) in fields.items():
                self.assertEqual(actual[field_name].direction, direction)
                self.assertEqual(actual[field_name].ftype.ctype, alias)

        with tempfile.TemporaryDirectory(prefix="undos-font-resource-idl-") as directory:
            root = Path(directory)
            headers = root / "include/undos/syscalls"
            headers.mkdir(parents=True)
            (root / "kernel").mkdir()
            generate_headers(module, str(headers))
            generate_userspace(module, str(root / "include"))
            generate_kernel(module, str(root / "kernel"), "undos/syscalls")

            wrapper = (root / "include/userspace.h").read_text()
            kernel = (root / "kernel/__kernel_types.h").read_text()
            for name, fields in expected.items():
                syscall = by_name[name]
                wire = (headers / f"__syscall_{name}_V1.h").read_text()
                for field_name, (direction, alias) in fields.items():
                    self.assertIn(f"{alias} {field_name};", wire)
                    self.assertIn(f"{alias} {field_name};", kernel)
                    parameter = f"{alias}* {field_name}" if direction == "OUT" else (
                        f"{alias} {field_name}"
                    )
                    self.assertIn(parameter, wrapper)

            aliases = (headers / "__aliases.h").read_text()
            self.assertIn("typedef uint32_t FONT_RESOURCE;", aliases)
            size_checks = [
                "static_assert(sizeof(FONT_RESOURCE) == 4);",
                "static_assert(sizeof(((struct __SYS_GFX_COMMITFONTUPLOAD_V1*)0)->face) == 4);",
                "static_assert(sizeof(((struct __SYS_USER_SETSYSTEMFONT_V1*)0)->regularFace) == 4);",
                "static_assert(sizeof(((struct __SYS_USER_SETSYSTEMFONT_V1*)0)->boldFace) == 4);",
            ]
            source = '#include <undos/syscalls/syscalls.h>\n' + "\n".join(size_checks) + "\n"
            subprocess.run(
                ["c++", "-x", "c++", "-std=c++20", "-Wall", "-Wextra", "-Werror",
                 "-pedantic-errors", "-fsyntax-only", f"-I{root / 'include'}", "-"],
                input=source, text=True, check=True,
            )

    def test_invalid_aliases_still_fail(self):
        for text in ("using A = B; using B = A;", "using A = Missing;",
                     "using A = string; flags F : A { One; };"):
            with self.subTest(text=text), self.assertRaises(ResolverError):
                resolve_aliases(parse_idl(text))

    def test_object_handles_keep_existing_wire_types(self):
        text = (ABI / "IDL/syscalls.txt").read_text()
        module = parse_idl(text, base_dir=str(ABI / "IDL"))
        resolve_aliases(module)
        old = parse_idl(text.replace("using HANDLE = c<uint32_t>;", "")
                       .replace(": IN HANDLE;", ": IN c<uint32_t>;")
                       .replace(": OUT HANDLE;", ": OUT c<uint32_t>;"),
                       base_dir=str(ABI / "IDL"))
        resolve_aliases(old)
        for syscall, previous in zip(module.syscalls, old.syscalls):
            self.assertEqual(syscall.number, previous.number)
            self.assertEqual(len(syscall.fields), len(previous.fields))
            for field, before in zip(syscall.fields, previous.fields):
                self.assertEqual((field.name, field.direction, field.mode),
                                 (before.name, before.direction, before.mode))
                actual = CType("uint32_t") if isinstance(field.ftype, CType) and field.ftype.ctype == "HANDLE" else field.ftype
                before_type = CType("uint32_t") if isinstance(before.ftype, CType) and before.ftype.ctype == "HANDLE" else before.ftype
                self.assertEqual(repr(actual), repr(before_type))

    def test_file_attributes_use_handle_metadata_syscall(self):
        root = ABI / "IDL"
        module = parse_idl((root / "syscalls.txt").read_text(), base_dir=str(root))
        calls = {syscall.name: syscall.number for syscall in module.syscalls}
        self.assertNotIn("SetFileAttributes", calls)
        self.assertNotIn(236, calls.values())
        self.assertEqual(calls["SetBasicFileInformationByHandle"], 241)
        self.assertNotIn("DeleteFile", calls)
        self.assertEqual(calls["DeleteFileByHandle"], 232)
        self.assertNotIn("CreateDirectory", calls)
        self.assertNotIn(233, calls.values())
        self.assertIn("CreateDirectory;", (root / "iosyscall.txt").read_text())
        self.assertNotIn("SyncAll", calls)
        self.assertNotIn(240, calls.values())
        self.assertIn("Mount;", (root / "iosyscall.txt").read_text())


class WireZeroInitTests(unittest.TestCase):
    """OUT fields must never return uninitialized stub stack data (Docs/SYSCALLS_IDL.md)."""

    IDL = """
        struct Pair { a: c<uint32_t>; b: c<uint32_t>; };
        syscall V1 TEST Mixed [1] {
            input: IN c<uint32_t>;
            name: IN string;
            value: OUT c<uint32_t>;
            text: OUT string;
            values: OUT buffer<c<uint32_t>>;
            pair: OUT struct<Pair>;
        };
        syscall V1 TEST StructFirst [2] { pair: OUT struct<Pair>; flag: IN c<uint32_t>; };
        syscall V1 TEST ArrayFirst [3] { fixed: IN array<c<uint32_t>, 4>; count: OUT c<uint32_t>; };
    """

    @staticmethod
    def _stub(wrapper, name):
        return wrapper.split(f"UD_SYS_{name}V1(")[1].split("\n}\n")[0]

    def test_stub_zero_initializes_wire_before_first_field_write(self):
        module = parse_idl(self.IDL)
        for host in (False, True):
            with self.subTest(host=host), tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
                generate_userspace(module, directory, host=host)
                wrapper = (Path(directory) / "userspace.h").read_text()
                self.assertEqual(1, wrapper.count("#ifndef UD_WIRE_ZERO"))
                self.assertEqual(1, wrapper.count("#define UD_WIRE_ZERO {}"))
                self.assertEqual(1, wrapper.count("#define UD_WIRE_ZERO {0}"))
                self.assertLess(wrapper.index("#define UD_WIRE_ZERO"), wrapper.index("UD_SYS_"))
                self.assertNotIn("__wire;", wrapper)
                for name in ("Mixed", "StructFirst", "ArrayFirst"):
                    stub = self._stub(wrapper, name)
                    zero = stub.index(f"struct __SYS_TEST_{name.upper()}_V1 __wire = UD_WIRE_ZERO;")
                    self.assertLess(zero, stub.index("__wire."))

    def test_out_copy_back_stays_unconditional(self):
        module = parse_idl(self.IDL)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_userspace(module, directory)
            stub = self._stub((Path(directory) / "userspace.h").read_text(), "Mixed")
            tail = stub[stub.index('"int $0x80"'):]
            self.assertNotIn("if (ret", tail)
            self.assertIn("    *value = __wire.value;\n", tail)
            self.assertIn("    *pair = __wire.pair;\n", tail)
            self.assertIn("if (textLength) *textLength = __wire.textLength;", tail)
            self.assertIn("if (valuesLength) *valuesLength = __wire.valuesLength;", tail)

    def test_dispatcher_early_returns_and_copy_out_are_unchanged(self):
        module = parse_idl(self.IDL)
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_kernel(module, directory, "undos/syscalls")
            dispatch = (Path(directory) / "handler_syscall.cpp").read_text()
            body = dispatch.split("static kstd::error_code Dispatch_Mixed_V1(")[1].split(
                "static kstd::error_code Dispatch_StructFirst_V1(")[0]
            handler = body.index("handle_Mixed_V1(")
            self.assertLess(body.index("return kernel::KernelError::InvalidSize;"), handler)
            self.assertLess(body.index("return kernel::KernelError::NoCurrentThread;"), handler)
            self.assertGreater(body.index("; error) return error;", handler), handler)

    def test_generated_stubs_compile_as_c_and_cxx(self):
        compilers = [(name, lang, std) for name, lang, std in
                     (("cc", "c", "gnu2x"), ("c++", "c++", "c++17"))
                     if shutil.which(name)]
        if not compilers:
            self.skipTest("no host C or C++ compiler")
        idl_dir = ABI / "IDL"
        real = parse_idl((idl_dir / "syscalls.txt").read_text(), base_dir=str(idl_dir))
        resolve_aliases(real)
        synthetic = parse_idl(self.IDL + "syscall V1 TEST Empty [4] { };\n")
        for label, module in (("syscalls.txt", real), ("synthetic", synthetic)):
            with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
                root = Path(directory)
                headers = root / "undos/syscalls"
                headers.mkdir(parents=True)
                generate_headers(module, str(headers))
                # Host mode avoids the i386-only "int 0x80" register constraints.
                generate_userspace(module, str(root), host=True)
                for compiler, language, standard in compilers:
                    with self.subTest(module=label, compiler=compiler):
                        result = subprocess.run(
                            [compiler, "-x", language, f"-std={standard}",
                             "-Wall", "-Wextra", "-Wmissing-field-initializers",
                             "-Wmissing-braces", "-Werror", "-ffreestanding", "-fsyntax-only",
                             f"-I{root}", f"-I{ABI / 'include'}", "-"],
                            input="#include <userspace.h>\n", text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                        self.assertEqual(0, result.returncode, result.stdout)

    def test_pre_c23_zero_form_compiles_as_strict_c11(self):
        # The full header needs C23 (generated constexpr), so only the "{0}"
        # macro branch is checked here, on struct-, array- and scalar-first wires.
        if not shutil.which("cc"):
            self.skipTest("no host C compiler")
        with tempfile.TemporaryDirectory(prefix="undos-idl-") as directory:
            generate_userspace(parse_idl(self.IDL), directory)
            wrapper = (Path(directory) / "userspace.h").read_text()
        start = wrapper.index("#ifndef UD_WIRE_ZERO")
        macro = wrapper[start:wrapper.index("#endif\n#endif\n", start) + len("#endif\n#endif\n")]
        source = macro + """
#include <stdint.h>
struct Pair { uint32_t a; uint32_t b; };
struct StructFirst { struct Pair pair; uint32_t flag; };
struct ArrayFirst { uint32_t fixed[4]; uint32_t count; };
struct ScalarFirst { uint32_t value; struct Pair pair; uint32_t values[2]; };
uint32_t probe(void) {
    struct StructFirst s = UD_WIRE_ZERO;
    struct ArrayFirst a = UD_WIRE_ZERO;
    struct ScalarFirst v = UD_WIRE_ZERO;
    return s.pair.a + a.fixed[0] + v.values[1];
}
"""
        result = subprocess.run(
            ["cc", "-x", "c", "-std=c11", "-pedantic-errors", "-Wall", "-Wextra",
             "-Wmissing-field-initializers", "-Wmissing-braces", "-Werror",
             "-ffreestanding", "-fsyntax-only", "-"],
            input=source, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertNotIn("{}", macro.split("#else")[1])


class ReleaseArchiveTests(unittest.TestCase):
    def test_release_archives_contain_matching_generated_and_shared_sources(self):
        with tempfile.TemporaryDirectory(prefix="undos-abi-release-test-") as directory:
            root = Path(directory)
            output = root / "dist"
            generate = [sys.executable, str(ABI / "tools/create-syscalls.py"),
                        str(ABI / "IDL/syscalls.txt"),
                        str(root / "generated/include/undos/syscalls"),
                        str(root / "generated/include"),
                        str(root / "generated/kernel/syscalls")]
            subprocess.run(generate, check=True, stdout=subprocess.DEVNULL)
            package = [sys.executable, str(ABI / "tools/package-release.py"),
                       str(output), "--version", "v-test", "--revision", "test-revision"]
            subprocess.run(package, check=True, stdout=subprocess.DEVNULL)

            common = {
                path.relative_to(ABI).as_posix(): path.read_bytes()
                for directory in (ABI / "include", ABI / "IDL")
                for path in directory.rglob("*")
                if path.is_file() and path.suffix in (".h", ".hpp", ".txt")
            }
            common.update({
                path.relative_to(root / "generated").as_posix(): path.read_bytes()
                for path in (root / "generated/include/undos/syscalls").glob("*.h")
            })
            common["src/font_resource.cpp"] = (ABI / "src/font_resource.cpp").read_bytes()

            userspace = dict(common)
            userspace.pop("include/undos/abi_note.hpp")
            userspace["include/userspace.h"] = (root / "generated/include/userspace.h").read_bytes()
            userspace["src/abi_note.S"] = (ABI / "abi_note.S").read_bytes()
            kernel = dict(common)
            kernel.update({
                path.relative_to(root / "generated").as_posix(): path.read_bytes()
                for path in (root / "generated/kernel/syscalls").iterdir()
                if path.is_file()
            })

            original = {}
            for target, expected in (("userspace", userspace), ("kernel", kernel)):
                archive_path = output / f"undos-abi-{target}.zip"
                original[target] = archive_path.read_bytes()
                with ZipFile(archive_path) as archive:
                    self.assertEqual(len(archive.namelist()), len(set(archive.namelist())))
                    self.assertEqual(set(archive.namelist()), set(expected) | {"abi-package.json"})
                    self.assertEqual(json.loads(archive.read("abi-package.json")), {
                        "schema_version": 1, "target": target,
                        "version": "v-test", "revision": "test-revision",
                    })
                    for name, contents in expected.items():
                        self.assertEqual(archive.read(name), contents, name)
            subprocess.run(package, check=True, stdout=subprocess.DEVNULL)
            for target in original:
                self.assertEqual((output / f"undos-abi-{target}.zip").read_bytes(), original[target])


if __name__ == "__main__":
    unittest.main()
