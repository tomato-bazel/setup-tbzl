//! Sign this job in to a plane whose tokens come from its own GitHub identity.
//!
//! A plane says so with `facts.auth.grant: "token_exchange"`. The workflow then mints
//! nothing and stores nothing: `tbzl-login`, from the same release as the credential helper
//! and installed beside it, trades the job's OIDC token for a short-lived one, and the helper
//! runs it again whenever Bazel needs a new one. Nothing here does any network itself, for the
//! reason `action.yml` gives for fetching with curl.

use crate::protocol::{Grant, Profile};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

/// Where `tbzl-login` and the credential helper keep and look for the login.
pub const SETTINGS_VAR: &str = "TBZL_CONFIG_DIR";

/// The program's name. The helper runs it from its own folder and from nowhere else.
const PROGRAM: &str = "tbzl-login";

/// Whether this plane's tokens come from a sign-in rather than from a token file.
pub fn needed(profile: &Profile) -> bool {
    profile.facts.auth.grant == Grant::TokenExchange
}

/// Sign in for every host that must authenticate, keeping the login in `settings`.
///
/// ⛔ `settings` MUST BELONG TO THIS JOB ALONE. On a self-hosted runner a folder that outlives
/// the job, or that two jobs share, would let one act with the identity of the other.
pub fn sign_in(profile: &Profile, cred_helper: &Path, settings: &Path) -> Result<(), String> {
    let auth = &profile.facts.auth;
    // One value stated twice in the document. The sign-in uses the issuer, so a token URL
    // that points elsewhere would be exported and never used.
    let expected = format!("{}/token", auth.issuer.trim_end_matches('/'));
    if auth.token_url != expected {
        return Err(format!(
            "TBZL-SIGN-IN: the profile's issuer {:?} exchanges tokens at {expected:?}, but its \
             token_url is {:?}",
            auth.issuer, auth.token_url
        ));
    }
    let program: PathBuf = cred_helper.with_file_name(PROGRAM);
    let mut cmd = Command::new(&program);
    cmd.args(["github", "--issuer", &auth.issuer])
        .args(["--team", &profile.tenant])
        .args(["--scope", &auth.scope]);
    if let Some(audience) = &auth.audience {
        cmd.args(["--audience", audience]);
    }
    for host in profile.credential_hosts() {
        cmd.args(["--host", &host]);
    }
    // Its output is for people and holds no token; stderr goes straight to the log.
    let status = cmd
        .env(SETTINGS_VAR, settings)
        .stdin(Stdio::null())
        .status()
        .map_err(|e| {
            format!(
                "TBZL-SIGN-IN: cannot run {}: {e}. It comes with the credential helper, from \
                 the same release",
                program.display()
            )
        })?;
    if !status.success() {
        return Err(format!(
            "TBZL-SIGN-IN: this job could not sign in to {} as {}. The reason is on the line \
             above. The job needs `permissions: id-token: write`, which GitHub never gives to \
             a pull request from a fork, and the team must have this repository linked",
            auth.issuer, profile.tenant
        ));
    }
    Ok(())
}
