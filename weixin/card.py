"""Offline, deterministic editorial cards for the selected edition or one story."""

import io
import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import qrcode
from qrcode.exceptions import DataOverflowError

from briefing_chat import COUNTRIES, stories
from weixin.edition import clean, country, facts_of, references, RISKS

ASSETS = Path(__file__).with_name("assets")
PAPER = "#FAF8F2"
INK = "#102F32"
TEAL = "#03685E"
MINT = "#99E9C5"
SUB = "#435F61"
GOLD = "#FFBE51"
WIDTH = 1080
FONT = ASSETS / "LatamBriefSC-Bold.otf"


@lru_cache(maxsize=2)
def borders():
    return json.loads((ASSETS / "latam.json").read_text())


def _map(draw, selected):
    # Simple equirectangular projection of the Natural Earth 1:110m outlines.
    def xy(lon, lat):
        return (672 + (lon + 118) * 4.16, 40 + (34 - lat) * 3.8)

    for lon in range(-125, -19, 15):
        draw.line([xy(lon, -64), xy(lon, 45)], fill="#204846", width=1)
    for lat in range(-60, 46, 15):
        draw.line([xy(-127, lat), xy(-18, lat)], fill="#204846", width=1)
    for code, parts in borders().items():
        fill = GOLD if code in selected else "#49998A"
        for ring in parts:
            draw.polygon([xy(lon, lat) for lon, lat in ring], fill=fill, outline=INK, width=1)


def _wrap(font, text, width, count):
    lines = []
    current = ""
    for word in re.findall(r"[a-zA-ZÀ-ÿ0-9'’.-]+\s*|.\s*", text):
        if current and font.getlength(current + word) > width:
            lines.append(current.rstrip())
            current = ""
            if len(lines) == count:
                break
        if font.getlength(word) > width:
            for c in word:
                if font.getlength(current + c) > width:
                    lines.append(current)
                    current = ""
                current += c
        else:
            current += word
        if len(lines) >= count:
            break
    if current:
        lines.append(current.rstrip())
    if len(lines) > count or (len(lines) == count and not current):
        lines = lines[:count]
        while lines[-1] and font.getlength(lines[-1] + "…") > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    # Balance two-line Chinese headlines and prefer a clause boundary.
    if len(lines) == 2 and count <= 3 and not lines[1].endswith("…") and re.search("[一-龥]", text):
        candidates = []
        for i in range(1, len(text)):
            if text[i] in "，。！？、：；）”" or (text[i - 1].isascii() and text[i].isascii()):
                continue
            first, second = text[:i].rstrip(), text[i:].lstrip()
            a, b = font.getlength(first), font.getlength(second)
            if max(a, b) <= width and min(a, b) > width * 0.28:
                candidates.append(
                    (abs(a - b) - (width * 0.48 if first[-1] in "，：；" else 0), first, second)
                )
        if candidates:
            _, a, b = min(candidates)
            return [a, b]
    return lines


