"""Command line: spotimeown get | resume | report | review | serve | doctor."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import threading
from pathlib import Path

from . import fingerprint, inbox, report
from .config import Config, load_config
from .db import DB
from .links import extract_links
from .models import Status
from .pipeline import Pipeline
from .runner import Runner, create_batch

ICONS = {
    Status.VERIFIED: "OK    ", Status.REVIEW: "REVIEW", Status.REJECTED: "REJECT", Status.FAILED: "FAIL  ",
    Status.ALREADY: "HAVE  ", Status.DUPLICATE: "DUP   ",
}


def _setup(args) -> tuple[Config, DB, Pipeline]:
    cfg = load_config(args.config)
    cfg.ensure_dirs()
    db = DB(cfg.db_path)
    return cfg, db, Pipeline(cfg, db)


def _run_batch(cfg: Config, db: DB, pipe: Pipeline, batch_id: int | None) -> None:
    jobs = db.jobs(batch_id)
    total = len(jobs)
    done = sum(j["status"] in Status.DONE for j in jobs)
    lock = threading.Lock()
    counter = [done]

    def on_update(job: dict, status: str) -> None:
        with lock:
            counter[0] += 1
            label = f"{job.get('artist') or '?'} - {job.get('title') or job['spotify_url']}"
            score = f" ({job['score']})" if job.get("score") is not None else ""
            why = f"  {job['reason']}" if status != Status.VERIFIED and job.get("reason") else ""
            print(f"[{counter[0]}/{total}] {ICONS.get(status, status)} {label}{score}{why}", flush=True)

    if done:
        print(f"resuming: {done}/{total} already done")
    try:
        Runner(pipe, on_update).run(batch_id)
    except KeyboardInterrupt:
        print("\nstopped. Run `spotimeown resume` to continue.")
        raise SystemExit(130)
    if batch_id is not None:
        _print_summary(cfg, db, batch_id)


def _print_summary(cfg: Config, db: DB, batch_id: int) -> None:
    s = report.summary(db, batch_id)
    path = report.write(db, batch_id, cfg.data)
    parts = [f"{s.get(k, 0)} {k}" for k in (Status.VERIFIED, Status.REVIEW, Status.REJECTED, Status.FAILED)]
    extras = [f"{v} {k}" for k, v in s.items() if k not in (Status.VERIFIED, Status.REVIEW, Status.REJECTED, Status.FAILED)]
    print(f"\nbatch {batch_id}: " + ", ".join(parts + extras))
    print(f"report: {path}")
    if s.get(Status.REVIEW):
        print("review: spotimeown review list")


def cmd_get(args) -> None:
    cfg, db, pipe = _setup(args)
    chunks = list(args.links)
    for f in args.file or []:
        chunks.append(sys.stdin.read() if f == "-" else Path(f).read_text())
    if not chunks and not sys.stdin.isatty():
        chunks.append(sys.stdin.read())
    extracted = extract_links("\n".join(chunks))
    if not extracted:
        sys.exit("no Spotify links or song names found")
    print(f"found {len(extracted.links)} link(s) and {len(extracted.queries)} song name(s); looking them up...")
    batch_id = create_batch(pipe, extracted, source="cli", podcasts=args.podcasts)
    print(f"batch {batch_id}: {len(db.jobs(batch_id))} track(s) queued")
    _run_batch(cfg, db, pipe, batch_id)


def cmd_resume(args) -> None:
    cfg, db, pipe = _setup(args)
    batch_id = args.batch
    _run_batch(cfg, db, pipe, batch_id)
    if batch_id is None:
        latest = db.latest_batch()
        if latest:
            _print_summary(cfg, db, latest)


def cmd_inbox(args) -> None:
    cfg, db, pipe = _setup(args)
    batch_id = inbox.import_inbox(pipe)
    if batch_id is None:
        print(f"nothing new in {cfg.inbox.resolve()}")
        return
    for line in db.ignored(batch_id):
        print(f"skipped: {line}")
    print(f"{len(db.jobs(batch_id))} inbox file(s) matched to Spotify")
    _run_batch(cfg, db, pipe, batch_id)


def cmd_report(args) -> None:
    cfg, db, _ = _setup(args)
    batch_id = args.batch or db.latest_batch()
    if not batch_id:
        sys.exit("no batches yet")
    if args.stdout:
        sys.stdout.write(report.to_csv(db, batch_id))
    else:
        _print_summary(cfg, db, batch_id)


def cmd_review(args) -> None:
    cfg, db, pipe = _setup(args)
    if args.action == "list":
        jobs = db.jobs(status=Status.REVIEW)
        if not jobs:
            print("nothing to review")
        for j in jobs:
            print(f"#{j['id']:<5} {j['artist']} - {j['title']}  score {j['score']}  {j['reason']}")
            print(f"       spotify: {j['spotify_url']}\n       source:  {j['source_url']}\n       file:    {j['path']}")
            for i, c in enumerate(j.get("candidates") or []):
                if c["url"] != j["source_url"]:
                    print(f"       alt {i}: {c['score']:>3}  {c['title']} / {', '.join(c['artists']) or c['channel']}  {c['url']}")
        return

    job = db.job(args.job)
    if not job:
        sys.exit(f"no job {args.job}")
    if args.action == "approve":
        print(f"moved to {pipe.approve(job)}")
    elif args.action == "reject":
        pipe.reject(job)
        print("rejected and deleted")
    elif args.action == "use":
        if not args.url:
            sys.exit("usage: spotimeown review use JOB URL")
        print(pipe.override(job, args.url))
    elif args.action == "retry":
        db.requeue(job["id"])
        _run_batch(cfg, db, pipe, job["batch_id"])


def cmd_retag(args) -> None:
    """Rewrite tags on files already downloaded (e.g. after a tag-format change)."""
    from .models import TrackMeta
    from .tagger import write_tags

    cfg, db, pipe = _setup(args)
    done = 0
    for status in (Status.VERIFIED, Status.REVIEW):
        for j in db.jobs(status=status):
            path = Path(j["path"] or "")
            if not (j.get("meta") and path.is_file()):
                continue
            meta = TrackMeta.from_dict(j["meta"])
            write_tags(path, meta, pipe._cover(meta), status)
            done += 1
            print(f"retagged {path}")
    print(f"{done} file(s) retagged")


def cmd_serve(args) -> None:
    import uvicorn

    from .web.app import create_app

    cfg, db, pipe = _setup(args)
    print(f"open http://{args.host}:{args.port}")
    uvicorn.run(create_app(cfg, db, pipe), host=args.host, port=args.port, log_level="warning")


def cmd_doctor(args) -> None:
    cfg = load_config(args.config)
    checks = [
        ("ffmpeg", bool(shutil.which("ffmpeg")), "brew install ffmpeg"),
        ("fpcalc", bool(shutil.which("fpcalc")), "brew install chromaprint"),
        ("Spotify credentials", bool(cfg.spotify_client_id and cfg.spotify_client_secret), "fill in .env"),
        ("Spotify user login (playlists)", bool(cfg.spotify_redirect_uri), "set SPOTIFY_REDIRECT_URI in .env"),
        ("AcoustID key", bool(cfg.acoustid_api_key), "https://acoustid.org/new-application"),
        ("YouTube login (age-restricted songs)", bool(cfg.ytdlp_cookies_browser or cfg.ytdlp_cookies),
         "set YTDLP_COOKIES_FROM_BROWSER=chrome in .env"),
    ]
    for name, ok, fix in checks:
        print(f"{'ok ' if ok else 'MISSING'}  {name}" + ("" if ok else f"  ->  {fix}"))
    if cfg.acoustid_api_key:
        err = fingerprint.check_key(cfg.acoustid_api_key)
        print(f"{'ok ' if not err else 'BAD'}  AcoustID key accepted" + (f"  ->  {err}" if err else ""))
    why = fingerprint.available(cfg)
    print(f"fingerprinting: {'on' if not why else 'off (' + why + ')'}")
    print(f"inbox:   {cfg.inbox.resolve()}")
    print(f"library: {cfg.library.resolve()}\nreview:  {cfg.review.resolve()}\nformat:  {cfg.format}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="spotimeown", description=__doc__)
    p.add_argument("--config", help="config.toml path (default ./config.toml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("get", help="download Spotify links (tracks, albums, playlists) or song names")
    g.add_argument("links", nargs="*", help="links, or song names in quotes (\"The Killers - Mr Brightside\")")
    g.add_argument("-f", "--file", action="append", help=".txt/.csv file with links, or a report CSV to retry; '-' for stdin")
    g.add_argument("--no-podcasts", dest="podcasts", action="store_false",
                   help="skip podcast episodes in playlists")
    g.set_defaults(fn=cmd_get)

    r = sub.add_parser("resume", help="continue unfinished jobs after a crash or quit")
    r.add_argument("--batch", type=int)
    r.set_defaults(fn=cmd_resume)

    ib = sub.add_parser("inbox", help="tag and file purchased/promo audio dropped in the inbox folder")
    ib.set_defaults(fn=cmd_inbox)

    rp = sub.add_parser("report", help="write the CSV report for a batch (default: latest)")
    rp.add_argument("batch", nargs="?", type=int)
    rp.add_argument("--stdout", action="store_true")
    rp.set_defaults(fn=cmd_report)

    rv = sub.add_parser("review", help="list / approve / reject / use URL / retry needs-review tracks")
    rv.add_argument("action", choices=["list", "approve", "reject", "use", "retry"])
    rv.add_argument("job", nargs="?", type=int)
    rv.add_argument("url", nargs="?")
    rv.set_defaults(fn=cmd_review)

    rt = sub.add_parser("retag", help="rewrite tags on every downloaded file")
    rt.set_defaults(fn=cmd_retag)

    s = sub.add_parser("serve", help="local web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_serve)

    d = sub.add_parser("doctor", help="check tools and keys")
    d.set_defaults(fn=cmd_doctor)

    args = p.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.cmd == "review" and args.action != "list" and args.job is None:
        p.error("review approve/reject/use/retry needs a job id")
    args.fn(args)


if __name__ == "__main__":
    main()
