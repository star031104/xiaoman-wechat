"""43.0 原话扫描：仓库里一字不差的、只改了一两个字的原话都要认出来；谁都会说的、链接、标了不算的不报。"""
import importlib.util
import sqlite3

import pytest
from conftest import FRIEND, FRIEND2, OWNER, ROOT


@pytest.fixture(scope="module")
def qs():
    spec = importlib.util.spec_from_file_location("quote_scan", ROOT / "scripts" / "quote_scan.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _db(path, rows, ocr=()):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE qq_group_messages(id INTEGER PRIMARY KEY, user_id INTEGER, role TEXT, content TEXT)")
    con.execute("CREATE TABLE qq_images(id INTEGER PRIMARY KEY, ocr TEXT)")
    con.executemany("INSERT INTO qq_group_messages(user_id, role, content) VALUES (?,?,?)", rows)
    con.executemany("INSERT INTO qq_images(ocr) VALUES (?)", [(x,) for x in ocr])
    con.commit()
    con.close()
    return path


def _scan(qs, tmp_path, rows, text, name="a.md", ocr=()):
    db = _db(tmp_path / "g.db", rows, ocr)
    f = tmp_path / "repo" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    return [(h["kind"], h["how"]) for h in qs.scan(tmp_path / "repo", qs.said(db), [f])]


def test_exact_even_when_punctuation_differs(qs, tmp_path):
    rows = [(FRIEND, "user", "这个折叠椅坐上去嘎吱嘎吱的，不敢动")]
    assert _scan(qs, tmp_path, rows, "- [小王, 这个折叠椅坐上去嘎吱嘎吱的 不敢动, 10]\n") == [("群友", "一字不差")]
    assert _scan(qs, tmp_path / "b", rows, "- [小王, 那个行军床躺上去还挺稳, 10]\n") == []


@pytest.fixture(autouse=True)
def _dirs(tmp_path):
    (tmp_path / "b").mkdir(exist_ok=True)


def test_one_word_changed_is_still_the_same_line(qs, tmp_path):
    rows = [(FRIEND, "user", "周末去爬山结果半山腰就下大雨了")]
    assert _scan(qs, tmp_path, rows, 'x = "周末去爬山结果半山腰就下暴雨了"\n') == [("群友", "差不多")]


def test_what_everyone_says_does_not_count(qs, tmp_path):
    by_three = [(u, "user", "我也不知道怎么回事") for u in (FRIEND, FRIEND2, OWNER)]
    five_times = [(FRIEND, "user", "今天晚上吃什么好呢")] * 5
    assert _scan(qs, tmp_path, by_three + five_times, "我也不知道怎么回事\n今天晚上吃什么好呢\n") == []


def test_one_sound_repeated_is_nobodys_line(qs, tmp_path):
    """43.1 一串“哈哈哈”“呜呜呜呜”谁都会打，只有一个人打过那么长的也不算他的原话。"""
    rows = [(FRIEND, "user", "哈" * 9), (FRIEND2, "user", "嘿哈" * 5), (FRIEND, "user", "66666666")]
    assert _scan(qs, tmp_path, rows, f"{'哈' * 10}\n{'嘿哈' * 5}\n66666666\n") == []


def test_picture_text_and_shared_titles(qs, tmp_path):
    rows = [(FRIEND, "user", "[图片：一张海报，上面写着「周年庆全场第二件半价」]"),
            (FRIEND2, "user", "[分享：手把手教你给旧书柜换个新颜色] https://b23.tv/x")]
    text = "周年庆全场第二件半价\n手把手教你给旧书柜换个新颜色\n小票底部印着凭此联退换\n"
    assert _scan(qs, tmp_path, rows, text, ocr=["小票底部印着凭此联退换"]) == [("图上的字", "一字不差"), ("分享的标题", "一字不差"), ("图上的字", "一字不差")]
    # 有人把小屋截图发到群里：认出来的是仓库自己页面上的字，不算
    assert _scan(qs, tmp_path / "b", rows, "周年庆全场第二件半价\n", name="aigroup/web/page.html") == []


def test_marked_lines_and_links_are_skipped(qs, tmp_path):
    rows = [(FRIEND, "user", "把旧杂志按年份重新排了一遍"), (FRIEND2, "user", "https://example.com/a/very/long/link/that/is/shared")]
    assert _scan(qs, tmp_path, rows, "把旧杂志按年份重新排了一遍   # quote: ok\nhttps://example.com/a/very/long/link/that/is/shared\n") == []


def test_her_own_lines_are_listed_but_only_strict_blocks(qs, tmp_path, capsys):
    db = _db(tmp_path / "g.db", [(1, "assistant", "这锅我可不背你找别人去")])
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.md").write_text("她：这锅我可不背，你找别人去\n", encoding="utf-8")
    argv = ["--db", str(db), "--root", str(repo)]
    assert qs.main(argv) == 0
    out = capsys.readouterr().out
    assert "a.md:1  她  一字不差" in out and "这锅" not in out             # 默认只说在哪一行，不把原话打出来
    assert qs.main(argv + ["--strict"]) == 1
    _db(tmp_path / "h.db", [(FRIEND, "user", "这锅我可不背你找别人去"), (1, "assistant", "这锅我可不背你找别人去")])
    assert qs.main(["--db", str(tmp_path / "h.db"), "--root", str(repo)]) == 1      # 群友也说过：算群友的
