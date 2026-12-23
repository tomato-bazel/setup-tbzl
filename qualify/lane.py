#!/usr/bin/env python3
"""Run one qualification lane, Roma or Bazel, against a consumer checkout.

The same script runs in GitHub Actions (the reusable `roma-qualification.yml` workflow)
and in the Kubernetes sandbox, which loads this directory, so a result from either place
means the same thing.

The lane never exits early on a build or test failure: it records every step it ran, the
first failing step, the declared products it found, and the container's peak memory in
`<out>/result.json`. Its exit status is 0 only when every step passed and every declared
product exists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import spec as specmod  # noqa: E402

DEFAULT_INPUT_ROOTS = "/usr/bin:/usr/lib:/usr/include:/usr/local/include"
ERROR_LINE = re.compile(r"(^|\b)(ERROR|error(\[E\d+\])?:|FAILED|Error:|panicked at|fatal:|\[FATAL\b)")
TAIL_LINES = 80


class Budget:
    """A wall-clock budget shared by every step of the lane."""

    def __init__(self, seconds: int | None):
        self.deadline = None if not seconds else time.monotonic() + seconds

    def remaining(self) -> float | None:
        if self.deadline is None:
            return None
        return max(0.0, self.deadline - time.monotonic())


class Lane:
    def __init__(self, name: str, out: pathlib.Path, budget: Budget):
        self.name = name
        self.out = out
        self.budget = budget
        self.log_path = out / f"{name}.log"
        self.steps: list[dict] = []
        self.failed_step: str | None = None
        self.timed_out = False

    def run(self, step: str, argv: list[str], *, cwd: pathlib.Path, env: dict[str, str],
            expect_failure: bool = False, capture: bool = False) -> tuple[int, str]:
        """Run one step, tee its output to the lane log and stdout, and record it."""
        started = time.monotonic()
        header = f"\n==> [{self.name}] {step}: {' '.join(argv)}\n"
        sys.stdout.write(header)
        sys.stdout.flush()
        captured: list[str] = []
        with open(self.log_path, "a", encoding="utf-8", errors="replace") as log:
            log.write(header)
            log.flush()
            remaining = self.budget.remaining()
            if remaining is not None and remaining <= 0:
                code, timed_out = 124, True
                log.write("lane budget exhausted before this step started\n")
            else:
                proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, start_new_session=True)
                expired = threading.Event()

                def kill_on_deadline() -> None:
                    expired.set()
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

                # A step that hangs silently never yields a line, so the deadline cannot be
                # checked from the read loop; a timer kills the whole process group instead.
                timer = threading.Timer(remaining, kill_on_deadline) if remaining else None
                if timer:
                    timer.daemon = True
                    timer.start()
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace")
                    log.write(line)
                    sys.stdout.write(line)
                    if capture:
                        captured.append(line)
                code = proc.wait()
                if timer:
                    timer.cancel()
                timed_out = expired.is_set()
                if timed_out:
                    code = 124
                    log.write("lane budget exhausted; step killed\n")
            sys.stdout.flush()
        seconds = round(time.monotonic() - started, 1)
        ok = (code != 0) if expect_failure else (code == 0)
        self.steps.append({"name": step, "argv": argv, "exit": code, "seconds": seconds,
                           "expect_failure": expect_failure, "ok": ok and not timed_out})
        if timed_out:
            self.timed_out = True
        if not (ok and not timed_out) and self.failed_step is None:
            self.failed_step = step
        return code, "".join(captured)


def first_error(log_path: pathlib.Path, step: str | None) -> tuple[str | None, list[str]]:
    """Return the first error-looking line of the failing step and that step's tail."""
    if step is None or not log_path.exists():
        return None, []
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = 0
    marker = f"] {step}: "
    for index, line in enumerate(lines):
        if line.startswith("==> [") and marker in line:
            start = index
    section = lines[start:]
    for index, line in enumerate(section):
        if index and line.startswith("==> ["):
            section = section[:index]
            break
    error = next((line.strip() for line in section[1:] if ERROR_LINE.search(line)), None)
    if error is None:
        # No recognizable error line: the step's last output line beats reporting nothing.
        error = next((line.strip() for line in reversed(section[1:])
                      if line.strip() and not line.startswith("==> [")), None)
    return error, section[-TAIL_LINES:]


