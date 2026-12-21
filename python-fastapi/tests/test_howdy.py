# python-fastapi/tests/test_howdy.py
import pytest
from fastapi.testclient import TestClient

from app.main import app, create_app, validate_root_path

PREFIX = "/python-fastapi"


def client_for(root_path=""):
    # TestClient's root_path stands in for uvicorn --root-path. Each server
    # process has one root path, so each case gets its own app.
    return TestClient(create_app(), root_path=root_path)


def schema_servers(client, headers=None):
    r = client.get("/openapi.json", headers=headers)
    assert r.status_code == 200
    return r.json().get("servers")


def test_root():
    r = TestClient(app).get("/")
    assert r.status_code == 200
    assert "Howdy, World!" in r.text


def test_no_prefix_by_default():
    client = client_for()
    r = client.get("/docs")
    assert r.status_code == 200
    assert "'/openapi.json'" in r.text or '"/openapi.json"' in r.text
    assert schema_servers(client) is None


def test_configured_prefix_in_docs_and_schema():
    client = client_for(PREFIX)
    r = client.get("/docs")
    assert r.status_code == 200
    assert f"{PREFIX}/openapi.json" in r.text
    assert schema_servers(client) == [{"url": PREFIX}]


@pytest.mark.parametrize("root_path", ["", PREFIX])
def test_forwarded_prefix_header_is_ignored(root_path):
    # A valid-looking but wrong prefix from a caller must not change anything.
    client = client_for(root_path)
    headers = {"X-Forwarded-Prefix": "/elsewhere"}
    assert "/elsewhere" not in client.get("/docs", headers=headers).text
    expected = [{"url": PREFIX}] if root_path else None
    assert schema_servers(client, headers) == expected
    assert schema_servers(client) == expected


@pytest.mark.parametrize("order", [("", PREFIX), (PREFIX, "")])
def test_repeated_schema_requests_are_stable(order):
    for root_path in order:
        client = client_for(root_path)
        expected = [{"url": root_path}] if root_path else None
        for _ in range(3):
            assert schema_servers(client) == expected


@pytest.mark.parametrize("good", ["", PREFIX, "/a/b.c", "/a~b_c-d"])
def test_plain_root_path_is_accepted(good):
    assert validate_root_path(good) == good


@pytest.mark.parametrize(
    "bad",
    ["/a/../b", "/..", "/a/./b", "/.", "/python-fastapi/", "python-fastapi",
     "/x'</script>", "/a b", "//x"],
)
def test_unsafe_root_path_is_rejected(bad):
    with pytest.raises(ValueError):
        validate_root_path(bad)


def test_app_has_no_custom_middleware():
    # The prefix is server config now: no middleware constructor to keep compatible.
    assert create_app().user_middleware == []
