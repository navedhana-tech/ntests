from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from browser_use.knowledge.locator_validator import (
    RuntimeLocatorValidator,
    generate_validator_token,
    verify_validator_token,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    LocatorStrategy,
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


# =========================================================================
# Mock Playwright Page and Locator for Non-Mutating Runtime Testing
# =========================================================================

class MockDOMNode:
    def __init__(
        self,
        tag_name: str,
        role: str | None = None,
        ax_name: str | None = None,
        attributes: dict[str, str] | None = None,
        is_visible: bool = True,
        is_enabled: bool = True,
    ):
        self.tag_name = tag_name.lower()
        self.role = role
        self.ax_name = ax_name
        self.attributes = attributes or {}
        self.is_visible = is_visible
        self.is_enabled = is_enabled


class MockLocator:
    def __init__(self, matched_nodes: list[MockDOMNode]):
        self._nodes = matched_nodes

    async def count(self) -> int:
        return len(self._nodes)

    @property
    def first(self) -> MockLocator:
        return MockLocator(self._nodes[:1] if self._nodes else [])

    async def evaluate(self, js_func: str) -> dict[str, Any] | None:
        if not self._nodes:
            return None
        node = self._nodes[0]
        return {
            "tagName": node.tag_name,
            "role": node.role,
            "axName": node.ax_name,
            "attributes": node.attributes,
            "isVisible": node.is_visible,
            "isEnabled": node.is_enabled,
        }


class MockPlaywrightPage:
    def __init__(self, current_url: str = "https://example.com/checkout"):
        self._url = current_url
        self._elements: dict[str, list[MockDOMNode]] = {}
        self._custom_locators: dict[tuple[str, str], list[MockDOMNode]] = {}

    def url(self) -> str:
        return self._url

    def set_url(self, new_url: str):
        self._url = new_url

    def register_element(
        self,
        strategy: str,
        value: str,
        nodes: list[MockDOMNode],
    ):
        self._custom_locators[(strategy, value)] = nodes

    def get_by_test_id(self, test_id: str) -> MockLocator:
        nodes = self._custom_locators.get(("test_id", test_id), [])
        return MockLocator(nodes)

    def get_by_role(self, role: str, name: Any = None) -> MockLocator:
        # Match against role and optionally name regex or string
        matched = []
        for (strat, val), nodes in self._custom_locators.items():
            if strat == "role_and_name":
                expected_role, expected_name = val.split(":", 1)
                if expected_role.strip().lower() == role.strip().lower():
                    if name is None:
                        matched.extend(nodes)
                    elif hasattr(name, "pattern"):
                        # regex
                        if name.search(expected_name):
                            matched.extend(nodes)
                    elif str(name).strip().lower() == expected_name.strip().lower():
                        matched.extend(nodes)
        return MockLocator(matched)

    def get_by_label(self, text: Any, exact: bool = False) -> MockLocator:
        val_str = text.pattern if hasattr(text, "pattern") else str(text)
        nodes = self._custom_locators.get(("label", val_str), [])
        return MockLocator(nodes)

    def get_by_placeholder(self, text: Any, exact: bool = False) -> MockLocator:
        val_str = text.pattern if hasattr(text, "pattern") else str(text)
        nodes = self._custom_locators.get(("placeholder", val_str), [])
        return MockLocator(nodes)

    def locator(self, selector: str) -> MockLocator:
        # Check attribute, css, or xpath
        for strat in ("attribute", "css", "xpath"):
            if (strat, selector) in self._custom_locators:
                return MockLocator(self._custom_locators[(strat, selector)])
        return MockLocator([])


# =========================================================================
# Fixtures
# =========================================================================

@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =========================================================================
# Phase A & B: Runtime Validator & Token Verification Tests
# =========================================================================

@pytest.mark.asyncio
async def test_validator_successful_validation(temp_store: WebsiteKnowledgeStore):
    """Runtime validation of unique locator matching intended element succeeds and promotes candidate."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Submit Order",
        "selector_candidates": ["button#submit-order"],
        "attributes": {"id": "submit-order", "data-testid": "submit-btn"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/checkout",
        title="Checkout",
        interactive_elements=[elem_def],
    )
    candidates = temp_store.get_locator_candidates(website_id=site.id)
    test_id_cand = next((c for c in candidates if c.strategy == LocatorStrategy.TEST_ID), None)
    assert test_id_cand is not None

    # Setup mock live DOM
    page = MockPlaywrightPage(current_url="https://example.com/checkout")
    page.register_element(
        "test_id",
        test_id_cand.value,
        [MockDOMNode(tag_name="button", role="button", ax_name="Submit Order", attributes={"data-testid": "submit-btn"})],
    )

    validator = RuntimeLocatorValidator(temp_store)
    result = await validator.validate_candidate(
        candidate=test_id_cand,
        page=page,
        expected_url="https://example.com/checkout",
        state_id=state.id,
    )

    assert result.status == LocatorValidationStatus.VALIDATED
    assert result.matched_count == 1
    assert result.failure_reason is None
    assert result.execution_time_ms >= 0.0
    assert verify_validator_token(result) is True
    assert result.evidence.get("strategy") == "test_id"

    # Verify candidate is promoted in store
    updated_cand = temp_store.get_locator_candidates(observation_id=test_id_cand.observation_id, status=LocatorValidationStatus.VALIDATED)
    assert len(updated_cand) == 1
    assert updated_cand[0].id == test_id_cand.id

    # Verify history recorded
    history = temp_store.get_locator_validation_history(test_id_cand.id)
    assert len(history) == 1
    assert history[0].status == LocatorValidationStatus.VALIDATED
    assert history[0].matched_count == 1


@pytest.mark.asyncio
async def test_validator_count_zero_failure(temp_store: WebsiteKnowledgeStore):
    """Runtime validation when locator matches 0 elements records FAILED and marks candidate failed."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Pay Now",
        "selector_candidates": ["button#pay"],
        "attributes": {"data-testid": "pay-button"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/pay",
        title="Payment",
        interactive_elements=[elem_def],
    )
    candidates = temp_store.get_locator_candidates(website_id=site.id)
    cand = candidates[0]

    # Live page has no elements matching this locator
    page = MockPlaywrightPage(current_url="https://example.com/pay")

    validator = RuntimeLocatorValidator(temp_store)
    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        expected_url="https://example.com/pay",
        state_id=state.id,
    )

    assert result.status == LocatorValidationStatus.FAILED
    assert result.matched_count == 0
    assert "No elements matched" in result.failure_reason

    # Candidate should be updated to FAILED
    updated_cands = temp_store.get_locator_candidates(observation_id=cand.observation_id, status=LocatorValidationStatus.FAILED)
    assert len(updated_cands) == 1
    assert updated_cands[0].id == cand.id


