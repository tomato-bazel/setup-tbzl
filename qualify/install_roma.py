#!/usr/bin/env python3
"""Download and verify one published Roma release archive.

This is the same check `roma/action.yml` performs, as a script that the reusable qualification
workflow and the Kubernetes sandbox builder both call: the archive must match the pinned SHA-256,
and its BUILD-INFO must name the pinned version, source commit, and platform.

The token is read from a file and handed only to the `gh` subprocess. It is never printed,
never placed on a command line, and never exported to the caller.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import platform
import re
import subprocess
import sys
import tarfile
import tempfile

PLATFORMS = {("Linux", "x86_64"): "linux-amd64", ("Linux", "aarch64"): "linux-arm64",
             ("Darwin", "x86_64"): "darwin-amd64", ("Darwin", "arm64"): "darwin-arm64"}


def fail(message: str) -> None:
    raise SystemExit(f"install_roma: {message}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--dest", required=True, help="directory to receive roma and BUILD-INFO")
    parser.add_argument("--repository", default="tomato-bazel/roma")
    args = parser.parse_args()

    if not re.fullmatch(r"v[0-9][A-Za-z0-9._+-]*", args.version):
        fail("version must be an exact release tag")
    if not re.fullmatch(r"[0-9a-f]{40}", args.source):
        fail("source must be a full commit SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
        fail("sha256 must be 64 hex digits")
    target = PLATFORMS.get((platform.system(), platform.machine()))
    if not target:
        fail(f"unsupported platform {platform.system()}/{platform.machine()}")
    token = pathlib.Path(args.token_file).read_text().strip()
    if not token:
        fail("the token file is empty")

    archive = f"roma-{args.version}-{target}.tar.gz"
    dest = pathlib.Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_TOKEN"))}
        env["GH_TOKEN"] = token
        result = subprocess.run(["gh", "release", "download", args.version, "--repo", args.repository,
                                 "--pattern", archive, "--dir", tmp], env=env,
                                capture_output=True, text=True)
        del env
        if result.returncode != 0:
            fail(f"cannot download {archive}; check the version and the token's access "
                 f"({result.stderr.strip().splitlines()[-1] if result.stderr.strip() else 'no detail'})")
        path = pathlib.Path(tmp) / archive
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != args.sha256:
            fail(f"checksum mismatch for {archive}: got {digest}")
        with tarfile.open(path) as tar:
            members = {m.name: m for m in tar.getmembers()}
            for name in ("roma", "BUILD-INFO"):
                member = members.get(name) or members.get(f"./{name}")
                if member is None or not member.isfile():
                    fail(f"{archive} has no regular file {name}")
                with tar.extractfile(member) as source, open(dest / name, "wb") as out:
                    out.write(source.read())
    (dest / "roma").chmod(0o755)
    info = (dest / "BUILD-INFO").read_text().splitlines()
    for expected in (f"version={args.version}", f"source={args.source}", f"platform={target}"):
        if expected not in info:
            fail(f"BUILD-INFO does not contain {expected}")
    print(f"installed {archive} ({args.sha256}) to {dest / 'roma'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
