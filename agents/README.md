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
vendor/axe/           axe-core, the accessibility rules (drivers/web_audit.py), with its licence
benches/              Scores on local sites with answer keys, real approved sites, planted bugs, the model
scripts/start_llm.ps1 Starts the local model (llama-server)
```

```powershell
pip install -e ".[dev]"                 # the package and the qa command
python -m pytest -q -m "not slow"       # from this folder
python benches/run_accuracy_check.py --sites chain --runs 2 --headless
```
