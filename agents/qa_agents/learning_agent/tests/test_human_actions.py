"""
What a person does without thinking, done by the driver: files to upload made by the type a field accepts, a downloaded file
checked as a person opening it would, and the actions the web driver declares.
"""

from __future__ import annotations

import zipfile

from qa_agents.learning_agent.flow_verdict import download_problem
from qa_agents.learning_agent.form_checks import form_checks
from qa_agents.learning_agent.sample_files import WRONG_FILE, forbidden_for, sample_for


def test_a_sample_file_is_of_a_type_the_field_accepts_and_the_wrong_one_of_a_type_it_does_not(tmp_path):
    assert sample_for('.png,.jpg,image/png', tmp_path).read_bytes().startswith(b'\x89PNG')
    assert sample_for('image/*', tmp_path).suffix in ('.png', '.jpg', '.jpeg', '.gif')
    assert sample_for('application/pdf', tmp_path).read_bytes().startswith(b'%PDF')
    assert sample_for('.csv', tmp_path).suffix == '.csv'
    assert sample_for('', tmp_path).suffix == '.png', 'a field that takes anything gets the first sample'
    assert zipfile.is_zipfile(sample_for('.zip', tmp_path))
    assert forbidden_for('.png,.jpg', tmp_path).suffix == '.exe'
    assert forbidden_for('', tmp_path) is None and forbidden_for('.exe,.png', tmp_path) is None, 'nothing is wrong to send'


def test_a_downloaded_file_is_checked_as_a_person_opening_it_would(tmp_path):
    good = tmp_path / 'report.csv'
    good.write_text('month,visits\nOctober,120\n')
    empty = tmp_path / 'empty.csv'
    empty.write_bytes(b'')
    fake_pdf = tmp_path / 'invoice.pdf'
    fake_pdf.write_text('<html>Error</html>')
    bad_json = tmp_path / 'data.json'
    bad_json.write_text('{nope')
    assert download_problem(good) == ''
    assert download_problem(empty) == 'it is empty'
    assert download_problem(fake_pdf) == 'it is not a .pdf file'
    assert download_problem(bad_json) == 'it is not valid JSON'
    assert download_problem(tmp_path / 'gone.csv') == 'it was not saved'


def test_a_file_field_that_names_its_types_is_checked_with_a_file_of_another_type():
    photo = {'tag_name': 'input', 'ax_name': 'Photo', 'attributes': {'type': 'file', 'accept': '.png,.jpg', 'name': 'photo'}}
    send = {'tag_name': 'button', 'ax_name': 'Upload', 'attributes': {'type': 'submit'}}
    checks = form_checks(send, [photo], lambda field: [], can_sign_in=False)
    wrong = [c for c in checks if WRONG_FILE in c.goal]
    assert len(wrong) == 1 and wrong[0].intent == 'negative' and wrong[0].steps[0]['value'] == WRONG_FILE
    anything = {**photo, 'attributes': {'type': 'file', 'name': 'photo'}}
    assert not [c for c in form_checks(send, [anything], lambda field: [], can_sign_in=False) if WRONG_FILE in c.goal]


def test_the_web_driver_declares_what_a_person_does():
    from qa_agents.drivers.web import WebDriver

    capabilities = WebDriver(None, None).capabilities()
    assert {'hover', 'right_click', 'long_press', 'drag', 'scroll_to_end', 'switch', 'upload_file'} <= set(capabilities.actions)
    assert {'tabs', 'downloads', 'uploads', 'iframes', 'shadow_dom', 'infinite_scroll', 'read_back'} <= set(capabilities.signals)
