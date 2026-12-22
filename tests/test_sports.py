"""41.0 赛况：瓦的比赛细到每张图和选手（net/sports.py 的 parse_vlr_match / vlr_detail_lines）。页面是照 vlr.gg 的结构自己拼的小样。"""
import asyncio
def _vlr_row(name, team, rating, acs, k, d, a):
    def cell(col, v):
        return (f'<div class="ovw-cell" data-col="{col}"><span class="stats-sq"><span class="side mod-both">{v}</span>'
                f'<span class="side mod-t">9</span><span class="side mod-ct">9</span></span></div>')
    kda = "".join(f'<span class="ovw-kda-stat" data-col="{c}"><span class="side mod-both">{v}</span><span class="side mod-t">0</span></span>'
                  for c, v in (("kills", k), ("deaths", d), ("assists", a)))
    return (f'<div class="ovw-row"> <div class="ovw-cell mod-player"><a href="/player/1/x"><div class="ovw-player-name text-of">{name}</div>'
            f'<div class="ovw-player-tag ge-text-light">{team}</div></a></div>{cell("rating2", rating)}{cell("acs", acs)}'
            f'<div class="ovw-cell mod-kda"><span class="stats-sq mod-kda">{kda}</span></div>{cell("kast", "80%")}</div>')


def _vlr_game(gid, mp, sa, sb, pick, rows):
    picked = f'<span class="picked mod-{pick} ge"> PICK </span>' if pick else ""
    hdr = "" if gid == "all" else (
        f'<div class="vm-stats-game-header"><div class="team"><div class="score mod-win" style="x">{sa} </div><div><div class="team-name"> 甲队 </div></div></div>'
        f'<div class="map"><div class="map-name"><span style="x"> {mp} {picked}</span></div></div>'
        f'<div class="team mod-right"><div><div class="team-name"> 乙队 </div></div><div class="score " style="x">{sb}</div></div></div>')
    return (f'<div class="vm-stats-game " data-game-id="{gid}">{hdr}<div class="vm-stats-container"><div class="ovw-table">'
            f'<div class="ovw-row mod-head"><div class="ovw-th mod-player"></div></div>{"".join(rows)}</div></div></div>')


VLR_PAGE = "<html>" + _vlr_game("11", "Lotus", 13, 1, 1, [_vlr_row("阿一", "甲", "2.32", "431", 23, 6, 7), _vlr_row("乙一", "乙", "0.50", "120", 5, 14, 2)]) \
    + _vlr_game("all", "", 0, 0, 0, [_vlr_row("阿一", "甲", "1.80", "350", 40, 20, 12), _vlr_row("阿二", "甲", "1.20", "240", 30, 25, 9),
                                     _vlr_row("阿三", "甲", "0.90", "180", 20, 28, 5), _vlr_row("乙一", "乙", "0.70", "150", 18, 30, 6),
                                     _vlr_row("乙二", "乙", "1.10", "220", 28, 27, 8)]) \
    + _vlr_game("12", "Bind", 13, 9, 2, [_vlr_row("阿一", "甲", "1.30", "270", 17, 14, 5)]) + "</html>"


def test_parse_vlr_match_maps_and_players():
    from aigroup.net.sports import parse_vlr_match, vlr_detail_lines
    d = parse_vlr_match(VLR_PAGE)
    assert [(x["map"], x["sa"], x["sb"], x["pick"]) for x in d["maps"]] == [("Lotus", 13, 1, "a"), ("Bind", 13, 9, "b")]
    assert d["maps"][0]["a"] == "甲队" and d["maps"][0]["players"][0] == {"name": "阿一", "team": "甲", "rating": "2.32", "acs": "431",
                                                                         "k": "23", "d": "6", "a": "7"}
    assert len(d["all"]) == 5
    lines = vlr_detail_lines({}, d)
    assert lines[0] == "  · 每张图（甲队 在前）：图一 Lotus 13:1（甲队 选的），图二 Bind 13:9（乙队 选的）"
    assert "甲：阿一（评分 1.80，ACS 350，40/20/12）、阿二（评分 1.20，ACS 240，30/25/9）" in lines[1]
    assert "乙：乙二（评分 1.10" in lines[1] and "阿三" not in lines[1]              # 每队只列数据最好的两个
    assert parse_vlr_match("<html>改版了</html>") == {"maps": [], "all": []} and vlr_detail_lines({}, {"maps": [], "all": []}) == []


