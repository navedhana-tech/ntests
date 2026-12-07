//! Real runs of the fake agents in dev/fake-agent (a stand-in for the qa CLI): the learner and the tester started, followed
//! line by line, ended with their exit code, read back through the knowledge package, and a run stopped by the user,
//! which must end the process too. Skipped when no Python is installed.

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
    settings.agent_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../dev/fake-agent").canonicalize().unwrap().display().to_string();
    settings.python = python.into();
    settings.llm_url = "http://127.0.0.1:9/v1".into();
    store.save_settings(&settings).unwrap();
    let project = store
        .create_project(&ProjectInput { name: "Shop".into(), url: "https://shop.test/".into(), environment: "staging".into(), ..Default::default() })
        .unwrap();
    let options = RunOptions { visits: 2, actions: 5, headless: true, ..Default::default() };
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

    // A finding marked fixed that is seen on a later visit comes back open
    findings::triage(&store, &project, &reported[0].id, "fixed", "patched").unwrap();
    assert_eq!(findings::of_project(&store, &project).unwrap().iter().find(|f| f.id == reported[0].id).unwrap().status, "fixed");
    store.set_triage(&project.id, &reported[0].id, "fixed", "patched", reported[0].last_seen_visit - 1).unwrap();
    let back = findings::of_project(&store, &project).unwrap().into_iter().find(|f| f.id == reported[0].id).unwrap();
    assert!(back.status == "open" && back.note.starts_with("Came back"), "{back:?}");

    // A risky action's answer reaches only a question the agent is still asking, by its id
    let approvals = ntests_core::paths::project_dir(&project.id).join("approvals");
    std::fs::create_dir_all(&approvals).unwrap();
    std::fs::write(approvals.join("ab12.json"), r#"{"id": "ab12", "action": "delete"}"#).unwrap();
    for bad in ["", "../ab12", "ab12/../x", "zz", "cd34"] {
        assert!(ntests_core::api::answer_approval(project.id.clone(), bad.into(), true).is_err(), "{bad:?} is refused");
    }
    assert_eq!(ntests_core::api::pending_approvals(project.id.clone()).unwrap().len(), 1);
    ntests_core::api::answer_approval(project.id.clone(), "ab12".into(), false).unwrap();
    assert_eq!(std::fs::read_to_string(approvals.join("ab12.answer")).unwrap(), "no");

    // What the learner exported is read back from its knowledge package, never from its database
    let site = ntests_core::knowledge::Site::open(&project).unwrap().expect("the learner exported a package");
    assert_eq!(site.visits().len(), 2);
    assert!(site.pages().len() > 5 && site.flows().iter().any(|f| f.verdict == "worked" && f.history.len() == 2), "each flow's verdict per visit");
    assert_eq!(site.overview().visits, 2);

    // The functional tester tests what was learned: a flow that broke since is a high finding of its own
    unsafe { std::env::set_var("NTESTS_FAKE_BREAK", "register") };
    let (sender, receiver) = mpsc::channel();
    let tester = RunOptions { agent: "functional".into(), ..Default::default() };
    runner::start(&store, &db, &project, &tester, Arc::new(move |u| drop(sender.send(u)))).unwrap();
    let tested = loop {
        if let Update::Ended { run } = receiver.recv_timeout(Duration::from_secs(60)).expect("the test run ends") {
            break run;
        }
    };
    unsafe { std::env::remove_var("NTESTS_FAKE_BREAK") };
    assert_eq!((tested.status.as_str(), tested.agent_id.as_str()), ("completed", "functional"), "{}", tested.summary);
    let bugs: Vec<_> = findings::of_project(&store, &project).unwrap().into_iter().filter(|f| f.agent == "functional").collect();
    assert!(bugs.len() == 1 && bugs[0].severity == "high" && bugs[0].title.starts_with("Register"), "{bugs:?}");

    unsafe { std::env::set_var("NTESTS_FAKE_DELAY", "1") };
    let slow = runner::start(&store, &db, &project, &options, Arc::new(|_| {})).unwrap();
    std::thread::sleep(Duration::from_millis(800));
    let stopped = runner::stop(&store, &slow.id).unwrap();
    assert_eq!(stopped.status, "stopped");
    std::thread::sleep(Duration::from_millis(800));
    assert!(!runner::pid_alive(slow.pid.unwrap()), "stopping ends the agent's process");
    assert_eq!(store.run(&slow.id).unwrap().status, "stopped", "its watcher doesn't overwrite how it ended");

    // An added agent runs beside the learner, in one group, with its options from agent.json
    unsafe { std::env::set_var("NTESTS_FAKE_DELAY", "0.01") };
    let example = Path::new(env!("CARGO_MANIFEST_DIR")).join("../dev/example-agent");
    let installed = ntests_core::paths::agents_dir().join("example-checker");
    std::fs::create_dir_all(&installed).unwrap();
    for file in ["agent.json", "check.py"] {
        std::fs::copy(example.join(file), installed.join(file)).unwrap();
    }
    let (sender, receiver) = mpsc::channel();
    let listener: runner::Listener = Arc::new(move |u| drop(sender.send(u)));
    let learner = runner::start(&store, &db, &project, &options, listener.clone()).unwrap();
    let checker_options = RunOptions {
        agent: "example-checker".into(),
        values: [("level".to_string(), "AAA".into()), ("strict".to_string(), true.into())].into(),
        group_id: learner.group_id.clone(),
        ..Default::default()
    };
    let checker = runner::start(&store, &db, &project, &checker_options, listener).unwrap();
    assert!(runner::start(&store, &db, &project, &checker_options, Arc::new(|_| {})).is_err(), "one run per agent per project");
    assert_eq!(store.group(&learner.group_id).unwrap().iter().map(|r| r.agent_id.as_str()).collect::<Vec<_>>(), ["learning", "example-checker"]);
    let mut ended = vec![];
    while ended.len() < 2 {
        if let Update::Ended { run } = receiver.recv_timeout(Duration::from_secs(60)).expect("both runs end") {
            ended.push(run);
        }
    }
    let checked = ended.iter().find(|r| r.id == checker.id).unwrap();
    assert_eq!(checked.status, "completed", "{}", checked.summary);
    assert_eq!(checked.summary, "Checked 3 pages against WCAG AAA, 3 findings reported");
    let all = findings::of_project(&store, &project).unwrap();
    assert_eq!(all.iter().filter(|f| f.agent == "example-checker").count(), 3, "the strict option reached the agent");
    assert!(all.iter().any(|f| f.agent == "learning" && f.kind == "reported"), "the learner's own reports stay its own");

    // A plan runs its steps one after another, in one group, and says how it went
    let plan = ntests_core::plans::save(
        &store,
        ntests_core::plans::Plan {
            id: String::new(),
            project_id: project.id.clone(),
            name: "Nightly".into(),
            steps: vec![options.clone(), RunOptions { agent: "example-checker".into(), ..Default::default() }],
            schedule: "daily 02:00".into(),
            stop_on_failure: true,
            last_started_at: None,
            created_at: String::new(),
            running: false,
        },
    )
    .unwrap();
    let run_plan = |plan: &ntests_core::plans::Plan| {
        let (sender, receiver) = mpsc::channel();
        let first = ntests_core::plans::start(&store, &db, plan, Arc::new(move |u| drop(sender.send(u)))).unwrap();
        assert!(ntests_core::plans::start(&store, &db, plan, Arc::new(|_| {})).is_err(), "a plan runs once at a time");
        let mut ended = vec![];
        loop {
            match receiver.recv_timeout(Duration::from_secs(60)).expect("the plan ends") {
                Update::Ended { run } => ended.push(run),
                Update::PlanEnded { ok, group_id, .. } => {
                    assert_eq!(group_id, first.group_id);
                    break (ok, ended);
                }
                _ => {}
            }
        }
    };
    let (ok, ended) = run_plan(&plan);
    assert!(ok);
    assert_eq!(ended.iter().map(|r| r.agent_id.as_str()).collect::<Vec<_>>(), ["learning", "example-checker"], "in order");
    assert!(ended[1].started_at >= ended[0].ended_at.clone().unwrap(), "the second step starts after the first ends");
    assert!(ended.iter().all(|r| r.plan_id == plan.id && r.group_id == ended[0].group_id));
    assert!(store.plan(&plan.id).unwrap().last_started_at.is_some());

    unsafe { std::env::set_var("NTESTS_FAKE_FAIL", "1") };
    let (ok, ended) = run_plan(&plan);
    unsafe { std::env::remove_var("NTESTS_FAKE_FAIL") };
    assert!(!ok);
    assert_eq!(ended.len(), 1, "a failed step stops the plan");
    let note = store.notifications(5).unwrap().into_iter().next().unwrap();
    assert!(note.title.contains("plan Nightly stopped early"), "{}", note.title);
}
