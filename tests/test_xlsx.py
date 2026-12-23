"""42.0 表格文件（.xlsx）：不装别的库，解开压缩包按行读（net/docread.read_xlsx）。"""
import io
import zipfile

from aigroup.net import docread

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
RNS = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def make_xlsx(sheets: dict, hidden: tuple = (), date_cols: dict | None = None, pct_cols: dict | None = None) -> bytes:
    """手拼一个最小的 .xlsx：sheets = {表名: [[格子…], …]}；字符串进共享字符串表，数字直接写。
    date_cols / pct_cols = {表名: {列号}}：这些列的数字按日期 / 百分比的样式存（样式 1 / 2）。"""
    strings: list[str] = []

    def sid(t: str) -> int:
        if t not in strings:
            strings.append(t)
        return strings.index(t)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        names = list(sheets)
        hid = 'state="hidden" '
        wb = "".join(f'<sheet name="{n}" sheetId="{k}" {hid if n in hidden else ""}r:id="rId{k}"/>'
                     for k, n in enumerate(names, 1))
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook {NS} {RNS}><sheets>{wb}</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{k}" Type="x" Target="worksheets/sheet{k}.xml"/>' for k in range(1, len(names) + 1))
                   + "</Relationships>")
        z.writestr("xl/styles.xml", f'<?xml version="1.0"?><styleSheet {NS}><numFmts count="1"><numFmt numFmtId="164" '
                   'formatCode="yyyy&quot;年&quot;m&quot;月&quot;d&quot;日&quot;"/></numFmts><cellXfs count="3"><xf numFmtId="0"/>'
                   '<xf numFmtId="164"/><xf numFmtId="10"/></cellXfs></styleSheet>')
        for k, n in enumerate(names, 1):
            rows = []
            for r, row in enumerate(sheets[n], 1):
                cells = []
                for c, v in enumerate(row):
                    if v is None or v == "":
                        continue
                    ref = f"{_col(c)}{r}"
                    if isinstance(v, bool):
                        cells.append(f'<c r="{ref}" t="b"><v>{int(v)}</v></c>')
                    elif isinstance(v, (int, float)):
                        s = 1 if c in (date_cols or {}).get(n, ()) and r > 1 else 2 if c in (pct_cols or {}).get(n, ()) and r > 1 else 0
                        cells.append(f'<c r="{ref}" s="{s}"><v>{v}</v></c>')
                    elif str(v).startswith("inline:"):
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{str(v)[7:]}</t></is></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="s"><v>{sid(str(v))}</v></c>')
                rows.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(f"xl/worksheets/sheet{k}.xml", f'<?xml version="1.0"?><worksheet {NS}><sheetData>{"".join(rows)}</sheetData></worksheet>')
        z.writestr("xl/sharedStrings.xml", f'<?xml version="1.0"?><sst {NS}>'
                   + "".join(f"<si><r><t>{t[:1]}</t></r><r><t>{t[1:]}</t></r><rPh><t>注音不要</t></rPh></si>" if len(t) > 3
                             else f"<si><t>{t}</t></si>" for t in strings) + "</sst>")
    return buf.getvalue()


def test_kind_and_dispatch():
    assert docread.kind_of("预算.XLSX") == "xlsx" and docread.kind_of("带宏的.xlsm") == "xlsx"
    assert docread.kind_of("老表.xls") == "" and "另存成 .xlsx" in docread.what_is("老表.xls")
    assert docread.read_local("坏的.xlsx", b"not a zip") is None                   # 加密的、坏的：本机读不了
    r = docread.read_local("小表.xlsx", make_xlsx({"名单": [["姓名", "到没到"], ["甲", True], ["乙", False]]}))
    assert r["how"] == "本机读的" and "「名单」3 行 × 2 列" in r["text"] and "| 甲 | 是 |" in r["text"] and "| 乙 | 否 |" in r["text"]


