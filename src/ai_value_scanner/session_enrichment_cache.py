"""Bounded reuse of raw inputs to the isolated session enrichment worker."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .session_replay import _time

ENRICHMENT_CACHE_VERSION = "session_enrichment_cache_v1"
CACHE_NAMES = {"daily", "splits", "submissions", "companyfacts"}


def _pack(value: Any, *, canonical: bool = False) -> bytes:
    # Preserve provider object order in payloads as well as list order.
    return json.dumps(value, sort_keys=canonical, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _metadata_sha(binding: dict, observed_at_utc: str, payload_sha256: str) -> str:
    return hashlib.sha256(_pack([binding, observed_at_utc, payload_sha256], canonical=True)).hexdigest()


@dataclass(frozen=True)
class CacheObservation:
    payload: Any
    observed_at: datetime
    sha256: str

    @classmethod
    def observed(cls, data, time: datetime):
        if time.utcoffset() is None:
            raise ValueError("cache observation requires a timezone")
        return cls(data, time.astimezone(timezone.utc), hashlib.sha256(_pack(data)).hexdigest())

    def provenance(self) -> dict:
        return {"observed_at_utc": self.observed_at.isoformat(), "payload_sha256": self.sha256}


class SessionEvidenceCache:
    """One replaceable record per security/source; evidence stays in the run archive."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        if "decisions" in self.root.parts:
            raise ValueError("enrichment cache must be outside official decisions")
        self.stats: dict[str, Counter] = defaultdict(Counter)

    def _slot(self, source: str, entity: str) -> Path:
        if source not in CACHE_NAMES or not entity:
            raise ValueError("unknown cache source or missing entity")
        part = self.root / source
        if part.resolve() != part:
            raise ValueError("redirected enrichment cache directory")
        return part / (hashlib.sha256(entity.encode()).hexdigest() + ".json.gz")

    def _read(self, path: Path) -> dict:
        if path.is_symlink():
            raise ValueError("redirected enrichment cache record")
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or data.get("contract") != ENRICHMENT_CACHE_VERSION:
            raise ValueError("unknown enrichment cache record")
        if data.get("metadata_sha256") != _metadata_sha(
            data["binding"], data["observed_at_utc"], data["payload_sha256"],
        ):
            raise ValueError("enrichment cache metadata checksum differs")
        return data

    def get(self, source: str, entity: str, binding: dict, *, cutoff: datetime, now: datetime,
            ttl: timedelta) -> CacheObservation | None:
        stats = self.stats[source]
        path = self._slot(source, entity)
        try:
            record = self._read(path)
            observed = _time(record["observed_at_utc"])
            if record["binding"] != binding:
                stats["identity_miss"] += 1
                return None
            if observed > min(cutoff, now):
                stats["future_miss"] += 1
                return None
            if now - observed >= ttl:
                stats["expired_miss"] += 1
                return None
            result = CacheObservation.observed(record["payload"], observed)
            if result.sha256 != record["payload_sha256"]:
                raise ValueError("enrichment cache checksum differs")
        except FileNotFoundError:
            stats["cold_miss"] += 1
            return None
        except (OSError, EOFError, ValueError, KeyError, TypeError):
            stats["invalid_miss"] += 1
            return None
        stats["hits"] += 1
        return result

    def put(self, source: str, entity: str, binding: dict, item: CacheObservation) -> None:
        path = self._slot(source, entity)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"contract": ENRICHMENT_CACHE_VERSION, "binding": binding,
                  "payload": item.payload, **item.provenance()}
        record["metadata_sha256"] = _metadata_sha(binding, record["observed_at_utc"], item.sha256)
        # Shared writers can't displace a newer observation. The lock is per
        # source and held only for local I/O, never while fetching a provider.
        lock_path = path.parent / ".write.lock"
        if lock_path.is_symlink():
            raise ValueError("redirected enrichment cache lock")
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                existing = self._read(path)
                if (_time(existing["observed_at_utc"]) > item.observed_at
                        and hashlib.sha256(_pack(existing["payload"])).hexdigest() == existing["payload_sha256"]):
                    self.stats[source]["newer_preserved"] += 1
                    return
            except (OSError, EOFError, ValueError, KeyError, TypeError):
                pass
            with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                staging = Path(stream.name)
                try:
                    stream.write(gzip.compress(_pack(record), compresslevel=1, mtime=0))
                    stream.close()
                    os.replace(staging, path)
                finally:
                    staging.unlink(missing_ok=True)
        self.stats[source]["writes"] += 1
