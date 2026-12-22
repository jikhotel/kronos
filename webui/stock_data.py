"""
Kronos · 当日看板 / 龙虎榜 数据层
=================================
零额外依赖：仅用标准库 urllib 直连 腾讯财经 / 东方财富 公开接口。
与 stock-platform 的 data_source.py 逻辑一致，但彻底去掉 AKShare 依赖：
  - 全A快照 / 板块排名 / 板块资金流 / 龙虎榜 全部走东财公开接口
  - 大盘指数 / 个股实时行情 / K线 / 分时       走腾讯财经
所有对外函数返回 dict，含 source / updated_at 字段，便于前端标注数据来源；
失败时优雅降级（返回 source='none' 或 估算值），不让页面整体崩溃。

解码约定（与 screener_gen.py 对齐）：
  f2 最新价 = 元×100  -> /100
  f3 涨跌幅 = 万分之一 -> /100
  f8 换手率 = 万分之一 -> /100
  f10 量比  = ×100     -> /100
  f6 成交额 / f62 主力净流入 / f20 总市值 / f21 流通市值 = 元（原值）
"""
import os
import json
import math
import time
import datetime
import urllib.request
import urllib.error
import urllib.parse
from collections import defaultdict

# 本机无代理；沙盒内 pop 代理以便直连外网（对本机无副作用）
for _k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
    os.environ.pop(_k, None)

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
REF = "https://quote.eastmoney.com/"

# ---- 东财 push2 clist 字段模板 ----
_FS_ALL = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"          # 沪深京A股
_F_ALL = "f12,f13,f14,f2,f3,f6,f62,f8,f10,f20,f21"
_FS_BOARD = "m:90+t:2"                                  # 行业板块
_F_BOARD = "f12,f14,f3,f104,f105,f128,f140,f137,f20,f8,f62"
_F_BOARD_FLOW = "f12,f14,f3,f62,f184"

