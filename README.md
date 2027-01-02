# setup-tbzl

Name your tenant. The platform decides everything else.

```yaml
jobs:
  build:
    runs-on: boston-linux-x64
    steps:
      - uses: actions/checkout@v4
      - uses: tomato-bazel/setup-tbzl@v1
        id: tbzl
        with:
          tenant: gnomon-sh
      - run: bazel --bazelrc=${{ steps.tbzl.outputs.bazelrc }} build //...
```

That is the whole configuration. No endpoint, no token URL, no scope, no
`--credential_helper` host, no exec properties, no `--jobs`.

⭐ **The profile comes with the Action.** Each release holds one profile per tenant
in `tests/fixtures/`, and the Action takes the one whose `tenant` and `plane` match
(`tbzl-boston` when no `plane` is given). So a repository on `@v1` gets a changed
endpoint or a new recommendation with the next release, with no edit of its own.

`config-url` pins one document instead, or names one this repository does not hold.
It is a URL of the document itself, and it stays as it is when `v1` moves. A URL
copied from another repository returns **HTTP 200 and a perfectly valid profile**
that is simply someone else's, so `tenant` is checked against the document in both
cases.

### A plane that signs the job in

When a team's profile says `"grant": "token_exchange"`, the job needs one permission and no
secret:

```yaml
permissions:
  contents: read
  id-token: write
```

The Action trades the job's GitHub identity for a token that lasts minutes, as the team named
by `tenant`, and the credential helper renews it during the build. The team must have the
repository linked. The login is kept in a folder of this job only (`TBZL_CONFIG_DIR`). GitHub
gives no identity to a pull request from a fork, so there the step fails.

A profile for such a plane says:

```json
"min_client": "0.2.0",
"facts": { "auth": {
  "grant": "token_exchange",
  "issuer": "https://id.tbzl.dev",
  "token_url": "https://id.tbzl.dev/token",
  "scope": "rbe:cache:read rbe:cache:write"
} }
```

⚠ No such plane is live yet: the token service is not deployed.

---

## The CI of a rules repository

[`rules-ci.yml`](.github/workflows/rules-ci.yml) is a reusable workflow with the checks
every `rules_*` repository runs: `bazel test //...` on Linux and macOS, buildifier, the
convention contract from `rules_tomato`, and a count of hand-written code. [`gate`](gate/action.yml) turns the result of all
jobs into one check. This is the whole `ci.yml` of a repository that needs nothing else:

```yaml
name: ci

on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read

concurrency:
  group: ci-${{ github.event_name }}-${{ github.ref }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}

jobs:
  rules:
    uses: tomato-bazel/setup-tbzl/.github/workflows/rules-ci.yml@v1

  gate:
    name: rules gate
    if: always()
    needs: [rules]
    runs-on: ubuntu-latest
    steps:
      - uses: tomato-bazel/setup-tbzl/gate@v1
        with:
          needs: ${{ toJSON(needs) }}
```

Require `rules gate` in branch protection, and only that. A repository with jobs of its own
adds them to `needs`, and the name stays the same. A job that doesn't run on pull requests,
such as a Boston lane, goes into `needs` and `may-skip`:

```yaml
      - uses: tomato-bazel/setup-tbzl/gate@v1
        with:
          needs: ${{ toJSON(needs) }}
          may-skip: roma
```

| Input of `rules-ci.yml` | Default | |
| --- | --- | --- |
| `targets` | `//...` | What to test, separated by spaces |
| `bazel-flags` | | More flags for `bazel test` |
| `macos` | `true` | Turn off only for rules that can't work there |
| `linux-packages` | | Ubuntu packages the tests need |
| `timeout-minutes` | `60` | For each test job |

A repository without a `.bazelversion` gets the version named in the workflow, not the newest
Bazel. If nothing under `targets` is a test, the job warns and passes. Buildifier skips
files that `.gitattributes` marks as `linguist-generated`.

### Shared parts instead of hand-written code

A pull request fails when it adds one more of these to a rules repository:

| Job | Use instead |
| --- | --- |
| Download a tool in a repository rule | `rules_github` for a GitHub release, or Bazel's `http_archive` |
| Work out the host's operating system or processor | `repo_utils.platform` from `@bazel_lib//lib:repo_utils.bzl` |
| Find runfiles in a shell script | `BASH_RLOCATION_FUNCTION` from `@bazel_lib//lib:paths.bzl` |
| Compare generated code with a contract | `jsonschema_plugin_contract_test` from `rules_jsonschema` |

