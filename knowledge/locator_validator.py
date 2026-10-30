from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from browser_use.knowledge.identity import strip_volatile_text
from browser_use.knowledge.snapshot import sanitize_dict_data
from browser_use.knowledge.views import (
    ElementDescriptor,
    LocatorCandidate,
    LocatorStrategy,
    LocatorValidationStatus,
    RuntimeValidationResult,
)

logger = logging.getLogger(__name__)

class SecurityConfigurationError(RuntimeError):
    """Raised when security configuration requirements (such as HMAC secrets) are violated."""
    pass


# Internal secret salt used to sign approved validation results from RuntimeLocatorValidator.
# Supports environment variable BROWSER_USE_VALIDATOR_SECRET with safe testing fallback.
_DEFAULT_HMAC_KEY = b"browser_use_runtime_locator_validator_v2_internal_key"


def get_validator_signing_key(environment: str | None = None) -> bytes:
    """
    Retrieves the HMAC secret key for locator validation tokens.

    Security Invariant:
    In production (environment == 'production' or BROWSER_USE_ENV == 'production'),
    a strong, externally configured BROWSER_USE_VALIDATOR_SECRET (minimum 32 characters)
    is strictly required. If missing or weak, fails closed by raising SecurityConfigurationError.

    In test and development environments, a default key is permitted for deterministic offline testing.
    """
    env = (environment or os.environ.get("BROWSER_USE_ENV") or os.environ.get("ENVIRONMENT", "development")).lower()
    secret = os.environ.get("BROWSER_USE_VALIDATOR_SECRET")

    if env == "production":
        if not secret or len(secret.strip()) < 32:
            raise SecurityConfigurationError(
                "Production environment requires a strong, externally configured BROWSER_USE_VALIDATOR_SECRET "
                "(minimum 32 characters). Missing or weak secret fails closed."
            )
        return secret.strip().encode("utf-8")

    if secret:
        return secret.strip().encode("utf-8")
    return _DEFAULT_HMAC_KEY


def generate_validator_token(
    candidate_id: str,
    intended_element_id: str,
    state_id: str,
    website_id: str,
    status: LocatorValidationStatus,
    matched_count: int,
    tested_at: datetime | str,
    resolved_element_id: str | None = None,
    environment: str | None = None,
) -> str:
    """Computes a verifiable HMAC token over approved validation parameters including resolved_element_id."""
    key = get_validator_signing_key(environment)
    time_str = tested_at.isoformat() if isinstance(tested_at, datetime) else str(tested_at)
    res_id_str = resolved_element_id or ""
    msg = f"{candidate_id}:{intended_element_id}:{res_id_str}:{state_id}:{website_id}:{status.value}:{matched_count}:{time_str}".encode('utf-8')
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_validator_token(
    result: RuntimeValidationResult,
    environment: str | None = None,
    max_age_seconds: float | None = 900.0,
    current_time: datetime | None = None,
) -> bool:
    """Verifies that a RuntimeValidationResult was signed by the approved RuntimeLocatorValidator.

    Security Invariants:
    1. Cryptographic HMAC authenticity: verifies all bound parameters.
    2. Freshness & Expiration window: by default, tokens older than max_age_seconds (default 15 minutes / 900s)
       are strictly rejected as expired.
    3. Clock skew / Future bounds: tokens with timestamps more than 60 seconds into the future are rejected.
    """
    if not result.validator_token:
        return False
    try:
        if max_age_seconds is not None:
            tested_time = result.tested_at
            if isinstance(tested_time, str):
                try:
                    tested_time = datetime.fromisoformat(tested_time)
                except Exception:
                    logger.warning("[RuntimeLocatorValidator] Validator token rejected: invalid ISO timestamp")
                    return False
            if isinstance(tested_time, datetime):
                now = current_time or datetime.now(timezone.utc)
                if tested_time.tzinfo is None:
                    tested_time = tested_time.replace(tzinfo=timezone.utc)
                if now.tzinfo is None:
                    now = now.replace(tzinfo=timezone.utc)

                age_seconds = (now - tested_time).total_seconds()
                if age_seconds > max_age_seconds:
                    logger.warning(
                        f"[RuntimeLocatorValidator] Validator token expired: age is {age_seconds:.1f}s, maximum allowed is {max_age_seconds}s"
                    )
                    return False
                if age_seconds < -60.0:
                    logger.warning(
                        f"[RuntimeLocatorValidator] Validator token rejected: future timestamp detected ({age_seconds:.1f}s)"
                    )
                    return False

        expected = generate_validator_token(
            candidate_id=result.candidate_id,
            intended_element_id=result.intended_element_id,
            state_id=result.state_id,
            website_id=result.website_id,
            status=result.status,
            matched_count=result.matched_count,
            tested_at=result.tested_at,
            resolved_element_id=result.resolved_element_id,
            environment=environment,
        )
        return hmac.compare_digest(result.validator_token, expected)
    except SecurityConfigurationError as exc:
        logger.error(f"[RuntimeLocatorValidator] Security gate failed closed: {exc}")
        return False


