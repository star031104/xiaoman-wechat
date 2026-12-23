"""41.0 读文件里的字（群友发的 PDF、Word、PPT、文本）。能在本机读的就在本机读，读不了的才走 DeepSeek 的 OCR 接口。

    本机读（不花钱，文件不出这台机器）
      文本类    .txt .md .csv .json .log、各种代码……    直接读（UTF-8，读不了按 GB18030）
      .docx     解开压缩包读 word/document.xml 里的段落
      .pptx     解开压缩包按页读 ppt/slides/slideN.xml
      .pdf      装了 pypdf 就抽文字层；抽出来几乎没字（扫描件）再走 OCR
      .xlsx     42.0 解开压缩包读表：每张表的表头和前 30 行、一共几行几列、数字列的合计 / 平均 / 最大最小（按全部行算）
    DeepSeek OCR（POST /v1/tools/ocr，按页计费；官方文档写明文件不会存进 Files API，也不会交给对话模型）
      扫描的 PDF、.doc、.ppt、当文件发的图片
    不看
      音频、视频、压缩包、老格式的表格（.xls）、程序

读多少照实说：一共几页、看了几页、是本机读的还是 OCR 认的，都在返回值里；上层（chat/files.py）原样写进给她的资料。
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from pathlib import Path

log = logging.getLogger("aigroup.docread")

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".log", ".ini", ".toml", ".xml", ".html", ".htm",
            ".srt", ".py", ".js", ".ts", ".java", ".c", ".h", ".cpp", ".go", ".rs", ".sh", ".sql", ".tex", ".rst"}
OCR_EXT = {".pdf", ".doc", ".ppt", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
SHEET_EXT = {".xlsx", ".xlsm"}
KIND = {".mp3": "音频", ".wav": "音频", ".m4a": "音频", ".flac": "音频", ".mp4": "视频", ".mov": "视频", ".mkv": "视频",
        ".zip": "压缩包", ".rar": "压缩包", ".7z": "压缩包", ".xls": "老格式的表格（.xls，另存成 .xlsx 你就能看）",
        ".exe": "程序", ".apk": "安装包"}
OCR_URL = "https://api.deepseek.com/v1/tools/ocr"
OCR_CNY_PER_PAGE = 0.0015          # ¥1.5 / 1000 页（12-21 查的官方价）
TEXT_MAX_BYTES = 2 * 1024 * 1024


def kind_of(name: str) -> str:
    """这个文件她怎么看：text / docx / pptx / pdf / ocr（只能走 OCR 的）/ 空（不看）。"""
    ext = Path(str(name or "")).suffix.lower()
    if ext in TEXT_EXT:
        return "text"
    if ext in (".docx", ".pptx", ".pdf"):
        return ext[1:]
    if ext in SHEET_EXT:
        return "xlsx"
    return "ocr" if ext in OCR_EXT else ""


def what_is(name: str) -> str:
    """不看的文件是个什么（音频 / 压缩包……），说不上来返回“这种文件”。"""
    return KIND.get(Path(str(name or "")).suffix.lower(), "这种文件")


def _decode(b: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "ignore")


def _xml_text(xml: str, para: str, run: str) -> list[str]:
    """Office 的 XML：每个段落（para 标签）里的文字（run 标签）连起来。"""
    out = []
    for p in re.findall(rf"<{para}[ >].*?</{para}>", xml, flags=re.S):
        t = "".join(re.findall(rf"<{run}(?: [^>]*)?>(.*?)</{run}>", p, flags=re.S))
        t = re.sub(r"&lt;", "<", re.sub(r"&gt;", ">", re.sub(r"&amp;", "&", re.sub(r"<[^>]+>", "", t)))).strip()
        if t:
            out.append(t)
    return out


def read_docx(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    return {"text": "\n".join(_xml_text(xml, "w:p", "w:t")), "pages": 0, "seen": 0, "how": "本机读的"}


def read_pptx(data: bytes, max_pages: int = 40) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
        parts = []
        for i, n in enumerate(names[:max_pages], 1):
            ts = _xml_text(z.read(n).decode("utf-8", "ignore"), "a:p", "a:t")
            if ts:
                parts.append(f"【第 {i} 页】" + " / ".join(ts))
    return {"text": "\n".join(parts), "pages": len(names), "seen": min(len(names), max_pages), "how": "本机读的"}


# ---------------- 42.0 表格（.xlsx）：不装别的库，解开压缩包按行读 ----------------
XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
XLSX_PART_MAX = 60 * 1024 * 1024          # 解压以后单个部件最多这么大（防压缩炸弹）
XLSX_SCAN_ROWS = 20000                    # 一张表最多数到多少行（合计这些按数到的行算）
XLSX_DATE_IDS = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))


def _xlsx_open(z: zipfile.ZipFile, name: str):
    info = z.getinfo(name)
    if info.file_size > XLSX_PART_MAX:
        raise ValueError(f"{name} 解压后有 {info.file_size >> 20}MB，太大了")
    return z.open(info)


def _xlsx_strings(z: zipfile.ZipFile) -> list[str]:
    """共享字符串表：每个 <si> 一条；富文本的几段 <r><t> 连起来，注音（<rPh>）不要。"""
    import xml.etree.ElementTree as ET
    try:
        f = _xlsx_open(z, "xl/sharedStrings.xml")
    except KeyError:
        return []
    out: list[str] = []
    with f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag != XLSX_NS + "si":
                continue
            parts = []
            for ch in el:
                if ch.tag == XLSX_NS + "t":
                    parts.append(ch.text or "")
                elif ch.tag == XLSX_NS + "r":
                    parts += [t.text or "" for t in ch.iter(XLSX_NS + "t")]
            out.append("".join(parts))
            el.clear()
    return out


def _fmt_is_date(code: str) -> bool:
    c = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", str(code or "")).lower()
    if re.search(r"[0#?]", c) and not re.search(r"[ydhs]", c):
        return False
    return bool(re.search(r"[ydhs]", c)) or bool(re.search(r"m", c) and ":" in c)


def _xlsx_styles(z: zipfile.ZipFile) -> tuple[set[int], set[int]]:
    """哪些单元格样式是日期 / 时间、哪些是百分比（数字本身存的是序号和小数，要靠样式才知道怎么读）。"""
    try:
        with _xlsx_open(z, "xl/styles.xml") as f:
            xml = f.read().decode("utf-8", "ignore")
    except KeyError:
        return set(), set()
    custom: dict[int, str] = {}
    for tag in re.findall(r"<numFmt\b[^>]*>", xml):
        i, code = re.search(r'numFmtId="(\d+)"', tag), re.search(r'formatCode="([^"]*)"', tag)
        if i and code:
            custom[int(i.group(1))] = _decode(code.group(1).encode()).replace("&quot;", '"').replace("&amp;", "&")
    dates, pcts = set(), set()
    xfs = re.search(r"<cellXfs\b[^>]*>(.*?)</cellXfs>", xml, flags=re.S)
    for i, tag in enumerate(re.findall(r"<xf\b[^>]*>", xfs.group(1)) if xfs else []):
        m = re.search(r'numFmtId="(\d+)"', tag)
        fid = int(m.group(1)) if m else 0
        code = custom.get(fid, "")
        if fid in XLSX_DATE_IDS or (code and _fmt_is_date(code)):
            dates.add(i)
        elif fid in (9, 10) or "%" in code:
            pcts.add(i)
    return dates, pcts


def _xlsx_sheets(z: zipfile.ZipFile) -> list[tuple[str, str, bool]]:
    """[(表名, 压缩包里的路径, 是不是隐藏的)]，按工作簿里的顺序。"""
    wb = z.read("xl/workbook.xml").decode("utf-8", "ignore")
    try:
        rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "ignore")
    except KeyError:
        rels = ""
    target = {}
    for tag in re.findall(r"<Relationship\b[^>]*>", rels):
        i, t = re.search(r'\bId="([^"]*)"', tag), re.search(r'\bTarget="([^"]*)"', tag)
        if i and t:
            p = t.group(1).lstrip("/")
            target[i.group(1)] = p if p.startswith("xl/") else "xl/" + p
    out = []
    for k, tag in enumerate(re.findall(r"<sheet\b[^>]*>", wb), 1):
        name, rid = re.search(r'\bname="([^"]*)"', tag), re.search(r'\br:id="([^"]*)"', tag)
        path = target.get(rid.group(1) if rid else "", f"xl/worksheets/sheet{k}.xml")
        nm = (name.group(1) if name else f"表{k}").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        out.append((nm, path, bool(re.search(r'\bstate="(hidden|veryHidden)"', tag))))
    return out


def _col_index(ref: str) -> int:
    n = 0
    for ch in ref:
        if "A" <= ch <= "Z":
            n = n * 26 + ord(ch) - 64
        else:
            break
    return max(0, n - 1)


def _num_text(v: float) -> str:
    if abs(v - round(v)) < 1e-9 and abs(v) < 1e15:
        return str(int(round(v)))
    return f"{v:.6g}" if abs(v) < 1e-3 or abs(v) >= 1e9 else f"{v:.4f}".rstrip("0").rstrip(".")


def _xlsx_cell(c, strings: list[str], dates: set[int], pcts: set[int]) -> tuple[str, float | None]:
    """一个单元格 → (给人看的字, 是数字的话它的值)。日期、时间、百分比照样式换算；公式取算好的结果。"""
    from datetime import datetime, timedelta
    t = c.get("t") or "n"
    if t == "inlineStr":
        return "".join(x.text or "" for x in c.iter(XLSX_NS + "t")), None
    v = c.find(XLSX_NS + "v")
    raw = (v.text or "") if v is not None else ""
    if not raw:
        return "", None
    if t == "s":
        try:
            return strings[int(raw)], None
        except (ValueError, IndexError):
            return "", None
    if t in ("str", "e"):
        return raw, None
    if t == "b":
        return ("是" if raw == "1" else "否"), None
    try:
        num = float(raw)
    except ValueError:
        return raw, None
    s = int(c.get("s") or 0)
    if s in dates and 0 <= num < 2958466:
        d = datetime(1899, 12, 30) + timedelta(days=num)
        if num < 1:
            return f"{d:%H:%M}", None
        return (f"{d:%Y-%m-%d}" if abs(num - round(num)) < 1e-9 else f"{d:%Y-%m-%d %H:%M}"), None
    if s in pcts:
        return f"{_num_text(num * 100)}%", num
    return _num_text(num), num


# 43.0 表里自带的“合计 / 平均”那一行：不算进数字列的统计（不然合计翻一倍，最大值也是它）
SUM_ROW = re.compile(r"^\s*(合计|总计|小计|共计|累计|汇总|总和|总数|平均(值|数)?|均值|(grand )?total|sub-?total|sum|average|avg)\s*[:：]?\s*$", re.I)


def _xlsx_read_sheet(z, path: str, strings, dates, pcts, max_rows: int, max_cols: int) -> dict:
    import xml.etree.ElementTree as ET
    rows: list[list[str]] = []
    stats: dict[int, list] = {}                 # 列 → [几个数, 合计, 最小, 最大]
    filled: dict[int, int] = {}                 # 列 → 表头以下有几个非空格
    total = width = sums = 0
    more = False
    with _xlsx_open(z, path) as f:
        for _, el in ET.iterparse(f, events=("end",)):
            if el.tag != XLSX_NS + "row":
                continue
            cells: dict[int, tuple[str, float | None]] = {}
            for k, c in enumerate(el.iter(XLSX_NS + "c")):
                ref = c.get("r") or ""
                col = _col_index(ref) if ref else k
                txt, num = _xlsx_cell(c, strings, dates, pcts)
                txt = re.sub(r"\s+", " ", txt).strip()
                if txt:
                    cells[col] = (txt, num)
            el.clear()
            if not cells:
                continue
            total += 1
            width = max(width, max(cells) + 1)
            own_sum = total > 1 and bool(SUM_ROW.match(cells[min(cells)][0]))
            sums += own_sum
            if total > 1 and not own_sum:       # 第一行当表头，不进统计
                for col, (txt, num) in cells.items():
                    filled[col] = filled.get(col, 0) + 1
                    if num is not None:
                        st = stats.setdefault(col, [0, 0.0, num, num, 0])
                        st[0] += 1
                        st[1] += num
                        st[2], st[3] = min(st[2], num), max(st[3], num)
                        st[4] += txt.endswith("%")          # 百分比的列：合计没意义，只给平均和最大最小
            if len(rows) < max_rows:
                rows.append([cells.get(i, ("", None))[0] for i in range(min(max(cells) + 1, max_cols))])
            if total >= XLSX_SCAN_ROWS:
                more = True
                break
    return {"rows": rows, "total": total, "width": width, "more": more, "stats": stats, "filled": filled, "sums": sums}


def read_xlsx(data: bytes, max_rows: int = 30, max_cols: int = 20, max_sheets: int = 6, budget: int = 9000) -> dict:
    """表格：先一段总览（每张表叫什么、几行几列、数字列的合计 / 平均 / 最小 / 最大——按全部行算），再是每张表的表头和前
    max_rows 行。看了多少照实写在每张表的开头（上层原样给她）。隐藏的表不看，只说有几张。
    总览放最前面：文件长了上层只留开头和跟问题有关的几段，总览不能被略掉。"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        strings = _xlsx_strings(z)
        dates, pcts = _xlsx_styles(z)
        sheets = _xlsx_sheets(z)
        shown = [s for s in sheets if not s[2]]
        hidden = len(sheets) - len(shown)
        over, parts, cut, used = [], [], False, 0
        for k, (name, path, _) in enumerate(shown[:max_sheets], 1):
            try:
                sh = _xlsx_read_sheet(z, path, strings, dates, pcts, max_rows, max_cols)
            except KeyError:
                continue
            nm = name[:30]
            if not sh["total"]:
                over.append(f"{k}.「{nm}」空的")
                continue
            n = sh["total"]
            size = f"{n} 行" + ("以上（只数到这里）" if sh["more"] else "") + f" × {sh['width']} 列"
            hdr = sh["rows"][0] if sh["rows"] else []
            nums = []
            for col, (cnt, total, lo, hi, pct) in sorted(sh["stats"].items()):
                if cnt >= 3 and cnt >= 0.6 * max(1, sh["filled"].get(col, 0)):
                    label = (hdr[col] if col < len(hdr) and hdr[col] else f"第 {col + 1} 列")[:16]
                    if pct * 2 >= cnt:
                        nums.append(f"{label} 平均 {_num_text(100 * total / cnt)}% / 最小 {_num_text(100 * lo)}% / "
                                    f"最大 {_num_text(100 * hi)}%")
                    else:
                        nums.append(f"{label} 合计 {_num_text(total)} / 平均 {_num_text(total / cnt)} / 最小 {_num_text(lo)} / "
                                    f"最大 {_num_text(hi)}")
            over.append(f"{k}.「{nm}」{size}" + (("；数字列（按" + ("数到的" if sh["more"] else "全部") + "行算，表头" + ("和表里自带的合计行" if sh["sums"] else "") + "不算）："
                                                 + "；".join(nums[:6])) if nums else ""))
            part = n > len(sh["rows"]) or sh["width"] > max_cols
            cut = cut or part
            head = (f"【表 {k}「{nm}」前 {len(sh['rows'])} 行" + (f"、前 {max_cols} 列" if sh["width"] > max_cols else "")
                    + f"（一共 {size}，后面的你没看）】") if part else f"【表 {k}「{nm}」全部 {n} 行】"
            block = "\n".join([head] + ["| " + " | ".join(c[:40].replace("|", "/") for c in r) + " |" for r in sh["rows"]])
            if used + len(block) > budget and parts:
                cut = True
                parts.append(f"【表 {k}「{nm}」内容太多，没列出来（只有上面总览里的数）】")
                continue
            parts.append(block)
            used += len(block)
        if not over:
            return {"text": "", "pages": 0, "seen": 0, "how": "本机读的"}
        top = [f"这个表格文件里有 {len(shown)} 张表" + (f"（只看了前 {max_sheets} 张）" if len(shown) > max_sheets else "") + "："] + over
        if len(shown) > max_sheets:
            cut = True
        if hidden:
            top.append(f"（另有 {hidden} 张隐藏的表没看）")
    how = "本机读的" + (f"；每张表只列了前 {max_rows} 行，合计这些是按全部行算的" if cut else "")
    return {"text": "\n".join(top) + "\n\n" + "\n\n".join(parts), "pages": 0, "seen": 0, "how": how, "cut": cut}


