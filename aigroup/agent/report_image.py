"""40.0 认真查的完整报告 → 一张长图（她不发链接，长内容也不刷屏：群里说几句结论，细节都在图里）。

只用 Pillow 画字和色块；要一个中文字体（和 net/overlay.py 一样找：net.font_file，或者系统里的 Noto CJK / 文泉驿 / 微软雅黑）。
没有 Pillow 或找不到字体时返回 None，调用方就只发文字。
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path

log = logging.getLogger("aigroup.agent")

W, PAD = 1080, 64
BG, INK, SOFT, FAINT = (250, 249, 246), (31, 35, 40), (92, 99, 110), (150, 156, 166)
ACCENT, TINT, RULE = (46, 94, 170), (234, 240, 250), (226, 224, 218)
WARN, WARN_TINT = (164, 98, 22), (252, 244, 228)
MAX_H = 15000

REGULAR = ["C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
           "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
           "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/System/Library/Fonts/PingFang.ttc"]
BOLD = ["C:/Windows/Fonts/msyhbd.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"]


def _fonts(prefer: str = "") -> tuple[str, str] | None:
    from aigroup.net.overlay import find_font
    reg = next((f for f in ([prefer] if prefer else []) + REGULAR if f and Path(f).is_file()), None) or find_font(prefer)
    if not reg:
        return None
    bold = next((f for f in BOLD if Path(f).is_file()), None) or reg
    return reg, bold


_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+\-/:#@]*")
_NO_HEAD = "，。、；：！？）】》”’%,.;:!?)]"            # 这些标点不放在行首


def wrap(draw, text: str, font, width: int) -> list[str]:
    """按宽度断行：中文按字断，英文单词和数字整个不拆（太长的才拆），行首不放标点。"""
    lines: list[str] = []
    for para in str(text or "").split("\n"):
        units, i = [], 0
        while i < len(para):
            m = _WORD.match(para, i)
            if m:
                units.append(m.group(0))
                i = m.end()
            else:
                units.append(para[i])
                i += 1
        cur = ""
        for u in units:
            if draw.textlength(cur + u, font=font) <= width or not cur:
                if not cur and draw.textlength(u, font=font) > width:        # 一个词就超宽（长网址）：按字拆
                    for ch in u:
                        if draw.textlength(cur + ch, font=font) > width and cur:
                            lines.append(cur)
                            cur = ch
                        else:
                            cur += ch
                    continue
                cur += u
            elif u in _NO_HEAD:
                cur += u                                                      # 标点挤在行尾，不换到下一行开头
            else:
                lines.append(cur.rstrip())
                cur = u.lstrip()
        if cur.strip():
            lines.append(cur.rstrip())
    return lines


class _Canvas:
    def __init__(self, reg: str, bold: str):
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
        self.im = Image.new("RGB", (W, MAX_H), BG)
        self.d = ImageDraw.Draw(self.im)
        self._F, self.reg, self.bold = ImageFont, reg, bold
        self._cache: dict = {}
        self.y = 0

    def font(self, size: int, bold: bool = False):
        k = (size, bold)
        if k not in self._cache:
            self._cache[k] = self._F.truetype(self.bold if bold else self.reg, size)
        return self._cache[k]

    def text(self, s: str, size: int, color=INK, bold: bool = False, x: int = PAD, width: int | None = None,
             gap: float = 1.5, after: int = 0) -> int:
        """从 self.y 往下写一段，返回写了几行。超出最大高度就不再写。"""
        f = self.font(size, bold)
        lines = wrap(self.d, s, f, (width or (W - x - PAD)) - size // 2)          # 留半个字：行尾挂的标点不顶出边
        lh = int(size * gap)
        for ln in lines:
            if self.y + lh > MAX_H - 200:
                break
            self.d.text((x, self.y), ln, font=f, fill=color)
            self.y += lh
        self.y += after
        return len(lines)

    def height(self, s: str, size: int, bold: bool, width: int, gap: float = 1.5) -> int:
        return len(wrap(self.d, s, self.font(size, bold), width - size // 2)) * int(size * gap)


def render_report(rep: dict, meta: str = "", by: str = "", font_file: str = "", label: str = "调研报告") -> bytes | None:
    """rep：{title, verdict, summary[], sections[{h, points[{text, cite[]}]}], disagree[], unknowns[], sources[{n, site, title, date}]}。
    label（41.0）：左上角那行小字（年度回顾也用这个画法，写“年度回顾”）。"""
    try:
        from PIL import Image  # type: ignore  # noqa: F401
    except Exception:  # noqa: BLE001
        log.info("没装 Pillow：报告长图没画")
        return None
    fs = _fonts(font_file)
    if not fs:
        log.info("找不到中文字体：报告长图没画（Linux 上装 fonts-noto-cjk，或者写 net.font_file）")
        return None
    try:
        c = _Canvas(*fs)
        d = c.d
        # ---- 头 ----
        d.rectangle([0, 0, W, 14], fill=ACCENT)
        c.y = 70
        c.text(str(label or "调研报告")[:12], 26, ACCENT, bold=True, after=14)
        c.text(str(rep.get("title") or "调研")[:40], 56, INK, bold=True, gap=1.32, after=14)
        if meta:
            c.text(meta, 26, SOFT, after=6)
        c.y += 26
        # ---- 一句话结论 ----
        verdict = str(rep.get("verdict") or "").strip()
        if verdict:
            inner = W - 2 * PAD - 72
            h = c.height(verdict, 36, True, inner, 1.5) + 64
            d.rounded_rectangle([PAD, c.y, W - PAD, c.y + h], radius=22, fill=TINT)
            d.rounded_rectangle([PAD, c.y, PAD + 10, c.y + h], radius=5, fill=ACCENT)
            y0 = c.y
            c.y += 32
            c.text(verdict, 36, INK, bold=True, x=PAD + 40, width=inner)
            c.y = y0 + h + 44
        # ---- 要点 ----
        pts = [str(x).strip() for x in (rep.get("summary") or []) if str(x).strip()][:6]
        if pts:
            c.text("先说要紧的", 30, SOFT, bold=True, after=18)
            for i, p in enumerate(pts, 1):
                d.ellipse([PAD, c.y + 6, PAD + 40, c.y + 46], fill=ACCENT)
                num = str(i)
                f = c.font(26, True)
                d.text((PAD + 20 - d.textlength(num, font=f) / 2, c.y + 8), num, font=f, fill=(255, 255, 255))
                c.text(p, 33, INK, x=PAD + 62, gap=1.55, after=20)
            c.y += 14
        # ---- 分节 ----
        for sec in (rep.get("sections") or [])[:6]:
            points = [p for p in (sec.get("points") or []) if isinstance(p, dict) and str(p.get("text") or "").strip()][:6]
            if not points:
                continue
            d.line([PAD, c.y, W - PAD, c.y], fill=RULE, width=2)
            c.y += 40
            c.text(str(sec.get("h") or "")[:30], 40, INK, bold=True, gap=1.35, after=20)
            for p in points:
                d.ellipse([PAD + 6, c.y + 19, PAD + 18, c.y + 31], fill=ACCENT)
                cite = "".join(f"[{n}]" for n in (p.get("cite") or [])[:4])
                c.text(str(p["text"]).strip() + (f"  {cite}" if cite else ""), 32, INK, x=PAD + 40, gap=1.55, after=16)
            c.y += 22
        # ---- 说法不一样 / 没查到 ----
        for label, key, col, tint in (("说法不一样的地方", "disagree", WARN, WARN_TINT), ("没查到 / 说不准的", "unknowns", SOFT, (240, 239, 235))):
            items = [str(x).strip() for x in (rep.get(key) or []) if str(x).strip()][:5]
            if not items:
                continue
            inner = W - 2 * PAD - 80
            h = 30 * 1.5 + 22 + sum(c.height("· " + it, 30, False, inner, 1.55) + 10 for it in items) + 56
            h = int(h)
            d.rounded_rectangle([PAD, c.y, W - PAD, c.y + h], radius=22, fill=tint)
            y0 = c.y
            c.y += 30
            c.text(label, 30, col, bold=True, x=PAD + 40, width=inner, after=14)
            for it in items:
                c.text("· " + it, 30, INK, x=PAD + 40, width=inner, gap=1.55, after=10)
            c.y = y0 + h + 36
        # ---- 来源 ----
        srcs = [s for s in (rep.get("sources") or []) if isinstance(s, dict)][:18]
        if srcs:
            d.line([PAD, c.y, W - PAD, c.y], fill=RULE, width=2)
            c.y += 36
            c.text("来源", 30, SOFT, bold=True, after=14)
            for s in srcs:
                line = f"[{s.get('n', '')}] {s.get('site') or ''}"
                if s.get("title"):
                    line += f" · {str(s['title'])[:44]}"
                if s.get("date"):
                    line += f" · {s['date']}"
                if s.get("opened") is False:
                    line += "（只看了摘要）"
                c.text(line, 25, SOFT, gap=1.5, after=6)
            c.y += 16
        # ---- 尾 ----
        c.y += 20
        if str(label or "") == "年度回顾":
            c.text((f"{by}数的 · " if by else "") + "都是照这个群的聊天记录数出来的，没有编", 24, FAINT, after=0)
        else:
            c.text((f"{by}查的 · " if by else "") + "数字和原话都来自上面的来源，过几天可能就变了", 24, FAINT, after=0)
        c.y += 64
        out = io.BytesIO()
        c.im.crop((0, 0, W, min(MAX_H, c.y))).save(out, "PNG")
        return out.getvalue()
    except Exception as e:  # noqa: BLE001
        log.info("报告长图没画成：%s", e)
        return None
