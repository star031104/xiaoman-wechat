"""34.0 截图先过 OCR：看图模型看模糊的字会自己“补”，引用图上原文只认 OCR 抽到的。

用 rapidocr 3.9+（PP-OCRv6 small，ONNX Runtime，CPU，模型随 pip 包带着）；没装就什么都不做。
- 36.4 从 rapidocr_onnxruntime（PP-OCRv4 mobile）换过来：群里 40 张真实截图里，英文词间空格、形近字（硕士 / 硕土、
  虎扑 / 虎补、大白兔 / 大白免）、中英混排、引号括号都认得更对；2 核服务器上一张中位约 1.9 秒（旧的 1.0 秒）。
  PP-OCRv6 medium 在 2 核上一张 10 秒以上，不用。
- 36.5 检测框门槛 0.5 → 0.4：聊天截图里“名字：话”前面的名字（字小、颜色浅）以前会漏，降了能认出来；
  代价是多出一些单个的符号 / 字母（“#”“Q”“0”），只有一个字、又不是汉字的行直接丢掉。
  试过 unclip_ratio 2.0（框放大）：形近字反而认错（硕士 → 硕土），不用。
- 41.0 竖长的截图（长聊天记录、长帖子、长网页）先切块再认：以前一律把最长边缩到 1600，一张 1080×6000 的长图缩完只有
  288 像素宽，一行字剩几个像素，基本认不出。现在高是宽的 2.6 倍以上（而且高过 1600）的图，把宽缩到 ≤1200，
  从上到下每 1500 像素一块（相邻重叠 120，免得一行字正好被切开），一块一块认，位置换算回整张图；最多 8 块，
  再长的只认前 8 块（tall_info 里写明）。2 核服务器上一块约 2 秒。
"""
from __future__ import annotations

import io
import logging
import re
import threading

log = logging.getLogger("aigroup.ocr")
_engine = None
_lock = threading.Lock()
_broken = False
PARAMS = {"Det.box_thresh": 0.4}
CJK = re.compile(r"[一-鿿]")
TALL_RATIO = 2.6          # 高是宽的这么多倍以上（而且高过 1600）算竖长图；手机一屏的截图是 2.2 上下，不算
TILE_W = 1200             # 竖长图先把宽缩到这么宽（本来就窄的不放大）
TILE_H = 1500             # 每块这么高
TILE_OVERLAP = 120        # 相邻两块重叠这么多
MAX_TILES = 8             # 最多认这么多块


def is_tall(w: int, h: int) -> bool:
    return bool(w and h and h > 1600 and h >= TALL_RATIO * w)


def tall_plan(w: int, h: int, tile_h: int = TILE_H, overlap: int = TILE_OVERLAP) -> tuple[float, list[tuple[int, int]]]:
    """竖长图怎么切 → (缩放比例, [(y0, y1), …]，是缩放以后的像素)。不是竖长图返回 (1.0, [])。"""
    if not is_tall(w, h):
        return 1.0, []
    scale = min(1.0, TILE_W / w)
    hh = int(h * scale)
    out, y = [], 0
    while y < hh:
        y1 = min(hh, y + tile_h)
        out.append((y, y1))
        if y1 >= hh:
            break
        y = y1 - overlap
    if len(out) >= 2 and out[-1][1] - out[-1][0] < overlap * 2:      # 最后剩一小条：并进上一块
        out[-2] = (out[-2][0], out[-1][1])
        out.pop()
    return scale, out


def tall_info(data: bytes) -> dict:
    """这张图是不是竖长图、要切几块：{"tall", "w", "h", "total"（该切几块）, "tiles"（实际认几块）, "cut"（只认了前面的）}。"""
    try:
        from PIL import Image
        w, h = Image.open(io.BytesIO(data)).size
    except Exception:  # noqa: BLE001
        return {"tall": False, "w": 0, "h": 0, "total": 0, "tiles": 0, "cut": False}
    _, plan = tall_plan(w, h)
    return {"tall": bool(plan), "w": w, "h": h, "total": len(plan), "tiles": min(len(plan), MAX_TILES),
            "cut": len(plan) > MAX_TILES}


