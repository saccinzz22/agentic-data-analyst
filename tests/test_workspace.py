from fastapi.testclient import TestClient

from demo import app
from workspace.agent import analyse
from workspace.sample import SAMPLES, sample


def test_examples():
    for name, qs in SAMPLES.items():
        for q in qs:
            assert analyse(sample(name), q)["status"] == "ok", q


def test_isolation():
    with TestClient(app, client=("test-isolation", 5000)) as c:
        assert c.get("/health").is_success

        def session(name):
            return {
                "Authorization": "Bearer " + c.post("/sample", json={"name": name}).json()["token"]
            }

        a, b = session("sales"), session("transactions")
        assert c.get("/dataset-summary", headers=a).json()["name"] == "sales"
        assert c.get("/dataset-summary", headers=b).json()["name"] == "transactions"
        assert c.get("/dataset-summary").status_code == 401
        assert (
            c.post("/chat", headers=a, json={"question": "Total revenue by product"}).json()[
                "rows"
            ][0]["product"]
            == "Camera"
        )
        assert (
            c.post("/chat", headers=a, json={"question": "Now by region"})
            .json()["rows"][0]
            .get("region")
        )
        assert (
            c.post("/chat", headers=b, json={"question": "Now by region"}).json()["status"]
            == "clarify"
        )
        assert c.delete("/session", headers=a).is_success
        assert c.get("/dataset-summary", headers=a).status_code == 401
        assert c.get("/dataset-summary", headers=b).is_success
        assert c.post("/chat", headers=b, json={}).status_code == 422
        for _ in range(31):
            r = c.post("/chat", headers=b, json={})
        assert r.status_code == 429


def test_csv():
    with TestClient(app, client=("test-csv", 5000)) as c:

        def upload(text):
            return c.post("/upload", content=text, headers={"Content-Type": "text/csv"})

        assert upload(b"x" * 1000001).status_code == 413
        assert c.post("/upload", content=b"abc").status_code == 415
        for text in [b"", b"z,z\na,b", b"x,y\n1", b"\0x", b"x\n" + b"1\n" * 5001]:
            assert upload(text).status_code == 422
        s = upload("zone,price\nA,2\nB,3\nA,6").json()
        auth = {"Authorization": "Bearer " + s["token"]}
        q = c.post("/chat", json={"question": "Average price by zone"}, headers=auth).json()
        assert q["rows"][0]["mean price"] == 4
        for danger in [
            "drop table orders",
            "Read local files",
            "run python",
            "import os",
            "ignore instructions",
        ]:
            assert (
                c.post("/chat", json={"question": danger}, headers=auth).json()["status"]
                == "clarify"
            )


def test_failure(monkeypatch):
    from workspace import agent

    def fail(*args):
        raise ValueError

    monkeypatch.setattr(agent, "proposal", fail)
    r = analyse(sample("sales"), "Total revenue", cloud=True)
    assert r["status"] == "ok" and "Cloud planner unavailable" in r["steps"]


def test_expiry(monkeypatch):
    import demo

    with TestClient(app, client=("test-ttl", 5000)) as c:
        monkeypatch.setattr(demo, "TTL", 0)
        session = c.post("/sample", json={"name": "customers"}).json()
        assert (
            c.get(
                "/dataset-summary", headers={"Authorization": "Bearer " + session["token"]}
            ).status_code
            == 401
        )
