"""mTorrent — локальный торрент-клиент без рекламы.

Запуск: start.bat
Интерфейс открывается в отдельном окне. Остановка — кнопка «Выход»
или закрытие этого окна.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def is_bundled() -> bool:
    return is_frozen() or os.environ.get("MTORRENT_BUNDLED") == "1"


def _home_dir() -> Path:
    if is_bundled():
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "mTorrent"
    return Path(__file__).resolve().parent


def _public_dir(home: Path) -> Path:
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass) / "public"
    return Path(__file__).resolve().parent / "public"


def default_download_dir() -> str:
    if is_bundled():
        downloads = Path.home() / "Downloads"
        if downloads.is_dir():
            return str(downloads)
    return str(ROOT / "Downloads")


ROOT = _home_dir()
PUBLIC = _public_dir(ROOT)
DATA = ROOT / "data"
BIN = ROOT / "bin"

ARIA2_FALLBACK = (
    "https://github.com/aria2/aria2/releases/download/release-1.37.0/"
    "aria2-1.37.0-win-64bit-build1.zip"
)

FULL_KEYS = [
    "gid", "status", "totalLength", "completedLength", "uploadLength",
    "downloadSpeed", "uploadSpeed", "infoHash", "numSeeders", "seeder",
    "pieceLength", "numPieces", "connections", "errorCode", "errorMessage",
    "dir", "bittorrent", "followedBy", "following",
    "verifiedLength", "verifyIntegrityPending",
]

AZ_CLIENTS = {
    "A2": "aria2", "AG": "Ares", "AR": "Arctic", "AV": "Avicora", "AZ": "Vuze",
    "BC": "BitComet", "BF": "Bitflu", "BG": "BTG", "BR": "BitRocket", "BT": "BitTorrent",
    "DE": "Deluge", "DP": "Propagate", "EB": "EBit", "FT": "FoxTorrent", "FW": "FrostWire",
    "GS": "GSTorrent", "HL": "Halite", "HN": "Hydranode", "KG": "KGet", "KT": "KTorrent",
    "LT": "libtorrent", "lt": "libtorrent", "LW": "LimeWire", "MO": "MonoTorrent",
    "MP": "MooPolice", "MR": "Miro", "MT": "Moonlight", "NX": "Net Transport",
    "PI": "PicoTorrent", "QD": "QQDownload", "QT": "Qt", "RT": "Retriever",
    "SB": "Swiftbit", "SD": "Thunder", "SS": "SwarmScope", "ST": "SymTorrent",
    "SZ": "Shareaza", "TN": "TorrentNet", "TR": "Transmission", "TS": "Torrentstorm",
    "TT": "TuoTu", "UL": "uLeecher", "UT": "µTorrent", "UW": "µTorrent Web",
    "VG": "Vagaa", "WD": "WebTorrent", "WT": "BitLet", "WW": "WebTorrent",
    "XL": "Xunlei", "XT": "XanTorrent", "XX": "Xtorrent", "qB": "qBittorrent",
    "FD": "Free Download Manager", "MG": "MediaGet",
}

lib: dict = {}
lock = threading.RLock()
library_dirty = False
last_library_save = 0.0
_summary_keys = list(FULL_KEYS)
SECRET = ""
RPC_PORT = 0
ENGINE_VERSION = ""
aria_proc = None
httpd = None
running = True
_stopped = False
_stop_lock = threading.Lock()
_console_handler = None


class EngineError(Exception):
    pass


class ApiError(Exception):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def log(message) -> None:
    line = time.strftime("%H:%M:%S ") + str(message)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with open(DATA / "app.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
            ctypes.windll.kernel32.SetConsoleTitleW("mTorrent")
        except Exception:
            pass


def as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def is_true(value) -> bool:
    return value is True or value == 1 or value == "true" or value == "1"


def tail_text(path: Path, limit: int = 30) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return ""
    return "\n".join(lines[-limit:])


def validate_download_path(path: str, empty_message: str = "Укажите папку") -> str:
    if not path or not str(path).strip():
        raise ApiError(empty_message)
    path = os.path.abspath(os.path.normpath(str(path).strip().strip('"')))
    _drive, tail = os.path.splitdrive(path)
    if not tail or tail in ("\\", "/"):
        raise ApiError("Выберите отдельную папку, а не весь диск")
    if os.path.isfile(path):
        raise ApiError("Нужна папка, а не файл")
    if os.path.normcase(path) == os.path.normcase(str(ROOT)):
        raise ApiError("Нельзя складывать загрузки в папку самой программы")
    for forbidden in (BIN, DATA, PUBLIC):
        fr = os.path.normcase(os.path.abspath(forbidden))
        try:
            if os.path.normcase(os.path.commonpath([fr, path])) == fr:
                raise ApiError("Выберите папку вне служебных файлов программы")
        except ValueError:
            continue
    os.makedirs(path, exist_ok=True)
    return path


def load_library() -> None:
    global lib
    lib = {
        "downloadPath": default_download_dir(),
        "torrentPath": "",
        "downLimitKB": 0,
        "upLimitKB": 0,
        "added": {},
        "names": {},
        "magnets": {},
        "traffic": {},
        "torrentFiles": {},
        "captions": {},
        "forced": {},
    }
    path = DATA / "library.json"
    saved = None
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log(f"library.json повреждён: {exc}")
    if isinstance(saved, dict):
        if isinstance(saved.get("downloadPath"), str) and saved["downloadPath"].strip():
            lib["downloadPath"] = saved["downloadPath"]
        if isinstance(saved.get("torrentPath"), str) and saved["torrentPath"].strip():
            lib["torrentPath"] = saved["torrentPath"]
        for key in ("downLimitKB", "upLimitKB"):
            if isinstance(saved.get(key), int) and saved[key] >= 0:
                lib[key] = saved[key]
        for key in ("added", "names", "magnets", "traffic", "torrentFiles", "captions", "forced"):
            if isinstance(saved.get(key), dict):
                lib[key] = saved[key]
    try:
        lib["downloadPath"] = validate_download_path(lib["downloadPath"], "Укажите папку для файлов")
    except Exception as exc:
        log(f"папка загрузок сброшена ({exc})")
        lib["downloadPath"] = validate_download_path(default_download_dir(), "Укажите папку для файлов")
    if not lib["torrentPath"]:
        legacy = os.path.join(lib["downloadPath"], "trnts")
        lib["torrentPath"] = legacy if os.path.isdir(legacy) else os.path.join(lib["downloadPath"], "torrents")
    try:
        lib["torrentPath"] = validate_download_path(lib["torrentPath"], "Укажите папку для файлов .torrent")
    except Exception as exc:
        log(f"папка .torrent сброшена ({exc})")
        lib["torrentPath"] = validate_download_path(
            os.path.join(lib["downloadPath"], "torrents"),
            "Укажите папку для файлов .torrent",
        )


def save_library(force: bool = False) -> None:
    global library_dirty, last_library_save
    with lock:
        if not library_dirty and not force:
            return
        DATA.mkdir(parents=True, exist_ok=True)
        payload = {
            "downloadPath": lib.get("downloadPath"),
            "torrentPath": lib.get("torrentPath"),
            "downLimitKB": int(lib.get("downLimitKB") or 0),
            "upLimitKB": int(lib.get("upLimitKB") or 0),
            "added": lib.get("added") or {},
            "names": lib.get("names") or {},
            "magnets": lib.get("magnets") or {},
            "traffic": lib.get("traffic") or {},
            "torrentFiles": lib.get("torrentFiles") or {},
            "captions": lib.get("captions") or {},
            "forced": lib.get("forced") or {},
        }
        tmp = DATA / "library.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, DATA / "library.json")
        library_dirty = False
        last_library_save = time.time()


def maybe_save() -> None:
    if library_dirty and time.time() - last_library_save > 8:
        save_library()


def remember(gid: str, info_hash: str, name: str | None = None, magnet: str | None = None) -> None:
    global library_dirty
    now = time.time()
    with lock:
        if gid and gid not in lib["added"]:
            lib["added"][gid] = now
            library_dirty = True
        if info_hash and info_hash not in lib["added"]:
            lib["added"][info_hash] = lib["added"].get(gid, now)
            library_dirty = True
        if name:
            for key in (gid, info_hash):
                if key and lib["names"].get(key) != name:
                    lib["names"][key] = name
                    library_dirty = True
        if magnet:
            for key in (info_hash, gid):
                if key and not lib["magnets"].get(key):
                    lib["magnets"][key] = magnet
                    library_dirty = True


def forget(gid: str, info_hash: str) -> None:
    global library_dirty
    with lock:
        for key in (gid, info_hash):
            if not key:
                continue
            for bucket in (lib["added"], lib["names"], lib["magnets"], lib["traffic"], lib.get("captions") or {}, lib.get("forced") or {}):
                if key in bucket:
                    bucket.pop(key, None)
                    library_dirty = True


def set_caption(gid: str, info_hash: str, caption: str) -> None:
    global library_dirty
    caption = (caption or "").strip()
    if not caption:
        return
    with lock:
        lib.setdefault("captions", {})
        for key in (info_hash, gid):
            if key and lib["captions"].get(key) != caption:
                lib["captions"][key] = caption
                library_dirty = True


def stored_caption(gid: str, info_hash: str) -> str:
    with lock:
        captions = lib.get("captions") or {}
        if info_hash and captions.get(info_hash):
            return captions[info_hash]
        if gid and captions.get(gid):
            return captions[gid]
    return ""


def mark_focus(gid: str) -> None:
    if not gid:
        return
    lib["focusRequest"] = gid
    lib["focusAt"] = time.time()


def file_title(filename: str) -> str:
    return os.path.splitext(os.path.basename(filename or ""))[0].strip()


def stored_name(gid: str, info_hash: str) -> str:
    with lock:
        if info_hash and lib["names"].get(info_hash):
            return lib["names"][info_hash]
        return lib["names"].get(gid) or ""


def stored_magnet(gid: str, info_hash: str) -> str:
    with lock:
        if info_hash and lib["magnets"].get(info_hash):
            return lib["magnets"][info_hash]
        return lib["magnets"].get(gid) or ""


def lookup_added(gid: str, info_hash: str) -> float:
    with lock:
        if info_hash and info_hash in lib["added"]:
            return float(lib["added"][info_hash])
        if gid in lib["added"]:
            return float(lib["added"][gid])
    return time.time()


def note_upload(gid: str, info_hash: str, session_up: int) -> int:
    global library_dirty
    session_up = max(0, int(session_up))
    with lock:
        if info_hash and info_hash not in lib["traffic"] and isinstance(lib["traffic"].get(gid), dict):
            lib["traffic"][info_hash] = dict(lib["traffic"][gid])
            library_dirty = True
        key = info_hash or gid
        if not key:
            return session_up
        slot = lib["traffic"].get(key)
        if not isinstance(slot, dict) or "base" not in slot or "last" not in slot:
            lib["traffic"][key] = {"base": 0, "last": session_up}
            library_dirty = True
            return session_up
        last = int(slot["last"])
        base = int(slot["base"])
        if session_up < last:
            slot["base"] = base + last
            slot["last"] = session_up
            library_dirty = True
            base = slot["base"]
        elif session_up != last:
            slot["last"] = session_up
            library_dirty = True
        return int(slot["base"]) + session_up


def _bdec(data: bytes, index: int):
    if index >= len(data):
        raise ValueError("bencode")
    token = data[index:index + 1]
    if token == b"i":
        end = data.index(b"e", index)
        return int(data[index + 1:end]), end + 1
    if token == b"l":
        index += 1
        items = []
        while data[index:index + 1] != b"e":
            value, index = _bdec(data, index)
            items.append(value)
        return items, index + 1
    if token == b"d":
        index += 1
        items = []
        while data[index:index + 1] != b"e":
            key, index = _bdec(data, index)
            start = index
            value, index = _bdec(data, index)
            items.append((key, value, start, index))
        return items, index + 1
    if token.isdigit():
        colon = data.index(b":", index)
        size = int(data[index:colon])
        start = colon + 1
        return data[start:start + size], start + size
    raise ValueError("bencode")


def torrent_infohash(raw: bytes) -> str:
    try:
        items, _end = _bdec(raw, 0)
    except Exception:
        return ""
    if not isinstance(items, list):
        return ""
    for key, _value, start, end in items:
        if key == b"info":
            return hashlib.sha1(raw[start:end]).hexdigest()
    return ""


def torrent_name_hint(raw: bytes) -> str:
    try:
        items, _end = _bdec(raw, 0)
    except Exception:
        return ""
    if not isinstance(items, list):
        return ""
    for key, value, _start, _end in items:
        if key == b"info" and isinstance(value, list):
            for sub_key, sub_value, _s, _e in value:
                if sub_key == b"name" and isinstance(sub_value, bytes):
                    return sub_value.decode("utf-8", errors="replace")
    return ""


def magnet_infohash(magnet: str) -> str:
    match = re.search(r"urn:btih:([a-zA-Z0-9]+)", magnet, re.I)
    if not match:
        return ""
    token = match.group(1)
    if re.fullmatch(r"[a-fA-F0-9]{40}", token):
        return token.lower()
    if re.fullmatch(r"[a-zA-Z2-7]{32}", token):
        try:
            return base64.b32decode(token.upper()).hex()
        except Exception:
            return ""
    return ""


def magnet_display_name(magnet: str) -> str:
    query = urllib.parse.parse_qs(urllib.parse.urlparse(magnet).query)
    return ((query.get("dn") or [""])[0] or "").strip()


def make_magnet(info_hash: str, name: str, trackers: list[str]) -> str:
    parts = [f"xt=urn:btih:{info_hash}"]
    if name:
        parts.append("dn=" + urllib.parse.quote(name))
    for tracker in trackers[:30]:
        parts.append("tr=" + urllib.parse.quote(tracker, safe=""))
    return "magnet:?" + "&".join(parts)


def tracker_list(bt: dict) -> list[str]:
    found = []
    raw = bt.get("announceList") or []
    if isinstance(raw, list):
        for tier in raw:
            if isinstance(tier, list):
                for url in tier:
                    if isinstance(url, str) and url:
                        found.append(url)
            elif isinstance(tier, str) and tier:
                found.append(tier)
    if not found and isinstance(bt.get("announce"), str):
        found.append(bt["announce"])
    unique = []
    seen = set()
    for url in found:
        if url not in seen:
            seen.add(url)
            unique.append(url)
    return unique


def human_engine_error(message: str) -> str:
    text = (message or "").lower()
    if "already" in text:
        return "Эта раздача уже есть в списке"
    if "unrecognized" in text or "failed to parse" in text or "bencode" in text or "not a torrent" in text:
        return "Не удалось прочитать торрент или ссылку"
    if "no uri" in text:
        return "Пустая ссылка"
    return message or "Ошибка движка"


def summary_keys() -> list[str]:
    return list(_summary_keys)


def rpc(method: str, params=None, timeout: float = 8):
    if not SECRET:
        raise EngineError("движок не запущен")
    payload = {
        "jsonrpc": "2.0",
        "id": "mt",
        "method": method,
        "params": [f"token:{SECRET}", *(params or [])],
    }
    req = urllib.request.Request(
        f"http://127.0.0.1:{RPC_PORT}/jsonrpc",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise EngineError(str(exc)) from exc
    if isinstance(body, dict) and body.get("error"):
        err = body["error"]
        message = err.get("message") if isinstance(err, dict) else str(err)
        raise EngineError(message or "ошибка aria2")
    return body.get("result") if isinstance(body, dict) else None


def _fetch(method: str, prefix: list):
    global _summary_keys
    try:
        return rpc(method, prefix + [_summary_keys]) or []
    except EngineError as exc:
        message = str(exc).lower()
        reduced = [key for key in _summary_keys if key not in {
            "verifiedLength", "verifyIntegrityPending", "followedBy", "following", "errorCode",
        }]
        if reduced != _summary_keys and any(word in message for word in ("key", "unknown", "no such", "bad")):
            log("часть полей aria2 недоступна, продолжаю без них")
            _summary_keys = reduced
            return rpc(method, prefix + [_summary_keys]) or []
        raise


def fetch_all() -> list:
    active = _fetch("aria2.tellActive", [])
    waiting = _fetch("aria2.tellWaiting", [0, 500])
    stopped = _fetch("aria2.tellStopped", [0, 500])
    return list(active) + list(waiting) + list(stopped)


def tell(gid: str, keys: list[str]) -> dict:
    try:
        result = rpc("aria2.tellStatus", [gid, keys])
    except EngineError as exc:
        if "not found" in str(exc).lower():
            raise ApiError("Раздача не найдена", 404) from exc
        raise
    if not isinstance(result, dict):
        raise ApiError("Раздача не найдена", 404)
    return result


def classify(st: dict):
    status = st.get("status") or ""
    total = as_int(st.get("totalLength"))
    done = as_int(st.get("completedLength"))
    down = as_int(st.get("downloadSpeed"))
    conns = as_int(st.get("connections"))
    progress = (done * 100 / total) if total else 0.0
    complete = total > 0 and done >= total
    seeder = is_true(st.get("seeder")) or complete
    if status == "error":
        err = (st.get("errorMessage") or "").strip()
        label = f"Ошибка: {err}" if err else "Ошибка"
        return "error", label[:300], progress
    if is_true(st.get("verifyIntegrityPending")):
        label = f"Проверка {progress:.1f}%" if total else "Проверка"
        return "check", label, progress
    if status == "waiting":
        return "queue", ("В очереди раздачи" if seeder else "В очереди"), progress
    if status == "paused":
        if complete:
            return "paused", "Приостановлено", progress
        return "paused", f"Пауза {progress:.1f}%", progress
    if status == "complete":
        return "seed", "Готово", 100.0 if total else progress
    if total <= 0:
        return "meta", "Получение метаданных", 0.0
    if seeder:
        if conns <= 0:
            return "seed-idle", "Раздаётся", 100.0
        return "seed", "Раздаётся", 100.0
    if down <= 0 and conns <= 0:
        if progress > 0:
            return "stalled", f"Поиск пиров {progress:.1f}%", progress
        return "stalled", "Поиск пиров", progress
    return "down", f"Скачивается {progress:.1f}%", progress


def display_rel(dirpath: str, name: str, full: str) -> str:
    if not full:
        return ""
    full_norm = os.path.normpath(full)
    base = os.path.normpath(dirpath) if dirpath else ""
    try:
        rel = os.path.relpath(full_norm, base) if base else os.path.basename(full_norm)
    except ValueError:
        rel = os.path.basename(full_norm)
    if rel in (".", ""):
        rel = name or os.path.basename(full_norm)
    parts = rel.split(os.sep)
    if name and parts and parts[0] == name and len(parts) > 1:
        rel = os.sep.join(parts[1:])
    return rel


def disk_completed(path: str, length: int, reported: int) -> int:
    if length > 0 and reported >= length:
        return reported
    if not path or not os.path.isfile(path):
        return reported
    try:
        size = os.path.getsize(path)
    except OSError:
        return reported
    if length > 0:
        size = min(size, length)
    return size if size > reported else reported


def present_files(st: dict) -> list[dict]:
    bt = st.get("bittorrent") if isinstance(st.get("bittorrent"), dict) else {}
    info = bt.get("info") if isinstance(bt.get("info"), dict) else {}
    name = info.get("name") if isinstance(info.get("name"), str) else ""
    gid = st.get("gid") or ""
    info_hash = (st.get("infoHash") or "").lower()
    if not name:
        name = stored_name(gid, info_hash)
    piece = as_int(st.get("pieceLength"))
    files = sorted(st.get("files") or [], key=lambda item: as_int(item.get("index")))
    offset = 0
    rows = []
    for item in files:
        length = as_int(item.get("length"))
        completed = disk_completed(item.get("path") or "", length, as_int(item.get("completedLength")))
        parts = 0
        if piece > 0 and length > 0:
            start = offset // piece
            end = (offset + length - 1) // piece
            parts = end - start + 1
        offset += length
        selected = item.get("selected", True)
        is_selected = True if selected is None else is_true(selected)
        progress = (completed * 100 / length) if length else 0
        rows.append({
            "index": as_int(item.get("index")),
            "path": display_rel(st.get("dir") or "", name, item.get("path") or ""),
            "length": length,
            "completed": completed,
            "progress": round(progress, 1),
            "parts": parts,
            "priority": "норма." if is_selected else "пропуск",
            "selected": is_selected,
        })
    return rows


def peer_client(peer_id: str) -> str:
    if not peer_id:
        return ""
    try:
        raw = urllib.parse.unquote(peer_id)
    except Exception:
        raw = peer_id
    if raw.startswith("-") and len(raw) >= 7:
        code = raw[1:3]
        version = raw[3:7]
        name = AZ_CLIENTS.get(code, code)
        if version.isdigit():
            nums = [str(int(ch)) for ch in version]
            pretty = ".".join(nums[:-1] if nums[-1] == "0" else nums)
            return f"{name} {pretty}"
        return name
    return ""


def present_peers(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        rows.append({
            "ip": str(item.get("ip") or ""),
            "port": as_int(item.get("port")),
            "client": peer_client(str(item.get("peerId") or "")),
            "down": as_int(item.get("downloadSpeed")),
            "up": as_int(item.get("uploadSpeed")),
            "seeder": is_true(item.get("seeder")),
        })
    return rows


def present_torrent(st: dict) -> dict:
    gid = str(st.get("gid") or "")
    info_hash = (st.get("infoHash") or "").lower()
    bt = st.get("bittorrent") if isinstance(st.get("bittorrent"), dict) else {}
    info = bt.get("info") if isinstance(bt.get("info"), dict) else {}
    real_name = info.get("name") if isinstance(info.get("name"), str) else ""
    trackers = tracker_list(bt)
    comment = bt.get("comment") if isinstance(bt.get("comment"), str) else ""
    if len(comment) > 2000:
        comment = comment[:2000]
    created = as_int(bt.get("creationDate"), 0) or None
    total = as_int(st.get("totalLength"))
    done = as_int(st.get("completedLength"))
    session_up = as_int(st.get("uploadLength"))
    down_speed = as_int(st.get("downloadSpeed"))
    up_speed = as_int(st.get("uploadSpeed"))
    seeds = as_int(st.get("numSeeders"))
    conns = as_int(st.get("connections"))
    peers = max(conns - seeds, 0)
    kind, label, progress = classify(st)
    if (lib.get("forced") or {}).get(info_hash):
        label = "[F] " + label
    uploaded = note_upload(gid, info_hash, session_up)
    if done > 0:
        ratio = uploaded / done
    elif uploaded > 0:
        ratio = None
    else:
        ratio = 0.0
    eta = None
    if total > done and down_speed > 0:
        eta = int((total - done) / down_speed)
    if kind in ("down", "stalled", "check") or (progress < 100 and kind in ("paused", "queue", "meta")):
        time_sort = eta if eta is not None else 10 ** 12
    else:
        time_sort = ratio if ratio is not None else 10 ** 12
    remember(gid, info_hash, real_name or None, None)
    if info_hash and real_name and not stored_magnet(gid, info_hash):
        remember(gid, info_hash, None, make_magnet(info_hash, real_name, trackers))
    name = stored_caption(gid, info_hash) or real_name or stored_name(gid, info_hash) or "Получение метаданных…"
    if info_hash and real_name:
        _archive_from_state(info_hash, real_name)
    return {
        "gid": gid,
        "infoHash": info_hash,
        "name": name,
        "total": total,
        "done": done,
        "progress": round(progress, 1),
        "downSpeed": down_speed,
        "upSpeed": up_speed,
        "eta": eta,
        "seeds": seeds,
        "peers": peers,
        "ratio": ratio,
        "uploaded": uploaded,
        "added": lookup_added(gid, info_hash),
        "timeSort": time_sort,
        "kind": kind,
        "label": label,
        "dir": str(st.get("dir") or ""),
        "pieceLength": as_int(st.get("pieceLength")),
        "numPieces": as_int(st.get("numPieces")),
        "connections": conns,
        "comment": comment,
        "created": created,
        "trackers": trackers[:80],
        "magnet": stored_magnet(gid, info_hash),
    }


def _archive_from_state(info_hash: str, name: str) -> None:
    try:
        archive_metadata_torrent(info_hash, name)
    except Exception as exc:
        log("архив .torrent: " + str(exc))


def iter_torrents() -> list[dict]:
    seen = set()
    rows = []
    for st in fetch_all():
        gid = st.get("gid")
        if not gid or gid in seen or st.get("status") == "removed":
            continue
        followed = st.get("followedBy")
        if isinstance(followed, list) and followed and as_int(st.get("totalLength")) == 0:
            continue
        info_hash = st.get("infoHash")
        bt = st.get("bittorrent")
        if bt is None and not info_hash and gid not in lib["added"] and gid not in lib["magnets"]:
            continue
        seen.add(gid)
        rows.append(st)
    return rows


def build_state(focus_gid: str, with_peers: bool) -> dict:
    if aria_proc is not None and aria_proc.poll() is not None:
        raise EngineError("процесс остановился")
    torrents = [present_torrent(st) for st in iter_torrents()]
    focus = None
    if focus_gid and any(item["gid"] == focus_gid for item in torrents):
        detail = tell(focus_gid, summary_keys() + ["files"])
        focus = {"gid": focus_gid, "files": present_files(detail)}
        if with_peers:
            try:
                focus["peers"] = present_peers(rpc("aria2.getPeers", [focus_gid]))
            except EngineError:
                focus["peers"] = []
    stats = rpc("aria2.getGlobalStat") or {}
    maybe_save()
    return {
        "ok": True,
        "engineOk": True,
        "engine": ENGINE_VERSION,
        "downloadPath": lib["downloadPath"],
        "torrentPath": lib.get("torrentPath") or "",
        "limits": {"down": int(lib["downLimitKB"]), "up": int(lib["upLimitKB"])},
        "global": {
            "down": as_int(stats.get("downloadSpeed")),
            "up": as_int(stats.get("uploadSpeed")),
            "active": as_int(stats.get("numActive")),
            "waiting": as_int(stats.get("numWaiting")),
        },
        "focusRequest": lib.get("focusRequest") if time.time() - float(lib.get("focusAt") or 0) < 45 else "",
        "torrents": torrents,
        "focus": focus,
    }


def find_gid_by_hash(info_hash: str):
    if not info_hash:
        return None
    try:
        items = fetch_all()
    except EngineError:
        return None
    for st in items:
        if st.get("status") == "removed":
            continue
        if (st.get("infoHash") or "").lower() == info_hash:
            return str(st.get("gid") or "")
    return None


def need_gid(body: dict) -> str:
    gid = str(body.get("gid") or "")
    if not re.fullmatch(r"[0-9a-fA-F]{1,32}", gid):
        raise ApiError("Не выбрана раздача")
    return gid


def need_index(body: dict) -> int:
    try:
        index = int(body["index"])
    except (KeyError, TypeError, ValueError):
        raise ApiError("Не выбран файл")
    if index < 1 or index > 1_000_000:
        raise ApiError("Не выбран файл")
    return index


def safe_torrent_filename(name: str, info_hash: str) -> str:
    base = os.path.basename(name or "").strip()
    if base.lower().endswith(".torrent"):
        base = base[:-8]
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", base).strip(" .")
    if not base:
        base = info_hash or "torrent"
    if len(base) > 120:
        base = base[:120].rstrip(" .")
    return base + ".torrent"


def inside_dir(path: str, root: str) -> bool:
    if not path or not root:
        return False
    try:
        target = os.path.normcase(os.path.realpath(path))
        base = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([base, target]) == base
    except (ValueError, OSError):
        return False


def place_torrent_file(raw: bytes, info_hash: str, preferred_name: str) -> str:
    global library_dirty
    if not raw or not info_hash:
        return ""
    folder = lib.get("torrentPath") or ""
    if not folder:
        return ""
    os.makedirs(folder, exist_ok=True)
    with lock:
        known = (lib.get("torrentFiles") or {}).get(info_hash) or ""
    if known and os.path.isfile(known) and inside_dir(known, folder):
        return known
    filename = safe_torrent_filename(preferred_name, info_hash)
    dest = os.path.join(folder, filename)
    number = 2
    while os.path.exists(dest):
        try:
            if torrent_infohash(Path(dest).read_bytes()) == info_hash:
                break
        except Exception:
            pass
        stem = filename[:-8]
        dest = os.path.join(folder, f"{stem} ({number}).torrent")
        number += 1
        if number > 50:
            dest = os.path.join(folder, info_hash + ".torrent")
            break
    if not os.path.isfile(dest):
        Path(dest).write_bytes(raw)
    with lock:
        lib.setdefault("torrentFiles", {})[info_hash] = dest
        library_dirty = True
    return dest


def archive_metadata_torrent(info_hash: str, name: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", info_hash or ""):
        return
    known = (lib.get("torrentFiles") or {}).get(info_hash) or ""
    if known and os.path.isfile(known):
        return
    src = os.path.join(lib.get("downloadPath") or "", info_hash + ".torrent")
    if not os.path.isfile(src):
        return
    try:
        raw = Path(src).read_bytes()
        place_torrent_file(raw, info_hash, name or info_hash)
        if os.path.normcase(os.path.abspath(src)) != os.path.normcase(os.path.abspath((lib.get("torrentFiles") or {}).get(info_hash) or "")):
            os.remove(src)
    except OSError as exc:
        log("не удалось сохранить .torrent: " + str(exc))


def add_magnet(body: dict) -> dict:
    magnet = str(body.get("magnet") or "").strip()
    if not magnet.startswith("magnet:?") or "btih:" not in magnet.lower():
        raise ApiError("Нужна ссылка вида magnet:?xt=urn:btih:…")
    if len(magnet) > 20000:
        raise ApiError("Слишком длинная ссылка")
    info_hash = magnet_infohash(magnet)
    if not info_hash:
        raise ApiError("В ссылке нет хеша раздачи")
    existing = find_gid_by_hash(info_hash)
    if existing:
        return {"ok": True, "gid": existing, "duplicate": True}
    try:
        gid = str(rpc("aria2.addUri", [[magnet], {"dir": lib["downloadPath"]}]))
    except EngineError as exc:
        message = str(exc)
        log("addUri: " + message)
        existing = find_gid_by_hash(info_hash)
        if existing:
            return {"ok": True, "gid": existing, "duplicate": True}
        raise ApiError(human_engine_error(message)) from exc
    remember(gid, info_hash, magnet_display_name(magnet) or None, magnet)
    save_library(force=True)
    log("добавлен magnet " + info_hash[:12])
    return {"ok": True, "gid": gid, "duplicate": False}


def add_torrent(body: dict) -> dict:
    filename = str(body.get("name") or "")
    try:
        raw = base64.b64decode(body.get("data") or "", validate=True)
    except Exception as exc:
        raise ApiError("Не удалось прочитать файл") from exc
    if len(raw) < 20 or len(raw) > 20 * 1024 * 1024:
        raise ApiError("Некорректный торрент-файл")
    info_hash = torrent_infohash(raw)
    title = file_title(filename)
    if info_hash:
        existing = find_gid_by_hash(info_hash)
        if existing:
            set_caption(existing, info_hash, title)
            mark_focus(existing)
            save_library(force=True)
            return {"ok": True, "gid": existing, "duplicate": True}
    encoded = base64.b64encode(raw).decode("ascii")
    try:
        gid = str(rpc("aria2.addTorrent", [encoded, [], {"dir": lib["downloadPath"]}]))
    except EngineError as exc:
        message = str(exc)
        log("addTorrent: " + message)
        if info_hash:
            existing = find_gid_by_hash(info_hash)
            if existing:
                set_caption(existing, info_hash, title)
                mark_focus(existing)
                save_library(force=True)
                return {"ok": True, "gid": existing, "duplicate": True}
        raise ApiError(human_engine_error(message)) from exc
    hint = title or torrent_name_hint(raw) or file_title(filename)
    remember(gid, info_hash, hint or None, None)
    set_caption(gid, info_hash, hint)
    mark_focus(gid)
    if info_hash:
        try:
            place_torrent_file(raw, info_hash, filename or hint)
        except OSError as exc:
            log("не удалось записать .torrent: " + str(exc))
    save_library(force=True)
    log(f"добавлен торрент {hint or gid}")
    return {"ok": True, "gid": gid, "duplicate": False}


def pause(body: dict) -> dict:
    global library_dirty
    gid = need_gid(body)
    try:
        st = tell(gid, ["infoHash"])
        info_hash = (st.get("infoHash") or "").lower()
        if info_hash and (lib.get("forced") or {}).pop(info_hash, None):
            library_dirty = True
    except ApiError:
        pass
    try:
        rpc("aria2.forcePause", [gid])
    except EngineError as exc:
        raise ApiError(human_engine_error(str(exc))) from exc
    try:
        apply_limits()
    except EngineError:
        pass
    save_library(force=True)
    return {"ok": True}


def force_start(body: dict) -> dict:
    global library_dirty
    gid = need_gid(body)
    st = tell(gid, summary_keys())
    info_hash = (st.get("infoHash") or "").lower()
    if st.get("status") == "error":
        resumed = resume(body)
        gid = resumed.get("gid") or gid
        st = tell(gid, summary_keys())
        info_hash = (st.get("infoHash") or "").lower() or info_hash
    if info_hash:
        lib.setdefault("forced", {})[info_hash] = True
        library_dirty = True
    if st.get("status") == "paused":
        try:
            rpc("aria2.unpause", [gid])
        except EngineError as exc:
            raise ApiError(human_engine_error(str(exc))) from exc
    try:
        rpc("aria2.changePosition", [gid, 0, "POS_SET"])
    except EngineError as exc:
        log("позиция очереди: " + str(exc))
    try:
        active = rpc("aria2.tellActive", [["gid"]]) or []
        apply_limits(at_least=len(active) + 1)
    except EngineError as exc:
        log("лимит очереди: " + str(exc))
    try:
        rpc("aria2.unpause", [gid])
    except EngineError:
        pass
    save_library(force=True)
    log("принудительный старт " + gid)
    return {"ok": True, "gid": gid}


def remove_download(gid: str, delete_files: bool) -> None:
    st = tell(gid, summary_keys() + ["files"])
    info_hash = (st.get("infoHash") or "").lower()
    paths = [item.get("path") for item in (st.get("files") or []) if item.get("path")]
    torrent_dir = st.get("dir") or ""
    errors = []
    removed = False
    for method in ("aria2.forceRemove", "aria2.removeDownloadResult"):
        try:
            rpc(method, [gid])
            removed = True
        except EngineError as exc:
            errors.append(str(exc))
    if not removed:
        raise ApiError(human_engine_error(errors[-1] if errors else "Не удалось удалить"))
    forget(gid, info_hash)
    save_library(force=True)
    if delete_files:
        delete_download_files(paths, torrent_dir, lib["downloadPath"])
        stored = (lib.get("torrentFiles") or {}).pop(info_hash, None)
        if stored and os.path.isfile(stored) and inside_dir(stored, lib.get("torrentPath") or ""):
            try:
                os.remove(stored)
            except OSError:
                pass
            library_dirty = True
    if re.fullmatch(r"[0-9a-f]{40}", info_hash or ""):
        meta = os.path.join(lib["downloadPath"], info_hash + ".torrent")
        content = {os.path.normcase(os.path.abspath(path)) for path in paths if path}
        if os.path.isfile(meta) and os.path.normcase(os.path.abspath(meta)) not in content:
            try:
                os.remove(meta)
            except OSError:
                pass
    log(f"удалено {gid} files={delete_files}")


def resume(body: dict) -> dict:
    gid = need_gid(body)
    st = tell(gid, summary_keys())
    if st.get("status") == "error":
        info_hash = (st.get("infoHash") or "").lower()
        bt = st.get("bittorrent") if isinstance(st.get("bittorrent"), dict) else {}
        info = bt.get("info") if isinstance(bt.get("info"), dict) else {}
        real_name = info.get("name") if isinstance(info.get("name"), str) else ""
        magnet = stored_magnet(gid, info_hash)
        if not magnet and info_hash:
            magnet = make_magnet(info_hash, real_name, tracker_list(bt))
        if not magnet:
            raise ApiError("Не удалось повторить: нет ссылки на раздачу")
        remove_download(gid, delete_files=False)
        return add_magnet({"magnet": magnet})
    try:
        rpc("aria2.unpause", [gid])
    except EngineError as exc:
        raise ApiError(human_engine_error(str(exc))) from exc
    return {"ok": True, "gid": gid}


def allowed_file(path: str, torrent_dir: str, download_root: str) -> bool:
    if not path:
        return False
    try:
        target = os.path.normcase(os.path.realpath(path))
    except OSError:
        return False
    for root in (torrent_dir, download_root):
        if not root:
            continue
        try:
            base = os.path.normcase(os.path.realpath(root))
            if os.path.commonpath([base, target]) == base:
                return True
        except (ValueError, OSError):
            continue
    return False


def delete_download_files(paths: list, torrent_dir: str, download_root: str) -> None:
    abs_files = []
    for path in paths:
        if not path or not allowed_file(path, torrent_dir, download_root):
            continue
        ap = os.path.abspath(path)
        abs_files.append(ap)
        extra = ap + ".aria2"
        if os.path.isfile(extra) and allowed_file(extra, torrent_dir, download_root):
            try:
                os.remove(extra)
            except OSError as exc:
                log(f"не удалось удалить {extra}: {exc}")
        if os.path.isfile(ap):
            try:
                os.remove(ap)
            except OSError as exc:
                log(f"не удалось удалить {ap}: {exc}")
    roots = set()
    for root in (download_root, torrent_dir):
        if root:
            roots.add(os.path.normcase(os.path.abspath(root)))
    for start in sorted({os.path.dirname(path) for path in abs_files}, key=len, reverse=True):
        current = start
        while current:
            folder = os.path.abspath(current)
            if os.path.normcase(folder) in roots or len(folder) <= 3:
                break
            try:
                os.rmdir(folder)
            except OSError:
                break
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            current = parent


def resolve_entry(gid: str, index: int):
    st = tell(gid, ["files", "dir", "bittorrent", "infoHash", "status"])
    entry = None
    for item in st.get("files") or []:
        if as_int(item.get("index")) == index:
            entry = item
            break
    if not entry:
        raise ApiError("Файл не найден в раздаче")
    path = entry.get("path") or ""
    if not allowed_file(path, st.get("dir") or "", lib["downloadPath"]):
        raise ApiError("Файл вне папки загрузок")
    length = as_int(entry.get("length"))
    completed = disk_completed(path, length, as_int(entry.get("completedLength")))
    return path, completed, st


def open_file(body: dict) -> dict:
    path, completed, _st = resolve_entry(need_gid(body), need_index(body))
    if completed <= 0 or not os.path.isfile(path):
        raise ApiError("Файл ещё не скачан")
    try:
        os.startfile(os.path.normpath(path))  # type: ignore[attr-defined]
    except OSError as exc:
        raise ApiError(f"Не удалось открыть файл: {exc}") from exc
    log("открыт файл " + os.path.basename(path))
    return {"ok": True}


def reveal(body: dict) -> dict:
    path, _completed, st = resolve_entry(need_gid(body), need_index(body))
    norm = os.path.normpath(path)
    if os.path.isfile(norm):
        subprocess.Popen(["explorer", f"/select,{norm}"])
        return {"ok": True}
    folder = os.path.dirname(norm)
    if folder and os.path.isdir(folder) and allowed_file(folder, st.get("dir") or "", lib["downloadPath"]):
        os.startfile(folder)  # type: ignore[attr-defined]
        return {"ok": True}
    raise ApiError("Файла ещё нет на диске")


def open_folder(body: dict) -> dict:
    gid = need_gid(body)
    st = tell(gid, ["dir", "files"])
    files = [item.get("path") for item in (st.get("files") or []) if item.get("path")]
    folder = st.get("dir") or lib["downloadPath"]
    existing = [os.path.abspath(path) for path in files]
    if existing:
        try:
            common = os.path.commonpath(existing)
        except ValueError:
            common = folder
        if os.path.isfile(common):
            folder = os.path.dirname(common)
        elif os.path.isdir(common):
            folder = common
        else:
            parent = os.path.dirname(common)
            if os.path.isdir(parent):
                folder = parent
    if not os.path.isdir(folder):
        raise ApiError("Папка ещё не создана")
    if not allowed_file(folder, st.get("dir") or "", lib["downloadPath"]):
        raise ApiError("Папка вне загрузок")
    os.startfile(os.path.normpath(folder))  # type: ignore[attr-defined]
    return {"ok": True}


def open_root() -> dict:
    path = lib["downloadPath"]
    os.makedirs(path, exist_ok=True)
    os.startfile(os.path.normpath(path))  # type: ignore[attr-defined]
    return {"ok": True}


def save_settings(body: dict) -> dict:
    global library_dirty
    raw_path = str(body.get("downloadPath") or "")
    raw_torrents = str(body.get("torrentPath") or "").strip()
    try:
        down = int(body.get("downLimitKB") or 0)
        up = int(body.get("upLimitKB") or 0)
    except (TypeError, ValueError) as exc:
        raise ApiError("Лимит должен быть числом") from exc
    if down < 0 or up < 0 or down > 10_000_000 or up > 10_000_000:
        raise ApiError("Некорректный лимит")
    path = validate_download_path(raw_path, "Укажите папку для файлов")
    if raw_torrents:
        torrent_path = validate_download_path(raw_torrents, "Укажите папку для файлов .torrent")
    else:
        torrent_path = lib.get("torrentPath") or os.path.join(path, "torrents")
        torrent_path = validate_download_path(torrent_path, "Укажите папку для файлов .torrent")
    with lock:
        lib["downloadPath"] = path
        lib["torrentPath"] = torrent_path
        lib["downLimitKB"] = down
        lib["upLimitKB"] = up
        library_dirty = True
    save_library(force=True)
    try:
        apply_limits()
    except EngineError as exc:
        raise ApiError("Папка сохранена, но движок не принял лимит: " + human_engine_error(str(exc))) from exc
    log("настройки обновлены: файлы " + path + "; torrent " + torrent_path)
    return {"ok": True, "downloadPath": path, "torrentPath": torrent_path}


def browse_folder(body: dict | None = None) -> dict:
    body = body or {}
    which = str(body.get("which") or "files")
    initial = str(body.get("initial") or "").strip().strip('"')
    if not os.path.isdir(initial):
        initial = lib.get("torrentPath") if which == "torrents" else lib.get("downloadPath")
    if not initial or not os.path.isdir(initial):
        initial = str(ROOT)
    description = "Папка для файлов .torrent" if which == "torrents" else "Папка для скачанных файлов"
    picked = DATA / "picked-folder.txt"
    try:
        if picked.exists():
            picked.unlink()
    except OSError:
        pass
    safe_initial = initial.replace("'", "''")
    safe_picked = str(picked).replace("'", "''")
    script = f"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Width = 1
$owner.Height = 1
$owner.Show()
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '{description}'
$dialog.ShowNewFolderButton = $true
$dialog.SelectedPath = '{safe_initial}'
$result = $dialog.ShowDialog($owner)
$owner.Close()
if ($result -eq 'OK') {{
  $utf8 = New-Object System.Text.UTF8Encoding $false
  [System.IO.File]::WriteAllText('{safe_picked}', $dialog.SelectedPath, $utf8)
}}
"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        subprocess.run(
            ["powershell", "-STA", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired as exc:
        raise ApiError("Выбор папки закрыт по таймауту") from exc
    except OSError as exc:
        raise ApiError("Не удалось открыть выбор папки") from exc
    if not picked.exists():
        return {"ok": True, "path": ""}
    try:
        choice = picked.read_text(encoding="utf-8-sig").strip()
    finally:
        try:
            picked.unlink()
        except OSError:
            pass
    return {"ok": True, "path": choice}


def apply_limits(at_least: int = 0) -> None:
    forced = sum(1 for value in (lib.get("forced") or {}).values() if value)
    slots = max(8 + forced, int(at_least or 0))
    rpc("aria2.changeGlobalOption", [{
        "dir": lib["downloadPath"],
        "max-overall-download-limit": str(int(lib["downLimitKB"]) * 1024),
        "max-overall-upload-limit": str(int(lib["upLimitKB"]) * 1024),
        "max-concurrent-downloads": str(slots),
    }])


def resolve_aria2_url() -> str:
    api = "https://api.github.com/repos/aria2/aria2/releases/latest"
    try:
        req = urllib.request.Request(api, headers={
            "User-Agent": "mTorrent",
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            release = json.loads(resp.read().decode("utf-8"))
        for asset in release.get("assets") or []:
            name = str(asset.get("name") or "").lower()
            url = asset.get("browser_download_url") or ""
            if name.endswith(".zip") and "win" in name and "64" in name and url:
                return url
    except Exception as exc:
        log(f"не удалось проверить версию aria2: {exc}")
    return ARIA2_FALLBACK


def download_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 mTorrent"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        chunks = []
        got = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
            if total:
                print(f"\rСкачиваю движок aria2… {got * 100 // total}%", end="", flush=True)
        if total:
            print()
        return b"".join(chunks)


def ensure_aria2() -> Path:
    exe = BIN / "aria2c.exe"
    if exe.exists() and exe.stat().st_size > 100_000:
        return exe
    BIN.mkdir(parents=True, exist_ok=True)
    bundled = Path(__file__).resolve().parent / "bin" / "aria2c.exe"
    if bundled.is_file() and bundled.stat().st_size > 100_000:
        exe.write_bytes(bundled.read_bytes())
        license_file = bundled.parent / "ARIA2-LICENSE.txt"
        if license_file.is_file():
            (BIN / "ARIA2-LICENSE.txt").write_bytes(license_file.read_bytes())
        log("aria2 готов")
        return exe
    log("Скачиваю движок aria2 (один раз)…")
    data = download_bytes(resolve_aria2_url())
    if data[:2] != b"PK":
        raise RuntimeError("Не удалось скачать aria2")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        exe_name = next((name for name in names if name.lower().endswith("aria2c.exe")), None)
        if not exe_name:
            raise RuntimeError("В архиве aria2 нет aria2c.exe")
        exe.write_bytes(archive.read(exe_name))
        for name in names:
            base = name.replace("\\", "/").split("/")[-1].lower()
            if base.startswith("copying") or base.startswith("license"):
                (BIN / "ARIA2-LICENSE.txt").write_bytes(archive.read(name))
                break
    log("aria2 готов")
    return exe


def preferred_port() -> int:
    raw = os.environ.get("MTORRENT_PORT", "").strip()
    try:
        port = int(raw)
    except ValueError:
        port = 17373
    if port < 1 or port > 65535:
        return 17373
    return port


def free_port(start: int) -> int:
    for port in range(start, start + 30):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            sock.close()
    raise RuntimeError("нет свободного порта")


def start_aria2(use_session: bool) -> None:
    global aria_proc, RPC_PORT, SECRET
    exe = ensure_aria2()
    SECRET = secrets.token_hex(16)
    RPC_PORT = free_port(6801)
    session = DATA / "session.txt"
    args = [
        str(exe),
        "--enable-rpc=true",
        "--rpc-listen-all=false",
        f"--rpc-listen-port={RPC_PORT}",
        f"--rpc-secret={SECRET}",
        f"--dir={lib['downloadPath']}",
        f"--save-session={session}",
        "--save-session-interval=15",
        "--enable-dht=true",
        "--bt-enable-lpd=true",
        "--enable-peer-exchange=true",
        f"--dht-file-path={DATA / 'dht.dat'}",
        "--seed-ratio=0.0",
        "--file-allocation=none",
        "--force-save=true",
        "--check-integrity=true",
        "--listen-port=16881-16891",
        "--dht-listen-port=16881",
        "--bt-max-peers=80",
        "--max-concurrent-downloads=8",
        "--max-connection-per-server=8",
        "--auto-file-renaming=false",
        "--allow-overwrite=true",
        "--console-log-level=warn",
        f"--log={DATA / 'aria2.log'}",
        "--log-level=notice",
        "--summary-interval=0",
        "--quiet=true",
        "--bt-save-metadata=true",
        "--bt-load-saved-metadata=true",
        f"--stop-with-process={os.getpid()}",
    ]
    if use_session and session.exists() and session.stat().st_size > 0:
        args.append(f"--input-file={session}")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    aria_proc = subprocess.Popen(args, cwd=str(ROOT), creationflags=flags)


def wait_engine() -> str:
    deadline = time.time() + 20
    last = ""
    while time.time() < deadline:
        if aria_proc is not None and aria_proc.poll() is not None:
            raise RuntimeError("aria2 сразу закрылся.\n" + tail_text(DATA / "aria2.log"))
        try:
            version = rpc("aria2.getVersion", timeout=2)
            if isinstance(version, dict):
                return version.get("version") or ""
            return ""
        except Exception as exc:
            last = str(exc)
            time.sleep(0.25)
    raise RuntimeError("aria2 не отвечает: " + last + "\n" + tail_text(DATA / "aria2.log"))


def kill_aria() -> None:
    global aria_proc
    if aria_proc and aria_proc.poll() is None:
        try:
            aria_proc.kill()
            aria_proc.wait(timeout=3)
        except Exception:
            pass


def boot_engine() -> str:
    start_aria2(True)
    try:
        return wait_engine()
    except RuntimeError:
        died = aria_proc is not None and aria_proc.poll() is not None
        kill_aria()
        session = DATA / "session.txt"
        if died and session.exists() and session.stat().st_size > 0:
            session.replace(DATA / "session.bad.txt")
            log("сессия aria2 не прочиталась, запускаю без неё")
            start_aria2(False)
            return wait_engine()
        raise


def ping(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.4) as resp:
            return resp.headers.get("X-mTorrent") == "1"
    except Exception:
        return False


def detect_existing():
    candidates = []
    port_file = DATA / "port.txt"
    if port_file.exists():
        try:
            candidates.append(int(port_file.read_text(encoding="ascii").strip()))
        except Exception:
            pass
    candidates.append(preferred_port())
    seen = set()
    for port in candidates:
        if port in seen:
            continue
        seen.add(port)
        if ping(port):
            return port
    return None


def find_browser():
    local = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        os.path.join(program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(program_files, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local, "Yandex", "YandexBrowser", "Application", "browser.exe"),
        os.path.join(local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _window_exe(hwnd: int) -> str:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def mtorrent_windows() -> list[tuple[int, str]]:
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value == "mTorrent":
            found.append((int(hwnd), _window_exe(int(hwnd))))
        return True

    user32.EnumWindows(visit, 0)
    return found


def _raise_window(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)
    user32.keybd_event(0x12, 0, 0, 0)
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)


def focus_existing_window() -> bool:
    windows = mtorrent_windows()
    if not windows:
        return False
    user32 = ctypes.windll.user32
    ours = [hwnd for hwnd, exe in windows if os.path.basename(exe).lower() == "mtorrent.exe"]
    foreign = [hwnd for hwnd, exe in windows if os.path.basename(exe).lower() != "mtorrent.exe"]
    for hwnd in foreign:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    if not ours:
        return False
    keep = ours[0]
    for extra in ours[1:]:
        user32.PostMessageW(extra, 0x0010, 0, 0)
    _raise_window(keep)
    return True


def open_ui(port: int) -> None:
    if focus_existing_window():
        return
    exe = ROOT / "win" / "mTorrent.exe"
    if exe.is_file():
        subprocess.Popen([str(exe)], cwd=str(ROOT))
        return
    url = f"http://127.0.0.1:{port}/"
    browser = find_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1280,820"])
            return
        except Exception as exc:
            log(f"окно браузера: {exc}")
    webbrowser.open(url)


def request_stop() -> None:
    global _stopped, running
    with _stop_lock:
        if _stopped:
            return
        _stopped = True
        running = False
    try:
        save_library(force=True)
    except Exception:
        pass
    try:
        if SECRET:
            rpc("aria2.shutdown", timeout=2)
    except Exception:
        if aria_proc and aria_proc.poll() is None:
            try:
                aria_proc.terminate()
            except Exception:
                pass
    try:
        if httpd:
            httpd.shutdown()
    except Exception:
        pass


def _delayed_stop() -> None:
    time.sleep(0.3)
    request_stop()


def action_shutdown() -> dict:
    threading.Thread(target=_delayed_stop, name="stop", daemon=True).start()
    return {"ok": True}


def install_ctrl_handler() -> None:
    global _console_handler
    if os.name != "nt":
        return

    def _handler(ctrl):
        if ctrl in (0, 1, 2, 5, 6):
            request_stop()
        return False

    _console_handler = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)(_handler)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler, True)


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        log("ошибка соединения: " + repr(exc))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        path = str(args[0]) if args else ""
        code = str(args[1]) if len(args) > 1 else ""
        if code == "200" and ("/api/state" in path or path.startswith("GET / ") or "/app." in path):
            return
        try:
            log("%s %s" % (self.address_string(), fmt % args))
        except Exception:
            pass

    def check_request(self) -> None:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost"):
            raise ApiError("Запрос отклонён", 403)
        origin = self.headers.get("Origin")
        if origin:
            port = self.server.server_address[1]
            allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if origin not in allowed:
                raise ApiError("Запрос отклонён", 403)

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError("Некорректный запрос") from exc
        if length < 0 or length > 32 * 1024 * 1024:
            raise ApiError("Слишком большой запрос")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise ApiError("Некорректный запрос") from exc
        if not isinstance(data, dict):
            raise ApiError("Некорректный запрос")
        return data

    def send_bytes(self, data: bytes, content_type: str, code: int = 200) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-mTorrent", "1")
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            pass

    def send_json(self, obj, code: int = 200) -> None:
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

    def send_file(self, name: str) -> None:
        path = PUBLIC / name
        if not path.is_file():
            self.send_json({"ok": False, "error": "Не найдено"}, 404)
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
        }.get(path.suffix.lower(), "application/octet-stream")
        self.send_bytes(path.read_bytes(), content_type)

    def guard(self, func) -> None:
        try:
            self.check_request()
            func()
        except ApiError as exc:
            self.send_json({"ok": False, "error": str(exc)}, exc.code)
        except EngineError:
            self.send_json({"ok": False, "error": "Нет связи с движком загрузки"}, 503)
        except Exception:
            import traceback
            log(traceback.format_exc())
            self.send_json({"ok": False, "error": "Внутренняя ошибка"}, 500)

    def do_GET(self):
        self.guard(self.route_get)

    def do_POST(self):
        self.guard(self.route_post)

    def route_get(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("X-mTorrent", "1")
            self.end_headers()
            return
        if path == "/api/ping":
            self.send_json({"ok": True})
            return
        if path == "/api/state":
            query = urllib.parse.parse_qs(parsed.query)
            gid = (query.get("gid") or [""])[0]
            with_peers = (query.get("peers") or [""])[0] == "1"
            self.send_json(build_state(gid, with_peers))
            return
        if path in ("/", "/index.html"):
            self.send_file("index.html")
            return
        if path == "/app.css":
            self.send_file("app.css")
            return
        if path == "/app.js":
            self.send_file("app.js")
            return
        self.send_json({"ok": False, "error": "Не найдено"}, 404)

    def route_post(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        body = self.read_json()
        routes = {
            "/api/add-magnet": add_magnet,
            "/api/add-torrent": add_torrent,
            "/api/pause": pause,
            "/api/resume": resume,
            "/api/force": force_start,
            "/api/remove": lambda data: (remove_download(need_gid(data), bool(data.get("deleteFiles"))), {"ok": True})[1],
            "/api/open": open_file,
            "/api/reveal": reveal,
            "/api/folder": open_folder,
            "/api/open-root": lambda _data: open_root(),
            "/api/settings": save_settings,
            "/api/browse": browse_folder,
            "/api/shutdown": lambda _data: action_shutdown(),
        }
        if path not in routes:
            raise ApiError("Не найдено", 404)
        self.send_json(routes[path](body))


def start_http(port: int) -> None:
    global httpd
    httpd = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        if ping(port):
            return
        time.sleep(0.05)
    raise RuntimeError("Не удалось открыть локальный интерфейс")


def trim_log() -> None:
    path = DATA / "app.log"
    try:
        if path.exists() and path.stat().st_size > 512_000:
            path.write_text("", encoding="utf-8")
    except Exception:
        pass


def torrent_launch_args() -> list[str]:
    found = []
    for arg in sys.argv[1:]:
        if not arg or arg.startswith("-"):
            continue
        path = os.path.abspath(os.path.expandvars(arg.strip('"')))
        if os.path.isfile(path) and path.lower().endswith(".torrent"):
            found.append(path)
    return found


def post_torrent_file(port: int, path: str) -> None:
    raw = Path(path).read_bytes()
    body = json.dumps({
        "name": os.path.basename(path),
        "data": base64.b64encode(raw).decode("ascii"),
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/add-torrent",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{port}",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(payload.get("error") or "не добавлено")
    if payload.get("duplicate"):
        log("уже в списке: " + os.path.basename(path))
    else:
        log("открыт торрент: " + os.path.basename(path))


def send_launch_files(port: int, files: list[str]) -> None:
    for path in files:
        try:
            post_torrent_file(port, path)
        except Exception as exc:
            log(f"не удалось открыть {os.path.basename(path)}: {exc}")


def tell_user(message: str) -> None:
    log(message)
    if os.name != "nt" or not is_bundled():
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, str(message), "mTorrent", 0x10)
    except Exception:
        pass


def register_torrent_association() -> None:
    if os.name != "nt":
        return
    import winreg
    launcher = os.environ.get("MTORRENT_LAUNCHER", "").strip().strip('"')
    if launcher and os.path.isfile(launcher):
        command = f'"{Path(launcher).resolve()}" "%1"'
        icon = str(Path(launcher).resolve())
    elif is_frozen():
        exe_path = str(Path(sys.executable).resolve())
        command = f'"{exe_path}" "%1"'
        icon = exe_path
    else:
        exe = Path(__file__).resolve().parent / "win" / "mTorrent.exe"
        pyw = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "pyw.exe")
        if not os.path.isfile(pyw):
            pyw = "pyw.exe"
        if exe.is_file():
            command = f'"{exe}" "%1"'
            icon = str(exe)
        else:
            command = f'"{pyw}" -3 "{Path(__file__).resolve()}" "%1"'
            icon = pyw + ",0"
    progid = "mTorrent.torrent"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\.torrent") as key:
            winreg.SetValue(key, "", winreg.REG_SZ, progid)
            winreg.SetValueEx(key, "Content Type", 0, winreg.REG_SZ, "application/x-bittorrent")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\.torrent\OpenWithProgids") as key:
            winreg.SetValueEx(key, progid, 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\\" + progid) as key:
            winreg.SetValue(key, "", winreg.REG_SZ, "Торрент-файл mTorrent")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\\" + progid + r"\DefaultIcon") as key:
            winreg.SetValue(key, "", winreg.REG_SZ, icon)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\\" + progid + r"\shell\open\command") as key:
            winreg.SetValue(key, "", winreg.REG_SZ, command)
        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.torrent\OpenWithProgids",
        ) as key:
            winreg.SetValueEx(key, progid, 0, winreg.REG_SZ, "")
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except OSError as exc:
        log("не удалось назначить программу для .torrent: " + str(exc))


def main() -> int:
    global running, ENGINE_VERSION
    setup_console()
    DATA.mkdir(parents=True, exist_ok=True)
    BIN.mkdir(parents=True, exist_ok=True)
    trim_log()
    if os.environ.get("MTORRENT_NO_REGISTER") != "1":
        register_torrent_association()
    files = torrent_launch_args()
    load_library()
    existing = detect_existing()
    if existing:
        log(f"mTorrent уже запущен: http://127.0.0.1:{existing}/")
        send_launch_files(existing, files)
        if os.environ.get("MTORRENT_NO_BROWSER") != "1":
            open_ui(existing)
        return 0
    try:
        ENGINE_VERSION = boot_engine()
    except Exception as exc:
        tell_user(str(exc) + "\n\nЗапуск не удался.")
        return 1
    log(f"aria2 {ENGINE_VERSION}")
    try:
        apply_limits()
    except Exception as exc:
        log(f"лимиты: {exc}")
    install_ctrl_handler()
    try:
        port = free_port(preferred_port())
        start_http(port)
    except Exception as exc:
        tell_user(str(exc))
        request_stop()
        return 1
    (DATA / "port.txt").write_text(str(port), encoding="ascii")
    log(f"http://127.0.0.1:{port}/")
    if not is_bundled():
        log("Закройте это окно или нажмите «Выход», чтобы остановить загрузки.")
    send_launch_files(port, files)
    if os.environ.get("MTORRENT_NO_BROWSER") != "1":
        open_ui(port)
    try:
        while running:
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        request_stop()
        if aria_proc and aria_proc.poll() is None:
            try:
                aria_proc.wait(timeout=4)
            except Exception:
                try:
                    aria_proc.kill()
                except Exception:
                    pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