What a repository already has may stay, and moving it to another file is fine. Files for tests
and examples don't count. A new launcher script is only noted, because there is no shared
launcher yet. If the shared part doesn't fit, say why on the line or right above it:

```starlark
# handwritten: the address is signed, so http_archive can't know it
rctx.download(url = url)
```

The script is `tools/graph/handwritten.py` in `bazel-registry`.

### Building with Roma

`setup-tbzl/roma` installs a Roma release, checks it, and runs `roma build` and `roma test`.
Without a version it takes the release named in [`roma/pinned-release`](roma/pinned-release),
so moving every repository to a new Roma is one change here:

```yaml
      - uses: tomato-bazel/setup-tbzl/roma@v1
        with:
          release-token: ${{ steps.roma_read.outputs.token }} # may read tomato-bazel/roma
          resolve-native-modules: 'true'
          build-args: //...
          test-args: //...
```

To try another release in one repository, pass `version`, `source` and `sha256` together.
A version without its checksum fails.

## ⭐ The problem, and why it is not a documentation problem

A consumer of this plane currently has to get **eight** values right, and most of
them are silent when wrong:

| value | what a mistake looks like |
|---|---|
| `runs-on` | ⛔ `UNAVAILABLE: Network closed for unknown reason` |
| `RBE_ENDPOINT` | ⛔ the same string, from a different cause |
| `RBE_TOKEN_URL` / `RBE_TOKEN_SCOPE` | ⛔ `UNAUTHENTICATED`; the scope is **string-matched** |
| `--credential_helper=<HOST>=…` | ⛔ **host-keyed** — the wrong host and the helper is never invoked |
| `TBZL_TOKEN_FILE_<HOST>` | ⛔⛔ **fails open** — a stale key means Bazel sends *no header at all* |
| `--remote_default_exec_properties=container-image=…` | ⛔ **byte-matched**, part of the action digest; a mismatch **queues forever**, or goes **green having run locally** |
| `--jobs` | ⚠ measured wrong in **both directions** in one day |

⭐ Four of those produce the same two error strings, and one produces no error at
all. Documentation cannot fix a value whose wrongness is unobservable.

**The live proof.** `gnomon-sh/gnomon`'s `.github/workflows/build.yml` carries **two
endpoint configurations at once** — workflow-level `env:` naming
`rbe.fastverk.com` + `fastverk-id-gnomon`, and a job-level override naming
`rbe.tbzl.dev` + `tbzl-id-build-plane`. The `build` job is correct. **Any job
someone adds inherits the stale one.**

---

## ⭐⭐ The design property

**Every value is fetched from the platform at runtime and never transcribed into
the workflow.** One source of truth, so the endpoint, the scope, the
credential-helper host key and the exec-property token *cannot* drift apart —
they are derived from each other in one process.

The duplicate-endpoint bug above becomes **unrepresentable** rather than fixed:
there is nowhere for a second copy to live. And a leftover one in the
environment is a hard error naming both values.

---

## ⛔ Three constraints

### 1. Fail loud

If the platform cannot be reached, **the step fails**. There is no default
profile, no salvage parse, no partial configuration.

This is not caution for its own sake. The credential helper this stack depends
on fails **open at four layers**, every one defaulting to silence, and that
property has already cost two fleet-wide outages that were misdiagnosed as
unrelated systems. An autoconfigure that quietly substituted defaults would
reproduce every failure in the table above, at every consumer, at once.

### 2. Versioned, not per-build adaptive

The platform publishes a `config_version`. Every build resolving that version
gets **identical bytes**. Builds record it.

⛔ An autotuner that varied settings per run would destroy the only thing that
makes tuning possible — comparability between two builds of one commit — and
would make a regression un-bisectable, because the knobs would have moved
underneath the bisect. Changes to the recommendation are deliberate,
attributable and pinnable (`with: config-version:`).

## How this is released — and why `@v1` is the right pin

```yaml
- uses: tomato-bazel/setup-tbzl@v1
```

That is the whole contract. `v1` moves to each release, so you get fixes and new
flags **without changing anything on your end**. If you want to freeze an exact
version, pin `v1.Y.Z` — those are immutable and never rewritten.

A commit SHA is the stricter pin, because a tag can be moved. The commit of a
release holds the settings files and the checksums of both programs the Action
downloads, so nothing it runs can change under it. That holds with the default
`cred-helper-version` and without `config-url`.