SPOT_CACHE = os.path.join(CACHE_DIR, "spot.json")
SPOT_TTL = 60          # 全A快照缓存 60 秒（仪表盘频繁刷新时复用）
SPOT_PAGES = 56        # 全A约 5500+ 只，pz=100 分 56 页（与 screener 一致）
SPOT_PZ = 100


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _num(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        if v in ("-", "", "None", "NaN"):
            return None
        try:
            v = float(v)
        except ValueError:
            return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _get_json(url, timeout=20, tries=6):
    """GET 一个 URL 并返回解析后的 JSON；带重试（东财偶发断连）；失败返回 None。"""
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": REF})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as e:          # 断连 / 超时 -> 重试
            last = e
            time.sleep(2.0 + i)         # 递增退避，缓解东财瞬时限流
    return None


def _em_clist(fs, fields, pz, pn, tries=6, timeout=20):
    """东财 push2 clist 单页 -> diff 字典（{序号: 字段dict}）。
    主域名 push2 偶发被限流，自动回退 push2his。"""
    base = ("?pn=%d&pz=%d&fid=f3&fs=%s&fields=%s" % (pn, pz, fs, fields))
    for host in ("https://push2.eastmoney.com/api/qt/clist/get",
                 "https://push2his.eastmoney.com/api/qt/clist/get"):
        j = _get_json(host + base, timeout=timeout, tries=tries)
        if j and (j.get("data") or {}).get("diff"):
            try:
                return (j.get("data") or {}).get("diff") or {}
            except Exception:
                return {}
    return {}


# --------------------------------------------------------------------------
# 全A实时快照（盘面宽度 / 个股榜单 / 个股资金流 的数据源）
# --------------------------------------------------------------------------
def get_spot(refresh=False, deadline_sec=55):
    """全A行情快照（东方财富 push2）。返回 {source, updated_at, count, rows:[...]}。

    deadline_sec 为整体超时上限：东财偶发限流/断连时，避免仪表盘长时间挂起；
    超时则中断抓取，返回已积累的数据（不足 100 条视为失败）。"""
    if not refresh and os.path.exists(SPOT_CACHE):
        try:
            cache = json.load(open(SPOT_CACHE, encoding="utf-8"))
            age = time.time() - cache.get("saved_at", 0)
            if cache.get("source") == "eastmoney" and age < SPOT_TTL:
                return cache
        except Exception:
            pass

    rows = []
    start_ts = time.time()
    for pn in range(1, SPOT_PAGES + 1):
        diff = _em_clist(_FS_ALL, _F_ALL, SPOT_PZ, pn, tries=2, timeout=10)
        if not diff:
            # 连续空页 = 东财已放弃，提前结束（不再逐页重试 56 页）
            break
        for k, s in diff.items():
            code = s.get("f12")
            price = _num(s.get("f2"))
            if not code or price is None:
                continue
            rows.append({
                "code": str(code),
                "name": s.get("f14") or "",
                "market": int(s["f13"]) if _num(s.get("f13")) is not None else None,
                "price": round(price / 100.0, 2),
                "pct_change": (_num(s.get("f3")) / 100.0) if _num(s.get("f3")) is not None else None,
                "amount": _num(s.get("f6")),                 # 成交额（元）
                "main_net": _num(s.get("f62")),              # 主力净流入（元）
                "turnover": (_num(s.get("f8")) / 100.0) if _num(s.get("f8")) is not None else None,
                "volume_ratio": (_num(s.get("f10")) / 100.0) if _num(s.get("f10")) is not None else None,
                "total_mv": (_num(s.get("f20")) / 1e8) if _num(s.get("f20")) is not None else None,   # 亿
                "float_mv": (_num(s.get("f21")) / 1e8) if _num(s.get("f21")) is not None else None,   # 亿
            })
        if time.time() - start_ts > deadline_sec:
            break
    # 只有抓取足够完整（>= 2000 只）才落缓存，避免限流时的部分页（如 600 只跌幅榜）
    # 覆盖掉之前完整的好缓存。残缺结果仍返回给调用方参考，但不污染缓存。
    if len(rows) >= 2000:
        out = {"source": "eastmoney", "updated_at": _now(), "count": len(rows), "rows": rows}
        try:
            json.dump({**out, "saved_at": time.time()}, open(SPOT_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        return out
    if len(rows) > 100:
        # 保留旧缓存，仅返回本次的残缺结果并标注
        return {"source": "partial", "updated_at": _now(), "count": len(rows), "rows": rows,
                "note": "本次仅抓到 %d 只（可能被限流），已保留上次完整缓存" % len(rows)}
    return {"source": "none", "updated_at": _now(), "count": len(rows), "rows": rows,
            "note": "全A行情获取失败（东财接口不可用或超时），请稍后刷新"}


# --------------------------------------------------------------------------
# 大盘指数（腾讯财经，盘口级，无需东财）
# --------------------------------------------------------------------------
_IDX = [
    ("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指"),
    ("sh000300", "沪深300"), ("sh000688", "科创50"), ("sh000016", "上证50"),
    ("sh000905", "中证500"),
]


def get_indices():
    """大盘指数实时行情。返回 {source, updated_at, rows:[{code,name,price,pct_change}]}。"""
    q = ",".join(c for c, _ in _IDX)
    url = "http://qt.gtimg.cn/q=" + q
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "http://gu.qq.com/"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
    except Exception:
        return {"source": "none", "updated_at": "", "rows": []}
    name_map = {c: n for c, n in _IDX}
    rows = []
    for line in raw.split(";"):
        line = line.strip()
        if "=" not in line:
            continue
        try:
            body = line.split("=", 1)[1].strip().strip('"')
            f = body.split("~")
            if len(f) < 33:
                continue
            code = f[2].strip()
            name = f[1].strip() or name_map.get(code, code)
            price = _num(f[3])
            pct = _num(f[32])
            if not code or price is None:
                continue
            rows.append({"code": code, "name": name, "price": price, "pct_change": pct})
        except Exception:
            continue
    if rows:
        return {"source": "realtime", "updated_at": _now(), "rows": rows}
    return {"source": "none", "updated_at": "", "rows": []}


# --------------------------------------------------------------------------
# 个股主力资金流 Top（由全A快照按主力净流入排序派生）
# --------------------------------------------------------------------------
def get_fund_flow(top=50):
    """个股主力净流入榜（派生自全A快照）。返回 {source, rows:[...]}。"""
    spot = get_spot()
    rows0 = [r for r in spot.get("rows", []) if r.get("main_net") is not None]
    rows0.sort(key=lambda x: x["main_net"], reverse=True)
    rows = []
    for r in rows0[:top]:
        amount = r.get("amount")
        main_pct = (r["main_net"] / amount * 100.0) if (amount and amount > 0) else None
        rows.append({
            "code": r["code"], "name": r["name"], "price": r["price"],
            "pct_change": r.get("pct_change"), "main_net": round(r["main_net"], 0),
            "main_pct": main_pct,
        })
    return {"source": spot.get("source", "none"), "updated_at": spot.get("updated_at", ""), "rows": rows}


# --------------------------------------------------------------------------
# 板块排名（行业涨跌）
# --------------------------------------------------------------------------
def get_sector_rank():
    """行业板块涨跌排名（东财）。返回 {source, rows:[...]}。"""
    diff = _em_clist(_FS_BOARD, _F_BOARD, 500, 1, tries=2, timeout=10)
    rows = []
    for k, s in diff.items():
        name = s.get("f14")
        pct = _num(s.get("f3"))
        if name is None or pct is None:
            continue
        rows.append({
            "sector": str(name),
            "avg_pct": pct / 100.0,
            "up": _num(s.get("f104")),
            "down": _num(s.get("f105")),
            "limit_up": None,
            "leader": s.get("f128") or "",
            "leader_code": s.get("f140") or "",
            "leader_pct": (_num(s.get("f137")) / 100.0) if _num(s.get("f137")) is not None else None,
            "total_mv": (_num(s.get("f20")) / 1e8) if _num(s.get("f20")) is not None else None,
            "turnover": (_num(s.get("f8")) / 100.0) if _num(s.get("f8")) is not None else None,
            "count": None,
        })
    if rows:
        rows.sort(key=lambda x: (x["avg_pct"] if x["avg_pct"] is not None else -999), reverse=True)
        return {"source": "eastmoney", "updated_at": _now(), "rows": rows}
    return {"source": "none", "rows": [], "note": "板块排名获取失败（东财接口不可用）"}


# --------------------------------------------------------------------------
# 板块资金流向（主力净流入）
# --------------------------------------------------------------------------
def get_sector_capital_flow(top=50):
    """板块主力净流入排名（东财）。返回 {source, rows:[...]}。"""
    diff = _em_clist(_FS_BOARD, _F_BOARD_FLOW, 500, 1, tries=2, timeout=10)
    rows = []
    for k, s in diff.items():
        name = s.get("f14")
        net = _num(s.get("f62"))
        if name is None or net is None:
            continue
        rows.append({
            "sector": str(name),
            "main_net": round(net, 0),
            "main_pct": (_num(s.get("f184")) / 100.0) if _num(s.get("f184")) is not None else None,
            "pct_change": (_num(s.get("f3")) / 100.0) if _num(s.get("f3")) is not None else None,
        })
    if rows:
        rows.sort(key=lambda x: x["main_net"], reverse=True)
        return {"source": "eastmoney", "updated_at": _now(), "rows": rows[:top]}
    return {"source": "none", "rows": [], "note": "板块资金流获取失败（东财接口不可用）"}


# --------------------------------------------------------------------------
# 当日龙虎榜（东财 datacenter）
# --------------------------------------------------------------------------
def get_dragon_tiger(days=12):
    """当日龙虎榜（东财）。取最近上榜日的明细。返回 {source, date, rows:[...]}。"""
    today = datetime.datetime.now()
    start = (today - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    end = today.strftime("%Y-%m-%d")
    raw_filter = "(TRADE_DATE>='%s')(TRADE_DATE<='%s')" % (start, end)
    flt = urllib.parse.quote(raw_filter)
    cols = ("SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,CLOSE_PRICE,CHANGE_RATE,"
            "BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,BILLBOARD_DEAL_AMT,"
            "DEAL_NET_RATIO,TURNOVERRATE,FREE_MARKET_CAP,EXPLANATION,EXPLAIN,"
            "D1_CLOSE_ADJCHRATE,D2_CLOSE_ADJCHRATE,D5_CLOSE_ADJCHRATE,D10_CLOSE_ADJCHRATE")
    data = []
    for pn in range(1, 6):   # 最多翻 5 页（每页 1000）
        url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_DAILYBILLBOARD_DETAILS"
               "&columns=" + urllib.parse.quote(cols) +
               "&pageSize=1000&pageNumber=%d&sortColumns=TRADE_DATE,BILLBOARD_NET_AMT"
               "&sortTypes=-1,-1&source=WEB&client=WEB&filter=" % pn + flt)
        j = _get_json(url, timeout=25)
        if not j:
            break
        batch = (j.get("result", {}) or {}).get("data") or []
        if not batch:
            break
        data.extend(batch)
        total = (j.get("result", {}) or {}).get("pages")
        if total and pn >= int(total):
            break

    if data:
        dates = sorted(set(str(r.get("TRADE_DATE", ""))[:10] for r in data), reverse=True)
        latest = dates[0]
        rows = []
        for r in data:
            if str(r.get("TRADE_DATE", ""))[:10] != latest:
                continue
            code = str(r.get("SECURITY_CODE") or "")
            if not code:
                continue
            after = {}
            for n, key in ((1, "D1_CLOSE_ADJCHRATE"), (2, "D2_CLOSE_ADJCHRATE"),
                           (5, "D5_CLOSE_ADJCHRATE"), (10, "D10_CLOSE_ADJCHRATE")):
                v = _num(r.get(key))
                after[n] = v
            rows.append({
                "code": code,
                "name": str(r.get("SECURITY_NAME_ABBR") or ""),
                "date": latest,
                "close": _num(r.get("CLOSE_PRICE")),
                "pct_change": _num(r.get("CHANGE_RATE")),
                "net": _num(r.get("BILLBOARD_NET_AMT")),
                "buy": _num(r.get("BILLBOARD_BUY_AMT")),
                "sell": _num(r.get("BILLBOARD_SELL_AMT")),
                "amount": _num(r.get("BILLBOARD_DEAL_AMT")),
                "net_pct": _num(r.get("DEAL_NET_RATIO")),
                "turnover": _num(r.get("TURNOVERRATE")),
                "float_mv": (_num(r.get("FREE_MARKET_CAP")) / 1e8) if _num(r.get("FREE_MARKET_CAP")) is not None else None,
                "reason": str(r.get("EXPLANATION") or ""),
                "interp": str(r.get("EXPLAIN") or ""),
                "after": after,
            })
        rows.sort(key=lambda x: (x["net"] if x["net"] is not None else -9e18), reverse=True)
        return {"source": "eastmoney", "date": latest, "rows": rows}

    # 降级：实时异动榜（满足龙虎榜风格条件的个股，由全A快照派生）
    spot = get_spot()
    rows0 = [r for r in spot.get("rows", []) if r.get("pct_change") is not None]
    out = []
    for r in rows0:
        pct = r["pct_change"]; to = r.get("turnover") or 0
        flag = None
        if pct >= 9.5:
            flag = "涨停"
        elif pct <= -9.5:
            flag = "跌停"
        elif pct >= 7 and to >= 10:
            flag = "大涨+高换手"
        elif to >= 20:
            flag = "超高换手"
        if flag:
            out.append({"code": r["code"], "name": r.get("name", ""), "date": "", "close": r.get("price"),
                        "pct_change": pct, "net": None, "buy": None, "sell": None, "amount": None,
                        "net_pct": None, "turnover": to, "float_mv": None,
                        "reason": flag + "（龙虎榜候选）", "interp": "", "after": {}})
    out.sort(key=lambda x: (x["pct_change"] or 0), reverse=True)
    return {"source": spot.get("source", "none"), "date": "", "rows": out,
            "note": "东财龙虎榜不可用，已降级为实时异动榜"}


# --------------------------------------------------------------------------
# 个股实时行情 / K线 / 分时（代码点击 -> 弹窗）
# --------------------------------------------------------------------------
def _full_code(code):
    """返回带交易所前缀的完整代码（幂等）：
    已带 sh/sz/bj/hk 前缀则原样返回；5 位纯数字视为港股；其余按首位数字推断
    （6/9->sh, 4/8->bj, 其余->sz）。"""
    code = (code or "").strip().lower()
    if code.startswith(("sh", "sz", "bj", "hk")):
        return code
    if not code or not code[0].isdigit():
        return code
    if len(code) == 5 and code.isdigit():
        return "hk" + code          # 港股 00700
    if code[0] in "69":
        return "sh" + code
    if code[0] in "48":
        return "bj" + code
    return "sz" + code


def get_quote(code):
    """单只个股实时行情（腾讯财经）。返回 {source, row:{...}}。"""
    if not code or len(code) < 6:
        return {"source": "none", "row": None}
    full = _full_code(code)
    url = "http://qt.gtimg.cn/q=" + full
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "http://gu.qq.com/"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
    except Exception:
        return {"source": "none", "row": None}
    for line in raw.split(";"):
        line = line.strip()
        if "=" not in line:
            continue
        try:
            body = line.split("=", 1)[1].strip().strip('"')
            f = body.split("~")
            if len(f) < 45:
                continue
            # 腾讯 qt.gtimg.cn 字段索引（实测校正 2026-12-21）：
            # f[3]现价 f[4]昨收 f[5]开盘 f[6]成交量(手) f[9]成交额(万)
            # f[30]时间 f[31]涨跌额 f[32]涨跌幅 f[33]最高 f[34]最低 f[35]现价/量/额
            # f[37]成交额(万) f[38]换手率 f[39]PE(TTM) f[43]振幅 f[44]流通市值(亿)
            # f[45]总市值(亿) f[46]PB f[49]量比
            date_str = ""
            if len(f) > 35 and "/" in f[35]:
                date_str = f[30][:8] if len(f) > 30 and len(f[30]) >= 8 else ""  # YYYYMMDD 由 time 派生
            return {"source": "realtime", "row": {
                "code": f[2].strip(), "name": f[1].strip(),
                "price": _num(f[3]), "prev_close": _num(f[4]), "open": _num(f[5]),
                "high": _num(f[33]) if len(f) > 33 else None,
                "low": _num(f[34]) if len(f) > 34 else None,
                "volume": _num(f[6]), "amount": (_num(f[37]) or 0) * 1e4 if len(f) > 37 else None,  # 万元->元
                "pct_change": _num(f[32]), "change": _num(f[31]),
                "amplitude": _num(f[43]) if len(f) > 43 else None,
                "turnover": _num(f[38]) if len(f) > 38 else None,
                "pe": _num(f[39]) if len(f) > 39 else None,
                "pb": _num(f[46]) if len(f) > 46 else None,
                "total_mv": _num(f[45]) if len(f) > 45 else None,   # 已是亿元
                "float_mv": _num(f[44]) if len(f) > 44 else None,   # 已是亿元
                "volume_ratio": _num(f[49]) if len(f) > 49 else None,
                "time": f[30].strip() if len(f) > 30 else "",
                "date": date_str,
            }}
        except Exception:
            continue
    return {"source": "none", "row": None}


def get_kline(symbol, period="day", count=120):
    """个股历史 K 线（腾讯财经 qfq 前复权）。返回 {source, bars:[{date,open,close,high,low,volume}]}。"""
    full = _full_code(symbol)
    pmap = {"day": "day", "week": "week", "month": "month"}
    p = pmap.get(period, "day")
    param = full + "," + p + ",,," + str(count) + ",qfq"
    _KLINE_HOSTS = [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ]
    d = None
    for _h in _KLINE_HOSTS:
        d = _get_json(_h + "?param=" + param)
        if d:
            break
    if not d:
        return {"source": "none", "bars": []}
    try:
        s = d.get("data", {}).get(full, {})
        series = (s.get("qfq" + p) or s.get(p) or s.get("data") or [])
        out = []
        for r in series[-count:]:
            if not isinstance(r, (list, tuple)) or len(r) < 6:
                continue
            out.append({
                "date": str(r[0]), "open": _num(r[1]), "close": _num(r[2]),
                "high": _num(r[3]), "low": _num(r[4]), "volume": _num(r[5]),
            })
        return {"source": "realtime", "bars": out}
    except Exception:
        return {"source": "none", "bars": []}


def get_intraday(symbol):
    """当日分时走势（腾讯财经）。返回 {source, date, points:[{t, price}]}。"""
    full = _full_code(symbol)
    url = "https://web.ifzq.gtimg.cn/appstock/app/minute/query?code=" + full
    d = _get_json(url)
    if not d:
        return {"source": "none", "date": "", "points": []}
    try:
        inner = d.get("data", {}).get(full, {}).get("data", {})
        arr = inner.get("data", []) if isinstance(inner, dict) else []
        date = inner.get("date", "") if isinstance(inner, dict) else ""
        pts = []
        for it in arr:
            parts = it.split() if isinstance(it, str) else (it if isinstance(it, (list, tuple)) else None)
            if not parts or len(parts) < 2:
                continue
            t = str(parts[0])
            price = _num(parts[1])
            if price is None:
                continue
            if t.isdigit() and len(t) == 4:
                t = t[:2] + ":" + t[2:]
            pts.append({"t": t, "price": price})
        return {"source": "realtime", "date": date, "points": pts}
    except Exception:
        return {"source": "none", "date": "", "points": []}


# --------------------------------------------------------------------------
# 多交易日分时（腾讯 day/query，一次返回最近 5 个交易日，每日 1 分钟 1 点）
# 供「股票弹窗」按日期切换查看当日走势；含累计量/额，可算准确均价线。
# --------------------------------------------------------------------------
def get_intraday_days(symbol, limit=5):
    """最近 N 个交易日的分时明细。

    返回 {source, code, name, days:[{date, label, prev_close, points:[
        {t, price, volume, amount, avg}]}]}
    volume 为该分钟增量成交量（手/股），avg 为截至该分钟的成交均价。
    """
    full = _full_code(symbol)
    if not full:
        return {"source": "none", "days": []}
    url = "https://web.ifzq.gtimg.cn/appstock/app/day/query?code=" + full
    j = _get_json(url, timeout=12, tries=3)
    if not j:
        return {"source": "none", "days": []}
    try:
        node = (j.get("data") or {}).get(full) or {}
        qt = (node.get("qt") or {}).get(full) or []
        name = str(qt[1]) if len(qt) > 1 else ""
        today_prev = _num(qt[4]) if len(qt) > 4 else None
        raw_days = node.get("data") or []
        if not isinstance(raw_days, list):
            raw_days = []
        # 港股成交量单位为股，A 股为手(×100)
        mult = 1.0 if full.startswith("hk") else 100.0
        days = []
        for blk in raw_days[:limit]:
            if not isinstance(blk, dict):
                continue
            date = str(blk.get("date") or "")
            arr = blk.get("data") or []
            pts = []
            prev_vol = 0.0
            for it in arr:
                if not isinstance(it, str):
                    continue
                p = it.split()
                if len(p) < 2:
                    continue
                t, price = p[0], _num(p[1])
                if price is None:
                    continue
                cumvol = _num(p[2]) if len(p) > 2 else 0.0
                cumamt = _num(p[3]) if len(p) > 3 else 0.0
                vol = (cumvol - prev_vol) if (cumvol is not None and cumvol > prev_vol) else 0.0
                prev_vol = cumvol or 0.0
                avg = (cumamt / (cumvol * mult)) if (cumamt and cumvol) else price
                pts.append({
                    "t": (t[:2] + ":" + t[2:]) if len(t) == 4 and t.isdigit() else t,
                    "price": price, "volume": round(vol, 2),
                    "amount": cumamt, "avg": round(avg, 4),
                })
            if not pts:
                continue
            days.append({
                "date": date,
                "label": (date[4:6] + "-" + date[6:8]) if len(date) == 8 else date,
                "points": pts,
                "prev_close": None,     # 下面按相邻交易日收盘价回填
            })
        # 昨收：第 i 日的昨收 = 前一交易日(索引 i+1) 的最后一个价格
        for i, d in enumerate(days):
            if i + 1 < len(days):
                d["prev_close"] = days[i + 1]["points"][-1]["price"]
            elif i == 0 and today_prev is not None:
                d["prev_close"] = today_prev
            else:
                d["prev_close"] = d["points"][0]["price"]
        if days:
            return {"source": "realtime", "code": full, "name": name,
                    "updated_at": _now(), "days": days}
    except Exception:
        pass
    return {"source": "none", "days": []}


# --------------------------------------------------------------------------
# 真实分钟 K 线（腾讯 mkline，m1/m5/m15/m30/m60）
# --------------------------------------------------------------------------
_MK_HOSTS = (
    "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline",
)


def get_minute_kline(symbol, period="m5", count=320):
    """分钟级 K 线。bar 字段: {dt, date, t, o, c, h, l, v}。"""
    p = period if period in ("m1", "m5", "m15", "m30", "m60") else "m5"
    full = _full_code(symbol)
    if not full:
        return {"source": "none", "period": p, "bars": []}
    param = "%s,%s,,%d" % (full, p, count)
    d = None
    for host in _MK_HOSTS:
        d = _get_json(host + "?param=" + param, timeout=12, tries=2)
        if d:
            break
    if not d:
        return {"source": "none", "period": p, "bars": []}
    try:
        arr = ((d.get("data") or {}).get(full) or {}).get(p) or []
        bars = []
        for r in arr:
            if not isinstance(r, (list, tuple)) or len(r) < 6:
                continue
            dt = str(r[0])
            bars.append({
                "dt": dt, "date": dt[:8],
                "t": (dt[8:10] + ":" + dt[10:12]) if len(dt) >= 12 else dt[8:],
                "o": _num(r[1]), "c": _num(r[2]),
                "h": _num(r[3]), "l": _num(r[4]), "v": _num(r[5]),
            })
        if bars:
            return {"source": "realtime", "code": full, "period": p, "bars": bars}
    except Exception:
        pass
    return {"source": "none", "period": p, "bars": []}


# --------------------------------------------------------------------------
# ETF 资金动向（腾讯实时行情 + 价量资金流估算）
# --------------------------------------------------------------------------
# 主流 ETF 清单：代码 / 名称 / 分类。覆盖宽基、行业、跨境、债券、商品、策略。
ETF_UNIVERSE = [
    ("510300", "沪深300ETF", "宽基"), ("510050", "上证50ETF", "宽基"),
    ("510500", "中证500ETF", "宽基"), ("512100", "中证1000ETF", "宽基"),
    ("588000", "科创50ETF", "宽基"), ("588080", "科创50ETF易方达", "宽基"),
    ("159919", "沪深300ETF嘉实", "宽基"), ("159922", "中证500ETF嘉实", "宽基"),
    ("159845", "中证1000ETF", "宽基"), ("510180", "上证180ETF", "宽基"),
    ("159901", "深证100ETF", "宽基"), ("159915", "创业板ETF", "宽基"),
    ("159948", "创业板ETF南方", "宽基"), ("159949", "创业板50ETF", "宽基"),
    ("510880", "红利ETF", "策略"), ("515180", "红利ETF易方达", "策略"),
    ("512890", "红利低波ETF", "策略"), ("515100", "红利低波100ETF", "策略"),
    ("512480", "半导体ETF", "行业"), ("512760", "芯片ETF", "行业"),
    ("159995", "芯片ETF", "行业"), ("515000", "科技ETF", "行业"),
    ("512000", "券商ETF", "行业"), ("512880", "证券ETF", "行业"),
    ("512800", "银行ETF", "行业"), ("512170", "医疗ETF", "行业"),
    ("512010", "医药ETF", "行业"), ("159929", "医药ETF", "行业"),
    ("515030", "新能源车ETF", "行业"), ("516160", "新能源ETF", "行业"),
    ("512400", "有色金属ETF", "行业"), ("515220", "煤炭ETF", "行业"),
    ("512980", "传媒ETF", "行业"), ("159996", "家电ETF", "行业"),
    ("512690", "酒ETF", "行业"), ("159928", "消费ETF", "行业"),
    ("510630", "消费ETF", "行业"), ("515790", "光伏ETF", "行业"),
    ("516010", "游戏ETF", "行业"), ("159869", "游戏ETF", "行业"),
    ("512720", "计算机ETF", "行业"), ("515880", "通信ETF", "行业"),
    ("512660", "军工ETF", "行业"), ("512710", "军工龙头ETF", "行业"),
    ("513050", "中概互联网ETF", "跨境"), ("513330", "恒生互联网ETF", "跨境"),
    ("513180", "恒生科技指数ETF", "跨境"), ("513130", "恒生科技ETF", "跨境"),
    ("513100", "纳指ETF", "跨境"), ("513500", "标普500ETF", "跨境"),
    ("159941", "纳指ETF", "跨境"), ("513520", "日经ETF", "跨境"),
    ("513030", "德国ETF", "跨境"), ("513080", "法国ETF", "跨境"),
    ("159920", "恒生ETF", "跨境"), ("510900", "H股ETF", "跨境"),
    ("511010", "国债ETF", "债券"), ("511260", "十年国债ETF", "债券"),
    ("511380", "可转债ETF", "债券"), ("511220", "城投债ETF", "债券"),
    ("518880", "黄金ETF", "商品"), ("159934", "黄金ETF", "商品"),
    ("159937", "黄金ETF基金", "商品"), ("518800", "黄金ETF", "商品"),
    ("159980", "有色ETF", "商品"),
]

# ETF 资金动向缓存（60 秒）
_ETF_CACHE_FILE = os.path.join(CACHE_DIR, "etf_flow.json")
_ETF_TTL = 60


def _tencent_code(code):
    """ETF 代码转腾讯前缀：5/6/9 开头沪市，其余深市。"""
    code = (code or "").strip()
    if code[:2].lower() in ("sh", "sz", "bj"):
        return code.lower()
    return ("sh" if code[:1] in "569" else "sz") + code


def get_etf_flow(refresh=False):
    """ETF 资金动向（腾讯实时行情 + 价量资金流估算）。

    返回 {source, updated_at, note, rows:[...], categories:{分类:统计}}。
    rows 字段：code/name/category/price/pct_change/change/amount(亿元)/volume_ratio/
              turnover(估算换手%)/net_flow(亿元,价量估算)/activity(活跃度0-100)/float_mv(亿元)。
    说明：腾讯无主力资金字段，net_flow 为「成交额 × 涨跌幅方向」的价量估算，
          仅表征资金动向强弱，非交易所真实净流入；页面须明确标注。
    """
    # 读缓存
    try:
        if not refresh and os.path.exists(_ETF_CACHE_FILE):
            c = json.load(open(_ETF_CACHE_FILE, encoding="utf-8"))
            if time.time() - c.get("saved_ts", 0) < _ETF_TTL and c.get("rows"):
                return c
    except Exception:
        pass

    codes = ",".join(_tencent_code(c) for c, _, _ in ETF_UNIVERSE)
    url = "https://qt.gtimg.cn/q=" + codes
    raw = ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
    except Exception:
        return {"source": "none", "updated_at": _now(), "rows": [], "categories": {},
                "note": "腾讯 ETF 行情暂不可用，请稍后刷新"}

    meta = {c: (n, cat) for c, n, cat in ETF_UNIVERSE}
    rows = []
    for line in raw.split(";"):
        line = line.strip()
        if '="' not in line:
            continue
        try:
            body = line.split("=", 1)[1].strip().strip('"')
            f = body.split("~")
            if len(f) < 32:
                continue
            code = f[2].strip()
            if code not in meta:
                continue
            name, category = meta[code]
            price = _num(f[3])
            pct = _num(f[32])
            change = _num(f[31])
            if price is None or pct is None:
                continue
            # 成交额：优先 f[35] 的 "价/量/额(元)"，回退 f[37](万元)
            amount_yuan = None
            if len(f) > 35 and "/" in f[35]:
                parts = f[35].split("/")
                if len(parts) >= 3:
                    amount_yuan = _num(parts[2])
            if amount_yuan is None and len(f) > 37:
                amt_wan = _num(f[37])
                amount_yuan = amt_wan * 1e4 if amt_wan is not None else None
            amount_yi = amount_yuan / 1e8 if amount_yuan else None
            # 量比 / 市值
            vr = _num(f[43]) if len(f) > 43 else None
            float_mv = _num(f[44]) if len(f) > 44 else None       # 亿元
            # 估算换手率 = 成交额 / 流通市值
            turnover = (amount_yi / float_mv * 100.0) if (amount_yi and float_mv and float_mv > 0) else None
            # 价量资金流估算（亿元）：成交额 × 涨跌幅方向 × 缩放系数
            net_flow = amount_yi * (pct / 100.0) if amount_yi is not None else None
            # 活跃度评分 0-100：量比(>1放大) + 换手 综合
            score = 0.0
            if vr is not None:
                score += min(vr, 5) / 5 * 50
            if turnover is not None:
                score += min(turnover, 20) / 20 * 50
            rows.append({
                "code": code, "name": name, "category": category,
                "price": price, "pct_change": pct, "change": change,
                "amount": round(amount_yi, 4) if amount_yi is not None else None,
                "volume_ratio": vr,
                "turnover": round(turnover, 2) if turnover is not None else None,
                "net_flow": round(net_flow, 4) if net_flow is not None else None,
                "activity": round(score, 1),
                "float_mv": round(float_mv, 2) if float_mv is not None else None,
            })
        except Exception:
            continue

    if not rows:
        return {"source": "none", "updated_at": _now(), "rows": [], "categories": {},
                "note": "ETF 行情解析失败，请稍后刷新"}

    rows.sort(key=lambda x: (x["net_flow"] if x["net_flow"] is not None else -999), reverse=True)

    # 按分类聚合（只统计有有效 net_flow 的）
    cats = {}
    for r in rows:
        c = r["category"]
        d = cats.setdefault(c, {"category": c, "count": 0, "net_flow": 0.0, "amount": 0.0, "up": 0, "down": 0})
        d["count"] += 1
        if r["net_flow"] is not None:
            d["net_flow"] += r["net_flow"]
        if r["amount"] is not None:
            d["amount"] += r["amount"]
        if r["pct_change"] > 0:
            d["up"] += 1
        elif r["pct_change"] < 0:
            d["down"] += 1
    cat_list = []
    for d in cats.values():
        d["net_flow"] = round(d["net_flow"], 3)
        d["amount"] = round(d["amount"], 3)
        cat_list.append(d)
    cat_list.sort(key=lambda x: x["net_flow"], reverse=True)

    out = {
        "source": "tencent", "updated_at": _now(), "rows": rows,
        "categories": cat_list,
        "note": "资金净流向为「成交额×涨跌方向」的价量估算，非交易所真实净流入数据",
    }
    try:
        json.dump({**out, "saved_ts": time.time()}, open(_ETF_CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return out


if __name__ == "__main__":
    import pprint
    pprint.pprint(get_indices())
    pprint.pprint({k: len(v) if isinstance(v, list) else v for k, v in get_spot().items()})
    pprint.pprint(get_sector_rank()["rows"][:3])
    pprint.pprint(get_sector_capital_flow()["rows"][:3])
    pprint.pprint(get_dragon_tiger(12)["rows"][:3])
