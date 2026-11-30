"""Durable content-checked file checkpoints and observable scan progress."""

import datetime
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import time
import zlib

from common import decode, dumps, file_sha, patch, safe_path, save, sha
from files import sparse_patch, transform
from identity import Identity
import nbt

DIAGNOSTICS = ("changes", "collisions", "unknown", "preserved")
CHECKPOINT_FORMATS = {"nbt", "region", "external-chunk"}

_process_scanner = None


def initialize_process(cfg, identity_fields, jar, cache_path, namespace, fresh):
    global _process_scanner
    nbt.JAR = jar
    identity = Identity(*identity_fields[:5])
    identity.premium_uuid = identity_fields[5]
    scanner = FileAnalysis(cfg, identity)
    # Workers never share the parent's SQLite connection or write checkpoints.
    connection = None if fresh else sqlite3.connect(
        Path(cache_path).resolve().as_uri() + "?mode=ro", uri=True,
    )
    _process_scanner = (scanner, connection, namespace)


def process_file(item):
    scanner, connection, namespace = _process_scanner
    try:
        return scanner.read_and_analyze(item, connection, namespace), os.getpid(), None
    except Exception as exc:
        # Keep decode/parse failures per file. Infrastructure failures are
        # propagated by the executor instead of reported as ignored regions.
        return None, os.getpid(), str(exc) or type(exc).__name__


def file_inventory(cfg, manifest):
    result = {}
    for item in manifest["files"]:
        if item["format"] in ("sqlite", "h2", "hsqldb"):
            continue
        stat = safe_path(cfg["networkRoot"], item["path"]).stat()
        result[item["path"]] = [
            item["format"],
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        ]
    return result


class FileAnalysis:
    def __init__(self, cfg, identity, heartbeat=None):
        self.cfg = cfg
        self.identity = identity
        self.heartbeat = heartbeat

    def fork(self):
        ident = Identity(
            self.identity.old,
            self.identity.new,
            self.identity.premium,
            self.identity.rules,
            self.identity.merge,
        )
        ident.premium_uuid = self.identity.premium_uuid
        ident.scan_progress = self.heartbeat
        return ident

    def read_and_analyze(self, item, connection, namespace):
        rel, kind = item["path"], item["format"]
        if kind == "database":
            raise ValueError("Unrecognized database format; supply adapter or exact ignorePaths entry")
        path = safe_path(self.cfg["networkRoot"], rel)
        if path.stat().st_size > int(self.cfg.get("maxFileMiB", 256)) * 1024**2:
            raise ValueError("File exceeds configured memory bound")
        raw = path.read_bytes()
        digest = sha(raw)
        if kind in CHECKPOINT_FORMATS and connection is not None:
            entry = connection.execute(
                "SELECT payload FROM files WHERE namespace=? AND path=? AND digest=?",
                (namespace, rel, digest),
            ).fetchone()
            if entry:
                try:
                    candidate = json.loads(gzip.decompress(entry[0]), object_hook=decode)
                    if all(
                        file_sha(safe_path(self.cfg["networkRoot"], p)) == value
                        for p, value in candidate["dependencies"].items()
                    ):
                        return candidate, digest, True
                except (ValueError, OSError, EOFError, KeyError, zlib.error):
                    pass
        return self.analyze(item, path, raw, digest), digest, False

    def analyze(self, item, path, raw, digest):
        ident = self.fork()
        changed, externals = transform(path, item["format"], raw, ident)
        dependencies = {
            str(Path(p).relative_to(self.cfg["networkRoot"])): digest
            for p, digest in ident.external_fingerprints.items()
        }
        actions = []
        for p, before, after in [(path, raw, changed)] + externals:
            if before != after:
                change = (
                    sparse_patch(before, after)
                    if item["format"] == "region" and p == path
                    else patch(before, after)
                )
                actions.append(
                    {
                        "kind": "file",
                        "path": str(p.relative_to(self.cfg["networkRoot"])),
                        "patch": change,
                    }
                )
        # Reparse changed output (including external chunks). Repeating an
        # identical scan would find the same references already recorded above.
        if actions or ident.changes:
            probe = self.fork()
            if item["format"] == "region":
                nbt.region(
                    changed, path, probe, {str(p): after for p, _, after in externals}
                )
            else:
                transform(path, item["format"], changed, probe)
            residual = probe.changes + [
                hit for hit in probe.unknown if hit not in ident.unknown
            ]
            if residual:
                raise ValueError(
                    "Planned output retains source identity requiring migration: "
                    + dumps(residual[:5])
                )
        return {
            "physical": dict(
                item,
                changed=raw != changed,
                fields=ident.changes,
                sha256=digest,
                residualChecked=True,
            ),
            "actions": actions,
            "dependencies": dependencies,
            "diagnostics": {key: getattr(ident, key) for key in DIAGNOSTICS},
        }


