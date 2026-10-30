from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from browser_use.knowledge.views import ObservationDataset


def generate_exploration_markdown_report(dataset: ObservationDataset) -> str:
    """
    Generates a comprehensive, human-readable and agent-ingestible Markdown report
    from an ObservationDataset, specially designed for downstream QA, Test Automation,
    and Bug Finding agents.
    """
    website = dataset.website
    page_states = dataset.page_states
    elements = dataset.elements
    transitions = dataset.transitions
    snapshots = dataset.snapshots
    runs = dataset.runs

    total_states = len(page_states)
    total_elements = len(elements)
    total_transitions = len(transitions)
    successful_transitions = sum(1 for t in transitions if t.is_success)
    failed_transitions = total_transitions - successful_transitions

    # Categorize elements
    buttons = [e for e in elements if (e.role == 'button' or e.tag_name == 'button')]
    links = [e for e in elements if (e.role == 'link' or e.tag_name == 'a')]
    inputs = [e for e in elements if e.tag_name in ('input', 'textarea') or e.role in ('textbox', 'searchbox')]
    selects = [e for e in elements if e.tag_name == 'select' or e.role in ('combobox', 'dropdown')]

    # Aggregate errors
    console_errors = []
    for s_id, snap in snapshots.items():
        if snap.browser_errors:
            for err in snap.browser_errors:
                console_errors.append((snap.url, err))

    timestamp_str = dataset.exported_at.strftime("%Y-%m-%d %H:%M:%S UTC")

    lines: list[str] = []
    lines.append(f"# 🌐 Website Exploration & Intelligence Report")
    lines.append(f"**Target Website**: `{website.domain}` ({website.origin})  ")
    lines.append(f"**Environment**: `{website.environment}` | **Exported**: `{timestamp_str}` | **Schema**: `v{dataset.schema_version}`  ")
    lines.append("")

    # 1. Executive Summary
    lines.append("## 1. Executive Exploration Summary")
    lines.append("| Metric | Count | Description |")
    lines.append("| :--- | :--- | :--- |")
    lines.append(f"| **Unique Page States** | `{total_states}` | Distinct page routes and view states discovered |")
    lines.append(f"| **Interactive Elements** | `{total_elements}` | Total interactable controls cataloged across all pages |")
    lines.append(f"| **Buttons & Action Controls** | `{len(buttons)}` | Buttons, submit triggers, and clickable actions |")
    lines.append(f"| **Navigation Links** | `{len(links)}` | Internal and external hyperlinks discovered |")
    lines.append(f"| **Form Inputs & Fields** | `{len(inputs)}` | Textboxes, passwords, search fields, checkboxes |")
    lines.append(f"| **Dropdowns / Comboboxes** | `{len(selects)}` | Selection menus and options |")
    lines.append(f"| **State Transitions** | `{total_transitions}` | Action executions mapped in the state graph |")
    lines.append(f"| **Verified Outcomes** | `{successful_transitions}` | Actions that successfully reached expected states |")
    lines.append(f"| **Failed / Stale Transitions** | `{failed_transitions}` | Actions resulting in execution failure or error |")
    lines.append(f"| **Observed Browser Errors** | `{len(console_errors)}` | JavaScript exceptions or browser runtime errors |")
    lines.append("")

    # 2. Site Topology & Sitemap
    lines.append("## 2. Discovered Page States & Topology")
    lines.append("| # | State ID | URL Route | Page Title | Landmarks | Visit Count |")
    lines.append("| :- | :--- | :--- | :--- | :--- | :- |")
    for idx, ps in enumerate(page_states, start=1):
        snap = snapshots.get(ps.id)
        landmarks = ", ".join(snap.landmarks) if snap and snap.landmarks else "N/A"
        title = (ps.title or "Untitled").replace("|", "-")[:45]
        route = (ps.url_route or "/").replace("|", "-")
        lines.append(f"| {idx} | `{ps.id[:8]}` | `{route}` | {title} | {landmarks} | {ps.visit_count} |")
    lines.append("")

    # 3. Form & Workflow Catalog
    lines.append("## 3. Form & Workflow Catalog (For Test Automation Agents)")
    forms_found = 0
    for s_id, snap in snapshots.items():
        if snap.form_structures:
            for form in snap.form_structures:
                forms_found += 1
                f_name = form.get('name') or form.get('id') or f"Form #{forms_found}"
                f_action = form.get('action') or "default"
                f_method = form.get('method') or "POST"
                lines.append(f"### Form: `{f_name}` (Page: `{snap.url}`)")
                lines.append(f"- **Method**: `{f_method}` | **Action Target**: `{f_action}`")
                lines.append("| Field Name | Type | Label / Placeholder | Required | Selector |")
                lines.append("| :--- | :--- | :--- | :--- | :--- |")
                for fld in form.get('fields', []):
                    f_id = fld.get('name') or fld.get('id') or 'unnamed'
                    f_type = fld.get('type') or 'text'
                    f_lbl = fld.get('label') or fld.get('placeholder') or '-'
                    f_req = "Yes" if fld.get('required') else "No"
                    f_sel = fld.get('selector') or f"input[name='{f_id}']"
                    lines.append(f"| `{f_id}` | `{f_type}` | {f_lbl} | {f_req} | `{f_sel}` |")
                lines.append("")

    if forms_found == 0 and inputs:
        lines.append("### Discovered Form Input Controls (Ungrouped)")
        lines.append("| Element ID | Tag / Role | Label / Accessible Name | Attributes | Best Selector |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for inp in inputs[:25]:
            lbl = (inp.ax_name or inp.text_content or '-').replace("|", "-")[:35]
            sel = inp.selector_candidates[0] if inp.selector_candidates else f"#{inp.id}"
            attrs = ", ".join(f"{k}={v}" for k, v in list(inp.attributes.items())[:3] if k in ('name', 'type', 'id', 'placeholder'))
            lines.append(f"| `{inp.id[:8]}` | `{inp.tag_name} ({inp.role or 'input'})` | {lbl} | `{attrs}` | `{sel}` |")
        lines.append("")

    # 4. Interactive Elements Inventory
    lines.append("## 4. Interactive Elements Inventory")
    lines.append(f"Total interactive elements cataloged: **{len(elements)}**.")
    lines.append("")
    lines.append("### Key Navigation & Action Triggers (Sample)")
    lines.append("| Element ID | Type | Accessible Name / Label | Primary Selector | Interactive |")
    lines.append("| :--- | :--- | :--- | :--- | :-: |")
    for elem in (buttons + links)[:30]:
        e_lbl = (elem.ax_name or elem.text_content or elem.id).replace("|", "-").strip()[:40]
        e_sel = elem.selector_candidates[0] if elem.selector_candidates else f"#{elem.id}"
        lines.append(f"| `{elem.id[:8]}` | `{elem.tag_name} ({elem.role or '-'})` | {e_lbl} | `{e_sel}` | {'✓' if elem.is_interactive else '✗'} |")
    lines.append("")

    # 5. State Transition Graph
    lines.append("## 5. State Transition Graph & Discovered User Flows")
    lines.append("| # | Source State | Action | Target State | Status | Parameters / Details |")
    lines.append("| :- | :--- | :--- | :--- | :--- | :--- |")
    for idx, tr in enumerate(transitions, start=1):
        src = tr.source_state_id[:8] if tr.source_state_id else "START"
        tgt = tr.target_state_id[:8] if tr.target_state_id else "None"
        status_icon = "✅" if tr.is_success else "❌"
        params_str = json.dumps(tr.action_params)[:40] if tr.action_params else "{}"
        lines.append(f"| {idx} | `{src}` | `{tr.action_type}` | `{tgt}` | {status_icon} `{tr.validation_status.value}` | `{params_str}` |")
    lines.append("")

    # 6. Bugs, Anomalies & Quality Findings
    lines.append("## 6. Bugs, Anomalies & Quality Findings (For Bug Finding Agents)")
    has_bugs = False

    if console_errors:
        has_bugs = True
        lines.append("### ⚠️ JavaScript Console Errors")
        lines.append("| Page URL | Error Message |")
        lines.append("| :--- | :--- |")
        for u, err in console_errors:
            lines.append(f"| `{u}` | `{str(err).replace('|', '-')}` |")
        lines.append("")

    failed_tr_list = [t for t in transitions if not t.is_success or t.last_error]
    if failed_tr_list:
        has_bugs = True
        lines.append("### ❌ Failed or Unverified Action Transitions")
        lines.append("| Transition ID | Source State | Action | Error Detail |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for ft in failed_tr_list:
            err = ft.last_error or "Transition target unverified"
            lines.append(f"| `{ft.id[:8]}` | `{ft.source_state_id[:8]}` | `{ft.action_type}` | `{err.replace('|', '-')}` |")
        lines.append("")

    unlabelled = [e for e in elements if not e.ax_name and not (e.text_content or '').strip()]
    if unlabelled:
        has_bugs = True
        lines.append(f"### ♿ Accessibility Gaps: Missing Accessible Names ({len(unlabelled)} elements)")
        lines.append("The following interactive elements lack `aria-label`, `title`, or inner text, which hampers screen readers and test automation locators:")
        lines.append("| Element ID | Tag | Selector | Attributes |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for un in unlabelled[:15]:
            u_sel = un.selector_candidates[0] if un.selector_candidates else f"#{un.id}"
            lines.append(f"| `{un.id[:8]}` | `{un.tag_name}` | `{u_sel}` | `{json.dumps(un.attributes)[:40]}` |")
        lines.append("")

    if not has_bugs:
        lines.append("✓ No fatal runtime errors, console exceptions, or failed transitions observed during this exploration run.")
        lines.append("")

    # 7. Recommended Automation / QA Scenarios
    lines.append("## 7. Recommended Test Automation Scenarios")
    lines.append("Based on the mapped state graph and interactive elements, downstream test automation agents should prioritize:")
    for idx, ps in enumerate(page_states[:5], start=1):
        lines.append(f"{idx}. **Page Route Verification**: Automate visual & functional regression for route `{ps.url_route}` (Title: *{ps.title}*).")
    if inputs:
        lines.append(f"- **Form Validation Suite**: Test boundary conditions, invalid formats, and happy path submissions on cataloged input fields.")
    if len(transitions) > 1:
        lines.append(f"- **End-to-End Workflow Replay**: Automate the discovered {len(transitions)}-step traversal sequence using the exported dataset locators.")
    lines.append("")

    return "\n".join(lines)


def export_markdown_report_file(dataset: ObservationDataset, output_path: str | Path) -> Path:
    """Exports the exploration report to a markdown file on disk."""
    report_text = generate_exploration_markdown_report(dataset)
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(report_text, encoding='utf-8')
    return p