@pytest.mark.asyncio
async def test_validator_count_multiple_ambiguous(temp_store: WebsiteKnowledgeStore):
    """Runtime validation matching multiple elements records AMBIGUOUS and does not validate."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Delete",
        "selector_candidates": [".btn-delete"],
        "attributes": {"class": "btn-delete"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/items",
        title="Items",
        interactive_elements=[elem_def],
    )
    candidates = temp_store.get_locator_candidates(website_id=site.id)
    cand = next(c for c in candidates if c.strategy == LocatorStrategy.CSS)

    # Live page has 3 delete buttons
    page = MockPlaywrightPage(current_url="https://example.com/items")
    page.register_element(
        "css",
        cand.value,
        [
            MockDOMNode(tag_name="button", role="button", ax_name="Delete 1"),
            MockDOMNode(tag_name="button", role="button", ax_name="Delete 2"),
            MockDOMNode(tag_name="button", role="button", ax_name="Delete 3"),
        ],
    )

    validator = RuntimeLocatorValidator(temp_store)
    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        expected_url="https://example.com/items",
        state_id=state.id,
    )

    assert result.status == LocatorValidationStatus.AMBIGUOUS
    assert result.matched_count == 3
    assert "Ambiguous locator" in result.failure_reason

    # Candidate should be marked AMBIGUOUS
    updated = temp_store.get_locator_candidates(observation_id=cand.observation_id, status=LocatorValidationStatus.AMBIGUOUS)
    assert len(updated) == 1


@pytest.mark.asyncio
async def test_validator_wrong_element_mismatch(temp_store: WebsiteKnowledgeStore):
    """Count == 1 is not enough: if the matched element is a different node (mismatching tag/role), fail."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Confirm Order",
        "selector_candidates": ["button#confirm"],
        "attributes": {"data-testid": "confirm-action"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/confirm",
        title="Confirm",
        interactive_elements=[elem_def],
    )
    cand = next(c for c in temp_store.get_locator_candidates(website_id=site.id) if c.strategy == LocatorStrategy.TEST_ID)

    # Live page has 1 element for this test-id, but it's an <a> link with ax_name 'Cancel'
    page = MockPlaywrightPage(current_url="https://example.com/confirm")
    page.register_element(
        "test_id",
        cand.value,
        [MockDOMNode(tag_name="a", role="link", ax_name="Cancel", attributes={"data-testid": "confirm-action"})],
    )

    validator = RuntimeLocatorValidator(temp_store)
    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        expected_url="https://example.com/confirm",
        state_id=state.id,
    )

    assert result.status == LocatorValidationStatus.FAILED
    assert result.matched_count == 1
    assert "mismatch" in result.failure_reason.lower()

    # Candidate must NOT be validated
    valid_cands = temp_store.get_locator_candidates(observation_id=cand.observation_id, status=LocatorValidationStatus.VALIDATED)
    assert len(valid_cands) == 0