def test_brief_adds_detail_for_asked_valorant_match(monkeypatch):
    from datetime import datetime, timedelta

    from aigroup.net import sports as S
    hub = S.SportsHub()
    now = datetime.now(S.TZ8)
    ms = [{"src": "vlr.gg", "league": "VCT China", "a": "EDG", "b": "FPX", "sa": "2", "sb": "0", "time": now - timedelta(hours=3),
           "status": "已结束", "bo": "", "game": "valorant", "approx": True, "url": "https://www.vlr.gg/1/edg-vs-fpx"},
          {"src": "vlr.gg", "league": "VCT China", "a": "EDG", "b": "BLG", "sa": None, "sb": None, "time": now + timedelta(days=1),
           "status": "未开始", "bo": "", "game": "valorant", "approx": True, "url": "https://www.vlr.gg/2/edg-vs-blg"}]

    async def gather(text):
        return ms, ["vlr"]
    asked = []

    async def get(url, ttl, **kw):
        asked.append(url)
        return VLR_PAGE
    monkeypatch.setattr(hub, "gather", gather)
    monkeypatch.setattr(hub, "_get", get)
    out = asyncio.run(hub.brief("EDG 瓦的比赛打得怎么样"))
    assert asked == ["https://www.vlr.gg/1/edg-vs-fpx"]                             # 只看打完的那场，没开始的不看
    assert "EDG 2:0 FPX" in out and "图一 Lotus 13:1" in out and "阿一（评分 1.80" in out
    assert out.index("图一 Lotus") < out.index("EDG vs BLG")                        # 细节紧跟在那一场后面


def test_vlr_results_page_winner_has_caret(monkeypatch):
    """41.0 赛果页里赢的那队名字前面有个小箭头：以前认不出来，打完的比赛整场被跳过。"""
    from aigroup.net import sports as S

    def item(href, a, b, sa, sb, win_a, eta):
        def team(name, score, win):
            caret = '<i class="sp-hide fa fa-caret-right" style="position: absolute"></i> ' if win else ""
            return (f'<div class="match-item-vs-team {"mod-winner" if win else ""}"> <div class="match-item-vs-team-name"> {caret}'
                    f'<div class="text-of"> <span class="flag mod-tr"></span> {name} </div> </div> '
                    f'<div class="match-item-vs-team-score sp-mask mod-dash"> {score} </div> </div>')
        return (f'<a href="{href}" class="wf-module-item match-item mod-color"> <div class="match-item-time"> 12:30 AM </div> '
                f'<div class="match-item-vs"> {team(a, sa, win_a)} {team(b, sb, not win_a)} </div> '
                f'<div class="match-item-eta"> <div class="ml mod-completed"> <div class="ml-status">Completed</div> '
                f'<div class="ml-eta mod-completed">{eta} ago</div> </div> </div> '
                f'<div class="match-item-event text-of"> <div class="match-item-event-series text-of"> Upper Final </div> 某某杯 2026 </div> '
                f'<div class="match-item-icon"></div> </a>')
    results = "<html>" + item("/11/a-vs-b", "甲队", "乙队", 2, 0, True, "2h 30m") + item("/12/c-vs-d", "丙队", "丁队", 1, 2, False, "1d 3h") + "</html>"
    hub = S.SportsHub()

    async def get(url, ttl, **kw):
        return results if url.endswith("/results") else "<html></html>"
    monkeypatch.setattr(hub, "_get", get)
    ms = asyncio.run(hub.vlr())
    assert [(m["a"], m["sa"], m["sb"], m["b"], m["status"]) for m in ms] == [("甲队", "2", "0", "乙队", "已结束"), ("丙队", "1", "2", "丁队", "已结束")]
    assert ms[0]["url"] == "https://www.vlr.gg/11/a-vs-b" and ms[1]["url"].endswith("/12/c-vs-d")
