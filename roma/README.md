# Build and test with Roma

This composite action runs `roma build //...` followed by `roma test //...` by default in the checked-out workspace. A download, verification, build, or test failure fails the step. The action returns the installed executable path as the `executable` output, and the release it installed as `version` and `source`. It can isolate Gazelle's Go caches within a job. It does not publish build artifacts.

Use a trusted job with checkout, Bash, GitHub CLI, `shasum`, and `tar`. Select the runner in the calling job. Keep the version, source commit, and digest together in reviewed configuration. The digest must identify the archive for that job's native platform.

| Input | Required value |
| --- | --- |
| `version` | Exact Roma release tag |
| `source` | Full source commit of that release |
| `sha256` | Independently pinned SHA-256 of the platform archive |
| `release-token` | Caller-supplied token with Contents read access to the private Roma repository |
| `resolve-native-modules` | Set to `'true'` to resolve pinned Bzlmod sources and built-in modules with Roma. Defaults to `'false'`. |
| `registries` | Optional registry URLs in resolution priority order, one per line. The default uses the Bazel Central Registry. |
| `workspace` | Directory relative to the checkout. Defaults to `.`. Use a module subdirectory for a repository with several independent workspaces. |
| `build-args` | Optional build arguments, one per line. Defaults to `//...`. |
| `test-args` | Optional test arguments, one per line. Defaults to `//...`. |
| `isolate-go-repository-caches` | Set to `true` to keep Gazelle Go caches outside Roma’s verified repository outputs. Defaults to `false`. |

For Gazelle consumers, `isolate-go-repository-caches: 'true'` uses new Go cache directories under the runner's temporary directory. The Action shares them between its build and test steps. The installed Roma release must forward Gazelle's Go cache environment to native repository rules.

Use the `go-cache-root` output for additional Roma commands in the same job. Pass it as an environment variable to the shell step, then export the same cache paths before invoking Roma.

```bash
export GO_REPOSITORY_USE_HOST_CACHE=1 GOENV=off
export GOPATH="$GO_CACHE_ROOT/path"
export GOCACHE="$GO_CACHE_ROOT/build"
export GOMODCACHE="$GO_CACHE_ROOT/modules"
```

With native module resolution enabled, the action runs `roma modules --resolve --include-builtin` in the selected workspace, stores its sources in a job-local temporary directory, and passes that directory to both commands through `--fetched`. The `module-sources` output exposes the same directory for follow-on commands in the job. Configure required SDKs and repository authentication before calling the action. For example, install a Java runtime before enabling this input for rules_tla. For a separate clean comparison, resolve modules again from the comparison workspace. Set `registries` in the same order as the repository's Bazel configuration. For example, Truss uses `https://registry.tbzl.dev/` followed by `https://bcr.bazel.build/`.

The token is used for the archive download. The workflow must supply any credentials the build needs for private dependencies or remote execution separately. Use `contents: read` for checkout and grant any additional workflow permissions only where required. Never run the private download job for a fork pull request or under `pull_request_target`. The action also rejects these events.

During qualification, pin the reviewed action commit. Tomato Bazel assigns `FASTVERK_APP_ID` and `FASTVERK_APP_PRIVATE_KEY` to authorized repositories. The `rules_tla` credential probe confirmed that this App can mint a token limited to reading Roma releases.

```yaml
permissions:
  contents: read
jobs:
  roma:
    if: github.event_name == 'push'
    runs-on: boston-linux-x64-tbzl
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/create-github-app-token@v2
        id: roma_read
        with:
          app-id: ${{ secrets.FASTVERK_APP_ID }}
          private-key: ${{ secrets.FASTVERK_APP_PRIVATE_KEY }}
          owner: tomato-bazel
          repositories: roma
          permission-contents: read
      - uses: tomato-bazel/setup-tbzl/roma@c8769b970feffe884dc20507cdf8dd9dc8d20a8d
        with:
          version: ${{ vars.ROMA_VERSION }}
          source: ${{ vars.ROMA_SOURCE }}
          sha256: ${{ vars.ROMA_LINUX_AMD64_SHA256 }}
          release-token: ${{ steps.roma_read.outputs.token }}
```

The example describes the draft interface. Use an archive for the selected runner only after it has been published and qualified on that platform.
