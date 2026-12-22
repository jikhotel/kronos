"""
Kronos · 单只股票多维度分析数据层
=================================
零额外依赖：标准库 urllib 直连腾讯财经 / 东方财富公开接口。
在 stock_data.py 之上聚合出「基本面 + 短期资金面 + 板块资金及形态 +
技术形态 + 研报摘要」多维视图，供 /stock-analysis 页面使用。

设计原则：
  - 每个维度独立 try，单个接口失败只降级该维度，不影响整页；
  - 所有对外返回带 source / 说明，便于前端标注数据来源；
  - 研报摘要只呈现真实抓取到的机构观点，抓不到就如实说明，绝不编造。
"""
import os
import re
import json
import html
import time
import datetime
import urllib.request
import urllib.parse

import stock_data as sd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

UA = sd.UA
REF = sd.REF
_analysis_cache = {}          # 内存缓存：{fullcode: (ts, data)}
CACHE_SEC = 180               # 3 分钟，避免频繁请求东财被限流

# 申万二级行业 -> 腾讯一级行业板块 的映射（仅用于板块资金/形态匹配，非行情数据）
# 仅覆盖常见二级行业；未命中的用下面的关键词兜底。
SW2_TO_SW1 = {
    "乘用车": "汽车", "汽车零部件": "汽车", "汽车服务": "汽车", "商用车": "汽车", "摩托车及其他": "汽车",
    "白酒": "食品饮料", "饮料乳品": "食品饮料", "食品加工": "食品饮料", "休闲食品": "食品饮料", "调味发酵品": "食品饮料",
    "半导体": "电子", "消费电子": "电子", "电子化学品": "电子", "元件": "电子", "光学光电子": "电子", "其他电子": "电子",
    "电池": "电力设备", "光伏设备": "电力设备", "风电设备": "电力设备", "电网设备": "电力设备", "电机": "电力设备", "其他电源设备": "电力设备",
    "通信设备": "通信", "通信服务": "通信",
    "软件开发": "计算机", "计算机设备": "计算机", "IT服务": "计算机",
    "化学制药": "医药生物", "中药": "医药生物", "生物制品": "医药生物", "医疗器械": "医药生物", "医药商业": "医药生物", "医疗服务": "医药生物",
    "工业金属": "有色金属", "贵金属": "有色金属", "小金属": "有色金属", "能源金属": "有色金属", "金属新材料": "有色金属",
    "煤炭开采": "煤炭", "焦炭": "煤炭",
    "股份制银行": "银行", "国有银行": "银行", "城商行": "银行", "农商行": "银行", "其他银行": "银行",
    "证券": "非银金融", "保险": "非银金融", "多元金融": "非银金融",
    "房地产开发": "房地产", "房地产服务": "房地产",
    "白酒Ⅱ": "食品饮料", "贵金属Ⅱ": "有色金属",
}

def _map_industry_to_board(industry, board_names):
    """把新浪的申万二级行业映射到行情平台的一级行业板块名。"""
    if not industry:
        return None
    if industry in board_names:
        return industry
    if industry in SW2_TO_SW1 and SW2_TO_SW1[industry] in board_names:
        return SW2_TO_SW1[industry]
    # 关键词兜底：行业名包含板块关键字（如「汽车服务」->「汽车」）
    for b in board_names:
        if b and (b in industry or industry in b):
            return b
    return None


def _num(v):
    return sd._num(v)


def _now():
    return sd._now()


def _get(url, timeout=5, referer=REF, tries=2):
    """GET 返回文本；东财偶发 'Remote end closed connection'，带短重试。
    短超时+少重试：单个接口最坏 ~10s，多维度并发后整页可控，避免卡死。"""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception:
            if i < tries - 1:
                time.sleep(0.6 + i * 0.5)
    return None


def _get_json(url, timeout=5):
    txt = _get(url, timeout=timeout)
    if not txt:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


def _secid(code):
    """东财 secid：沪市 1.xxxxxx，深/京 0.xxxxxx，港股 116.xxxxx。"""
    full = sd._full_code(code)
    if full.startswith("hk"):
        return "116." + full[2:]
    if full.startswith("sh"):
        return "1." + full[2:]
    return "0." + full[2:]


