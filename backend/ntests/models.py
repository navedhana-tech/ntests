"""What the app stores and sends to the screens. Fields are snake_case here and camelCase on the wire (`wire`, `from_wire`)."""

from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field
from typing import Any, TypeVar

LEARNER = 'learning'  # the built-in site learner's agent id

T = TypeVar('T')


def _camel(name: str) -> str:
    head, *rest = name.split('_')
    return head + ''.join(p.title() for p in rest)


def _snake(name: str) -> str:
    return re.sub(r'(?<!^)([A-Z])', r'_\1', name).lower()


def wire(value: Any) -> Any:
    """A dataclass (or a list or dict of them) as the JSON the screens get."""
    if hasattr(value, 'wire') and not isinstance(value, type):
        return value.wire()  # a type with its own shape on the wire, like an event without its empty fields
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {_camel(f.name): wire(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, (list, tuple)):
        return [wire(v) for v in value]
    if isinstance(value, dict):
        return {k: wire(v) for k, v in value.items()}
    return value


def from_wire(cls: type[T], data: dict[str, Any]) -> T:
    """A dataclass from camelCase JSON: missing fields keep their defaults, unknown ones are ignored."""
    names = {f.name for f in dataclasses.fields(cls) if f.init}  # pyright: ignore[reportArgumentType]
    return cls(**{_snake(k): v for k, v in data.items() if _snake(k) in names})


@dataclass
class Project:
    id: str
    name: str
    url: str
    environment: str  # local, staging or production
    allow_forms: bool
    field_values: dict[str, str]  # field keyword -> value typed into fields whose label, name or placeholder contains it
    logins: list[str]  # field keywords with a value kept in the OS keychain, like "password"
    notes: str
    created_at: str
    platform: str = 'web'  # what the app under test runs on: web, android. The manager staffs it with agents for it


@dataclass
class ProjectInput:
    name: str = ''
    url: str = ''
    environment: str = ''
    allow_forms: bool = False
    field_values: dict[str, str] = field(default_factory=dict)
    notes: str = ''
    platform: str = 'web'


@dataclass
class TestData:
    """What a person gets from outside the site, for the agents: a test inbox the client owns, read over IMAP, for the codes and
    links a site mails, and an authenticator's secret for two-factor sign-in. The password and the secret stay in the keychain:
    here only whether each is there."""
    __test__ = False
    imap_host: str = ''
    imap_user: str = ''
    imap_port: int = 993
    has_imap_password: bool = False
    has_totp_secret: bool = False


@dataclass
class RunOptions:
    visits: int = 0  # visits in a row; each one learns from the ones before
    actions: int = 0  # most actions in each visit
    headless: bool = False
    allow_forms: bool = False
    vision: bool = False  # send screenshots to the model for pages with little text
    agent: str = ''  # the agent to run; empty is the site learner
    values: dict[str, Any] = field(default_factory=dict)  # another agent's run options, by name, from its agent.json
    group_id: str = ''  # runs started together share it; empty starts a new group
    plan_id: str = ''  # the plan that started it, if any
    # The steps of its plan this one starts after (by number, earlier steps only); None: the step just before it, so a plan
    # runs one step after another unless it says otherwise; []: at the start, beside the first step
    after: list[int] | None = None
    focus: str = ''  # what to work on, sent as a hint at start (a staff member steers by its words)
    build: str = ''  # the build under test: the run is tagged with it, and a tester's results too
    files: dict[str, str] = field(default_factory=dict)  # files left in the run's inbox, by name, like assignment.md


@dataclass
class Run:
    id: str
    project_id: str
    status: str  # running, completed, failed, stopped or interrupted
    visits: int
    actions: int
    headless: bool
    allow_forms: bool
    vision: bool
    started_at: str
    log_path: str
    agent_id: str = LEARNER
    group_id: str = ''  # the id of the first run started with it, or its own
    plan_id: str = ''
    ended_at: str | None = None
    exit_code: int | None = None
    pid: int | None = None
    summary: str = ''  # why it ended, in a sentence
    build: str = ''  # the build it tested, for the release gate (gate.py)
    options: dict[str, Any] = field(default_factory=dict)  # the RunOptions it started with, so it can be resumed


@dataclass
class Plan:
    """Agents run one after another on a project; the scheduler that starts them is plans.py."""
    project_id: str
    name: str
    steps: list[RunOptions]  # each step is one agent's run, in the order they run
    id: str = ''
    schedule: str = ''  # empty, "hourly", "daily HH:MM" or "weekdays HH:MM", in local time
    stop_on_failure: bool = True
    gate: bool = False  # when it ends, the release gate judges its runs, as the build its steps name or a dated one
    last_started_at: str | None = None
    created_at: str = ''
    running: bool = False  # running in this process now; filled in when listed

    @staticmethod
    def from_wire(data: dict[str, Any]) -> Plan:
        plan = from_wire(Plan, {k: v for k, v in data.items() if k != 'running'})
        plan.steps = [s if isinstance(s, RunOptions) else from_wire(RunOptions, s) for s in plan.steps]
        return plan


@dataclass
class Settings:
    python: str = ''  # the Python that runs the agents; empty means found next to the agent folder
    agent_dir: str = field(default_factory=lambda: os.environ.get('NTESTS_AGENT_DIR', ''))
    llm_url: str = field(default_factory=lambda: os.environ.get('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1'))
    default_visits: int = 2
    default_actions: int = 40
    default_headless: bool = False
    theme: str = 'system'  # light, dark or system
    disabled_agents: list[str] = field(default_factory=list)  # agents turned off on the Agents page
    manager_llm_url: str = ''  # a stronger model just for the Project manager (manager.py); empty uses llm_url


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str  # what to do about it, when not ok


@dataclass
class Health:
    checks: list[Check]
    ready: bool
    python: str
    data_dir: str


@dataclass
class Notification:
    """Something the user should hear about, like a run that ended or a regression, kept until read or cleared."""
    id: int
    at: str
    tone: str  # pass, fail or info
    title: str
    body: str
    project_id: str | None
    run_id: str | None
    read: bool


@dataclass
class Evidence:
    """What a requirement's status rests on: a sentence, and the work order or ticket it came from."""
    text: str
    run_id: str = ''
    finding_id: str = ''


@dataclass
class Requirement:
    """One thing the client wants tested, as the Project manager planned it (manager.py)."""
    id: str
    text: str
    kind: str  # functional, journey, discovery, accessibility, speed, visual, security, automation or api
    agent: str = ''  # the staff member who takes it; empty: nobody on the team covers it (open_role says who would)
    open_role: str = ''  # the open role that would cover it, when nobody does, or does only part of it
    partial: bool = False  # the agent covers only part of it, like the Site analyst's automatic accessibility checks
    passing: str = ''  # what passing means
    needs: list[str] = field(default_factory=list)  # what it needs from you: forms, login
    note: str = ''  # why it was planned so, in the Project manager's words
    priority: str = 'P0'  # P0 must pass for a release (gate.py); P1 and P2 are reported, not required
    # After the work: passed, failed, blocked (couldn't be tested, and why) or not_covered; empty until the team reports back
    status: str = ''
    evidence: list[Evidence] = field(default_factory=list)
    retested: bool = False  # failed or not reached, and tried a second time without asking, as the signed-off plan allows


@dataclass
class Question:
    """Something the Project manager asks before the plan can be signed off."""
    id: str
    about: str  # forms or login
    text: str
    answer: str = ''  # forms: yes or no; login: added or later; empty until answered


@dataclass
class TestPlan:
    """The Project manager's plan from a client's requirements: who tests what, signed off by a person before anything runs."""
    project_id: str
    text: str  # the requirements as the person gave them
    requirements: list[Requirement] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    said: str = ''  # what the Project manager says about it
    source: str = 'rules'  # model: the model read the requirements; rules: it could not, so the rules did
    status: str = 'draft'  # draft or signed_off
    id: str = ''
    plan_id: str = ''  # the line it became, once signed off
    group_id: str = ''  # the job it started
    created_at: str = ''
    signed_at: str = ''
    report: str = ''  # the client report by requirement, in Markdown, once the job is over (manager.report)
    ended_at: str = ''
    gate: str = ''  # the release gate's verdict on the job's build (gate.py), like "No-go: build 41", once one is asked for
    gate_reasons: list[str] = field(default_factory=list)

    @staticmethod
    def from_wire(data: dict[str, Any]) -> TestPlan:
        plan = from_wire(TestPlan, data)
        plan.requirements = [from_wire(Requirement, r) for r in plan.requirements if isinstance(r, dict)]
        for r in plan.requirements:
            r.evidence = [from_wire(Evidence, e) for e in r.evidence if isinstance(e, dict)] if isinstance(r.evidence, list) else []
        plan.questions = [from_wire(Question, q) for q in plan.questions if isinstance(q, dict)]
        return plan
