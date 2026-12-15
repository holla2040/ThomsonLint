"""THOMSONLINT_REQUIRE_TOOLS=1 turns a skip for a missing tool (bash, Node, a
browser, Pillow) into a failure, so one run is known to have covered them."""
import os

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if (report.skipped and not hasattr(report, "wasxfail")
            and os.environ.get("THOMSONLINT_REQUIRE_TOOLS") == "1"
            and not item.get_closest_marker("platform_only")):
        reason = report.longrepr[-1] if isinstance(report.longrepr, tuple) else report.longrepr
        report.outcome = "failed"
        report.longrepr = f"THOMSONLINT_REQUIRE_TOOLS=1, but: {reason}"


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "platform_only: may skip on other platforms even when tools are required")