def render(edition):
    bundle = edition.bundle
    items = [(n, stories(bundle)[n - 1]) for n in edition.ids]
    single = len(items) == 1
    raw = bundle.get("quality", {}).get("mode") == "extractive"
    day = date.fromisoformat(bundle["report_date"])
    codes = {COUNTRIES[country(s)][0].upper() for _, s in items if country(s) in COUNTRIES}
    sources = {r[0] for _, s in items for r in references(bundle, s)}
    height = 1420 if single else 530 + 304 * min(3, len(items))
    im = Image.new("RGB", (WIDTH, height), PAPER)
    d = ImageDraw.Draw(im)

    @lru_cache(maxsize=16)
    def font(size):
        return ImageFont.truetype(str(FONT), size, layout_engine=ImageFont.Layout.BASIC)

    def label(x, y, txt, size, color):
        d.text((x, y), txt, fill=color, font=font(size), anchor="lt")

    def block(x, y, txt, size, width, lines, color):
        for row in _wrap(font(size), clean(txt), width, lines):
            label(x, y, row, size, color)
            y += int(1.34 * size)
        return y

    d.rectangle((0, 0, WIDTH, 406), fill=INK)
    _map(d, codes)
    for i, h in enumerate([22, 38, 30]):
        d.rectangle((61 + i * 16, 91 - h, 70 + i * 16, 91), fill=GOLD if i == 1 else MINT)
    demo = bundle.get("quality", {}).get("mode") == "demo"
    label(123, 60, "LATAM   /   DAILY" + ("    ·    演示" if demo else ""), 29, MINT)
    label(55, 132, "拉美日报", 102, PAPER)
    label(
        62, 271, day.strftime("%Y.%m.%d") + "     星期" + "一二三四五六日"[day.weekday()], 35, PAPER
    )
    line = (
        f"第 {items[0][0]:02d} 条  ·  {country(items[0][1])}" if single else f"{len(items)} 条要闻"
    )
    if sources:
        line += f"    /    {len(sources)} 家媒体"
    block(62, 335, line, 28, 552, 1, MINT)
    d.rectangle((0, 403, WIDTH, 410), fill=GOLD)
    if not single:
        for j, (n, s) in enumerate(items[:3]):
            top = 411 + j * 304
            if j:
                d.line([(58, top), (1020, top)], fill="#D3DCD5", width=2)
            label(57, top + 47, f"{n:02d}", 50, TEAL)
            refs = references(bundle, s)
            row = [country(s), RISKS.get(s.get("risk")), refs[0][0] if refs else None]
            block(155, top + 48, "   /   ".join(filter(None, row)), 28, 859, 1, TEAL)
            title = clean(s.get("title"), 300)
            size = 43 if font(47).getlength(title) > 2430 else 47
            end = block(151, top + 102, title, size, 865, 3, INK)
            facts = facts_of(s)
            if end <= top + 230 and facts:
                block(153, top + 240, facts[0], 28, 859, 1, SUB)
    else:
        n, s = items[0]
        refs = references(bundle, s)
        title = clean(s.get("title"), 300)
        y = block(60, 464, title, 52, 954, 3, INK)
        facts = facts_of(s)
        y += 26
        if facts:
            y = block(60, y, " ".join(facts), 36, 950, 5, SUB) + 27
        if not raw and s.get("why_it_matters"):
            label(60, y, "影响", 30, TEAL)
            block(60, y + 46, s["why_it_matters"], 35, 950, max(1, (1060 - y) // 47), INK)
        d.line([(60, 1114), (1020, 1114)], fill="#CAD6CE", width=2)
        row = refs[0] if refs else ("未保存来源", "", None)
        name, stamp, url = row
        block(60, 1160, name, 37, 712, 2, TEAL)
        if stamp:
            label(60, 1260, stamp, 26, SUB)
        if url and len(url) <= 420:
            qr = qrcode.QRCode(
                border=3, box_size=1, error_correction=qrcode.constants.ERROR_CORRECT_M
            )
            qr.add_data(url)
            try:
                matrix = qr.get_matrix()
                scale = 240 // len(matrix)
                left = 1020 - scale * len(matrix)
                y = 1135
                if scale >= 3:
                    d.rectangle((left, y, 1020, y + len(matrix) * scale), fill="white")
                    for i, row in enumerate(matrix):
                        for j, on in enumerate(row):
                            if on:
                                x0 = left + j * scale
                                y0 = y + i * scale
                                d.rectangle((x0, y0, x0 + scale - 1, y0 + scale - 1), fill=INK)
            except DataOverflowError:
                pass
    bottom = height - 75
    foot = "资料摘录  ·  未经核实，未研判风险" if raw else "原文及分析见微信正文"
    if demo:
        foot = "虚构示例  ·  仅展示排版"
    label(60, bottom, foot, 26, SUB)
    if not single:
        label(807, bottom, f"精选  {min(3, len(items))}  /  {len(items)}", 26, TEAL)
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=91, subsampling=0, optimize=True)
    return out.getvalue()
