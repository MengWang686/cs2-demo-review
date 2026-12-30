"""Local Flask server for the CS2 demo 2D viewer."""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import demoparser2
from flask import Flask, jsonify, render_template, request, send_file, send_from_directory

import library_store
from demo_analysis import analyze_demo, get_map_config, load_map_configs, normalize_map_name
from library_store import LibraryError

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
CACHE_DIR = DATA_DIR / "cache"
MAPS_DIR = APP_DIR / "assets" / "maps"

MAX_UPLOAD_MB = library_store.MAX_ARCHIVE_MB
MAX_DEMO_UNCOMPRESSED_MB = library_store.MAX_DEMO_MB
MAX_DEMO_BYTES = MAX_DEMO_UNCOMPRESSED_MB * 1024 * 1024
ZIP_COPY_CHUNK = 1024 * 1024
JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")
SCHEMA_VERSION = 4

app = Flask(
    __name__,
    static_folder=str(APP_DIR / "static"),
    template_folder=str(APP_DIR / "templates"),
)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
app.config["JSON_AS_ASCII"] = False
app.json.ensure_ascii = False


def ensure_dirs() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _valid_job_id(job_id: str) -> bool:
    return bool(JOB_ID_RE.fullmatch(job_id or ""))


def _job_dir(job_id: str) -> Path:
    return UPLOAD_DIR / job_id


def _cache_dir(job_id: str) -> Path:
    job_cache = CACHE_DIR / job_id
    if job_cache.exists():
        return job_cache
    library_cache = library_store.DEMOS_DIR / job_id / "analysis"
    if library_cache.exists():
        return library_cache
    return job_cache


def _load_job(job_id: str) -> dict[str, Any] | None:
    if not _valid_job_id(job_id):
        return None
    meta_path = _job_dir(job_id) / "job.json"
    if not meta_path.exists():
        return None
    try:
        return _read_json(meta_path)
    except Exception:
        return None