def test_dates_percent_and_stats_over_all_rows():
    rows = [["日期", "产品名称很长的那种", "数量", "完成率", "备注"]]
    for i in range(100):
        rows.append([46023 + i, f"产品{i % 3}", i + 1, 0.5 + (i % 10) / 100, "inline:第一行的备注" if i == 0 else None])
    r = docread.read_xlsx(make_xlsx({"销售": rows}, date_cols={"销售": {0}}, pct_cols={"销售": {3}}))
    t = r["text"]
    assert t.startswith("这个表格文件里有 1 张表：") and "「销售」101 行 × 5 列" in t
    assert "数量 合计 5050 / 平均 50.5 / 最小 1 / 最大 100" in t                  # 按全部 100 行算，不是只算列出来的 30 行
    assert "完成率 平均 54.5% / 最小 50% / 最大 59%" in t and "完成率 合计" not in t
    assert "【表 1「销售」前 30 行（一共 101 行 × 5 列，后面的你没看）】" in t
    assert "| 2026-01-01 | 产品0 | 1 | 50% | 第一行的备注 |" in t                  # 日期按样式换算；富文本拼起来、注音不要
    assert "| 2026-01-29 | 产品1 | 29 | 58% |" in t and "2026-01-31" not in t
    assert r["cut"] and "每张表只列了前 30 行" in r["how"] and "注音" not in t


def test_hidden_empty_and_many_sheets():
    sheets = {f"表{i}": [["a", "b"], [i, i * 2]] for i in range(1, 9)}
    sheets["空的"] = []
    sheets["藏的"] = [["秘密"]]
    r = docread.read_xlsx(make_xlsx(sheets, hidden=("藏的",)), max_sheets=3)
    t = r["text"]
    assert "有 9 张表（只看了前 3 张）" in t and "（另有 1 张隐藏的表没看）" in t and "秘密" not in t
    assert "【表 3「表3」全部 2 行】" in t and "表4" not in t and r["cut"]
    assert docread.read_xlsx(make_xlsx({"空": []}))["text"].startswith("这个表格文件里有 1 张表：\n1.「空」空的")


def test_wide_sheet_and_budget():
    wide = [[f"列{c}" for c in range(30)]] + [[c + r for c in range(30)] for r in range(5)]
    r = docread.read_xlsx(make_xlsx({"宽表": wide}))
    assert "前 6 行、前 20 列（一共 6 行 × 30 列" in r["text"] and "列19" in r["text"] and "列20 |" not in r["text"]
    big = {f"大表{i}": [["名字", "数"]] + [[f"名字名字名字名字{j}", j] for j in range(29)] for i in range(1, 5)}
    r = docread.read_xlsx(make_xlsx(big), budget=900)
    assert "【表 1「大表1」全部 30 行】" in r["text"] and "内容太多，没列出来（只有上面总览里的数）" in r["text"]
    assert "4.「大表4」30 行 × 2 列；数字列" in r["text"]                         # 没列出来的表，总览里的数还在


def test_zip_bomb_part_is_refused(monkeypatch):
    monkeypatch.setattr(docread, "XLSX_PART_MAX", 200)
    data = make_xlsx({"表": [["x" * 50, "y"]] + [[f"很长的一行{i}", i] for i in range(50)]})
    assert docread.read_local("炸弹.xlsx", data) is None


def test_the_tables_own_total_row_is_not_added_again():
    """43.0 功能演练里看出来的：表最后一行自己写着合计，她数出来的合计翻了一倍。"""
    rows = [["城市", "报名"], ["杭州", 128], ["成都", 86], ["西安", 101], ["合计", 315]]
    text = docread.read_xlsx(make_xlsx({"报名": rows}))["text"]
    assert "合计 315 / 平均 105 / 最小 86 / 最大 128" in text and "表里自带的合计行" in text and "| 合计 | 315 |" in text
    plain = docread.read_xlsx(make_xlsx({"报名": rows[:-1]}))["text"]
    assert "合计 315" in plain and "自带的合计行" not in plain
    odd = docread.read_xlsx(make_xlsx({"店": [["店名", "单数"], ["合计来了火锅", 5], ["小计划咖啡", 7], ["总计划书店", 3]]}))["text"]      # 名字里带这两个字的不是合计行
    assert "合计 15" in odd