def split_tall(data: bytes, max_tiles: int = 6, tile_h: int = 1400) -> tuple[list[bytes], dict]:
    """给看图模型用：竖长图从上到下切成几张 JPEG（不重叠得太多，一张图模型最多看 1024 个 token，切小一点字才看得清）。
    不是竖长图返回 ([], {...})。meta 和 tall_info 一样，tiles 是这里实际给出的张数。"""
    info = tall_info(data)
    if not info["tall"]:
        return [], info
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return [], {**info, "tall": False}
    scale, plan = tall_plan(im.size[0], im.size[1], tile_h=tile_h, overlap=60)
    if scale < 1.0:
        im = im.resize((max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale))))
    out = []
    for y0, y1 in plan[:max_tiles]:
        b = io.BytesIO()
        im.crop((0, y0, im.size[0], y1)).save(b, "JPEG", quality=85)
        out.append(b.getvalue())
    return out, {**info, "total": len(plan), "tiles": len(out), "cut": len(plan) > len(out)}


def ocr_wait(data: bytes) -> float:
    """OCR 最多等几秒：平常 12 秒；竖长图一块约 2～4 秒，按块数放宽（最多 40 秒）。"""
    info = tall_info(data)
    return 12.0 if not info["tall"] else min(40.0, 8.0 + 4.0 * info["tiles"])


def _get():
    global _engine, _broken
    if _engine is None and not _broken:
        with _lock:
            if _engine is None and not _broken:
                try:
                    from rapidocr import RapidOCR
                    _engine = RapidOCR(params=dict(PARAMS))
                    logging.getLogger("RapidOCR").setLevel(logging.ERROR)   # 它自己打彩色 INFO / “没认出字”的 WARNING，太吵
                except Exception as e:  # noqa: BLE001
                    _broken = True
                    log.info("OCR 用不了（没装 rapidocr？）：%s", e)
    return _engine


def noise(txt: str) -> bool:
    """只有一个字、又不是汉字（“#”“Q”“0”“+”）：多半是图标、头像角标，丢掉。"""
    t = re.sub(r"\s+", "", txt or "")
    return len(t) <= 1 and not CJK.search(t)


def ocr_lines(data: bytes, min_conf: float = 0.6, tall: bool = True) -> tuple[list[dict], object]:
    """38.2 图上的每一行字带位置：[{x0, x1, y0, y1（都是占整张图的比例）, text, conf}]，按从上到下排好；
    第二个返回值是缩到 ≤1600 的 RGB 数组（给 chat_layout 取气泡颜色用），出错 / 没字返回 ([], None)。"""
    eng = _get()
    if eng is None or not data:
        return [], None
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(io.BytesIO(data)).convert("RGB")
        if tall and is_tall(*im.size):
            return _ocr_tall(eng, im, min_conf)
        if max(im.size) > 1600:
            im.thumbnail((1600, 1600))
        arr = np.array(im)
        r = eng(arr)
    except Exception as e:  # noqa: BLE001
        log.info("OCR 出错：%s", e)
        return [], None
    h, w = arr.shape[0], arr.shape[1]
    lines = _lines_of(r, w, h, min_conf)
    lines.sort(key=lambda d: (round(d["y0"] * h / 12), d["x0"]))
    return lines, arr


def _lines_of(r, w: int, h: int, min_conf: float, y_off: int = 0, full_h: int | None = None) -> list[dict]:
    """一次识别的结果 → 带位置的行。y_off / full_h：这一块在整张图里从第几个像素开始、整张图多高（切块时用）。"""
    if getattr(r, "txts", None) is None or getattr(r, "boxes", None) is None:
        return []
    H = full_h or h
    lines = []
    for box, txt, conf in zip(r.boxes.tolist(), r.txts, r.scores):
        try:
            txt = str(txt).strip()
            if float(conf) >= min_conf and txt and not noise(txt):
                xs, ys = [p[0] for p in box], [p[1] for p in box]
                lines.append({"x0": min(xs) / w, "x1": max(xs) / w, "y0": (min(ys) + y_off) / H, "y1": (max(ys) + y_off) / H,
                              "text": txt, "conf": round(float(conf), 2)})
        except Exception:  # noqa: BLE001
            continue
    return lines


