"""Row 22: the test client runs on httpx2, the runtime stays on httpx.

starlette 1.6.0's TestClient imports httpx2 first and falls back to `httpx` with a
StarletteDeprecationWarning (seen on #41 at `fastapi/testclient.py:1`). The dev group
carries httpx2 so the fallback - and the warning - never happen; when a later starlette
drops the fallback, this pin is the test that says why the suite went red.
"""
import importlib
import warnings

import httpx
import starlette.testclient


def test_testclient_binds_httpx2():
    assert starlette.testclient.httpx.__name__ == "httpx2", starlette.testclient.httpx.__name__


def test_importing_the_testclient_raises_no_deprecation():
    with warnings.catch_warnings():
        # by message: pytest's own CallSpec2 DeprecationWarning fires first under a
        # blanket -W error and would mask this one
        warnings.filterwarnings("error", message="Using `httpx` with `starlette.testclient`")
        importlib.reload(starlette.testclient)


def test_runtime_httpx_is_untouched():
    """connectors.py and the two mock-transport tests use the runtime's httpx types."""
    assert httpx.__name__ == "httpx"
    assert httpx.Request is not starlette.testclient.httpx.Request