⭐ **`main` is source; releases are tags.** `action.yml` on `main` carries
`SETUP_TAG: __RELEASE_TAG__`, not a real pin. On merge, `release.yml` publishes
an immutable `setuptbzl-<sha>` release, substitutes that tag into `action.yml`,
and commits **on a ref only the release tags point at**. So every published `v1`
resolves to an `action.yml` pinning its *own* release.

⛔ That is a state no human can produce by hand, and the reason for the whole
arrangement: the release for a commit does not exist until that commit is
merged, so any pin written on a branch can only ever name the *previous*
release. This repository burned three red guards on exactly that, and shipped a
`main` whose `action.yml` passed `--expect-tenant` to a binary published before
that flag existed.

⚠ **`@main` will not install, deliberately.** It fails with a message telling you
to use `@v1`, rather than 404-ing on a literal placeholder — which reads as a
network fault.

⚠ The earlier mechanism pushed the pin commit to `main` and could not work:
`main` is a protected branch, so every release failed with
`GH006: Protected branch update failed` and `v1` silently sat four merges
behind. Tags are not branch-protected, and a release *is* a tag.

### 3. Public repo, real secret gate

This repository is public because `gnomon-sh/gnomon` is a **different org** and a
private repo's Action cannot be consumed cross-org.

⛔⛔ And a live BuildBuddy API key was committed into `tomato-bazel/tbzl-profile`
**within hours** of it being made public, extracted from a BEP fixture. The BEP
carries `--remote_header=x-buildbuddy-api-key=…` **nine times across four
events**, and Bazel's JSON writer escapes `=` as `=` — so grepping for
`api-key=` finds nothing.

Two gates, deliberately:

* **`gitleaks`**, a **required status check** (`.gitleaks.toml` adds the
  Bazel-specific and JSON-escaped shapes the default rules do not model), over
  the **full PR history** — a shallow scan misses a secret added and then removed
  on the branch, which stays permanently retrievable.
* **`fixtures_are_scrubbed_test`**, an ordinary `bazel test` that walks the
  working tree for the escaped forms. It caught a real leaked key in this
  repository's own `mask()` test before there was a first commit.

⚠ GitHub's own secret scanning is **not** the gate. The `tomato-bazel` org is on
the Free plan with org-level secret scanning and push protection both
`false`, and its existing public repos report `secret_scanning: disabled`. Push
protection also blocks a *push*, not a *merge*. Enable it as defense in depth;
do not rely on it as the control.

---

## The protocol, not the backend

⭐ The Action speaks `tbzl.buildconfig/v1` — a document, not a Kubernetes object.
Today it is produced from the `ConfigSet` / `CredentialSet` / `RbeCluster` CRDs
the operator already ships. Tomorrow **roma** serves it from its own knowledge of
its own capabilities.

That swap must not touch consumers, so:

* `facts.execution` and `facts.cache` are **independently optional**. roma is a
  cache today and an execution engine later; a protocol assuming one endpoint
  answers everything breaks exactly halfway through the migration.
* `protocol` (the contract) and `config_version` (the recommendation) are
  **separate versions**. Conflating them makes a tuning change look breaking and
  a breaking change look routine.
* Unknown fields are ignored; a server marks a field load-bearing with
  `min_client`, and an older binary then fails **loudly** rather than silently
  dropping it.

The full design, the field-by-field map from the existing CRDs, and the list of
what roma has to implement to take this over: **`tomato-bazel/infra`,
`docs/autoconfigure.md`**.

---

## ⭐⭐ The plane decides policy; the runner decides paths

Bazel needs to be told where to keep two very different things, and neither belongs
in a workflow:

| | | |
|---|---|---|
| `TBZL_CACHE_ROOT` | **shared** by every executor on the host | content-addressed, many writers |
| `TBZL_OUTPUT_ROOT` | **private** to this executor | bazel locks it **exclusively** |

The **runner** sets both. The **profile** carries only `recommendations.caches` —
three booleans saying which tiers are worth enabling. That split is the point: a
profile naming `/bazel-cache` would describe *one ARC pod's PVC*, not a plane, and
would weld every consumer to a single hosted GHA fleet. A Buildkite agent, a dev
container and a laptop all answer differently, and none of that is a build's
business.

⛔ **Two variables, not one, and setup-tbzl refuses the nested arrangements.** A
single `TBZL_HOME` reads as tidier and is wrong. With the output base under the
shared volume, every concurrent executor **serialises on one lock** — and the
symptom is "the plane got slower", which names nothing and points at nobody. The
reverse nesting is worse and easier to type: a shared cache *under* the output base
is destroyed the first time anyone runs `bazel clean --expunge`.

### Why it lands in `$HOME/.bazelrc`

