# How an agent talks to ntests

> Version 2, for many agents in a row and in parallel, is designed in [AGENT_PROTOCOL_V2.md](AGENT_PROTOCOL_V2.md). Its
> first part works today: an agent whose `agent.json` has `"protocol": {"min": 1, "max": 2}` gets its stdin kept open,
> receives `welcome` at start and `cancel` (then 30 s before it is killed) when a person stops it, and may print
> version 2 envelopes. Once it prints a version 2 `hello`, its plain lines are only output. The built-in agents speak
> version 2. Everything below still holds for version 1 agents.

The built-in agents (the site learner, the functional tester and the Playwright tests) are the `qa` command line in `agents/`, started
as in [ARCHITECTURE.md](ARCHITECTURE.md); with `--json` they print the lines below. Any other agent is a folder with an
`agent.json` under `<data folder>/agents` and follows the same rules.

An agent is any program. ntests starts it with the command from its `agent.json`, reads what it prints on stdout and
stderr line by line, and keeps every line in the run's log. To be understood, an agent prints **one JSON object per
line**. Anything else it prints is kept and shown as raw output, so plain logging is fine alongside.

```json
{"type": "visit", "number": 1, "text": "Visit 1 to https://shop.test/"}
{"type": "page_understood", "text": "/checkout: Pay for the items in the basket"}
{"type": "flow_started", "text": "Pay with a test card", "importance": 5}
{"type": "flow_result", "text": "Order confirmation shown", "verdict": "worked"}
{"type": "finding", "severity": "high", "text": "Checkout button has no accessible name", "page": "/checkout",
 "evidence": "<button class=\"btn-primary\"><svg/></button>", "nextStep": "Tab to the button with a screen reader on."}
{"type": "done", "text": "Checked 12 pages"}
```
(Each object goes on one line; the finding above is wrapped here only to be read.)

## Fields

| Field | For | Meaning |
|---|---|---|
| `type` | every line | What happened, from the list below. Required. |
| `text` | every line | It in a sentence. For a finding, its title. |
| `verdict` | `flow_result`, `journey` | `worked`, `did_not_work` or `unclear` |
| `importance` | `flow_started` | 1 to 5 |
| `replay` | `flow_started` | true when a known flow is checked again |
| `number` | `visit`, `finding` | The visit it belongs to |
| `rule` | `understood` | A rule the result shows, like "An email registers once" |
| `severity` | `finding` | `high`, `medium` or `low`; medium when missing |
| `page` | `finding` | Where, like `/checkout` |
| `evidence` | `finding` | What was seen |
| `nextStep` | `finding` | What a tester should do to confirm it |

Unknown fields are ignored, so an agent can print more for its own use.

## Types

- `visit`: a new pass over the site starts.
- `page_opened`, `page_understood`: a page was opened, or read and understood.
- `page_visited`: a page this visit reached, once per page per visit, whether it was known before or not. `text` and `page`
  are the page's kind, like `/orders/{id}` (never its full address); `known` says whether an earlier visit had seen it.
  The pages one role reaches can be set against another's from these.
- `flow_started`, `flow_result`: something is tried, and how it went. A result belongs to the flow started before it.
- `understood`, `refused`, `surprise`, `experiment`, `journey`, `overview`: what the site learner reports; other
  agents may use them too.
- `finding`: something a tester should look at. It appears in the project's Findings, where it can be triaged like
  any other. Findings come from the project's latest completed run, and the same title and page keep the same
  finding, so a triage holds across runs.
- `note`: anything worth showing as progress.
- `error`: a step failed, the run goes on. `fatal`: the agent stops; say why.
- `done`: the agent finished its work.

A `type` ntests doesn't know yet is shown as a note, so an agent can add types before the app learns them.

## Exit code

0 when the agent did its work, whatever it found. Anything else marks the run failed. Findings don't need a non-zero
exit: `ntests run` exits 2 when a run reports a `high` finding, so CI can stop on it.

## Options

Each option in `agent.json` reaches the agent as `--name value`, and a `bool` that is on as `--name` alone (off
passes nothing). The run dialog shows them as fields; `ntests run --agent <id> --set name=value` sets them from the
CLI. An option with `"needsConsent": true` can be on only when the project allows submitting forms.

## Environment

The agent runs in its own folder. Test logins of the project arrive as environment variables named in the site
profile (`--profile`), never as arguments. `LOCAL_LLM_BASE_URL` is the model address set in ntests.
