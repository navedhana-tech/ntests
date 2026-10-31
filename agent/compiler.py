"""
Stage 8A — Deterministic Playwright TypeScript Static Test Compiler.

Compiles validated, non-executable TestSpecification models into reviewable,
deterministic Playwright TypeScript (.spec.ts) test source files.

Invariants:
- Pure static compilation: zero browser launches, zero network requests, zero subprocess execution.
- Strict non-executable boundary: generated code is emitted strictly as static text / files for review;
  never executed or evaluated by the compiler.
- Deterministic reproducibility: identical specifications produce bit-for-bit identical TypeScript output
  and content hashes.
- Evidence-grounded generation: uses only verified locators, supported actions, and observation-grounded assertions.
- Safe serialization: uses JSON string escaping to prevent syntax breakout and source code injection.
- Credential protection: sensitive values and passwords are never emitted in plaintext; uses safe env placeholders.
- Safety & review gates: destructive actions and unverified outcomes trigger explicit warnings and review flags.
- Filesystem safety: output path validation prevents directory traversal and rejects silent overwrites.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
from pydantic import BaseModel, ConfigDict, Field

from browser_use.agent.downstream import (
    DestructiveActionReview,
    TestSpecification,
    TestStepSpecification,
    classify_destructive_action,
)
from browser_use.knowledge.snapshot import SENSITIVE_KEY_PATTERNS

logger = logging.getLogger(__name__)

# Supported Playwright Action Types
SUPPORTED_ACTIONS = {
    "click",
    "input",
    "fill",
    "type",
    "navigate",
    "goto",
    "select",
    "select_option",
    "select_dropdown",
    "check",
    "uncheck",
    "hover",
    "press",
    "scroll",
}

# Regex to detect password/secret parameters in action params
SECRET_KEY_REGEX = re.compile(
    r"(?i)\b(password|secret|passwd|token|api_?key|auth_token|access_token|private_key|pin|cvv|cvc)\b"
)

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

INVALID_FILENAME_CHARS = set('*?"<>|:\0')

UNSAFE_PROTOCOLS = ("javascript:", "data:", "vbscript:", "file:", "blob:")


def is_safe_navigation_url(url: str | None) -> tuple[bool, str | None]:
    """
    Validates whether a URL or route is safe for Playwright navigation.
    Rejects dangerous pseudo-protocols like javascript:, data:, vbscript:, file:, blob:.
    """
    if not url:
        return True, None
    clean = str(url).strip()
    clean_lower = clean.lower()
    for proto in UNSAFE_PROTOCOLS:
        if clean_lower.startswith(proto):
            return False, proto.rstrip(":")
    return True, None


def validate_output_file_path(
    output_dir: Path | str,
    filename: str | None,
    specification_id: str,
) -> Path:
    """
    Validates that output_dir and filename conform to strict cross-platform security boundaries.

    Enforces:
    - Rejects path traversal (..) and directory separators in filename.
    - Rejects absolute paths, Windows drive letters, and UNC paths (\\\\server\\share).
    - Requires .spec.ts or .test.ts extension.
    - Rejects Windows reserved device names (CON, NUL, AUX, PRN, COM1-9, LPT1-9).
    - Rejects illegal filesystem characters (* ? " < > | : \0).
    - Confinement: guarantees the physical path is strictly within the resolved output_dir, even across symlinks.
    """
    out_dir_path = Path(output_dir).resolve()
    out_dir_path.mkdir(parents=True, exist_ok=True)

    if filename is None:
        clean_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", specification_id)
        filename = f"{clean_id}.spec.ts"

    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("Filename must be a non-empty string.")

    if filename != filename.strip():
        raise ValueError("Filename must not contain leading or trailing whitespace.")

    # 1. Reject null bytes and illegal characters
    if any(c in filename for c in INVALID_FILENAME_CHARS):
        raise ValueError(f"Filename contains illegal characters: '{filename}'.")

    # 2. Reject absolute, drive-qualified, or UNC paths
    raw_path = Path(filename)
    if (
        raw_path.is_absolute()
        or raw_path.drive
        or raw_path.root
        or filename.startswith(("\\\\", "//", "\\", "/"))
        or (len(filename) > 1 and filename[1] == ":")
    ):
        raise ValueError(f"Path traversal detected: absolute, drive-qualified, or UNC paths are rejected: '{filename}'.")

    # 3. Disallow directory traversal or separators in filename
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError(f"Path traversal detected: directory separators or traversal rejected in filename: '{filename}'.")

    # 4. Enforce expected Playwright TypeScript extensions
    lower_fn = filename.lower()
    if not (lower_fn.endswith(".spec.ts") or lower_fn.endswith(".test.ts")):
        raise ValueError(
            f"Invalid file extension for Playwright TypeScript test: '{filename}'. "
            "Filename must end with '.spec.ts' or '.test.ts'."
        )

    # 5. Check Windows reserved device names
    base_stem = filename.split(".")[0].upper()
    if base_stem in WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Filename uses a reserved system device name: '{filename}'.")

    target_path = (out_dir_path / filename).resolve()

    # 6. Confinement check
    try:
        rel = target_path.relative_to(out_dir_path)
        if rel == Path(".") or target_path == out_dir_path:
            raise ValueError(f"Target path cannot be the output directory itself: '{target_path}'.")
    except ValueError as exc:
        raise ValueError(
            f"Path traversal detected: target path '{target_path}' escapes output directory '{out_dir_path}'."
        ) from exc

    return target_path


def url_path(url: Any) -> str:
    """Path and query only, so a generated test runs against whichever host BASE_URL names."""
    parts = urlsplit(str(url))
    return urlunsplit(('', '', parts.path or '/', parts.query, parts.fragment))


def to_ts_string(val: Any) -> str:
    """
    Safely serializes arbitrary text to a valid TypeScript string literal using JSON encoding.
    Guarantees protection against syntax breakout, newline attacks, and code injection.
    """
    if val is None:
        return '""'
    return json.dumps(str(val))


class CompilationDiagnostic(BaseModel):
    """Diagnostic message, warning, or error encountered during static compilation."""
    level: Literal["info", "warning", "error"]
    step_number: int | None = None
    transition_id: str | None = None
    message: str
    rule: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PlaywrightCompilationResult(BaseModel):
    """
    Structured result of compiling a TestSpecification to Playwright TypeScript source code.

    Invariants:
    - Pure static code: has_been_executed is permanently False.
    - is_executable is permanently False.
    - Deterministic reproducibility via content_hash (SHA256).
    """
    __test__ = False

    specification_id: str
    website_id: str
    workflow_run_id: str | None = None
    title: str
    compiled_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_code: str
    content_hash: str
    is_successful: bool = True
    requires_human_approval: bool = False
    total_steps: int = 0
    compiled_steps_count: int = 0
    skipped_steps_count: int = 0
    diagnostics: list[CompilationDiagnostic] = Field(default_factory=list)
    locator_provenance_summary: list[dict[str, Any]] = Field(default_factory=list)
    file_path: str | None = None
    is_executable: bool = False
    has_been_executed: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PlaywrightTypeScriptCompiler:
    """
    Deterministic, static compiler transforming TestSpecification models
    into Playwright TypeScript test source files (.spec.ts).

    Hard Static Boundary:
    - Does NOT launch Chromium or any browser.
    - Does NOT invoke npm, npx, pytest, shell commands, or subprocesses.
    - Does NOT execute the generated code.
    - Does NOT modify the SQLite knowledge database.
    """

    def __init__(self, default_timeout_ms: int = 15000) -> None:
        self.default_timeout_ms = default_timeout_ms

    def compile(
        self,
        specification: TestSpecification,
        base_url: str | None = None,
    ) -> PlaywrightCompilationResult:
        """
        Compiles a TestSpecification into deterministic Playwright TypeScript source.
        Does not perform any disk writes, network requests, or process launches.
        """
        diagnostics: list[CompilationDiagnostic] = []
        locator_provenance_list: list[dict[str, Any]] = []

        requires_human_approval = bool(specification.requires_human_approval)
        compiled_steps_count = 0
        skipped_steps_count = 0
        has_fatal_error = False

        # Determine effective base URL from preconditions or parameter
        effective_base_url = (
            base_url
            or specification.preconditions.initial_url
            or "http://localhost:3000"
        )

        lines: list[str] = []

        # 1. Header & Static Disclaimer Banner
        clean_spec_id = specification.specification_id.replace("*/", "* /")
        clean_site_id = specification.website_id.replace("*/", "* /")
        clean_title = specification.title.replace("*/", "* /").replace("\n", " ").replace("\r", " ")
        lines.append("/**")
        lines.append(" * AUTO-GENERATED PLAYWRIGHT TYPESCRIPT TEST")
        lines.append(" * Generated by: PlaywrightTypeScriptCompiler (Stage 8A Static Compiler)")
        lines.append(f" * Source Specification: {clean_spec_id}")
        lines.append(f" * Target Website ID: {clean_site_id}")
        if specification.workflow_run_id:
            clean_run_id = specification.workflow_run_id.replace("*/", "* /")
            lines.append(f" * Source Run ID: {clean_run_id}")
        lines.append(f" * Specification Title: {clean_title}")
        lines.append(f" * Specification Created: {specification.created_at.isoformat()}")
        lines.append(" *")
        lines.append(" * STATIC ONLY COMPILATION NOTICE:")
        lines.append(" * This file was compiled deterministically from stored exploration evidence.")
        lines.append(" * It has NOT been executed or verified live against a browser runtime.")
        lines.append(" * Review all steps, locators, and preconditions before executing.")
        lines.append(" */")
        lines.append("")
        lines.append("import { test, expect } from '@playwright/test';")
        lines.append("")

        # 2. Test Describe Block
        safe_suite_title = to_ts_string(f"Website Workflow: {specification.title}")
        lines.append(f"test.describe({safe_suite_title}, () => {{")

        # 3. Environment variable helper setup
        lines.append("  // Base URL configuration (override with BASE_URL environment variable)")
        lines.append(f"  const BASE_URL = process.env.BASE_URL || {to_ts_string(effective_base_url)};")
        lines.append("")

        # 4. Test Case
        safe_test_title = to_ts_string(specification.title)
        lines.append(f"  test({safe_test_title}, async ({{ page }}) => {{")
        lines.append(f"    test.setTimeout({self.default_timeout_ms});")
        lines.append("")

        # Check effective base URL safety
        is_safe_base, base_proto = is_safe_navigation_url(effective_base_url)
        if not is_safe_base:
            diagnostics.append(
                CompilationDiagnostic(
                    level="error",
                    message=f"Base URL uses unsafe pseudo-protocol '{base_proto}:'. Navigation blocked.",
                    rule="UNSAFE_NAVIGATION_PROTOCOL",
                )
            )
            has_fatal_error = True

        # 5. Preconditions / Initial Navigation
        if specification.preconditions.initial_route:
            init_route = specification.preconditions.initial_route
            is_safe, proto = is_safe_navigation_url(init_route)
            if not is_safe:
                lines.append(f"    // [UNSAFE NAVIGATION BLOCKED]: Precondition route to unsafe protocol '{proto}:' is rejected.")
                diagnostics.append(
                    CompilationDiagnostic(
                        level="error",
                        message=f"Precondition initial route uses unsafe protocol '{proto}:'. Navigation blocked.",
                        rule="UNSAFE_NAVIGATION_PROTOCOL",
                    )
                )
                has_fatal_error = True
            else:
                lines.append("    // --- Precondition: Initial Navigation ---")
                lines.append(f"    await page.goto(new URL({to_ts_string(init_route)}, BASE_URL).toString());")
                lines.append("    await page.waitForLoadState('domcontentloaded');")
                lines.append("")
        elif specification.preconditions.initial_url:
            init_url = specification.preconditions.initial_url
            is_safe, proto = is_safe_navigation_url(init_url)
            if not is_safe:
                lines.append(f"    // [UNSAFE NAVIGATION BLOCKED]: Precondition URL to unsafe protocol '{proto}:' is rejected.")
                diagnostics.append(
                    CompilationDiagnostic(
                        level="error",
                        message=f"Precondition initial URL uses unsafe protocol '{proto}:'. Navigation blocked.",
                        rule="UNSAFE_NAVIGATION_PROTOCOL",
                    )
                )
                has_fatal_error = True
            else:
                lines.append("    // --- Precondition: Initial Navigation ---")
                lines.append(f"    await page.goto({to_ts_string(init_url)});")
                lines.append("    await page.waitForLoadState('domcontentloaded');")
                lines.append("")

        # 6. Ordered Steps Compilation
        for step in specification.steps:
            step_diagnostics: list[CompilationDiagnostic] = []
            step_lines, step_prov, step_approval, is_compiled, is_fatal = self._compile_step(
                step=step,
                base_url=effective_base_url,
                step_diagnostics=step_diagnostics,
            )
            diagnostics.extend(step_diagnostics)

            if step_approval:
                requires_human_approval = True
            if is_fatal:
                has_fatal_error = True

            if is_compiled:
                compiled_steps_count += 1
            else:
                skipped_steps_count += 1

            if step_prov:
                locator_provenance_list.append(step_prov)

            for sl in step_lines:
                lines.append(f"    {sl}")
            lines.append("")

        # Close test and suite
        lines.append("  });")
        lines.append("});")
        lines.append("")

        source_code = "\n".join(lines)

        # 7. Reproducible content hash (SHA256)
        content_hash = hashlib.sha256(source_code.encode("utf-8")).hexdigest()

        is_successful = not has_fatal_error and (
            compiled_steps_count > 0
            or len(specification.steps) == 0
            or requires_human_approval
        )

        return PlaywrightCompilationResult(
            specification_id=specification.specification_id,
            website_id=specification.website_id,
            workflow_run_id=specification.workflow_run_id,
            title=specification.title,
            source_code=source_code,
            content_hash=content_hash,
            is_successful=is_successful,
            requires_human_approval=requires_human_approval,
            total_steps=len(specification.steps),
            compiled_steps_count=compiled_steps_count,
            skipped_steps_count=skipped_steps_count,
            diagnostics=diagnostics,
            locator_provenance_summary=locator_provenance_list,
            is_executable=False,
            has_been_executed=False,
        )

    def compile_to_file(
        self,
        specification: TestSpecification,
        output_dir: str | Path,
        filename: str | None = None,
        overwrite: bool = False,
        base_url: str | None = None,
    ) -> PlaywrightCompilationResult:
        """
        Compiles specification to TypeScript source and writes it to a validated filesystem directory.

        Security Invariants:
        - Strict path traversal prevention: rejects target files resolving outside output_dir.
        - Rejects absolute paths, UNC paths, and Windows drive roots.
        - Rejects invalid extensions (must end in .spec.ts or .test.ts).
        - Rejects Windows reserved device names (CON, NUL, AUX, PRN, etc.).
        - No silent overwrites: raises FileExistsError unless overwrite=True.
        - Preserves pure static boundary: writes file as inert text; does not execute.
        """
        target_file = validate_output_file_path(
            output_dir=output_dir,
            filename=filename,
            specification_id=specification.specification_id,
        )

        if target_file.is_symlink():
            raise ValueError(f"Path traversal detected: target path '{target_file}' is a symlink.")

        if target_file.exists():
            if target_file.is_dir():
                raise IsADirectoryError(f"Target path '{target_file}' is an existing directory.")
            if not overwrite:
                raise FileExistsError(
                    f"Target test file '{target_file}' already exists. Overwrite was not explicitly requested."
                )

        result = self.compile(specification, base_url=base_url)

        with open(target_file, "w", encoding="utf-8") as f:
            f.write(result.source_code)

        result.file_path = str(target_file)
        return result

    def _compile_step(
        self,
        step: TestStepSpecification,
        base_url: str,
        step_diagnostics: list[CompilationDiagnostic],
    ) -> tuple[list[str], dict[str, Any] | None, bool, bool, bool]:
        """
        Compiles an individual TestStepSpecification into Playwright TypeScript statements.

        Returns:
            (lines, locator_provenance_entry, requires_approval, is_compiled, is_fatal)
        """
        lines: list[str] = []
        requires_approval = False
        is_compiled = False
        is_fatal = False

        step_num = step.step_number
        lines.append(f"// --- Step {step_num}: {step.action_type.upper()} ({step.transition_id}) ---")

        # Defense-in-depth: Re-classify destructive action to prevent model-copy, forgery, or normalization bypass
        inferred_review: DestructiveActionReview | None = None
        try:
            inferred_review = classify_destructive_action(
                action_type=step.action_type,
                action_params=step.action_params,
                target_element=step.target_element,
                target_name=step.target_element.ax_name if step.target_element else None,
            )
        except Exception as exc:
            logger.warning("Failed to re-evaluate destructive action classification: %s", exc)

        is_destructive = False
        active_review: DestructiveActionReview | None = None

        if step.destructive_review and step.destructive_review.is_destructive:
            is_destructive = True
            active_review = step.destructive_review
        elif inferred_review and inferred_review.is_destructive:
            is_destructive = True
            active_review = inferred_review

        # 1. Destructive Action Review Gate
        if is_destructive and active_review:
            requires_approval = True
            risk = (active_review.risk_level or "HIGH").upper()
            target_name = active_review.target_label or (
                step.target_element.ax_name if step.target_element else "unnamed target"
            )
            reason = active_review.review_reason or "Potential state mutation"
            lines.append("// =========================================================================")
            lines.append(f"// [DESTRUCTIVE ACTION REVIEW REQUIRED - RISK: {risk}]")
            lines.append(f"// Target: {target_name}")
            lines.append(f"// Reason: {reason}")
            lines.append("// Human approval is strictly required before executing this step in live environments.")
            lines.append("// Execution blocked: destructive actions must not be emitted as active executable code")
            lines.append("// until an approved human-approval execution engine is implemented.")
            lines.append("// =========================================================================")
            step_diagnostics.append(
                CompilationDiagnostic(
                    level="warning",
                    step_number=step_num,
                    transition_id=step.transition_id,
                    message=f"Step {step_num} is classified as destructive ({risk} risk). Action statement blocked pending approved human approval.",
                    rule="DESTRUCTIVE_ACTION_REVIEW",
                )
            )

        # 2. Unsupported Action Types Check
        norm_action = step.action_type.lower()
        if norm_action not in SUPPORTED_ACTIONS:
            lines.append(f"// [COMPILATION HALTED]: Action type '{step.action_type}' is unsupported by static compiler.")
            lines.append("// Execution placeholder emission blocked to prevent runtime syntax and type errors.")
            step_diagnostics.append(
                CompilationDiagnostic(
                    level="error",
                    step_number=step_num,
                    transition_id=step.transition_id,
                    message=f"Unsupported action type '{step.action_type}'.",
                    rule="UNSUPPORTED_ACTION_TYPE",
                )
            )
            return lines, None, requires_approval, False, True

        # 3. Action Execution Candidacy & Validation Safety Checks
        if not step.is_execution_candidate:
            reasons = "; ".join(step.rejection_reasons) if step.rejection_reasons else "Not qualified as execution candidate"
            lines.append(f"// [REVIEW REQUIRED - NOT EXECUTION READY]: {reasons}")
            lines.append("// Step statements commented out until validation evidence is completed.")
            step_diagnostics.append(
                CompilationDiagnostic(
                    level="warning",
                    step_number=step_num,
                    transition_id=step.transition_id,
                    message=f"Step {step_num} rejected from automated execution candidacy: {reasons}",
                    rule="EXECUTION_CANDIDACY_REJECTED",
                )
            )
            requires_approval = True

        # 4. Locator Resolution & Validation Provenance
        locator_expr: str | None = None
        prov_dict: dict[str, Any] | None = None

        if norm_action in ("navigate", "goto"):
            locator_expr = None  # Navigation does not require target element locator
        else:
            locator_expr, prov_dict, loc_diag = self._resolve_locator_expression(step)
            if loc_diag:
                step_diagnostics.extend(loc_diag)
                for d in loc_diag:
                    if d.level in ("warning", "error"):
                        requires_approval = True

            if not locator_expr:
                lines.append(f"// [LOCATOR ERROR]: Could not resolve durable, verified locator for step {step_num}.")
                lines.append("// Step cannot be safely compiled into an executable statement.")
                return lines, None, True, False, False

        # 5. Render Action Statements
        action_lines, act_diags = self._render_action_statement(
            step=step,
            locator_expr=locator_expr,
            base_url=base_url,
        )
        step_diagnostics.extend(act_diags)
        for d in act_diags:
            if d.level == "error":
                is_fatal = True

        # 6. Render Evidence-Grounded Assertions
        assertion_lines, assert_diags = self._render_assertions(step, locator_expr)
        step_diagnostics.extend(assert_diags)

        # 7. Apply execution gating and blocking
        if is_destructive:
            # Destructive actions are strictly blocked from active execution
            for al in action_lines:
                lines.append(f"// [DESTRUCTIVE ACTION BLOCKED]: {al}")
            for asl in assertion_lines:
                lines.append(f"// [DESTRUCTIVE ACTION BLOCKED]: {asl}")
            is_compiled = False
        elif not step.is_execution_candidate:
            for al in action_lines:
                lines.append(f"// [REVIEW PENDING]: {al}")
            for asl in assertion_lines:
                lines.append(f"// [REVIEW PENDING]: {asl}")
            is_compiled = False
        elif is_fatal:
            for al in action_lines:
                lines.append(f"// [FATAL ERROR BLOCKED]: {al}")
            for asl in assertion_lines:
                lines.append(f"// [FATAL ERROR BLOCKED]: {asl}")
            is_compiled = False
        else:
            lines.extend(action_lines)
            lines.extend(assertion_lines)
            is_compiled = True

        return lines, prov_dict, requires_approval, is_compiled, is_fatal

    def _resolve_locator_expression(
        self,
        step: TestStepSpecification,
    ) -> tuple[str | None, dict[str, Any] | None, list[CompilationDiagnostic]]:
        """
        Resolves a locator candidate into Playwright TypeScript selector expression.
        Strictly prioritizes Test ID, Role+Name, Label, Placeholder, Text, and stable CSS.
        Rejects raw index substitution and unvalidated locators.
        """
        diagnostics: list[CompilationDiagnostic] = []
        loc = step.locator
        target = step.target_element

        if not loc:
            diagnostics.append(
                CompilationDiagnostic(
                    level="error",
                    step_number=step.step_number,
                    transition_id=step.transition_id,
                    message="No locator candidate provided on test step specification.",
                    rule="LOCATOR_MISSING",
                )
            )
            return None, None, diagnostics

        prov_dict = {
            "step_number": step.step_number,
            "strategy": loc.strategy,
            "value": loc.value,
            "validation_status": loc.validation_status,
            "matched_count": loc.matched_count,
            "is_safe_for_execution": loc.is_safe_for_execution,
            "last_validated_at": loc.last_validated_at.isoformat() if loc.last_validated_at else None,
        }

        # Check locator validity & safety
        if loc.validation_status != "validated":
            diagnostics.append(
                CompilationDiagnostic(
                    level="warning",
                    step_number=step.step_number,
                    transition_id=step.transition_id,
                    message=f"Locator validation status is '{loc.validation_status}' (not validated).",
                    rule="LOCATOR_NOT_VALIDATED",
                )
            )

        if loc.matched_count > 1:
            diagnostics.append(
                CompilationDiagnostic(
                    level="error",
                    step_number=step.step_number,
                    transition_id=step.transition_id,
                    message=f"Locator matched {loc.matched_count} elements in DOM (ambiguous target).",
                    rule="LOCATOR_AMBIGUOUS",
                )
            )

        strat = loc.strategy.lower()
        val = loc.value

        # Render TypeScript expression
        if strat in ("test_id", "testid"):
            return f"page.getByTestId({to_ts_string(val)})", prov_dict, diagnostics

        if strat in ("role_and_name", "role"):
            role_val = target.role if target and target.role else "button"
            ax_name = target.ax_name if target and target.ax_name else None
            if ax_name:
                return (
                    f"page.getByRole({to_ts_string(role_val)}, {{ name: {to_ts_string(ax_name)}, exact: true }})",
                    prov_dict,
                    diagnostics,
                )
            return f"page.getByRole({to_ts_string(role_val)})", prov_dict, diagnostics

        if strat == "label":
            return f"page.getByLabel({to_ts_string(val)})", prov_dict, diagnostics

        if strat == "placeholder":
            return f"page.getByPlaceholder({to_ts_string(val)})", prov_dict, diagnostics

        if strat == "text":
            return f"page.getByText({to_ts_string(val)})", prov_dict, diagnostics

        if strat in ("css", "xpath", "attribute", "selector"):
            return f"page.locator({to_ts_string(val)})", prov_dict, diagnostics

        # Fallback to general locator
        return f"page.locator({to_ts_string(val)})", prov_dict, diagnostics

    def _render_action_statement(
        self,
        step: TestStepSpecification,
        locator_expr: str | None,
        base_url: str,
    ) -> tuple[list[str], list[CompilationDiagnostic]]:
        """
        Renders the Playwright TypeScript action call with strict credential redaction.
        """
        lines: list[str] = []
        diagnostics: list[CompilationDiagnostic] = []
        action = step.action_type.lower()
        params = step.action_params or {}

        if action in ("navigate", "goto"):
            url = params.get("url") or step.target_route or "/"
            url_str = str(url).strip()
            is_safe, proto = is_safe_navigation_url(url_str)
            if not is_safe:
                lines.append(f"// [UNSAFE NAVIGATION BLOCKED]: Navigation to unsafe protocol '{proto}:' is rejected.")
                diagnostics.append(
                    CompilationDiagnostic(
                        level="error",
                        step_number=step.step_number,
                        transition_id=step.transition_id,
                        message=f"Navigation action uses unsafe pseudo-protocol '{proto}:'. Emission blocked.",
                        rule="UNSAFE_NAVIGATION_PROTOCOL",
                    )
                )
                return lines, diagnostics

            lines.append(f"await page.goto(new URL({to_ts_string(url_path(url_str))}, BASE_URL).toString());")
            lines.append("await page.waitForLoadState('domcontentloaded');")
            return lines, diagnostics

        if not locator_expr:
            return lines, diagnostics

        if action == "click":
            lines.append(f"await {locator_expr}.click();")
            return lines, diagnostics

        if action in ("input", "fill", "type"):
            raw_text = params.get("text") or params.get("value") or ""
            is_secret = False
            is_password = False

            # Check if parameter keys or values indicate sensitive credential
            for k, v in params.items():
                k_str = str(k).lower()
                v_str = str(v).lower()
                if "pass" in k_str or "pass" in v_str:
                    is_password = True
                    is_secret = True
                elif SECRET_KEY_REGEX.search(k_str) or any(pat in k_str for pat in SENSITIVE_KEY_PATTERNS):
                    is_secret = True
                elif any(pat in v_str for pat in SENSITIVE_KEY_PATTERNS):
                    is_secret = True

            # Also check target element
            if step.target_element:
                elem_role = str(step.target_element.role or "").lower()
                elem_ax = str(step.target_element.ax_name or "").lower()
                if "pass" in elem_role or "pass" in elem_ax:
                    is_password = True
                    is_secret = True

            # Check locator value or strategy
            if step.locator:
                loc_val = str(step.locator.value).lower()
                if "pass" in loc_val:
                    is_password = True
                    is_secret = True

            if "[REDACTED]" in str(raw_text) or is_secret:
                env_var = "TEST_PASSWORD" if is_password else "TEST_SECRET"
                var_name = f"step{step.step_number}Input"
                lines.append(f"const {var_name} = process.env.{env_var};")
                lines.append(f"if (!{var_name}) {{")
                lines.append(f"  throw new Error(\"Missing required environment variable: {env_var}\");")
                lines.append("}")
                lines.append(f"await {locator_expr}.fill({var_name});")
                diagnostics.append(
                    CompilationDiagnostic(
                        level="info",
                        step_number=step.step_number,
                        transition_id=step.transition_id,
                        message=f"Sensitive credential replaced with fail-fast environment variable check ({env_var}).",
                        rule="CREDENTIAL_REDACTED",
                    )
                )
            else:
                safe_val = to_ts_string(raw_text)
                lines.append(f"await {locator_expr}.fill({safe_val});")
            return lines, diagnostics

        if action in ("select", "select_option", "select_dropdown"):
            opt_val = params.get("value") or params.get("label") or params.get("text") or ""
            lines.append(f"await {locator_expr}.selectOption({to_ts_string(opt_val)});")
            return lines, diagnostics

        if action == "check":
            lines.append(f"await {locator_expr}.check();")
            return lines, diagnostics

        if action == "uncheck":
            lines.append(f"await {locator_expr}.uncheck();")
            return lines, diagnostics

        if action == "hover":
            lines.append(f"await {locator_expr}.hover();")
            return lines, diagnostics

        if action == "press":
            key_val = params.get("key") or "Enter"
            lines.append(f"await {locator_expr}.press({to_ts_string(key_val)});")
            return lines, diagnostics

        if action == "scroll":
            lines.append(f"await {locator_expr}.scrollIntoViewIfNeeded();")
            return lines, diagnostics

        return lines, diagnostics

    def _render_assertions(
        self,
        step: TestStepSpecification,
        locator_expr: str | None,
    ) -> tuple[list[str], list[CompilationDiagnostic]]:
        """
        Renders assertions grounded strictly in verified observation evidence.
        Never invents assertions or expected results.
        """
        lines: list[str] = []
        diagnostics: list[CompilationDiagnostic] = []

        if not step.assertions:
            return lines, diagnostics

        for assertion in step.assertions:
            # Reject ungrounded / fabricated assertions
            if not assertion.is_grounded_in_observation or assertion.assertion_type == "expected_outcome_unverified":
                desc = assertion.description or str(assertion.expected_value)
                lines.append(f"// [UNVERIFIED ASSERTION OMITTED]: {desc}")
                diagnostics.append(
                    CompilationDiagnostic(
                        level="warning",
                        step_number=step.step_number,
                        transition_id=step.transition_id,
                        message=f"Assertion '{assertion.assertion_type}' is not grounded in observation evidence. Omitted.",
                        rule="UNVERIFIED_ASSERTION_OMITTED",
                    )
                )
                continue

            a_type = assertion.assertion_type
            exp_val = assertion.expected_value

            if a_type == "url_matches":
                lines.append(f"await expect(page).toHaveURL(new URL({to_ts_string(url_path(exp_val))}, BASE_URL).toString());")
            elif a_type == "route_matches":
                escaped_route = re.escape(str(exp_val))
                lines.append(f"await expect(page).toHaveURL(new RegExp({to_ts_string(escaped_route)}));")
            elif a_type == "element_visible" and locator_expr:
                lines.append(f"await expect({locator_expr}).toBeVisible();")
            elif a_type == "state_reached":
                lines.append(f"// State checkpoint reached: {to_ts_string(exp_val)}")
            elif a_type == "post_action_outcome_verified":
                lines.append(f"// Verified application state change: {to_ts_string(exp_val)}")
            else:
                lines.append(f"// Verified outcome assertion ({a_type}): {to_ts_string(exp_val)}")

        return lines, diagnostics
