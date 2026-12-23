from uuid import uuid4

from fastapi.testclient import TestClient

from app.api import create_app

BODY = {"video_url": "https://example.com/a.mp4"}


def test_submit_and_get(settings):
    with TestClient(create_app(settings)) as client:
        created = client.post("/jobs", json=BODY)
        assert created.status_code == 202
        assert created.json()["status"] == "queued"
        fetched = client.get(created.headers["location"])
        assert fetched.json()["id"] == created.json()["id"]
        assert client.get("/readyz").status_code == 200


def test_idempotency_key(settings):
    with TestClient(create_app(settings)) as client:
        headers = {"Idempotency-Key": "abc"}
        first = client.post("/jobs", json=BODY, headers=headers)
        again = client.post("/jobs", json=BODY, headers=headers)
        other = client.post("/jobs", json={"video_url": "https://example.com/b.mp4"}, headers=headers)
        assert (first.status_code, again.status_code, other.status_code) == (202, 200, 409)
        assert first.json()["id"] == again.json()["id"]


def test_rejects_bad_input(settings):
    settings.allow_simulation = False
    with TestClient(create_app(settings)) as client:
        assert client.post("/jobs", json={"video_url": "file:///etc/passwd"}).status_code == 422
        assert client.post("/jobs", json={**BODY, "simulate": "hang"}).status_code == 422
        assert client.get(f"/jobs/{uuid4()}").status_code == 404
