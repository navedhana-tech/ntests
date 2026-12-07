# agents

The Python side of ntests: the QA agents and the browser library they drive. The desktop app runs them through
`qa_agents.cli`; they also run on their own with `.\qa.cmd` (see [../docs/agents/cli-commands.md](../docs/agents/cli-commands.md)).

```
qa_agents/
  cli.py              The qa command: projects, learn, test, knowledge, report, bugs, bench, doctor
  events.py           JSON lines for a program that runs the agents (--json)
  paths.py            Where things are; QA_HOME moves the data folder
  learning_agent/     Learns a site over visits and exports the knowledge package (knowledge.py). README inside
  functional/         Designs test cases from the package, runs them, triages and confirms bugs
  knowledge/          The site memory graph (SQLite + NetworkX)
  exploration/        The safety gate and typed browser actions
  llm/                The local model client and the check that it answers
  tests/              Tests of the CLI and the functional agent
vendor/browser_use/   The browser-use library. Kept apart from our code so it can be compared with upstream
benches/              Scores on local sites with answer keys, real approved sites, planted bugs, the model
scripts/start_llm.ps1 Starts the local model (llama-server)
```

`vendor/browser_use` carries a few changes of ours. They came from these commits of the old agents repository
(`E:\Research_Proects\browser-kernal\browser_use`): `68e6a35` no logo screen on blank tabs, `f0f78b7` real new tabs,
cached answers and a shorter click wait, `77d960b` locators and evidence, alert stall, `bfb9a22` coverage, speed and
safety fixes. Look there before updating the library.
Made here since (each marked `ntests patch` in the code): `browser/watchdogs/popups_watchdog.py` lets whoever drives the
browser answer the site's OK/Cancel boxes, as it pressed OK on every confirm, "Delete this record?" included; and
`browser/session.py` has `answer_dialogs_with()` for that. Our own code works around one more library bug:
`viewport_threshold=None` skipped iframe coordinates, so paint-order filtering dropped real controls (`WHOLE_PAGE` in
`qa_agents/learning_agent/browser_actions.py`).

```powershell
pip install -e ".[dev]"                 # both packages, and the qa command
python -m pytest -q -m "not slow"       # from this folder
python benches/run_accuracy_check.py --sites chain --runs 2 --headless
```
