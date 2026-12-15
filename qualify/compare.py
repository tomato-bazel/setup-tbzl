#!/usr/bin/env python3
"""Compare a Roma lane with its Bazel lane and write one verdict.

Inputs are the two lane output directories written by `lane.py`. A lane that never wrote
`result.json` may instead carry `killed.json` (the sandbox driver writes it when Kubernetes
kills a lane container, for example for memory). The verdict is `pass` only when both lanes
passed at the same commit and every declared product is byte-identical.

Otherwise the first of these that holds names the verdict:
- `commit-mismatch`: the lanes recorded different commits, so neither result says anything
  about the other.
- `both-fail`: both lanes failed. Bazel fails too, so the commit or the spec is at fault
  until the Roma failure is shown to differ.
- `bazel-fail`: only the Bazel lane failed.
- `roma-fail`: only the Roma lane failed.
- `commit-mismatch`: both lanes passed, but one recorded no commit.
- `parity-fail`: a declared product differs or is missing.
"""

from __future__ import annotations

import argparse
import difflib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import spec as specmod  # noqa: E402


def read_lane(path: pathlib.Path, name: str) -> dict:
    result = path / "result.json"
    killed = path / "killed.json"
    if result.exists():
        return json.loads(result.read_text())
    if killed.exists():
        data = json.loads(killed.read_text())
        return {"lane": name, "status": "killed", "failed_step": data.get("step"),
                "first_error": data.get("reason"), "commit": None,
                "memory_peak_bytes": data.get("memory_limit_bytes"),
                "products": {"missing": None}, "seconds": data.get("seconds")}
    return {"lane": name, "status": "missing", "failed_step": None,
            "first_error": "the lane wrote no result", "commit": None, "products": {"missing": None}}


def manifest(path: pathlib.Path) -> dict[str, str]:
    entries = {}
    file = path / "artifacts.sha256"
    if file.exists():
        for line in file.read_text().splitlines():
            digest, _, product = line.partition("  ")
            if product:
                entries[product] = digest
    return entries


def compare(spec: dict, roma_dir: pathlib.Path, bazel_dir: pathlib.Path) -> tuple[dict, str]:
    roma = read_lane(roma_dir, "roma")
    bazel = read_lane(bazel_dir, "bazel")
    roma_hashes, bazel_hashes = manifest(roma_dir), manifest(bazel_dir)
    declared = spec["products"]
    different = [p for p in declared
                 if p in roma_hashes and p in bazel_hashes and roma_hashes[p] != bazel_hashes[p]]
    incomplete = [p for p in declared if p not in roma_hashes or p not in bazel_hashes]

    if not declared:
        parity = "not-declared"
    elif different:
        parity = "different"
    elif incomplete:
        parity = "incomplete"
    else:
        parity = "identical"

    commits = {roma.get("commit"), bazel.get("commit")}
    recorded = None not in commits  # a killed or missing lane records no commit
    roma_passed, bazel_passed = roma["status"] == "pass", bazel["status"] == "pass"
    if recorded and len(commits) != 1:
        verdict = "commit-mismatch"
    elif not roma_passed and not bazel_passed:
        verdict = "both-fail"
    elif not bazel_passed:
        verdict = "bazel-fail"
    elif not roma_passed:
        verdict = "roma-fail"
    elif not recorded:
        verdict = "commit-mismatch"
    elif parity in ("different", "incomplete"):
        verdict = "parity-fail"
    else:
        verdict = "pass"

    bazel_text = "".join(f"{d}  {p}\n" for p, d in sorted(bazel_hashes.items()))
    roma_text = "".join(f"{d}  {p}\n" for p, d in sorted(roma_hashes.items()))
    diff = "".join(difflib.unified_diff(bazel_text.splitlines(True), roma_text.splitlines(True),
                                        "bazel/artifacts.sha256", "roma/artifacts.sha256"))

    def lane_summary(lane: dict) -> dict:
        return {key: lane.get(key) for key in
                ("status", "failed_step", "first_error", "seconds", "memory_peak_bytes", "commit")} | {
            "missing": (lane.get("products") or {}).get("missing"),
            "tool": {k: (lane.get("tool") or {}).get(k) for k in ("version", "source", "reported_version")},
        }

    summary = {
        "repository": spec["repository"],
        "workspace": spec["workspace"],
        "commit": roma.get("commit") if roma.get("commit") == bazel.get("commit") else None,
        "verdict": verdict,
        "parity": parity,
        "declared_products": len(declared),
        "identical_products": len([p for p in declared if p in roma_hashes
                                   and roma_hashes.get(p) == bazel_hashes.get(p)]),
        "different": different,
        "incomplete": incomplete,
        "roma": lane_summary(roma),
        "bazel": lane_summary(bazel),
    }
    return summary, diff


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--roma", required=True, help="Roma lane output directory")
    parser.add_argument("--bazel", required=True, help="Bazel lane output directory")
    parser.add_argument("--out", required=True, help="directory for summary.json and parity.diff")
    args = parser.parse_args()
    spec = specmod.load(args.spec)
    summary, diff = compare(spec, pathlib.Path(args.roma), pathlib.Path(args.bazel))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out / "parity.diff").write_text(diff)
    print(json.dumps(summary, indent=2))
    return 0 if summary["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
