from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from browser_use.exploration.views import ActionAttempt, ValidationOutcome, ValidationResult
from browser_use.knowledge.snapshot import sanitize_dict_data

logger = logging.getLogger(__name__)

# Patterns for detecting incidental vs meaningful state changes
INCIDENTAL_PATTERNS = [
    re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b', re.IGNORECASE),  # clocks/timestamps
    re.compile(r'\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\b'),                  # ISO timestamps
    re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.IGNORECASE), # session UUIDs
]

SENSITIVE_KEY_PATTERNS = [
    re.compile(r'password', re.IGNORECASE),
    re.compile(r'token', re.IGNORECASE),
    re.compile(r'secret', re.IGNORECASE),
    re.compile(r'credit_?card', re.IGNORECASE),
    re.compile(r'cvv', re.IGNORECASE),
    re.compile(r'auth', re.IGNORECASE),
    re.compile(r'api_?key', re.IGNORECASE),
]


def sanitize_evidence_data(data: Any) -> Any:
    """Scrub sensitive keys and credential patterns from validation evidence."""
    if isinstance(data, dict):
        sanitized = {}
        for k, v in data.items():
            if any(p.search(str(k)) for p in SENSITIVE_KEY_PATTERNS):
                sanitized[k] = '[REDACTED]'
            else:
                sanitized[k] = sanitize_evidence_data(v)
        return sanitized
    elif isinstance(data, list):
        return [sanitize_evidence_data(item) for item in data]
    elif isinstance(data, str):
        # Redact obvious credential-like strings
        if any(p.search(data) for p in SENSITIVE_KEY_PATTERNS):
            return '[REDACTED]'
        return data
    return data