# --------------------------------------------------------------------------
# 1) 个股详情：行业 / 地域 / PE / PB / 市值（东财 push2 stock/get）
# --------------------------------------------------------------------------
def get_profile(code):
    secid = _secid(code)
    url = ("https://push2.eastmoney.com/api/qt/stock/get?secid=%s"
           "&fields=f57,f58,f127,f128,f162,f167,f116,f117,f170,f173,f168,f50" % secid)
    j = _get_json(url)
    d = (j or {}).get("data") or {}
    if not d:
        return {"source": "none", "industry": "", "region": ""}
    return {
        "source": "eastmoney",
        "code": d.get("f57") or "",
        "name": d.get("f58") or "",
        "industry": d.get("f127") or "",       # 所属行业
        "region": d.get("f128") or "",         # 地域板块
        "pe_ttm": (_num(d.get("f162")) / 100.0) if _num(d.get("f162")) is not None else None,
        "pb": (_num(d.get("f167")) / 100.0) if _num(d.get("f167")) is not None else None,
        "total_mv": (_num(d.get("f116")) / 1e8) if _num(d.get("f116")) is not None else None,
        "float_mv": (_num(d.get("f117")) / 1e8) if _num(d.get("f117")) is not None else None,
        "roe": (_num(d.get("f173")) / 100.0) if _num(d.get("f173")) is not None else None,
        "turnover": (_num(d.get("f168")) / 100.0) if _num(d.get("f168")) is not None else None,
        "volume_ratio": (_num(d.get("f50")) / 100.0) if _num(d.get("f50")) is not None else None,
    }


# --------------------------------------------------------------------------
# 2) 个股资金流历史（东财 fflow daykline）：近 N 日主力/超大单净流入
# --------------------------------------------------------------------------
def get_sina_fundflow_history(code, days=60):
    """新浪资金流历史（东财限流时的真实兜底）：近 N 日主力净流入。
    字段：opendate日期 netamount主力净额(元) ratioamount净占比 r0_net超大单净额。"""
    full = sd._full_code(code)
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "MoneyFlow.ssl_qsfx_zjlrqs?daima=%s" % full)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"})
        arr = json.loads(urllib.request.urlopen(req, timeout=6).read().decode("gbk", "ignore"))
        if not isinstance(arr, list) or not arr:
            return {"source": "none", "rows": []}
        # 新浪返回顺序不定，按日期升序排后取最近 N 天
        arr = sorted(arr, key=lambda x: x.get("opendate", ""))
        rows = []
        for r in arr[-days:]:
            rows.append({
                "date": r.get("opendate", ""),
                "main_net": _num(r.get("netamount")),
                "super_net": _num(r.get("r0_net")),
                "main_pct": (_num(r.get("ratioamount")) * 100) if _num(r.get("ratioamount")) is not None else None,
            })
        return {"source": "sina", "rows": rows} if rows else {"source": "none", "rows": []}
    except Exception:
        return {"source": "none", "rows": []}


