#!/usr/bin/env python3
# Generate the merged compile_commands.json that sourcekit-lsp consumes to drive the
# SwiftCompilerSources (.swift) files, from the ninja WMO build commands.
#
# Run it via `dobuild.sh lsp` (inside `nix develop .#full`, so SWIFT_GCC_TOOLCHAIN /
# SWIFT_GLIBC_SYSROOT are set). It must be re-run after any build that regenerates the
# ninja compile database, otherwise completion/goto-def on SwiftCompilerSources break.
#
# What it does per SwiftCompilerSources module compile command found in build.ninja:
#  * rewrite argv0 -> the absolute toolchain swiftc (sourcekit-lsp resolves the per-file
#    toolchain from argv0; a bare "swiftc" gives "Failed to determine toolchain").
#  * prepend `-I <scs-index-scratch>` so sourcekitd loads our 6.5 SCS .swiftmodules, not
#    the bootstrap (5.10.1) ones in the build tree (which our 6.5 sourcekitd can't load).
#  * inject the NixOS libc/libstdc++ flags (see NIX_CC_FLAGS below).
#  * append `-index-store-path <scs-index-store>` so the compilation-DB build server finds
#    the prebuilt index (enables cross-file goto-def / find-references).
# Then merge with the pristine ninja C++ compile_commands.json.
import json, re, shlex, os, sys

if len(sys.argv) < 2:
    sys.exit("usage: gen_compile_db.py <build-dir>  (e.g. .../build/Ninja-RelWithDebInfoAssert+swift-DebugAssert)")
B = os.path.abspath(sys.argv[1])
NINJA = B + "/swift-linux-x86_64/build.ninja"

# NixOS: the ninja compile commands carry NO libc/libstdc++ include paths; the ninja build
# relies on the nix clang WRAPPER injecting them via CCC_OVERRIDE_OPTIONS at runtime.
# sourcekit-lsp drives the plain toolchain swiftc (no wrapper), whose embedded clang then
# can't find <assert.h>/<stdio.h> building the C++-interop bridging modules (BasicBridging/
# ASTBridging/OptimizerBridging) -> module build fails -> no completion + endless retries
# (CPU/fan). Inject the same flags dobuild/gen_index use (from the dev-shell env).
GCC = os.environ.get("SWIFT_GCC_TOOLCHAIN", "")
SYSROOT = os.environ.get("SWIFT_GLIBC_SYSROOT", "")
if not GCC or not SYSROOT:
    sys.exit("error: SWIFT_GCC_TOOLCHAIN / SWIFT_GLIBC_SYSROOT unset — run inside `nix develop .#full`")
NIX_CC_FLAGS = ["-Xcc", "--gcc-toolchain=" + GCC, "-Xcc", "--sysroot=" + SYSROOT]

entries = []
mods = files = 0
with open(NINJA) as f:
    for line in f:
        line = line.strip()
        m = re.search(r'(swiftc -c -o \S*SwiftCompilerSources/([A-Za-z0-9_]+)\.object\b.*)', line)
        if not m:
            continue
        cmd = m.group(1).split(' && ')[0]  # ninja may append '&& <postcmd>'
        try:
            args = shlex.split(cmd)
        except ValueError:
            args = cmd.split()
        if args and args[0] == "swiftc":
            args[0] = B + "/toolchain-linux-x86_64/usr/bin/swiftc"
        args = [args[0], "-I", B + "/scs-index-scratch"] + NIX_CC_FLAGS + args[1:]
        if "-index-store-path" not in args:
            args += ["-index-store-path", B + "/scs-index-store"]
        swifts = [a for a in args if a.endswith('.swift')]
        if not swifts:
            continue
        mods += 1
        for sf in swifts:
            files += 1
            entries.append({"directory": B + "/swift-linux-x86_64", "file": sf, "arguments": args})

# Merge with the PRISTINE ninja C++ DB (NOT the root symlink -> merged file, which would
# re-merge our own SCS entries every run, duplicating them + shadowing the fresh copy).
root_cc = B + "/swift-linux-x86_64/compile_commands.json"
existing = []
try:
    with open(root_cc) as f:
        existing = json.load(f)
except Exception as e:
    print("warn: no existing cc:", e)
merged = existing + entries
out = B + "/merged-compile-commands.json"
with open(out, "w") as f:
    json.dump(merged, f)
print(f"modules={mods} scs_files={files} existing={len(existing)} total={len(merged)}")
print("wrote", out)
if not any("--gcc-toolchain=" in a for e in entries for a in e["arguments"]):
    sys.exit("error: NixOS cc flags not injected — refusing (LSP would break)")
