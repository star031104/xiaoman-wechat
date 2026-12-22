"""41.0 读文件里的字（群友发的 PDF、Word、PPT、文本）。能在本机读的就在本机读，读不了的才走 DeepSeek 的 OCR 接口。

    本机读（不花钱，文件不出这台机器）
      文本类    .txt .md .csv .json .log、各种代码……    直接读（UTF-8，读不了按 GB18030）
      .docx     解开压缩包读 word/document.xml 里的段落
      .pptx     解开压缩包按页读 ppt/slides/slideN.xml
      .pdf      装了 pypdf 就抽文字层；抽出来几乎没字（扫描件）再走 OCR
    DeepSeek OCR（POST /v1/tools/ocr，按页计费；官方文档写明文件不会存进 Files API，也不会交给对话模型）
      扫描的 PDF、.doc、.ppt、当文件发的图片
    不看
      音频、视频、压缩包、表格（.xlsx）、程序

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
KIND = {".mp3": "音频", ".wav": "音频", ".m4a": "音频", ".flac": "音频", ".mp4": "视频", ".mov": "视频", ".mkv": "视频",
        ".zip": "压缩包", ".rar": "压缩包", ".7z": "压缩包", ".xlsx": "表格", ".xls": "表格", ".exe": "程序", ".apk": "安装包"}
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
