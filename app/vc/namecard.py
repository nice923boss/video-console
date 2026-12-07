"""Animated name card (web/js/lib/namecard.js): the card's words and colours, as a "namecard" job takes them and
as a media item keeps them in item["namecard"] so the inspector can edit and render it again."""
from __future__ import annotations

import re
from typing import Any

from .util import AppError

DEFAULTS = {"unit": "", "name": "", "title": "", "unitFill": "#FFFFFF", "unitInk": "#1B3D6E",
            "nameFill": "#1E2B3C", "nameInk": "#FFFFFF", "strip": "#3A9AD9", "len": 5.5}
TEXTS = {"unit": 60, "name": 30, "title": 30}
TEXT_LABELS = {"unit": "單位", "name": "姓名", "title": "職稱"}
COLORS = ("unitFill", "unitInk", "nameFill", "nameInk", "strip")
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
MIN_LEN, MAX_LEN = 1.0, 30.0


def clean_card(v: Any) -> dict:
    """The card's fields checked: texts trimmed and capped, colours #RRGGBB, len 1 to 30 seconds."""
    if not isinstance(v, dict):
        raise AppError("人名字卡資料格式不正確")
    out: dict = {}
    for key, cap in TEXTS.items():
        text = v.get(key, DEFAULTS[key])
        if not isinstance(text, str):
            raise AppError("人名字卡的文字格式不正確")
        text = " ".join(text.split())
        if len(text) > cap:
            raise AppError(f"人名字卡的{TEXT_LABELS[key]}最多 {cap} 個字")
        out[key] = text
    if not out["name"]:
        raise AppError("請輸入姓名")
    for key in COLORS:
        color = v.get(key, DEFAULTS[key])
        if not isinstance(color, str) or not HEX.match(color):
            raise AppError("人名字卡的顏色格式不正確（要是 #RRGGBB）")
        out[key] = color.upper()
    length = v.get("len", DEFAULTS["len"])
    if isinstance(length, bool) or not isinstance(length, (int, float)) or not MIN_LEN <= length <= MAX_LEN:
        raise AppError(f"人名字卡的秒數要在 {MIN_LEN:g} 到 {MAX_LEN:g} 秒之間")
    out["len"] = round(float(length), 2)
    return out


def card_label(card: dict) -> str:
    return "　".join(x for x in (card.get("name"), card.get("title")) if x)
