from __future__ import annotations

from dataclasses import asdict, dataclass, field


class Status:
    QUEUED = "queued"
    RUNNING = "running"
    VERIFIED = "verified"
    REVIEW = "needs_review"
    REJECTED = "rejected"
    FAILED = "failed"
    ALREADY = "already_have"
    DUPLICATE = "duplicate"

    DONE = {VERIFIED, REVIEW, REJECTED, FAILED, ALREADY, DUPLICATE}
    RETRYABLE = {REJECTED, FAILED}


@dataclass
class TrackMeta:
    spotify_id: str
    title: str
    artists: list[str]
    album: str
    album_artist: str
    track_number: int
    disc_number: int
    release_date: str
    duration_ms: int
    isrc: str | None
    explicit: bool
    cover_url: str | None
    album_type: str
    url: str
    total_tracks: int | None = None
    total_discs: int | None = None
    label: str | None = None
    genre: str | None = None
    cover_url_fallback: str | None = None

    @property
    def duration_s(self) -> float:
        return self.duration_ms / 1000

    @property
    def is_single(self) -> bool:
        return self.album_type == "single"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> TrackMeta:
        return cls(**d)


@dataclass
class Candidate:
    source: str  # local | ytmusic | youtube | manual
    id: str  # video id or file path
    url: str
    title: str
    artists: list[str]
    channel: str = ""
    album: str | None = None
    duration_s: float | None = None
    official: bool = False
    found_by_isrc: bool = False
    isrc: str | None = None  # known for local files with tags
    score: int = 0
    breakdown: dict = field(default_factory=dict)
    rejected: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Candidate:
        return cls(**d)
