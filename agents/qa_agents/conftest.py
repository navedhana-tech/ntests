import pytest

from qa_agents.tests.web_drivers import NOT_YET


def pytest_collection_modifyitems(items):
    """A browser test the Playwright driver can't pass yet is an xfail, strict: once it passes, take it off NOT_YET."""
    for item in items:
        reason = NOT_YET.get(item.nodeid.rsplit('/', 1)[-1])
        if reason:
            item.add_marker(pytest.mark.xfail(reason=reason, strict=True))
