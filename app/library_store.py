"""Persistent pro-demo library: SQLite catalog, archive import, background parsing."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import demoparser2

from demo_analysis import analyze_demo, get_map_config, load_map_configs, normalize_map_name

LOGGER = logging.getLogger(__name__)
APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
LIBRARY_DIR = ROOT_DIR / "library"
DB_PATH = LIBRARY_DIR / "catalog.sqlite"
TMP_DIR = LIBRARY_DIR / "tmp"
DEMOS_DIR = LIBRARY_DIR / "demos"

MAX_ARCHIVE_MB = 1024
MAX_DEMO_MB = 600
MAX_ARCHIVE_BYTES = MAX_ARCHIVE_MB * 1024 * 1024
MAX_DEMO_BYTES = MAX_DEMO_MB * 1024 * 1024
COPY_CHUNK = 1024 * 1024
TAR_TIMEOUT = 300
ID_RE = re.compile(r"^[a-f0-9]{12}$")
STEAMID_RE = re.compile(r"^\d{17}$")

MAP_LABELS = {
    "de_dust2": "Dust II",
    "de_ancient": "Ancient",
    "de_inferno": "Inferno",
    "de_cache": "Cache",
    "de_nuke": "Nuke",
    "de_mirage": "Mirage",
    "de_overpass": "Overpass",
    "de_train": "Train",
    "de_vertigo": "Vertigo",
    "de_anubis": "Anubis",
}
MAP_ALIASES = [
    ("dust2", "de_dust2"),
    ("ancient", "de_ancient"),
    ("inferno", "de_inferno"),
    ("cache", "de_cache"),
    ("nuke", "de_nuke"),
    ("mirage", "de_mirage"),
    ("overpass", "de_overpass"),
    ("train", "de_train"),
    ("vertigo", "de_vertigo"),
    ("anubis", "de_anubis"),
]
PRETTY_SLUG = {
    "pgl": "PGL",
    "iem": "IEM",
    "esl": "ESL",
    "blast": "BLAST",
    "navi": "NAVI",
    "faze": "FaZe",
    "g2": "G2",
    "furia": "FURIA",
    "vitality": "Vitality",
    "spirit": "Spirit",
    "mouz": "MOUZ",
    "heroic": "Heroic",
    "astralis": "Astralis",
    "liquid": "Liquid",
    "tyloo": "TYLOO",
    "vp": "Virtus.pro",
    "lynn": "Lynn Vision",
}

PARSE_SEMAPHORE = threading.Semaphore(1)
_INITIALIZED = False
_INIT_LOCK = threading.Lock()


class LibraryError(Exception):
    def __init__(self, message: str, code: str = "library_error", status: int = 400, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.detail = detail


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _init_db() -> None:
    conn = _connect()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY,
                event TEXT NOT NULL DEFAULT '',
                team_a TEXT NOT NULL DEFAULT '',
                team_b TEXT NOT NULL DEFAULT '',
                match_date TEXT NOT NULL DEFAULT '',
                best_of TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                archive_sha256 TEXT,
                archive_filename TEXT NOT NULL DEFAULT '',
                archive_size INTEGER NOT NULL DEFAULT 0,
                uploaded_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_archive_sha
                ON matches(archive_sha256)
                WHERE archive_sha256 IS NOT NULL AND archive_sha256 <> '';
            CREATE TABLE IF NOT EXISTS match_maps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL,
                map_index INTEGER NOT NULL,
                map_name TEXT NOT NULL DEFAULT '',
                demo_filename TEXT NOT NULL DEFAULT '',
                declared_size INTEGER NOT NULL DEFAULT 0,
                supported INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'not_imported',
                demo_id TEXT,
                UNIQUE(match_id, map_index),
                FOREIGN KEY(match_id) REFERENCES matches(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS demos (
                id TEXT PRIMARY KEY,
                match_id TEXT NOT NULL,
                map_name TEXT NOT NULL,
                map_index INTEGER NOT NULL DEFAULT 0,
                demo_filename TEXT NOT NULL,
                source_path TEXT NOT NULL,
                demo_sha256 TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                upload_size INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                parse_error TEXT NOT NULL DEFAULT '',
                round_count INTEGER NOT NULL DEFAULT 0,
                tickrate INTEGER NOT NULL DEFAULT 0,
                player_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                parsed_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_demos_match ON demos(match_id);
            CREATE TABLE IF NOT EXISTS demo_players (
                demo_id TEXT NOT NULL,
                steamid TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                team_num INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(demo_id, steamid)
            );
            CREATE TABLE IF NOT EXISTS players (
                steamid TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def _cleanup_stale_tmp() -> None:
    if not TMP_DIR.exists():
        return
    cutoff = time.time() - 24 * 3600
    for child in TMP_DIR.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def _recover_interrupted() -> None:
    conn = _connect()
    try:
        rows = conn.execute("SELECT id FROM demos WHERE status IN ('queued', 'parsing')").fetchall()
        ids = [row["id"] for row in rows]
        if ids:
            conn.execute(
                "UPDATE demos SET status = 'error', parse_error = ? WHERE status IN ('queued', 'parsing')",
                ("服务重启，解析中断；请删除后重新导入。",),
            )
            conn.execute("UPDATE match_maps SET status = 'error' WHERE demo_id IN (SELECT id FROM demos WHERE status = 'error')")
            conn.commit()
        for demo_id in ids:
            folder = DEMOS_DIR / demo_id
            if folder.exists() and not (folder / "analysis" / "manifest.json").exists():
                pass
    finally:
        conn.close()


def ensure_library() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    with _INIT_LOCK:
        if _INITIALIZED:
            return
        LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        DEMOS_DIR.mkdir(parents=True, exist_ok=True)
        _init_db()
        _cleanup_stale_tmp()
        _recover_interrupted()
        _INITIALIZED = True


def _map_display(map_name: str, configs: dict[str, Any] | None = None) -> str:
    configs = configs if configs is not None else load_map_configs()
    cfg = configs.get(map_name) or {}
    return str(cfg.get("display_name") or MAP_LABELS.get(map_name) or map_name or "未知地图")


def _infer_map(filename: str) -> str:
    low = Path(filename).name.lower()
    for alias, map_name in MAP_ALIASES:
        if alias in low:
            return map_name
    return ""


def _pretty_slug(slug: str) -> str:
    words = [word for word in re.split(r"[-_\s]+", slug) if word]
    return " ".join(PRETTY_SLUG.get(word.lower(), word.capitalize()) for word in words)


def _guess_match_meta(filename: str) -> dict[str, str]:
    stem = re.sub(r"[_\s]+", "-", Path(filename).stem)
    best_of = ""
    bo_match = re.search(r"(?:^|-)bo(\d+)(?:-|$)", stem, re.IGNORECASE)
    if bo_match:
        best_of = f"BO{bo_match.group(1)}"
    dual = re.match(r"^(.*?)-(\d{4})-(.+?)-vs-(.+?)(?:-bo\d+)?(?:-[A-Za-z0-9]+)?$", stem, re.IGNORECASE)
    if dual:
        event = f"{_pretty_slug(dual.group(1))} {dual.group(2)}".strip()
        return {
            "event": event,
            "team_a": _pretty_slug(dual.group(3)),
            "team_b": _pretty_slug(dual.group(4)),
            "match_date": "",
            "best_of": best_of,
            "source_url": "",
        }
    return {
        "event": _pretty_slug(stem),
        "team_a": "",
        "team_b": "",
        "match_date": "",
        "best_of": best_of,
        "source_url": "",
    }


def _clean_meta(meta: dict[str, Any] | None, fallback: dict[str, Any] | None = None) -> dict[str, str]:
    meta = meta or {}
    fallback = fallback or {}

    def pick(key: str, max_len: int) -> str:
        value = meta.get(key)
        if value is None or str(value).strip() == "":
            value = fallback.get(key, "")
        return str(value or "").strip()[:max_len]

    match_date = pick("match_date", 10)
    if match_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", match_date):
        match_date = ""
    source_url = pick("source_url", 500)
    if source_url and not re.match(r"^https?://", source_url, re.IGNORECASE):
        source_url = ""
    best_of = pick("best_of", 10)
    if best_of and not re.fullmatch(r"BO\d+", best_of, re.IGNORECASE):
        best_of = ""
    if best_of:
        best_of = best_of.upper()
    return {
        "event": pick("event", 160),
        "team_a": pick("team_a", 80),
        "team_b": pick("team_b", 80),
        "match_date": match_date,
        "best_of": best_of,
        "source_url": source_url,
    }


def _decode_output(data: bytes | None) -> str:
    if not data:
        return ""
    text = data.decode("utf-8", errors="replace").strip()
    if text:
        return text[:1000]
    return data.decode("mbcs", errors="replace").strip()[:1000]


def _tar_exe() -> str:
    candidates = [shutil.which("tar"), r"C:\Windows\System32\tar.exe"]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    raise LibraryError("系统没有可用的 tar.exe，无法读取 RAR；需要 7-Zip 才能继续。", code="tar_missing", status=422)


def _run_tar(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([_tar_exe(), *args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise LibraryError("tar.exe 处理超时。", code="tar_timeout", status=504, detail=str(exc)) from exc
    except OSError as exc:
        raise LibraryError("tar.exe 无法启动。", code="tar_failed", status=500, detail=str(exc)) from exc


def _parse_tar_size(line: str) -> int:
    parts = line.split()
    if len(parts) < 2:
        return 0
    for token in reversed(parts[:-1]):
        if token.isdigit() and int(token) >= 1024:
            return int(token)
    return 0


def _list_rar_entries(archive_path: Path) -> list[dict[str, Any]]:
    proc = _run_tar(["-tf", str(archive_path)], 60)
    if proc.returncode != 0:
        detail = _decode_output(proc.stderr) or _decode_output(proc.stdout)
        raise LibraryError(
            "tar.exe 无法列出这个 RAR 压缩包。",
            code="rar_list_failed",
            status=422,
            detail=detail,
        )
    names: list[str] = []
    for raw in proc.stdout.decode("utf-8", errors="replace").splitlines():
        name = raw.strip().replace("\\", "/")
        if not name:
            continue
        parts = [part for part in name.split("/") if part]
        if not parts or "__MACOSX" in parts or parts[-1].startswith("._"):
            continue
        if not parts[-1].lower().endswith(".dem"):
            continue
        names.append(name)
    sizes: dict[str, int] = {}
    verbose = _run_tar(["-tvf", str(archive_path)], 60)
    if verbose.returncode == 0:
        for raw in verbose.stdout.decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line.lower().endswith(".dem"):
                continue
            base = line.split()[-1].replace("\\", "/").split("/")[-1]
            size = _parse_tar_size(line)
            if size:
                sizes[base] = size
    entries: list[dict[str, Any]] = []
    for name in names:
        base = Path(name).name
        entries.append({"archive_name": name, "demo_filename": base, "declared_size": sizes.get(base, 0)})
    return entries


def _list_zip_entries(archive_path: Path) -> list[dict[str, Any]]:
    if not zipfile.is_zipfile(archive_path):
        raise LibraryError("这个文件不是有效的 ZIP 压缩包。", code="zip_invalid", status=422)
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            entries: list[dict[str, Any]] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                parts = [part for part in name.split("/") if part]
                if not parts or "__MACOSX" in parts or parts[-1].startswith("._"):
                    continue
                if not parts[-1].lower().endswith(".dem"):
                    continue
                entries.append(
                    {
                        "archive_name": name,
                        "demo_filename": parts[-1],
                        "declared_size": int(info.file_size or 0),
                    }
                )
            entries.sort(key=lambda item: item["demo_filename"].lower())
            return entries
    except zipfile.BadZipFile as exc:
        raise LibraryError("ZIP 压缩包已损坏或格式不支持。", code="zip_invalid", status=422) from exc
    except OSError as exc:
        raise LibraryError("ZIP 读取失败。", code="zip_read_failed", status=500, detail=str(exc)) from exc


def _parse_header(path: Path) -> dict[str, Any]:
    try:
        return demoparser2.DemoParser(str(path)).parse_header()
    except Exception as exc:
        raise LibraryError(
            f"无法读取 demo 文件（{type(exc).__name__}）。",
            code="demo_read_failed",
            status=400,
            detail=str(exc),
        ) from exc


def _find_match_by_sha(conn: sqlite3.Connection, sha256: str) -> dict[str, Any] | None:
    if not sha256:
        return None
    row = conn.execute("SELECT * FROM matches WHERE archive_sha256 = ?", (sha256,)).fetchone()
    if row is None:
        return None
    return _match_detail(conn, row["id"])


def _match_detail(conn: sqlite3.Connection, match_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
    if row is None:
        return None
    configs = load_map_configs()
    slots = conn.execute(
        """
        SELECT mm.*, d.status AS demo_status, d.round_count, d.tickrate, d.player_count,
               d.parse_error, d.size_bytes, d.created_at AS demo_created_at, d.parsed_at
        FROM match_maps mm
        LEFT JOIN demos d ON d.id = mm.demo_id
        WHERE mm.match_id = ?
        ORDER BY mm.map_index
        """,
        (match_id,),
    ).fetchall()
    maps: list[dict[str, Any]] = []
    total_size = 0
    imported_count = 0
    for slot in slots:
        map_name = slot["map_name"] or ""
        status = slot["status"] or "not_imported"
        if slot["demo_id"] and slot["demo_status"]:
            status = slot["demo_status"]
        elif slot["demo_id"] and not slot["demo_status"]:
            status = "not_imported"
        supported = bool(slot["supported"])
        size_bytes = int(slot["size_bytes"] or 0)
        if status == "ready":
            imported_count += 1
            total_size += size_bytes
        maps.append(
            {
                "slot_id": slot["id"],
                "map_index": slot["map_index"],
                "map_name": map_name,
                "map_display": _map_display(map_name, configs),
                "demo_filename": slot["demo_filename"] or "",
                "declared_size": int(slot["declared_size"] or 0),
                "supported": supported,
                "status": status,
                "demo_id": slot["demo_id"],
                "round_count": int(slot["round_count"] or 0),
                "tickrate": int(slot["tickrate"] or 0),
                "player_count": int(slot["player_count"] or 0),
                "parse_error": slot["parse_error"] or "",
                "size_bytes": size_bytes,
                "parsed_at": slot["parsed_at"] or "",
            }
        )
    get_map_configs_supported = set(load_map_configs().keys())
    return {
        "id": row["id"],
        "event": row["event"] or "",
        "team_a": row["team_a"] or "",
        "team_b": row["team_b"] or "",
        "match_date": row["match_date"] or "",
        "best_of": row["best_of"] or "",
        "source_url": row["source_url"] or "",
        "archive_sha256": row["archive_sha256"] or "",
        "archive_sha256_short": (row["archive_sha256"] or "")[:12],
        "archive_filename": row["archive_filename"] or "",
        "archive_size": int(row["archive_size"] or 0),
        "uploaded_at": row["uploaded_at"] or "",
        "maps": maps,
        "imported_count": imported_count,
        "total_size": total_size,
        "supported_maps": sorted(get_map_configs_supported),
    }


def _build_entries(
    raw_entries: list[dict[str, Any]],
    configs: dict[str, Any],
    existing_match: dict[str, Any] | None,
    header_map_name: str = "",
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    existing_ready_maps = set()
    if existing_match:
        for slot in existing_match.get("maps", []):
            if slot.get("status") == "ready":
                existing_ready_maps.add(slot.get("map_name") or "")
    for index, raw in enumerate(raw_entries):
        filename = str(raw.get("demo_filename") or "")
        map_name = str(raw.get("header_map_name") or "") or header_map_name or _infer_map(filename)
        supported = bool(map_name and map_name in configs)
        already = bool(map_name and map_name in existing_ready_maps)
        entries.append(
            {
                "demo_index": index,
                "demo_filename": filename,
                "archive_name": str(raw.get("archive_name") or filename),
                "declared_size": int(raw.get("declared_size") or 0),
                "map_name": map_name,
                "map_display": _map_display(map_name, configs) if map_name else "未知地图",
                "supported": supported,
                "already_imported": already,
            }
        )
    return entries


def _public_upload(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "token": meta["token"],
        "original_filename": meta["original_filename"],
        "archive_type": meta["archive_type"],
        "archive_size": meta["archive_size"],
        "archive_sha256": meta["archive_sha256"],
        "archive_sha256_short": meta["archive_sha256"][:12],
        "uploaded_at": meta["uploaded_at"],
        "demos": meta["entries"],
        "meta_guess": meta["meta_guess"],
        "existing_match": meta.get("existing_match"),
        "max_demo_mb": MAX_DEMO_MB,
    }


def create_archive_upload(file_storage) -> dict[str, Any]:
    ensure_library()
    original_name = Path(file_storage.filename or "").name
    ext = Path(original_name).suffix.lower()
    if ext not in (".rar", ".zip", ".dem"):
        raise LibraryError("只支持 .rar、.zip 或 .dem 文件。", code="bad_extension", status=400)
    token = uuid.uuid4().hex[:12]
    folder = TMP_DIR / token
    folder.mkdir(parents=True, exist_ok=False)
    archive_path = folder / f"upload{ext}"
    sha = hashlib.sha256()
    size = 0
    try:
        try:
            with archive_path.open("wb") as out:
                while True:
                    chunk = file_storage.stream.read(COPY_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_ARCHIVE_BYTES:
                        raise LibraryError(
                            f"压缩包过大，当前上限为 {MAX_ARCHIVE_MB} MB。",
                            code="archive_too_large",
                            status=413,
                        )
                    sha.update(chunk)
                    out.write(chunk)
        except LibraryError:
            raise
        except OSError as exc:
            raise LibraryError("文件保存失败。", code="save_failed", status=500, detail=str(exc)) from exc
        if size == 0:
            raise LibraryError("文件为空。", code="empty_file", status=400)
        archive_sha = sha.hexdigest()
        configs = load_map_configs()
        conn = _connect()
        try:
            existing_match = _find_match_by_sha(conn, archive_sha)
        finally:
            conn.close()
        if ext == ".dem":
            if size > MAX_DEMO_BYTES:
                raise LibraryError(f"单个 demo 过大，上限为 {MAX_DEMO_MB} MB。", code="demo_too_large", status=413)
            header = _parse_header(archive_path)
            header_map = normalize_map_name(header.get("map_name") or "")
            raw_entries = [{"archive_name": archive_path.name, "demo_filename": original_name, "declared_size": size}]
            archive_type = "dem"
            entries = _build_entries(raw_entries, configs, existing_match, header_map_name=header_map)
        elif ext == ".zip":
            raw_entries = _list_zip_entries(archive_path)
            archive_type = "zip"
            for raw in raw_entries:
                probe_path = folder / f"probe_{uuid.uuid4().hex[:8]}.dem"
                try:
                    _extract_zip_entry(archive_path, raw["archive_name"], probe_path)
                    header = _parse_header(probe_path)
                    raw["header_map_name"] = normalize_map_name(header.get("map_name") or "")
                except Exception:
                    raw["header_map_name"] = ""
                finally:
                    probe_path.unlink(missing_ok=True)
            entries = _build_entries(raw_entries, configs, existing_match)
        else:
            raw_entries = _list_rar_entries(archive_path)
            archive_type = "rar"
            entries = _build_entries(raw_entries, configs, existing_match)
        if not entries:
            raise LibraryError("压缩包里没有找到 .dem 文件。", code="no_demo", status=400)
        meta_guess = _guess_match_meta(original_name)
        upload_meta = {
            "token": token,
            "original_filename": original_name,
            "archive_type": archive_type,
            "archive_rel": archive_path.name,
            "archive_size": size,
            "archive_sha256": archive_sha,
            "entries": entries,
            "meta_guess": meta_guess,
            "existing_match": existing_match,
            "uploaded_at": _utc_now(),
        }
        _write_json(folder / "upload.json", upload_meta)
        return _public_upload(upload_meta)
    except LibraryError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise LibraryError("压缩包读取失败。", code="archive_read_failed", status=500, detail=str(exc)) from exc


def _load_upload(token: str) -> dict[str, Any]:
    if not ID_RE.fullmatch(token or ""):
        raise LibraryError("上传标识不合法。", code="invalid_token", status=404)
    folder = TMP_DIR / token
    meta_path = folder / "upload.json"
    if not meta_path.exists():
        raise LibraryError("上传已过期，请重新选择压缩包。", code="upload_expired", status=404)
    meta = _read_json(meta_path)
    meta["_dir"] = str(folder)
    meta["_archive_path"] = str(folder / meta["archive_rel"])
    return meta


def discard_upload(token: str) -> None:
    ensure_library()
    if not ID_RE.fullmatch(token or ""):
        return
    shutil.rmtree(TMP_DIR / token, ignore_errors=True)


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        while True:
            chunk = f.read(COPY_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _extract_zip_entry(archive_path: Path, entry_name: str, dest: Path) -> tuple[int, str]:
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            info = None
            for item in zf.infolist():
                if item.filename.replace("\\", "/") == entry_name.replace("\\", "/"):
                    info = item
                    break
            if info is None:
                raise LibraryError("ZIP 中找不到选中的 demo。", code="zip_entry_missing", status=404)
            declared = int(info.file_size or 0)
            if declared > MAX_DEMO_BYTES:
                raise LibraryError(f"选中的 demo 解压后过大，上限为 {MAX_DEMO_MB} MB。", code="demo_too_large", status=400)
            if info.flag_bits & 0x1:
                raise LibraryError("ZIP 已加密，暂不支持带密码的压缩包。", code="zip_encrypted", status=400)
            digest = hashlib.sha256()
            total = 0
            try:
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    while True:
                        chunk = src.read(COPY_CHUNK)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_DEMO_BYTES:
                            raise LibraryError(f"选中的 demo 解压后过大，上限为 {MAX_DEMO_MB} MB。", code="demo_too_large", status=400)
                        digest.update(chunk)
                        out.write(chunk)
            except LibraryError:
                raise
            except RuntimeError as exc:
                raise LibraryError("ZIP 已加密或无法读取。", code="zip_encrypted", status=400, detail=str(exc)) from exc
            except NotImplementedError as exc:
                raise LibraryError("ZIP 使用了不支持的压缩方式。", code="zip_unsupported", status=400, detail=str(exc)) from exc
            return total, digest.hexdigest()
    except LibraryError:
        raise
    except zipfile.BadZipFile as exc:
        raise LibraryError("ZIP 压缩包已损坏。", code="zip_invalid", status=422) from exc
    except OSError as exc:
        raise LibraryError("ZIP 解压失败。", code="zip_extract_failed", status=500, detail=str(exc)) from exc


def _extract_rar_entry(archive_path: Path, entry_name: str, dest: Path) -> tuple[int, str]:
    tar = _tar_exe()
    start = time.time()
    try:
        with dest.open("wb") as out:
            proc = subprocess.Popen(
                [tar, "-xOf", str(archive_path), entry_name],
                stdout=out,
                stderr=subprocess.PIPE,
            )
            try:
                _, stderr = proc.communicate(timeout=TAR_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise LibraryError("tar.exe 解压超时，已暂停。", code="rar_extract_timeout", status=504)
    except LibraryError:
        raise
    except OSError as exc:
        raise LibraryError("tar.exe 解压失败。", code="rar_extract_failed", status=500, detail=str(exc)) from exc
    if proc.returncode != 0:
        detail = _decode_output(stderr)
        raise LibraryError(
            "tar.exe 无法提取选中的 demo，已暂停导入；不会自动安装 7-Zip。",
            code="rar_extract_failed",
            status=422,
            detail=f"tar.exe 退出码 {proc.returncode}: {detail}",
        )
    size = dest.stat().st_size
    if size > MAX_DEMO_BYTES:
        raise LibraryError(f"选中的 demo 解压后过大，上限为 {MAX_DEMO_MB} MB。", code="demo_too_large", status=400)
    if size == 0:
        raise LibraryError("tar.exe 提取出了空文件。", code="rar_extract_empty", status=422)
    _, sha = _hash_file(dest)
    LOGGER.info("rar extract ok: %s (%s bytes in %.2fs)", entry_name, size, time.time() - start)
    return size, sha


def start_import(token: str, demo_index: int, meta: dict[str, Any] | None) -> dict[str, Any]:
    ensure_library()
    upload = _load_upload(token)
    try:
        index = int(demo_index)
    except (TypeError, ValueError) as exc:
        raise LibraryError("请选择要导入的地图。", code="bad_demo_index", status=400) from exc
    entry = next((item for item in upload["entries"] if int(item["demo_index"]) == index), None)
    if entry is None:
        raise LibraryError("选中的地图不存在。", code="bad_demo_index", status=400)
    if entry.get("already_imported"):
        raise LibraryError("这张地图已经导入过了。", code="already_imported", status=409)
    if not entry.get("supported"):
        supported = ", ".join(sorted(load_map_configs().keys()))
        raise LibraryError(
            f"当前仅支持 {supported}；{entry.get('map_display') or entry.get('map_name') or '这张地图'} 尚未配置。",
            code="map_unsupported",
            status=400,
        )
    map_name = entry["map_name"]
    map_cfg = get_map_config(map_name)
    if map_cfg is None:
        raise LibraryError(f"地图 {map_name} 尚未配置。", code="map_unsupported", status=400)
    archive_path = Path(upload["_archive_path"])
    if not archive_path.exists():
        raise LibraryError("上传的压缩包已过期，请重新上传。", code="upload_expired", status=404)

    conn = _connect()
    try:
        existing_match = _find_match_by_sha(conn, upload["archive_sha256"])
        if existing_match:
            ready_slot = next(
                (slot for slot in existing_match["maps"] if slot["map_name"] == map_name and slot["status"] == "ready"),
                None,
            )
            if ready_slot:
                raise LibraryError("这张地图已经导入过了。", code="already_imported", status=409)
    finally:
        conn.close()

    demo_id = uuid.uuid4().hex[:12]
    demo_dir = DEMOS_DIR / demo_id
    analysis_dir = demo_dir / "analysis"
    analysis_dir.mkdir(parents=True, exist_ok=False)
    dest = demo_dir / "source.dem"
    archive_type = upload["archive_type"]
    try:
        if archive_type == "dem":
            archive_path.replace(dest)
            size = dest.stat().st_size
            _, demo_sha = _hash_file(dest)
        elif archive_type == "zip":
            size, demo_sha = _extract_zip_entry(archive_path, entry["archive_name"], dest)
        else:
            size, demo_sha = _extract_rar_entry(archive_path, entry["archive_name"], dest)

        header = _parse_header(dest)
        actual_map = normalize_map_name(header.get("map_name") or "") or map_name
        if actual_map != map_name:
            raise LibraryError(
                f"文件名识别为 {entry.get('map_display')}，但 demo 内地图为 {_map_display(actual_map)}；已停止导入。",
                code="map_mismatch",
                status=400,
            )
        if get_map_config(actual_map) is None:
            raise LibraryError(f"demo 实际地图为 {actual_map}，当前未配置。", code="map_unsupported", status=400)

        clean_meta = _clean_meta(meta, upload.get("meta_guess"))
        now = _utc_now()
        conn = _connect()
        try:
            conn.execute("BEGIN")
            existing = _find_match_by_sha(conn, upload["archive_sha256"])
            if existing:
                match_id = existing["id"]
                match_meta = {
                    "event": existing["event"],
                    "team_a": existing["team_a"],
                    "team_b": existing["team_b"],
                    "match_date": existing["match_date"],
                    "best_of": existing["best_of"],
                    "source_url": existing["source_url"],
                }
            else:
                match_id = uuid.uuid4().hex[:12]
                match_meta = clean_meta
                conn.execute(
                    """
                    INSERT INTO matches (id, event, team_a, team_b, match_date, best_of, source_url,
                                         archive_sha256, archive_filename, archive_size, uploaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        match_id,
                        clean_meta["event"],
                        clean_meta["team_a"],
                        clean_meta["team_b"],
                        clean_meta["match_date"],
                        clean_meta["best_of"],
                        clean_meta["source_url"],
                        upload["archive_sha256"],
                        upload["original_filename"],
                        int(upload["archive_size"]),
                        now,
                    ),
                )
                for item in upload["entries"]:
                    supported = bool(item.get("supported"))
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO match_maps
                        (match_id, map_index, map_name, demo_filename, declared_size, supported, status)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            match_id,
                            int(item["demo_index"]),
                            item.get("map_name") or "",
                            item.get("demo_filename") or "",
                            int(item.get("declared_size") or 0),
                            1 if supported else 0,
                            "not_imported" if supported else "unsupported",
                        ),
                    )
            conn.execute(
                """
                INSERT INTO demos
                (id, match_id, map_name, map_index, demo_filename, source_path, demo_sha256, size_bytes,
                 upload_size, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)
                """,
                (
                    demo_id,
                    match_id,
                    map_name,
                    int(entry["demo_index"]),
                    entry["demo_filename"],
                    f"demos/{demo_id}/source.dem",
                    demo_sha,
                    size,
                    int(upload["archive_size"]),
                    now,
                ),
            )
            cur = conn.execute(
                """
                UPDATE match_maps
                SET demo_id = ?, status = 'queued', map_name = ?, demo_filename = ?, supported = 1
                WHERE match_id = ? AND map_index = ?
                """,
                (demo_id, map_name, entry["demo_filename"], match_id, int(entry["demo_index"])),
            )
            if cur.rowcount == 0:
                conn.execute(
                    """
                    INSERT INTO match_maps
                    (match_id, map_index, map_name, demo_filename, declared_size, supported, status, demo_id)
                    VALUES (?, ?, ?, ?, ?, 1, 'queued', ?)
                    """,
                    (
                        match_id,
                        int(entry["demo_index"]),
                        map_name,
                        entry["demo_filename"],
                        int(entry.get("declared_size") or 0),
                        demo_id,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except LibraryError:
        shutil.rmtree(demo_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(demo_dir, ignore_errors=True)
        raise LibraryError("导入失败。", code="import_failed", status=500, detail=str(exc)) from exc

    shutil.rmtree(Path(upload["_dir"]), ignore_errors=True)
    thread = threading.Thread(target=_parse_library_demo, args=(demo_id,), daemon=True)
    thread.start()
    return {
        "ok": True,
        "demo_id": demo_id,
        "match_id": match_id,
        "map_name": map_name,
        "map_display": _map_display(map_name),
        "status": "queued",
        "message": "已开始后台解析。",
    }


def _parse_library_demo(demo_id: str) -> None:
    ensure_library()
    with PARSE_SEMAPHORE:
        conn = _connect()
        try:
            demo = conn.execute("SELECT * FROM demos WHERE id = ?", (demo_id,)).fetchone()
            if demo is None:
                return
            match = conn.execute("SELECT * FROM matches WHERE id = ?", (demo["match_id"],)).fetchone()
            conn.execute("UPDATE demos SET status = 'parsing', parse_error = '' WHERE id = ?", (demo_id,))
            conn.execute("UPDATE match_maps SET status = 'parsing' WHERE demo_id = ?", (demo_id,))
            conn.commit()
        finally:
            conn.close()

        try:
            source_path = LIBRARY_DIR / demo["source_path"]
            manifest, rounds = analyze_demo(source_path, demo["map_name"])
            if not rounds:
                raise RuntimeError("没有解析到回合数据")
            analysis_dir = DEMOS_DIR / demo_id / "analysis"
            analysis_dir.mkdir(parents=True, exist_ok=True)
            for old in analysis_dir.glob("round_*.json"):
                old.unlink()
            match_meta = {}
            if match is not None:
                match_meta = {
                    "match_id": match["id"],
                    "event": match["event"] or "",
                    "team_a": match["team_a"] or "",
                    "team_b": match["team_b"] or "",
                    "match_date": match["match_date"] or "",
                    "best_of": match["best_of"] or "",
                    "source_url": match["source_url"] or "",
                }
            manifest["job_id"] = demo_id
            manifest["demo_id"] = demo_id
            manifest["source"] = "library"
            manifest["filename"] = demo["demo_filename"]
            manifest["demo_filename"] = demo["demo_filename"]
            manifest["file_size"] = int(demo["size_bytes"] or 0)
            manifest["library"] = {
                **match_meta,
                "map_name": demo["map_name"],
                "map_display": _map_display(demo["map_name"]),
            }
            for round_no, payload in rounds.items():
                _write_json(analysis_dir / f"round_{int(round_no):02d}.json", payload)
            _write_json(analysis_dir / "manifest.json", manifest)
            now = _utc_now()
            players = manifest.get("players") or []
            conn = _connect()
            try:
                conn.execute(
                    """
                    UPDATE demos
                    SET status = 'ready', parse_error = '', round_count = ?, tickrate = ?,
                        player_count = ?, parsed_at = ?
                    WHERE id = ?
                    """,
                    (
                        int(manifest.get("round_count") or len(rounds)),
                        int(manifest.get("tickrate") or 0),
                        len(players),
                        now,
                        demo_id,
                    ),
                )
                conn.execute("UPDATE match_maps SET status = 'ready' WHERE demo_id = ?", (demo_id,))
                conn.execute("DELETE FROM demo_players WHERE demo_id = ?", (demo_id,))
                for player in players:
                    sid = str(player.get("steamid") or "")
                    if not sid:
                        continue
                    name = str(player.get("name") or "")
                    team_num = int(player.get("team") or player.get("team_num") or 0)
                    conn.execute(
                        "INSERT OR REPLACE INTO demo_players (demo_id, steamid, name, team_num) VALUES (?, ?, ?, ?)",
                        (demo_id, sid, name, team_num),
                    )
                    conn.execute(
                        """
                        INSERT INTO players (steamid, name, updated_at) VALUES (?, ?, ?)
                        ON CONFLICT(steamid) DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at
                        """,
                        (sid, name, now),
                    )
                conn.commit()
            finally:
                conn.close()
            LOGGER.info("library parse ready: %s rounds=%s", demo_id, len(rounds))
        except Exception as exc:
            LOGGER.exception("library parse failed: %s", demo_id)
            message = str(exc)[:500] or type(exc).__name__
            conn = _connect()
            try:
                conn.execute("UPDATE demos SET status = 'error', parse_error = ? WHERE id = ?", (message, demo_id))
                conn.execute("UPDATE match_maps SET status = 'error' WHERE demo_id = ?", (demo_id,))
                conn.commit()
            finally:
                conn.close()


def get_library() -> dict[str, Any]:
    ensure_library()
    conn = _connect()
    try:
        matches_rows = conn.execute("SELECT id FROM matches").fetchall()
        matches = []
        for row in matches_rows:
            detail = _match_detail(conn, row["id"])
            if detail:
                matches.append(detail)
        matches.sort(key=lambda item: (item.get("match_date") or (item.get("uploaded_at") or "")[:10], item.get("uploaded_at") or ""), reverse=True)
        player_rows = conn.execute(
            """
            SELECT p.steamid, p.name,
                   COUNT(DISTINCT dp.demo_id) AS demo_count,
                   COUNT(DISTINCT d.match_id) AS match_count
            FROM players p
            JOIN demo_players dp ON dp.steamid = p.steamid
            JOIN demos d ON d.id = dp.demo_id
            WHERE d.status = 'ready'
            GROUP BY p.steamid, p.name
            ORDER BY demo_count DESC, match_count DESC, p.name COLLATE NOCASE
            """
        ).fetchall()
        players = [
            {
                "steamid": row["steamid"],
                "name": row["name"],
                "demo_count": int(row["demo_count"] or 0),
                "match_count": int(row["match_count"] or 0),
            }
            for row in player_rows
        ]
        demo_count = conn.execute("SELECT COUNT(*) FROM demos WHERE status = 'ready'").fetchone()[0]
        total_size = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM demos WHERE status = 'ready'").fetchone()[0]
    finally:
        conn.close()
    return {
        "matches": matches,
        "players": players,
        "stats": {
            "matches": len(matches),
            "demos": int(demo_count or 0),
            "players": len(players),
            "total_size": int(total_size or 0),
        },
        "supported_maps": sorted(load_map_configs().keys()),
    }


def get_player(steamid: str) -> dict[str, Any]:
    ensure_library()
    if not STEAMID_RE.fullmatch(steamid or ""):
        raise LibraryError("选手 SteamID 不合法。", code="bad_steamid", status=404)
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM players WHERE steamid = ?", (steamid,)).fetchone()
        if row is None:
            raise LibraryError("找不到这个选手。", code="player_not_found", status=404)
        demos_rows = conn.execute(
            """
            SELECT d.id AS demo_id, d.map_name, d.map_index, d.demo_filename, d.round_count,
                   d.tickrate, d.player_count, d.size_bytes, dp.team_num,
                   m.id AS match_id, m.event, m.team_a, m.team_b, m.match_date, m.best_of, m.source_url
            FROM demo_players dp
            JOIN demos d ON d.id = dp.demo_id
            JOIN matches m ON m.id = d.match_id
            WHERE dp.steamid = ? AND d.status = 'ready'
            ORDER BY COALESCE(NULLIF(m.match_date, ''), substr(m.uploaded_at, 1, 10)) DESC, d.created_at DESC
            """,
            (steamid,),
        ).fetchall()
    finally:
        conn.close()
    configs = load_map_configs()
    demos = []
    for item in demos_rows:
        demos.append(
            {
                "demo_id": item["demo_id"],
                "map_name": item["map_name"],
                "map_display": _map_display(item["map_name"], configs),
                "match_id": item["match_id"],
                "event": item["event"] or "",
                "team_a": item["team_a"] or "",
                "team_b": item["team_b"] or "",
                "match_date": item["match_date"] or "",
                "best_of": item["best_of"] or "",
                "source_url": item["source_url"] or "",
                "round_count": int(item["round_count"] or 0),
                "tickrate": int(item["tickrate"] or 0),
                "player_count": int(item["player_count"] or 0),
                "team_num": int(item["team_num"] or 0),
                "demo_filename": item["demo_filename"] or "",
            }
        )
    return {"steamid": row["steamid"], "name": row["name"], "demos": demos}


def get_demo(demo_id: str) -> dict[str, Any]:
    ensure_library()
    if not ID_RE.fullmatch(demo_id or ""):
        raise LibraryError("demo 标识不合法。", code="bad_demo_id", status=404)
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM demos WHERE id = ?", (demo_id,)).fetchone()
        if row is None:
            raise LibraryError("找不到这个素材。", code="demo_not_found", status=404)
        match = conn.execute("SELECT * FROM matches WHERE id = ?", (row["match_id"],)).fetchone()
    finally:
        conn.close()
    if row["status"] != "ready":
        return {
            "demo_id": demo_id,
            "status": row["status"],
            "parse_error": row["parse_error"] or "",
            "map_name": row["map_name"],
            "map_display": _map_display(row["map_name"]),
            "round_count": int(row["round_count"] or 0),
        }
    manifest_path = DEMOS_DIR / demo_id / "analysis" / "manifest.json"
    if not manifest_path.exists():
        raise LibraryError("解析缓存缺失，请删除后重新导入。", code="cache_missing", status=404)
    manifest = _read_json(manifest_path)
    manifest["status"] = "ready"
    manifest["job_id"] = demo_id
    manifest["demo_id"] = demo_id
    manifest["source"] = "library"
    manifest["filename"] = row["demo_filename"]
    manifest["demo_filename"] = row["demo_filename"]
    manifest["library"] = {
        "match_id": row["match_id"],
        "event": (match["event"] if match else "") or "",
        "team_a": (match["team_a"] if match else "") or "",
        "team_b": (match["team_b"] if match else "") or "",
        "match_date": (match["match_date"] if match else "") or "",
        "best_of": (match["best_of"] if match else "") or "",
        "source_url": (match["source_url"] if match else "") or "",
        "map_name": row["map_name"],
        "map_display": _map_display(row["map_name"]),
    }
    return manifest


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _cleanup_orphan_players(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        DELETE FROM players
        WHERE steamid NOT IN (SELECT DISTINCT steamid FROM demo_players)
        """
    )


def delete_demo(demo_id: str, delete_match_if_empty: bool = False) -> dict[str, Any]:
    ensure_library()
    if not ID_RE.fullmatch(demo_id or ""):
        raise LibraryError("demo 标识不合法。", code="bad_demo_id", status=404)
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM demos WHERE id = ?", (demo_id,)).fetchone()
        if row is None:
            raise LibraryError("找不到这个素材。", code="demo_not_found", status=404)
        match_id = row["match_id"]
        map_index = int(row["map_index"])
        map_name = row["map_name"]
        folder = DEMOS_DIR / demo_id
        released = _dir_size(folder)
        shutil.rmtree(folder, ignore_errors=True)
        conn.execute("BEGIN")
        conn.execute("DELETE FROM demo_players WHERE demo_id = ?", (demo_id,))
        conn.execute("DELETE FROM demos WHERE id = ?", (demo_id,))
        remaining = conn.execute("SELECT COUNT(*) FROM demos WHERE match_id = ?", (match_id,)).fetchone()[0]
        supported = 1 if get_map_config(map_name) is not None else 0
        conn.execute(
            "UPDATE match_maps SET demo_id = NULL, status = ? WHERE match_id = ? AND map_index = ?",
            ("not_imported" if supported else "unsupported", match_id, map_index),
        )
        match_deleted = False
        if remaining == 0 and delete_match_if_empty:
            for other in conn.execute("SELECT id FROM demos WHERE match_id = ?", (match_id,)).fetchall():
                other_dir = DEMOS_DIR / other["id"]
                released += _dir_size(other_dir)
                shutil.rmtree(other_dir, ignore_errors=True)
            conn.execute("DELETE FROM demo_players WHERE demo_id IN (SELECT id FROM demos WHERE match_id = ?)", (match_id,))
            conn.execute("DELETE FROM demos WHERE match_id = ?", (match_id,))
            conn.execute("DELETE FROM match_maps WHERE match_id = ?", (match_id,))
            conn.execute("DELETE FROM matches WHERE id = ?", (match_id,))
            match_deleted = True
        _cleanup_orphan_players(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {
        "ok": True,
        "released_bytes": released,
        "match_id": match_id,
        "match_empty": remaining == 0,
        "match_deleted": match_deleted,
    }


def delete_match(match_id: str) -> dict[str, Any]:
    ensure_library()
    if not ID_RE.fullmatch(match_id or ""):
        raise LibraryError("比赛标识不合法。", code="bad_match_id", status=404)
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if row is None:
            raise LibraryError("找不到这场比赛。", code="match_not_found", status=404)
        demo_rows = conn.execute("SELECT id FROM demos WHERE match_id = ?", (match_id,)).fetchall()
        released = 0
        for demo in demo_rows:
            folder = DEMOS_DIR / demo["id"]
            released += _dir_size(folder)
            shutil.rmtree(folder, ignore_errors=True)
        conn.execute("BEGIN")
        conn.execute("DELETE FROM match_maps WHERE match_id = ?", (match_id,))
        conn.execute("DELETE FROM demo_players WHERE demo_id IN (SELECT id FROM demos WHERE match_id = ?)", (match_id,))
        conn.execute("DELETE FROM demos WHERE match_id = ?", (match_id,))
        conn.execute("DELETE FROM matches WHERE id = ?", (match_id,))
        _cleanup_orphan_players(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"ok": True, "released_bytes": released, "match_id": match_id}