#!/usr/bin/env bash
# Build every release artifact into the current directory and check each one.
#
# release.yml runs this before it publishes; ci.yml runs it on every pull request, on the same
# runner label. The release job can only be watched after a merge, and a merge moves `v1` for
# every consumer, so the build half lives here where a pull request can exercise it.
#
# Needs a macOS arm64 host: the darwin binary is built natively, the two Linux ones through
# the zig toolchain.
set -euo pipefail

bazel build //:tbzl-setup
cp bazel-bin/tbzl-setup tbzl-setup-darwin-arm64

bazel build --platforms=//tools/platforms:linux_amd64 //:tbzl-setup
cp bazel-bin/tbzl-setup tbzl-setup-linux-amd64

bazel build --platforms=//tools/platforms:linux_arm64 //:tbzl-setup
cp bazel-bin/tbzl-setup tbzl-setup-linux-arm64

chmod 0755 tbzl-setup-*

# ⛔ ASSERT THE CROSS-COMPILE ACTUALLY CROSSED. A zig toolchain that silently fell back to the
# host would publish a darwin binary under the linux-amd64 NAME. It installs fine and fails at
# exec with "cannot execute binary file", which reads as a corrupt download.
file tbzl-setup-linux-amd64 | grep -q 'ELF 64-bit.*x86-64' \
  || { echo "::error::linux-amd64 artifact is not an x86-64 ELF"; exit 1; }
file tbzl-setup-linux-arm64 | grep -q 'ELF 64-bit.*ARM aarch64' \
  || { echo "::error::linux-arm64 artifact is not an aarch64 ELF"; exit 1; }
file tbzl-setup-darwin-arm64 | grep -q 'Mach-O.*arm64' \
  || { echo "::error::darwin artifact is not an arm64 Mach-O"; exit 1; }

# ⛔ AND THAT THE DARWIN BINARY IS BUILT FOR THE macOS .bazelrc NAMES, NOT THE RUNNER'S.
# Without `--macos_minimum_os` the linker stamps the SDK version of whatever Xcode the runner
# carries: the releases built on macos-14 are stamped `minos 14.5`. Moving the runner would
# have raised that floor for every Mac that installs the Action, with nothing in the build
# saying so.
want=$(sed -n 's/^build:macos --macos_minimum_os=//p' .bazelrc)
[ -n "$want" ] || { echo "::error::.bazelrc sets no --macos_minimum_os"; exit 1; }
got=$(otool -l tbzl-setup-darwin-arm64 | awk '/LC_BUILD_VERSION/ { f = 1 } f && $1 == "minos" { print $2; exit }')
[ "$got" = "$want" ] \
  || { echo "::error::darwin artifact is stamped minos '${got}', but .bazelrc says ${want}"; exit 1; }
echo "darwin artifact: minos ${got}"

# ⭐ THE BUILD PROFILES SHIP AS RELEASE ASSETS, WHICH IS THE WHOLE DELIVERY MECHANISM.
# docs/autoconfigure.md is explicit that the profile must NOT be a service: `setup-tbzl` fails
# loud by design, so a config service being down would not degrade builds — it would STOP EVERY
# BUILD ON THE PLANE. A profile is a small immutable per-version document; it is an ARTEFACT,
# not a query.
#
# ⛔ AND SERVING IT FROM `main` WOULD BE WORSE THAN A SERVICE. A raw.githubusercontent URL on a
# branch is MUTABLE: editing the file silently changes every consumer's build flags with no
# version to attribute the change to, which is exactly the "versioned, not per-build adaptive"
# constraint that document sets. Pinned to an immutable tag, a recommendation change is a
# deliberate bump.
cp tests/fixtures/tbzl-*.json .
shasum -a 256 tbzl-setup-* tbzl-*.json > tbzl-setup-sha256.txt
cat tbzl-setup-sha256.txt