def pdf_pages(data: bytes) -> int:
    """PDF 一共几页（装了 pypdf 用它数；没装就数文件里的 /Type /Page，大致准）。数不出来返回 0。"""
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:  # noqa: BLE001
        return len(re.findall(rb"/Type\s*/Page(?![s\w])", data))


def read_pdf_text(data: bytes, max_pages: int = 40) -> dict | None:
    """抽 PDF 的文字层。没装 pypdf、或者抽出来几乎没字（扫描件）返回 None，交给 OCR。"""
    try:
        from pypdf import PdfReader
    except Exception:  # noqa: BLE001
        return None
    try:
        r = PdfReader(io.BytesIO(data))
        n = len(r.pages)
        parts = []
        for i in range(min(n, max_pages)):
            t = re.sub(r"[ \t]+\n", "\n", (r.pages[i].extract_text() or "")).strip()
            if t:
                parts.append(f"【第 {i + 1} 页】{t}")
    except Exception as e:  # noqa: BLE001
        log.info("PDF 的文字层没抽出来：%s", e)
        return None
    seen = min(n, max_pages)
    text = "\n".join(parts)
    if len(re.sub(r"\s|【第 \d+ 页】", "", text)) < 40 * max(1, seen):        # 一页平均不到 40 个字：多半是扫描件
        return None
    return {"text": text, "pages": n, "seen": seen, "how": "本机读的"}


