//! A plane that signs the job in, run through the real binary, with shell scripts in place of
//! `tbzl-login` and the credential helper.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use tbzl_setup::protocol::{Profile, CLIENT_VERSION};

/// {"iss":"https://id.example","scope":"rbe:cache:read rbe:cache:write","exp":4102444800}
const TOKEN: &str = "aGRy.eyJpc3MiOiJodHRwczovL2lkLmV4YW1wbGUiLCJzY29wZSI6InJiZTpjYWNoZTpyZWFkIHJiZTpjYWNoZTp3cml0ZSIsImV4cCI6NDEwMjQ0NDgwMH0.c2ln";

const LOGIN: &str = r#"#!/bin/sh
echo "$@" > "$TBZL_CONFIG_DIR/args"
[ -z "$FAIL" ] || { echo "tbzl-login: no identity" >&2; exit 1; }
printf %s "$TOKEN" > "$TBZL_CONFIG_DIR/session"
"#;

const HELPER: &str = r#"#!/bin/sh
[ -s "$TBZL_CONFIG_DIR/session" ] || { printf '{"headers":{}}'; exit 0; }
printf '{"headers":{"Authorization":["Bearer %s"]}}' "$(cat "$TBZL_CONFIG_DIR/session")"
"#;

fn document(auth: &str) -> String {
    format!(
        r#"{{"protocol":"tbzl.buildconfig/v1","config_version":"1","min_client":"0.2.0",
            "tenant":"acme","plane":"hosted","facts":{{"runner_label":"ubuntu-latest",
            "cache":{{"endpoint":"grpcs://cache.example:443"}},
            "auth":{{"issuer":"https://id.example",
                     "scope":"rbe:cache:read rbe:cache:write",{auth}}}}}}}"#
    )
}

const EXCHANGE: &str = r#""grant":"token_exchange","token_url":"https://id.example/token""#;

/// Write a script that this test can run straight away.
///
/// ⚠ ANOTHER PROCESS WRITES THE FILE. Tests run at the same time in one process, and each one
/// starts programs. A program that starts while this process has the script open for writing
/// briefly holds it open too, and Linux then refuses to run the script: "Text file busy".
fn write_script(path: &Path, text: &str) {
    let mut writer = Command::new("sh")
        .args(["-c", r#"cat > "$0" && chmod 755 "$0""#])
        .arg(path)
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    // `take` closes the pipe at the end of the statement, which is what ends `cat`.
    writer.stdin.take().unwrap().write_all(text.as_bytes()).unwrap();
    assert!(writer.wait().unwrap().success());
}

struct Job {
    folder: PathBuf,
}

impl Job {
    fn new(name: &str, auth: &str) -> Self {
        let base = std::env::var("TEST_TMPDIR").map_or_else(|_| std::env::temp_dir(), PathBuf::from);
        let folder = base.join(format!("sign-in-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        for (file, text) in [("tbzl-login", LOGIN), ("cred-helper", HELPER)] {
            write_script(&folder.join(file), text);
        }
        std::fs::write(folder.join("profile.json"), document(auth)).unwrap();
        Self { folder }
    }

    fn run(&self, more: &[&str], env: &[(&str, &str)]) -> Output {
        let binary = std::env::var("SETUP").unwrap_or_else(|_| env_or_cargo());
        Command::new(std::fs::canonicalize(binary).unwrap())
            .current_dir(&self.folder)
            .args(["configure", "--profile", "profile.json", "--out", "out"])
            .args(["--cred-helper", self.folder.join("cred-helper").to_str().unwrap()])
            .args(["--skip-reachability", "--no-home-bazelrc"])
            .args(more)
            .env("GITHUB_ENV", self.folder.join("env"))
            .env("GITHUB_OUTPUT", self.folder.join("output"))
            .env("TOKEN", TOKEN)
            .env_remove("RUNNER_ENVIRONMENT")
            .envs(env.iter().copied())
            .output()
            .unwrap()
    }

    fn read(&self, file: &str) -> Option<String> {
        std::fs::read_to_string(self.folder.join(file)).ok()
    }
}

/// Where cargo puts the binary, for a run outside Bazel.
fn env_or_cargo() -> String {
    option_env!("CARGO_BIN_EXE_tbzl-setup").unwrap_or_default().to_string()
}

fn log(out: &Output) -> String {
    format!(
        "{}{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    )
}

#[test]
fn a_job_is_signed_in_and_needs_no_token_file() {
    let job = Job::new("ok", EXCHANGE);
    let out = job.run(&["--expect-tenant", "acme"], &[]);
    assert!(out.status.success(), "{}", log(&out));
    assert!(!log(&out).contains(TOKEN));
    assert_eq!(
        job.read("out/settings/args").unwrap().trim(),
        "github --issuer https://id.example --team acme \
         --scope rbe:cache:read rbe:cache:write --host cache.example"
    );
    let env = job.read("env").unwrap();
    assert!(!env.contains("TBZL_TOKEN_FILE_"), "{env}");
    assert!(env.contains("TBZL_CRED_REQUIRE"), "{env}");
    // By absolute path, because the build runs elsewhere.
    let settings = job.folder.join("out/settings").canonicalize().unwrap();
    assert!(env.contains(&format!("\n{}\n", settings.display())), "{env}");
    assert!(job.read("out/tbzl.bazelrc").is_some());
}

#[test]
fn a_failed_sign_in_writes_nothing() {
    let job = Job::new("refused", EXCHANGE);
    let out = job.run(&[], &[("FAIL", "1")]);
    assert!(!out.status.success());
    assert!(log(&out).contains("tbzl-login: no identity"), "{}", log(&out));
    assert!(log(&out).contains("TBZL-SIGN-IN"), "{}", log(&out));
    assert!(job.read("out/tbzl.bazelrc").is_none());
    assert!(job.read("env").is_none());
}

#[test]
fn someone_elses_profile_never_sees_the_jobs_identity() {
    let job = Job::new("foreign", EXCHANGE);
    let out = job.run(&["--expect-tenant", "other"], &[]);
    assert!(!out.status.success());
    assert!(log(&out).contains("TBZL-IDENTITY-MISMATCH"), "{}", log(&out));
    assert!(job.read("out/settings/args").is_none(), "it signed in anyway");
}

#[test]
fn a_token_url_away_from_the_issuer_is_refused() {
    let auth = EXCHANGE.replace("id.example/token", "elsewhere.example/token");
    let out = Job::new("split", &auth).run(&[], &[]);
    assert!(!out.status.success());
    assert!(log(&out).contains("elsewhere.example"), "{}", log(&out));
}

#[test]
fn an_unknown_grant_is_refused_and_an_absent_one_is_the_old_one() {
    let parse = |auth: &str| Profile::parse(document(auth).as_bytes());
    let url = r#""token_url":"https://id.example/token""#;
    assert!(parse(&format!(r#""grant":"magic",{url}"#)).is_err());
    assert!(!tbzl_setup::signin::needed(&parse(url).unwrap()));
    assert!(tbzl_setup::signin::needed(&parse(EXCHANGE).unwrap()));
}

/// Bazel and cargo each state the version, and `min_client` is compared with it.
#[test]
fn the_version_is_stated() {
    let manifest = std::fs::read_to_string("Cargo.toml").unwrap();
    assert!(manifest.contains(&format!("version = \"{CLIENT_VERSION}\"")), "{CLIENT_VERSION}");
}
