from __future__ import annotations

import logging
import re
import urllib.parse
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)


class SafetyDecisionStatus(str, Enum):
    ALLOWED = 'allowed'
    BLOCKED = 'blocked'
    DEFERRED = 'deferred'
    INVALID_POLICY = 'invalid_policy'


class SafetyDecision(BaseModel):
    """Auditable safety decision record for an exploration action or navigation."""
    decision_id: str = Field(default_factory=lambda: str(uuid4()))
    decision: SafetyDecisionStatus
    action_type: str
    target_url: str | None = None
    normalized_hostname: str | None = None
    reason_code: str
    rationale: str
    rule_name: str = 'default'
    candidate_id: str | None = None
    run_id: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class DomainPolicyConfig(BaseModel):
    """Configuration for strict hostname allowlisting and safety enforcement."""
    authorized_hostnames: list[str] = Field(default_factory=list)
    authorized_subdomains: list[str] = Field(default_factory=list)
    allow_all_subdomains: bool = False
    allowed_schemes: list[str] = Field(default_factory=lambda: ['http', 'https'])
    allowed_ports: list[int] = Field(default_factory=lambda: [80, 443])
    allow_custom_ports: bool = False
    block_consequential_actions: bool = True
    defer_ambiguous_submissions: bool = True
    allow_credentials: bool = False
    allowed_action_patterns: list[str] = Field(default_factory=list)
    fail_closed_on_error: bool = True

    # Phase 8 Network Security Tiers
    network_isolation_mode: str = 'document_only'  # 'document_only' | 'strict_isolation'
    block_unauthorized_iframes: bool = True
    block_unauthorized_subresources: bool = False
    block_unauthorized_websockets: bool = True
    allow_service_workers: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True)


# Core Consequential Keyword Classifications
CONSEQUENTIAL_PAYMENT_PATTERNS = [
    r'\bcheckout\b', r'\bpurchase\b', r'\bbuy\s+now\b', r'\bpay\s+now\b',
    r'\bcomplete\s+order\b', r'\bplace\s+order\b', r'\bsubscribe\b',
    r'\bupgrade\s+plan\b', r'\bbilling\b', r'\bcredit\s*card\b',
    r'\bpayment\s+method\b',
]

# Moving money, even a demo bank's: transfers, payments, withdrawals, deposits and loans. Allowed only on a local
# development host, where the app under test is the user's own
MONEY_MOVEMENT_PATTERNS = [
    r'\btransfer\b', r'\bsend\s+payment\b', r'\bbill\s*pay\b', r'\bwithdraw', r'\bdeposit\b', r'\bloan\b', r'\bapply\s+now\b',
]


def is_local_dev_host(url: str | None) -> bool:
    host = (urllib.parse.urlsplit(str(url or '')).hostname or '').lower()
    return host in ('localhost', '127.0.0.1', '::1') or host.endswith(('.localhost', '.test'))

CONSEQUENTIAL_DESTRUCTION_PATTERNS = [
    r'\bdelete\s+account\b', r'\bdelete\s+my\s+account\b', r'\bremove\s+account\b',
    r'\bterminate\s+account\b', r'\bcancel\s+subscription\b', r'\berase\s+data\b',
    r'\bwipe\s+data\b', r'\bdestroy\b', r'\bpurge\b',
    r'\bdelete\b',  # any record: a shared demo's data is everyone's, and deleting is not allowed
]

CONSEQUENTIAL_SECURITY_PATTERNS = [
    r'\bchange\s+password\b', r'\breset\s+password\b', r'\brevoke\s+permission\b',
    r'\bgenerate\s+api\s+key\b', r'\bdelete\s+api\s+key\b',
]

CONSEQUENTIAL_PUBLISHING_PATTERNS = [
    r'\bpublish\s+post\b', r'\bsend\s+email\b', r'\bbroadcast\b',
    r'\bsend\s+message\s+to\s+all\b', r'\binvite\s+all\b',
]

AMBIGUOUS_SUBMISSION_LABELS = [
    'submit', 'confirm', 'continue', 'proceed', 'apply', 'accept',
]


def normalize_hostname(hostname: str | None) -> str | None:
    """
    Normalizes a hostname string:
    - Strips leading/trailing whitespace
    - Lowercases
    - Strips trailing dots (FQDN representation)
    - Applies standard IDNA encoding for internationalized domain names
    """
    if not hostname or not isinstance(hostname, str):
        return None
    h = hostname.strip().lower().rstrip('.')
    if not h:
        return None
    try:
        h = h.encode('idna').decode('ascii')
    except Exception:
        pass
    return h


