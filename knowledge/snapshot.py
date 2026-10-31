from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from browser_use.knowledge.views import SnapshotData

logger = logging.getLogger(__name__)

# Keys and patterns considered sensitive that must NEVER be persisted in snapshots
SENSITIVE_KEY_PATTERNS = {
    'password', 'passwd', 'secret', 'token', 'authorization', 'cookie',
    'session', 'api_key', 'apikey', 'cvv', 'cvc', 'credit_card', 'card_number', 'ssn',
    'bearer', 'auth_token', 'access_token', 'refresh_token', 'private_key',
    'passphrase', 'creditcard', 'cc_number', 'security_code', 'pin', 'payment_method'
}

CREDIT_CARD_REGEX = re.compile(r'\b(?:\d{4}[- ]?){3}\d{4}\b')
BEARER_REGEX = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*')
API_KEY_REGEX = re.compile(r'\b(?:sk-[a-zA-Z0-9_-]{20,}|ghp_[a-zA-Z0-9]{20,})\b')
JWT_REGEX = re.compile(r'\beyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}\.[a-zA-Z0-9_-]{10,}\b')


def is_target_sensitive(target_metadata: dict[str, Any] | None) -> bool:
    """Evaluates whether target element metadata represents a sensitive input or credential field."""
    if not target_metadata or not isinstance(target_metadata, dict):
        return False

    attrs = target_metadata.get('attributes') if isinstance(target_metadata.get('attributes'), dict) else target_metadata
    if not isinstance(attrs, dict):
        attrs = {}

    # Check input type
    input_type = str(attrs.get('type', '')).lower()
    if input_type == 'password':
        return True

    # Check autocomplete attribute
    autocomplete = str(attrs.get('autocomplete', '')).lower()
    if any(p in autocomplete for p in ('password', 'current-password', 'new-password', 'cc-number', 'cc-cvv', 'credit-card')):
        return True

    # Check name, id, placeholder, and accessibility labels
    fields_to_check = [
        str(target_metadata.get('tag_name', '')),
        str(attrs.get('name', '')),
        str(attrs.get('id', '')),
        str(attrs.get('placeholder', '')),
        str(attrs.get('aria-label', '')),
        str(target_metadata.get('ax_name', '')),
    ]
    combined = ' '.join(fields_to_check).lower()
    return any(pat in combined for pat in (
        'password', 'passwd', 'secret', 'pin', 'cvv', 'cvc',
        'credit_card', 'card_number', 'creditcard', 'cc_number',
        'auth_token', 'access_token', 'api_key', 'apikey', 'ssn'
    ))


