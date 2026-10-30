from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from browser_use.knowledge.snapshot import (
    sanitize_action_params,
    sanitize_dict_data,
    sanitize_text_value,
)
from browser_use.knowledge.store import _parse_db_datetime
from browser_use.knowledge.views import (
    AccessibilityIssueReport,
    AutomationTransitionView,
    ContextApplicability,
    ElementDescriptor,
    LocatorCandidate,
    LocatorHealthReport,
    LocatorStrategy,
    LocatorValidation,
    LocatorValidationStatus,
    LogicalIdentityHealthReport,
    ManualLogicalElementView,
    ManualTestingCatalogView,
    RankedLocatorCandidate,
    ValidationStatus,
    WebsiteReliabilityReport,
)

logger = logging.getLogger(__name__)


# =========================================================================
# 1. Locator Ranking Engine
# =========================================================================

STRATEGY_WEIGHTS: dict[LocatorStrategy, float] = {
    LocatorStrategy.TEST_ID: 1.00,
    LocatorStrategy.ROLE_AND_NAME: 0.85,
    LocatorStrategy.LABEL: 0.80,
    LocatorStrategy.PLACEHOLDER: 0.70,
    LocatorStrategy.ATTRIBUTE: 0.65,
    LocatorStrategy.CSS: 0.50,
    LocatorStrategy.XPATH: 0.35,
}

VALIDATION_STATUS_MULTIPLIERS: dict[LocatorValidationStatus, float] = {
    LocatorValidationStatus.VALIDATED: 1.00,
    LocatorValidationStatus.NOT_TESTED: 0.45,
    LocatorValidationStatus.STALE: 0.20,
    LocatorValidationStatus.AMBIGUOUS: 0.10,
    LocatorValidationStatus.FAILED: 0.05,
}