@pytest.mark.asyncio
async def test_validator_stale_page_context(temp_store: WebsiteKnowledgeStore):
    """If live page domain differs from expected website/url, validation returns STALE."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Submit",
        "selector_candidates": ["button#sub"],
        "attributes": {"data-testid": "sub-btn"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/submit",
        title="Submit",
        interactive_elements=[elem_def],
    )
    cand = temp_store.get_locator_candidates(website_id=site.id)[0]

    # Live page navigated to an external domain
    page = MockPlaywrightPage(current_url="https://malicious-external.com/phishing")

    validator = RuntimeLocatorValidator(temp_store)
    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        expected_url="https://example.com/submit",
        state_id=state.id,
    )

    assert result.status == LocatorValidationStatus.STALE
    assert "Stale context" in result.failure_reason

    # Candidate is marked STALE
    stale_cands = temp_store.get_locator_candidates(observation_id=cand.observation_id, status=LocatorValidationStatus.STALE)
    assert len(stale_cands) == 1


# =========================================================================
# Phase A Security: Hardened record_locator_validation Tests
# =========================================================================

def test_hardened_recording_rejects_untrusted_dict(temp_store: WebsiteKnowledgeStore):
    """An arbitrary dict or untrusted caller cannot promote a candidate to VALIDATED."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Checkout",
        "selector_candidates": ["#checkout"],
        "attributes": {"id": "checkout"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/cart",
        title="Cart",
        interactive_elements=[elem_def],
    )
    cand = temp_store.get_locator_candidates(website_id=site.id)[0]
    assert cand.validation_status == LocatorValidationStatus.NOT_TESTED

    # Untrusted dictionary attempting to claim 'validated'
    fake_payload = {
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "validated",
        "matched_count": 1,
        "resolved_element_id": cand.observation_id,
        "evidence": {"mock": True},
    }

    # Calling store method
    val_record = temp_store.record_locator_validation(fake_payload)
    assert val_record.status == LocatorValidationStatus.VALIDATED

    # Candidate MUST NOT be promoted in the registry
    refreshed_cands = temp_store.get_locator_candidates(observation_id=cand.observation_id)
    cand_in_db = next(c for c in refreshed_cands if c.id == cand.id)
    assert cand_in_db.validation_status == LocatorValidationStatus.NOT_TESTED

    # However, the attempt itself must be recorded in append-only history
    history = temp_store.get_locator_validation_history(cand.id)
    assert len(history) == 1
    assert history[0].status == LocatorValidationStatus.VALIDATED


