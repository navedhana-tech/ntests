"""Writes manual test plans and cases a person can follow."""

from __future__ import annotations

import csv
import io
import logging
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from browser_use.agents.paths import (
    _control_name,
    _path_title,
    plan_test_paths,
)
from browser_use.knowledge.consumers import (
    ManualTestIdea,
    ManualTestingConsumer,
    ManualTestingGuidance,
)
from browser_use.knowledge.views import (
    AutomationTransitionView,
    ManualLogicalElementView,
)

logger = logging.getLogger(__name__)


class ManualTestingPlan(BaseModel):
    """Structured exploratory manual test plan with explicit distinction between facts and suggestions."""
    website_id: str
    domain: str
    route_filter: str | None = None
    total_elements_cataloged: int = 0
    observed_routes: list[str] = Field(default_factory=list)
    measured_accessibility_gaps: list[dict[str, Any]] = Field(default_factory=list)
    locator_stability_issues: list[dict[str, Any]] = Field(default_factory=list)
    sparsely_explored_elements: list[dict[str, Any]] = Field(default_factory=list)
    suggested_test_ideas: list[ManualTestIdea] = Field(default_factory=list)
    human_verification_checklist: list[str] = Field(default_factory=list)
    methodology_disclaimer: str = (
        "Proposals in this plan are algorithmic suggestions to assist human manual testers "
        "and must not be treated as observed ground-truth facts."
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ManualTestCase(BaseModel):
    """A test a person can follow. source: 'observed' was seen working, 'suggested' was never run."""
    __test__ = False

    case_id: str
    title: str
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    expected_result: str
    source: Literal['observed', 'suggested'] = 'observed'


def _describe_step(tr: AutomationTransitionView) -> str:
    name = _control_name(tr)
    if tr.action_type == 'navigate':
        return f"Go to {tr.target_route}"
    if tr.action_type in ('input', 'fill', 'type'):
        text = str(tr.action_params.get('text') or '')
        return f"Enter your test value in '{name}'" if not text or 'REDACTED' in text else f"Enter '{text}' in '{name}'"
    if tr.action_type.startswith('select'):
        return f"Choose '{tr.action_params.get('text') or 'an option'}' in '{name}'"
    return f"{tr.action_type.capitalize()} '{name}'"


def manual_cases_to_markdown(cases: list[ManualTestCase]) -> str:
    lines = ['# Manual test cases', '']
    for case in cases:
        lines += [f"## {case.case_id}: {case.title}", f"Source: {case.source}", '', 'Preconditions:']
        lines += [f"- {p}" for p in case.preconditions]
        lines += ['', 'Steps:'] + [f"{i}. {s}" for i, s in enumerate(case.steps, 1)]
        lines += ['', f"Expected: {case.expected_result}", '']
    return '\n'.join(lines)


def manual_cases_to_csv(cases: list[ManualTestCase]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['ID', 'Title', 'Preconditions', 'Steps', 'Expected', 'Source'])
    for c in cases:
        writer.writerow([c.case_id, c.title, '; '.join(c.preconditions), ' | '.join(c.steps), c.expected_result, c.source])
    return out.getvalue()


class ManualTestingAgent:
    """
    Downstream agent entry point for manual QA engineers and exploratory testers.

    Responsibilities:
    - Retrieves testable element catalog across observed routes.
    - Pinpoints ambiguous locators, broken selectors, and missing accessibility names.
    - Proposes exploratory test ideas labeled strictly as suggestions, not observed facts.
    - Highlights unexercised or sparsely observed UI controls.
    - Strictly read-only: does not execute browser actions.
    """

    def __init__(
        self,
        website_id: str,
        store: Any | None = None,
        consumer: ManualTestingConsumer | None = None,
    ) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        self.website_id = website_id.strip()
        self.store = store
        if consumer is not None:
            self.consumer = consumer
        elif store is not None:
            self.consumer = store.get_manual_testing_consumer()
        else:
            raise ValueError("Either 'store' or 'consumer' must be provided.")

    def generate_test_plan(self, route: str | None = None) -> ManualTestingPlan:
        """Generates a structured exploratory test plan from persistent catalog observations."""
        guidance: ManualTestingGuidance = self.consumer.get_testing_guidance(
            website_id=self.website_id,
            route=route,
        )

        checklist: list[str] = []
        if guidance.elements_with_accessibility_gaps:
            checklist.append(
                f"Verify screen-reader support and audio announcements on {len(guidance.elements_with_accessibility_gaps)} element(s) with missing accessible names."
            )
        if guidance.elements_with_flaky_or_failed_locators:
            checklist.append(
                f"Manually inspect {len(guidance.elements_with_flaky_or_failed_locators)} element(s) with broken or ambiguous locators for dynamic DOM changes."
            )
        if guidance.unexplored_or_sparse_elements:
            checklist.append(
                f"Perform manual boundary and edge-case testing on {len(guidance.unexplored_or_sparse_elements)} sparsely explored control(s)."
            )

        return ManualTestingPlan(
            website_id=self.website_id,
            domain=guidance.domain,
            route_filter=route,
            total_elements_cataloged=guidance.total_elements_cataloged,
            observed_routes=guidance.testable_routes,
            measured_accessibility_gaps=guidance.elements_with_accessibility_gaps,
            locator_stability_issues=guidance.elements_with_flaky_or_failed_locators,
            sparsely_explored_elements=guidance.unexplored_or_sparse_elements,
            suggested_test_ideas=guidance.suggested_test_ideas,
            human_verification_checklist=checklist,
        )

    def generate_test_cases(self) -> list[ManualTestCase]:
        """Test cases a person can follow: verified paths first, then form checks to try."""
        if self.store is None:
            raise ValueError("Test cases need the knowledge store, not only a consumer.")
        transitions = self.store.get_automation_consumer().get_workflow_transitions(
            website_id=self.website_id, only_safe_for_test_generation=True, limit=5000,
        )
        cases = []
        for path in plan_test_paths(transitions):
            last = path[-1]
            expected = (
                f"The page {last.target_route} opens." if last.target_route != last.source_route
                else f"The action completes and the page stays on {last.source_route}."
            )
            cases.append(ManualTestCase(
                case_id=f"TC-{len(cases) + 1:03d}",
                title=_path_title(path),
                preconditions=[f"Open {path[0].source_route}"],
                steps=[_describe_step(tr) for tr in path],
                expected_result=expected,
                source='observed',
            ))

        dataset = self.store.export_observation_dataset(self.website_id)
        seen_forms = set()
        for snapshot in dataset.snapshots.values():
            route = urlsplit(snapshot.url).path or '/'
            for form in snapshot.form_structures:
                key = (route, form.get('id'), form.get('name'))
                if key in seen_forms:
                    continue
                seen_forms.add(key)
                for field in form.get('fields') or []:
                    name = field.get('label') or field.get('name') or field.get('id') or field.get('tag')
                    if field.get('required'):
                        check, expected = f"Leave '{name}' empty and submit", f"The form is not submitted and '{name}' is reported as required."
                    elif field.get('type') == 'email':
                        check, expected = f"Enter 'not-an-email' in '{name}' and submit", f"The form rejects the value in '{name}'."
                    else:
                        continue
                    cases.append(ManualTestCase(
                        case_id=f"TC-{len(cases) + 1:03d}",
                        title=f"{route}: {check}",
                        preconditions=[f"Open {route}"],
                        steps=[check],
                        expected_result=expected,
                        source='suggested',
                    ))
        return cases

    def get_element_details(self, logical_element_id: str) -> ManualLogicalElementView | None:
        """Retrieves in-depth details for a specific logical element."""
        return self.consumer.get_element(
            website_id=self.website_id,
            logical_element_id=logical_element_id,
        )
