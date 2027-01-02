#!/usr/bin/env python3
"""
Telegram-бот для 3D ASCII-открыток (Telegram Mini App).
Поддерживает:
  • смену текста прямо из Telegram (/text_bloom, /text_lilies, /text_tree, /reset)
  • отправку своей музыки (MP3/аудио/голосовое) прямо боту
  • inline-кнопки, как в видео
Работает на стандартной библиотеке Python 3 (без pip install).
"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "bot_data.json"
MEDIA_DIR = BASE_DIR / "media"
MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB


def load_env(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


load_env(BASE_DIR / ".env")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").strip().rstrip("/")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
MINI_APP_SHORT_NAME = os.environ.get("MINI_APP_SHORT_NAME", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "").strip()
PUBLIC_AUDIO_URL = os.environ.get("PUBLIC_AUDIO_URL", "").strip().rstrip("/")
AUDIO_PORT = int(os.environ.get("AUDIO_PORT", "8088") or "8088")

if not BOT_TOKEN or "ExampleReplace" in BOT_TOKEN:
    print("Ошибка: укажи настоящий BOT_TOKEN в файле .env (получить у @BotFather).")
    sys.exit(1)

if not WEBAPP_URL.startswith("https://") or "YOUR_GITHUB_USERNAME" in WEBAPP_URL:
    print("Ошибка: укажи настоящий HTTPS WEBAPP_URL в файле .env (например https://user.github.io/postcards).")
    sys.exit(1)

# Infer GITHUB_REPO automatically from *.github.io/<repo> if possible
if not GITHUB_REPO:
    m = re.match(r"^https://([^.]+)\.github\.io/([^/?#]+)", WEBAPP_URL)
    if m:
        GITHUB_REPO = f"{m.group(1)}/{m.group(2)}"

API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
FILE_BASE = f"https://api.telegram.org/file/bot{BOT_TOKEN}"

DEFAULT_BLOOM_TITLE = "с тобой даже тишина цветёт"
DEFAULT_BLOOM_WORD = "люблю тебя"
DEFAULT_LILIES_MSG = "В твоём свете расцветает всё вокруг."
DEFAULT_LILIES_WORD = "ЛЮБОВЬ НЕЖНОСТЬ ТЕПЛО СИЯНИЕ МЕЧТА РЯДОМ"
DEFAULT_TREE_MSG = "с новым годом, маленькая ❤️\nследующую ёлку уже вместе наряжать будем)"
DEFAULT_TREE_WORD = "я тебя люблю"

# Pending interactive states: user_id_str -> {"mode": ..., "file": ...}
PENDING_STATE: dict[str, dict] = {}


def load_data() -> dict:
    if DATA_FILE.is_file():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"users": {}}


def save_data(data: dict) -> None:
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


DATA = load_data()


def user_cfg(user_id: int) -> dict:
    users = DATA.setdefault("users", {})
    key = str(user_id)
    if key not in users:
        users[key] = {"bloom": {}, "lilies": {}, "tree": {}}
    else:
        users[key].setdefault("tree", {})
    return users[key]


def tg_call(method: str, payload: dict | None = None, timeout: int = 35) -> dict:
    url = f"{API_BASE}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    proxy = (
        os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("ALL_PROXY")
        or os.environ.get("all_proxy")
        or ""
    ).strip()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy})
    ) if proxy else urllib.request.build_opener()
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tg_download_file(file_id: str, dest_stem: str) -> tuple[Path, str]:
    info = tg_call("getFile", {"file_id": file_id})
    if not info.get("ok"):
        raise RuntimeError(info.get("description", "getFile failed"))
    finfo = info["result"]
    size = int(finfo.get("file_size") or 0)
    if size > MAX_AUDIO_BYTES:
        raise ValueError(f"Файл слишком большой ({size // (1024 * 1024)} МБ). Максимум — 15 МБ.")
    remote_path = finfo["file_path"]
    ext = Path(remote_path).suffix.lower()
    if ext not in (".mp3", ".ogg", ".oga", ".m4a", ".wav", ".aac", ".opus"):
        ext = ".mp3"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    local_path = MEDIA_DIR / f"{dest_stem}{ext}"
    with urllib.request.urlopen(f"{FILE_BASE}/{remote_path}", timeout=60) as resp:
        raw = resp.read(MAX_AUDIO_BYTES + 1)
    if len(raw) > MAX_AUDIO_BYTES:
        raise ValueError("Файл больше 15 МБ.")
    local_path.write_bytes(raw)
    return local_path, local_path.name


def upload_to_github_media(local_path: Path, remote_name: str) -> str:
    if not (GITHUB_TOKEN and GITHUB_REPO):
        raise RuntimeError("GITHUB_TOKEN не указан")
    rel = f"media/{remote_name}"
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{rel}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "postcards-tg-bot",
    }
    sha = None
    try:
        req = urllib.request.Request(api_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=20) as resp:
            sha = json.loads(resp.read().decode("utf-8")).get("sha")
    except urllib.error.HTTPError as err:
        if err.code != 404:
            raise
    payload = {
        "message": f"Add audio track {remote_name}",
        "content": base64.b64encode(local_path.read_bytes()).decode("ascii"),
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha
    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()
    return f"{WEBAPP_URL}/{rel}"


# Built-in lightweight HTTP audio server (supports Range headers for iOS/Safari!)
SAFE_AUDIO_NAME = re.compile(r"^[A-Za-z0-9._-]{1,96}$")


class AudioHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if not self.path.startswith("/audio/"):
            self.send_error(404)
            return
        name = self.path[len("/audio/"):].split("?", 1)[0]
        if not SAFE_AUDIO_NAME.match(name):
            self.send_error(400)
            return
        fp = (MEDIA_DIR / name).resolve()
        if not fp.is_file() or fp.parent != MEDIA_DIR.resolve():
            self.send_error(404)
            return
        size = fp.stat().st_size
        ctype = mimetypes.guess_type(fp.name)[0] or "audio/mpeg"
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            parts = rng[6:].split("-", 1)
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else size - 1
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", ctype)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with fp.open("rb") as f:
                f.seek(start)
                self.wfile.write(f.read(length))
            return
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(fp.read_bytes())

    def log_message(self, fmt: str, *args) -> None:
        pass


def start_audio_server() -> None:
    if not PUBLIC_AUDIO_URL:
        return
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", AUDIO_PORT), AudioHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"Аудио-сервер запущен на порту {AUDIO_PORT} -> {PUBLIC_AUDIO_URL}/audio/...")


def build_card_url(user_id: int, kind: str) -> str:
    cfg = user_cfg(user_id).get(kind, {})
    q = {"gift": "1"}
    if cfg.get("title"):
        q["title"] = cfg["title"]
    if cfg.get("msg"):
        q["msg"] = cfg["msg"]
    if cfg.get("word"):
        q["word"] = cfg["word"]
    if cfg.get("audio"):
        q["audio"] = cfg["audio"]
    return f"{WEBAPP_URL}/{kind}.html?{urllib.parse.urlencode(q)}"


def build_bloom_url(user_id: int) -> str:
    return build_card_url(user_id, "bloom")


def build_lilies_url(user_id: int) -> str:
    return build_card_url(user_id, "lilies")


def build_tree_url(user_id: int) -> str:
    return build_card_url(user_id, "tree")


# Compact 6-bit codec mapping directly onto Telegram startapp alphabet [A-Za-z0-9_-]
# Lets ~55+ Cyrillic chars + ❤️ fit cleanly inside Telegram's 64-char startapp limit
# so inline cards ALWAYS open directly inside the Telegram Mini App (not external browser!).
_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_C6_ALPHA = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя0123456789 ,.!?-)(\n|❤:;\"'•—+"
_C6_SHIFT = 61
_C6_ESC = 62
_C6_SLASH = 63
_C6_MAP = {ch: idx for idx, ch in enumerate(_C6_ALPHA)}
_C6_MAP["/"] = _C6_SLASH
_C6_LOWER_RU = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюя")


def encode_compact6(text: str) -> str:
    norm = text.replace("\\n", "\n").replace("❤️", "❤")
    out = []
    for ch in norm:
        if ch in _C6_MAP:
            out.append(_B64[_C6_MAP[ch]])
        elif ch.lower() in _C6_LOWER_RU and ch != ch.lower():
            out.append(_B64[_C6_SHIFT])
            out.append(_B64[_C6_MAP[ch.lower()]])
        else:
            cp = ord(ch)
            if cp <= 0x3FFFF:
                out.append(_B64[_C6_ESC])
                out.append(_B64[(cp >> 12) & 63])
                out.append(_B64[(cp >> 6) & 63])
                out.append(_B64[cp & 63])
    return "".join(out)


def encode_startapp(kind: str, title: str = "", msg: str = "", word: str = "") -> str | None:
    """Pack (title, msg, word) into <= 64 chars for native Telegram Mini App launch."""
    parts = [title, msg, word]
    while parts and not parts[-1]:
        parts.pop()
    raw = "|".join(parts)
    if not raw:
        return kind

    c_prefix = "B_" if kind == "bloom" else ("L_" if kind == "lilies" else "T_")
    u_prefix = "b_" if kind == "bloom" else ("l_" if kind == "lilies" else "t_")

    cand_compact = c_prefix + encode_compact6(raw)
    cand_utf8 = u_prefix + base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")

    candidates = [c for c in (cand_compact, cand_utf8) if len(c) <= 64]
    if not candidates:
        return None
    return min(candidates, key=len)


def direct_link(kind: str, title: str = "", msg: str = "", word: str = "", audio: str = "") -> str:
    # If custom audio or long custom text, return full static HTTPS link (zero truncation!)
    if not audio and not title and not msg and not word:
        if BOT_USERNAME and MINI_APP_SHORT_NAME:
            return f"https://t.me/{BOT_USERNAME}/{MINI_APP_SHORT_NAME}?startapp={kind}"
        if BOT_USERNAME:
            return f"https://t.me/{BOT_USERNAME}?start={kind}"
    if not audio and BOT_USERNAME and MINI_APP_SHORT_NAME:
        packed = encode_startapp(kind, title, msg, word)
        if packed:
            return f"https://t.me/{BOT_USERNAME}/{MINI_APP_SHORT_NAME}?startapp={packed}"
    q = {"gift": "1"}
    if title:
        q["title"] = title
    if msg:
        q["msg"] = msg
    if word:
        q["word"] = word
    if audio:
        q["audio"] = audio
    return f"{WEBAPP_URL}/{kind}.html?{urllib.parse.urlencode(q)}"


def send_menu(chat_id: int, user_id: int) -> None:
    text = (
        "Выбери 3D-открытку или настрой под себя:\n\n"
        "• /bloom — карточка с розой и кнопкой «открыть»\n"
        "• /lilies — карточка с лилиями и кнопкой «Открыть подарок»\n"
        "• /tree — новогодняя ёлка с сердцем и звездой\n"
        "• /text_bloom, /text_lilies, /text_tree — поменять текст\n"
        "• Отправь MP3, аудиофайл или голосовое — прикреплю к открытке\n"
        "• /reset — сбросить тексты и музыку к стандартным"
    )
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть розу", "web_app": {"url": build_bloom_url(user_id)}}],
                [{"text": "Открыть лилии", "web_app": {"url": build_lilies_url(user_id)}}],
                [{"text": "Открыть ёлку", "web_app": {"url": build_tree_url(user_id)}}],
                [{"text": "Открыть конструктор", "web_app": {"url": f"{WEBAPP_URL}/index.html"}}],
            ]
        },
    })


def send_gift_bloom(chat_id: int, user_id: int) -> None:
    cfg = user_cfg(user_id).get("bloom", {})
    raw_msg = cfg.get("title") or cfg.get("msg") or DEFAULT_BLOOM_TITLE
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": raw_msg.replace("\\n", "\n"),
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "открыть", "web_app": {"url": build_bloom_url(user_id)}}],
            ]
        },
    })


def send_gift_lilies(chat_id: int, user_id: int) -> None:
    cfg = user_cfg(user_id).get("lilies", {})
    raw_msg = cfg.get("title") or cfg.get("msg") or DEFAULT_LILIES_MSG
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": raw_msg.replace("\\n", "\n"),
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть подарок", "web_app": {"url": build_lilies_url(user_id)}}],
            ]
        },
    })


def send_gift_tree(chat_id: int, user_id: int) -> None:
    cfg = user_cfg(user_id).get("tree", {})
    raw_msg = cfg.get("title") or cfg.get("msg") or "для тебя"
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": raw_msg.replace("\\n", "\n"),
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "открыть", "web_app": {"url": build_tree_url(user_id)}}],
            ]
        },
    })


def handle_inline_query(query_id: str, user_id: int, query_text: str = "") -> None:
    q = (query_text or "").strip()
    b_cfg = user_cfg(user_id).get("bloom", {})
    l_cfg = user_cfg(user_id).get("lilies", {})
    t_cfg = user_cfg(user_id).get("tree", {})

    def kind_meta(raw_kind: str):
        rk = raw_kind.lower()
        if rk in ("lilies", "lily"):
            return "lilies", l_cfg, DEFAULT_LILIES_MSG, "Открыть подарок", "Сияющие лилии"
        if rk in ("tree", "fir", "newyear"):
            return "tree", t_cfg, "для тебя", "открыть", "Новогодняя ёлка"
        return "bloom", b_cfg, DEFAULT_BLOOM_TITLE, "открыть", "Роза"

    # Parse query sent from Mini App constructor:
    #   v2|<kind>|<title>|<msg>|<word>|<audio?>
    #   legacy: <kind>|<main>|<word>|<audio?>
    if "|" in q:
        parts = [p.strip() for p in q.split("|")]
        if parts[0].lower() == "v2" and len(parts) >= 2:
            kind, cfg, fallback_chat, btn_text, label = kind_meta(parts[1])
            exp_title = parts[2] if len(parts) > 2 else ""
            exp_msg = parts[3] if len(parts) > 3 else ""
            exp_word = parts[4] if len(parts) > 4 else ""
            audio = parts[5] if len(parts) > 5 else ""
            url_title = exp_title or (cfg.get("title") or "")
            url_msg = exp_msg or (cfg.get("msg") or "")
            url_word = exp_word or (cfg.get("word") or "")
        else:
            kind, cfg, fallback_chat, btn_text, label = kind_meta(parts[0])
            exp_main = parts[1] if len(parts) > 1 else ""
            exp_word = parts[2] if len(parts) > 2 else ""
            audio = parts[3] if len(parts) > 3 else ""
            if kind == "bloom":
                url_title = exp_main or (cfg.get("title") or "")
                url_msg = cfg.get("msg") or ""
            else:
                url_title = cfg.get("title") or ""
                url_msg = exp_main or (cfg.get("msg") or "")
            url_word = exp_word or (cfg.get("word") or "")
        if audio and not audio.startswith("https://"):
            audio = ""
        chat_text = (url_title or url_msg or fallback_chat).replace("\\n", "\n")
        results = [
            {
                "type": "article",
                "id": f"custom-{hashlib.sha256(q.encode('utf-8')).hexdigest()[:10]}",
                "title": f"{label} — отправить открытку",
                "description": chat_text.replace("\n", " "),
                "input_message_content": {"message_text": chat_text},
                "reply_markup": {
                    "inline_keyboard": [[{"text": btn_text, "url": direct_link(kind, url_title, url_msg, url_word, audio)}]]
                },
            }
        ]
        tg_call("answerInlineQuery", {"inline_query_id": query_id, "results": results, "cache_time": 1})
        return

    b_chat = (b_cfg.get("title") or b_cfg.get("msg") or DEFAULT_BLOOM_TITLE).replace("\\n", "\n")
    l_chat = (l_cfg.get("title") or l_cfg.get("msg") or DEFAULT_LILIES_MSG).replace("\\n", "\n")
    t_chat = (t_cfg.get("title") or t_cfg.get("msg") or "для тебя").replace("\\n", "\n")
    results = [
        {
            "type": "article",
            "id": "gift-tree",
            "title": "Новогодняя ёлка — сердце и звезда",
            "description": t_chat.replace("\n", " "),
            "input_message_content": {"message_text": t_chat},
            "reply_markup": {
                "inline_keyboard": [[{"text": "открыть", "url": direct_link("tree", t_cfg.get("title") or "", t_cfg.get("msg") or "", t_cfg.get("word") or "", t_cfg.get("audio") or "")}]]
            },
        },
        {
            "type": "article",
            "id": "gift-bloom",
            "title": "Роза — открыть 3D-открытку",
            "description": b_chat.replace("\n", " "),
            "input_message_content": {"message_text": b_chat},
            "reply_markup": {
                "inline_keyboard": [[{"text": "открыть", "url": direct_link("bloom", b_cfg.get("title") or "", b_cfg.get("msg") or "", b_cfg.get("word") or "", b_cfg.get("audio") or "")}]]
            },
        },
        {
            "type": "article",
            "id": "gift-lilies",
            "title": "Сияющие лилии — открыть 3D-букет",
            "description": l_chat.replace("\n", " "),
            "input_message_content": {"message_text": l_chat},
            "reply_markup": {
                "inline_keyboard": [[{"text": "Открыть подарок", "url": direct_link("lilies", l_cfg.get("title") or "", l_cfg.get("msg") or "", l_cfg.get("word") or "", l_cfg.get("audio") or "")}]]
            },
        },
    ]
    tg_call("answerInlineQuery", {"inline_query_id": query_id, "results": results, "cache_time": 5})


def apply_custom_text(chat_id: int, user_id: int, kind: str, raw: str) -> None:
    parts = [p.strip() for p in raw.split("|")]
    cfg = user_cfg(user_id).setdefault(kind, {})

    def set_if(key: str, val: str, limit: int) -> None:
        if val and val != "-":
            cfg[key] = val[:limit]

    if len(parts) == 1:
        # Single phrase without "|" updates the main visible phrase for that card
        if kind == "bloom":
            set_if("title", parts[0], 64)
        else:
            set_if("msg", parts[0], 140)
    elif len(parts) == 2:
        set_if("title", parts[0], 64)
        set_if("msg", parts[1], 140)
    else:
        set_if("title", parts[0], 64)
        set_if("msg", parts[1], 140)
        set_if("word", parts[2], 96)

    save_data(DATA)
    names = {"bloom": "розы", "lilies": "лилий", "tree": "ёлки"}
    summary = (
        f"Готово! Обновил текст {names[kind]}:\n"
        f"• Сверху: {cfg.get('title') or '(стандарт)'}\n"
        f"• Снизу: {(cfg.get('msg') or '(стандарт)').replace(chr(92) + 'n', ' / ')}\n"
        f"• Внутри: {cfg.get('word') or '(стандарт)'}"
    )
    tg_call("sendMessage", {"chat_id": chat_id, "text": summary})
    if kind == "bloom":
        send_gift_bloom(chat_id, user_id)
    elif kind == "tree":
        send_gift_tree(chat_id, user_id)
    else:
        send_gift_lilies(chat_id, user_id)


def handle_audio_message(chat_id: int, user_id: int, msg: dict) -> None:
    audio_obj = msg.get("audio") or msg.get("voice") or msg.get("document")
    if not audio_obj:
        return
    file_id = audio_obj["file_id"]
    tag = hashlib.sha256(f"{user_id}:{file_id}".encode("utf-8")).hexdigest()[:10]
    try:
        local_path, fname = tg_download_file(file_id, f"u{user_id}_{tag}")
    except Exception as exc:
        tg_call("sendMessage", {"chat_id": chat_id, "text": f"Не удалось скачать аудио: {exc}"})
        return

    PENDING_STATE[str(user_id)] = {"mode": "pick_audio_target", "path": str(local_path), "name": fname}
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": "Трек получен! К какой открытке прикрепить музыку?",
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "К розе", "callback_data": "audio:bloom"},
                    {"text": "К лилиям", "callback_data": "audio:lilies"},
                ],
                [
                    {"text": "К ёлке", "callback_data": "audio:tree"},
                    {"text": "Ко всем", "callback_data": "audio:all"},
                ],
            ]
        },
    })


def handle_callback_query(cb: dict) -> None:
    cb_id = cb["id"]
    user_id = cb.get("from", {}).get("id")
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    data_str = cb.get("data") or ""
    if not (user_id and chat_id and data_str.startswith("audio:")):
        tg_call("answerCallbackQuery", {"callback_query_id": cb_id})
        return

    pending = PENDING_STATE.get(str(user_id))
    if not pending or pending.get("mode") != "pick_audio_target":
        tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Сначала отправь аудиофайл."})
        return

    target = data_str.split(":", 1)[1]
    local_path = Path(pending["path"])
    fname = pending["name"]
    tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Сохраняю музыку..."})

    # Choose safe hosting backend (NEVER leak BOT_TOKEN in HTML URLs!)
    public_url = None
    note = ""
    if GITHUB_TOKEN and GITHUB_REPO:
        try:
            public_url = upload_to_github_media(local_path, fname)
            note = "Трек загружен на GitHub Pages — подожди ~1 минуту, пока пересоберётся сайт."
        except Exception as exc:
            note = f"Не удалось загрузить на GitHub ({exc}). Файл сохранён локально в media/{fname}."
    elif PUBLIC_AUDIO_URL:
        public_url = f"{PUBLIC_AUDIO_URL}/audio/{fname}"
        note = "Трек подключён напрямую через аудио-сервер бота."
    else:
        note = (
            f"Файл сохранён локально: media/{fname}.\n"
            "Чтобы музыка играла у получателя в Telegram (и не раскрывать токен бота), "
            "добавь в .env один из вариантов:\n"
            "• GITHUB_TOKEN=... (автозагрузка трека на GitHub Pages)\n"
            "• либо PUBLIC_AUDIO_URL=https://... (мгновенная раздача самим ботом)."
        )

    if public_url:
        cfg = user_cfg(user_id)
        if target in ("bloom", "both", "all"):
            cfg.setdefault("bloom", {})["audio"] = public_url
        if target in ("lilies", "both", "all"):
            cfg.setdefault("lilies", {})["audio"] = public_url
        if target in ("tree", "all"):
            cfg.setdefault("tree", {})["audio"] = public_url
        save_data(DATA)

    PENDING_STATE.pop(str(user_id), None)
    tg_call("sendMessage", {"chat_id": chat_id, "text": note})
    if public_url:
        if target in ("bloom", "both", "all"):
            send_gift_bloom(chat_id, user_id)
        if target in ("lilies", "both", "all"):
            send_gift_lilies(chat_id, user_id)
        if target in ("tree", "all"):
            send_gift_tree(chat_id, user_id)


def handle_message(msg: dict) -> None:
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    user_id = (msg.get("from") or {}).get("id") or chat_id
    if chat_id is None:
        return

    # Audio / voice / audio document upload
    doc = msg.get("document") or {}
    if msg.get("audio") or msg.get("voice") or str(doc.get("mime_type") or "").startswith("audio/"):
        handle_audio_message(chat_id, user_id, msg)
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return

    # Check if user is answering an interactive text prompt
    pending = PENDING_STATE.get(str(user_id))
    if pending and not text.startswith("/"):
        mode = pending.get("mode")
        if mode == "text_bloom":
            PENDING_STATE.pop(str(user_id), None)
            apply_custom_text(chat_id, user_id, "bloom", text)
            return
        if mode == "text_lilies":
            PENDING_STATE.pop(str(user_id), None)
            apply_custom_text(chat_id, user_id, "lilies", text)
            return
        if mode == "text_tree":
            PENDING_STATE.pop(str(user_id), None)
            apply_custom_text(chat_id, user_id, "tree", text)
            return

    parts = text.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/start":
        low_arg = arg.lower()
        if low_arg in ("bloom", "rose"):
            send_gift_bloom(chat_id, user_id)
        elif low_arg in ("lilies", "lily"):
            send_gift_lilies(chat_id, user_id)
        elif low_arg in ("tree", "fir", "newyear"):
            send_gift_tree(chat_id, user_id)
        else:
            send_menu(chat_id, user_id)
    elif cmd in ("/bloom", "/gift_bloom", "/rose"):
        send_gift_bloom(chat_id, user_id)
    elif cmd in ("/lilies", "/gift_lilies", "/lily"):
        send_gift_lilies(chat_id, user_id)
    elif cmd in ("/tree", "/gift_tree", "/fir", "/newyear"):
        send_gift_tree(chat_id, user_id)
    elif cmd == "/text_bloom":
        if arg:
            apply_custom_text(chat_id, user_id, "bloom", arg)
        else:
            PENDING_STATE[str(user_id)] = {"mode": "text_bloom"}
            tg_call("sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "Отправь фразы для розы в формате:\n"
                    "Сверху | Снизу | Слова в лепестках\n\n"
                    "Пример:\n"
                    "Ты моё счастье | всегда рядом ❤️ | люблю тебя\n"
                    "• Можно пропустить любое поле через «-», например: - | только для тебя | -\n"
                    "• Или отправить одну строку — поменяется только фраза сверху."
                ),
            })
    elif cmd == "/text_lilies":
        if arg:
            apply_custom_text(chat_id, user_id, "lilies", arg)
        else:
            PENDING_STATE[str(user_id)] = {"mode": "text_lilies"}
            tg_call("sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "Отправь фразы для лилий в формате:\n"
                    "Сверху | Снизу | Слова в лепестках\n\n"
                    "Пример:\n"
                    "Для тебя | С тобой мир теплее. | ЛЮБОВЬ НЕЖНОСТЬ ТЕПЛО\n"
                    "• Можно пропустить любое поле через «-».\n"
                    "• Или отправить одну строку — поменяется только подпись снизу."
                ),
            })
    elif cmd == "/text_tree":
        if arg:
            apply_custom_text(chat_id, user_id, "tree", arg)
        else:
            PENDING_STATE[str(user_id)] = {"mode": "text_tree"}
            tg_call("sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "Отправь фразы для ёлки в формате:\n"
                    "Сверху | Снизу (перенос через \\n) | Слова на ветках\n\n"
                    "Пример:\n"
                    "для самой любимой | С Новым годом!\\nПусть будет тепло ❤️ | я тебя люблю\n"
                    "• Можно пропустить любое поле через «-».\n"
                    "• Или отправить одну строку — поменяется только пожелание снизу."
                ),
            })
    elif cmd == "/music":
        tg_call("sendMessage", {
            "chat_id": chat_id,
            "text": (
                "Просто пришли сюда MP3, аудиофайл или голосовое сообщение (до 15 МБ) — "
                "я спрошу, к какой открытке его прикрепить."
            ),
        })
    elif cmd == "/reset":
        DATA.setdefault("users", {}).pop(str(user_id), None)
        save_data(DATA)
        PENDING_STATE.pop(str(user_id), None)
        tg_call("sendMessage", {
            "chat_id": chat_id,
            "text": "Сбросил твои тексты и музыку к стандартным.",
        })
        send_menu(chat_id, user_id)
    else:
        send_menu(chat_id, user_id)


def main() -> None:
    global BOT_USERNAME
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        me = tg_call("getMe", timeout=15)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print("Не удалось подключиться к api.telegram.org (таймаут/блокировка соединения).")
        print("Что сделать:")
        print("  1) Включи VPN (режим TUN / системный прокси), ЛИБО")
        print("  2) Укажи локальный прокси VPN в файле .env, например:")
        print("     HTTPS_PROXY=http://127.0.0.1:10809")
        print("  3) Или запусти bot.py на зарубежном хостинге/VPS.")
        print(f"Детали: {type(exc).__name__}")
        sys.exit(1)
    if not me.get("ok"):
        print("Не удалось авторизоваться в Telegram API:", me.get("description", "unknown error"))
        sys.exit(1)

    username = me["result"].get("username", "")
    if not BOT_USERNAME and username:
        BOT_USERNAME = username
    print(f"Бот запущен: @{username}")
    print(f"Mini App URL: {WEBAPP_URL}")

    start_audio_server()

    try:
        tg_call("setMyCommands", {
            "commands": [
                {"command": "start", "description": "Меню всех 3D-открыток"},
                {"command": "tree", "description": "Новогодняя ёлка с сердцем и звездой"},
                {"command": "bloom", "description": "3D-роза"},
                {"command": "lilies", "description": "Букет сияющих лилий"},
                {"command": "text_tree", "description": "Изменить текст на ёлке"},
                {"command": "text_bloom", "description": "Изменить текст на розе"},
                {"command": "text_lilies", "description": "Изменить текст на лилиях"},
                {"command": "music", "description": "Прикрепить свою музыку"},
                {"command": "reset", "description": "Сбросить тексты и музыку"},
            ]
        })
    except Exception as exc:
        print(f"Примечание: команды меню не обновлены ({exc}).")

    try:
        tg_call("setChatMenuButton", {
            "menu_button": {
                "type": "web_app",
                "text": "Открытки",
                "web_app": {"url": f"{WEBAPP_URL}/index.html"},
            }
        })
    except Exception as exc:
        print(f"Примечание: menu_button не установлен ({exc}).")

    offset = 0
    while True:
        try:
            res = tg_call("getUpdates", {
                "offset": offset,
                "timeout": 25,
                "allowed_updates": ["message", "inline_query", "callback_query"],
            }, timeout=35)
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    handle_message(upd["message"])
                elif "inline_query" in upd:
                    iq = upd["inline_query"]
                    uid = (iq.get("from") or {}).get("id", 0)
                    handle_inline_query(iq["id"], uid, iq.get("query") or "")
                elif "callback_query" in upd:
                    handle_callback_query(upd["callback_query"])
        except KeyboardInterrupt:
            print("\nБот остановлен.")
            break
        except urllib.error.HTTPError as err:
            print(f"HTTP {err.code}: повтор через 3 сек...")
            time.sleep(3)
        except Exception as exc:
            print(f"Ошибка соединения ({exc}): повтор через 3 сек...")
            time.sleep(3)


if __name__ == "__main__":
    main()
