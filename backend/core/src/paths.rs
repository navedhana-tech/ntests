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

/// The agents' workspace (their `QA_WORKSPACE`): one folder per project, named by its id, holding what they learned
/// (`site_memory.db`, the `website_knowledge/` package) and their test runs.
pub fn projects_dir() -> PathBuf {
    data_dir().join("projects")
}

pub fn project_dir(project_id: &str) -> PathBuf {
    projects_dir().join(project_id)
}

/// The package the agents export after every visit: what the app reads to show what they learned.
pub fn knowledge_dir(project_id: &str) -> PathBuf {
    project_dir(project_id).join("website_knowledge")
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_is_read_from_an_absolute_url() {
        assert_eq!(host_of("https://Shop.Example.com:8443/a?b").as_deref(), Some("shop.example.com"));
        assert_eq!(host_of("http://user:pw@127.0.0.1:5000/").as_deref(), Some("127.0.0.1"));
        assert_eq!(host_of("http://[::1]:80/").as_deref(), Some("::1"));
        assert_eq!(host_of("example.com"), None);
    }
}