`--output_user_root` is a **startup** option — it must precede the verb. So is
`--bazelrc`. Merely *serving* these values would still leave every workflow
threading a flag through every call site, and the `bazel query` in some later step
is exactly the one that gets forgotten. Before this, gnomon carried the same wrapper
function in **three** steps of one file, and a second workflow was missing it
entirely.

bazel reads the home rc automatically, on every invocation, so consumers stop
transcribing:

```
# >>> setup-tbzl layout >>>
startup --output_user_root=/home/runner/_work/.bazelroot
build --repository_cache=/bazel-cache/repo
build --repo_contents_cache=/bazel-cache/contents
build --disk_cache=/bazel-cache/disk
# <<< setup-tbzl layout <<<
```

⛔ **It carries storage locations and nothing else.** A home rc is read *after* the
repository's own `.bazelrc` and therefore wins, so endpoint, credential helper and
exec properties deliberately stay in the explicit `--bazelrc` file where a repo can
see and override them. This estate has already paid for the alternative: a
`--remote_cache` line in one developer's `~/.bazelrc` split the cache and executor
legs of an RBE build, and the error named the **server's** blobstore
(`Shard 0: Object not found`) for what was a client-side misroute.

⚠ **setup-tbzl owns a fenced block, not the file.** A GitHub-hosted runner ships its
own `~/.bazelrc` — an earlier version refused to touch any file it had not written
and failed on the first hosted run. Everything outside the fences survives
byte-for-byte, re-running replaces the block rather than appending, and a line
outside it setting one of the four managed flags is a **fatal** conflict rather than
a silent win.

---

## What is checked, and what each check catches

Every check corresponds to a failure that actually happened on this estate.

| code | catches |
|---|---|
| `TBZL-CRED-ANON` | ⛔⛔ the helper answered `{"headers":{}}` — a failed mint, an empty or absent token file, a helper that lost its config feature. **97/97 targets once failed this way with a valid token on disk.** |
| `TBZL-TOKEN-MALFORMED` | ⛔⛔ a token file holding an HTML error body — **non-empty, so every other check passes** |
| `TBZL-SIGN-IN` | the job could not trade its GitHub identity for a token; the reason is on the line above it |
| `TBZL-CRED-HELPER` | the helper binary is absent or not executable for this arch |
| `TBZL-TOKEN-SCOPE` | a token without the exact string-matched scope |
| `TBZL-TOKEN-ISSUER` | a token from the previous Cognito pool — well-formed, unexpired, refused |
| `TBZL-TOKEN-EXPIRED` | an already-dead token |
| `TBZL-PLATFORM-DRIFT` | the platform's two statements about exec properties disagree |
| `TBZL-SHADOW-ENV` | ⛔⛔ a second endpoint / token URL / scope left in the environment |
| `TBZL-SHADOW-CRED` | a `TBZL_TOKEN_FILE_*` for a host this plane does not use |
| `TBZL-RC-CONFLICT` | the repo's own `.bazelrc` also declares remote flags (they **accumulate**) |
| `TBZL-PLANE-MISMATCH` | the runner is from the wrong scale set |
| `TBZL-ENDPOINT-UNREACHABLE` | the wrong-plane routing failure, in one round trip |
| `TBZL-LOCAL-FALLBACK` | ⛔⛔ the mask that turns every failure above into a green build |
| `TBZL-IDENTITY-MISMATCH` | ⛔⛔ the fetched profile is **valid and someone else's** — a `config-url` copied between repos returns 200, parses, and passes every other check |
| `TBZL-OUTPUT-BASE-EPHEMERAL` | ⛔⛔ the output base is on the container's **writable layer**, which `ephemeral-storage` bounds — measured at 7.1 GiB against an 8Gi limit, and it **evicted every runner mid-build** while reading as "the build is not advancing" |

⭐ `tests/loud_failures.rs` is one test per row. **A test that only proves the
happy path is worth very little here** — every bug in the table at the top of
this file passed one.

⚠ **The table is the notable subset, not the full list.** `verify.rs` emits nine
further codes — narrower variants and warnings (`TBZL-PLANE-HOSTED`,
`TBZL-TOKEN-SOON`, `TBZL-ENDPOINT-DNS`, `TBZL-CRED-STATIC` and others). Grep
`verify.rs` for `TBZL-` for the authoritative set; a code here that no longer
exists in the source, or a source code nobody can find documented, is the drift to
watch for.

### ⛔⛔ And a unit test is not enough either — two corrections the CI step forced