def get_stock_fundflow(code, days=60):
    secid = _secid(code)
    path = ("?lmt=%d&klt=101&secid=%s&fields1=f1,f2,f3,f7"
            "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65" % (days, secid))
    # 双 host 兜底（东财 push2his 偶发限流）
    j = None
    for host in ("https://push2his.eastmoney.com", "https://push2.eastmoney.com"):
        j = _get_json(host + "/api/qt/stock/fflow/daykline/get" + path)
        if j and ((j.get("data") or {}).get("klines")):
            break
    klines = ((j or {}).get("data") or {}).get("klines") or []
    rows = []
    for line in klines:
        p = line.split(",")
        if len(p) < 7:
            continue
        rows.append({
            "date": p[0],
            "main_net": _num(p[1]),        # 主力净流入（元）
            "small_net": _num(p[2]),
            "mid_net": _num(p[3]),
            "big_net": _num(p[4]),         # 大单
            "super_net": _num(p[5]),       # 超大单
            "main_pct": _num(p[6]),        # 主力净占比
        })
    if not rows:
        # 东财限流 -> 新浪资金流历史兜底（真实数据，非缓存）
        sf = get_sina_fundflow_history(code, days)
        if sf.get("rows"):
            return sf
        # 再退一步：读磁盘缓存（成功抓取时写入）
        cache_f = os.path.join(CACHE_DIR, "fundflow_%s.json" % re.sub(r"\W", "", code))
        try:
            if os.path.exists(cache_f):
                cached = json.load(open(cache_f, encoding="utf-8"))
                crows = cached.get("rows") or []
                if crows:
                    return {"source": "cache", "rows": crows,
                            "note": "显示 %s 缓存数据" % cached.get("date", "")}
        except Exception:
            pass
        return {"source": "none", "rows": []}
    # 成功抓取写入缓存
    try:
        import datetime as _dt
        cache_f = os.path.join(CACHE_DIR, "fundflow_%s.json" % re.sub(r"\W", "", code))
        json.dump({"date": _dt.date.today().strftime("%Y-%m-%d"), "rows": rows},
                  open(cache_f, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return {"source": "eastmoney", "rows": rows}


# --------------------------------------------------------------------------
# 3) 技术形态：从日K计算均线 / 位置 / 量价（纯计算，无网络）
# --------------------------------------------------------------------------
def _ma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) / n


def get_sina_profile(code):
    """新浪公司资料：申万行业 + 概念题材（东财 push2 限流时的稳定兜底）。"""
    full = sd._full_code(code)
    num = full[2:] if full.startswith(("sh", "sz", "bj", "hk")) else full
    url = ("https://vip.stock.finance.sina.com.cn/corp/go.php/vCI_CorpOtherInfo/"
           "stockid/%s/menu_num/5.phtml" % num)
    raw = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("gbk", "ignore")
    except Exception:
        return {"source": "none", "industry": "", "concepts": []}
    if not raw:
        return {"source": "none", "industry": "", "concepts": []}
    txt = re.sub(r"<[^>]+>", " ", raw)
    txt = html.unescape(txt)
    txt = re.sub(r"[ \t\r\f\v]+", " ", txt)

    # 申万行业分类：行业名紧跟在「备注：此为申万行业分类」之前的「<行业名> 点击查看」
    industry = ""
    m = re.search(r"([^\s]{2,20}?)\s*点击查看\s*备注：此为申万行业分类", txt)
    if m:
        industry = m.group(1).strip()
    if not industry:
        m2 = re.search(r"申万行业分类\s+([^\s]{2,20})\s+点击查看", txt)
        if m2:
            industry = m2.group(1).strip()

    # 概念板块：定位「所属概念板块」表头所在的 <table>，提取其中每个 <td> 里的概念名
    concepts = []
    # 用原始 HTML：找第二个 comInfo1 表格（概念表），截取到 </table>
    tbls = re.findall(r'<table[^>]*class="comInfo1"[^>]*>(.*?)</table>', raw, re.S)
    for tbl in tbls:
        if "概念板块" not in tbl:
            continue
        for td in re.findall(r"<td[^>]*>\s*([^<>]{2,20}?)\s*</td>", tbl):
            c = html.unescape(td).strip()
            if c and c not in ("概念板块", "同概念个股", "点击查看", "所属行业板块", "所属概念板块") and "备注" not in c:
                if c not in concepts:
                    concepts.append(c)
            if len(concepts) >= 12:
                break
        break
    return {"source": "sina" if (industry or concepts) else "none",
            "industry": industry, "concepts": concepts[:12]}


def get_tx_sectors():
    """腾讯行业板块排名 + 主力资金流（push2 限流时的稳定兜底）。
    返回 {source, rows:[{sector, pct, pct5, pct20, main_net, main_net5, leader,...}]}。"""
    # 注意：sort_type 仅支持 price/turnover 等，用 zljlr 会返回空；资金字段在每行数据里自带
    url = ("https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
           "?board_type=hy&sort_type=price&direct=down&offset=0&limit=100")
    txt = _get(url, timeout=12, referer="http://gu.qq.com/", tries=2)
    if not txt:
        return {"source": "none", "rows": []}
    try:
        j = json.loads(txt)
    except Exception:
        return {"source": "none", "rows": []}
    rows = []
    for r in ((j.get("data") or {}).get("rank_list") or []):
        name = r.get("name")
        if not name:
            continue
        lzg = r.get("lzg") or {}
        rows.append({
            "sector": name,
            "pct": _num(r.get("zdf")),
            "pct5": _num(r.get("zdf_d5")),
            "pct20": _num(r.get("zdf_d20")),
            "pct60": _num(r.get("zdf_d60")),
            "main_net": _num(r.get("zljlr")),        # 万元
            "main_net5": _num(r.get("zljlr_d5")),
            "main_net20": _num(r.get("zljlr_d20")),
            "leader": lzg.get("name") or "",
            "leader_code": lzg.get("code") or "",
            "leader_pct": _num(lzg.get("zdf")),
        })
    return {"source": "tencent" if rows else "none", "rows": rows}


def get_sina_fundflow(code):
    """新浪当日资金流兜底（东财 push2his 限流时用）。返回当日超大单/大单净额。"""
    full = sd._full_code(code)
    u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         "MoneyFlow.ssi_ssfx_flzjtj?daima=%s" % full)
    txt = _get(u, timeout=10, referer="https://finance.sina.com.cn/", tries=2)
    if not txt:
        return {"source": "none", "row": None}
    try:
        d = json.loads(txt)
    except Exception:
        return {"source": "none", "row": None}
    if not d.get("netamount"):
        return {"source": "none", "row": None}
    def n(k):
        return _num(d.get(k))
    # r0=超大单 r1=大单 r2=中单 r3=小单；*_in-*_out=净额
    super_net = (n("r0_in") or 0) - (n("r0_out") or 0)
    big_net = (n("r1_in") or 0) - (n("r1_out") or 0)
    return {
        "source": "sina",
        "row": {
            "date": datetime.date.today().isoformat(),
            "main_net": n("netamount"),          # 主力净流入（元）
            "super_net": super_net,
            "big_net": big_net,
            "main_pct": n("r0x_ratio"),
        },
    }


