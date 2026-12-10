"""Test plans: agents run one after another on a project, like "learn the site, then check accessibility", started by hand,
from the CLI, or on a schedule. A plan's runs share one group, so the run page shows them as lanes.

Schedules run while the desktop app (also from the tray) or `ntests serve` is open; a time missed while it was closed runs
once when it opens again the same day. For runs with nothing open, call `ntests plan run` from cron or CI."""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from datetime import time as clock
from pathlib import Path

from ntests import Error, gate, runner
from ntests.models import Plan, Run, RunOptions
from ntests.runner import Ended, Listener, PlanEnded
from ntests.store import Store, new_id, now


def parse_schedule(text: str) -> tuple[str, clock | None] | None:
    """("hourly", None), ("daily", HH:MM) or ("weekdays", HH:MM); None for no schedule."""
    text = text.strip()
    if not text:
        return None
    if text == 'hourly':
        return 'hourly', None
    kind, _, at = text.partition(' ')
    try:
        if kind not in ('daily', 'weekdays') or not _:
            raise ValueError
        return kind, datetime.strptime(at.strip(), '%H:%M').time()
    except ValueError:
        raise Error('invalid', f'A schedule is hourly, daily HH:MM or weekdays HH:MM, not "{text}".') from None


def due(schedule: tuple[str, clock | None], last: datetime, at: datetime) -> bool:
    """Whether a scheduled plan should start now (`at`, local time): its latest time slot has passed and it hasn't started
    since. A plan that never ran counts from when it was made, so a new plan waits for its first slot."""
    kind, slot_time = schedule
    if kind == 'hourly':
        return at - last >= timedelta(minutes=59)
    if kind == 'weekdays' and at.weekday() >= 5:
        return False
    slot = datetime.combine(at.date(), slot_time or clock())
    return at >= slot > last


def check(plan: Plan) -> None:
    if not plan.name.strip():
        raise Error('invalid', 'Give the plan a name.')
    if not 1 <= len(plan.steps) <= 10:
        raise Error('invalid', 'A plan has 1 to 10 steps.')
    parse_schedule(plan.schedule)
    if plan.steps[0].after:
        raise Error('invalid', 'The first step starts the plan: it waits for no other step.')
    for n, step in enumerate(plan.steps):
        if step.after is not None and any(not isinstance(a, int) or isinstance(a, bool) or not 0 <= a < n for a in step.after):
            raise Error('invalid', f'Step {n + 1} can only wait for steps before it.')


def save(store: Store, plan: Plan) -> Plan:
    """Saves a new plan or changes one, and returns it as stored."""
    check(plan)
    store.project(plan.project_id)
    plan = replace(plan, schedule=plan.schedule.strip())
    if not plan.id:
        plan.id, plan.created_at = new_id('pl'), now()
    else:
        before = store.plan(plan.id)
        plan.created_at, plan.project_id = before.created_at, before.project_id
    store.save_plan(plan)
    return store.plan(plan.id)


_lock = threading.Lock()
_running: set[str] = set()  # plans this process is running, so one isn't started twice at once


def is_running(plan_id: str) -> bool:
    with _lock:
        return plan_id in _running


def _step(plan: Plan, n: int, group_id: str) -> RunOptions:
    return replace(plan.steps[n], group_id=group_id, plan_id=plan.id)


def waits_for(plan: Plan, n: int) -> list[int]:
    """The steps a step starts after: the one before it, unless the step names others (or none)."""
    after = plan.steps[n].after
    return ([n - 1] if n else []) if after is None else after