**1. A test was wrong about the product, and passed.** It asserted that a token
exported under the *previous* endpoint's variable name is **detected**. It is
not, and should not be: `main.rs` *derives* that name from the endpoint and
injects it before probing, so the correct name is always present. **The stale
name is unrepresentable, not caught.** The test passed only by calling
`verify::all` directly and skipping the injection — a green test describing a
property the code does not have, inside the repository built to prevent exactly
that. Only driving the real binary told the difference.

**2. Correcting it exposed a real hole.** The round trip proves the helper
returned *something*; it cannot prove that something is a **token**. A file
holding an HTML error page is **non-empty**, so the helper emits
`Authorization: Bearer <!DOCTYPE html>…`, the probe passes, and the build dies
`UNAUTHENTICATED` against a configuration that looks entirely correct. It was a
warning and the step went green. `facts.auth.token_format` makes it fatal — the
client cannot demand a JWT (opaque tokens are legal OAuth2), but the **server
knows which it issues**, so it says.

---

## ⛔ What this does **not** solve

Stated plainly, because a half-known gap is worse than a known one.

0. ✅ **Resolved — the first release is published and pinned.** `action.yml` pins
   `setuptbzl-fb750d3ddb01`, verified to carry all three platform binaries *and*
   `tbzl-setup-sha256.txt` before being pinned. ⚠ When bumping it, check the **asset
   list**, not the tag: a release can exist with only some of its artifacts, and a
   half-published tag looks complete from every angle except that one.
1. ⭐ **The profiles now ship as RELEASE ASSETS, and `config.tbzl.dev` is not needed.**
   `docs/autoconfigure.md` corrected an earlier draft of this design: the profile
   must **not** be a service. This Action fails loud by design, so a config service
   being down would not degrade builds — it would **stop every build on the plane**.
   A profile is a small, immutable, per-version document: an *artefact*, not a query.

   Without `config-url` the Action uses the copy in its own release. To pin one,
   point `config-url` at an immutable release asset:

   ```
   https://github.com/tomato-bazel/setup-tbzl/releases/download/setuptbzl-<sha>/tbzl-boston.json
   ```

   ⛔ **Do not point it at `main`.** A `raw.githubusercontent` URL on a branch is
   MUTABLE — editing the file silently changes every consumer's build flags with no
   version to attribute the change to, which is exactly the "versioned, not
   per-build adaptive" constraint that document sets.

   ⏰ Still not built: the publisher that renders a `ConfigSet` from
   `tbzl-control-plane`'s projection bundle into these documents. Today they are
   hand-maintained fixtures, which is honest for two planes and does not scale to
   per-tenant profiles.
2. **No consumer is wired up.** `gnomon-sh/gnomon` still carries its two endpoint
   configurations. Cutting it over is a separate change.
3. **Exec-property agreement is only checked between the platform's own two
   statements.** A client cannot observe what a fleet advertises; only submitting
   an action and watching it fail to schedule would prove it, and that costs a
   build. What *is* made loud is server-side self-disagreement, and the local
   fallback that would otherwise hide the result.
4. **The credential helper's fail-open is now addressed in two places, and neither
   is complete alone.** This Action probes the helper before the build, so a miss is
   caught early; and it exports `TBZL_CRED_REQUIRE` (from the same derived host
   list) so the helper itself fails loud *during* the build. ⚠ Both halves need a
   helper that reads the `TBZL_*` names, which is the release `cred-helper-version`
   defaults to, or a later one. The variables were `FASTVERK_TOKEN_FILE_<HOST>` and
   `FASTVERK_CRED_REQUIRE` up to `v1.0.1`; a helper from before the rename reads
   neither new name, and the probe stops the job with `TBZL-CRED-ANON`.
5. **`--jobs` and `--remote_max_connections` are analytic, not learned.** They are
   derived from fleet capacity and one measured build. The feedback loop over
   `tbzl-build-records` and `tbzl-fleet-samples` is designed, not built.
6. **`token-file` is still the consumer's job.** Minting the bearer stays in the
   workflow, because the client-credentials secret is the tenant's. The Action
   derives the variable *name* and verifies the result; it does not mint.
7. **No `linux-arm64` credential helper exists upstream**, so an arm64 runner
   fails at the helper install step. `tbzl-setup` itself is built for it.

---

## Development

```console
$ bazel test //... --config=ci --keep_going
```

⛔ **Bazel, never cargo, for anything shipped.** `cargo` resolves the lockfile and
nothing else — a cargo-built binary has a different linkage and glibc floor than
the one consumers download, and the difference surfaces at exec with a message
naming the loader rather than the toolchain.