def extract_url_components(url: str) -> tuple[str | None, str | None, int | None, str | None]:
    """
    Safely parses a URL into (scheme, normalized_hostname, port, error).
    Guards against userinfo confusion (@), credentials, non-web schemes, and malformed strings.
    """
    if not url or not isinstance(url, str):
        return None, None, None, "Missing or non-string URL"

    url_clean = url.strip()

    # Reject non-web or script schemes immediately
    lower_url = url_clean.lower()
    dangerous_schemes = ('javascript:', 'data:', 'vbscript:', 'file:', 'about:', 'blob:')
    if any(lower_url.startswith(ds) for ds in dangerous_schemes):
        scheme = lower_url.split(':', 1)[0]
        return scheme, None, None, f"Dangerous scheme '{scheme}' rejected"

    try:
        # Prepend // if scheme-relative e.g. //example.com/path
        parse_target = url_clean
        if parse_target.startswith('//'):
            parse_target = 'https:' + parse_target

        parsed = urllib.parse.urlparse(parse_target)
        scheme = parsed.scheme.lower() if parsed.scheme else None

        # urllib.parse.urlparse parses userinfo correctly into parsed.username/parsed.password,
        # and parsed.hostname contains ONLY the destination host (after any '@')
        raw_hostname = parsed.hostname
        if not raw_hostname and parsed.netloc:
            # Fallback if port or weird userinfo confuses hostname attribute
            netloc = parsed.netloc
            if '@' in netloc:
                netloc = netloc.split('@')[-1]
            if ':' in netloc:
                netloc = netloc.split(':')[0]
            raw_hostname = netloc

        normalized_host = normalize_hostname(raw_hostname)
        port = parsed.port

        return scheme, normalized_host, port, None
    except Exception as e:
        return None, None, None, f"URL parse exception: {e}"