def start(store: Store, db_path: Path, plan: Plan, listener: Listener) -> Run:
    """Starts a plan's first step, and every step that waits for nothing, and returns the first step's run; each other step
    starts once the steps it waits for have ended. The listener hears every step's lines and ends, then `PlanEnded`."""
    check(plan)
    with _lock:
        if plan.id in _running:
            raise Error('conflict', f'{plan.name} is already running.')
        _running.add(plan.id)
    endings: queue.Queue[Run] = queue.Queue()

    def follow(update) -> None:
        if isinstance(update, Ended):
            endings.put(update.run)
        listener(update)

    try:
        project = store.project(plan.project_id)
        first = runner.start(store, db_path, project, _step(plan, 0, ''), follow)
    except Error:
        with _lock:
            _running.discard(plan.id)
        raise
    store.set_plan_started(plan.id, now())
    group_id = first.group_id

    def go_on() -> None:
        running = {first.id: 0}  # run id -> its step
        ended: dict[int, Run | None] = {}
        results, ok, halted = [], True, False
        not_started = set(range(1, len(plan.steps)))
        step_store = Store(db_path)
        try:
            while True:
                # Start each step whose steps have all ended, unless the plan stops: a person stopped a step, or one failed
                # in a plan that stops on failure
                for n in sorted(not_started):
                    if halted or not all(w in ended for w in waits_for(plan, n)):
                        continue
                    not_started.discard(n)
                    try:
                        running[runner.start(step_store, db_path, project, _step(plan, n, group_id), follow).id] = n
                    except Error as e:
                        ok = False
                        results.append(f"step {n + 1} didn't start: {e.message}")
                        halted = halted or plan.stop_on_failure
                        ended[n] = None  # counted as ended, so a step waiting for it isn't left waiting forever
                if not running:
                    break
                run = endings.get()
                if run.id not in running:
                    continue
                n = running.pop(run.id)
                ended[n] = run
                results.append(f'{run.agent_id}: {run.summary or run.status}')
                failed = run.status != 'completed'
                ok = ok and not failed
                halted = halted or run.status == 'stopped' or (failed and plan.stop_on_failure)
        finally:
            step_store.close()
        skipped = len(not_started)
        summary = '\n'.join(results) + (f'\n{skipped} step(s) not run' if skipped else '')
        ok = ok and not skipped
        end_store = Store(db_path)
        try:
            if plan.gate:  # a nightly line ends with the gate's verdict on what it ran, kept in the build history
                build = next((s.build.strip() for s in plan.steps if s.build.strip()), '') or f'{plan.name}-{datetime.now():%Y%m%d-%H%M}'
                try:
                    verdict = gate.judge(end_store, project, build, job_id=group_id)
                    summary += f'\nRelease gate on build {build}: {verdict.said}'
                    ok = ok and verdict.verdict != gate.NO_GO
                except Error as e:
                    summary += f'\nRelease gate on build {build}: not judged, {e.message}'
            end_store.notify('pass' if ok else 'fail', f"{project.name}: plan {plan.name} {'finished' if ok else 'stopped early'}",
                             summary, project.id, group_id)
        finally:
            end_store.close()
        with _lock:
            _running.discard(plan.id)
        listener(PlanEnded(plan.id, group_id, ok, summary))

    threading.Thread(target=go_on, daemon=True).start()
    return first


def run_due(db_path: Path, listener: Listener, at: datetime | None = None) -> None:
    """Starts each scheduled plan whose time has come."""
    store = Store(db_path)
    try:
        for plan in store.plans(None):
            try:
                schedule = parse_schedule(plan.schedule)
                last = datetime.fromisoformat(plan.last_started_at or plan.created_at).astimezone().replace(tzinfo=None)
            except (Error, ValueError):
                continue
            if schedule is None or is_running(plan.id) or not due(schedule, last, at or datetime.now()):
                continue
            try:
                start(store, db_path, plan, listener)
            except Error as e:
                # Counted as started, so a plan that can't start isn't retried every 30 seconds
                store.set_plan_started(plan.id, now())
                store.notify('fail', f"Plan {plan.name} didn't start on schedule", e.message, plan.project_id, None)
    finally:
        store.close()


def run_scheduler(db_path: Path, listener: Listener) -> None:
    """Starts each scheduled plan when its time comes, checking twice a minute, for as long as this process runs."""
    def loop() -> None:
        while True:
            with contextlib.suppress(Exception):
                run_due(db_path, listener)
            time.sleep(30)

    threading.Thread(target=loop, daemon=True).start()