def _ocr_tall(eng, im, min_conf: float) -> tuple[list[dict], object]:
    """41.0 竖长图：切块、一块一块认、位置换算回整张图；重叠的地方同一行字认出两遍的只留一遍。"""
    import numpy as np
    scale, plan = tall_plan(*im.size)
    small = im.resize((max(1, int(im.size[0] * scale)), max(1, int(im.size[1] * scale)))) if scale < 1.0 else im
    w, hh = small.size
    lines: list[dict] = []
    for y0, y1 in plan[:MAX_TILES]:
        try:
            r = eng(np.array(small.crop((0, y0, w, y1))))
        except Exception as e:  # noqa: BLE001
            log.info("OCR 这一块出错（%d～%d）：%s", y0, y1, e)
            continue
        lines += _lines_of(r, w, y1 - y0, min_conf, y_off=y0, full_h=hh)
    lines.sort(key=lambda d: (round(d["y0"] * hh / 12), d["x0"]))
    out: list[dict] = []
    for d in lines:                                    # 重叠区里同一行字：位置差不到半行高、字一样（或一个包着另一个）→ 留把握高的
        dup = None
        for o in out[-12:]:
            lh = max(o["y1"] - o["y0"], d["y1"] - d["y0"])
            if abs((o["y0"] + o["y1"]) - (d["y0"] + d["y1"])) / 2 < 0.6 * lh and abs(o["x0"] - d["x0"]) < 0.05 \
                    and (o["text"] == d["text"] or o["text"] in d["text"] or d["text"] in o["text"]):
                dup = o
                break
        if dup is None:
            out.append(d)
        elif (len(d["text"]), d["conf"]) > (len(dup["text"]), dup["conf"]):
            out[out.index(dup)] = d
    thumb = im.copy()
    thumb.thumbnail((1600, 1600))                      # 取气泡颜色用的小图（位置都是比例，和整张图对得上）
    return out, np.array(thumb)


def lines_text(lines: list[dict], limit: int = 400) -> str:
    return " / ".join(d["text"] for d in lines)[:limit]


# ---------------- 38.2 聊天截图：分清谁说的 ----------------
UI_RX = re.compile(r"^(可按住转文字|按住说话|发送|查看应用|全部回复|倒序|热门|撤回了一条消息.*)$")
TIME_RX = re.compile(r"^(\d{1,2}月\d{1,2}日)?\s*(上午|下午|晚上|凌晨|昨天|星期.)?\s*\d{1,2}[:：]\d{2}$")
QUOTE_RX = re.compile(r"^.{1,10}[：:]")


def _self_color(c) -> bool:
    """自己发的气泡：微信绿（亮 160,236,112 / 暗 62,181,117）、QQ 蓝。"""
    r, g, b = (int(x) for x in c[:3])
    return (g > r + 35 and g > b + 15) or (b > r + 50 and b > g + 10 and b > 150)


def _dist(a, b) -> int:
    return sum(abs(int(x) - int(y)) for x, y in zip(a[:3], b[:3]))


