# python-fastapi/tests/test_howdy.py
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)

def test_root():
    r = client.get("/")
    assert r.status_code == 200
    assert "Howdy, World!" in r.text


def test_docs_use_forwarded_prefix():
    r = client.get("/docs", headers={"X-Forwarded-Prefix": "/python-fastapi/"})
    assert r.status_code == 200
    assert "/python-fastapi/openapi.json" in r.text


def test_docs_without_prefix():
    r = client.get("/docs")
    assert r.status_code == 200
    assert "'/openapi.json'" in r.text or '"/openapi.json"' in r.text


def test_unsafe_prefix_is_ignored():
    r = client.get("/docs", headers={"X-Forwarded-Prefix": "/x'</script><script>alert(1)"})
    assert r.status_code == 200
    assert "alert(1)" not in r.text

