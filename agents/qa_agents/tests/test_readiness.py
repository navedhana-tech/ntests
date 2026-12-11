"""The readiness check's own reading of bench rounds and known issues."""

import json

import run_readiness as readiness


def test_a_kind_passes_only_on_its_last_three_rounds_at_the_bar_without_false_alarms():
    score = readiness.scored('visual')
    good = [{'label': f'r{i}', 'scores': {'visual': {'found': 2, 'planted': 2, 'false_alarms': 0}}} for i in range(3)]
    assert readiness.rounds('Visual', good, score, 2, 'w')[1]
    assert not readiness.rounds('Visual', good[:2], score, 2, 'w')[1]  # too few rounds
    false = {'label': 'r3', 'scores': {'visual': {'found': 2, 'planted': 2, 'false_alarms': 1}}}
    assert not readiness.rounds('Visual', [*good, false], score, 2, 'w')[1]
    # an old bad round no longer counts once three good ones follow it
    assert readiness.rounds('Visual', [false, *good], score, 2, 'w')[1]
    # a round that scored another kind only is not this kind's round
    assert not readiness.rounds('Visual', [*good[:2], {'scores': {'speed': {}}}], score, 2, 'w')[1]
    # a label run twice is one round, held to its worse run
    again = {'label': 'r2', 'scores': {'visual': {'found': 1, 'planted': 2, 'false_alarms': 0}}}
    assert not readiness.rounds('Visual', [*good, again], score, 2, 'w')[1]
    assert readiness.rounds('Visual', [*good, good[2]], score, 2, 'w')[1]


def test_functional_rounds_are_told_apart_by_site_and_first_visit():
    rows = [{'site': 'chain', 'first_visit': True, 'bugs': list('abcdefg'), 'found': 6, 'false_alarms': 0}] * 3
    assert readiness.rounds('x', rows, readiness.functional('chain', True), 6, 'w')[1]
    assert '0 of 3 rounds' in readiness.rounds('x', rows, readiness.functional('chain', False), 7, 'w')[2]


def test_an_open_high_issue_fails_and_a_fixed_one_does_not(tmp_path, monkeypatch):
    docs = tmp_path / 'docs'
    docs.mkdir()
    table = '| Issue | Severity | Status | Notes |\n|---|---|---|---|\n| a | high | fixed | |\n| b | low | open | |\n'
    (docs / 'KNOWN-ISSUES.md').write_text(table, encoding='utf-8')
    monkeypatch.setattr(readiness, 'REPO', tmp_path)
    assert readiness.known_issues()[1]
    (docs / 'KNOWN-ISSUES.md').write_text(table + '| c | critical | open | |\n', encoding='utf-8')
    assert not readiness.known_issues()[1]


def test_practice_sites_need_every_finding_reviewed_and_under_two_percent_false(tmp_path, monkeypatch):
    out = tmp_path / 'run'
    out.mkdir()
    summary = {f's{i}': {'steps': {k: {} for k in range(8)}, 'confirmed': [{'title': f't{i}{j}'} for j in range(20)]} for i in range(5)}
    (tmp_path / 'real_sites_results.jsonl').write_text(json.dumps({'out': str(out), 'forms': True, 'summary': summary}) + '\n', encoding='utf-8')
    monkeypatch.setattr(readiness, 'WORKSPACE', tmp_path)
    assert 'not reviewed' in readiness.practice_sites()[2]
    review = {s: {f['title']: 'real' for f in v['confirmed']} for s, v in summary.items()}
    review['s0']['t00'] = 'false alarm'  # 1 of 100
    (out / 'review.json').write_text(json.dumps(review), encoding='utf-8')
    assert readiness.practice_sites()[1]
    review['s0']['t01'] = 'false alarm'  # 2 of 100: not under 2%
    (out / 'review.json').write_text(json.dumps(review), encoding='utf-8')
    assert not readiness.practice_sites()[1]
    del review['s1']
    (out / 'review.json').write_text(json.dumps(review), encoding='utf-8')
    assert 'without a verdict' in readiness.practice_sites()[2]
