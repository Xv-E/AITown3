"""The language the game is played in, and the translation tables that go with it.

Names of people, places and things stay English everywhere inside the game: they are ids
in the world graph and in the rules. What changes with the language:

- every model call is told to write what people will read in that language (and which
  display name to use for each id, from the world's table);
- the client gets the server's tables (``tables(lang)``) and shows its messages, the
  world's names and descriptions translated.

Tables live in ``lang/<lang>/``: ``server.json`` for messages the server writes,
``content.json`` for the content packs, ``worlds/<world id>.json`` for one world.
Each maps the English text (``{}`` marks a hole) to the translation.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parent.parent
LANG_DIR = ROOT / "lang"
LANGUAGES = {"en": "English", "zh": "Simplified Chinese (简体中文)"}

_lock = threading.Lock()
_current = os.getenv("AITOWN_LANG", "en").strip().lower() or "en"
_world_id = ""
_cache: Dict[str, Dict[str, str]] = {}


def current() -> str:
    return _current if _current in LANGUAGES else "en"


def set_language(lang: str) -> str:
    global _current
    lang = (lang or "en").strip().lower()
    if lang not in LANGUAGES:
        raise ValueError(f"unknown language {lang!r} (known: {', '.join(LANGUAGES)})")
    with _lock:
        _current = lang
    return lang


def set_world(world_id: str) -> None:
    """The world now loaded, whose names table the prompts and the client use."""
    global _world_id
    with _lock:
        _world_id = (world_id or "").strip()


def world_id() -> str:
    return _world_id


def _load(path: Path) -> Dict[str, str]:
    key = str(path)
    if key in _cache:
        return _cache[key]
    table: Dict[str, str] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        table = {str(k): str(v) for k, v in raw.items() if not str(k).startswith("_") and isinstance(v, str)}
    except (OSError, ValueError):
        table = {}
    _cache[key] = table
    return table


def reload() -> None:
    _cache.clear()


def tables(lang: str | None = None) -> Dict[str, str]:
    """Everything the client should know for ``lang``: server messages, content, world."""
    lang = lang or current()
    if lang == "en":
        return {}
    base = LANG_DIR / lang
    out: Dict[str, str] = {}
    out.update(_load(base / "content.json"))
    out.update(_load(base / "server.json"))
    if _world_id:
        out.update(_load(base / "worlds" / f"{_world_id}.json"))
    return out


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_' -]*$")


def glossary(lang: str | None = None) -> Dict[str, str]:
    """id -> display name: the loaded world's people, places and things (its short entries)."""
    lang = lang or current()
    if lang == "en" or not _world_id:
        return {}
    table = _load(LANG_DIR / lang / "worlds" / f"{_world_id}.json")
    return {k: v for k, v in table.items() if "{}" not in k and len(k) <= 24 and _ID_RE.match(k) and k[0].isupper()}


_CJK = re.compile(r"[\u4e00-\u9fff]")


def id_of(said: str) -> str:
    """The id behind a display name in the language being played ("水" -> "water", "广场的水龙头" -> "water_tap").
    An exact name wins, then the longest one mentioned. Anything else comes back as it was."""
    word = str(said or "").strip()
    if not _CJK.search(word):
        return word
    ids = [(v, k) for k, v in tables().items() if v and len(k) <= 24 and _ID_RE.match(k)]
    hits = [(v == word, len(v), k[:1].islower(), k) for v, k in ids if v in word]
    return max(hits)[3] if hits else word


def ids_in(said: str) -> list[str]:
    """The world's ids whose display names a sentence mentions ("密室里有戒指吗" -> ["BlackthornRing", "Vault"]).
    People shorten names, so the last two characters of a longer one are enough (戒指 for 黑荆戒指).
    What NPCs remember is written with the ids, so this is how a question finds it."""
    text = str(said or "")
    if not _CJK.search(text):
        return []
    return sorted(k for k, v in glossary().items()
                  if len(v) >= 2 and _CJK.search(v) and (v in text or (len(v) > 2 and v[-2:] in text)))


def display_names(*ids: str) -> set[str]:
    """What people call these things in the language being played (empty in English)."""
    table = tables()
    return {table[i] for i in ids if table.get(i)}


def prompt_rule(lang: str | None = None) -> str:
    """The note every model call gets when the game is not in English ('' in English)."""
    lang = lang or current()
    if lang == "en":
        return ""
    names = glossary(lang)
    glossary_text = ""
    if names:
        pairs = "; ".join(f"{k}={v}" for k, v in sorted(names.items()))
        glossary_text = (
            "\nWhen you mention these in that prose, call them by their display names: "
            f"{pairs}."
        )
    return (
        f"LANGUAGE: the game is played in {LANGUAGES[lang]}. Write everything a person will "
        f"read (speech, thoughts, reasons, plans, summaries, descriptions, titles, news) in "
        f"{LANGUAGES[lang]}, whatever language the rest of these instructions are in. "
        "Anything that names a person, place, item, action or option the game must look up "
        "(JSON keys, ids, targets, item names, enum values, tool arguments) stays exactly as "
        "given, in English."
        f"{glossary_text}"
    )


def with_language(messages: list) -> list:
    """``messages`` with the language rule added to the system message (unchanged in English)."""
    rule = prompt_rule()
    if not rule or not messages:
        return messages
    out = [dict(m) for m in messages]
    first = out[0]
    if first.get("role") == "system" and isinstance(first.get("content"), str):
        first["content"] = f"{first['content']}\n\n{rule}"
    else:
        out.insert(0, {"role": "system", "content": rule})
    return out