def calc_technicals(bars):
    """输入日K bars，输出技术形态指标与评分。"""
    if not bars or len(bars) < 20:
        return {"source": "none", "note": "K线数据不足，无法计算形态"}
    closes = [b["close"] for b in bars if b.get("close") is not None]
    vols = [b["volume"] for b in bars if b.get("volume") is not None]
    if len(closes) < 20:
        return {"source": "none", "note": "收盘价数据不足"}
    px = closes[-1]
    ma5, ma10, ma20, ma60 = _ma(closes, 5), _ma(closes, 10), _ma(closes, 20), _ma(closes, 60)

    # 均线多头/空头排列
    mas = [x for x in (ma5, ma10, ma20, ma60) if x is not None]
    bull = len(mas) >= 3 and all(mas[i] >= mas[i + 1] for i in range(len(mas) - 1))
    bear = len(mas) >= 3 and all(mas[i] <= mas[i + 1] for i in range(len(mas) - 1))
    if bull:
        align = "多头排列"
    elif bear:
        align = "空头排列"
    else:
        align = "均线纠缠"

    # 区间涨跌
    def chg(n):
        if len(closes) > n and closes[-n - 1]:
            return (px / closes[-n - 1] - 1) * 100
        return None

    # 位置分位（250日内或现有区间）
    window = closes[-min(120, len(closes)):]
    hi, lo = max(window), min(window)
    pos = ((px - lo) / (hi - lo) * 100) if hi > lo else 50

    # 量能：近5日均量 / 近20日均量
    v5 = _ma(vols, 5) if vols else None
    v20 = _ma(vols, 20) if vols else None
    vol_ratio = (v5 / v20) if (v5 and v20) else None

    # 评分（0-100，偏中性）
    score = 50
    if ma5 and px >= ma5:
        score += 8
    if ma20 and px >= ma20:
        score += 10
    if ma60 and px >= ma60:
        score += 12
    if bull:
        score += 15
    elif bear:
        score -= 15
    if chg(5) is not None and chg(5) > 0:
        score += 5
    if chg(20) is not None and chg(20) > 0:
        score += 5
    if pos > 70:
        score += 5
    elif pos < 30:
        score -= 5
    score = max(0, min(100, score))

    return {
        "source": "derived",
        "price": round(px, 2),
        "ma5": round(ma5, 2) if ma5 else None,
        "ma10": round(ma10, 2) if ma10 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "ma60": round(ma60, 2) if ma60 else None,
        "align": align,
        "chg5": round(chg(5), 2) if chg(5) is not None else None,
        "chg20": round(chg(20), 2) if chg(20) is not None else None,
        "chg60": round(chg(60), 2) if chg(60) is not None else None,
        "pos_pct": round(pos, 1),
        "range_high": round(hi, 2),
        "range_low": round(lo, 2),
        "vol_ratio5_20": round(vol_ratio, 2) if vol_ratio else None,
        "score": score,
    }