class LocatorRanker:
    """
    Ranks locator candidates deterministically using semantic quality,
    validation verdict, context applicability, recency, and historical failure rate.
    """

    @classmethod
    def rank_candidate(
        cls,
        candidate: LocatorCandidate,
        target_state_id: str | None = None,
        target_route: str | None = None,
        candidate_validations: list[LocatorValidation] | None = None,
        state_routes: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> RankedLocatorCandidate:
        now = now or datetime.now(timezone.utc)
        validations = candidate_validations or []
        state_routes = state_routes or {}

        # 1. Strategy semantic quality
        strat_weight = STRATEGY_WEIGHTS.get(candidate.strategy, 0.40)

        # 2. Validation status multiplier
        val_status = candidate.validation_status
        status_mult = VALIDATION_STATUS_MULTIPLIERS.get(val_status, 0.30)

        # 3. Context applicability check
        uncertainty_reasons: list[str] = []
        applicability = ContextApplicability.UNKNOWN
        context_mult = 1.0

        # Find most recent successful validation's state
        last_validated_state_id: str | None = None
        for v in validations:
            if v.status == LocatorValidationStatus.VALIDATED and v.state_id:
                last_validated_state_id = v.state_id
                break

        cand_obs_state_id = candidate.observation_id.split('_')[0] if '_' in candidate.observation_id else None

        if target_state_id:
            if last_validated_state_id:
                if last_validated_state_id == target_state_id:
                    applicability = ContextApplicability.EXACT_STATE
                    context_mult = 1.0
                else:
                    target_r = target_route or state_routes.get(target_state_id)
                    val_r = state_routes.get(last_validated_state_id)
                    if target_r and val_r and target_r == val_r:
                        applicability = ContextApplicability.SAME_ROUTE
                        context_mult = 0.80
                        uncertainty_reasons.append("Validated on a different state within the same route")
                    else:
                        applicability = ContextApplicability.DIFFERENT_ROUTE
                        context_mult = 0.40
                        uncertainty_reasons.append("Validated on a different route from target context")
            elif cand_obs_state_id and cand_obs_state_id == target_state_id:
                applicability = ContextApplicability.EXACT_STATE
                context_mult = 1.0
            else:
                target_r = target_route or state_routes.get(target_state_id)
                obs_r = state_routes.get(cand_obs_state_id) if cand_obs_state_id else None
                if target_r and obs_r and target_r == obs_r:
                    applicability = ContextApplicability.SAME_ROUTE
                    context_mult = 0.80
                    uncertainty_reasons.append("Observed on a different state within the same route")
                else:
                    applicability = ContextApplicability.DIFFERENT_ROUTE
                    context_mult = 0.40
                    uncertainty_reasons.append("Observed on a different route from target context")
        elif target_route:
            relevant_r = state_routes.get(last_validated_state_id) if last_validated_state_id else (state_routes.get(cand_obs_state_id) if cand_obs_state_id else None)
            if relevant_r and relevant_r == target_route:
                applicability = ContextApplicability.SAME_ROUTE
                context_mult = 1.0
            else:
                applicability = ContextApplicability.DIFFERENT_ROUTE
                context_mult = 0.50
                uncertainty_reasons.append("Candidate context differs from target route")
        else:
            applicability = ContextApplicability.UNKNOWN
            context_mult = 1.0

        # 4. Historical failures & ambiguity evidence
        total_attempts = len(validations)
        fail_count = sum(1 for v in validations if v.status == LocatorValidationStatus.FAILED)
        ambig_count = sum(1 for v in validations if v.status == LocatorValidationStatus.AMBIGUOUS)

        history_mult = 1.0
        if total_attempts > 0:
            bad_ratio = (fail_count + ambig_count) / float(total_attempts)
            history_mult = max(0.10, 1.0 - (0.70 * bad_ratio))
            if fail_count > 0:
                uncertainty_reasons.append(f"Recorded {fail_count} failed validation attempt(s)")
            if ambig_count > 0:
                uncertainty_reasons.append(f"Recorded {ambig_count} ambiguous validation attempt(s)")

        # 5. Recency factor
        recency_mult = 1.0
        if candidate.last_validated_at:
            dt = candidate.last_validated_at
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = (now - dt).total_seconds() / 86400.0
            if age_days > 1.0:
                recency_mult = max(0.70, 1.0 - (0.05 * (age_days ** 0.5)))
        elif val_status == LocatorValidationStatus.NOT_TESTED:
            recency_mult = 0.85
            uncertainty_reasons.append("Candidate has not been tested in a live browser context")
        elif val_status == LocatorValidationStatus.FAILED:
            uncertainty_reasons.append("Current candidate status is FAILED")
        elif val_status == LocatorValidationStatus.AMBIGUOUS:
            uncertainty_reasons.append("Current candidate status is AMBIGUOUS")
        elif val_status == LocatorValidationStatus.STALE:
            uncertainty_reasons.append("Current candidate status is STALE")

        # Composite score
        raw_score = strat_weight * status_mult * context_mult * history_mult * recency_mult
        reliability_score = round(max(0.0, min(1.0, raw_score)), 4)

        # Automation execution safety invariant:
        # Requires VALIDATED status, verified context applicability, low failure rate,
        # successful most-recent attempt, and no active ambiguity or staleness.
        latest_val_success = bool(validations and validations[0].status == LocatorValidationStatus.VALIDATED)
        fail_rate = (fail_count + ambig_count) / float(total_attempts) if total_attempts > 0 else 0.0

        is_safe = (
            val_status == LocatorValidationStatus.VALIDATED
            and applicability in (ContextApplicability.EXACT_STATE, ContextApplicability.SAME_ROUTE)
            and latest_val_success
            and fail_rate <= 0.35
            and reliability_score >= 0.50
            and not any("Current candidate status is" in u for u in uncertainty_reasons)
            and not any("different route" in u for u in uncertainty_reasons)
        )

        return RankedLocatorCandidate(
            candidate_id=candidate.id,
            logical_element_id=candidate.logical_element_id,
            observation_id=candidate.observation_id,
            website_id=candidate.website_id,
            strategy=candidate.strategy,
            value=candidate.value,
            playwright_snippet=candidate.playwright_snippet,
            validation_status=val_status,
            confidence_score=candidate.confidence_score,
            reliability_score=reliability_score,
            is_safe_for_automated_execution=is_safe,
            context_applicability=applicability,
            uncertainty_reasons=uncertainty_reasons,
            validation_attempts_count=total_attempts,
            validation_failures_count=fail_count,
            last_validated_at=candidate.last_validated_at,
        )

    @classmethod
    def rank_candidates(
        cls,
        candidates: list[LocatorCandidate],
        target_state_id: str | None = None,
        target_route: str | None = None,
        validations_by_cand: dict[str, list[LocatorValidation]] | None = None,
        state_routes: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> list[RankedLocatorCandidate]:
        val_map = validations_by_cand or {}
        ranked = [
            cls.rank_candidate(
                c,
                target_state_id=target_state_id,
                target_route=target_route,
                candidate_validations=val_map.get(c.id, []),
                state_routes=state_routes,
                now=now,
            )
            for c in candidates
        ]
        # Sort descending by reliability_score, then confidence_score, then strategy priority
        ranked.sort(
            key=lambda rc: (
                1 if rc.is_safe_for_automated_execution else 0,
                rc.reliability_score,
                rc.confidence_score,
                STRATEGY_WEIGHTS.get(rc.strategy, 0.0),
            ),
            reverse=True,
        )
        return ranked


# =========================================================================
# 2. Automation-Agent Query Interface
# =========================================================================

class AutomationQueryInterface:
    """
    Read-only interface for test-development agents to query action transitions,
    target observations, and safely ranked locators without executing or writing test scripts.
    """

    def __init__(self, store: Any):
        self.store = store

    def get_transitions(
        self,
        website_id: str,
        run_id: str | None = None,
        route: str | None = None,
        limit: int = 100,
    ) -> list[AutomationTransitionView]:
        """Retrieves observed action transitions scoped to a website with full validation provenance."""
        if not website_id:
            raise ValueError("website_id is required to enforce website boundary isolation.")

        results: list[AutomationTransitionView] = []
        with self.store.db_manager.connection() as conn:
            # Check table existence (v2 vs v1)
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locator_candidates';")
            has_candidates_table = cur.fetchone() is not None

            # Fetch states for website to build route lookup and enforce website scope
            state_rows = conn.execute(
                "SELECT id, url_route, url_full, title FROM page_states WHERE website_id = ?;",
                (website_id,),
            ).fetchall()
            site_states = {r['id']: r for r in state_rows}
            state_routes = {r['id']: (r['url_route'] or '') for r in state_rows}

            # Query transitions whose source state belongs to this website
            sql = """
                SELECT at.*
                FROM action_transitions at
                JOIN page_states ps ON at.source_state_id = ps.id
                WHERE ps.website_id = ?
            """
            params: list[Any] = [website_id]

            if route:
                sql += " AND ps.url_route = ?"
                params.append(route)

            sql += " ORDER BY at.created_at ASC LIMIT ?;"
            params.append(limit)

            trans_rows = conn.execute(sql, tuple(params)).fetchall()

            for tr in tr_row_to_views(
                trans_rows=trans_rows,
                conn=conn,
                website_id=website_id,
                site_states=site_states,
                state_routes=state_routes,
                has_candidates_table=has_candidates_table,
            ):
                results.append(tr)

        return results

    def get_transition_by_id(
        self,
        website_id: str,
        transition_id: str,
    ) -> AutomationTransitionView | None:
        """Retrieves a single action transition by ID with website isolation."""
        if not website_id or not transition_id:
            return None

        with self.store.db_manager.connection() as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locator_candidates';")
            has_candidates_table = cur.fetchone() is not None

            state_rows = conn.execute(
                "SELECT id, url_route, url_full, title FROM page_states WHERE website_id = ?;",
                (website_id,),
            ).fetchall()
            site_states = {r['id']: r for r in state_rows}
            state_routes = {r['id']: (r['url_route'] or '') for r in state_rows}

            sql = """
                SELECT at.*
                FROM action_transitions at
                JOIN page_states ps ON at.source_state_id = ps.id
                WHERE ps.website_id = ? AND at.id = ?;
            """
            trans_rows = conn.execute(sql, (website_id, transition_id)).fetchall()
            views = tr_row_to_views(
                trans_rows=trans_rows,
                conn=conn,
                website_id=website_id,
                site_states=site_states,
                state_routes=state_routes,
                has_candidates_table=has_candidates_table,
            )
            return views[0] if views else None


def tr_row_to_views(
    trans_rows: list[Any],
    conn: Any,
    website_id: str,
    site_states: dict[str, Any],
    state_routes: dict[str, str],
    has_candidates_table: bool,
) -> list[AutomationTransitionView]:
    """Helper to convert action_transition rows into rich AutomationTransitionViews."""
    views: list[AutomationTransitionView] = []
    for row in trans_rows:
        cols = row.keys() if hasattr(row, 'keys') else []
        src_state = site_states.get(row['source_state_id'])
        if not src_state:
            continue

        tgt_state = site_states.get(row['target_state_id']) if row['target_state_id'] else None

        # Sanitize parameters and preconditions
        raw_params = json.loads(row['action_params_json'] or '{}')
        sanitized_params = sanitize_action_params(raw_params)
        raw_precond = json.loads(row['preconditions_json'] or '{}')
        sanitized_precond = sanitize_dict_data(raw_precond)

        target_elem_id = row['target_element_id']
        logical_elem_id = row['logical_element_id'] if 'logical_element_id' in cols else None

        # Fetch target element observation if exists
        target_elem_desc: ElementDescriptor | None = None
        if target_elem_id:
            el_cur = conn.execute("SELECT * FROM elements WHERE id = ?;", (target_elem_id,))
            el_row = el_cur.fetchone()
            if el_row:
                el_cols = el_row.keys() if hasattr(el_row, 'keys') else []
                target_elem_desc = ElementDescriptor(
                    id=el_row['id'],
                    state_id=el_row['state_id'],
                    tag_name=el_row['tag_name'],
                    role=el_row['role'],
                    ax_name=el_row['ax_name'],
                    text_content=sanitize_text_value(el_row['text_content'] or ''),
                    selector_candidates=json.loads(el_row['selector_candidates_json'] or '[]'),
                    attributes=sanitize_dict_data(json.loads(el_row['attributes_json'] or '{}')),
                    is_interactive=bool(el_row['is_interactive']),
                    bounding_box=json.loads(el_row['bounding_box_json']) if el_row['bounding_box_json'] else None,
                    logical_element_id=el_row['logical_element_id'] if 'logical_element_id' in el_cols else None,
                    is_visible=bool(el_row['is_visible']) if ('is_visible' in el_cols and el_row['is_visible'] is not None) else None,
                    is_enabled=bool(el_row['is_enabled']) if ('is_enabled' in el_cols and el_row['is_enabled'] is not None) else None,
                    observed_at=_parse_db_datetime(el_row['observed_at']) or datetime.now(timezone.utc) if 'observed_at' in el_cols else datetime.now(timezone.utc),
                )
                if not logical_elem_id and target_elem_desc.logical_element_id:
                    logical_elem_id = target_elem_desc.logical_element_id

        # Fetch and rank locators if locator_candidates table exists
        ranked_locators: list[RankedLocatorCandidate] = []
        validation_history_records: list[dict[str, Any]] = []

        if has_candidates_table:
            cand_rows = []
            if target_elem_id:
                cand_rows.extend(
                    conn.execute(
                        "SELECT * FROM locator_candidates WHERE observation_id = ? AND website_id = ?;",
                        (target_elem_id, website_id),
                    ).fetchall()
                )
            if logical_elem_id and not cand_rows:
                cand_rows.extend(
                    conn.execute(
                        "SELECT * FROM locator_candidates WHERE logical_element_id = ? AND website_id = ?;",
                        (logical_elem_id, website_id),
                    ).fetchall()
                )

            candidates: list[LocatorCandidate] = []
            cand_ids: list[str] = []
            for cr in cand_rows:
                candidates.append(
                    LocatorCandidate(
                        id=cr['id'],
                        logical_element_id=cr['logical_element_id'],
                        observation_id=cr['observation_id'],
                        website_id=cr['website_id'],
                        strategy=LocatorStrategy(cr['strategy']),
                        value=cr['value'],
                        playwright_snippet=cr['playwright_snippet'],
                        validation_status=LocatorValidationStatus(cr['validation_status']),
                        confidence_score=float(cr['confidence_score'] or 0.5),
                        last_validated_at=_parse_db_datetime(cr['last_validated_at']),
                        created_at=_parse_db_datetime(cr['created_at']) or datetime.now(timezone.utc),
                    )
                )
                cand_ids.append(cr['id'])

            # Fetch validation histories for these candidates
            validations_by_cand: dict[str, list[LocatorValidation]] = {}
            if cand_ids:
                placeholders = ','.join('?' for _ in cand_ids)
                val_rows = conn.execute(
                    f"SELECT * FROM locator_validations WHERE candidate_id IN ({placeholders}) ORDER BY tested_at DESC;",
                    tuple(cand_ids),
                ).fetchall()
                for vr in val_rows:
                    val_obj = LocatorValidation(
                        id=vr['id'],
                        candidate_id=vr['candidate_id'],
                        state_id=vr['state_id'],
                        run_id=vr['run_id'],
                        status=LocatorValidationStatus(vr['status']),
                        matched_count=vr['matched_count'],
                        resolved_element_id=vr['resolved_element_id'],
                        execution_time_ms=float(vr['execution_time_ms'] or 0.0),
                        evidence=sanitize_dict_data(json.loads(vr['evidence_json'] or '{}')),
                        failure_reason=sanitize_text_value(vr['failure_reason'] or '') if vr['failure_reason'] else None,
                        tested_at=_parse_db_datetime(vr['tested_at']) or datetime.now(timezone.utc),
                    )
                    validations_by_cand.setdefault(vr['candidate_id'], []).append(val_obj)
                    # Add sanitized history record (without internal HMAC tokens)
                    validation_history_records.append({
                        "candidate_id": val_obj.candidate_id,
                        "status": val_obj.status.value,
                        "matched_count": val_obj.matched_count,
                        "tested_at": val_obj.tested_at.isoformat(),
                        "failure_reason": val_obj.failure_reason,
                    })

            ranked_locators = LocatorRanker.rank_candidates(
                candidates=candidates,
                target_state_id=row['source_state_id'],
                target_route=src_state['url_route'],
                validations_by_cand=validations_by_cand,
                state_routes=state_routes,
            )

        # Select recommended locator: strictly the top safe locator
        recommended_locator = next((rl for rl in ranked_locators if rl.is_safe_for_automated_execution), None)

        target_res_status = sanitized_precond.get('target_resolution_status', 'resolved' if target_elem_id else 'unresolved')
        target_res_diag = sanitized_precond.get('target_resolution_diagnostic')
        action_dispatch_status = sanitized_precond.get('action_dispatch_status', 'dispatched_successfully' if row['success_count'] > 0 else 'dispatch_failed')
        post_action_outcome = sanitized_precond.get('post_action_outcome', row['validation_status'])

        # Strict test-generation safety: requires all 4 conditions to be satisfied
        # 1. High-confidence safe recommended locator
        # 2. Target element explicitly resolved
        # 3. Action successfully dispatched to the browser
        # 4. Post-action outcome validated (dispatch alone is insufficient)
        is_safe_for_gen = bool(
            recommended_locator is not None
            and recommended_locator.is_safe_for_automated_execution
            and target_res_status == 'resolved'
            and action_dispatch_status == 'dispatched_successfully'
            and post_action_outcome in ('validated', ValidationStatus.VALIDATED.value, 'outcome_supported')
            and row['validation_status'] == ValidationStatus.VALIDATED.value
        )

        views.append(
            AutomationTransitionView(
                transition_id=row['id'],
                website_id=website_id,
                source_state_id=row['source_state_id'],
                source_url=src_state['url_full'],
                source_route=src_state['url_route'],
                source_title=src_state['title'] or '',
                target_state_id=tgt_state['id'] if tgt_state else None,
                target_url=tgt_state['url_full'] if tgt_state else None,
                target_route=tgt_state['url_route'] if tgt_state else None,
                action_type=row['action_type'],
                action_params=sanitized_params,
                target_element_id=target_elem_id,
                logical_element_id=logical_elem_id,
                target_element=target_elem_desc,
                recommended_locator=recommended_locator,
                all_locators=ranked_locators,
                replay_preconditions=sanitized_precond,
                precondition_status=row['precondition_status'] if 'precondition_status' in cols else 'unverified',
                target_resolution_status=target_res_status,
                target_resolution_diagnostic=target_res_diag,
                action_dispatch_status=action_dispatch_status,
                post_action_outcome=post_action_outcome,
                is_safe_for_test_generation=is_safe_for_gen,
                validation_history=validation_history_records,
            )
        )
    return views


# =========================================================================
# 3. Manual-Testing Query Interface
# =========================================================================

class ManualTestingQueryInterface:
    """
    Read-only query interface for manual testing agents to explore logical elements,
    observed interactions, and known flaky or failed locators without writing SQL.
    """

    def __init__(self, store: Any):
        self.store = store

    def get_catalog(
        self,
        website_id: str,
        route: str | None = None,
    ) -> ManualTestingCatalogView:
        """Catalogues all testable logical elements across a website and optional route."""
        if not website_id:
            raise ValueError("website_id is required to enforce website boundary isolation.")

        with self.store.db_manager.connection() as conn:
            # Check domain
            site_row = conn.execute("SELECT domain FROM websites WHERE id = ?;", (website_id,)).fetchone()
            domain = site_row['domain'] if site_row else 'unknown'

            # Check if logical_elements table exists
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
            if not cur.fetchone():
                return ManualTestingCatalogView(
                    website_id=website_id,
                    domain=domain,
                    route_filter=route,
                    total_logical_elements=0,
                    elements=[],
                )

            sql = "SELECT * FROM logical_elements WHERE website_id = ?"
            params: list[Any] = [website_id]
            if route:
                sql += " AND route = ?"
                params.append(route)
            sql += " ORDER BY route ASC, tag_name ASC;"

            le_rows = conn.execute(sql, tuple(params)).fetchall()

            # State route map for context applicability
            st_rows = conn.execute("SELECT id, url_route FROM page_states WHERE website_id = ?;", (website_id,)).fetchall()
            state_routes = {r['id']: (r['url_route'] or '') for r in st_rows}

            elements: list[ManualLogicalElementView] = []
            for le in le_rows:
                le_id = le['id']
                # Observations for this logical element, strictly joined with page_states for website boundary isolation
                obs_rows = conn.execute(
                    """
                    SELECT e.*
                    FROM elements e
                    JOIN page_states ps ON e.state_id = ps.id
                    WHERE e.logical_element_id = ? AND ps.website_id = ?;
                    """,
                    (le_id, website_id),
                ).fetchall()
                obs_count = len(obs_rows)
                obs_state_ids = list({o['state_id'] for o in obs_rows})

                # Runs where these states were observed
                runs_set: set[str] = set()
                if obs_state_ids:
                    pl = ','.join('?' for _ in obs_state_ids)
                    run_cur = conn.execute(
                        f"SELECT DISTINCT run_id FROM validation_attempts WHERE source_state_id IN ({pl}) AND run_id IS NOT NULL;",
                        tuple(obs_state_ids),
                    )
                    for rr in run_cur.fetchall():
                        runs_set.add(rr['run_id'])

                # Locator candidates for this logical element
                cand_rows = conn.execute(
                    "SELECT * FROM locator_candidates WHERE logical_element_id = ? AND website_id = ?;",
                    (le_id, website_id),
                ).fetchall()
                candidates = [
                    LocatorCandidate(
                        id=cr['id'],
                        logical_element_id=cr['logical_element_id'],
                        observation_id=cr['observation_id'],
                        website_id=cr['website_id'],
                        strategy=LocatorStrategy(cr['strategy']),
                        value=cr['value'],
                        playwright_snippet=cr['playwright_snippet'],
                        validation_status=LocatorValidationStatus(cr['validation_status']),
                        confidence_score=float(cr['confidence_score'] or 0.5),
                        last_validated_at=_parse_db_datetime(cr['last_validated_at']),
                        created_at=_parse_db_datetime(cr['created_at']) or datetime.now(timezone.utc),
                    )
                    for cr in cand_rows
                ]

                # Fetch validation histories for candidate ranking and broken locator analysis
                val_by_cand: dict[str, list[LocatorValidation]] = {}
                known_broken: list[dict[str, Any]] = []
                if cand_rows:
                    cand_ids = [c.id for c in candidates]
                    pl_c = ','.join('?' for _ in cand_ids)
                    val_rows = conn.execute(
                        f"SELECT * FROM locator_validations WHERE candidate_id IN ({pl_c}) ORDER BY tested_at DESC;",
                        tuple(cand_ids),
                    ).fetchall()
                    for vr in val_rows:
                        val_obj = LocatorValidation(
                            id=vr['id'],
                            candidate_id=vr['candidate_id'],
                            state_id=vr['state_id'],
                            run_id=vr['run_id'],
                            status=LocatorValidationStatus(vr['status']),
                            matched_count=vr['matched_count'],
                            resolved_element_id=vr['resolved_element_id'],
                            execution_time_ms=float(vr['execution_time_ms'] or 0.0),
                            evidence=sanitize_dict_data(json.loads(vr['evidence_json'] or '{}')),
                            failure_reason=sanitize_text_value(vr['failure_reason'] or '') if vr['failure_reason'] else None,
                            tested_at=_parse_db_datetime(vr['tested_at']) or datetime.now(timezone.utc),
                        )
                        val_by_cand.setdefault(vr['candidate_id'], []).append(val_obj)
                        if val_obj.status in (LocatorValidationStatus.FAILED, LocatorValidationStatus.AMBIGUOUS):
                            known_broken.append({
                                "candidate_id": val_obj.candidate_id,
                                "status": val_obj.status.value,
                                "matched_count": val_obj.matched_count,
                                "failure_reason": val_obj.failure_reason,
                                "tested_at": val_obj.tested_at.isoformat(),
                            })

                ranked = LocatorRanker.rank_candidates(
                    candidates=candidates,
                    target_route=le['route'],
                    validations_by_cand=val_by_cand,
                    state_routes=state_routes,
                )

                # Interactions on this element, strictly joined with page_states for website boundary isolation
                interactions: list[dict[str, Any]] = []
                tr_cur = conn.execute(
                    """
                    SELECT tr.action_type, tr.validation_status, tr.success_count, tr.failure_count
                    FROM action_transitions tr
                    JOIN page_states ps ON tr.source_state_id = ps.id
                    WHERE tr.logical_element_id = ? AND ps.website_id = ?;
                    """,
                    (le_id, website_id),
                )
                for tr in tr_cur.fetchall():
                    interactions.append({
                        "action_type": tr['action_type'],
                        "status": tr['validation_status'],
                        "successes": tr['success_count'],
                        "failures": tr['failure_count'],
                    })

                uncertainty_notes: list[str] = []
                if not le['ax_name']:
                    uncertainty_notes.append("Element has no accessible name; matching relied on structural context")
                if obs_count == 1:
                    uncertainty_notes.append("Element observed in only 1 page state")
                if known_broken:
                    uncertainty_notes.append(f"{len(known_broken)} locator test attempt(s) encountered failure or ambiguity")

                elements.append(
                    ManualLogicalElementView(
                        logical_element_id=le_id,
                        website_id=website_id,
                        route=le['route'],
                        tag_name=le['tag_name'],
                        role=le['role'],
                        ax_name=le['ax_name'],
                        component_context=le['component_context'],
                        stable_attributes=sanitize_dict_data(json.loads(le['stable_attributes_json'] or '{}')),
                        observations_count=obs_count,
                        observed_state_ids=obs_state_ids,
                        observed_runs=list(runs_set),
                        ranked_locators=ranked,
                        known_broken_locators=known_broken,
                        interactions_summary=interactions,
                        uncertainty_notes=uncertainty_notes,
                    )
                )

            return ManualTestingCatalogView(
                website_id=website_id,
                domain=domain,
                route_filter=route,
                total_logical_elements=len(elements),
                elements=elements,
            )

    def get_logical_element(
        self,
        website_id: str,
        logical_element_id: str,
    ) -> ManualLogicalElementView | None:
        """Retrieves a single logical element view by ID."""
        cat = self.get_catalog(website_id)
        for el in cat.elements:
            if el.logical_element_id == logical_element_id:
                return el
        return None


# =========================================================================
# 4. Analyzer Query Interface
# =========================================================================

class AnalyzerQueryInterface:
    """
    Read-only interface for analyzer agents to audit accessibility naming,
    locator failure rates, identity gaps, and metadata completeness.
    
    Invariant: Clearly distinguishes measured facts from inferred compliance labels.
    Never labels a page or element WCAG-compliant or accessible without measured proof.
    """

    def __init__(self, store: Any):
        self.store = store

    def get_reliability_report(self, website_id: str) -> WebsiteReliabilityReport:
        """Generates a comprehensive reliability and accessibility-gaps report for a website."""
        if not website_id:
            raise ValueError("website_id is required to enforce website boundary isolation.")

        with self.store.db_manager.connection() as conn:
            site_row = conn.execute("SELECT domain FROM websites WHERE id = ?;", (website_id,)).fetchone()
            domain = site_row['domain'] if site_row else 'unknown'

            # 1. Accessibility Gaps: Measured facts only
            # Query interactive elements scoped to website's page states
            ax_sql = """
                SELECT el.id, el.state_id, el.tag_name, el.role, el.ax_name, el.selector_candidates_json, ps.url_route
                FROM elements el
                JOIN page_states ps ON el.state_id = ps.id
                WHERE ps.website_id = ? AND el.is_interactive = 1;
            """
            el_rows = conn.execute(ax_sql, (website_id,)).fetchall()

            accessibility_gaps: list[AccessibilityIssueReport] = []
            for r in el_rows:
                tag = (r['tag_name'] or 'unknown').lower()
                role = r['role']
                ax_name = r['ax_name']
                selectors = json.loads(r['selector_candidates_json'] or '[]')
                hint = selectors[0] if selectors else None

                # Measured fact 1: Missing accessible name on interactive control
                if not ax_name or not ax_name.strip():
                    accessibility_gaps.append(
                        AccessibilityIssueReport(
                            element_id=r['id'],
                            state_id=r['state_id'],
                            route=r['url_route'],
                            tag_name=tag,
                            role=role,
                            ax_name=None,
                            issue_type="missing_accessible_name",
                            measured_fact=f"Interactive <{tag}> element has empty/null accessible name (ax_name)",
                            selector_hint=hint,
                            heuristic_suggestion=f"Provide an explicit aria-label or accessible text for interactive <{tag}> control.",
                        )
                    )

                # Measured fact 2: Non-semantic interactive element (div/span button)
                if tag in ('div', 'span', 'p', 'i') and (not role or role not in ('button', 'link', 'menuitem')):
                    accessibility_gaps.append(
                        AccessibilityIssueReport(
                            element_id=r['id'],
                            state_id=r['state_id'],
                            route=r['url_route'],
                            tag_name=tag,
                            role=role,
                            ax_name=ax_name,
                            issue_type="non_semantic_interactive_element",
                            measured_fact=f"Non-semantic <{tag}> marked as interactive but lacks ARIA widget role",
                            selector_hint=hint,
                            heuristic_suggestion="Use semantic native elements (e.g. <button>, <a>) or assign appropriate role (e.g. role='button') and tabindex.",
                        )
                    )

            # 2. Locator Health Report
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locator_candidates';")
            has_cands = cur.fetchone() is not None

            loc_health = LocatorHealthReport()
            if has_cands:
                c_rows = conn.execute(
                    "SELECT id, strategy, validation_status FROM locator_candidates WHERE website_id = ?;",
                    (website_id,),
                ).fetchall()
                loc_health.total_candidates = len(c_rows)
                for cr in c_rows:
                    st = cr['validation_status']
                    if st == LocatorValidationStatus.VALIDATED.value:
                        loc_health.validated_count += 1
                    elif st == LocatorValidationStatus.NOT_TESTED.value:
                        loc_health.not_tested_count += 1
                    elif st == LocatorValidationStatus.FAILED.value:
                        loc_health.failed_count += 1
                    elif st == LocatorValidationStatus.AMBIGUOUS.value:
                        loc_health.ambiguous_count += 1
                    elif st == LocatorValidationStatus.STALE.value:
                        loc_health.stale_count += 1

                tested_total = loc_health.validated_count + loc_health.failed_count + loc_health.ambiguous_count + loc_health.stale_count
                if tested_total > 0:
                    loc_health.failure_rate = round(loc_health.failed_count / float(tested_total), 4)
                    loc_health.ambiguity_rate = round(loc_health.ambiguous_count / float(tested_total), 4)

                # Identify flaky locators (locators with both validations and failures)
                flaky_sql = """
                    SELECT candidate_id,
                           SUM(CASE WHEN status = 'validated' THEN 1 ELSE 0 END) as v_cnt,
                           SUM(CASE WHEN status IN ('failed', 'ambiguous') THEN 1 ELSE 0 END) as f_cnt
                    FROM locator_validations lv
                    JOIN locator_candidates lc ON lv.candidate_id = lc.id
                    WHERE lc.website_id = ?
                    GROUP BY candidate_id
                    HAVING v_cnt > 0 AND f_cnt > 0;
                """
                for fl in conn.execute(flaky_sql, (website_id,)).fetchall():
                    loc_health.flaky_candidates.append({
                        "candidate_id": fl['candidate_id'],
                        "validated_count": fl['v_cnt'],
                        "failed_count": fl['f_cnt'],
                    })

                # List ambiguous candidates
                for am in conn.execute(
                    "SELECT id, strategy, value FROM locator_candidates WHERE website_id = ? AND validation_status = 'ambiguous';",
                    (website_id,),
                ).fetchall():
                    loc_health.ambiguous_candidates.append({
                        "candidate_id": am['id'],
                        "strategy": am['strategy'],
                        "value": am['value'],
                    })

            # 3. Logical Identity Health Report
            id_health = LogicalIdentityHealthReport()
            cur_el_info = conn.execute("PRAGMA table_info(elements);")
            el_cols = {r[1] for r in cur_el_info.fetchall()}
            has_logical_col = 'logical_element_id' in el_cols
            has_vis_col = 'is_visible' in el_cols
            has_en_col = 'is_enabled' in el_cols

            select_cols = ["el.id", "el.bounding_box_json"]
            if has_logical_col:
                select_cols.append("el.logical_element_id")
            if has_vis_col:
                select_cols.append("el.is_visible")
            if has_en_col:
                select_cols.append("el.is_enabled")

            elem_meta_sql = f"""
                SELECT {', '.join(select_cols)}
                FROM elements el
                JOIN page_states ps ON el.state_id = ps.id
                WHERE ps.website_id = ?;
            """
            all_el_rows = conn.execute(elem_meta_sql, (website_id,)).fetchall()
            id_health.total_observations = len(all_el_rows)

            for er in all_el_rows:
                er_keys = er.keys() if hasattr(er, 'keys') else []
                if has_logical_col and 'logical_element_id' in er_keys and er['logical_element_id']:
                    id_health.linked_observations += 1
                else:
                    id_health.unlinked_observations += 1
                    id_health.unlinked_element_ids.append(er['id'])

                if has_vis_col and 'is_visible' in er_keys and er['is_visible'] is None:
                    id_health.observations_missing_visibility += 1
                if has_en_col and 'is_enabled' in er_keys and er['is_enabled'] is None:
                    id_health.observations_missing_enabled += 1
                if not er['bounding_box_json']:
                    id_health.observations_missing_bounding_box += 1

            cur_le = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
            if cur_le.fetchone():
                le_cnt = conn.execute("SELECT COUNT(*) FROM logical_elements WHERE website_id = ?;", (website_id,)).fetchone()[0]
                id_health.total_logical_elements = le_cnt

            measured_summary = {
                "audit_scope_note": "Facts are measured from recorded DOM snapshots and observations; does not represent full WCAG compliance certification.",
                "interactive_elements_audited": len(el_rows),
                "accessibility_gaps_detected": len(accessibility_gaps),
                "total_locator_candidates": loc_health.total_candidates,
                "tested_locators_count": tested_total if has_cands else 0,
                "flaky_locators_count": len(loc_health.flaky_candidates),
                "unlinked_observations_rate": round(id_health.unlinked_observations / float(id_health.total_observations), 4) if id_health.total_observations else 0.0,
            }

            return WebsiteReliabilityReport(
                website_id=website_id,
                domain=domain,
                generated_at=datetime.now(timezone.utc),
                accessibility_gaps=accessibility_gaps,
                locator_health=loc_health,
                identity_health=id_health,
                measured_facts_summary=measured_summary,
            )