def pdf_head(data: bytes, max_pages: int) -> bytes | None:
    """只留 PDF 的前 max_pages 页（送去 OCR 前先裁，按页计费）。没装 pypdf 裁不了，返回 None。"""
    try:
        from pypdf import PdfReader, PdfWriter
        r = PdfReader(io.BytesIO(data))
        if len(r.pages) <= max_pages:
            return data
        w = PdfWriter()
        for i in range(max_pages):
            w.add_page(r.pages[i])
        b = io.BytesIO()
        w.write(b)
        return b.getvalue()
    except Exception:  # noqa: BLE001
        return None


def read_local(name: str, data: bytes, max_pages: int = 40) -> dict | None:
    """在本机读。读得了返回 {"text", "pages"（一共几页，0 = 不分页）, "seen"（看了几页）, "how"}；本机读不了返回 None。"""
    k = kind_of(name)
    try:
        if k == "text":
            return {"text": _decode(data[:TEXT_MAX_BYTES]), "pages": 0, "seen": 0, "how": "本机读的",
                    "cut": len(data) > TEXT_MAX_BYTES}
        if k == "docx":
            return read_docx(data)
        if k == "pptx":
            return read_pptx(data, max_pages)
        if k == "pdf":
            return read_pdf_text(data, max_pages)
        if k == "xlsx":
            return read_xlsx(data)
    except Exception as e:  # noqa: BLE001
        log.info("本机读不了 %s：%s", Path(name).suffix, e)
    return None