# --------------------------------------------------------------------------
# 4) 板块与题材：所属行业在板块排名/资金流中的位置
# --------------------------------------------------------------------------
def get_sector_context(industry, concepts=None):
    if not industry:
        return {"source": "none", "note": "未识别所属行业"}
    # 优先腾讯板块（稳定）；腾讯无数据再试东财
    tx = get_tx_sectors()
    board_names = [r.get("sector") for r in tx.get("rows", [])]
    board = _map_industry_to_board(industry, board_names)
    txrow = next((r for r in tx.get("rows", []) if r.get("sector") == board), None) if board else None
    if txrow:
        total = len(tx.get("rows", []))
        rank_by_net = sorted(tx.get("rows", []), key=lambda x: (x.get("main_net") or -9e18), reverse=True)
        pos = next((i + 1 for i, r in enumerate(rank_by_net) if r.get("sector") == board), None)
        return {
            "source": "tencent",
            "industry": industry,
            "board": board,
            "sector_pct": txrow.get("pct"),
            "sector_pct5": txrow.get("pct5"),
            "sector_pct20": txrow.get("pct20"),
            "sector_rank_by_flow": pos,
            "sector_total": total,
            "sector_leader": txrow.get("leader", ""),
            "sector_main_net": txrow.get("main_net"),       # 万元
            "sector_main_net5": txrow.get("main_net5"),
            "sector_main_pct": None,
            "concepts": concepts or [],
            "note": "板块资金为当日/5日主力净流入（万元）",
        }
    rank = sd.get_sector_rank()
    flow = sd.get_sector_capital_flow(top=200)
    rrow = next((r for r in rank.get("rows", []) if r.get("sector") == industry), None)
    frow = next((r for r in flow.get("rows", []) if r.get("sector") == industry), None)
    total = len(rank.get("rows", []))
    rpos = (rank.get("rows", []).index(rrow) + 1) if rrow else None
    return {
        "source": "eastmoney" if (rrow or frow) else "none",
        "industry": industry,
        "sector_pct": rrow.get("avg_pct") if rrow else None,
        "sector_rank": rpos,
        "sector_total": total,
        "sector_leader": rrow.get("leader") if rrow else "",
        "sector_main_net": frow.get("main_net") if frow else None,
        "sector_main_pct": frow.get("main_pct") if frow else None,
        "concepts": concepts or [],
        "note": "" if (rrow or frow) else "该行业未匹配到板块行情",
    }


# --------------------------------------------------------------------------
# 5) 研报摘要（东财研报库）：真实机构 / 标题 / 评级 / 盈利预测 / 引用链接
# --------------------------------------------------------------------------
def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def get_reports(code, limit=6):
    """返回真实研报列表；含可点击引用链接。抓不到如实返回 none。"""
    today = datetime.date.today()
    begin = (today - datetime.timedelta(days=730)).strftime("%Y-%m-%d")
    end = today.strftime("%Y-%m-%d")
    url = ("https://reportapi.eastmoney.com/report/list?cb=&industryCode=*&pageSize=%d"
           "&industry=*&rating=*&ratingchange=*&beginTime=%s&endTime=%s&pageNo=1"
           "&fields=&qType=0&orgCode=&code=%s&_=%d" % (limit, begin, end, code, int(time.time())))
    txt = _get(url, timeout=12, referer="https://data.eastmoney.com/")
    if not txt:
        return {"source": "none", "rows": [], "note": "研报接口暂不可用"}
    try:
        j = json.loads(txt)
    except Exception:
        return {"source": "none", "rows": [], "note": "研报数据解析失败"}
    rows = []
    for r in (j.get("data") or [])[:limit]:
        info = r.get("infoCode") or ""
        rows.append({
            "title": _clean(r.get("title")),
            "org": r.get("orgSName") or r.get("orgName") or "",
            "date": (r.get("publishDate") or "")[:10],
            "rating": r.get("emRatingName") or r.get("sRatingName") or "",
            "eps_this": r.get("predictThisYearEps") or "",
            "eps_next": r.get("predictNextYearEps") or "",
            "pe_this": r.get("predictThisYearPe") or "",
            "target_price": r.get("indvAimPriceT") or "",
            "researcher": r.get("researcher") or "",
            "info_code": info,
            "url": ("https://data.eastmoney.com/report/%s.html" % info) if info else
                   "https://data.eastmoney.com/report/stock.jshtml?stockcode=%s" % code,
        })
    return {
        "source": "eastmoney" if rows else "none",
        "total": j.get("hits"),
        "rows": rows,
        "note": "" if rows else "近期无公开研报",
        "disclaimer": "研报要点来自东方财富公开研报库，仅为标题/评级/盈利预测等结构化信息摘要，"
                      "点击标题可查看原文；外资行（如摩根士丹利）中文研报多不公开，本页不编造其内容。",
    }