def sanitize_text_value(text: str, is_sensitive_context: bool = False) -> str:
    """Scrub sensitive credentials, tokens, credit cards, and summary statements from strings."""
    if not text or not isinstance(text, str):
        return text
    if is_sensitive_context:
        return '[REDACTED]'

    cleaned = text
    cleaned = CREDIT_CARD_REGEX.sub('[REDACTED]', cleaned)
    cleaned = BEARER_REGEX.sub('Bearer [REDACTED]', cleaned)
    cleaned = API_KEY_REGEX.sub('[REDACTED]', cleaned)
    cleaned = JWT_REGEX.sub('[REDACTED]', cleaned)

    # Scrub credential declarations in summaries, logs, and error strings
    cleaned = re.sub(
        r'(?i)((?:\*\*|__)?\b(password|secret|passwd)\b(?:\*\*|__)?\s*(?:[:=]|is)?\s*)(["\'])[^\'"]+\3',
        r'\1[REDACTED]',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)((?:\*\*|__)?\b(password|secret|passwd|token|api_?key)\b(?:\*\*|__)?\s*[:=]\s*)(["\']?)[^\s"\',;\n]+\3',
        r'\1[REDACTED]',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)((?:\*\*|__)?\b(password|secret|passwd)\b(?:\*\*|__)?\s+is\s+)(["\']?)[^\s"\',;\n]+\3',
        r'\1[REDACTED]',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)\b(credentials?\s+["\']?[^"\'\s]+["\']?\s+and\s+["\'])[^"\']+(["\'])',
        r'\1[REDACTED]\2',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)(\b(?:with\s+)?(password|secret|passwd)\s+)(["\']?)(?!(?:field|input|box|prompt|reset|change|hash|digest|policy|strength|visibility)\b)[^\s"\'.,;]{4,}\3',
        r'\1[REDACTED]',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)\bwith\s+[^\s"\'.,;]+\s+credentials\b',
        'with [REDACTED] credentials',
        cleaned,
    )
    cleaned = re.sub(
        r'(?i)(\bas\s+["\']?[^"\'\s]+["\']?\s+with\s+)(["\']?)[^\s"\'.,;]+\2',
        r'\1[REDACTED]',
        cleaned,
    )

    # Scrub known test passwords that appeared in historical task prompts
    for known_secret in ('secret_sauce', 'TestPassword123!', 'admin123'):
        if known_secret in cleaned:
            cleaned = cleaned.replace(known_secret, '[REDACTED]')

    return cleaned


def sanitize_action_params(
    action_params: dict[str, Any],
    target_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Context-aware sanitization of action parameters before persistence.
    - If target_metadata indicates a sensitive field (e.g. type="password"),
      redacts input text/value parameters to '[REDACTED]'.
    - Redacts sensitive keys (password, token, etc.).
    - Redacts credentials, tokens, credit cards embedded in string values.
    - Preserves legitimate, non-sensitive inputs (search text, usernames, quantities).
    - Never logs or exposes raw secrets.
    """
    if not isinstance(action_params, dict):
        return action_params

    is_sensitive = is_target_sensitive(target_metadata)
    sanitized: dict[str, Any] = {}

    for k, v in action_params.items():
        k_lower = str(k).lower()
        if any(pat in k_lower for pat in SENSITIVE_KEY_PATTERNS):
            sanitized[k] = '[REDACTED]'
        elif is_sensitive and k_lower in ('text', 'value', 'content', 'input', 'string_value'):
            sanitized[k] = '[REDACTED]'
        elif isinstance(v, str):
            sanitized[k] = sanitize_text_value(v, is_sensitive_context=is_sensitive)
        elif isinstance(v, dict):
            sanitized[k] = sanitize_action_params(v, target_metadata=target_metadata)
        elif isinstance(v, list):
            sanitized[k] = [
                sanitize_action_params(item, target_metadata=target_metadata)
                if isinstance(item, dict)
                else (sanitize_text_value(item, is_sensitive_context=is_sensitive) if isinstance(item, str) else item)
                for item in v
            ]
        else:
            sanitized[k] = v

    return sanitized


def sanitize_dict_data(data: dict[str, Any], target_metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Recursively strip or mask sensitive keys and values from dictionaries."""
    sanitized: dict[str, Any] = {}
    is_sensitive_input = is_target_sensitive(data) or is_target_sensitive(target_metadata)
    STRUCTURAL_KEYS = {'tag_name', 'role', 'type', 'name', 'id', 'class', 'autocomplete', 'action_type', 'selector'}

    for k, v in data.items():
        k_lower = str(k).lower()
        if any(pat in k_lower for pat in SENSITIVE_KEY_PATTERNS) and k_lower not in STRUCTURAL_KEYS:
            sanitized[k] = '[REDACTED]'
        elif is_sensitive_input and k_lower in ('value', 'text', 'text_content', 'placeholder', 'aria-valuetext'):
            sanitized[k] = '[REDACTED]'
        elif isinstance(v, str):
            is_val_key = k_lower in ('value', 'text', 'text_content', 'placeholder', 'input', 'string_value')
            sanitized[k] = sanitize_text_value(v, is_sensitive_context=(is_sensitive_input and is_val_key))
        elif isinstance(v, dict):
            sanitized[k] = sanitize_dict_data(v, target_metadata=target_metadata or data)
        elif isinstance(v, list):
            sanitized[k] = [
                sanitize_dict_data(item, target_metadata=target_metadata or data) if isinstance(item, dict)
                else (sanitize_text_value(item, is_sensitive_context=False) if isinstance(item, str) else item)
                for item in v
            ]
        else:
            sanitized[k] = v
    return sanitized


def _scrub_response(text: str, scrub: Any) -> str:
    """JSON gets its sensitive keys masked, which plain text matching would miss."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return scrub(text)
    if isinstance(parsed, dict):
        parsed = sanitize_dict_data(parsed)
    return scrub(json.dumps(parsed))


def compute_structural_fingerprint(
    url: str,
    title: str,
    interactive_elements: list[dict[str, Any]],
    landmarks: list[str] | None = None,
) -> str:
    """
    Generate a stable structural fingerprint of the page state.
    Uses normalized route path, title, landmarks, UI interaction context (dialogs, expanded menus),
    and relative tag/role structure, excluding volatile values like timestamps and transient IDs.
    """
    from browser_use.exploration.state_identity import CanonicalStateIdentityBuilder
    canonical = CanonicalStateIdentityBuilder.build(
        url=url,
        title=title,
        interactive_elements=interactive_elements,
        landmarks=landmarks,
    )
    return canonical.canonical_id


class SnapshotStorage:
    """Manages versioned, sanitized JSON snapshots saved on disk."""

    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def get_snapshot_path(self, website_id: str, state_id: str) -> Path:
        """Determines the file path for a snapshot."""
        site_dir = self.base_dir / website_id
        site_dir.mkdir(parents=True, exist_ok=True)
        return site_dir / f"{state_id}.json"

    def merge_evidence(
        self,
        snapshot_path: str | Path,
        forms: list[dict[str, Any]],
        errors: list[str],
        screenshot_path: str | None = None,
        page_text: str = '',
        page_title: str = '',
        api_calls: list[dict[str, Any]] | None = None,
        load_ms: int | None = None,
        secrets: list[str] | None = None,
    ) -> None:
        """Adds what a visit observed. content_hash keeps describing the original observation."""
        path = Path(snapshot_path)
        data = json.loads(path.read_text(encoding='utf-8'))

        def scrub(value: str) -> str:
            # Pages can echo what was typed, which pattern matching can't recognise as a secret
            clean = sanitize_text_value(value)
            for secret in secrets or []:
                clean = clean.replace(secret, '[REDACTED]')
            return clean

        if page_text:
            data['page_text'] = scrub(page_text)
        if page_title:
            data['title'] = scrub(page_title)
        if load_ms is not None:
            data['load_ms'] = load_ms
        log = data.setdefault('network_log', [])
        seen = {(c.get('method'), c.get('url'), c.get('status')) for c in log}
        for call in api_calls or []:
            clean_call = {**call, 'url': scrub(str(call.get('url', ''))), 'response': _scrub_response(str(call.get('response', '')), scrub)}
            key = (clean_call.get('method'), clean_call['url'], clean_call.get('status'))
            if key not in seen and len(log) < 100:
                seen.add(key)
                log.append(clean_call)
        if forms:
            data['form_structures'] = [sanitize_dict_data(f) for f in forms]
        known = set(data.get('browser_errors') or [])
        for err in errors:
            clean = sanitize_text_value(err)
            if clean not in known:
                known.add(clean)
                data.setdefault('browser_errors', []).append(clean)
        if screenshot_path:
            data['screenshot_path'] = screenshot_path
        path.write_text(json.dumps(data, indent=2), encoding='utf-8')

    def save_snapshot(
        self,
        website_id: str,
        state_id: str,
        url: str,
        title: str,
        interactive_elements: list[dict[str, Any]],
        landmarks: list[str] | None = None,
        form_structures: list[dict[str, Any]] | None = None,
        page_info: dict[str, Any] | None = None,
        browser_errors: list[str] | None = None,
        pending_network_requests: list[dict[str, Any]] | None = None,
        recent_events: str | None = None,
        screenshot_path: str | None = None,
        tabs: list[dict[str, Any]] | None = None,
        active_tab_id: str | None = None,
        is_challenge_state: bool = False,
    ) -> tuple[SnapshotData, Path]:
        """Sanitizes, hashes, and persists a page state snapshot."""
        sanitized_elements = [sanitize_dict_data(e) for e in interactive_elements]
        sanitized_forms = [sanitize_dict_data(f) for f in (form_structures or [])]
        sanitized_page_info = sanitize_dict_data(page_info) if page_info else None
        sanitized_errors = [sanitize_text_value(err) for err in (browser_errors or [])]
        sanitized_network = [sanitize_dict_data(req) for req in (pending_network_requests or [])]
        sanitized_events = sanitize_text_value(recent_events) if recent_events else None
        landmarks_clean = landmarks or []

        structural_fp = compute_structural_fingerprint(
            url=url,
            title=title,
            interactive_elements=sanitized_elements,
            landmarks=landmarks_clean,
        )

        snapshot = SnapshotData(
            schema_version='2.0',
            state_id=state_id,
            website_id=website_id,
            url=url,
            title=title,
            structural_fingerprint=structural_fp,
            landmarks=landmarks_clean,
            interactive_elements=sanitized_elements,
            form_structures=sanitized_forms,
            page_info=sanitized_page_info,
            browser_errors=sanitized_errors,
            pending_network_requests=sanitized_network,
            recent_events=sanitized_events,
            screenshot_path=screenshot_path,
            tabs=tabs or [],
            active_tab_id=active_tab_id,
            is_challenge_state=is_challenge_state,
        )

        # Compute deterministic content hash of the snapshot body
        snapshot_json = snapshot.model_dump_json(exclude={'content_hash'})
        content_hash = hashlib.sha256(snapshot_json.encode('utf-8')).hexdigest()
        snapshot.content_hash = content_hash

        file_path = self.get_snapshot_path(website_id, state_id)
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write(snapshot.model_dump_json(indent=2))

        logger.debug(f"Saved snapshot for state {state_id} at {file_path}")
        return snapshot, file_path

    def load_snapshot(self, file_path: str | Path) -> SnapshotData | None:
        """Loads and parses a snapshot file."""
        p = Path(file_path)
        if not p.exists():
            return None
        with open(p, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return SnapshotData(**data)