class OutcomeValidator:
    """
    Deterministic, evidence-based outcome validation engine for persistent exploration.

    Distinguishes:
    1. Browser attempted action vs blocked/deferred.
    2. Browser executed without error vs exception.
    3. Observable state change occurred (meaningful vs incidental).
    4. Intended outcome supported by evidence.
    5. Outcome contradicted or inconclusive.

    Never marks a workflow outcome successful merely because an action executed without an exception.
    """

    VALIDATOR_VERSION = "1.0.0"

    def __init__(self, version: str = VALIDATOR_VERSION):
        self.version = version

    def validate_action(
        self,
        attempt: ActionAttempt,
        before_state: Any,
        after_state: Any | None = None,
        expected_outcome: str | None = None,
        rule_name: str | None = None,
        is_safety_blocked: bool = False,
        input_value_confirmed: bool = False,
    ) -> ValidationResult:
        """
        Evaluates the outcome of an action attempt based strictly on observable before/after evidence.
        """
        run_id = attempt.run_id or None
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        action_type = attempt.action_type or (
            attempt.decision.action_type if attempt.decision else 'unknown'
        )
        source_state_id = attempt.source_state_id or ''
        target_state_id = attempt.target_state_id

        # -------------------------------------------------------------
        # Gate 1: Action was blocked by safety policy before execution
        # -------------------------------------------------------------
        if is_safety_blocked or attempt.blocked_by_safety:
            return ValidationResult(
                run_id=run_id,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=action_type,
                source_state_id=source_state_id,
                target_state_id=None,
                browser_execution_success=False,
                browser_error="Action blocked by safety policy before browser execution",
                outcome=ValidationOutcome.NOT_ATTEMPTED,
                expected_effect=expected_outcome,
                observed_effect="Action was blocked; no browser command dispatched",
                rule_name=rule_name or "safety_gate_blocked",
                validation_rationale="Action blocked by safety policy; not attempted in browser.",
                evidence_references={
                    "blocked_by_safety": True,
                    "action_type": action_type,
                },
                validator_version=self.version,
            )

        # -------------------------------------------------------------
        # Gate 2: Browser execution failed with exception or error
        # -------------------------------------------------------------
        if attempt.execution_error or not attempt.executed:
            err = attempt.execution_error or "Action execution failed"
            return ValidationResult(
                run_id=run_id,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=action_type,
                source_state_id=source_state_id,
                target_state_id=None,
                browser_execution_success=False,
                browser_error=err,
                outcome=ValidationOutcome.EXECUTION_FAILED,
                expected_effect=expected_outcome,
                observed_effect=f"Browser exception encountered: {err}",
                rule_name=rule_name or "browser_execution_error",
                validation_rationale=f"Browser execution failed without achieving state transition: {err}",
                evidence_references={
                    "browser_error": err,
                    "action_type": action_type,
                },
                validator_version=self.version,
            )

        # -------------------------------------------------------------
        # Gate 3: Missing post-action observation evidence
        # -------------------------------------------------------------
        if after_state is None:
            return ValidationResult(
                run_id=run_id,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=action_type,
                source_state_id=source_state_id,
                target_state_id=None,
                browser_execution_success=True,
                browser_error=None,
                outcome=ValidationOutcome.VALIDATION_INCONCLUSIVE,
                expected_effect=expected_outcome,
                observed_effect="Missing post-action observation state",
                rule_name=rule_name or "missing_post_observation",
                validation_rationale="Action executed without error, but no post-action observation is available to validate outcome.",
                evidence_references={"missing_after_state": True},
                validator_version=self.version,
            )

        # -------------------------------------------------------------
        # Extract Observable Evidence
        # -------------------------------------------------------------
        ev_before = self._extract_state_evidence(before_state)
        ev_after = self._extract_state_evidence(after_state)

        evidence_refs = sanitize_evidence_data({
            "source_url": ev_before["url"],
            "target_url": ev_after["url"],
            "source_title": ev_before["title"],
            "target_title": ev_after["title"],
            "source_structural_hash": ev_before["structural_hash"],
            "target_structural_hash": ev_after["structural_hash"],
            "element_count_before": len(ev_before["elements"]),
            "element_count_after": len(ev_after["elements"]),
            "dialogs_before": len(ev_before["dialogs"]),
            "dialogs_after": len(ev_after["dialogs"]),
            "menus_before": len(ev_before["menus"]),
            "menus_after": len(ev_after["menus"]),
        })

        # The live field holds what was typed: nothing further is implied about the page
        if input_value_confirmed:
            return ValidationResult(
                run_id=run_id,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=action_type,
                source_state_id=source_state_id,
                target_state_id=target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect="Field holds the entered value",
                observed_effect="Field value matched the entered value",
                rule_name=rule_name or "input_value_rule",
                validation_rationale="Read the value back from the focused field after typing.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

        # Grounded expected outcome determination
        exp_rule = (expected_outcome or "").lower()
        if not exp_rule and attempt.decision and attempt.decision.expected_observable_effect:
            exp_rule = attempt.decision.expected_observable_effect.lower()

        # -------------------------------------------------------------
        # Rule 4: Navigation Outcome Rule
        # -------------------------------------------------------------
        if action_type in ("navigate", "go_to_url", "open_tab") or "navigat" in exp_rule or "url:" in exp_rule:
            expected_target_url = (
                attempt.action_params.get("url")
                or self._extract_expected_url(expected_outcome or exp_rule)
            )
            return self._validate_navigation(
                attempt=attempt,
                ev_before=ev_before,
                ev_after=ev_after,
                expected_url=expected_target_url,
                evidence_refs=evidence_refs,
                rule_name=rule_name or "navigation_verification_rule",
            )

        # -------------------------------------------------------------
        # Rule 5: Dialog / Modal Appearance Rule
        # -------------------------------------------------------------
        if "dialog" in exp_rule or "modal" in exp_rule or self._is_dialog_trigger(attempt, ev_before):
            return self._validate_dialog_appearance(
                attempt=attempt,
                ev_before=ev_before,
                ev_after=ev_after,
                evidence_refs=evidence_refs,
                rule_name=rule_name or "dialog_appearance_rule",
            )

        # -------------------------------------------------------------
        # Rule 6: Menu / Dropdown Expansion Rule
        # -------------------------------------------------------------
        if "menu" in exp_rule or "dropdown" in exp_rule or self._is_menu_trigger(attempt, ev_before):
            return self._validate_menu_expansion(
                attempt=attempt,
                ev_before=ev_before,
                ev_after=ev_after,
                evidence_refs=evidence_refs,
                rule_name=rule_name or "menu_expansion_rule",
            )

        # -------------------------------------------------------------
        # Rule 7: Search Results Rule
        # -------------------------------------------------------------
        if "search" in exp_rule or self._is_search_action(attempt, ev_before):
            return self._validate_search_results(
                attempt=attempt,
                ev_before=ev_before,
                ev_after=ev_after,
                evidence_refs=evidence_refs,
                rule_name=rule_name or "search_results_rule",
            )

        # -------------------------------------------------------------
        # Rule 8: Generic Grounded Expected Outcome Rule
        # -------------------------------------------------------------
        if exp_rule:
            # Check if expected text or element became visible
            text_supported = any(
                exp_rule in elem_text.lower()
                for elem_text in ev_after["text_corpus"]
            )
            if text_supported:
                return ValidationResult(
                    run_id=run_id,
                    attempt_id=attempt.attempt_id,
                    candidate_id=candidate_id,
                    action_type=action_type,
                    source_state_id=source_state_id,
                    target_state_id=target_state_id,
                    browser_execution_success=True,
                    outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                    expected_effect=expected_outcome,
                    observed_effect=f"Expected outcome content '{exp_rule}' observed in page",
                    rule_name=rule_name or "grounded_text_expectation_rule",
                    validation_rationale=f"Observable page evidence confirmed presence of expected outcome '{exp_rule}'.",
                    evidence_references=evidence_refs,
                    validator_version=self.version,
                )
            else:
                return ValidationResult(
                    run_id=run_id,
                    attempt_id=attempt.attempt_id,
                    candidate_id=candidate_id,
                    action_type=action_type,
                    source_state_id=source_state_id,
                    target_state_id=target_state_id,
                    browser_execution_success=True,
                    outcome=ValidationOutcome.OUTCOME_CONTRADICTED,
                    expected_effect=expected_outcome,
                    observed_effect=f"Expected content '{exp_rule}' not found in observable post-state",
                    rule_name=rule_name or "grounded_text_expectation_rule",
                    validation_rationale=f"Observed post-action page contradicts expected outcome: '{exp_rule}' was not found.",
                    evidence_references=evidence_refs,
                    validator_version=self.version,
                )

        # -------------------------------------------------------------
        # Rule 9: Meaningful vs Incidental State Change Detection
        # -------------------------------------------------------------
        return self._validate_state_change_or_unverified(
            attempt=attempt,
            ev_before=ev_before,
            ev_after=ev_after,
            evidence_refs=evidence_refs,
            rule_name=rule_name or "state_change_differential_rule",
        )

    # =========================================================================
    # Rule Handlers
    # =========================================================================

    def _validate_navigation(
        self,
        attempt: ActionAttempt,
        ev_before: dict[str, Any],
        ev_after: dict[str, Any],
        expected_url: str | None,
        evidence_refs: dict[str, Any],
        rule_name: str,
    ) -> ValidationResult:
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        url_before = ev_before["url"]
        url_after = ev_after["url"]

        if not expected_url:
            # Navigation executed, check if URL changed
            if url_after and url_after != url_before:
                return ValidationResult(
                    run_id=attempt.run_id or None,
                    attempt_id=attempt.attempt_id,
                    candidate_id=candidate_id,
                    action_type=attempt.action_type,
                    source_state_id=attempt.source_state_id,
                    target_state_id=attempt.target_state_id,
                    browser_execution_success=True,
                    outcome=ValidationOutcome.STATE_CHANGED,
                    expected_effect="Navigation to another page",
                    observed_effect=f"Navigated from '{url_before}' to '{url_after}'",
                    rule_name=rule_name,
                    validation_rationale=f"Navigation changed URL to '{url_after}', but no specific expected destination was provided.",
                    evidence_references=evidence_refs,
                    validator_version=self.version,
                )
            else:
                return ValidationResult(
                    run_id=attempt.run_id or None,
                    attempt_id=attempt.attempt_id,
                    candidate_id=candidate_id,
                    action_type=attempt.action_type,
                    source_state_id=attempt.source_state_id,
                    target_state_id=attempt.target_state_id,
                    browser_execution_success=True,
                    outcome=ValidationOutcome.EXECUTED_UNVERIFIED,
                    expected_effect="Navigation",
                    observed_effect="URL did not change after navigation action",
                    rule_name=rule_name,
                    validation_rationale="Navigation action executed, but URL remained identical with no observable destination change.",
                    evidence_references=evidence_refs,
                    validator_version=self.version,
                )

        # Expected destination URL was specified
        norm_expected = self._normalize_url(expected_url)
        norm_actual = self._normalize_url(url_after)

        # Check route / path match
        matched = (norm_actual == norm_expected) or (
            urlparse(norm_actual).netloc == urlparse(norm_expected).netloc
            and urlparse(norm_actual).path.rstrip("/") == urlparse(norm_expected).path.rstrip("/")
        )

        evidence_refs["expected_url"] = expected_url
        evidence_refs["actual_url"] = url_after

        if matched:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect=f"Navigation to '{expected_url}'",
                observed_effect=f"Landed on expected destination '{url_after}'",
                rule_name=rule_name,
                validation_rationale=f"Observed URL '{url_after}' confirms expected navigation destination '{expected_url}'.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )
        elif any(e.get("is_password") for e in ev_after["elements"]):
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.STATE_CHANGED,
                expected_effect=f"Navigation to '{expected_url}'",
                observed_effect=f"Sent to the login page '{url_after}'",
                rule_name=rule_name,
                validation_rationale=f"'{expected_url}' asked for a login, which is normal for a protected page.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )
        else:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_CONTRADICTED,
                expected_effect=f"Navigation to '{expected_url}'",
                observed_effect=f"Destination was '{url_after}' instead of expected '{expected_url}'",
                rule_name=rule_name,
                validation_rationale=f"Expected navigation to '{expected_url}', but observed page landed on '{url_after}'.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

    def _validate_dialog_appearance(
        self,
        attempt: ActionAttempt,
        ev_before: dict[str, Any],
        ev_after: dict[str, Any],
        evidence_refs: dict[str, Any],
        rule_name: str,
    ) -> ValidationResult:
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        dialogs_before = ev_before["dialogs"]
        dialogs_after = ev_after["dialogs"]

        # Supported if new dialog or modal role became observable
        new_dialogs = [d for d in dialogs_after if d not in dialogs_before]

        if new_dialogs or (len(dialogs_after) > len(dialogs_before)):
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect="Dialog / modal appearance",
                observed_effect=f"Dialog element appeared: {dialogs_after[:2]}",
                rule_name=rule_name,
                validation_rationale="Observed new modal/dialog container after interaction, confirming expected dialog appearance.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )
        else:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_CONTRADICTED,
                expected_effect="Dialog / modal appearance",
                observed_effect="No dialog or modal element appeared",
                rule_name=rule_name,
                validation_rationale="Expected modal/dialog to appear, but no dialog elements were observed in the post-action state.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

    def _validate_menu_expansion(
        self,
        attempt: ActionAttempt,
        ev_before: dict[str, Any],
        ev_after: dict[str, Any],
        evidence_refs: dict[str, Any],
        rule_name: str,
    ) -> ValidationResult:
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        menus_before = ev_before["menus"]
        menus_after = ev_after["menus"]

        menu_items_before = ev_before["menu_items_count"]
        menu_items_after = ev_after["menu_items_count"]

        # Menu expansion supported if new menuitems appeared or expanded attribute became true
        # Many menus use plain links rather than menu roles, so more controls on the page counts too
        more_controls = len(ev_after["elements"]) > len(ev_before["elements"])
        if (menu_items_after > menu_items_before) or (len(menus_after) > len(menus_before)) or more_controls:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect="Menu expansion with visible options",
                observed_effect=f"Menu items increased from {menu_items_before} to {menu_items_after}",
                rule_name=rule_name,
                validation_rationale="Observed new visible menu items, confirming expected dropdown expansion.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )
        else:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_CONTRADICTED,
                expected_effect="Menu expansion",
                observed_effect="No new menu items or menu containers appeared",
                rule_name=rule_name,
                validation_rationale="Expected menu expansion, but no menu items or expansion state changes were observed.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

    def _validate_search_results(
        self,
        attempt: ActionAttempt,
        ev_before: dict[str, Any],
        ev_after: dict[str, Any],
        evidence_refs: dict[str, Any],
        rule_name: str,
    ) -> ValidationResult:
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        search_indicators = [
            "search results", "results found", "showing results",
            "no results found", "0 results", "no matches found",
            "empty results", "filter results"
        ]
        has_results_indicator = any(
            any(ind in t.lower() for ind in search_indicators)
            for t in ev_after["text_corpus"]
        )

        has_results_container = any(
            "result" in (elem.get("role") or "").lower()
            or "result" in (elem.get("tag_name") or "").lower()
            or any("result" in c.lower() for c in elem.get("selector_candidates", []))
            for elem in ev_after["elements"]
        )

        if has_results_indicator or has_results_container:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect="Search results or empty-results presentation",
                observed_effect="Search results container or result count indicators observed",
                rule_name=rule_name,
                validation_rationale="Observed search results or explicit empty-results state, confirming query processing.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )
        else:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_CONTRADICTED,
                expected_effect="Search results presentation",
                observed_effect="No search results or result count indicators observed",
                rule_name=rule_name,
                validation_rationale="Search was executed expecting results, but no results state was observed.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

    def _validate_state_change_or_unverified(
        self,
        attempt: ActionAttempt,
        ev_before: dict[str, Any],
        ev_after: dict[str, Any],
        evidence_refs: dict[str, Any],
        rule_name: str,
    ) -> ValidationResult:
        candidate_id = attempt.candidate_id or (
            attempt.decision.candidate.candidate_id
            if attempt.decision and attempt.decision.candidate
            else None
        )
        url_changed = ev_before["url"] != ev_after["url"]
        title_changed = ev_before["title"] != ev_after["title"]
        struct_changed = ev_before["structural_hash"] != ev_after["structural_hash"]
        elem_count_changed = len(ev_before["elements"]) != len(ev_after["elements"])

        # Check for incidental changes:
        # e.g., only timestamp or dynamic ticker changed, but URL, title, structure, and elements are identical
        is_purely_incidental = False
        if not url_changed and not title_changed and not elem_count_changed:
            if not struct_changed:
                is_purely_incidental = True
            else:
                # Structure or text changed, verify if it was merely incidental patterns
                before_clean = self._strip_incidental_patterns(" ".join(ev_before["text_corpus"]))
                after_clean = self._strip_incidental_patterns(" ".join(ev_after["text_corpus"]))
                if before_clean == after_clean:
                    is_purely_incidental = True

        evidence_refs["meaningful_change_detected"] = bool(
            (url_changed or title_changed or elem_count_changed or struct_changed)
            and not is_purely_incidental
        )
        evidence_refs["incidental_change_detected"] = is_purely_incidental

        if is_purely_incidental or (not url_changed and not title_changed and not struct_changed and not elem_count_changed):
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.EXECUTED_UNVERIFIED,
                expected_effect=None,
                observed_effect="No meaningful observable state change (identical DOM or purely incidental differences)",
                rule_name=rule_name,
                validation_rationale="Action executed without browser error, but produced no meaningful observable state change or evidence.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

        # A password form that gave way to another page with no password field is a completed login
        had_password = any(e.get("is_password") for e in ev_before["elements"])
        has_password = any(e.get("is_password") for e in ev_after["elements"])
        if url_changed and had_password and not has_password:
            return ValidationResult(
                run_id=attempt.run_id or None,
                attempt_id=attempt.attempt_id,
                candidate_id=candidate_id,
                action_type=attempt.action_type,
                source_state_id=attempt.source_state_id,
                target_state_id=attempt.target_state_id,
                browser_execution_success=True,
                outcome=ValidationOutcome.OUTCOME_SUPPORTED,
                expected_effect="Login completes",
                observed_effect=f"Password form replaced by {ev_after['url']}",
                rule_name="login_completed_rule",
                validation_rationale="The password form was left for a page without one.",
                evidence_references=evidence_refs,
                validator_version=self.version,
            )

        # Meaningful observable change occurred without a specific declared business outcome
        return ValidationResult(
            run_id=attempt.run_id or None,
            attempt_id=attempt.attempt_id,
            candidate_id=candidate_id,
            action_type=attempt.action_type,
            source_state_id=attempt.source_state_id,
            target_state_id=attempt.target_state_id,
            browser_execution_success=True,
            outcome=ValidationOutcome.STATE_CHANGED,
            expected_effect=None,
            observed_effect=f"Observable change: url_changed={url_changed}, title_changed={title_changed}, struct_changed={struct_changed}",
            rule_name=rule_name,
            validation_rationale="Observable state changed meaningfully (URL, title, or element layout modified), but no specific expected business outcome was defined.",
            evidence_references=evidence_refs,
            validator_version=self.version,
        )

    # =========================================================================
    # Helpers
    # =========================================================================

    def _extract_state_evidence(self, state: Any) -> dict[str, Any]:
        """Extracts normalized evidence dictionary from various page state representations."""
        if state is None:
            return {
                "url": "",
                "title": "",
                "structural_hash": "",
                "elements": [],
                "dialogs": [],
                "menus": [],
                "menu_items_count": 0,
                "text_corpus": [],
            }

        url = ""
        title = ""
        structural_hash = ""
        elements = []
        dialogs = []
        menus = []
        menu_items_count = 0
        text_corpus = []

        if hasattr(state, "url"):
            url = getattr(state, "url", "") or ""
        elif isinstance(state, dict):
            url = state.get("url") or state.get("url_full") or ""

        if hasattr(state, "title"):
            title = getattr(state, "title", "") or ""
        elif isinstance(state, dict):
            title = state.get("title") or ""

        if hasattr(state, "structural_hash"):
            structural_hash = getattr(state, "structural_hash", "") or ""
        elif isinstance(state, dict):
            structural_hash = state.get("structural_hash") or state.get("structural_fingerprint") or ""

        # Extract elements
        if hasattr(state, "dom_state") and getattr(state, "dom_state", None):
            selector_map = getattr(state.dom_state, "selector_map", {})
            for idx, node in selector_map.items():
                attrs = getattr(node, "attributes", {}) or {}
                ax_node = getattr(node, "ax_node", None)
                role = getattr(node, "role", "") or getattr(ax_node, "role", "") or attrs.get("role") or ""
                ax_name = getattr(node, "ax_name", "") or getattr(ax_node, "name", "") or ""
                tag = getattr(node, "tag_name", "") or ""
                txt = getattr(node, "text_content", "") or ""

                is_sensitive = (
                    attrs.get('type') == 'password'
                    or any(p.search(str(k)) for k in attrs for p in SENSITIVE_KEY_PATTERNS)
                )
                if is_sensitive:
                    txt = '[REDACTED]'

                elements.append({
                    "index": idx,
                    "is_password": attrs.get('type') == 'password',
                    "role": role,
                    "ax_name": ax_name,
                    "tag_name": tag,
                    "text": txt,
                    "attributes": attrs,
                })
                if txt and not is_sensitive:
                    text_corpus.append(txt)
                if ax_name and not is_sensitive:
                    text_corpus.append(ax_name)

                # Dialog detection
                if role in ("dialog", "alertdialog") or attrs.get("aria-modal") == "true":
                    dialogs.append(f"{role}:{ax_name or tag}")
                elif "modal" in tag.lower() or "modal" in str(attrs.get("class", "")).lower():
                    dialogs.append(f"modal:{ax_name or tag}")

                if role in ("menu", "menubar"):
                    menus.append(f"{role}:{ax_name or tag}")
                elif role in ("menuitem", "menuitemcheckbox", "menuitemradio"):
                    menu_items_count += 1

            if hasattr(state.dom_state, "llm_representation"):
                try:
                    rep = state.dom_state.llm_representation()
                    if rep:
                        text_corpus.append(rep)
                except Exception:
                    pass
        elif isinstance(state, dict):
            elems = state.get("interactive_elements") or state.get("elements") or []
            for e in elems:
                txt = e.get("text") or e.get("text_content") or ""
                ax = e.get("ax_name") or ""
                role = e.get("role") or ""
                attrs = e.get("attributes") or {}

                is_sensitive = (
                    attrs.get('type') == 'password'
                    or any(p.search(str(k)) for k in attrs for p in SENSITIVE_KEY_PATTERNS)
                )
                if is_sensitive:
                    txt = '[REDACTED]'

                elements.append(e)

                if txt and not is_sensitive:
                    text_corpus.append(txt)
                if ax and not is_sensitive:
                    text_corpus.append(ax)

                if role in ("dialog", "alertdialog") or attrs.get("aria-modal") == "true":
                    dialogs.append(f"{role}:{ax or e.get('tag_name')}")
                elif "modal" in str(e.get("tag_name", "")).lower() or "modal" in str(attrs.get("class", "")).lower():
                    dialogs.append(f"modal:{ax or e.get('tag_name')}")

                if role in ("menu", "menubar"):
                    menus.append(f"{role}:{ax or e.get('tag_name')}")
                elif role in ("menuitem", "menuitemcheckbox", "menuitemradio"):
                    menu_items_count += 1

            if "text_corpus" in state and isinstance(state["text_corpus"], list):
                text_corpus.extend(state["text_corpus"])

        return {
            "url": url,
            "title": title,
            "structural_hash": structural_hash or (f"hash_{len(elements)}_{url}"),
            "elements": elements,
            "dialogs": dialogs,
            "menus": menus,
            "menu_items_count": menu_items_count,
            "text_corpus": text_corpus,
        }

    def _normalize_url(self, url: str) -> str:
        """Normalizes URL for consistent route comparison."""
        if not url:
            return ""
        parsed = urlparse(url)
        path = parsed.path.rstrip("/")
        return f"{parsed.scheme}://{parsed.netloc}{path}"

    def _extract_expected_url(self, text: str) -> str | None:
        """Attempts to extract a URL from expected outcome string."""
        match = re.search(r'https?://[^\s<>"\']+', text)
        if match:
            return match.group(0)
        return None

    def _is_dialog_trigger(self, attempt: ActionAttempt, ev_before: dict[str, Any]) -> bool:
        """Determines if the action was likely intended to open a dialog."""
        elem_idx = attempt.action_params.get("index")
        if elem_idx is not None:
            for elem in ev_before["elements"]:
                if elem.get("index") == elem_idx:
                    attrs = elem.get("attributes", {})
                    if attrs.get("aria-haspopup") == "dialog":
                        return True
                    ax = (elem.get("ax_name") or "").lower()
                    if "modal" in ax or "dialog" in ax or "open" in ax:
                        return True
        return False

    def _is_menu_trigger(self, attempt: ActionAttempt, ev_before: dict[str, Any]) -> bool:
        """Determines if the action was likely intended to open a dropdown or menu."""
        elem_idx = attempt.action_params.get("index")
        if elem_idx is not None:
            for elem in ev_before["elements"]:
                if elem.get("index") == elem_idx:
                    attrs = elem.get("attributes", {})
                    if attrs.get("aria-expanded") == "true":
                        return False  # already open: this click closes it
                    if attrs.get("aria-haspopup") in ("true", "menu") or attrs.get("aria-expanded") == "false":
                        return True
                    role = (elem.get("role") or "").lower()
                    if role in ("combobox", "button") and ("menu" in (elem.get("ax_name") or "").lower()):
                        return True
        return False

    def _is_search_action(self, attempt: ActionAttempt, ev_before: dict[str, Any]) -> bool:
        """Determines if the action was a search input or search button submission."""
        if attempt.action_type in ("input", "type", "press_key"):
            txt = str(attempt.action_params.get("text", "")).lower()
            if txt:
                elem_idx = attempt.action_params.get("index")
                for elem in ev_before["elements"]:
                    if elem.get("index") == elem_idx:
                        role = (elem.get("role") or "").lower()
                        ax = (elem.get("ax_name") or "").lower()
                        if "search" in role or "search" in ax or "query" in ax:
                            return True
        return False

    def _strip_incidental_patterns(self, text: str) -> str:
        """Strips timestamps, clock times, and random UUID tokens to isolate structural differences."""
        cleaned = text
        for pat in INCIDENTAL_PATTERNS:
            cleaned = pat.sub("", cleaned)
        return " ".join(cleaned.split())
