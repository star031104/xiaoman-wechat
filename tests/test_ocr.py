"""36.4 / 36.5 OCR：rapidocr 3.9+（PP-OCRv6 small），检测框门槛 0.4，单个非汉字的行丢掉。"""
import io

import pytest


def _img(text: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (900, 160), "white")
    try:
        font = ImageFont.load_default(size=56)
    except TypeError:                       # Pillow < 10.1
        pytest.skip("Pillow 太旧，画不了大字")
    ImageDraw.Draw(im).text((30, 40), text, fill="black", font=font)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def test_ocr_reads_text():
    from aigroup.net import ocr
    if ocr._get() is None:
        pytest.skip("没装 rapidocr")
    out = ocr.lines_text(ocr.ocr_lines(_img("Hello World 2026"))[0])
    assert "2026" in out and "hello" in out.lower()


def test_ocr_blank_image_empty():
    from aigroup.net import ocr
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(b, "PNG")
    assert ocr.lines_text(ocr.ocr_lines(b.getvalue())[0]) == ""


def test_noise_lines():
    from aigroup.net.ocr import noise
    assert noise("#") and noise("Q") and noise("0") and noise(" + ")
    assert not noise("回") and not noise("12") and not noise("小王")


def test_no_old_package_fallback():
    import inspect

    from aigroup.net import ocr
    assert "rapidocr_onnxruntime" not in inspect.getsource(ocr._get)


# ---------------- 41.0 竖长的截图：切块再认 ----------------
def _png(w, h, color="white"):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


class _FakeEngine:
    """假的识别引擎：每一块里，在固定的几个高度各“认出”一行字（按这一块在整张图里的位置编号），
    重叠区里的那一行相邻两块都会认出来一遍。"""

    def __init__(self, rows):
        self.rows = rows            # 整张图（缩放以后）里每行字的 (y 像素, 文字)
        self.calls = []
        self._y = 0

    def feed(self, plan):
        self.plan = list(plan)

    def __call__(self, arr):
        y0, y1 = self.plan[len(self.calls)]
        self.calls.append((arr.shape[1], arr.shape[0]))
        boxes, txts = [], []
        for y, t in self.rows:
            if y0 <= y and y + 30 <= y1:
                boxes.append([[40, y - y0], [600, y - y0], [600, y - y0 + 30], [40, y - y0 + 30]])
                txts.append(t)

        class _B(list):
            def tolist(self):
                return list(self)
        return type("R", (), {"boxes": _B(boxes), "txts": txts, "scores": [0.9] * len(txts)})()


def test_tall_plan_and_info():
    from aigroup.net.ocr import MAX_TILES, is_tall, tall_info, tall_plan
    assert not is_tall(1080, 2400) and not is_tall(1290, 2796)        # 手机一屏的截图不算
    assert not is_tall(400, 1500) and is_tall(1080, 6000) and is_tall(600, 1700)
    scale, plan = tall_plan(1080, 6000)
    assert scale == 1.0 and plan[0] == (0, 1500) and plan[1][0] == 1380 and plan[-1][1] == 6000
    assert all(b[0] < a[1] for a, b in zip(plan, plan[1:]))            # 相邻两块有重叠
    scale, plan = tall_plan(2160, 12000)                               # 宽的先缩到 1200
    assert round(scale, 3) == 0.556 and plan[-1][1] == int(12000 * scale)
    assert tall_plan(1080, 1920) == (1.0, [])
    info = tall_info(_png(1080, 30000))
    assert info["tall"] and info["total"] > MAX_TILES and info["tiles"] == MAX_TILES and info["cut"]
    assert tall_info(_png(1080, 1920))["tall"] is False and tall_info(b"not an image")["tall"] is False


def test_tall_image_ocr_in_tiles(monkeypatch):
    """6000 高的长图：切 5 块认；位置换算回整张图；重叠区里认了两遍的那行只留一行；底下的字不再丢。"""
    from aigroup.net import ocr
    rows = [(100, "第一行"), (1400, "重叠区里的一行"), (2000, "中间"), (4200, "也在重叠区"), (5900, "最后一行")]
    eng = _FakeEngine(rows)
    eng.feed(ocr.tall_plan(1080, 6000)[1])
    monkeypatch.setattr(ocr, "_get", lambda: eng)
    lines, arr = ocr.ocr_lines(_png(1080, 6000))
    assert len(eng.calls) == 5 and all(w == 1080 and h <= 1500 for w, h in eng.calls)
    assert [d["text"] for d in lines] == ["第一行", "重叠区里的一行", "中间", "也在重叠区", "最后一行"]
    assert abs(lines[0]["y0"] - 100 / 6000) < 1e-6 and abs(lines[-1]["y0"] - 5900 / 6000) < 1e-6
    assert arr.shape[0] == 1600 and arr.shape[1] == 288                # 取气泡颜色用的小图
    assert ocr.ocr_wait(_png(1080, 6000)) == 28.0 and ocr.ocr_wait(_png(1080, 1920)) == 12.0


def test_tall_off_and_normal_image_one_pass(monkeypatch):
    from aigroup.net import ocr
    eng = _FakeEngine([(100, "只有这一行")])
    eng.feed([(0, 1600)])
    monkeypatch.setattr(ocr, "_get", lambda: eng)
    lines, arr = ocr.ocr_lines(_png(1080, 6000), tall=False)           # 开关关着：照旧整张缩到 1600 认一遍
    assert len(eng.calls) == 1 and eng.calls[0] == (288, 1600)
    eng2 = _FakeEngine([(100, "一屏的截图")])
    eng2.feed([(0, 1600)])
    monkeypatch.setattr(ocr, "_get", lambda: eng2)
    ocr.ocr_lines(_png(1080, 2400))
    assert len(eng2.calls) == 1                                        # 手机一屏的截图：不切


def test_split_tall_for_vision():
    from PIL import Image
    from aigroup.net.ocr import split_tall
    tiles, meta = split_tall(_png(1080, 6000))
    assert len(tiles) == 5 and meta == {"tall": True, "w": 1080, "h": 6000, "total": 5, "tiles": 5, "cut": False}
    sizes = [Image.open(io.BytesIO(t)).size for t in tiles]
    assert all(w == 1080 and h <= 1400 for w, h in sizes)
    tiles, meta = split_tall(_png(1080, 30000))
    assert len(tiles) == 6 and meta["cut"] and meta["total"] > 6       # 太长：只给前 6 段，并说明
    assert split_tall(_png(1080, 1920)) == ([], {"tall": False, "w": 1080, "h": 1920, "total": 0, "tiles": 0, "cut": False})