async def deepseek_ocr(name: str, data: bytes, api_key: str, timeout: float = 200.0, proxy: str | None = None) -> dict:
    """走 DeepSeek 的 OCR 接口（一次请求，等它认完）。返回 {"text", "pages", "seen", "how", "usd"}；出错抛 RuntimeError。
    官方说明：两个字段都必填（file 带文件名、purpose）；识别开始后状态码已经是 200，失败时响应体里是 error 对象。"""
    import httpx
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15), proxy=proxy) as c:
        r = await c.post(OCR_URL, headers={"Authorization": f"Bearer {api_key}"},
                         data={"purpose": "text_recognition"},
                         files={"file": (Path(name).name or "file", data, "application/octet-stream")})
    try:
        d = r.json()
    except ValueError:
        raise RuntimeError(f"OCR 接口回的不是 JSON（HTTP {r.status_code}）") from None
    if r.status_code >= 400 or (isinstance(d, dict) and d.get("error")):
        err = (d.get("error") or {}) if isinstance(d, dict) else {}
        raise RuntimeError(f"OCR 没认成（HTTP {r.status_code}）：{str(err.get('message') or d)[:160]}")
    pages = d.get("pages") or []
    many = len(pages) > 1
    text = "\n".join((f"【第 {int(p.get('index', i)) + 1} 页】" if many else "") + str(p.get("text") or "").strip()
                     for i, p in enumerate(pages) if str(p.get("text") or "").strip())
    n = int(d.get("page_count") or len(pages))
    return {"text": text, "pages": n, "seen": len(pages), "how": "OCR 认的", "usd": round(n * OCR_CNY_PER_PAGE / 7.2, 6)}


