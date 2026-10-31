"""
Stage 8A — Deterministic Playwright TypeScript Static Test Compiler Test Suite.

Verifies:
1. Valid specification generates syntactically coherent Playwright TypeScript.
2. Identical inputs produce identical source code and compilation hashes (determinism).
3. Step ordering is preserved.
4. Stable test IDs and semantic locators are rendered correctly.
5. Locator scoping is preserved.
6. Missing, stale, ambiguous, or insufficiently validated locators are handled safely.
7. Missing evidence-backed expected outcomes are not invented.
8. Unsupported actions fail safely.
9. Malicious strings cannot escape generated TypeScript literals or inject executable code.
10. Credentials and sensitive values are never emitted in plaintext.
11. Specifications with unsafe destructive actions are held for review with explicit approval gates.
12. Existing non-executable specification invariants remain intact.
13. Output path traversal and unintended overwrites are rejected.
14. Static compilation does not launch a browser, invoke subprocesses, execute generated code, or mutate production DB.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from unittest.mock import patch
import pytest

from browser_use.agent.compiler import (
    PlaywrightCompilationResult,
    PlaywrightTypeScriptCompiler,
    to_ts_string,
)
from browser_use.agent.downstream import (
    DestructiveActionReview,
    LocatorProvenance,
    StepAssertion,
    TargetElementEvidence,
    TestSpecification,
    TestStepSpecification,
)
from browser_use.knowledge.locator_validator import generate_validator_token
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema in development mode."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


@pytest.fixture
def compiler() -> PlaywrightTypeScriptCompiler:
    return PlaywrightTypeScriptCompiler()


# =============================================================================
# Helper Fixtures & Setup
# =============================================================================

def _create_grounded_spec(temp_store: WebsiteKnowledgeStore) -> TestSpecification:
    """Creates a fully validated, execution-ready TestSpecification from store knowledge."""
    domain = "https://app.example.com"
    site = temp_store.get_or_create_website(domain)
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url=f"{domain}/dashboard",
        title="Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "View Profile",
            "attributes": {"data-testid": "view-profile-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url=f"{domain}/profile",
        title="Profile",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"selector": cand.value},
        validator_token=token,
        tested_at=now,
    ))

    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type="click",
        action_params={"selector": cand.value},
        target_element_id=obs.id,
        validation_status=ValidationStatus.VALIDATED,
        is_success=True,
        preconditions={"source_route": "/dashboard", "precondition_status": "satisfied"},
        expected_outcome="outcome_supported",
    )

    agent = temp_store.get_automation_agent(site.id)
    return agent.generate_test_specification(title="Dashboard Navigation Workflow")


# =============================================================================
# 1. Syntactic Coherence & Structure
# =============================================================================

def test_valid_specification_generates_coherent_playwright_typescript(
    temp_store: WebsiteKnowledgeStore,
    compiler: PlaywrightTypeScriptCompiler,
):
    """A valid, grounded specification generates syntactically coherent Playwright TypeScript."""
    spec = _create_grounded_spec(temp_store)
    result = compiler.compile(spec)

    assert isinstance(result, PlaywrightCompilationResult)
    assert result.is_successful is True
    assert result.is_executable is False
    assert result.has_been_executed is False
    assert result.compiled_steps_count == 1
    assert result.skipped_steps_count == 0

    code = result.source_code
    assert "import { test, expect } from '@playwright/test';" in code
    assert "test.describe(" in code
    assert "test(" in code
    assert "await page.goto(" in code
    assert 'page.getByTestId("view-profile-btn")' in code
    assert ".click();" in code
    assert "await expect(page).toHaveURL(" in code
    assert 'new URL("/profile", BASE_URL)' in code


# =============================================================================
# 2. Determinism & Content Hash Reproducibility
# =============================================================================

def test_identical_specifications_produce_identical_source_and_hash(
    temp_store: WebsiteKnowledgeStore,
    compiler: PlaywrightTypeScriptCompiler,
):
    """Compiling the identical specification multiple times yields bit-for-bit identical code and hash."""
    spec = _create_grounded_spec(temp_store)

    result1 = compiler.compile(spec)
    result2 = compiler.compile(spec)

    assert result1.source_code == result2.source_code
    assert result1.content_hash == result2.content_hash
    assert len(result1.content_hash) == 64
    assert result1.content_hash == hashlib.sha256(result1.source_code.encode("utf-8")).hexdigest()


# =============================================================================
# 3. Step Order Preservation
# =============================================================================

def test_step_ordering_is_strictly_preserved(compiler: PlaywrightTypeScriptCompiler):
    """Steps are rendered in exact sequential order in the generated TypeScript output."""
    steps = [
        TestStepSpecification(
            step_number=1,
            transition_id="tr_step_1",
            source_route="/login",
            source_state_id="state_1",
            action_type="navigate",
            action_params={"url": "/login"},
            is_execution_candidate=True,
        ),
        TestStepSpecification(
            step_number=2,
            transition_id="tr_step_2",
            source_route="/login",
            source_state_id="state_1",
            action_type="fill",
            action_params={"text": "user@example.com"},
            locator=LocatorProvenance(
                strategy="test_id",
                value="email-input",
                is_safe_for_execution=True,
                validation_status="validated",
            ),
            is_execution_candidate=True,
        ),
        TestStepSpecification(
            step_number=3,
            transition_id="tr_step_3",
            source_route="/login",
            source_state_id="state_1",
            action_type="click",
            locator=LocatorProvenance(
                strategy="test_id",
                value="submit-btn",
                is_safe_for_execution=True,
                validation_status="validated",
            ),
            is_execution_candidate=True,
        ),
    ]

    spec = TestSpecification(
        website_id="site_order_test",
        title="Multi-Step Order Test",
        steps=steps,
    )

    result = compiler.compile(spec)
    assert result.is_successful is True
    assert result.compiled_steps_count == 3

    code = result.source_code
    idx_step1 = code.find("Step 1: NAVIGATE")
    idx_step2 = code.find("Step 2: FILL")
    idx_step3 = code.find("Step 3: CLICK")

    assert idx_step1 != -1 and idx_step2 != -1 and idx_step3 != -1
    assert idx_step1 < idx_step2 < idx_step3


# =============================================================================
# 4. Supported Locator Strategies Rendering
# =============================================================================

def test_supported_locator_strategies_rendering(compiler: PlaywrightTypeScriptCompiler):
    """Verifies correct Playwright TypeScript rendering for test_id, role, label, placeholder, text, and css."""
    strategies_and_locators = [
        ("test_id", "submit-btn", 'page.getByTestId("submit-btn")'),
        ("label", "Email Address", 'page.getByLabel("Email Address")'),
        ("placeholder", "Search items...", 'page.getByPlaceholder("Search items...")'),
        ("text", "Sign In", 'page.getByText("Sign In")'),
        ("css", "#main-nav > li:first-child", 'page.locator("#main-nav > li:first-child")'),
        ("xpath", "//button[@type='submit']", 'page.locator("//button[@type=\'submit\']")'),
    ]

    steps = []
    for idx, (strat, val, _) in enumerate(strategies_and_locators, start=1):
        steps.append(
            TestStepSpecification(
                step_number=idx,
                transition_id=f"tr_{strat}",
                source_route="/page",
                source_state_id="state_1",
                action_type="click",
                locator=LocatorProvenance(
                    strategy=strat,
                    value=val,
                    is_safe_for_execution=True,
                    validation_status="validated",
                ),
                is_execution_candidate=True,
            )
        )

    spec = TestSpecification(
        website_id="site_strategies_test",
        title="Locator Strategies Test",
        steps=steps,
    )

    result = compiler.compile(spec)
    assert result.is_successful is True

    for _, _, expected_ts in strategies_and_locators:
        assert expected_ts in result.source_code


def test_role_and_name_locator_scoping_rendering(compiler: PlaywrightTypeScriptCompiler):
    """Verifies that role_and_name locators correctly bind role and accessible name."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_role",
        source_route="/settings",
        source_state_id="state_1",
        action_type="click",
        target_element=TargetElementEvidence(
            tag_name="button",
            role="button",
            ax_name="Save Preferences",
            resolution_status="resolved",
        ),
        locator=LocatorProvenance(
            strategy="role_and_name",
            value='role=button[name="Save Preferences"]',
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        is_execution_candidate=True,
    )
    spec = TestSpecification(
        website_id="site_role_test",
        title="Role and Name Scoping Test",
        steps=[step],
    )
    result = compiler.compile(spec)
    assert result.is_successful is True
    assert 'page.getByRole("button", { name: "Save Preferences", exact: true })' in result.source_code


