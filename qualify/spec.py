"""Load and validate a qualification spec, filling in defaults.

A spec describes how to build, test, and compare one consumer workspace. Consumers keep it
at `.github/roma-qualification/spec.json`; the Kubernetes sandbox reads the same file. See
`qualify/README.md` for every field.
"""

from __future__ import annotations

import json
import pathlib
import re

REPOSITORY = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
MEMORY = re.compile(r"^[1-9][0-9]*(Mi|Gi)$")
SECTIONS = {"repository", "workspace", "registries", "env", "build", "test", "roma", "bazel",
            "products", "expect_failure", "java", "sandbox", "notes"}


class SpecError(ValueError):
    pass


def _strings(value, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise SpecError(f"{where} must be a list of non-empty strings")
    return list(value)


def _env(value, where: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
            isinstance(k, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", k) and isinstance(v, str)
            for k, v in value.items()):
        raise SpecError(f"{where} must map upper-case variable names to strings")
    for key in value:
        if re.search(r"TOKEN|SECRET|PASSWORD|KEY$", key):
            raise SpecError(f"{where}.{key}: credentials never belong in a spec")
    return dict(value)


def _version(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+(rc\d+)?", value):
        raise SpecError("bazel.version must be a release such as 9.3.3")
    return value


def _int(value, default: int, where: str, low: int = 1, high: int = 10**6) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or not low <= value <= high:
        raise SpecError(f"{where} must be an integer from {low} to {high}")
    return value


def normalize(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise SpecError("a spec is a JSON object")
    unknown = set(raw) - SECTIONS
    if unknown:
        raise SpecError(f"unknown spec fields: {', '.join(sorted(unknown))}")
    repository = raw.get("repository")
    if not isinstance(repository, str) or not REPOSITORY.match(repository):
        raise SpecError("repository must be OWNER/NAME")
    workspace = raw.get("workspace", ".")
    if not isinstance(workspace, str) or workspace.startswith("/") or ".." in pathlib.PurePosixPath(workspace).parts:
        raise SpecError("workspace must be a relative path inside the checkout")

    def phase(name: str, default_targets: list[str]) -> dict:
        section = raw.get(name, {}) or {}
        if not isinstance(section, dict) or set(section) - {"flags", "targets"}:
            raise SpecError(f"{name} accepts only flags and targets")
        targets = _strings(section.get("targets", default_targets), f"{name}.targets")
        return {"flags": _strings(section.get("flags"), f"{name}.flags"), "targets": targets}

    roma = raw.get("roma", {}) or {}
    bazel = raw.get("bazel", {}) or {}
    sandbox = raw.get("sandbox", {}) or {}
    for name, section, allowed in (
        ("roma", roma, {"jobs", "build_flags", "test_flags", "env", "path", "input_roots",
                        "isolate_go_caches", "resolve_native_modules", "one_pattern_per_command"}),
        ("bazel", bazel, {"version", "jobs", "build_flags", "test_flags", "env", "startup_flags",
                          "drop_lockfile"}),
        ("sandbox", sandbox, {"cpu", "roma_memory", "bazel_memory", "scratch", "timeout_seconds",
                              "private_repositories"}),
    ):
        if not isinstance(section, dict) or set(section) - allowed:
            raise SpecError(f"{name} accepts only: {', '.join(sorted(allowed))}")

    products = _strings(raw.get("products"), "products")
    for product in products:
        if product.startswith("/") or ".." in pathlib.PurePosixPath(product).parts:
            raise SpecError(f"product {product!r} must be relative to the output root")

    probes = raw.get("expect_failure", []) or []
    if not isinstance(probes, list):
        raise SpecError("expect_failure must be a list")
    expect_failure = []
    for index, probe in enumerate(probes):
        if not isinstance(probe, dict) or not isinstance(probe.get("target"), str):
            raise SpecError(f"expect_failure[{index}] needs a target")
        expect_failure.append({"target": probe["target"],
                               "contains": _strings(probe.get("contains"), f"expect_failure[{index}].contains")})

    for key in ("roma_memory", "bazel_memory", "scratch"):
        if key in sandbox and not (isinstance(sandbox[key], str) and MEMORY.match(sandbox[key])):
            raise SpecError(f"sandbox.{key} must look like 32Gi")
    private = _strings(sandbox.get("private_repositories"), "sandbox.private_repositories")
    for name in private:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise SpecError("sandbox.private_repositories holds bare tomato-bazel repository names")

    build, test = phase("build", ["//..."]), phase("test", ["//..."])
    one_pattern_per_command = bool(roma.get("one_pattern_per_command", False))
    if one_pattern_per_command and any(t.startswith("-") for t in build["targets"] + test["targets"]):
        raise SpecError("roma.one_pattern_per_command runs each pattern alone, "
                        "so it cannot apply a negative pattern")

    java = raw.get("java", "21")
    if java is not None and java not in ("17", "21", "25"):
        raise SpecError("java must be 17, 21, 25, or null")

    return {
        "repository": repository,
        "workspace": workspace,
        "registries": _strings(raw.get("registries"), "registries"),
        "env": _env(raw.get("env"), "env"),
        "build": build,
        "test": test,
        "roma": {
            "jobs": _int(roma.get("jobs"), 2, "roma.jobs", 1, 96),
            "build_flags": _strings(roma.get("build_flags"), "roma.build_flags"),
            "test_flags": _strings(roma.get("test_flags"), "roma.test_flags"),
            "env": _env(roma.get("env"), "roma.env"),
            "path": _strings(roma.get("path"), "roma.path"),
            "input_roots": roma.get("input_roots") or "",
            "isolate_go_caches": bool(roma.get("isolate_go_caches", False)),
            "resolve_native_modules": bool(roma.get("resolve_native_modules", True)),
            # Some repositories run Roma once per pattern in CI, one workflow step each.
            "one_pattern_per_command": one_pattern_per_command,
        },
        "bazel": {
            # None: use the checkout's .bazelversion. The lane refuses to guess beyond that,
            # because the estate's repositories pin different Bazel releases.
            "version": _version(bazel.get("version")),
            "jobs": _int(bazel.get("jobs"), 4, "bazel.jobs", 1, 96),
            "build_flags": _strings(bazel.get("build_flags"), "bazel.build_flags"),
            "test_flags": _strings(bazel.get("test_flags"), "bazel.test_flags"),
            "env": _env(bazel.get("env"), "bazel.env"),
            "startup_flags": _strings(bazel.get("startup_flags"), "bazel.startup_flags"),
            # Bazel enforces MODULE.bazel.lock's registry file hashes in every --lockfile_mode,
            # so a registry that rewrote a published file breaks the build until the lockfile is
            # regenerated. Dropping it is an explicit, recorded deviation from the commit as-is.
            "drop_lockfile": bool(bazel.get("drop_lockfile", False)),
        },
        "products": products,
        "expect_failure": expect_failure,
        "java": java,
        "sandbox": {
            "cpu": _int(sandbox.get("cpu"), 4, "sandbox.cpu", 1, 32),
            "roma_memory": sandbox.get("roma_memory", "32Gi"),
            "bazel_memory": sandbox.get("bazel_memory", "16Gi"),
            "scratch": sandbox.get("scratch", "48Gi"),
            "timeout_seconds": _int(sandbox.get("timeout_seconds"), 3 * 3600,
                                    "sandbox.timeout_seconds", 300, 6 * 3600),
            "private_repositories": private,
        },
        "notes": raw.get("notes", ""),
    }


def load(path: str | pathlib.Path) -> dict:
    try:
        raw = json.loads(pathlib.Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecError(f"cannot read spec {path}: {exc}") from exc
    return normalize(raw)