def outline(text: str, k: int = 15) -> list[str]:
    """文件里像标题的行（Markdown 的 # 行、“一、”“1.”“第 X 章”开头的短行）。"""
    out = []
    for ln in str(text or "").splitlines():
        s = ln.strip()
        if not s or len(s) > 40:
            continue
        if re.match(r"#{1,4}\s+\S", s) or re.match(r"(第[一二三四五六七八九十\d]+[章节部分]|[一二三四五六七八九十]+、|\d{1,2}[.、]\s?\S|\d{1,2}\.\d{1,2}\s)", s):
            out.append(re.sub(r"^#+\s*", "", s))
        if len(out) >= k:
            break
    return out


def pick(text: str, question_terms: set[str], budget: int = 3500, head: int = 1200) -> tuple[str, bool]:
    """文件太长时给她看哪些：开头一段 + 和他问的有关的几段（按词对得上的多少排）。→ (挑出来的, 是不是只挑了一部分)。"""
    text = str(text or "").strip()
    if len(text) <= budget:
        return text, False
    first = text[:head]
    rest = text[head:]
    paras = [p.strip() for p in re.split(r"\n{1,}", rest) if len(p.strip()) >= 8]
    scored = []
    for i, p in enumerate(paras):
        hit = sum(1 for t in question_terms if t and t in p)
        if hit:
            scored.append((-hit, i, p))
    scored.sort()
    out, used = [], len(first)
    for _, i, p in scored:
        p = p[:600]
        if used + len(p) > budget:
            break
        out.append((i, p))
        used += len(p)
    if not out:                                   # 问的词在文件里对不上（“讲了啥”这种）：再给后面均匀挑几段
        step = max(1, len(paras) // 6)
        for i in range(0, len(paras), step):
            p = paras[i][:350]
            if used + len(p) > budget:
                break
            out.append((i, p))
            used += len(p)
    body = "\n……\n".join(p for _, p in sorted(out))
    return first + ("\n……\n" + body if body else ""), True
