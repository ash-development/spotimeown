from fastapi.testclient import TestClient

from spotimeown.db import DB
from spotimeown.pipeline import Pipeline
from spotimeown.web.app import create_app


def _client(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr("spotimeown.web.app.subprocess.Popen", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr("spotimeown.web.app.Runner.run", lambda self, batch_id=None: None)
    db = DB(cfg.db_path)
    app = create_app(cfg, db, Pipeline(cfg, db, spotify=object(), sources=[]))
    return TestClient(app), db, calls


def _job_with_file(db, path):
    b = db.create_batch([("a" * 22, "u")], [])
    job = db.jobs(b)[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    db.update_job(job["id"], status="verified", path=str(path))
    return job["id"]


def test_reveal_opens_file_in_library(cfg, monkeypatch):
    client, db, calls = _client(cfg, monkeypatch)
    song = cfg.library / "Artist" / "Album" / "song.mp3"
    job_id = _job_with_file(db, song)
    assert client.post(f"/api/jobs/{job_id}/reveal").status_code == 200
    assert len(calls) == 1 and str(song.resolve()) in " ".join(calls[0])


def test_reveal_refuses_files_outside_library(cfg, monkeypatch, tmp_path):
    client, db, calls = _client(cfg, monkeypatch)
    job_id = _job_with_file(db, tmp_path / "elsewhere" / "secret.mp3")
    assert client.post(f"/api/jobs/{job_id}/reveal").status_code == 403
    assert calls == []


REMOTE = {"X-Forwarded-For": "100.64.0.7"}  # what Tailscale/Apache add in front of a staff request


def test_no_password_means_this_computer_only(cfg, monkeypatch):
    client, db, _ = _client(cfg, monkeypatch)
    assert client.get("/api/batches").status_code == 200
    assert client.get("/api/batches", headers=REMOTE).status_code == 403


def test_password_login(cfg, monkeypatch):
    cfg.web_password = "wmsc903"
    monkeypatch.setattr("spotimeown.web.app.time.sleep", lambda s: None)
    client, db, _ = _client(cfg, monkeypatch)
    assert client.get("/api/batches").status_code == 401
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.post("/login", data={"password": "nope"}).status_code == 401
    r = client.post("/login", data={"password": "wmsc903"}, follow_redirects=False)
    assert r.status_code == 303 and "spotimeown_session" in r.cookies
    assert client.get("/api/batches", headers=REMOTE).status_code == 200


def test_staff_download_but_no_open_folder(cfg, monkeypatch):
    cfg.web_password = "pw"
    client, db, calls = _client(cfg, monkeypatch)
    client.post("/login", data={"password": "pw"})
    song = cfg.library / "The Killers" / "Hot Fuss" / "1-02 Mr. Brightside.mp3"
    job_id = _job_with_file(db, song)
    from tests.conftest import make_meta
    db.update_job(job_id, meta=make_meta().to_dict())

    r = client.get(f"/api/jobs/{job_id}/download", headers=REMOTE)
    from urllib.parse import unquote
    assert r.status_code == 200 and "The Killers - Mr. Brightside.mp3" in unquote(r.headers["content-disposition"])
    assert client.post(f"/api/jobs/{job_id}/reveal", headers=REMOTE).status_code == 403
    assert calls == []
    assert client.get("/api/status", headers=REMOTE).json()["local"] is False


def test_batch_zip(cfg, monkeypatch):
    import io
    import zipfile

    client, db, _ = _client(cfg, monkeypatch)
    job_id = _job_with_file(db, cfg.library / "a" / "song.mp3")
    batch_id = db.job(job_id)["batch_id"]
    r = client.get(f"/api/batches/{batch_id}/download.zip")
    assert r.status_code == 200
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["song.mp3"]
