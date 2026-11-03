//! Test logins live in the OS keychain (Windows Credential Manager, macOS Keychain, Secret Service). The app stores only
//! which field keywords have one. At run time each value goes to the agent as an environment variable, and the site
//! profile names that variable, which is what the agents' SiteProfile expects. Values are never written to a file.

use crate::{Error, Result};

const SERVICE: &str = "ntests";

fn entry(project_id: &str, keyword: &str) -> Result<keyring::Entry> {
    keyring::Entry::new(SERVICE, &format!("{project_id}:{}", keyword.to_lowercase()))
        .map_err(|e| Error::internal(format!("Keychain: {e}")))
}

pub fn save(project_id: &str, keyword: &str, value: &str) -> Result<()> {
    if keyword.trim().is_empty() || value.is_empty() {
        return Err(Error::invalid("A login needs a field keyword and a value."));
    }
    entry(project_id, keyword)?.set_password(value).map_err(|e| Error::internal(format!("Keychain: {e}")))
}

pub fn read(project_id: &str, keyword: &str) -> Result<Option<String>> {
    match entry(project_id, keyword)?.get_password() {
        Ok(value) => Ok(Some(value)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(Error::internal(format!("Keychain: {e}"))),
    }
}

pub fn delete(project_id: &str, keyword: &str) -> Result<()> {
    match entry(project_id, keyword)?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(e) => Err(Error::internal(format!("Keychain: {e}"))),
    }
}

/// The environment variable a login is passed in: fixed per position, so no keyword text ends up in a variable name.
pub fn env_name(position: usize) -> String {
    format!("NTESTS_LOGIN_{position}")
}
