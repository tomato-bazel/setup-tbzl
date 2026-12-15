# Roma qualification lanes

These scripts decide whether a repository builds and tests the same way with Roma as with
Bazel. Two places run them:

- **CI**, through the reusable workflow `.github/workflows/roma-qualification.yml`.
- **A Kubernetes sandbox**, which runs one throwaway Job per repository, so many repositories
  can be checked in parallel without a runner admission per run. Its driver and cluster
  configuration are kept with the build cluster's infrastructure, not here. It loads this
  directory and records the setup-tbzl commit it used.

Both run the same `lane.py` and `compare.py`, so a sandbox verdict and a CI verdict mean the
same thing. Cutover evidence still comes from CI. The sandbox finds and reproduces failures,
and checks Roma fixes before they are released.

## What a qualification checks

1. **The Roma lane** (`lane.py roma`) runs the verified Roma executable with a `PATH` that
   cannot reach `bazel` or `bazelisk`. It uses an isolated `HOME`. It runs these steps:
   1. `roma --version`
   2. `roma modules --resolve --include-builtin`, unless disabled
   3. `roma build`
   4. `roma test`
   5. Each expected-failure probe.
   6. It hashes every declared product under `roma-out/bin`.
2. **The Bazel lane** (`lane.py bazel`) builds and tests the same commit from an independent
   checkout:
   - with `--nosystem_rc --nohome_rc` and a fresh `--output_user_root`;
   - with the remote cache, remote executor, and disk cache all disabled;
   - and then it hashes the same products under `bazel-bin`.
3. **`compare.py`** produces one verdict:
   - `pass`: both lanes passed at the same commit and every declared product is
     byte-identical.
   - Otherwise the first of these that holds:
     - `commit-mismatch`: the lanes recorded different commits.
     - `both-fail`: both lanes failed, so Bazel fails at this commit too.
     - `bazel-fail`: only the Bazel lane failed.
     - `roma-fail`: only the Roma lane failed.
     - `commit-mismatch`: both lanes passed, but one recorded no commit.
     - `parity-fail`: a declared product differs between the lanes or is missing.

Each lane writes `result.json` with these fields:
- every step's command, exit code, and duration;
- the first failing step and its first error line;
- the present and missing products;
- the container's peak memory.

A lane exits nonzero unless every step passed and every declared product exists.

## The spec

Each repository keeps its spec at `.github/roma-qualification/spec.json`. Every field except
`repository` is optional.

```json
{
  "repository": "tomato-bazel/rules_agentic_ide",
  "workspace": ".",
  "registries": ["https://raw.githubusercontent.com/fastverk/bazel-registry/main/",
                 "https://bcr.bazel.build"],
  "env": {"CC": "/usr/bin/gcc"},
  "build": {"flags": [], "targets": ["//..."]},
  "test":  {"flags": [], "targets": ["//..."]},
  "roma":  {"jobs": 2, "isolate_go_caches": false, "resolve_native_modules": true,
            "one_pattern_per_command": false,
            "input_roots": "/usr/bin:/usr/lib:/usr/include:/usr/local/include",
            "build_flags": ["--define", "java_runtime_version=remotejdk_21"],
            "test_flags": ["--define", "java_runtime_version=remotejdk_21"],
            "env": {}, "path": []},
  "bazel": {"version": "9.3.3", "jobs": 4,
            "build_flags": ["--java_runtime_version=remotejdk_21"],
            "test_flags": ["--java_runtime_version=remotejdk_21"],
            "startup_flags": [], "env": {}, "drop_lockfile": false},
  "products": ["kg/demo_kg.nt"],
  "expect_failure": [{"target": "//examples/failure:must_fail_probe.run",
                      "contains": ["Invariant TypeOK is violated"]}],
  "java": "21",
  "sandbox": {"cpu": 4, "roma_memory": "32Gi", "bazel_memory": "16Gi", "scratch": "48Gi",
              "timeout_seconds": 10800, "private_repositories": []}
}
```

**How the fields are applied:**
- `build` and `test` flags go to both lanes. `roma.*_flags` and `bazel.*_flags` go to one lane
  only.
- `env` applies to both lanes.
- `roma.one_pattern_per_command` runs one `roma build` per build pattern, then one `roma test`
  per test pattern, in order, and stops at the first failure. Use it when the repository's
  Roma CI runs each pattern as its own step. Those steps are named `build <pattern>` and
  `test <pattern>`. It cannot apply a negative pattern. Bazel still takes all patterns at once.
- `registries` are passed in order as `--registry`. Keep the same order as the repository's
  `.bazelrc`; Roma never reads `.bazelrc`.
- A spec may not name a credential variable.
- `bazel.version` defaults to the checkout's `.bazelversion`. With neither, the Bazel lane
  stops with an error rather than guess, because repositories here pin different releases.
- Roma takes some settings as `--define` (for example `java_runtime_version`). Give Bazel its
  own flags (`--java_runtime_version=...`) in `bazel.build_flags` and `bazel.test_flags`, and
  put the `--define` form in `roma.build_flags` and `roma.test_flags`.
- `bazel.drop_lockfile` deletes `MODULE.bazel.lock` from the Bazel checkout before building,
  as a recorded `drop-lockfile` step. Use it only when the lockfile pins registry file hashes
  that the registry has since rewritten. Bazel enforces those hashes under every
  `--lockfile_mode` whenever it can read the lockfile's format, and Roma does not, so without
  it the two lanes do not resolve the same modules. Say why in the spec's `notes`.

**The `sandbox` section** sizes the sandbox Job:
- `private_repositories` lists other private tomato-bazel repositories the clone needs, such
  as submodules.
- The repository itself is detected automatically.

## Running the tests

```bash
python3 -m unittest discover -s qualify/tests -v
```

The tests run both lanes end to end with fake `roma` and `bazel` executables.