def test_hardened_recording_rejects_forged_token(temp_store: WebsiteKnowledgeStore):
    """RuntimeValidationResult with altered or forged validator_token is rejected."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Order",
        "selector_candidates": ["#order"],
        "attributes": {"id": "order"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/order",
        title="Order",
        interactive_elements=[elem_def],
    )
    cand = temp_store.get_locator_candidates(website_id=site.id)[0]

    # Forged RuntimeValidationResult with invalid token
    forged_result = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=cand.observation_id,
        evidence={"strategy": cand.strategy.value},
        validator_token="deadbeef0123456789abcdef",
    )

    temp_store.record_locator_validation(forged_result)

    # Candidate must remain NOT_TESTED
    refreshed = temp_store.get_locator_candidates(observation_id=cand.observation_id)
    assert refreshed[0].validation_status == LocatorValidationStatus.NOT_TESTED

    # History contains the attempt
    history = temp_store.get_locator_validation_history(cand.id)
    assert len(history) == 1


def test_hardened_recording_rejects_scope_and_element_mismatches(temp_store: WebsiteKnowledgeStore):
    """Promotion is rejected if website_id, intended_element_id, or resolved_element_id are inconsistent."""
    site1 = temp_store.get_or_create_website("https://site1.com")
    site2 = temp_store.get_or_create_website("https://site2.com")

    state = temp_store.record_page_state(
        website_id=site1.id,
        url="https://site1.com/p",
        title="Site1",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Btn", "attributes": {"id": "btn1"}}],
    )
    cand = temp_store.get_locator_candidates(website_id=site1.id)[0]
    now = datetime.now(timezone.utc)

    # 1. Website mismatch
    token1 = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site2.id,  # mismatch!
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=cand.observation_id,
    )
    res_site_mismatch = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site2.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=cand.observation_id,
        evidence={"ok": True},
        validator_token=token1,
        tested_at=now,
    )
    temp_store.record_locator_validation(res_site_mismatch)
    assert temp_store.get_locator_candidates(observation_id=cand.observation_id)[0].validation_status == LocatorValidationStatus.NOT_TESTED

    # 2. Resolved element mismatch
    token2 = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site1.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=cand.observation_id,
    )
    res_elem_mismatch = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site1.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id="some_different_element_id",  # mismatch!
        evidence={"ok": True},
        validator_token=token2,
        tested_at=now,
    )
    temp_store.record_locator_validation(res_elem_mismatch)
    assert temp_store.get_locator_candidates(observation_id=cand.observation_id)[0].validation_status == LocatorValidationStatus.NOT_TESTED


def test_append_only_history_preservation(temp_store: WebsiteKnowledgeStore):
    """Sequential validation attempts are preserved in append-only history."""
    site = temp_store.get_or_create_website("https://example.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Log In", "attributes": {"id": "login-btn"}}],
    )
    cand = temp_store.get_locator_candidates(website_id=site.id)[0]

    # Attempt 1: FAILED
    temp_store.record_locator_validation({
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "failed",
        "matched_count": 0,
        "failure_reason": "Not found",
    })

    # Attempt 2: AMBIGUOUS
    temp_store.record_locator_validation({
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "ambiguous",
        "matched_count": 2,
        "failure_reason": "Multiple found",
    })

    # Attempt 3: Legitimate VALIDATED
    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=cand.observation_id,
    )
    valid_res = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=cand.observation_id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=cand.observation_id,
        evidence={"valid": True},
        validator_token=token,
        tested_at=now,
    )
    temp_store.record_locator_validation(valid_res)

    history = temp_store.get_locator_validation_history(cand.id)
    assert len(history) == 3
    # Check that candidate ended up validated
    refreshed = temp_store.get_locator_candidates(observation_id=cand.observation_id)[0]
    assert refreshed.validation_status == LocatorValidationStatus.VALIDATED


# =========================================================================
# Phase C: Action Integration & 4 Distinct Statuses Tests
# =========================================================================

def test_action_transition_linkage_to_exact_observation_and_logical_element(temp_store: WebsiteKnowledgeStore):
    """Action transition stores target_element_id and links logical_element_id and locator_candidate_id."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Save Changes",
        "selector_candidates": ["button#save"],
        "attributes": {"id": "save", "data-testid": "save-btn"},
    }
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/settings",
        title="Settings - Edit",
        interactive_elements=[elem_def],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/settings",
        title="Settings - Saved",
        interactive_elements=[elem_def],
        landmarks=["settings-header", "success-alert"],
    )

    elems = temp_store.get_elements_for_state(state1.id)
    target_elem = elems[0]
    logical_id = target_elem.logical_element_id
    assert logical_id is not None

    cands = temp_store.get_locator_candidates(observation_id=target_elem.id)
    chosen_cand = cands[0]

    transition = temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type="click",
        action_params={"selector": chosen_cand.value},
        target_element_id=target_elem.id,
        locator_candidate_id=chosen_cand.id,
        is_success=True,
    )

    assert transition.target_element_id == target_elem.id
    assert transition.logical_element_id == logical_id
    assert transition.locator_candidate_id == chosen_cand.id

    # Verify retrieved from DB
    from_state = temp_store.get_transitions_from_state(state1.id)
    assert len(from_state) == 1
    assert from_state[0].target_element_id == target_elem.id
    assert from_state[0].logical_element_id == logical_id
    assert from_state[0].locator_candidate_id == chosen_cand.id