class RuntimeLocatorValidator:
    """
    Non-mutating live locator validator operating on an active browser page or mock DOM interface.
    
    Invariants:
    1. Read-only inspection: never executes clicks, submissions, text inputs, or navigations.
    2. Context verification: refuses to validate if page URL/domain is mismatched or stale.
    3. Structural verification: count == 1 is not enough; verifies tag, role, accessible name,
       and stable attributes against intended element.
    4. Produces signed RuntimeValidationResult that cannot be forged by arbitrary dict callers.
    """

    def __init__(self, knowledge_store: Any | None = None, environment: str | None = None) -> None:
        self.knowledge_store = knowledge_store
        self.environment = (
            environment
            or getattr(knowledge_store, 'environment', None)
            or os.environ.get("BROWSER_USE_ENV")
            or "development"
        )

    async def validate_candidate(
        self,
        candidate: LocatorCandidate,
        page: Any,
        intended_element: ElementDescriptor | None = None,
        expected_url: str | None = None,
        state_id: str | None = None,
    ) -> RuntimeValidationResult:
        """
        Validates a candidate locator against the live browser DOM without performing consequential actions.
        """
        start_time = time.perf_counter()
        now = datetime.now(timezone.utc)
        effective_state_id = state_id or candidate.observation_id.split('_')[0] if '_' in candidate.observation_id else 'unknown_state'
        
        # 1. Resolve intended element if not directly supplied
        if intended_element is None and self.knowledge_store is not None:
            try:
                elements = self.knowledge_store.get_elements_for_state(effective_state_id)
                for el in elements:
                    if el.id == candidate.observation_id:
                        intended_element = el
                        break
            except Exception as exc:
                logger.debug(f"[RuntimeLocatorValidator] Failed to look up intended element from store: {exc}")

        intended_id = intended_element.id if intended_element else candidate.observation_id

        # 2. Verify Page Context (Stale context check)
        current_url = ""
        try:
            if hasattr(page, 'get_current_page_url'):
                current_url = await page.get_current_page_url()
            elif hasattr(page, 'url'):
                current_url = page.url() if callable(page.url) else str(page.url)
            elif hasattr(page, 'evaluate'):
                current_url = await page.evaluate("() => window.location.href")
        except Exception as exc:
            logger.warning(f"[RuntimeLocatorValidator] Could not read live page URL: {exc}")

        if expected_url and current_url:
            exp_parsed = urlparse(expected_url)
            curr_parsed = urlparse(current_url)
            # Domain and base route check
            exp_domain = f"{exp_parsed.scheme}://{exp_parsed.netloc}".lower()
            curr_domain = f"{curr_parsed.scheme}://{curr_parsed.netloc}".lower()
            if exp_domain and curr_domain and exp_domain != curr_domain:
                exec_ms = (time.perf_counter() - start_time) * 1000.0
                fail_res = RuntimeValidationResult(
                    candidate_id=candidate.id,
                    intended_element_id=intended_id,
                    state_id=effective_state_id,
                    website_id=candidate.website_id,
                    status=LocatorValidationStatus.STALE,
                    matched_count=0,
                    execution_time_ms=exec_ms,
                    evidence={"expected_url": expected_url, "current_url": current_url},
                    failure_reason=f"Stale context: expected website '{exp_domain}', but current page is '{curr_domain}'",
                    tested_at=now,
                )
                fail_res.validator_token = generate_validator_token(
                    candidate_id=candidate.id,
                    intended_element_id=intended_id,
                    state_id=effective_state_id,
                    website_id=candidate.website_id,
                    status=LocatorValidationStatus.STALE,
                    matched_count=0,
                    tested_at=now,
                    environment=self.environment,
                )
                if self.knowledge_store:
                    self.knowledge_store.record_locator_validation(fail_res)
                return fail_res

        # 3. Resolve Locator Strategy
        locator = None
        try:
            locator = self._resolve_locator(page, candidate)
        except Exception as exc:
            exec_ms = (time.perf_counter() - start_time) * 1000.0
            fail_res = RuntimeValidationResult(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.FAILED,
                matched_count=0,
                execution_time_ms=exec_ms,
                evidence={"strategy": candidate.strategy.value, "value": candidate.value},
                failure_reason=f"Failed to resolve locator for strategy '{candidate.strategy.value}': {exc}",
                tested_at=now,
            )
            fail_res.validator_token = generate_validator_token(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.FAILED,
                matched_count=0,
                tested_at=now,
                environment=self.environment,
            )
            if self.knowledge_store:
                self.knowledge_store.record_locator_validation(fail_res)
            return fail_res

        # 4. Count Matches
        matched_count = 0
        try:
            matched_count = await locator.count()
        except Exception as exc:
            exec_ms = (time.perf_counter() - start_time) * 1000.0
            fail_res = RuntimeValidationResult(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.FAILED,
                matched_count=0,
                execution_time_ms=exec_ms,
                evidence={"strategy": candidate.strategy.value, "value": candidate.value},
                failure_reason=f"Error evaluating locator count: {exc}",
                tested_at=now,
            )
            fail_res.validator_token = generate_validator_token(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.FAILED,
                matched_count=0,
                tested_at=now,
                environment=self.environment,
            )
            if self.knowledge_store:
                self.knowledge_store.record_locator_validation(fail_res)
            return fail_res

        # 5. Evaluate Count Criteria
        if matched_count == 0:
            exec_ms = (time.perf_counter() - start_time) * 1000.0
            res = RuntimeValidationResult(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.FAILED,
                matched_count=0,
                execution_time_ms=exec_ms,
                evidence={"strategy": candidate.strategy.value, "value": candidate.value},
                failure_reason="No elements matched in DOM",
                tested_at=now,
            )
            res.validator_token = generate_validator_token(
                candidate.id, intended_id, effective_state_id, candidate.website_id, LocatorValidationStatus.FAILED, 0, now, environment=self.environment
            )
            if self.knowledge_store:
                self.knowledge_store.record_locator_validation(res)
            return res

        if matched_count > 1:
            exec_ms = (time.perf_counter() - start_time) * 1000.0
            res = RuntimeValidationResult(
                candidate_id=candidate.id,
                intended_element_id=intended_id,
                state_id=effective_state_id,
                website_id=candidate.website_id,
                status=LocatorValidationStatus.AMBIGUOUS,
                matched_count=matched_count,
                execution_time_ms=exec_ms,
                evidence={"strategy": candidate.strategy.value, "value": candidate.value, "matched_count": matched_count},
                failure_reason=f"Ambiguous locator: matched {matched_count} elements in DOM (expected unique match)",
                tested_at=now,
            )
            res.validator_token = generate_validator_token(
                candidate.id, intended_id, effective_state_id, candidate.website_id, LocatorValidationStatus.AMBIGUOUS, matched_count, now, environment=self.environment
            )
            if self.knowledge_store:
                self.knowledge_store.record_locator_validation(res)
            return res

        # 6. Exactly 1 Match: Non-Mutating Semantic and Structural Node Inspection
        node_info = {}
        try:
            target_node = locator.first if hasattr(locator, 'first') else locator
            if hasattr(target_node, 'evaluate'):
                node_info = await target_node.evaluate(
                    """(el) => {
                        const attrs = {};
                        if (el.attributes) {
                            for (let i = 0; i < el.attributes.length; i++) {
                                attrs[el.attributes[i].name] = el.attributes[i].value;
                            }
                        }
                        return {
                            tag_name: (el.tagName || '').toLowerCase(),
                            role: el.getAttribute ? (el.getAttribute('role') || el.role || null) : null,
                            ax_name: el.getAttribute ? (el.getAttribute('aria-label') || el.innerText || el.textContent || '') : '',
                            attributes: attrs
                        };
                    }"""
                )
        except Exception as exc:
            logger.warning(f"[RuntimeLocatorValidator] Failed to inspect live node: {exc}")

        sanitized_evidence = sanitize_dict_data({
            "strategy": candidate.strategy.value,
            "value": candidate.value,
            "matched_count": 1,
            "inspected_node": node_info,
        })

        # 7. Compare with intended element
        status = LocatorValidationStatus.VALIDATED
        resolved_elem_id = intended_id
        failure_reason = None

        if not node_info:
            status = LocatorValidationStatus.FAILED
            resolved_elem_id = None
            failure_reason = "Unable to inspect live DOM node properties"
        elif not intended_element:
            status = LocatorValidationStatus.FAILED
            resolved_elem_id = None
            failure_reason = "Intended element descriptor not found for identity verification"
        else:
            live_tag = (node_info.get('tag_name') or '').lower()
            live_role = (node_info.get('role') or '').lower() if node_info.get('role') else None
            live_name = strip_volatile_text(str(node_info.get('ax_name') or ''))
            live_attrs = node_info.get('attributes') or {}

            exp_tag = (intended_element.tag_name or '').lower()
            exp_role = (intended_element.role or '').lower() if intended_element.role else None
            exp_name = strip_volatile_text(str(intended_element.ax_name or intended_element.text_content or ''))

            # Check tag compatibility
            if exp_tag and live_tag and exp_tag != live_tag:
                status = LocatorValidationStatus.FAILED
                resolved_elem_id = None
                failure_reason = f"Tag mismatch: expected <{exp_tag}>, matched <{live_tag}>"

            # Check role compatibility
            elif exp_role and live_role and exp_role != live_role:
                status = LocatorValidationStatus.FAILED
                resolved_elem_id = None
                failure_reason = f"Role mismatch: expected '{exp_role}', matched '{live_role}'"

            # Check name compatibility
            elif exp_name and live_name and exp_name.lower() not in live_name.lower():
                status = LocatorValidationStatus.FAILED
                resolved_elem_id = None
                failure_reason = f"Accessible name mismatch: expected '{exp_name}', matched '{live_name}'"

            # Check stable attribute compatibility if available
            elif intended_element.attributes:
                for k, v in intended_element.attributes.items():
                    if k in ('id', 'name', 'data-testid', 'data-test', 'type') and k in live_attrs:
                        if str(live_attrs[k]) != str(v):
                            status = LocatorValidationStatus.FAILED
                            resolved_elem_id = None
                            failure_reason = f"Attribute '{k}' mismatch: expected '{v}', matched '{live_attrs[k]}'"
                            break

        exec_ms = (time.perf_counter() - start_time) * 1000.0
        final_res = RuntimeValidationResult(
            candidate_id=candidate.id,
            intended_element_id=intended_id,
            state_id=effective_state_id,
            website_id=candidate.website_id,
            status=status,
            matched_count=1,
            resolved_element_id=resolved_elem_id,
            execution_time_ms=exec_ms,
            evidence=sanitized_evidence,
            failure_reason=failure_reason,
            tested_at=now,
        )
        final_res.validator_token = generate_validator_token(
            candidate_id=candidate.id,
            intended_element_id=intended_id,
            state_id=effective_state_id,
            website_id=candidate.website_id,
            status=status,
            matched_count=1,
            tested_at=now,
            resolved_element_id=resolved_elem_id,
            environment=self.environment,
        )

        # 8. Persist validation attempt through the hardened store interface
        if self.knowledge_store:
            self.knowledge_store.record_locator_validation(final_res)

        return final_res

    def _resolve_locator(self, page: Any, candidate: LocatorCandidate) -> Any:
        """Resolves declared candidate strategy to a Playwright Locator or protocol object."""
        strat = candidate.strategy
        val = candidate.value

        if strat == LocatorStrategy.TEST_ID:
            if hasattr(page, 'get_by_test_id'):
                return page.get_by_test_id(val)
            return page.locator(f'[data-testid="{val}"]')

        elif strat == LocatorStrategy.LABEL:
            if hasattr(page, 'get_by_label'):
                return page.get_by_label(val)
            return page.locator(f'label:has-text("{val}")')

        elif strat == LocatorStrategy.PLACEHOLDER:
            if hasattr(page, 'get_by_placeholder'):
                return page.get_by_placeholder(val)
            return page.locator(f'[placeholder="{val}"]')

        elif strat == LocatorStrategy.ROLE_AND_NAME:
            if hasattr(page, 'get_by_role'):
                # Try parsing role and name if structured e.g. "role[name='Name']"
                if '[' in val and 'name=' in val:
                    parts = val.split('[name=')
                    role_part = parts[0].strip()
                    name_part = parts[1].rstrip(']').strip('\'"')
                    return page.get_by_role(role_part, name=name_part)
            return page.locator(val)

        elif strat in (LocatorStrategy.ATTRIBUTE, LocatorStrategy.CSS):
            return page.locator(val)

        elif strat == LocatorStrategy.XPATH:
            xpath_sel = val if val.startswith('xpath=') else f'xpath={val}'
            return page.locator(xpath_sel)

        else:
            raise ValueError(f"Unsupported locator strategy: {strat}")
