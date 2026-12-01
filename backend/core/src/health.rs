//! Is everything a run needs in place: Python, the agent folder, and a model that answers. Checked before every run, so
//! a run fails here with what to do, not minutes later inside Python.

use crate::models::{Check, Health, Settings};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

/// What marks the agents' folder (`agents/` in the repository): their command line, run as `python -m qa_agents.cli`.
pub const AGENT_SCRIPT: &str = "qa_agents/cli.py";

/// The agents' folder: the one set in Settings when it holds the agents, else the repository's own `agents/` folder
/// next to this backend, so a checkout runs without setting anything.
pub fn agent_dir(settings: &Settings) -> PathBuf {
    let set = PathBuf::from(settings.agent_dir.trim());
    let bundled = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..").join("agents");
    if !set.join(AGENT_SCRIPT).is_file() && bundled.join(AGENT_SCRIPT).is_file() {
        return bundled.canonicalize().unwrap_or(bundled);
    }
    set
}

/// `PYTHONPATH` for the agents: their package, and the browser-use library vendored beside it.
pub fn python_path(agent_dir: &Path) -> std::ffi::OsString {
    std::env::join_paths([agent_dir.to_path_buf(), agent_dir.join("vendor")]).unwrap_or_default()
}

/// Commands started without a console window flashing up on Windows.
pub fn quiet_command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    #[allow(unused_mut)]
    let mut command = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    command
}

/// The Python to use: the one set in settings, else a virtual environment next to or above the agent folder, else `python`.
pub fn python_for(settings: &Settings) -> PathBuf {
    if !settings.python.trim().is_empty() {
        return PathBuf::from(settings.python.trim());
    }
    let agent = agent_dir(settings);
    let inside = if cfg!(windows) { Path::new("Scripts").join("python.exe") } else { Path::new("bin").join("python") };
    [agent.join(".venv"), agent.join("..").join(".venv"), agent.join("venv")]
        .into_iter()
        .map(|venv| venv.join(&inside))
        .find(|p| p.is_file())
        .unwrap_or_else(|| PathBuf::from("python"))
}

fn check_python(python: &Path) -> Check {
    match quiet_command(python).arg("--version").output() {
        Ok(out) if out.status.success() => Check {
            name: "Python".into(),
            ok: true,
            detail: format!("{} at {}", String::from_utf8_lossy(&out.stdout).trim(), python.display()),
            fix: String::new(),
        },
        _ => Check {
            name: "Python".into(),
            ok: false,
            detail: format!("Could not run {}", python.display()),
            fix: "Set the Python of the agents' virtual environment in Settings.".into(),
        },
    }
}

fn check_agent(agent_dir: &Path) -> Check {
    let ok = agent_dir.join(AGENT_SCRIPT).is_file();
    let shown = agent_dir.display().to_string();
    Check {
        name: "Agents".into(),
        ok,
        detail: if ok { shown } else if shown.is_empty() { "No agent folder set".into() } else { format!("No {AGENT_SCRIPT} in {shown}") },
        fix: if ok { String::new() } else { "Set the agents folder (the repository's agents/, which holds qa_agents) in Settings.".into() },
    }
}

pub fn is_local(llm_url: &str) -> bool {
    llm_url.contains("127.0.0.1") || llm_url.contains("localhost")
}

/// One quick look, as the agents do: a local llama-server's /health, or a hosted API's /models.
pub fn model_answers(llm_url: &str) -> bool {
    let base = llm_url.trim_end_matches('/');
    let probe = if is_local(base) { format!("{}/health", base.trim_end_matches("/v1")) } else { format!("{base}/models") };
    let agent = ureq::Agent::config_builder().timeout_global(Some(Duration::from_secs(3))).build().new_agent();
    let mut request = agent.get(&probe);
    if let Ok(key) = std::env::var("LOCAL_LLM_API_KEY") {
        request = request.header("Authorization", &format!("Bearer {key}"));
    }
    matches!(request.call(), Ok(response) if response.status() == 200)
}

fn check_model(settings: &Settings) -> Check {
    let ok = model_answers(&settings.llm_url);
    let can_start = is_local(&settings.llm_url) && start_script(settings).is_some();
    Check {
        name: "Model".into(),
        ok,
        detail: if ok { format!("Answering at {}", settings.llm_url) } else { format!("Not answering at {}", settings.llm_url) },
        fix: match (ok, can_start) {
            (true, _) => String::new(),
            (false, true) => "Start the local model. Runs also start it themselves, which takes up to 3 minutes.".into(),
            (false, false) => "Start your model server, or set its URL in Settings.".into(),
        },
    }
}

pub fn start_script(settings: &Settings) -> Option<PathBuf> {
    let script = agent_dir(settings).join("scripts").join("start_llm.ps1");
    script.is_file().then_some(script)
}

/// Starts the local model with the agents' own script, without waiting for it to load.
pub fn start_model(settings: &Settings, vision: bool) -> crate::Result<()> {
    let script = start_script(settings).ok_or_else(|| crate::Error::not_ready("No scripts/start_llm.ps1 in the agent folder."))?;
    let mut command = quiet_command("powershell");
    command.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]).arg(script);
    if vision {
        command.arg("-Vision");
    }
    command.spawn()?;
    Ok(())
}

pub fn check(settings: &Settings) -> Health {
    let python = python_for(settings);
    let checks = vec![check_agent(&agent_dir(settings)), check_python(&python), check_model(settings)];
    // The model isn't needed to start: a run starts a local model itself
    let ready = checks.iter().filter(|c| c.name != "Model").all(|c| c.ok);
    Health { checks, ready, python: python.display().to_string(), data_dir: crate::paths::data_dir().display().to_string() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_agent_folder_says_what_to_do() {
        let check = check_agent(Path::new("Z:/nowhere"));
        assert!(!check.ok && check.fix.contains("qa_agents"));
    }

    #[test]
    fn python_is_found_in_a_virtual_environment_next_to_the_agents() {
        let dir = tempfile::tempdir().unwrap();
        let agents = dir.path().join("agents");
        let inside = if cfg!(windows) { Path::new(".venv/Scripts/python.exe") } else { Path::new(".venv/bin/python") };
        std::fs::create_dir_all(dir.path().join(inside).parent().unwrap()).unwrap();
        std::fs::create_dir_all(agents.join("qa_agents")).unwrap();
        std::fs::write(agents.join(AGENT_SCRIPT), "").unwrap();
        std::fs::write(dir.path().join(inside), "").unwrap();
        let settings = Settings { agent_dir: agents.display().to_string(), python: String::new(), ..Settings::default() };
        assert!(python_for(&settings).ends_with(inside.file_name().unwrap()));
        assert_eq!(python_for(&Settings { python: "C:/py.exe".into(), ..settings }), PathBuf::from("C:/py.exe"));
    }
}