def _bubble_sides(lines: list[dict], arr, bg, h: int, w: int) -> list[tuple[str, dict]]:
    """每行字在哪边：left 别人的气泡 / right 截图的人自己的 / mid 时间和系统提示 / quote 引用 / name 气泡上面的名字 / 空 都不是。"""
    L = min(d["x0"] for d in lines)
    R = max(d["x1"] for d in lines)
    mh = _med_h(lines)
    info = []
    for d in lines:
        ym = min(h - 1, int((d["y0"] + d["y1"]) / 2 * h))
        cl = arr[ym, max(0, int(d["x0"] * w - 0.012 * w))]
        cr = arr[ym, min(w - 1, int(d["x1"] * w + 0.012 * w))]
        me = _self_color(cl) or _self_color(cr)
        inb = _dist(cl, bg) > 12 and _dist(cr, bg) > 12 and _dist(cl, cr) < 30
        info.append((d, cl, me, inb))
    others = [tuple(int(x) // 8 for x in cl[:3]) for d, cl, me, inb in info if inb and not me]
    mode = max(set(others), key=others.count) if others else None
    tagged = []
    for i, (d, cl, me, inb) in enumerate(info):
        t = d["text"]
        mid = (d["x0"] + d["x1"]) / 2
        if UI_RX.match(t):
            side = ""
        elif TIME_RX.match(t) or (not inb and not me and abs(mid - 0.5) < 0.06 and d["x0"] - L > 0.15 and R - d["x1"] > 0.15):
            side = "mid"
        elif me and (R - d["x1"] < 0.12 or (tagged and tagged[-1][0] == "right"
                                            and d["y0"] - tagged[-1][1]["y1"] < 0.9 * (d["y1"] - d["y0"]))):
            side = "right"
        elif inb:
            off = mode is not None and _dist(tuple(int(x) // 8 for x in cl[:3]), mode) > 2
            side = "quote" if (off and QUOTE_RX.match(t)) else ("left" if d["x0"] - L < 0.3 else "")
        elif len(t) <= 12 and d["x0"] - L < 0.15 and (d["y1"] - d["y0"]) <= 1.05 * mh \
                and i + 1 < len(info) and info[i + 1][3] and not info[i + 1][2]:
            side = "name"
        else:
            side = ""
        tagged.append((side, d))
    return tagged


def chat_layout(lines: list[dict], arr=None) -> dict:
    """聊天截图：每行字是左边（别人）、右边（截图的人自己）、中间（时间 / 系统提示），左边气泡上面的小字当名字。
    只认气泡颜色（字两边的底色一样、又和背景不一样 = 在气泡里；微信绿 / QQ 蓝 = 自己发的），光看位置会把表格、帖子
    也当成聊天（试过：薪资表被拆成“左边说校名、右边说数字”），所以没有气泡就不算聊天截图。
    返回 {"chat": 像不像聊天截图, "turns": [{"side": "left/right", "who": 名字或"", "text": …}]}。"""
    if len(lines) < 3 or arr is None:
        return {"chat": False, "turns": []}
    try:
        h, w = arr.shape[0], arr.shape[1]
        corners = [arr[2, w // 2], arr[h - 3, w // 2], arr[h // 2, 1], arr[h // 2, w - 2]]
        bg = sorted(corners, key=lambda c: sum(_dist(c, d) for d in corners))[0]
    except Exception:  # noqa: BLE001
        return {"chat": False, "turns": []}
    tagged = _bubble_sides(lines, arr, bg, h, w)
    n_l = sum(1 for s, _ in tagged if s == "left")
    n_r = sum(1 for s, _ in tagged if s == "right")
    n_n = sum(1 for s, _ in tagged if s == "name")
    chat = (n_l >= 1 and n_r >= 1 and n_l + n_r >= 3) or (n_l >= 3 and n_n >= 1)
    if not chat:
        return {"chat": False, "turns": []}
    turns: list[dict] = []
    who = ""
    prev = None
    for side, d in tagged:
        if side == "name":
            who = d["text"].rstrip("：: ")
            prev = None
            continue
        if side not in ("left", "right"):
            prev = None
            continue
        if turns and prev is not None and turns[-1]["side"] == side and d["y0"] - prev < 0.9 * (d["y1"] - d["y0"]):
            turns[-1]["text"] += d["text"]
        else:
            turns.append({"side": side, "who": who if side == "left" else "", "text": d["text"]})
        prev = d["y1"]
    return {"chat": True, "turns": turns}


def _med_h(lines: list[dict]) -> float:
    hs = sorted(d["y1"] - d["y0"] for d in lines)
    return hs[len(hs) // 2] if hs else 0.0


def render_turns(turns: list[dict], limit: int = 360) -> str:
    """“左边（小王）：……／右边（截图的人自己）：……”"""
    out = []
    for t in turns:
        who = "截图的人自己" if t["side"] == "right" else (t.get("who") or "对方")
        out.append(f"{'右边' if t['side'] == 'right' else '左边'}（{who}）：{t['text'][:60]}")
    return "／".join(out)[:limit]


def crops_for(data: bytes, lines: list[dict], words: list[str], k: int = 2) -> list[bytes]:
    """38.2 被问到细节：问的词落在哪几行字上，就把那一块裁出来放大（宽到 ≥1000 像素）；对不上就裁字最密的一块。"""
    if not data or not lines:
        return []
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:  # noqa: BLE001
        return []
    W, H = im.size
    hits = [d for d in lines if any(w and w in d["text"] for w in words)]
    if not hits:
        small = sorted(lines, key=lambda d: d["y1"] - d["y0"])
        hits = small[: max(1, len(small) // 3)]
    groups: list[list[dict]] = []
    for d in sorted(hits, key=lambda d: d["y0"]):
        if groups and d["y0"] - groups[-1][-1]["y1"] < 0.08:
            groups[-1].append(d)
        else:
            groups.append([d])
    out = []
    for g in groups[:k]:
        x0 = max(0.0, min(d["x0"] for d in g) - 0.05)
        x1 = min(1.0, max(d["x1"] for d in g) + 0.05)
        y0 = max(0.0, min(d["y0"] for d in g) - 0.06)
        y1 = min(1.0, max(d["y1"] for d in g) + 0.06)
        c = im.crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H)))
        if c.size[0] < 1000:
            f = min(4.0, 1000 / max(1, c.size[0]))
            c = c.resize((int(c.size[0] * f), int(c.size[1] * f)))
        b = io.BytesIO()
        c.save(b, "JPEG", quality=90)
        out.append(b.getvalue())
    return out