# --------------------------------------------------------------------------
# 主入口：聚合所有维度
# --------------------------------------------------------------------------
def _fast_kline(code, count=130):
    """轻量日K（双 host 兜底、短超时、不重试），避免限流时拖垮整页。"""
    full = sd._full_code(code)
    param = full + ",day,,," + str(count) + ",qfq"
    hosts = [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ]
    for host in hosts:
        try:
            req = urllib.request.Request(host + "?param=" + param,
                                         headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
            d = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8", "ignore"))
            s = (d.get("data") or {}).get(full, {})
            series = s.get("qfqday") or s.get("day") or s.get("data") or []
            if not series:
                continue
            bars = []
            for r in series[-count:]:
                if isinstance(r, (list, tuple)) and len(r) >= 6:
                    bars.append({"date": str(r[0]), "open": _num(r[1]), "close": _num(r[2]),
                                 "high": _num(r[3]), "low": _num(r[4]), "volume": _num(r[5])})
            if bars:
                return {"source": "realtime", "bars": bars}
        except Exception:
            continue
    return {"source": "none", "bars": []}


def analyze(code, refresh=False):
    full = sd._full_code((code or "").strip())
    now = time.time()
    if not refresh and full in _analysis_cache:
        ts, data = _analysis_cache[full]
        if now - ts < CACHE_SEC:
            return data

    # 六个维度并发抓取（各短超时），避免串行叠加导致页面卡死
    from concurrent.futures import ThreadPoolExecutor
    def _task_quote():
        try:
            return sd.get_quote(full)
        except Exception:
            return {"source": "none", "row": None}
    def _task_profile():
        try:
            return get_profile(full)
        except Exception:
            return {"source": "none", "industry": ""}
    def _task_kline():
        return _fast_kline(full, 130)
    def _task_sina():
        try:
            return get_sina_profile(full)
        except Exception:
            return {"source": "none", "industry": "", "concepts": []}
    def _task_reports():
        try:
            return get_reports(full[2:], 6)
        except Exception:
            return {"source": "none", "rows": []}

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_quote = ex.submit(_task_quote)
        f_profile = ex.submit(_task_profile)
        f_kline = ex.submit(_task_kline)
        f_sina = ex.submit(_task_sina)
        f_reports = ex.submit(_task_reports)
        quote = f_quote.result()
        profile = f_profile.result()
        kline = f_kline.result()
        sp = f_sina.result()
        reports = f_reports.result()

    # 资金流单独错峰请求：东财对并发请求敏感，与上面 5 路同时打会被限流返回 none
    try:
        flow = get_stock_fundflow(full, 60)
    except Exception:
        flow = {"source": "none", "rows": []}

    row = quote.get("row") or {}
    # 东财 push2 限流时用新浪兜底行业/题材
    concepts = []
    if not profile.get("industry") and sp.get("source") == "sina":
        concepts = sp.get("concepts", [])
        profile = {
            "source": "sina+腾讯行情",
            "code": row.get("code") or full[2:],
            "name": row.get("name") or profile.get("name") or "",
            "industry": sp.get("industry", ""),
            "region": "",
            # 估值字段用已修正的腾讯行情兜底（东财 push2 限流时不再全空）
            "pe_ttm": row.get("pe"), "pb": row.get("pb"), "roe": None,
            "total_mv": row.get("total_mv"), "float_mv": row.get("float_mv"),
            "turnover": row.get("turnover"), "volume_ratio": row.get("volume_ratio"),
            "concepts": concepts,
        }
    industry = profile.get("industry") or ""
    tech = calc_technicals(kline.get("bars", []))
    frows = flow.get("rows", [])

    # 短期资金：近 3/5/10/20 日主力净流入
    def net_sum(n):
        vals = [r["main_net"] for r in frows[-n:] if r.get("main_net") is not None]
        return round(sum(vals) / 1e8, 3) if vals else None   # 亿元

    sina_fallback = None
    if not frows:
        sf = get_sina_fundflow(full)
        if sf.get("row"):
            sina_fallback = sf["row"]
            frows = [sf["row"]]          # 用当日一条参与 net1 计算

    fund = {
        "source": flow.get("source") or (sina_fallback and "sina") or "none",
        "days": len(frows),
        "net1": net_sum(1), "net3": net_sum(3), "net5": net_sum(5),
        "net10": net_sum(10), "net20": net_sum(20),
        "recent": [
            {"date": r["date"], "main_net": round(r["main_net"] / 1e8, 3) if r.get("main_net") is not None else None,
             "main_pct": r.get("main_pct"), "super_net": round(r["super_net"] / 1e8, 3) if r.get("super_net") is not None else None}
            for r in frows[-20:]
        ],
        "note": "" if flow.get("rows") else
                ("东财资金流暂不可用，仅显示新浪当日数据" if sina_fallback else "短期资金面数据暂不可用"),
    }
    # 资金评分
    fs = 50
    if fund["net5"] is not None:
        fs += 15 if fund["net5"] > 0 else -15
    if fund["net10"] is not None:
        fs += 15 if fund["net10"] > 0 else -15
    if fund["net3"] is not None:
        fs += 10 if fund["net3"] > 0 else -10
    fund["score"] = max(0, min(100, fs))

    sector = get_sector_context(industry, concepts)
    # reports 已在并发抓取中完成

    # 基本面摘要（估值）：全部用东财 push2 口径。
    # 不用 stock_data.get_quote 的 pe/pb/市值/换手率（腾讯字段索引口径不一致）。
    fundamental = {
        "source": profile.get("source"),
        "pe": profile.get("pe_ttm"),
        "pb": profile.get("pb"),
        "roe": profile.get("roe"),
        "total_mv": profile.get("total_mv"),
        "float_mv": profile.get("float_mv"),
        "turnover": profile.get("turnover"),
        "volume_ratio": profile.get("volume_ratio"),
    }

    # 综合结论（技术 40% + 资金 35% + 板块 25%）
    tscore = tech.get("score") if isinstance(tech.get("score"), (int, float)) else 50
    sscore = 50
    if sector.get("sector_pct") is not None:
        sscore += 12 if sector["sector_pct"] > 0 else -12
    if sector.get("sector_main_net") is not None:
        sscore += 12 if sector["sector_main_net"] > 0 else -12
    sscore = max(0, min(100, sscore))
    total = round(tscore * 0.4 + fund["score"] * 0.35 + sscore * 0.25)
    if total >= 70:
        verdict, tone = "偏强", "up"
    elif total >= 55:
        verdict, tone = "中性偏多", "up"
    elif total >= 45:
        verdict, tone = "中性", "flat"
    elif total >= 30:
        verdict, tone = "中性偏弱", "down"
    else:
        verdict, tone = "偏弱", "down"

    out = {
        "ok": True,
        "code": row.get("code") or full[2:],
        "name": row.get("name") or profile.get("name") or full,
        "updated_at": _now(),
        "quote": {
            "source": quote.get("source"),
            "price": row.get("price"), "pct_change": row.get("pct_change"),
            "open": row.get("open"), "high": row.get("high"), "low": row.get("low"),
            "prev_close": row.get("prev_close"), "amount": row.get("amount"),
            "amplitude": row.get("amplitude"), "time": row.get("time"), "date": row.get("date"),
        },
        "profile": profile,
        "fund": fund,
        "sector": sector,
        "tech": tech,
        "fundamental": fundamental,
        "reports": reports,
        "conclusion": {
            "total": total, "verdict": verdict, "tone": tone,
            "tech_score": tscore, "fund_score": fund["score"], "sector_score": sscore,
            "summary": ("综合技术形态、短期资金与板块环境，%s（%s）当前评分 %d/100，判定「%s」。"
                        "技术面 %d，资金面 %d，板块面 %d。以上为量化打分，不构成投资建议。"
                        % (row.get("name") or full, row.get("code") or full[2:], total, verdict,
                           tscore, fund["score"], sscore)),
        },
    }
    _analysis_cache[full] = (now, out)
    return out


if __name__ == "__main__":
    import sys
    code = sys.argv[1] if len(sys.argv) > 1 else "002594"
    print(json.dumps(analyze(code, refresh=True), ensure_ascii=False, indent=2))