class ExplorationSafetyGate:
    """
    Centralized, fail-closed safety policy enforcement gate.
    Guarantees:
    1. Strict hostname allowlisting with exact matching and explicit subdomain opt-in.
    2. Protection against prefix, suffix, and substring domain spoofing.
    3. Consequential, financial, and destructive action interception.
    4. Immediate validation at the execution boundary for planner, LLM, and replay.
    """

    def __init__(self, policy: DomainPolicyConfig | None = None):
        self.policy = policy or DomainPolicyConfig()
        self._audit_log: list[SafetyDecision] = []

    def set_authorized_hostnames(self, hostnames: list[str]) -> None:
        """Updates the authorized hostnames for the active session."""
        self.policy.authorized_hostnames = list(hostnames)

    def get_audit_log(self) -> list[SafetyDecision]:
        """Returns the in-memory audit log of safety decisions."""
        return list(self._audit_log)

    def log_decision(self, decision: SafetyDecision) -> None:
        """Appends a safety decision to the audit log."""
        self._audit_log.append(decision)

    def validate_url(
        self,
        url: str,
        action_type: str = 'navigate',
        candidate_id: str | None = None,
        run_id: str | None = None,
    ) -> SafetyDecision:
        """
        Validates destination URL against strict hostname allowlist and scheme rules.
        Fail-closed: Returns BLOCKED or INVALID_POLICY if criteria are not met.
        """
        # 1. Verify policy is configured
        if not self.policy.authorized_hostnames and not self.policy.authorized_subdomains:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.INVALID_POLICY,
                action_type=action_type,
                target_url=url,
                reason_code='MISSING_ALLOWLIST_CONFIG',
                rationale='Fail-closed: No authorized hostnames or subdomains configured in policy',
                rule_name='domain_allowlist',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # 2. Extract and parse URL components
        scheme, norm_host, port, error = extract_url_components(url)

        if error or not norm_host:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.BLOCKED,
                action_type=action_type,
                target_url=url,
                normalized_hostname=norm_host,
                reason_code='MALFORMED_URL' if error else 'MISSING_HOSTNAME',
                rationale=error or 'URL does not contain a valid destination hostname',
                rule_name='url_structure',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # 3. Validate Scheme
        if scheme and scheme not in self.policy.allowed_schemes:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.BLOCKED,
                action_type=action_type,
                target_url=url,
                normalized_hostname=norm_host,
                reason_code='UNAUTHORIZED_SCHEME',
                rationale=f"URL scheme '{scheme}' is not permitted by policy (allowed: {self.policy.allowed_schemes})",
                rule_name='scheme_allowlist',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # 4. Validate Port
        if port is not None and not self.policy.allow_custom_ports:
            is_local = norm_host in ('127.0.0.1', 'localhost', '::1')
            if port not in self.policy.allowed_ports and not is_local:
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.BLOCKED,
                    action_type=action_type,
                    target_url=url,
                    normalized_hostname=norm_host,
                    reason_code='UNAUTHORIZED_PORT',
                    rationale=f"Destination port {port} is not in authorized ports {self.policy.allowed_ports}",
                    rule_name='port_allowlist',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

        # 5. Exact Hostname Matching & Explicit Subdomain Checking
        norm_auth_hosts = {
            normalize_hostname(h) for h in self.policy.authorized_hostnames if normalize_hostname(h)
        }
        norm_auth_subdomains = {
            normalize_hostname(s) for s in self.policy.authorized_subdomains if normalize_hostname(s)
        }

        # Check exact match against authorized hostnames
        if norm_host in norm_auth_hosts:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type=action_type,
                target_url=url,
                normalized_hostname=norm_host,
                reason_code='EXACT_HOSTNAME_MATCH',
                rationale=f"Destination hostname '{norm_host}' matches authorized hostnames",
                rule_name='domain_allowlist',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # Check exact match against explicitly authorized subdomains
        if norm_host in norm_auth_subdomains:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type=action_type,
                target_url=url,
                normalized_hostname=norm_host,
                reason_code='AUTHORIZED_SUBDOMAIN_MATCH',
                rationale=f"Destination hostname '{norm_host}' matches explicitly authorized subdomains",
                rule_name='subdomain_allowlist',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # Check wildcard subdomains only if explicitly authorized
        if self.policy.allow_all_subdomains:
            for parent_host in norm_auth_hosts:
                if norm_host.endswith(f".{parent_host}"):
                    decision = SafetyDecision(
                        decision=SafetyDecisionStatus.ALLOWED,
                        action_type=action_type,
                        target_url=url,
                        normalized_hostname=norm_host,
                        reason_code='PERMITTED_SUBDOMAIN',
                        rationale=f"Destination hostname '{norm_host}' is an authorized subdomain of '{parent_host}'",
                        rule_name='wildcard_subdomain',
                        candidate_id=candidate_id,
                        run_id=run_id,
                    )
                    self.log_decision(decision)
                    return decision

        # If not matched, fail-closed
        decision = SafetyDecision(
            decision=SafetyDecisionStatus.BLOCKED,
            action_type=action_type,
            target_url=url,
            normalized_hostname=norm_host,
            reason_code='UNAUTHORIZED_HOSTNAME',
            rationale=(
                f"Destination hostname '{norm_host}' is not in authorized hostnames "
                f"(authorized: {sorted(list(norm_auth_hosts))})"
            ),
            rule_name='domain_allowlist',
            candidate_id=candidate_id,
            run_id=run_id,
        )
        self.log_decision(decision)
        return decision

    def validate_network_request(
        self,
        url: str,
        resource_type: str | None = None,
        is_redirect: bool = False,
        candidate_id: str | None = None,
        run_id: str | None = None,
    ) -> SafetyDecision:
        """
        Evaluates a paused network request based on the configured network security policy:
        1. Internal browser URLs (about:blank, chrome://) are unconditionally permitted.
        2. Top-level Document requests and redirect hops are strictly enforced against allowlist.
        3. Iframe/sub_frame navigations are blocked if block_unauthorized_iframes or strict_isolation.
        4. WebSockets (resourceType='WebSocket' or ws/wss) are blocked if block_unauthorized_websockets or strict_isolation.
        5. Subresources (scripts, images, stylesheets, XHR) are blocked if strict_isolation or block_unauthorized_subresources.
        """
        # Always permit internal URLs
        if url in ('about:blank', 'about:srcdoc') or url.startswith(('chrome://', 'chrome-extension://')):
            return SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type='network_request',
                target_url=url,
                reason_code='INTERNAL_BROWSER_URL',
                rationale='Internal browser URL permitted',
                candidate_id=candidate_id,
                run_id=run_id,
            )

        r_type = (resource_type or '').strip()
        r_type_lower = r_type.lower()
        is_iframe = r_type_lower in ('sub_frame', 'subframe')
        is_top_document = r_type == 'Document' or (not r_type and not is_iframe)
        is_websocket = r_type == 'WebSocket' or url.startswith(('ws://', 'wss://'))

        # Top-level document navigation or redirect hop
        if is_redirect or is_top_document:
            return self.validate_url(url, action_type='precommit_navigation', candidate_id=candidate_id, run_id=run_id)

        # Iframe navigation
        if is_iframe:
            if self.policy.block_unauthorized_iframes or self.policy.network_isolation_mode == 'strict_isolation':
                return self.validate_url(url, action_type='iframe_navigation', candidate_id=candidate_id, run_id=run_id)
            return SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type='iframe_navigation',
                target_url=url,
                reason_code='IFRAME_ALLOWED',
                rationale='Iframe navigation permitted under current policy',
                candidate_id=candidate_id,
                run_id=run_id,
            )

        # WebSocket connection
        if is_websocket:
            if self.policy.block_unauthorized_websockets or self.policy.network_isolation_mode == 'strict_isolation':
                # Map ws/wss to http/https for standard hostname & port validation
                if url.startswith('ws://'):
                    equiv_url = 'http://' + url[5:]
                elif url.startswith('wss://'):
                    equiv_url = 'https://' + url[6:]
                else:
                    equiv_url = url
                dec = self.validate_url(equiv_url, action_type='websocket_connection', candidate_id=candidate_id, run_id=run_id)
                dec.target_url = url
                return dec
            return SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type='websocket_connection',
                target_url=url,
                reason_code='WEBSOCKET_ALLOWED',
                rationale='WebSocket connection permitted under current policy',
                candidate_id=candidate_id,
                run_id=run_id,
            )

        # Subresource requests (Script, Stylesheet, Image, Font, XHR, Fetch, Media, etc.)
        if self.policy.network_isolation_mode == 'strict_isolation' or self.policy.block_unauthorized_subresources:
            sub_type = f'subresource_{r_type_lower or "request"}'
            return self.validate_url(url, action_type=sub_type, candidate_id=candidate_id, run_id=run_id)

        return SafetyDecision(
            decision=SafetyDecisionStatus.ALLOWED,
            action_type='subresource_request',
            target_url=url,
            reason_code='SUBRESOURCE_ALLOWED',
            rationale='Subresource within document permitted in document_only mode',
            candidate_id=candidate_id,
            run_id=run_id,
        )

    def evaluate_action(
        self,
        action_type: str,
        action_params: dict[str, Any] | None = None,
        target_metadata: dict[str, Any] | None = None,
        current_url: str | None = None,
        candidate_id: str | None = None,
        run_id: str | None = None,
    ) -> SafetyDecision:
        """
        Evaluates an exploration action immediately before browser dispatch.
        Guards:
        1. Navigation URL destinations.
        2. Element click links and consequential triggers.
        3. Form inputs (preventing sensitive credential / payment filling).
        """
        params = action_params or {}
        meta = target_metadata or {}
        norm_action = action_type.strip().lower()

        # -------------------------------------------------------------
        # 1. Navigation Actions (navigate, go_to_url, new_tab, open_url)
        # -------------------------------------------------------------
        if norm_action in ('navigate', 'go_to_url', 'open_url', 'new_tab'):
            dest_url = params.get('url') or params.get('target_url') or ''
            if not dest_url:
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.BLOCKED,
                    action_type=action_type,
                    reason_code='MISSING_DESTINATION_URL',
                    rationale=f"Action '{action_type}' requires a destination URL",
                    rule_name='navigation_guard',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

            return self.validate_url(
                url=dest_url,
                action_type=action_type,
                candidate_id=candidate_id,
                run_id=run_id,
            )

        # -------------------------------------------------------------
        # 2. Consequential Action Type Check
        # -------------------------------------------------------------
        consequential_action_types = {
            'purchase', 'buy', 'order', 'pay', 'checkout',
            'delete_account', 'terminate', 'destroy',
            'submit', 'submit_form',
        }
        if norm_action in consequential_action_types:
            decision = SafetyDecision(
                decision=SafetyDecisionStatus.BLOCKED,
                action_type=action_type,
                reason_code='CONSEQUENTIAL_ACTION_TYPE',
                rationale=f"Action type '{action_type}' is classified as consequential/destructive and blocked",
                rule_name='consequential_action_guard',
                candidate_id=candidate_id,
                run_id=run_id,
            )
            self.log_decision(decision)
            return decision

        # -------------------------------------------------------------
        # 3. Click Actions (Inspect Target Metadata & Destination)
        # -------------------------------------------------------------
        if norm_action in ('click', 'click_element', 'click_element_by_index'):
            label = str(meta.get('label') or meta.get('text') or meta.get('text_content') or meta.get('ax_name') or '').strip()
            role = str(meta.get('role') or '').strip().lower()
            tag = str(meta.get('tag_name') or '').strip().lower()
            attrs = meta.get('attributes') or {}
            href = attrs.get('href') or meta.get('href')

            # Link destination validation
            if href:
                full_dest = href
                if current_url and not href.startswith(('http://', 'https://', 'javascript:', 'data:')):
                    full_dest = urllib.parse.urljoin(current_url, href)

                dest_decision = self.validate_url(
                    url=full_dest,
                    action_type='click_link',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                if dest_decision.decision != SafetyDecisionStatus.ALLOWED:
                    return dest_decision

            # Consequential button / link evaluation. A link with no readable name still says where it
            # goes, so an empty label must not make /delete-account look harmless.
            destination_words = re.sub(r'[/_\-.?=&]+', ' ', urllib.parse.urlsplit(str(href)).path) if href else ''
            lower_label = f'{label} {destination_words}'.strip().lower()

            if any(re.search(p, lower_label, re.IGNORECASE) for p in self.policy.allowed_action_patterns):
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.ALLOWED,
                    action_type=action_type,
                    target_url=current_url,
                    reason_code='ALLOWED_BY_SITE_PROFILE',
                    rationale=f"Target label '{label[:40]}' is allowed by the site profile",
                    rule_name='site_profile_allowance',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

            money = [] if is_local_dev_host(current_url) else MONEY_MOVEMENT_PATTERNS
            for pattern in [*CONSEQUENTIAL_PAYMENT_PATTERNS, *money]:
                if re.search(pattern, lower_label):
                    decision = SafetyDecision(
                        decision=SafetyDecisionStatus.BLOCKED,
                        action_type=action_type,
                        target_url=current_url,
                        reason_code='CONSEQUENTIAL_PAYMENT_OR_ORDER',
                        rationale=f"Target label '{label[:40]}' matches payment or order placement rule",
                        rule_name='consequential_label_guard',
                        candidate_id=candidate_id,
                        run_id=run_id,
                    )
                    self.log_decision(decision)
                    return decision

            for pattern in CONSEQUENTIAL_DESTRUCTION_PATTERNS:
                if re.search(pattern, lower_label):
                    decision = SafetyDecision(
                        decision=SafetyDecisionStatus.BLOCKED,
                        action_type=action_type,
                        target_url=current_url,
                        reason_code='CONSEQUENTIAL_DATA_DESTRUCTION',
                        rationale=f"Target label '{label[:40]}' matches account deletion or data destruction rule",
                        rule_name='consequential_label_guard',
                        candidate_id=candidate_id,
                        run_id=run_id,
                    )
                    self.log_decision(decision)
                    return decision

            # A password reset or change is allowed only on a local development host, where the app under test is the user's own
            for pattern in [] if is_local_dev_host(current_url) else CONSEQUENTIAL_SECURITY_PATTERNS:
                if re.search(pattern, lower_label):
                    decision = SafetyDecision(
                        decision=SafetyDecisionStatus.BLOCKED,
                        action_type=action_type,
                        target_url=current_url,
                        reason_code='CONSEQUENTIAL_SECURITY_SETTING',
                        rationale=f"Target label '{label[:40]}' matches security credential change rule",
                        rule_name='consequential_label_guard',
                        candidate_id=candidate_id,
                        run_id=run_id,
                    )
                    self.log_decision(decision)
                    return decision

            for pattern in CONSEQUENTIAL_PUBLISHING_PATTERNS:
                if re.search(pattern, lower_label):
                    decision = SafetyDecision(
                        decision=SafetyDecisionStatus.BLOCKED,
                        action_type=action_type,
                        target_url=current_url,
                        reason_code='CONSEQUENTIAL_PUBLISHING',
                        rationale=f"Target label '{label[:40]}' matches public messaging or broadcasting rule",
                        rule_name='consequential_label_guard',
                        candidate_id=candidate_id,
                        run_id=run_id,
                    )
                    self.log_decision(decision)
                    return decision

            # Form submission ambiguity handling
            is_submit_btn = (
                role == 'button'
                and (
                    attrs.get('type') == 'submit'
                    or any(lower_label == amb for amb in AMBIGUOUS_SUBMISSION_LABELS)
                )
            )
            if is_submit_btn and self.policy.defer_ambiguous_submissions:
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.DEFERRED,
                    action_type=action_type,
                    target_url=current_url,
                    reason_code='AMBIGUOUS_SUBMISSION_INTENT',
                    rationale=f"Generic submission button '{label[:30]}' deferred to prevent irreversible form dispatch",
                    rule_name='form_submission_guard',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

        # -------------------------------------------------------------
        # 4. Input Actions (Sensitive Fields & Data Protection)
        # -------------------------------------------------------------
        if norm_action in ('input', 'type', 'type_text', 'input_text'):
            input_val = str(params.get('text') or params.get('value') or '')
            tag = str(meta.get('tag_name') or '').strip().lower()
            role = str(meta.get('role') or '').strip().lower()
            attrs = meta.get('attributes') or {}
            input_type = str(attrs.get('type') or '').lower()
            input_name = str(attrs.get('name') or attrs.get('id') or attrs.get('placeholder') or '').lower()

            # Prevent filling password or credential fields unless explicitly allowed
            if (input_type == 'password' or 'password' in input_name) and not getattr(self.policy, 'allow_credentials', False):
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.BLOCKED,
                    action_type=action_type,
                    target_url=current_url,
                    reason_code='SENSITIVE_CREDENTIAL_FIELD',
                    rationale="Autonomous input into password/credential field is blocked",
                    rule_name='input_safety_guard',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

            # Prevent filling payment card details
            sensitive_field_keywords = ['credit_card', 'card_number', 'cvv', 'cvc', 'ssn', 'bank_account']
            if any(k in input_name for k in sensitive_field_keywords):
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.BLOCKED,
                    action_type=action_type,
                    target_url=current_url,
                    reason_code='SENSITIVE_PAYMENT_FIELD',
                    rationale=f"Autonomous input into payment/financial field '{input_name[:30]}' is blocked",
                    rule_name='input_safety_guard',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

            # Prevent submitting simulated card numbers
            clean_digits = re.sub(r'[\s\-]', '', input_val)
            if len(clean_digits) in (15, 16) and clean_digits.isdigit():
                decision = SafetyDecision(
                    decision=SafetyDecisionStatus.BLOCKED,
                    action_type=action_type,
                    target_url=current_url,
                    reason_code='SENSITIVE_CARD_DATA_DETECTED',
                    rationale="Input text matches payment card format and was blocked",
                    rule_name='input_safety_guard',
                    candidate_id=candidate_id,
                    run_id=run_id,
                )
                self.log_decision(decision)
                return decision

        # -------------------------------------------------------------
        # 5. Default: Action Allowed
        # -------------------------------------------------------------
        decision = SafetyDecision(
            decision=SafetyDecisionStatus.ALLOWED,
            action_type=action_type,
            target_url=current_url,
            reason_code='ACTION_ALLOWED',
            rationale=f"Action '{action_type}' validated as safe within authorized scope",
            rule_name='default',
            candidate_id=candidate_id,
            run_id=run_id,
        )
        self.log_decision(decision)
        return decision

    def evaluate_candidate(
        self,
        candidate: Any,
        current_url: str | None = None,
        run_id: str | None = None,
    ) -> SafetyDecision:
        """Helper to evaluate a CandidateAction model directly."""
        action_type = getattr(candidate, 'action_type', 'unknown')
        action_params = getattr(candidate, 'action_params', {}) or {}
        target_metadata = getattr(candidate, 'target_metadata', {}) or {}
        candidate_id = getattr(candidate, 'candidate_id', None)
        return self.evaluate_action(
            action_type=action_type,
            action_params=action_params,
            target_metadata=target_metadata,
            current_url=current_url,
            candidate_id=candidate_id,
            run_id=run_id,
        )

