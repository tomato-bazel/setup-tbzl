"""Tests for the shared qualification lanes, using fake roma and bazel executables.

Run with: python3 -m unittest discover -s qualify/tests -v
"""

from __future__ import annotations

import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

QUALIFY = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUALIFY))
import compare  # noqa: E402
import lane  # noqa: E402
import spec as specmod  # noqa: E402

FAKE_ROMA = """#!/bin/bash
set -eu
case "$1" in
  --version) echo "roma 0.0.0-fake" ;;
  modules)
    while [ "$#" -gt 0 ]; do
      if [ "$1" = --out ]; then mkdir -p "$2/external"; fi
      shift
    done ;;
  build)
    patterns=0
    for arg in "$@"; do
      if [ "$arg" = //fail:probe ]; then echo "ERROR: probe failed as designed"; exit 1; fi
      if [ "$arg" = "${FAKE_FAIL_TARGET:-}" ]; then echo "ERROR: $arg failed"; exit 1; fi
      case "$arg" in //*) patterns=$((patterns + 1)) ;; esac
    done
    # Like Roma alpha.6, which takes a single TARGET.
    if [ -n "${FAKE_ONE_TARGET:-}" ] && [ "$patterns" -gt 1 ]; then
      echo "error: unexpected argument found"; exit 2
    fi
    mkdir -p roma-out/bin/out
    printf '%s\\n' "$FAKE_CONTENT" > roma-out/bin/out/a.txt ;;
  test)
    if [ -n "${FAKE_TEST_FAIL:-}" ]; then echo "ERROR: //:t failed"; exit 3; fi ;;
esac
"""

FAKE_BAZEL = """#!/bin/bash
set -eu
# Like the real client, --version is accepted only as the sole argument; after any other
# startup option it is an unknown startup option.
[ "$#" -eq 1 ] && [ "$1" = --version ] && { echo "bazel 9.1.0"; exit 0; }
while [ "$#" -gt 0 ] && [ "${1#--}" != "$1" ]; do
  [ "$1" = --version ] && { echo "Unknown startup option: '--version'." >&2; exit 2; }
  shift
done
cmd=${1:-version}
shift || true
case "$cmd" in
  version) echo "bazel 9.1.0" ;;
  build)
    if grep -qs stale MODULE.bazel.lock; then
      echo "ERROR: Failed to fetch registry file x/source.json: Checksum was 1 but wanted 2"; exit 1
    fi
    for arg in "$@"; do
      if [ "$arg" = //fail:probe ]; then echo "ERROR: probe failed as designed"; exit 1; fi
    done
    mkdir -p bazel-out/bin/out
    printf '%s\\n' "${BAZEL_CONTENT:-$FAKE_CONTENT}" > bazel-out/bin/out/a.txt ;;
  test)
    if [ -n "${FAKE_TEST_FAIL:-}" ]; then echo "ERROR: //:t failed"; exit 3; fi ;;
  shutdown) ;;
  info) echo "$PWD/bazel-out/bin" ;;
esac
"""


def executable(path: pathlib.Path, text: str) -> str:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class FirstErrorTest(unittest.TestCase):
    def check(self, body: str, expected: str):
        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "bazel.log"
            log.write_text("==> [bazel] build: bazel build //...\nok\n"
                           "==> [bazel] version: bazel --nosystem_rc version\n" + body +
                           "\n==> [bazel] result: fail (failed step: version)\n")
            error, tail = lane.first_error(log, "version")
            self.assertEqual(error, expected)
            self.assertTrue(tail[0].startswith("==> [bazel] version"))

    def test_fatal_client_line(self):
        self.check("Downloading bazel\n[FATAL 15:27:17.434 blaze.cc:1255] Unknown startup option: '--version'.\n"
                   "  For more info, run 'bazel help startup_options'.",
                   "[FATAL 15:27:17.434 blaze.cc:1255] Unknown startup option: '--version'.")

    def test_falls_back_to_last_line(self):
        self.check("starting\nsomething went sideways", "something went sideways")


class SpecTest(unittest.TestCase):
    def test_defaults(self):
        spec = specmod.normalize({"repository": "tomato-bazel/rules_x"})
        self.assertEqual(spec["build"]["targets"], ["//..."])
        self.assertEqual(spec["roma"]["jobs"], 2)
        self.assertTrue(spec["roma"]["resolve_native_modules"])
        self.assertFalse(spec["roma"]["one_pattern_per_command"])
        with self.assertRaises(specmod.SpecError):
            specmod.normalize({"repository": "tomato-bazel/x", "build": {"targets": ["//...", "-//x:y"]},
                               "roma": {"one_pattern_per_command": True}})
        self.assertEqual(spec["sandbox"]["roma_memory"], "32Gi")
        self.assertEqual(spec["java"], "21")

    def test_rejects_credentials_and_unknown_fields(self):
        with self.assertRaises(specmod.SpecError):
            specmod.normalize({"repository": "tomato-bazel/x", "env": {"GH_TOKEN": "x"}})
        with self.assertRaises(specmod.SpecError):
            specmod.normalize({"repository": "tomato-bazel/x", "surprise": 1})
        with self.assertRaises(specmod.SpecError):
            specmod.normalize({"repository": "tomato-bazel/x", "products": ["../escape"]})
        with self.assertRaises(specmod.SpecError):
            specmod.normalize({"repository": "tomato-bazel/x", "workspace": "/abs"})


class LaneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        subprocess.run(["git", "init", "-q", str(self.src)], check=True)
        (self.src / "MODULE.bazel").write_text("module(name = 'x')\n")
        (self.src / ".bazelversion").write_text("9.1.0\n")
        subprocess.run(["git", "-C", str(self.src), "-c", "user.email=t@example.com", "-c", "user.name=t",
                        "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.src), "-c", "user.email=t@example.com", "-c", "user.name=t",
                        "commit", "-qm", "x"], check=True)
        tools = self.root / "tools"
        tools.mkdir()
        self.roma = executable(tools / "roma", FAKE_ROMA)
        self.bazel = executable(tools / "bazel", FAKE_BAZEL)

    def tearDown(self):
        self.tmp.cleanup()

    def write_spec(self, **overrides) -> str:
        raw = {"repository": "tomato-bazel/rules_x", "products": ["out/a.txt"],
               "env": {"FAKE_CONTENT": "same"}, "java": None}
        raw.update(overrides)
        path = self.root / "spec.json"
        path.write_text(json.dumps(raw))
        return str(path)

    def lane(self, name: str, spec: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        args = [sys.executable, str(QUALIFY / "lane.py"), name, "--spec", spec, "--src", str(self.src),
                "--work", str(self.root / "work" / name), "--out", str(self.root / "out" / name)]
        args += ["--roma", self.roma] if name == "roma" else ["--bazel", self.bazel]
        env = dict(os.environ, **(extra_env or {}))
        return subprocess.run(args, capture_output=True, text=True, env=env)

    def result(self, name: str) -> dict:
        return json.loads((self.root / "out" / name / "result.json").read_text())

    def verdict(self, spec: str) -> dict:
        summary, _ = compare.compare(specmod.load(spec), self.root / "out" / "roma", self.root / "out" / "bazel")
        return summary

    def test_identical_products_pass(self):
        spec = self.write_spec()
        self.assertEqual(self.lane("roma", spec).returncode, 0, self.result("roma"))
        self.assertEqual(self.lane("bazel", spec).returncode, 0, self.result("bazel"))
        summary = self.verdict(spec)
        self.assertEqual(summary["verdict"], "pass")
        self.assertEqual(summary["parity"], "identical")
        self.assertEqual(summary["identical_products"], 1)
        steps = [s["name"] for s in self.result("roma")["steps"]]
        self.assertEqual(steps, ["version", "modules", "build", "test"])

    def test_bazel_version_comes_from_spec_or_checkout(self):
        self.lane("bazel", self.write_spec())
        self.assertEqual(self.result("bazel")["tool"]["version"], "9.1.0")
        self.assertEqual(self.result("bazel")["tool"]["version_source"], ".bazelversion")
        self.lane("bazel", self.write_spec(bazel={"version": "9.3.3"}))
        self.assertEqual(self.result("bazel")["tool"]["version_source"], "spec")
        (self.src / ".bazelversion").unlink()
        self.assertNotEqual(self.lane("bazel", self.write_spec()).returncode, 0)
        self.assertEqual(self.result("bazel")["status"], "error")
        self.assertIn("set bazel.version", self.result("bazel")["first_error"])

    def test_stale_lockfile_fails_unless_dropped(self):
        (self.src / "MODULE.bazel.lock").write_text("stale registry hashes\n")
        self.assertNotEqual(self.lane("bazel", self.write_spec()).returncode, 0)
        self.assertEqual(self.result("bazel")["failed_step"], "build")
        self.assertIn("Checksum was", self.result("bazel")["first_error"])
        self.assertEqual(self.lane("bazel", self.write_spec(bazel={"drop_lockfile": True})).returncode, 0)
        steps = [s["name"] for s in self.result("bazel")["steps"]]
        self.assertEqual(steps[:3], ["version", "drop-lockfile", "build"])
        self.assertFalse((self.src / "MODULE.bazel.lock").exists())

    def test_different_bytes_fail_parity(self):
        spec = self.write_spec(bazel={"env": {"BAZEL_CONTENT": "other"}})
        self.lane("roma", spec)
        self.lane("bazel", spec)
        summary = self.verdict(spec)
        self.assertEqual(summary["verdict"], "parity-fail")
        self.assertEqual(summary["different"], ["out/a.txt"])

    def test_failed_test_is_recorded_with_first_error(self):
        spec = self.write_spec(roma={"env": {"FAKE_TEST_FAIL": "1"}})
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        result = self.result("roma")
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["failed_step"], "test")
        self.assertIn("//:t failed", result["first_error"])
        self.lane("bazel", spec)
        self.assertEqual(self.verdict(spec)["verdict"], "roma-fail")

    def test_a_failure_in_both_lanes_is_both_fail(self):
        spec = self.write_spec(roma={"env": {"FAKE_TEST_FAIL": "1"}}, bazel={"env": {"FAKE_TEST_FAIL": "1"}})
        self.lane("roma", spec)
        self.lane("bazel", spec)
        summary = self.verdict(spec)
        self.assertEqual(summary["verdict"], "both-fail")
        self.assertEqual(summary["bazel"]["failed_step"], "test")

    def test_a_failure_in_bazel_alone_is_bazel_fail(self):
        spec = self.write_spec(bazel={"env": {"FAKE_TEST_FAIL": "1"}})
        self.lane("roma", spec)
        self.lane("bazel", spec)
        self.assertEqual(self.verdict(spec)["verdict"], "bazel-fail")

    def test_different_commits_outrank_lane_failures(self):
        spec = self.write_spec(roma={"env": {"FAKE_TEST_FAIL": "1"}})
        self.lane("roma", spec)
        self.lane("bazel", spec)
        result = self.root / "out" / "bazel" / "result.json"
        data = json.loads(result.read_text())
        data["commit"] = "0" * 40
        result.write_text(json.dumps(data))
        self.assertEqual(self.verdict(spec)["verdict"], "commit-mismatch")

    def test_one_pattern_per_command_runs_each_pattern_alone(self):
        targets = {"build": {"targets": ["//a/...", "//b/..."]}, "test": {"targets": ["//a:t", "//b:t"]}}
        spec = self.write_spec(**targets, roma={"env": {"FAKE_ONE_TARGET": "1"}})
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        self.assertIn("unexpected argument", self.result("roma")["first_error"])
        spec = self.write_spec(**targets, roma={"env": {"FAKE_ONE_TARGET": "1"},
                                                "one_pattern_per_command": True})
        self.assertEqual(self.lane("roma", spec).returncode, 0, self.result("roma"))
        steps = [s["name"] for s in self.result("roma")["steps"]]
        self.assertEqual(steps, ["version", "modules", "build //a/...", "build //b/...",
                                 "test //a:t", "test //b:t"])

    def test_one_pattern_per_command_stops_at_the_first_failure(self):
        spec = self.write_spec(build={"targets": ["//a/...", "//b/...", "//c/..."]},
                               roma={"env": {"FAKE_FAIL_TARGET": "//b/..."}, "one_pattern_per_command": True})
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        result = self.result("roma")
        self.assertEqual(result["failed_step"], "build //b/...")
        self.assertEqual(result["first_error"], "ERROR: //b/... failed")
        self.assertEqual([s["name"] for s in result["steps"]], ["version", "modules", "build //a/...", "build //b/..."])

    def test_expected_failure_probe(self):
        spec = self.write_spec(expect_failure=[{"target": "//fail:probe", "contains": ["as designed"]}])
        self.assertEqual(self.lane("roma", spec).returncode, 0, self.result("roma"))
        spec = self.write_spec(expect_failure=[{"target": "//fail:probe", "contains": ["another reason"]}])
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        self.assertEqual(self.result("roma")["failed_step"], "expect-failure-0")

    def test_missing_product_fails(self):
        spec = self.write_spec(products=["out/a.txt", "out/never.txt"])
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        result = self.result("roma")
        self.assertEqual(result["failed_step"], "products")
        self.assertEqual(result["products"]["missing"], ["out/never.txt"])

    def test_bazel_on_roma_path_is_rejected(self):
        spec = self.write_spec(roma={"path": [str(pathlib.Path(self.bazel).parent)]})
        self.assertEqual(self.lane("roma", spec).returncode, 1)
        self.assertEqual(self.result("roma")["status"], "error")
        self.assertIn("Bazel must be absent", self.result("roma")["first_error"])

    def test_lane_budget_kills_a_hung_step(self):
        hang = executable(pathlib.Path(self.roma).parent / "hang", "#!/bin/bash\nsleep 60\n")
        spec = self.write_spec()
        args = [sys.executable, str(QUALIFY / "lane.py"), "roma", "--spec", spec, "--src", str(self.src),
                "--work", str(self.root / "work" / "roma"), "--out", str(self.root / "out" / "roma"),
                "--roma", hang, "--timeout", "2"]
        completed = subprocess.run(args, capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(self.result("roma")["status"], "timeout")

    def test_killed_lane_is_reported(self):
        spec = self.write_spec()
        self.lane("bazel", spec)
        killed = self.root / "out" / "roma"
        killed.mkdir(parents=True)
        (killed / "killed.json").write_text(json.dumps({"reason": "OOMKilled", "exit_code": 137}))
        summary = self.verdict(spec)
        self.assertEqual(summary["verdict"], "roma-fail")
        self.assertEqual(summary["roma"]["status"], "killed")
        self.assertEqual(summary["roma"]["first_error"], "OOMKilled")



if __name__ == "__main__":
    unittest.main()
