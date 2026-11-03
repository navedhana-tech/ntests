//! A real run of the fake agent in dev/fake-agent: started, followed line by line, ended with its exit code, and a
//! second one stopped by the user, which must end the process too. Skipped when no Python is installed.

use ntests_core::findings;
use ntests_core::models::{ProjectInput, RunOptions};
use ntests_core::runner::{self, Update};
use ntests_core::store::Store;
use std::path::Path;
use std::sync::{Arc, mpsc};
use std::time::Duration;

fn python() -> Option<&'static str> {
    ["python3", "python"].into_iter().find(|p| std::process::Command::new(p).arg("--version").output().is_ok_and(|o| o.status.success()))
}

#[test]
fn a_run_is_followed_to_its_end_and_a_stopped_run_ends_its_process() {
    let Some(python) = python() else { return };
    let home = tempfile::tempdir().unwrap();
    // Safe here: this test binary has one test, so nothing else reads the environment at the same time
    unsafe {
        std::env::set_var("NTESTS_HOME", home.path());
        std::env::set_var("NTESTS_FAKE_DELAY", "0.01");
        std::env::set_var("NTESTS_FAKE_JSON", "1");
    }
    let db = ntests_core::paths::app_db();
    let store = Store::open(&db).unwrap();
    let mut settings = store.settings().unwrap();
    settings.agent_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../dev/fake-agent").canonicalize().unwrap().display().to_string();
    settings.python = python.into();
    settings.llm_url = "http://127.0.0.1:9/v1".into();
    store.save_settings(&settings).unwrap();
    let project = store
        .create_project(&ProjectInput { name: "Shop".into(), url: "https://shop.test/".into(), environment: "staging".into(), ..Default::default() })
        .unwrap();
    let options = RunOptions { visits: 2, actions: 5, headless: true, allow_forms: false, vision: false };
    assert!(runner::start(&store, &db, &project, &RunOptions { allow_forms: true, ..options.clone() }, Arc::new(|_| {})).is_err(), "forms need the project's consent");

    let (sender, receiver) = mpsc::channel();
    let run = runner::start(&store, &db, &project, &options, Arc::new(move |u| drop(sender.send(u)))).unwrap();
    assert_eq!(run.status, "running");
    assert!(runner::start(&store, &db, &project, &options, Arc::new(|_| {})).is_err(), "one run per site at a time");
    let mut visits = 0;
    let ended = loop {
        match receiver.recv_timeout(Duration::from_secs(60)).expect("the run ends") {
            Update::Line { event: Some(e), .. } if e.kind == "visit" => visits += 1,
            Update::Ended { run } => break run,
            _ => {}
        }
    };
    assert_eq!((ended.status.as_str(), ended.exit_code, visits), ("completed", Some(0), 2));
    assert!(ended.summary.starts_with("2 visits"), "{}", ended.summary);
    assert!(runner::events_of(&ended).iter().any(|e| e.kind == "flow_started"), "the log rebuilds the run");
    let note = store.notifications(5).unwrap().into_iter().find(|n| n.run_id.as_deref() == Some(ended.id.as_str())).expect("a finished run is notified");
    assert!(!note.read && note.title.starts_with("Shop: "), "{}", note.title);

    // What the agent printed as JSON findings becomes findings, most severe first
    assert!(ended.summary.ends_with("2 findings reported"), "{}", ended.summary);
    let reported: Vec<_> = findings::of_project(&store, &project).unwrap().into_iter().filter(|f| f.kind == "reported").collect();
    assert_eq!(reported.iter().map(|f| f.severity.as_str()).collect::<Vec<_>>(), ["high", "low"]);
    assert_eq!(reported[0].page, "/checkout");

    unsafe { std::env::set_var("NTESTS_FAKE_DELAY", "1") };
    let slow = runner::start(&store, &db, &project, &options, Arc::new(|_| {})).unwrap();
    std::thread::sleep(Duration::from_millis(800));
    let stopped = runner::stop(&store, &slow.id).unwrap();
    assert_eq!(stopped.status, "stopped");
    std::thread::sleep(Duration::from_millis(800));
    assert!(!runner::pid_alive(slow.pid.unwrap()), "stopping ends the agent's process");
    assert_eq!(store.run(&slow.id).unwrap().status, "stopped", "its watcher doesn't overwrite how it ended");
}