class ScanSession(FileAnalysis):
    def __init__(self, cfg, identity, folder, fresh=False):
        super().__init__(cfg, identity, self.update)
        self.folder = Path(folder)
        self.fresh = fresh
        engine = Path(__file__).resolve().parent
        rules = [
            (str(p.relative_to(engine)), file_sha(p))
            for p in sorted(engine.rglob("*.py"))
        ]
        self.namespace = sha(
            dumps(
                {
                    # Inventory, participants and database ownership are live scope,
                    # not NBT parsing rules. Changing them must not discard valid
                    # checkpoints for the physical files that remain in scope.
                    "networkRoot": str(Path(cfg["networkRoot"]).resolve()),
                    "fieldRules": identity.rules,
                    "old": identity.old,
                    "new": identity.new,
                    "premium": identity.premium,
                    "merge": identity.merge,
                    "premiumUuid": identity.premium_uuid,
                    "engine": rules,
                    "jar": file_sha(nbt.JAR) if nbt.JAR else None,
                }
            ).encode()
        )
        self.progress = {
            "version": 1,
            "state": "scanning",
            "phase": "discovery",
            "startedAt": self.now(),
            "completedFiles": 0,
            "cacheHits": 0,
            "parsedFiles": 0,
            "failedFiles": 0,
            "completedDatabases": 0,
            "failedDatabases": 0,
        }
        self.last_update = 0
        self.connection = None

    @staticmethod
    def now():
        return datetime.datetime.now(datetime.timezone.utc).isoformat()

    def __enter__(self):
        save(
            self.folder / "manifest.json",
            {
                "version": 2,
                "state": "scanning",
                "ready": False,
                "sourceUuid": self.identity.old_uuid,
                "targetUuid": self.identity.new_uuid,
                "coverage": {"complete": False},
                "progress": "progress.json",
            },
        )
        self.update(force=True)
        self.cache_path = (
            Path(
                self.cfg.get(
                    "stateDirectory",
                    str(Path(self.cfg["networkRoot"]) / "migrate/HammerMigrate"),
                )
            )
            / "scan-cache.sqlite"
        )
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.cache_path)
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS files(namespace TEXT, path TEXT, digest TEXT, payload BLOB, PRIMARY KEY(namespace,path))"
        )
        self.connection.commit()
        return self

    def __exit__(self, kind, error, traceback):
        if kind:
            self.update(state="interrupted", error=str(error)[:400], force=True)
        if self.connection:
            self.connection.close()

    def update(self, force=False, **values):
        self.progress.update(values)
        now = time.monotonic()
        if force or now - self.last_update >= 5:
            self.progress["updatedAt"] = self.now()
            save(self.folder / "progress.json", self.progress)
            print(
                "Scan progress",
                self.progress["phase"],
                str(self.progress["completedFiles"])
                + "/"
                + str(self.progress.get("totalFiles", "?")),
                "cached=" + str(self.progress["cacheHits"]),
                "workers=" + str(self.progress.get("physicalWorkers", 1))
                if self.progress["phase"] == "physical" else "",
                self.progress.get("current", ""),
                flush=True,
            )
            self.last_update = now

    def scan_files(self, items):
        """Use independent processes for CPU-heavy parsing, with bounded in-flight files."""
        workers = self.cfg.get("scanThreads", 1)
        if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 32:
            raise ValueError("scanThreads must be an integer between 1 and 32")
        if not items:
            return
        workers = min(workers, len(items))
        self.update(
            phase="physical", physicalWorkers=workers, physicalWorkerPids=[],
            inFlightFiles=[], force=True,
        )
        if workers == 1:
            self.progress["physicalWorkerPids"] = [os.getpid()]
            for item in items:
                try:
                    result = self.scan_file(item)
                except Exception as exc:
                    yield item, None, exc
                else:
                    yield item, result, None
            return

        fields = (
            self.identity.old, self.identity.new, self.identity.premium,
            self.identity.rules, self.identity.merge, self.identity.premium_uuid,
        )
        # A fresh interpreter never inherits coordinator/world locks, cache
        # connections, or buffered output from the participant.
        with ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
            initializer=initialize_process,
            initargs=(
                {k: self.cfg[k] for k in ("networkRoot", "maxFileMiB") if k in self.cfg},
                fields, nbt.JAR, self.cache_path, self.namespace, self.fresh,
            ),
        ) as pool:
            pending = {}
            remaining = iter(items)
            pids = set()

            def submit():
                item = next(remaining, None)
                if item is not None:
                    pending[pool.submit(process_file, item)] = item

            for _ in range(workers * 2):
                submit()
            while pending:
                done, _ = wait(pending, timeout=3, return_when=FIRST_COMPLETED)
                if not done:
                    self.update(inFlightFiles=[item["path"] for item in pending.values()])
                for future in done:
                    item = pending.pop(future)
                    result, pid, error = future.result()
                    pids.add(pid)
                    submit()
                    self.update(
                        current=item["path"], physicalWorkerPids=sorted(pids),
                        inFlightFiles=[i["path"] for i in pending.values()],
                    )
                    if error is not None:
                        yield item, None, ValueError(error)
                    else:
                        yield item, self.record_file(item, result), None
        self.update(force=True)

    def scan_file(self, item):
        self.update(phase="physical", current=item["path"])
        result = self.read_and_analyze(
            item, None if self.fresh else self.connection, self.namespace,
        )
        return self.record_file(item, result)

    def record_file(self, item, scanned):
        result, digest, cached = scanned
        if item["format"] in CHECKPOINT_FORMATS and not cached:
            payload = gzip.compress(dumps(result).encode(), mtime=0)
            self.connection.execute(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                (self.namespace, item["path"], digest, payload),
            )
            self.connection.commit()
        for key in DIAGNOSTICS:
            getattr(self.identity, key).extend(result["diagnostics"][key])
        self.identity.external_chunks.update(
            str(safe_path(self.cfg["networkRoot"], p)) for p in result["dependencies"]
        )
        self.progress["completedFiles"] += 1
        self.progress["cacheHits" if cached else "parsedFiles"] += 1
        self.update()
        return result