def test_action_transition_distinguishes_four_statuses(temp_store: WebsiteKnowledgeStore):
    """Verifies target resolution, locator validation, action dispatch, and post-action outcome remain distinct."""
    site = temp_store.get_or_create_website("https://example.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/form",
        title="Form",
        interactive_elements=[{"tag_name": "button", "ax_name": "Submit Form"}],
    )
    elem = temp_store.get_elements_for_state(state1.id)[0]

    precond_info = {
        "target_resolution_status": "resolved",
        "locator_candidate_id": "cand_xyz",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "outcome_contradicted",
    }

    # Dispatch succeeded, but post-action outcome failed (contradicted)
    transition = temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=None,
        action_type="click",
        action_params={"index": 0},
        target_element_id=elem.id,
        is_success=False,
        error_message="OUTCOME_CONTRADICTED: Page displayed error modal",
        validation_status=ValidationStatus.FAILED,
        preconditions=precond_info,
        precondition_status="resolved",
    )

    assert transition.validation_status == ValidationStatus.FAILED
    assert transition.failure_count == 1
    assert transition.success_count == 0
    assert transition.preconditions["target_resolution_status"] == "resolved"
    assert transition.preconditions["action_dispatch_status"] == "dispatched_successfully"
    assert transition.preconditions["post_action_outcome"] == "outcome_contradicted"


def test_action_transition_preserves_credential_sanitization(temp_store: WebsiteKnowledgeStore):
    """Sanitization from Stage 2A is preserved across action transitions."""
    site = temp_store.get_or_create_website("https://example.com")
    pwd_elem = {
        "tag_name": "input",
        "role": "textbox",
        "ax_name": "Password",
        "attributes": {"type": "password", "id": "user-pwd"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[pwd_elem],
    )
    elem = temp_store.get_elements_for_state(state.id)[0]

    # Sensitive action params with secret in generic 'text' key
    transition = temp_store.record_action_transition(
        source_state_id=state.id,
        target_state_id=None,
        action_type="input_text",
        action_params={"text": "SuperSecretP@ssword123", "index": 0},
        target_element_id=elem.id,
        error_message="Failed typing SuperSecretP@ssword123 into input",
        preconditions={"supplied_text": "SuperSecretP@ssword123"},
    )

    assert transition.action_params["text"] == "[REDACTED]"
    assert "SuperSecretP@ssword123" not in transition.last_error
    assert "[REDACTED]" in transition.last_error
    assert transition.preconditions["supplied_text"] == "[REDACTED]"


def test_schema_v1_fallback_compatibility(tmp_path: Path):
    """Verifies that on an unmigrated schema v1 database, transitions and methods degrade gracefully."""
    # Initialize store with auto_migrate=False so it stays on Schema v1
    store = WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False, auto_migrate=False)
    
    # Confirm it is at version 1
    with store.db_manager.connection() as conn:
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 1
        # Confirm v2 tables do not exist
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
        assert cur.fetchone() is None

    site = store.get_or_create_website("https://v1site.com")
    state = store.record_page_state(
        website_id=site.id,
        url="https://v1site.com/home",
        title="V1 Home",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "V1 Button"}],
    )
    elem = store.get_elements_for_state(state.id)[0]

    # Recording action transition on v1 schema degrades gracefully without column errors
    transition = store.record_action_transition(
        source_state_id=state.id,
        action_type="click",
        action_params={"selector": "button"},
        target_element_id=elem.id,
        is_success=True,
    )
    assert transition.target_element_id == elem.id
    assert transition.logical_element_id is None
    assert transition.locator_candidate_id is None