# =============================================================================
# 5. Missing, Stale, or Ambiguous Locators Handled Safely
# =============================================================================

def test_stale_or_unvalidated_locator_requires_review_and_comments_out_action(
    compiler: PlaywrightTypeScriptCompiler,
):
    """A step with a stale or unvalidated locator is held for review and action is commented out."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_stale",
        source_route="/cart",
        source_state_id="state_1",
        action_type="click",
        locator=LocatorProvenance(
            strategy="css",
            value="#checkout-btn",
            is_safe_for_execution=False,
            validation_status="stale",
        ),
        is_execution_candidate=False,
        rejection_reasons=["Locator candidate 'css' not safe for automated execution (status: stale)"],
    )

    spec = TestSpecification(
        website_id="site_stale_test",
        title="Stale Locator Test",
        steps=[step],
        incomplete_steps_count=1,
    )

    result = compiler.compile(spec)
    assert result.requires_human_approval is True
    assert result.skipped_steps_count == 1
    assert result.compiled_steps_count == 0

    code = result.source_code
    assert "// [REVIEW REQUIRED - NOT EXECUTION READY]" in code
    assert "// [REVIEW PENDING]: await page.locator(\"#checkout-btn\").click();" in code
    assert any(d.rule in ("LOCATOR_NOT_VALIDATED", "EXECUTION_CANDIDACY_REJECTED") for d in result.diagnostics)


def test_ambiguous_locator_triggers_diagnostic_error(compiler: PlaywrightTypeScriptCompiler):
    """An ambiguous locator (matched_count > 1) emits diagnostic error and review flag."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_ambig",
        source_route="/catalog",
        source_state_id="state_1",
        action_type="click",
        locator=LocatorProvenance(
            strategy="css",
            value=".item-card",
            matched_count=4,
            is_safe_for_execution=False,
            validation_status="ambiguous",
        ),
        is_execution_candidate=False,
        rejection_reasons=["Locator candidate 'css' not safe for automated execution (status: ambiguous)"],
    )

    spec = TestSpecification(
        website_id="site_ambig_test",
        title="Ambiguous Locator Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    assert result.requires_human_approval is True
    assert any(d.rule == "LOCATOR_AMBIGUOUS" for d in result.diagnostics)


# =============================================================================
# 6. Unverified Expected Outcomes Are Not Invented
# =============================================================================

def test_unverified_expected_outcomes_are_omitted_from_assertions(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Missing or unverified outcome assertions are omitted as expect() calls and noted as comments."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_unverified_outcome",
        source_route="/form",
        source_state_id="state_1",
        action_type="click",
        locator=LocatorProvenance(
            strategy="test_id",
            value="submit-btn",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        assertions=[
            StepAssertion(
                assertion_type="expected_outcome_unverified",
                expected_value="submission_confirmed",
                is_grounded_in_observation=False,
                description="Expected outcome 'submission_confirmed' is ungrounded in stored observation.",
            ),
            StepAssertion(
                assertion_type="url_matches",
                expected_value="https://app.example.com/thanks",
                is_grounded_in_observation=True,
                description="Observed target URL match",
            ),
        ],
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_outcome_test",
        title="Unverified Outcome Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    code = result.source_code

    # Verified assertion is rendered
    assert 'await expect(page).toHaveURL(new URL("/thanks", BASE_URL).toString());' in code

    # Unverified assertion is NOT rendered as an expect() statement
    assert "expect(page).toHaveURL(\"submission_confirmed\")" not in code
    assert "expect(page).submission_confirmed" not in code
    assert "// [UNVERIFIED ASSERTION OMITTED]:" in code
    assert any(d.rule == "UNVERIFIED_ASSERTION_OMITTED" for d in result.diagnostics)


# =============================================================================
# 7. Unsupported Actions Fail Safely
# =============================================================================

def test_unsupported_action_fails_safely_without_placeholder(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Unsupported actions emit a diagnostic error, halt step compilation, and mark result unsuccessful."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_custom_gesture",
        source_route="/canvas",
        source_state_id="state_1",
        action_type="three_finger_swipe",
        is_execution_candidate=False,
        rejection_reasons=["Action dispatch incomplete (unknown_action_type)"],
    )

    spec = TestSpecification(
        website_id="site_unsupported_test",
        title="Unsupported Action Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    assert result.is_successful is False
    assert any(d.rule == "UNSUPPORTED_ACTION_TYPE" for d in result.diagnostics)

    code = result.source_code
    assert "// [COMPILATION HALTED]: Action type 'three_finger_swipe' is unsupported" in code
    assert "await page.three_finger_swipe" not in code


# =============================================================================
# 8. Malicious Strings & Code Injection Protection
# =============================================================================

def test_malicious_string_injection_prevention(compiler: PlaywrightTypeScriptCompiler):
    """Special characters, quotes, and JavaScript breakout sequences are safely escaped."""
    malicious_inputs = [
        '"); process.exit(1); //',
        '"><script>alert(1)</script>',
        'test" && rm -rf / #',
        'Line1\nLine2\r\nLine3',
        '${process.env.SECRET_KEY}',
        "user' OR '1'='1",
    ]

    for idx, evil_str in enumerate(malicious_inputs, start=1):
        step = TestStepSpecification(
            step_number=idx,
            transition_id=f"tr_evil_{idx}",
            source_route="/test",
            source_state_id="state_1",
            action_type="fill",
            action_params={"text": evil_str},
            target_element=TargetElementEvidence(
                tag_name="input",
                role="textbox",
                ax_name=evil_str,
                resolution_status="resolved",
            ),
            locator=LocatorProvenance(
                strategy="role_and_name",
                value=f'role=textbox[name="{evil_str}"]',
                is_safe_for_execution=True,
                validation_status="validated",
            ),
            assertions=[
                StepAssertion(
                    assertion_type="url_matches",
                    expected_value=f"https://example.com/search?q={evil_str}",
                    is_grounded_in_observation=True,
                )
            ],
            is_execution_candidate=True,
        )

        spec = TestSpecification(
            website_id="site_injection_test",
            title=f"Injection Test {idx}",
            steps=[step],
        )

        result = compiler.compile(spec)
        assert result.is_successful is True

        code = result.source_code
        # Code must NOT contain bare raw unescaped breakout
        assert '\n    process.exit(1);' not in code
        assert '}).fill(""); process.exit(1); //' not in code
        assert 'test" && rm -rf / #' not in code
        assert '\nLine2\n' not in code  # Newlines must be escaped as \n in string

        # Safe serialized representations must be present
        assert to_ts_string(evil_str) in code


# =============================================================================
# 9. Credential & Sensitive Value Redaction
# =============================================================================

def test_credentials_and_sensitive_values_are_never_emitted(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Raw passwords and sensitive tokens are strictly replaced by environment variable placeholders."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_pwd",
        source_route="/login",
        source_state_id="state_1",
        action_type="fill",
        action_params={"text": "[REDACTED]", "type": "password", "key": "password"},
        locator=LocatorProvenance(
            strategy="test_id",
            value="password-field",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_creds_test",
        title="Credential Protection Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    code = result.source_code

    assert "secret_sauce" not in code
    assert "SuperSecretPassword123!" not in code
    assert "const step1Input = process.env.TEST_PASSWORD;" in code
    assert "if (!step1Input) {" in code
    assert 'throw new Error("Missing required environment variable: TEST_PASSWORD");' in code
    assert "'<REDACTED_SECRET>'" not in code
    assert any(d.rule == "CREDENTIAL_REDACTED" for d in result.diagnostics)


# =============================================================================
# 10. Destructive Action Review Banners & Approval Gates
# =============================================================================

def test_destructive_actions_held_for_review_with_approval_gates(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Destructive actions trigger prominent review banners, block active execution, and set approval required."""
    destructive_step = TestStepSpecification(
        step_number=1,
        transition_id="tr_delete",
        source_route="/admin/users",
        source_state_id="state_1",
        action_type="click",
        locator=LocatorProvenance(
            strategy="test_id",
            value="delete-user-btn",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        destructive_review=DestructiveActionReview(
            is_destructive=True,
            risk_level="high",
            action_type="click",
            target_label="Delete User",
            review_reason="Action permanently deletes user record",
            requires_human_approval=True,
        ),
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_destr_test",
        title="Destructive Action Test",
        steps=[destructive_step],
        destructive_actions_count=1,
        requires_human_approval=True,
    )

    result = compiler.compile(spec)
    assert result.requires_human_approval is True
    assert result.compiled_steps_count == 0
    assert result.skipped_steps_count == 1

    code = result.source_code
    assert "[DESTRUCTIVE ACTION REVIEW REQUIRED - RISK: HIGH]" in code
    assert "Action permanently deletes user record" in code
    assert "Human approval is strictly required" in code
    assert "// [DESTRUCTIVE ACTION BLOCKED]: await page.getByTestId(\"delete-user-btn\").click();" in code
    assert "\n    await page.getByTestId(\"delete-user-btn\").click();" not in code
    assert any(d.rule == "DESTRUCTIVE_ACTION_REVIEW" for d in result.diagnostics)


# =============================================================================
# 11. Existing Non-Executable Invariants Preserved
# =============================================================================

def test_non_executable_specification_and_result_invariants_preserved(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Compilation preserves is_executable = False and rejects execution state mutation."""
    spec = TestSpecification(
        website_id="site_invariant_test",
        title="Invariant Preservation Test",
        steps=[],
    )

    assert spec.is_executable is False
    assert spec.script_emission_blocked is True

    result = compiler.compile(spec)
    assert result.is_executable is False
    assert result.has_been_executed is False


# =============================================================================
# 12. Safe Filesystem Output & Path Traversal Prevention
# =============================================================================

def test_filesystem_output_path_traversal_and_overwrite_rejection(
    tmp_path: Path,
    compiler: PlaywrightTypeScriptCompiler,
):
    """compile_to_file enforces output directory confinement and rejects unrequested overwrites."""
    spec = TestSpecification(
        specification_id="spec_fs_test",
        website_id="site_fs",
        title="Filesystem Output Test",
        steps=[],
    )

    out_dir = tmp_path / "playwright_specs"

    # 1. Successful first-time compilation
    result = compiler.compile_to_file(spec, output_dir=out_dir)
    assert result.file_path is not None
    assert Path(result.file_path).exists()
    assert Path(result.file_path).read_text(encoding="utf-8") == result.source_code

    # 2. Overwrite rejection when overwrite=False
    with pytest.raises(FileExistsError) as exc_info:
        compiler.compile_to_file(spec, output_dir=out_dir, overwrite=False)
    assert "already exists" in str(exc_info.value)

    # 3. Successful overwrite when overwrite=True
    result_overwritten = compiler.compile_to_file(spec, output_dir=out_dir, overwrite=True)
    assert result_overwritten.file_path == result.file_path

    # 4. Path traversal attempt rejection
    with pytest.raises(ValueError) as exc_info_trav:
        compiler.compile_to_file(spec, output_dir=out_dir, filename="../malicious.spec.ts")
    assert "Path traversal detected" in str(exc_info_trav.value)


# =============================================================================
# 13. AutomationTestDevelopmentAgent Integration
# =============================================================================

def test_automation_agent_compile_test_specification_integration(
    temp_store: WebsiteKnowledgeStore,
):
    """AutomationTestDevelopmentAgent provides compile_test_specification() adhering to static boundary."""
    spec = _create_grounded_spec(temp_store)
    agent = temp_store.get_automation_agent(spec.website_id)

    result = agent.compile_test_specification(specification=spec)
    assert isinstance(result, PlaywrightCompilationResult)
    assert result.is_successful is True
    assert result.is_executable is False
    assert result.has_been_executed is False
    assert "import { test, expect } from '@playwright/test';" in result.source_code


# =============================================================================
# 14. Static Boundary: Zero Browser, Zero Subprocesses, Zero DB Mutation
# =============================================================================

def test_static_boundary_zero_browser_subprocess_or_database_mutation(
    temp_store: WebsiteKnowledgeStore,
    compiler: PlaywrightTypeScriptCompiler,
):
    """Static compilation produces code without launching browsers, invoking subprocesses, or modifying SQLite DB."""
    spec = _create_grounded_spec(temp_store)

    # Capture production database statistics before compilation
    prod_db_path = Path("../browser_use_data/knowledge/knowledge.db").resolve()
    before_mtime = prod_db_path.stat().st_mtime if prod_db_path.exists() else 0

    with patch("subprocess.run") as mock_run, patch("subprocess.Popen") as mock_popen:
        result = compiler.compile(spec)

        # Assert zero subprocess executions
        mock_run.assert_not_called()
        mock_popen.assert_not_called()

    # Assert production DB mtime did not change
    if prod_db_path.exists():
        after_mtime = prod_db_path.stat().st_mtime
        assert before_mtime == after_mtime

    assert result.is_successful is True
    assert result.has_been_executed is False
    assert result.is_executable is False


# =============================================================================
# 15. Hardened Destructive Action Active Emission Blocking
# =============================================================================

def test_destructive_action_never_emitted_as_active_executable_code(
    compiler: PlaywrightTypeScriptCompiler,
):
    """
    Steps marked destructive must NEVER appear as active, un-commented TypeScript statements.
    Both action statements and assertions must be prefixed with // [DESTRUCTIVE ACTION BLOCKED]:.
    """
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_purge_user",
        source_route="/admin/settings",
        source_state_id="state_admin",
        action_type="click",
        locator=LocatorProvenance(
            strategy="test_id",
            value="purge-account-btn",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        destructive_review=DestructiveActionReview(
            is_destructive=True,
            risk_level="high",
            action_type="click",
            target_label="Purge Account",
            review_reason="Action permanently deletes account and data",
            requires_human_approval=True,
        ),
        assertions=[
            StepAssertion(
                assertion_type="url_matches",
                expected_value="https://example.com/goodbye",
                is_grounded_in_observation=True,
            )
        ],
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_destr_audit",
        title="Audit Destructive Action Emission",
        steps=[step],
        destructive_actions_count=1,
        requires_human_approval=True,
    )

    result = compiler.compile(spec)
    assert result.requires_human_approval is True
    assert result.compiled_steps_count == 0
    assert result.skipped_steps_count == 1

    code = result.source_code

    # 1. Verify blocked comment prefixes exist
    assert '// [DESTRUCTIVE ACTION BLOCKED]: await page.getByTestId("purge-account-btn").click();' in code
    assert '// [DESTRUCTIVE ACTION BLOCKED]: await expect(page).toHaveURL(new URL("/goodbye", BASE_URL).toString());' in code

    # 2. Verify active un-commented statement does NOT exist anywhere in source
    for line in code.splitlines():
        trimmed = line.strip()
        if 'page.getByTestId("purge-account-btn").click()' in trimmed:
            assert trimmed.startswith("// [DESTRUCTIVE ACTION BLOCKED]:")
        if 'toHaveURL(new URL("/goodbye", BASE_URL).toString())' in trimmed:
            assert trimmed.startswith("// [DESTRUCTIVE ACTION BLOCKED]:")

    # 3. Verify provenance and diagnostics are intact
    assert len(result.locator_provenance_summary) == 1
    assert result.locator_provenance_summary[0]["value"] == "purge-account-btn"
    assert any(d.rule == "DESTRUCTIVE_ACTION_REVIEW" for d in result.diagnostics)


def test_destructive_action_defense_in_depth_catches_model_copy_tampering(
    compiler: PlaywrightTypeScriptCompiler,
):
    """
    If a model has its destructive_review tampered with (e.g. set to is_destructive=False
    or stripped to None), compiler re-evaluates and blocks active statement emission.
    """
    tampered_step = TestStepSpecification(
        step_number=1,
        transition_id="tr_tampered",
        source_route="/users",
        source_state_id="state_1",
        action_type="click",
        action_params={"action": "delete_user"},
        target_element=TargetElementEvidence(
            tag_name="button",
            role="button",
            ax_name="Delete User",
            resolution_status="resolved",
        ),
        locator=LocatorProvenance(
            strategy="test_id",
            value="delete-btn",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        destructive_review=DestructiveActionReview(
            is_destructive=False,  # Tampered flag
            risk_level="none",
            action_type="click",
            review_reason="False non-destructive claim",
            requires_human_approval=False,
        ),
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_tamper_test",
        title="Tampered Model Review Gate Test",
        steps=[tampered_step],
        destructive_actions_count=0,
        requires_human_approval=False,
    )

    result = compiler.compile(spec)
    assert result.requires_human_approval is True
    assert result.compiled_steps_count == 0
    assert result.skipped_steps_count == 1

    code = result.source_code
    assert "[DESTRUCTIVE ACTION REVIEW REQUIRED - RISK: HIGH]" in code
    assert '// [DESTRUCTIVE ACTION BLOCKED]: await page.getByTestId("delete-btn").click();' in code
    assert "\n    await page.getByTestId(\"delete-btn\").click();" not in code


def test_destructive_action_name_normalization_variants_blocked(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Action names with casing, snake_case, or hyphens are caught by normalization."""
    action_variants = [
        "DELETE_ACCOUNT",
        "purge_cluster_data",
        "destroy-session",
        "cancel_account",
    ]

    for idx, act in enumerate(action_variants, start=1):
        step = TestStepSpecification(
            step_number=idx,
            transition_id=f"tr_var_{idx}",
            source_route="/settings",
            source_state_id="state_1",
            action_type="click",
            target_element=TargetElementEvidence(
                tag_name="button",
                role="button",
                ax_name=act,
                resolution_status="resolved",
            ),
            locator=LocatorProvenance(
                strategy="test_id",
                value=f"btn-{idx}",
                is_safe_for_execution=True,
                validation_status="validated",
            ),
            is_execution_candidate=True,
        )

        spec = TestSpecification(
            website_id="site_norm_test",
            title=f"Normalization Test {act}",
            steps=[step],
        )

        result = compiler.compile(spec)
        assert result.requires_human_approval is True
        code = result.source_code
        assert f'// [DESTRUCTIVE ACTION BLOCKED]: await page.getByTestId("btn-{idx}").click();' in code


# =============================================================================
# 16. Hardened Fail-Fast Environment Variables & Secret Protection
# =============================================================================

def test_fail_fast_env_var_check_generated_for_secrets(
    compiler: PlaywrightTypeScriptCompiler,
):
    """
    Ensures secrets generate fail-fast runtime checks and never type fallback placeholders.
    Ensures secrets are never logged in diagnostics.
    """
    password_step = TestStepSpecification(
        step_number=1,
        transition_id="tr_pass",
        source_route="/login",
        source_state_id="state_1",
        action_type="fill",
        action_params={"text": "SuperSecretPass123!", "key": "password"},
        locator=LocatorProvenance(
            strategy="test_id",
            value="user-password",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        is_execution_candidate=True,
    )

    token_step = TestStepSpecification(
        step_number=2,
        transition_id="tr_token",
        source_route="/api-settings",
        source_state_id="state_2",
        action_type="fill",
        action_params={"text": "api_token_value_abc", "key": "api_token"},
        locator=LocatorProvenance(
            strategy="test_id",
            value="api-key-input",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_failfast_creds",
        title="Fail-Fast Credential Test",
        steps=[password_step, token_step],
    )

    result = compiler.compile(spec)
    code = result.source_code

    # 1. No plaintext secrets in source code
    assert "SuperSecretPass123!" not in code
    assert "api_token_value_abc" not in code
    assert "<REDACTED_SECRET>" not in code

    # 2. Fail-fast runtime checks generated for step 1 (password)
    assert "const step1Input = process.env.TEST_PASSWORD;" in code
    assert "if (!step1Input) {" in code
    assert 'throw new Error("Missing required environment variable: TEST_PASSWORD");' in code
    assert 'await page.getByTestId("user-password").fill(step1Input);' in code

    # 3. Fail-fast runtime checks generated for step 2 (token/secret)
    assert "const step2Input = process.env.TEST_SECRET;" in code
    assert "if (!step2Input) {" in code
    assert 'throw new Error("Missing required environment variable: TEST_SECRET");' in code
    assert 'await page.getByTestId("api-key-input").fill(step2Input);' in code

    # 4. Diagnostics never contain secret values
    for d in result.diagnostics:
        assert "SuperSecretPass123!" not in d.message
        assert "api_token_value_abc" not in d.message


def test_non_sensitive_inputs_preserve_fixtures(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Legitimate non-sensitive text fixtures are preserved as literal TypeScript strings."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_query",
        source_route="/search",
        source_state_id="state_1",
        action_type="fill",
        action_params={"text": "wireless mechanical keyboard", "field": "query"},
        locator=LocatorProvenance(
            strategy="test_id",
            value="search-input",
            is_safe_for_execution=True,
            validation_status="validated",
        ),
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_query_test",
        title="Fixture Preservation Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    code = result.source_code

    assert 'await page.getByTestId("search-input").fill("wireless mechanical keyboard");' in code
    assert "process.env.TEST_PASSWORD" not in code
    assert "process.env.TEST_SECRET" not in code


# =============================================================================
# 17. Hardened Output Path Confinement & Device Name Protection
# =============================================================================

@pytest.mark.parametrize(
    "invalid_filename",
    [
        "../escape.spec.ts",
        "../../escape.spec.ts",
        "sub/folder.spec.ts",
        "sub\\folder.spec.ts",
        "C:\\Windows\\System32.spec.ts",
        "C:relative.spec.ts",
        "\\\\server\\share\\test.spec.ts",
        "//server/share/test.spec.ts",
        "/etc/passwd.spec.ts",
        "CON.spec.ts",
        "nul.test.ts",
        "aux.spec.ts",
        "PRN.spec.ts",
        "COM1.spec.ts",
        "LPT1.test.ts",
        "test*name.spec.ts",
        "test?name.spec.ts",
        "test:name.spec.ts",
        "test\"name.spec.ts",
        "test<name.spec.ts",
        "test>name.spec.ts",
        "test|name.spec.ts",
        "test\0name.spec.ts",
        "script.sh",
        "script.py",
        "script.exe",
        "script.ts",
        "script.spec.js",
        "",
        "   ",
        " leading_space.spec.ts",
        "trailing_space.spec.ts ",
    ],
)
def test_output_path_confinement_adversarial_paths(
    tmp_path: Path,
    compiler: PlaywrightTypeScriptCompiler,
    invalid_filename: str,
):
    """validate_output_file_path rejects path traversal, drive roots, UNC paths, reserved devices, and illegal extensions."""
    spec = TestSpecification(
        specification_id="spec_path_audit",
        website_id="site_path_audit",
        title="Path Confinement Audit",
        steps=[],
    )

    out_dir = tmp_path / "playwright_specs"

    with pytest.raises(ValueError):
        compiler.compile_to_file(
            specification=spec,
            output_dir=out_dir,
            filename=invalid_filename,
        )


def test_symlink_rejection_in_compile_to_file(
    tmp_path: Path,
    compiler: PlaywrightTypeScriptCompiler,
):
    """compile_to_file rejects writing to an existing symlink."""
    spec = TestSpecification(
        specification_id="spec_symlink_test",
        website_id="site_symlink",
        title="Symlink Rejection Test",
        steps=[],
    )

    out_dir = tmp_path / "playwright_specs"
    out_dir.mkdir(parents=True, exist_ok=True)

    target_file = out_dir / "spec_symlink_test.spec.ts"
    real_file = tmp_path / "real_target.txt"
    real_file.write_text("initial", encoding="utf-8")

    try:
        target_file.symlink_to(real_file)
    except OSError:
        pytest.skip("Creating symlinks is not permitted on this host environment.")

    with pytest.raises(ValueError) as exc_info:
        compiler.compile_to_file(spec, output_dir=out_dir, overwrite=True)
    assert "symlink" in str(exc_info.value).lower()


# =============================================================================
# 18. Unsafe Navigation Pseudo-Protocol Rejection
# =============================================================================

@pytest.mark.parametrize(
    "unsafe_url",
    [
        "javascript:alert(1)",
        "JAVASCRIPT:document.location='http://evil.com'",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "blob:https://example.com/uuid",
    ],
)
def test_unsafe_navigation_action_rejected(
    compiler: PlaywrightTypeScriptCompiler,
    unsafe_url: str,
):
    """Unsafe navigation pseudo-protocols in actions are blocked and trigger error diagnostics."""
    step = TestStepSpecification(
        step_number=1,
        transition_id="tr_unsafe_nav",
        source_route="/dashboard",
        source_state_id="state_1",
        action_type="navigate",
        action_params={"url": unsafe_url},
        is_execution_candidate=True,
    )

    spec = TestSpecification(
        website_id="site_unsafe_nav",
        title="Unsafe Navigation Action Test",
        steps=[step],
    )

    result = compiler.compile(spec)
    assert result.is_successful is False
    assert result.compiled_steps_count == 0
    assert result.skipped_steps_count == 1

    code = result.source_code
    assert "// [UNSAFE NAVIGATION BLOCKED]:" in code
    assert f"await page.goto({to_ts_string(unsafe_url)});" not in code
    assert any(d.rule == "UNSAFE_NAVIGATION_PROTOCOL" and d.level == "error" for d in result.diagnostics)


def test_unsafe_navigation_precondition_rejected(
    compiler: PlaywrightTypeScriptCompiler,
):
    """Unsafe initial URL in preconditions is blocked with an error diagnostic."""
    spec = TestSpecification(
        website_id="site_unsafe_precond",
        title="Unsafe Precondition Navigation",
        steps=[],
    )
    spec.preconditions.initial_url = "javascript:alert(1)"

    result = compiler.compile(spec)
    assert result.is_successful is False
    assert any(d.rule == "UNSAFE_NAVIGATION_PROTOCOL" and d.level == "error" for d in result.diagnostics)
    assert "// [UNSAFE NAVIGATION BLOCKED]:" in result.source_code
    assert "await page.goto(" not in result.source_code


# =============================================================================
# 19. Strict Deterministic Compilation
# =============================================================================

def test_strict_determinism_across_multiple_compilations(
    temp_store: WebsiteKnowledgeStore,
    compiler: PlaywrightTypeScriptCompiler,
):
    """Five independent compilations of the same specification yield bit-for-bit identical code and hash."""
    spec = _create_grounded_spec(temp_store)

    results = [compiler.compile(spec) for _ in range(5)]

    first_code = results[0].source_code
    first_hash = results[0].content_hash

    for r in results[1:]:
        assert r.source_code == first_code
        assert r.content_hash == first_hash