def memory_peak() -> int | None:
    for path in ("/sys/fs/cgroup/memory.peak", "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"):
        try:
            return int(pathlib.Path(path).read_text().strip())
        except (OSError, ValueError):
            continue
    return None


def hash_products(root: pathlib.Path, products: list[str], out: pathlib.Path) -> tuple[int, list[str]]:
    present, missing = [], []
    for product in products:
        path = root / product
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            present.append(f"{digest}  {product}\n")
        else:
            missing.append(product)
    (out / "artifacts.sha256").write_text("".join(present))
    (out / "missing.txt").write_text("".join(f"{p}\n" for p in missing))
    return len(present), missing


def git_head(src: pathlib.Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def roma_lane(args, spec: dict, lane: Lane, work: pathlib.Path, ws: pathlib.Path) -> dict:
    roma = str(pathlib.Path(args.roma).resolve())
    tool: dict = {"executable": roma}
    if args.build_info:
        info = dict(line.split("=", 1) for line in
                    pathlib.Path(args.build_info).read_text().splitlines() if "=" in line)
        tool.update({k: info.get(k) for k in ("version", "source", "platform")})

    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    path_entries = [*spec["roma"]["path"]]
    if args.java_home:
        path_entries.append(str(pathlib.Path(args.java_home) / "bin"))
    path_entries += ["/usr/bin", "/bin"]
    isolated_path = ":".join(path_entries)
    for forbidden in ("bazel", "bazelisk"):
        found = shutil.which(forbidden, path=isolated_path)
        if found:
            raise SystemExit(f"Bazel must be absent from the Roma lane PATH; found {found}")

    env = {
        "HOME": str(home), "PATH": isolated_path, "LANG": "C.UTF-8",
        "TMPDIR": str(work / "tmp"),
        "ROMA_REPOSITORY_INPUT_ROOTS": spec["roma"]["input_roots"] or DEFAULT_INPUT_ROOTS,
    }
    (work / "tmp").mkdir(exist_ok=True)
    if args.java_home:
        env["JAVA_HOME"] = str(pathlib.Path(args.java_home).resolve())
    env.update(spec["env"])
    env.update(spec["roma"]["env"])
    if spec["roma"]["isolate_go_caches"]:
        go = work / "go"
        env.update({"GO_REPOSITORY_USE_HOST_CACHE": "1", "GOENV": "off",
                    "GOPATH": str(go / "path"), "GOCACHE": str(go / "build"),
                    "GOMODCACHE": str(go / "modules")})
        for key in ("GOPATH", "GOCACHE", "GOMODCACHE"):
            pathlib.Path(env[key]).mkdir(parents=True, exist_ok=True)

    code, version = lane.run("version", [roma, "--version"], cwd=ws, env=env, capture=True)
    tool["reported_version"] = version.strip() or None
    if code != 0:
        return tool

    fetched: list[str] = []
    if spec["roma"]["resolve_native_modules"]:
        state = work / "state"
        registries = [arg for registry in spec["registries"] for arg in ("--registry", registry)]
        code, _ = lane.run("modules", [roma, "modules", "--resolve", "--include-builtin",
                                       "--out", str(state), *registries], cwd=ws, env=env)
        if code != 0:
            return tool
        fetched = ["--fetched", str(state / "external")]

    jobs = [f"--jobs={spec['roma']['jobs']}"]
    build, test = spec["build"], spec["test"]
    # One command for all patterns, or, as in CI that runs Roma once per pattern, one command
    # per pattern in order, stopping at the first failure. Each such step names its pattern.
    per_pattern = spec["roma"]["one_pattern_per_command"]

    def commands(phase: str, targets: list[str]) -> list[tuple[str, list[str]]]:
        return [(f"{phase} {t}", [t]) for t in targets] if per_pattern else [(phase, targets)]

    code = 0
    for step, targets in commands("build", build["targets"]):
        code, _ = lane.run(step, [roma, "build", *fetched, *jobs, *build["flags"],
                                  *spec["roma"]["build_flags"], *targets], cwd=ws, env=env)
        if code != 0:
            break
    if code == 0 and test["targets"]:
        for step, targets in commands("test", test["targets"]):
            code, _ = lane.run(step, [roma, "test", *fetched, *jobs, *test["flags"],
                                      *spec["roma"]["test_flags"], *targets], cwd=ws, env=env)
            if code != 0:
                break
    for index, probe in enumerate(spec["expect_failure"]):
        _, output = lane.run(f"expect-failure-{index}",
                             [roma, "build", *fetched, *jobs, *build["flags"], probe["target"]],
                             cwd=ws, env=env, expect_failure=True, capture=True)
        check_probe(lane, index, probe, output)
    return tool


def bazel_lane(args, spec: dict, lane: Lane, work: pathlib.Path, ws: pathlib.Path) -> dict:
    bazel = args.bazel or shutil.which("bazel") or shutil.which("bazelisk")
    if not bazel:
        raise SystemExit("Bazel lane needs --bazel or bazel/bazelisk on PATH")
    home = work / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    version_file = ws / ".bazelversion"
    if spec["bazel"]["version"]:
        version, version_source = spec["bazel"]["version"], "spec"
    elif version_file.is_file() and version_file.read_text().strip():
        version, version_source = version_file.read_text().strip().splitlines()[0], ".bazelversion"
    else:
        raise SystemExit("set bazel.version in the spec: the checkout has no .bazelversion, and "
                         "repositories in this estate pin different Bazel releases")
    env.update({"HOME": str(home), "USE_BAZEL_VERSION": version, "LANG": "C.UTF-8"})
    if args.java_home:
        env["JAVA_HOME"] = str(pathlib.Path(args.java_home).resolve())
        env["PATH"] = f"{env['JAVA_HOME']}/bin:{env.get('PATH', '/usr/bin:/bin')}"
    env.update(spec["env"])
    env.update(spec["bazel"]["env"])
    startup = [bazel, "--nosystem_rc", "--nohome_rc", f"--output_user_root={work / 'root'}",
               *spec["bazel"]["startup_flags"]]
    common = [*(f"--registry={r}" for r in spec["registries"]),
              "--remote_cache=", "--remote_executor=", "--disk_cache=",
              f"--jobs={spec['bazel']['jobs']}"]
    tool: dict = {"executable": bazel, "version": version, "version_source": version_source}
    # `bazel --version` is accepted only as the client's sole argument; with startup options
    # it is "Unknown startup option". The version command honors them and starts the server
    # the build will use anyway.
    code, version = lane.run("version", [*startup, "version", "--gnu_format"], cwd=ws, env=env,
                             capture=True)
    tool["reported_version"] = version.strip().splitlines()[-1] if version.strip() else None
    if code != 0:
        return tool
    if spec["bazel"]["drop_lockfile"]:
        lane.run("drop-lockfile", ["rm", "-f", "--", "MODULE.bazel.lock"], cwd=ws, env=env)
    build = spec["build"]
    build_flags = [*common, *build["flags"], *spec["bazel"]["build_flags"]]
    code, _ = lane.run("build", [*startup, "build", *build_flags, *build["targets"]], cwd=ws, env=env)
    if code == 0 and spec["test"]["targets"]:
        test = spec["test"]
        lane.run("test", [*startup, "test", *common, "--test_output=errors", *test["flags"],
                          *spec["bazel"]["test_flags"], *test["targets"]], cwd=ws, env=env)
    for index, probe in enumerate(spec["expect_failure"]):
        _, output = lane.run(f"expect-failure-{index}",
                             [*startup, "build", *build_flags, probe["target"]],
                             cwd=ws, env=env, expect_failure=True, capture=True)
        check_probe(lane, index, probe, output)
    code, bin_dir = lane.run("bazel-bin", [*startup, "info", *build_flags, "bazel-bin"],
                             cwd=ws, env=env, capture=True)
    lines = bin_dir.strip().splitlines()
    tool["bin"] = lines[-1] if code == 0 and lines else None
    # Release the server's memory now rather than when the job's process tree is reaped.
    subprocess.run([*startup, "shutdown"], cwd=ws, env=env, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return tool


def check_probe(lane: Lane, index: int, probe: dict, output: str) -> None:
    missing = [needle for needle in probe.get("contains", []) if needle not in output]
    if missing:
        lane.steps[-1]["ok"] = False
        lane.steps[-1]["missing_text"] = missing
        if lane.failed_step is None:
            lane.failed_step = f"expect-failure-{index}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lane", choices=["roma", "bazel"])
    parser.add_argument("--spec", required=True)
    parser.add_argument("--src", required=True, help="consumer checkout root")
    parser.add_argument("--work", required=True, help="scratch directory for this lane")
    parser.add_argument("--out", required=True, help="directory for result.json and logs")
    parser.add_argument("--roma", help="verified Roma executable (Roma lane)")
    parser.add_argument("--build-info", help="BUILD-INFO beside the Roma executable")
    parser.add_argument("--bazel", help="bazel or bazelisk executable (Bazel lane)")
    parser.add_argument("--java-home")
    parser.add_argument("--timeout", type=int, default=0, help="lane budget in seconds")
    args = parser.parse_args()

    spec = specmod.load(args.spec)
    out = pathlib.Path(args.out)
    work = pathlib.Path(args.work)
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    src = pathlib.Path(args.src).resolve()
    ws = (src / spec["workspace"]).resolve()
    if ws != src and src not in ws.parents:
        raise SystemExit("spec workspace resolves outside the checkout")
    if args.lane == "roma" and not args.roma:
        raise SystemExit("the Roma lane needs --roma")

    (out / "started").write_text(str(int(time.time())))
    lane = Lane(args.lane, out, Budget(args.timeout))
    started = time.monotonic()
    error: str | None = None
    tool: dict = {}
    try:
        if args.lane == "roma":
            tool = roma_lane(args, spec, lane, work, ws)
            bin_root = ws / "roma-out" / "bin"
        else:
            tool = bazel_lane(args, spec, lane, work, ws)
            bin_root = pathlib.Path(tool["bin"]) if tool.get("bin") else ws / "bazel-bin"
    except SystemExit as exc:
        error = str(exc)
        bin_root = ws / "nonexistent"
    except Exception as exc:  # the result must still be written
        error = f"{type(exc).__name__}: {exc}"
        bin_root = ws / "nonexistent"

    present, missing = hash_products(bin_root, spec["products"], out)
    step_error, tail = first_error(lane.log_path, lane.failed_step)
    if tail:
        (out / "failure-tail.txt").write_text("\n".join(tail) + "\n")
    steps_ok = all(step["ok"] for step in lane.steps) and bool(lane.steps)
    if error:
        status = "error"
    elif lane.timed_out:
        status = "timeout"
    elif not steps_ok:
        status = "fail"
    elif missing:
        status = "fail"
    else:
        status = "pass"
    result = {
        "lane": args.lane,
        "status": status,
        "commit": git_head(src),
        "workspace": spec["workspace"],
        "tool": tool,
        "steps": lane.steps,
        "failed_step": lane.failed_step or ("products" if missing and steps_ok else None),
        "first_error": error or step_error,
        "products": {"declared": len(spec["products"]), "present": present, "missing": missing},
        "memory_peak_bytes": memory_peak(),
        "seconds": round(time.monotonic() - started, 1),
    }
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"\n==> [{args.lane}] result: {status}"
          + (f" (failed step: {result['failed_step']})" if result["failed_step"] else ""))
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
