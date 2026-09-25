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