def _error(message: str, status: int = 400, code: str | None = None, detail: str | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    if detail:
        payload["detail"] = detail
    return jsonify(payload), status


def _library_error(exc: LibraryError):
    return _error(exc.message, exc.status, exc.code, exc.detail)


class UploadError(Exception):
    pass


def _zip_demo_candidates(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    candidates: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        parts = [part for part in name.split("/") if part]
        if not parts:
            continue
        if "__MACOSX" in parts or parts[-1].startswith("._"):
            continue
        if not parts[-1].lower().endswith(".dem"):
            continue
        candidates.append(info)
    return candidates


def _extract_demo_from_zip(zip_path: Path, dest: Path) -> tuple[int, str, int]:
    if not zipfile.is_zipfile(zip_path):
        raise UploadError("这个文件不是有效的 ZIP 压缩包（如果是未压缩的 demo，请直接上传 .dem）")
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            candidates = _zip_demo_candidates(zf)
            if not candidates:
                raise UploadError("ZIP 压缩包里没有找到 .dem 文件")
            candidates.sort(key=lambda item: int(item.file_size or 0), reverse=True)
            info = candidates[0]
            demo_name = info.filename.replace("\\", "/").rstrip("/").split("/")[-1]
            declared_size = int(info.file_size or 0)
            if declared_size > MAX_DEMO_BYTES:
                raise UploadError(f"ZIP 内的 demo 解压后过大，上限为 {MAX_DEMO_UNCOMPRESSED_MB} MB")
            if info.flag_bits & 0x1:
                raise UploadError("ZIP 已加密，暂不支持带密码的压缩包")
            total = 0
            try:
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    while True:
                        chunk = src.read(ZIP_COPY_CHUNK)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_DEMO_BYTES:
                            raise UploadError(f"ZIP 内的 demo 解压后过大，上限为 {MAX_DEMO_UNCOMPRESSED_MB} MB")
                        out.write(chunk)
            except UploadError:
                raise
            except RuntimeError as exc:
                raise UploadError("ZIP 已加密或无法读取，暂不支持") from exc
            except NotImplementedError as exc:
                raise UploadError("ZIP 使用了不支持的压缩方式") from exc
            return total, demo_name, len(candidates)
    except UploadError:
        raise
    except zipfile.BadZipFile as exc:
        raise UploadError("ZIP 压缩包已损坏或格式不支持") from exc
    except OSError as exc:
        raise UploadError(f"ZIP 读取失败：{type(exc).__name__}") from exc


@app.get("/")
def index():
    maps = load_map_configs()
    return render_template(
        "index.html",
        max_upload_mb=MAX_UPLOAD_MB,
        supported_maps=", ".join(sorted(maps.keys())),
    )


@app.get("/library")
def library_page():
    maps = load_map_configs()
    return render_template(
        "library.html",
        max_archive_mb=library_store.MAX_ARCHIVE_MB,
        max_demo_mb=library_store.MAX_DEMO_MB,
        supported_maps=", ".join(sorted(maps.keys())),
    )


@app.get("/api/health")
def health():
    return jsonify(
        {
            "ok": True,
            "service": "cs2-demo-2d-viewer",
            "schema_version": SCHEMA_VERSION,
            "maps": sorted(load_map_configs().keys()),
            "max_upload_mb": MAX_UPLOAD_MB,
            "max_archive_mb": library_store.MAX_ARCHIVE_MB,
            "max_demo_uncompressed_mb": MAX_DEMO_UNCOMPRESSED_MB,
            "library": True,
        }
    )


@app.post("/api/upload")
def upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        return _error("没有收到文件")

    original_name = Path(file.filename).name
    lower_name = original_name.lower()
    is_zip = lower_name.endswith(".zip")
    if not (is_zip or lower_name.endswith(".dem")):
        return _error("只支持 .dem 或 .zip 文件（CS2 demo）")

    job_id = uuid.uuid4().hex[:12]
    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=False)
    temp_path = job_dir / "upload.tmp"
    dest = job_dir / "source.dem"

    try:
        file.save(temp_path)
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        return _error(f"文件保存失败：{type(exc).__name__}", 500)

    upload_size = temp_path.stat().st_size
    if upload_size == 0:
        shutil.rmtree(job_dir, ignore_errors=True)
        return _error("文件为空")

    archive_demo_count = 1
    demo_filename = original_name
    try:
        if is_zip:
            size, demo_filename, archive_demo_count = _extract_demo_from_zip(temp_path, dest)
            temp_path.unlink(missing_ok=True)
        else:
            temp_path.replace(dest)
            size = upload_size
    except UploadError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        return _error(str(exc))
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        return _error(f"文件处理失败：{type(exc).__name__}", 500)

    if size == 0:
        shutil.rmtree(job_dir, ignore_errors=True)
        return _error("ZIP 里的 .dem 是空文件" if is_zip else "文件为空")

    try:
        header = demoparser2.DemoParser(str(dest)).parse_header()
        map_name = normalize_map_name(header.get("map_name") or "")
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        if is_zip:
            return _error(f"无法读取 ZIP 内的 demo，请确认压缩包里是 CS2 的 .dem 文件（{type(exc).__name__}）")
        return _error(f"无法读取 demo，请确认这是 CS2 的 .dem 文件（{type(exc).__name__}）")

    map_cfg = get_map_config(map_name)
    meta = {
        "job_id": job_id,
        "original_filename": original_name,
        "demo_filename": demo_filename,
        "archive": is_zip,
        "archive_demo_count": archive_demo_count if is_zip else 1,
        "size": size,
        "upload_size": upload_size,
        "map": map_name,
        "supported": map_cfg is not None,
        "map_display_name": (map_cfg or {}).get("display_name", ""),
        "server_name": str(header.get("server_name") or ""),
        "client_name": str(header.get("client_name") or ""),
        "demo_version_name": str(header.get("demo_version_name") or ""),
        "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    _write_json(job_dir / "job.json", meta)
    return jsonify(meta)


@app.post("/api/analyze")
def analyze():
    body = request.get_json(silent=True) or {}
    job_id = str(body.get("job_id") or "")
    if not _valid_job_id(job_id):
        return _error("job_id 不合法")

    features = body.get("features") or {}
    if isinstance(features, dict):
        map2d = features.get("map2d") or {}
        if not map2d.get("enabled", True):
            return _error("至少需要选择「2D 地图态势」")
        if (features.get("voice") or {}).get("enabled"):
            return _error("当前版本暂不支持语音解析")
        if (features.get("pov3d") or {}).get("enabled"):
            return _error("当前版本暂不支持 3D / 第一人称视图")

    job = _load_job(job_id)
    if job is None:
        return _error("找不到这个上传任务，请重新上传", 404)
    if not job.get("supported"):
        return _error(f"地图 {job.get('map') or '未知'} 尚未配置，当前仅支持 de_dust2")

    cache_dir = _cache_dir(job_id)
    manifest_path = cache_dir / "manifest.json"
    force = bool(body.get("force"))
    if manifest_path.exists() and not force:
        try:
            cached = _read_json(manifest_path)
            if cached.get("schema_version") == SCHEMA_VERSION:
                return jsonify(cached)
        except Exception:
            pass

    source_path = _job_dir(job_id) / "source.dem"
    if not source_path.exists():
        return _error("源 demo 文件不存在，请重新上传", 404)

    try:
        manifest, rounds = analyze_demo(source_path, job.get("map"))
    except Exception as exc:
        app.logger.exception("analyze failed for %s", job_id)
        return _error(f"解析失败：{exc}", 500)

    if not rounds:
        return _error("没有解析到回合数据", 500)

    cache_dir.mkdir(parents=True, exist_ok=True)
    for old in cache_dir.glob("round_*.json"):
        old.unlink()

    manifest["job_id"] = job_id
    manifest["filename"] = job.get("original_filename") or source_path.name
    manifest["demo_filename"] = job.get("demo_filename") or source_path.name
    manifest["archive"] = bool(job.get("archive"))
    manifest["archive_demo_count"] = int(job.get("archive_demo_count") or 1)
    manifest["upload_size"] = job.get("upload_size") or job.get("size")
    manifest["file_size"] = job.get("size")
    manifest["supported"] = True
    manifest["server_name"] = job.get("server_name") or manifest.get("server_name", "")
    manifest["client_name"] = job.get("client_name") or manifest.get("client_name", "")

    for round_no, payload in rounds.items():
        _write_json(cache_dir / f"round_{int(round_no):02d}.json", payload)
    _write_json(manifest_path, manifest)
    return jsonify(manifest)


@app.get("/api/job/<job_id>")
def job_info(job_id: str):
    if not _valid_job_id(job_id):
        return _error("job_id 不合法", 404)
    manifest_path = _cache_dir(job_id) / "manifest.json"
    if manifest_path.exists():
        try:
            return jsonify(_read_json(manifest_path))
        except Exception:
            return _error("缓存读取失败", 500)
    job = _load_job(job_id)
    if job is None:
        try:
            return jsonify(library_store.get_demo(job_id))
        except LibraryError as exc:
            return _library_error(exc)
    return jsonify({**job, "analyzed": False})


@app.get("/api/round/<job_id>/<int:round_no>")
def round_data(job_id: str, round_no: int):
    if not _valid_job_id(job_id):
        return _error("job_id 不合法", 404)
    path = _cache_dir(job_id) / f"round_{round_no:02d}.json"
    if not path.exists():
        return _error("这一回合尚未解析或不存在", 404)
    return send_file(path, mimetype="application/json", max_age=0, conditional=True)


@app.get("/api/library")
def library_list():
    try:
        return jsonify(library_store.get_library())
    except LibraryError as exc:
        return _library_error(exc)
    except Exception as exc:
        app.logger.exception("library list failed")
        return _error(f"素材库读取失败：{type(exc).__name__}", 500)


@app.post("/api/library/archive/upload")
def library_archive_upload():
    file = request.files.get("file")
    if file is None or not file.filename:
        return _error("没有收到文件")
    try:
        return jsonify(library_store.create_archive_upload(file))
    except LibraryError as exc:
        return _library_error(exc)
    except Exception as exc:
        app.logger.exception("library archive upload failed")
        return _error(f"压缩包读取失败：{type(exc).__name__}", 500, detail=str(exc))


@app.delete("/api/library/archive/<token>")
def library_archive_discard(token: str):
    try:
        library_store.discard_upload(token)
        return jsonify({"ok": True})
    except LibraryError as exc:
        return _library_error(exc)


@app.post("/api/library/import")
def library_import():
    body = request.get_json(silent=True) or {}
    token = str(body.get("token") or "")
    demo_index = body.get("demo_index")
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    try:
        return jsonify(library_store.start_import(token, demo_index, meta))
    except LibraryError as exc:
        return _library_error(exc)
    except Exception as exc:
        app.logger.exception("library import failed")
        return _error(f"导入失败：{type(exc).__name__}", 500, detail=str(exc))


@app.get("/api/library/demos/<demo_id>")
def library_demo(demo_id: str):
    try:
        return jsonify(library_store.get_demo(demo_id))
    except LibraryError as exc:
        return _library_error(exc)


@app.delete("/api/library/demos/<demo_id>")
def library_demo_delete(demo_id: str):
    delete_match = request.args.get("delete_match_if_empty", "").lower() in ("1", "true", "yes")
    try:
        return jsonify(library_store.delete_demo(demo_id, delete_match_if_empty=delete_match))
    except LibraryError as exc:
        return _library_error(exc)
    except Exception as exc:
        app.logger.exception("library demo delete failed")
        return _error(f"删除失败：{type(exc).__name__}", 500)


@app.delete("/api/library/matches/<match_id>")
def library_match_delete(match_id: str):
    try:
        return jsonify(library_store.delete_match(match_id))
    except LibraryError as exc:
        return _library_error(exc)
    except Exception as exc:
        app.logger.exception("library match delete failed")
        return _error(f"删除失败：{type(exc).__name__}", 500)


@app.get("/api/library/players/<steamid>")
def library_player(steamid: str):
    try:
        return jsonify(library_store.get_player(steamid))
    except LibraryError as exc:
        return _library_error(exc)


@app.get("/assets/maps/<path:filename>")
def map_asset(filename: str):
    return send_from_directory(MAPS_DIR, filename, conditional=True)


@app.errorhandler(413)
def too_large(_error_obj):
    return jsonify({"error": f"文件过大，当前上限为 {MAX_UPLOAD_MB} MB"}), 413


@app.errorhandler(404)
def not_found(error_obj):
    if request.path.startswith("/api/"):
        return jsonify({"error": "接口或资源不存在"}), 404
    return error_obj


if __name__ == "__main__":
    ensure_dirs()
    library_store.ensure_library()
    host = os.environ.get("CS2_HOST", "127.0.0.1")
    port = int(os.environ.get("CS2_PORT", "5000"))
    print(f"CS2 Demo 2D 复盘本地服务: http://{host}:{port}")
    print("按 Ctrl+C 停止")
    app.run(host=host, port=port, debug=False, threaded=True)