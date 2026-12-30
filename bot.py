#!/usr/bin/env python3
"""
Telegram-бот для отправки 3D ASCII-открыток как Telegram Mini App.
Работает на стандартной библиотеке Python 3 (без pip install).
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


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


load_env(Path(__file__).resolve().parent / ".env")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").strip().rstrip("/")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
MINI_APP_SHORT_NAME = os.environ.get("MINI_APP_SHORT_NAME", "").strip()

if not BOT_TOKEN or "ExampleReplace" in BOT_TOKEN:
    print("Ошибка: укажи настоящий BOT_TOKEN в файле .env (получить у @BotFather).")
    sys.exit(1)

if not WEBAPP_URL.startswith("https://") or "YOUR_GITHUB_USERNAME" in WEBAPP_URL:
    print("Ошибка: укажи настоящий HTTPS WEBAPP_URL в файле .env (например https://user.github.io/postcards).")
    sys.exit(1)

API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"


def tg_call(method: str, payload: dict | None = None, timeout: int = 35) -> dict:
    url = f"{API_BASE}/{method}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def url_bloom(gift: bool = True) -> str:
    return f"{WEBAPP_URL}/bloom.html?gift=1" if gift else f"{WEBAPP_URL}/bloom.html"


def url_lilies(gift: bool = True) -> str:
    return f"{WEBAPP_URL}/lilies.html?gift=1" if gift else f"{WEBAPP_URL}/lilies.html"


def direct_link(kind: str) -> str:
    if BOT_USERNAME and MINI_APP_SHORT_NAME:
        return f"https://t.me/{BOT_USERNAME}/{MINI_APP_SHORT_NAME}?startapp={kind}"
    if BOT_USERNAME:
        return f"https://t.me/{BOT_USERNAME}?start={kind}"
    return url_bloom(True) if kind == "bloom" else url_lilies(True)


def send_menu(chat_id: int) -> None:
    text = (
        "✨ Выбери 3D-открытку:\n\n"
        "• /bloom — роза «с тобой даже тишина цветёт»\n"
        "• /lilies — сияющие лилии «В твоём свете расцветает всё вокруг.»\n\n"
        "Чтобы отправить как отдельный подарок (как в видео), просто перешли "
        "сообщение из /bloom или /lilies — или введи @имя_бота прямо в нужном чате."
    )
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть розу", "web_app": {"url": url_bloom(True)}}],
                [{"text": "Открыть лилии", "web_app": {"url": url_lilies(True)}}],
                [{"text": "Открыть галерею", "web_app": {"url": f"{WEBAPP_URL}/index.html"}}],
            ]
        },
    })


def send_gift_bloom(chat_id: int) -> None:
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": "с тобой даже тишина цветёт",
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "открыть", "web_app": {"url": url_bloom(True)}}],
            ]
        },
    })


def send_gift_lilies(chat_id: int) -> None:
    tg_call("sendMessage", {
        "chat_id": chat_id,
        "text": "В твоём свете расцветает всё вокруг.",
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "Открыть подарок", "web_app": {"url": url_lilies(True)}}],
            ]
        },
    })


def handle_inline_query(query_id: str) -> None:
    results = [
        {
            "type": "article",
            "id": "gift-bloom",
            "title": "Роза — с тобой даже тишина цветёт",
            "description": "3D ASCII-роза с раскрытием и разлётом частиц",
            "input_message_content": {
                "message_text": "с тобой даже тишина цветёт",
            },
            "reply_markup": {
                "inline_keyboard": [
                    [{"text": "открыть", "url": direct_link("bloom")}],
                ]
            },
        },
        {
            "type": "article",
            "id": "gift-lilies",
            "title": "Сияющие лилии — В твоём свете расцветает всё вокруг",
            "description": "3D ASCII-букет лилий, вырастающий снизу",
            "input_message_content": {
                "message_text": "В твоём свете расцветает всё вокруг.",
            },
            "reply_markup": {
                "inline_keyboard": [
                    [{"text": "Открыть подарок", "url": direct_link("lilies")}],
                ]
            },
        },
    ]
    tg_call("answerInlineQuery", {
        "inline_query_id": query_id,
        "results": results,
        "cache_time": 10,
    })


def handle_message(msg: dict) -> None:
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    text = (msg.get("text") or "").strip()
    if not text:
        return

    cmd = text.split()[0].split("@")[0].lower()
    arg = text.split(maxsplit=1)[1].strip().lower() if len(text.split()) > 1 else ""

    if cmd == "/start":
        if arg in ("bloom", "rose"):
            send_gift_bloom(chat_id)
        elif arg in ("lilies", "lily"):
            send_gift_lilies(chat_id)
        else:
            send_menu(chat_id)
    elif cmd in ("/bloom", "/gift_bloom", "/rose"):
        send_gift_bloom(chat_id)
    elif cmd in ("/lilies", "/gift_lilies", "/lily"):
        send_gift_lilies(chat_id)
    elif cmd in ("/menu", "/help"):
        send_menu(chat_id)
    else:
        send_menu(chat_id)


def main() -> None:
    global BOT_USERNAME
    # Ensure clean UTF-8 output on Windows consoles
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    me = tg_call("getMe")
    if not me.get("ok"):
        print("Не удалось авторизоваться в Telegram API:", me.get("description", "unknown error"))
        sys.exit(1)

    username = me["result"].get("username", "")
    if not BOT_USERNAME and username:
        BOT_USERNAME = username
    print(f"Бот запущен: @{username}")
    print(f"Mini App URL: {WEBAPP_URL}")

    # Set chat menu button so the gallery opens directly from Telegram's bottom button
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
                "allowed_updates": ["message", "inline_query"],
            }, timeout=35)
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    handle_message(upd["message"])
                elif "inline_query" in upd:
                    handle_inline_query(upd["inline_query"]["id"])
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
