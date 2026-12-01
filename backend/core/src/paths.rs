//! Where ntests keeps its files. One data folder, shared by the desktop app and the CLI:
//! `NTESTS_HOME` if set, otherwise the user's data folder.

use std::path::PathBuf;

pub fn data_dir() -> PathBuf {
    std::env::var_os("NTESTS_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| dirs::data_dir().unwrap_or_else(std::env::temp_dir).join("ntests"))
}

pub fn app_db() -> PathBuf {
    data_dir().join("app.db")
}

/// The agent's workspace: it keeps one folder per site host in here.
pub fn sites_dir() -> PathBuf {
    data_dir().join("sites")
}

pub fn runs_dir() -> PathBuf {
    data_dir().join("runs")
}

/// Agents added besides the built-in site learner, one folder each with an `agent.json`.
pub fn agents_dir() -> PathBuf {
    data_dir().join("agents")
}

/// The folder an added agent may write to, its `{workspace}`.
pub fn work_dir(agent_id: &str) -> PathBuf {
    data_dir().join("work").join(agent_id)
}

pub fn profiles_dir() -> PathBuf {
    data_dir().join("profiles")
}

/// The host of an absolute URL, or None.
pub fn host_of(url: &str) -> Option<String> {
    let rest = url.split_once("://")?.1;
    let authority = rest.split(['/', '?', '#']).next()?;
    let host = authority.rsplit_once('@').map_or(authority, |(_, h)| h);
    let host = if host.starts_with('[') { host.split(']').next()?.trim_start_matches('[') } else { host.split(':').next()? };
    (!host.is_empty()).then(|| host.to_lowercase())
}

/// The folder the agent uses for a site: the host with anything but word characters, dots and dashes made `_`,
/// exactly as `run_learning_agent.py` names it.
pub fn site_dir(url: &str) -> Option<PathBuf> {
    let host = host_of(url)?;
    let safe: String = host.chars().map(|c| if c.is_alphanumeric() || c == '_' || c == '.' || c == '-' { c } else { '_' }).collect();
    Some(sites_dir().join(safe))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_is_read_like_the_agent_reads_it() {
        assert_eq!(host_of("https://Shop.Example.com:8443/a?b").as_deref(), Some("shop.example.com"));
        assert_eq!(host_of("http://user:pw@127.0.0.1:5000/").as_deref(), Some("127.0.0.1"));
        assert_eq!(host_of("http://[::1]:80/").as_deref(), Some("::1"));
        assert_eq!(host_of("example.com"), None);
        assert!(site_dir("http://[::1]/").unwrap().ends_with("__1"));
    }
}
