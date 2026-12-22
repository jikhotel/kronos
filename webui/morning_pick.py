# -*- coding: utf-8 -*-
"""
Kronos · 9:26 早盘选股引擎（预测当日收盘涨幅 Top10）
=====================================================
在集合竞价结束（9:25）后执行，融合五个维度对全A打分，预测当日收盘涨幅，
取前 10 只。硬性排除"直接涨停"（一字板 / 竞价高开到涨停价）的个股——
用户要的是"能买进且预测收盘涨幅最大"，不是买不到的涨停板。

五个维度：
  1. 集合竞价强度：开盘跳空幅度（不追涨停）、竞价量比/换手
  2. 早盘资金面：全A快照主力净流入（东财 push2），个股主力净占比
  3. 消息面：东财资讯按股票名搜索近 24h 新闻，正面/负面关键词打分
  4. K线形态：近 60 日前复权，均线多头、位置、量能、突破
  5. 板块效应：所属行业当日涨跌（腾讯板块），顺势加分

纯标准库 + 复用 stock_data / stock_analysis。结果落盘 cache/morning_picks.json，
含每日记录，收盘后可用 verify() 回填实际涨幅验证预测准确度。
"""
import os
import re
import json
import math
import time
import html
import fcntl
import datetime
import threading
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import stock_data as sd

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)
STORE = os.path.join(CACHE_DIR, "morning_picks.json")
LOCK = os.path.join(CACHE_DIR, "morning_picks.lock")
CACHE_SEC = 300

N_PICKS = 10
MIN_AMOUNT = 2e7          # 竞价+早盘成交额 >= 2000万，流动性
MAX_MV = 3000.0           # 市值上限 3000 亿
# 涨停排除阈值：主板 9.8%，创业板/科创板(30/68开头)与北交所(4/8) 19.8%
LIMIT_UP_MAIN = 9.8
LIMIT_UP_20 = 19.8

POS_WORDS = ["涨停", "突破", "新高", "利好", "增持", "回购", "中标", "订单", "业绩预增",
             "净利", "增长", "获批", "签约", "涨价", "超预期", "布局", "量产", "合作",
             "拟收购", "重组", "受益", "扩产", "首次覆盖", "买入", "上调"]
NEG_WORDS = ["跌停", "减持", "亏损", "业绩预减", "下滑", "处罚", "立案", "调查", "风险",
             "退市", "问询", "终止", "失败", "下调", "诉讼", "质押", "解禁", "破发"]


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def _load():
    if not os.path.exists(STORE):
        return {"days": {}, "updated_at": ""}
    try:
        return json.load(open(STORE, encoding="utf-8"))
    except Exception:
        return {"days": {}, "updated_at": ""}


def _save(data):
    data["updated_at"] = _now()
    tmp = STORE + ".tmp"
    json.dump(data, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, STORE)


class _FileLock:
    def __init__(self, path):
        self.f = open(path, "a+")

    def __enter__(self):
        fcntl.flock(self.f.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        self.f.close()


def _is_limit_up(code, pct):
    """判断是否已涨停（竞价高开到涨停价附近，买不进）。"""
    if pct is None:
        return False
    c = (code or "").lstrip("shszbjhk")
    if c.startswith(("30", "68", "4", "8")):
        return pct >= LIMIT_UP_20
    return pct >= LIMIT_UP_MAIN


def _news_score(name, code, max_items=6):
    """东财资讯搜索：近 24h 新闻标题的正面/负面关键词打分。"""
    if not name:
        return {"score": 0, "items": [], "source": "none"}
    param = {
        "uid": "", "keyword": name, "type": ["cmsArticleWebOld"],
        "client": "web", "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "time",
                                       "pageIndex": 1, "pageSize": max_items}},
    }
    url = ("https://search-api-web.eastmoney.com/search/jsonp?cb=&param="
           + urllib.parse.quote(json.dumps(param, ensure_ascii=False)))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": sd.UA,
                                                   "Referer": "https://so.eastmoney.com/"})
        raw = urllib.request.urlopen(req, timeout=4).read().decode("utf-8", "ignore")
        j = json.loads(raw)
    except Exception:
        return {"score": 0, "items": [], "source": "none"}
    arts = ((j.get("result") or {}).get("cmsArticleWebOld") or [])
    today = _today()
    score = 0
    items = []
    for a in arts:
        title = html.unescape(re.sub(r"<[^>]+>", "", a.get("title") or ""))
        date = (a.get("date") or "")[:10]
        hit_pos = [w for w in POS_WORDS if w in title]
        hit_neg = [w for w in NEG_WORDS if w in title]
        if date == today and (hit_pos or hit_neg):
            score += len(hit_pos) * 1.5 - len(hit_neg) * 2.0
            items.append({"title": title, "date": date, "pos": hit_pos, "neg": hit_neg,
                          "url": a.get("url") or ""})
    return {"score": max(-6, min(6, score)), "items": items[:3], "source": "eastmoney" if arts else "none"}


def _fast_kline(code, count=70):
    """早盘专用轻量 K 线：双 host 兜底、短超时、不重试，避免限流拖垮整体。"""
    full = sd._full_code(code)
    param = full + ",day,,," + str(count) + ",qfq"
    hosts = [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ]
    for host in hosts:
        try:
            req = urllib.request.Request(host + "?param=" + param,
                                         headers={"User-Agent": sd.UA, "Referer": "https://gu.qq.com/"})
            d = json.loads(urllib.request.urlopen(req, timeout=5).read().decode("utf-8", "ignore"))
            s = (d.get("data") or {}).get(full, {})
            series = s.get("qfqday") or s.get("day") or s.get("data") or []
            if not series:
                continue
            bars = []
            for r in series[-count:]:
                if isinstance(r, (list, tuple)) and len(r) >= 6:
                    bars.append({"date": str(r[0]), "open": sd._num(r[1]), "close": sd._num(r[2]),
                                 "high": sd._num(r[3]), "low": sd._num(r[4]), "volume": sd._num(r[5])})
            if bars:
                return bars
        except Exception:
            continue
    return []


def _tech_score(code):
    """K线形态打分（轻量抓取 + calc_technicals，失败降级中性）。"""
    try:
        import stock_analysis as sa
        bars = _fast_kline(code)
        if not bars:
            return 50, {}
        t = sa.calc_technicals(bars)
        if t.get("source") == "none":
            return 50, {}
        return t.get("score", 50), {
            "align": t.get("align"), "chg5": t.get("chg5"), "chg20": t.get("chg20"),
            "pos_pct": t.get("pos_pct"), "ma5": t.get("ma5"), "ma20": t.get("ma20"),
        }
    except Exception:
        return 50, {}


def _sector_map():
    """行业 -> 当日板块涨跌（腾讯一级行业），用于板块效应。"""
    try:
        import stock_analysis as sa
        tx = sa.get_tx_sectors()
        return {r["sector"]: r for r in tx.get("rows", [])}
    except Exception:
        return {}


def _industry_map(codes):
    """批量拿个股所属行业（新浪，并发；只处理候选池，数量可控）。"""
    import stock_analysis as sa
    out = {}

    def one(code):
        try:
            sp = sa.get_sina_profile(code)
            return code, sp.get("industry") or ""
        except Exception:
            return code, ""

    with ThreadPoolExecutor(max_workers=10) as ex:
        for code, ind in ex.map(one, codes):
            if ind:
                out[code] = ind
    return out


def _batch_quotes(codes):
    """腾讯批量行情：现价/昨收/开盘/最高/最低/成交额/换手/量比。"""
    out = {}
    codes = list(dict.fromkeys(codes))
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        q = ",".join(sd._full_code(c) for c in chunk)
        url = "http://qt.gtimg.cn/q=" + q
        try:
            req = urllib.request.Request(url, headers={"User-Agent": sd.UA, "Referer": "http://gu.qq.com/"})
            raw = urllib.request.urlopen(req, timeout=12).read().decode("gbk", "ignore")
        except Exception:
            continue
        for line in raw.split(";"):
            if '="' not in line:
                continue
            try:
                f = line.split('"')[1].split("~")
                if len(f) < 46:
                    continue
                code = f[2].strip()
                price = sd._num(f[3]); prev = sd._num(f[4]); openp = sd._num(f[5])
                out[code] = {
                    "price": price, "prev": prev, "open": openp,
                    "pct": sd._num(f[32]), "amount": (sd._num(f[37]) or 0) * 1e4 if len(f) > 37 else None,  # f37 成交额(万元)->元
                    "turnover": sd._num(f[38]), "vr": sd._num(f[46]) if len(f) > 46 else None,
                    "high": sd._num(f[33]), "low": sd._num(f[34]),
                }
            except Exception:
                continue
    return out


def _tencent_fallback():
    """东财 push2 限流时：用 screener_data 的全A代码表 + 腾讯批量报价重建候选池。
    腾讯 qt.gtimg.cn 一次可查 70+ 只，稳定不限流。"""
    uni = os.path.join(HERE, "screener_data.json")
    if not os.path.exists(uni):
        return []
    try:
        stocks = json.load(open(uni, encoding="utf-8")).get("stocks", [])
        codes = [x["code"] for x in stocks]
        meta_by_code = {x["code"]: x for x in stocks}
    except Exception:
        return []
    chunks = [codes[i:i + 70] for i in range(0, len(codes), 70)]

    def _fetch(chunk):
        out = []
        q = ",".join(sd._full_code(c) for c in chunk)
        url = "http://qt.gtimg.cn/q=" + q
        try:
            req = urllib.request.Request(url, headers={"User-Agent": sd.UA, "Referer": "http://gu.qq.com/"})
            raw = urllib.request.urlopen(req, timeout=8).read().decode("gbk", "ignore")
        except Exception:
            return out
        for line in raw.split(";"):
            if '="' not in line:
                continue
            try:
                f = line.split('"')[1].split("~")
                if len(f) < 40:
                    continue
                price = sd._num(f[3])
                if not price or price <= 0:
                    continue
                code = f[2].strip()
                meta = meta_by_code.get(code, {})
                out.append({
                    "code": code, "name": f[1].strip(), "price": price,
                    "pct_change": sd._num(f[32]),
                    "amount": (sd._num(f[37]) or 0) * 1e4,   # 万元->元
                    "main_net": meta.get("mainIn"),          # 昨日主力净流入（历史因子）
                    "turnover": sd._num(f[38]),
                    "volume_ratio": sd._num(f[46]) if len(f) > 46 else None,
                    "total_mv": meta.get("mcap", 0) / 1e8 if meta.get("mcap") else None,
                    "prob": meta.get("prob"),                # 昨日涨停概率（历史因子）
                })
            except Exception:
                continue
        return out

    rows = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for part in ex.map(_fetch, chunks):
            rows.extend(part)
    return rows


def _candidates():
    """候选池：全A快照过滤掉涨停/跌停/停牌/低流动性，取竞价活性高的一批。"""
    spot = sd.get_spot()
    rows = spot.get("rows", [])
    src = spot.get("source", "none")
    if not rows:
        # 东财限流兜底：腾讯全A报价
        rows = _tencent_fallback()
        src = "tencent-fallback"
    # 盘前（<9:25）快照是昨收骨架：price/pct/amount 全为 0，需放宽过滤，
    # 靠后续 _batch_quotes 拿竞价真实数据。9:25 后这些字段有值则正常过滤。
    pre_market = bool(rows) and all((r.get("price") or 0) == 0 for r in rows[:50])
    cands = []
    for r in rows:
        code = r.get("code") or ""
        pct = r.get("pct_change")
        amt = r.get("amount") or 0
        mv = r.get("total_mv") or 0
        if not code:
            continue
        # 排除 ST / *ST / 退市风险股（稳健推荐，不赌垃圾股）
        nm = r.get("name") or ""
        if "ST" in nm.upper() or "退" in nm:
            continue
        if pre_market:
            # 盘前：快照无市值/竞价数据时不过滤，保留骨架，靠 _batch_quotes 补真实竞价
            if mv and not (20 < mv <= MAX_MV):   # 有市值时过滤极端值
                continue
            cands.append(r)
            continue
        if pct is None:
            continue
        if _is_limit_up(code, pct):        # 硬性排除涨停
            continue
        if pct <= -9.5:                    # 排除跌停
            continue
        if pct < -3 or pct > 9.5:
            continue
        # 竞价早期 amount 可能仍为 0（未累计成交），此时不按成交额排除，
        # 只用市值过滤；有成交额时才要求流动性。
        if amt > 0 and amt < MIN_AMOUNT:
            continue
        if mv and mv > MAX_MV:
            continue
        cands.append(r)
    return cands, src + ("(盘前骨架)" if pre_market else "")


def _score_one(c, q, ts, news, sec):
    """综合打分 -> 预测收盘涨幅（%）。"""
    pct = q.get("pct") or c.get("pct_change") or 0
    vr = q.get("vr") or c.get("volume_ratio") or 0
    to = q.get("turnover") or 0
    amt = q.get("amount") or c.get("amount") or 0
    main = c.get("main_net") or 0
    main_ratio = (main / amt) if amt > 0 else 0

    pred = 0.0
    reasons = []

    # 1) 竞价跳空：温和高开(0~5%)最强，太高回落风险，低开扣分
    if 0.5 <= pct <= 5:
        pred += 2.0; reasons.append("竞价高开%.1f%%适中" % pct)
    elif 0 < pct < 0.5:
        pred += 1.0; reasons.append("竞价微高开%.1f%%" % pct)
    elif pct < 0:
        pred += -0.5; reasons.append("竞价低开%.1f%%" % pct)
    elif pct >= 5:
        pred += 0.8; reasons.append("竞价强势%.1f%%" % pct)
    # pct==0（盘前无竞价数据）不加分，避免误判

    # 2) 早盘资金：主力净占比
    if main_ratio > 0.15:
        pred += 2.2; reasons.append("主力净占比%.0f%%" % (main_ratio * 100))
    elif main_ratio > 0.05:
        pred += 1.2; reasons.append("主力净流入")
    elif main_ratio < -0.05:
        pred += -1.0; reasons.append("主力净流出")

    # 3) 量能：竞价/早盘量比（腾讯盘前字段可能是委比，异常大值封顶处理）
    vr = min(vr, 10.0) if vr else vr
    if vr >= 3:
        pred += 1.5; reasons.append("量能活跃%.1f" % vr)
    elif vr >= 1.5:
        pred += 0.9; reasons.append("量比%.1f" % vr)
    elif vr >= 1.0:
        pred += 0.4
    elif vr and vr < 0.5:
        pred -= 0.5

    # 4) 技术形态
    ts_score = ts if isinstance(ts, (int, float)) else 50
    pred += (ts_score - 50) * 0.05
    if ts_score >= 65:
        reasons.append("K线形态强")

    # 5) 板块效应
    if sec:
        spct = sec.get("pct")
        if spct is not None:
            if spct > 1:
                pred += 1.0; reasons.append("板块涨%.1f%%" % spct)
            elif spct < -1:
                pred -= 0.8; reasons.append("板块弱")

    # 6) 消息面
    ns = news.get("score", 0)
    pred += ns * 0.4
    if ns > 0:
        reasons.append("消息面偏正面")
    elif ns < 0:
        reasons.append("消息面偏负面")

    pred = round(pred, 2)
    return pred, reasons


def generate(force=False, date=None):
    """生成当日 9:26 早盘推荐 Top10。"""
    date = date or _today()
    with _FileLock(LOCK):
        data = _load()
        day = data["days"].setdefault(date, {})
        if day.get("morning926") and not force:
            return day["morning926"]

        t0 = time.time()
        cands, spot_src = _candidates()
        if not cands:
            fb_n = len(_tencent_fallback())
            rec = {"ok": False, "date": date,
                   "error": "候选池为空（行情接口不可用） spot=%s fallback=%d" % (spot_src, fb_n),
                   "generated_at": _now()}
            day["morning926"] = rec; _save(data); return rec

        # 取竞价活性最高的一批做深度分析（按涨幅+量比粗排，控制接口请求量）
        # 盘前骨架无涨幅/量比，退化为按市值适中度粗排（100~800亿优先）
        def _act(r):
            pct = r.get("pct_change") or 0
            vr = r.get("volume_ratio") or 0
            if pct == 0 and vr == 0 and (r.get("amount") or 0) == 0:
                # 盘前骨架：用昨日涨停概率 + 量比 + 主力净流入方向做历史因子预筛
                prob = r.get("prob") or 0
                mn = r.get("main_net") or 0
                return prob + min(vr, 10) * 2 + (3 if mn > 0 else 0)
            return pct + min(vr, 10) * 0.5
        cands.sort(key=_act, reverse=True)
        shortlist = cands[:60]

        quotes = _batch_quotes([c["code"] for c in shortlist])
        inds = _industry_map([c["code"] for c in shortlist])
        sec = _sector_map()

        # 二次校验：竞价已涨停排除，先筛出有效候选
        valid = []
        for c in shortlist:
            code = c["code"]
            q = quotes.get(code) or {}
            pct = q.get("pct") if q.get("pct") is not None else c.get("pct_change")
            if _is_limit_up(code, pct):
                continue
            valid.append((c, q, pct))

        # 并发拿 K线形态 + 消息面（原逐只串行，接口限流时会卡住数分钟）
        def _enrich(item):
            c, q, pct = item
            code = c["code"]
            ts, tinfo = _tech_score(code)
            news = _news_score(c.get("name") or "", code)
            return code, ts, tinfo, news

        enriched = {}
        with ThreadPoolExecutor(max_workers=12) as ex:
            for code, ts, tinfo, news in ex.map(_enrich, valid):
                enriched[code] = (ts, tinfo, news)

        picks = []
        for c, q, pct in valid:
            code = c["code"]
            ts, tinfo, news = enriched.get(code, (50, {}, {"score": 0, "items": []}))
            name = c.get("name") or ""
            industry = inds.get(code, "")
            secrow = None
            if industry:
                # 申万二级 -> 一级板块模糊匹配
                import stock_analysis as sa
                board = sa._map_industry_to_board(industry, list(sec.keys()))
                secrow = sec.get(board) if board else None
            pred, reasons = _score_one(c, q, ts, news, secrow)
            picks.append({
                "code": code, "name": name,
                "open_pct": round(pct, 2) if pct is not None else None,
                "price": q.get("price"), "amount": amt if (amt := q.get("amount") or c.get("amount")) else None,
                "main_net": c.get("main_net"), "turnover": q.get("turnover") or c.get("turnover"),
                "volume_ratio": q.get("vr") or c.get("volume_ratio"),
                "industry": industry, "tech": tinfo, "news": news,
                "pred_pct": pred, "reasons": reasons[:5],
                "score": round(50 + pred * 8, 1),
            })

        picks.sort(key=lambda x: x["pred_pct"], reverse=True)
        top = picks[:N_PICKS]
        for i, p in enumerate(top, 1):
            p["rank"] = i

        # 消息面聚合说明
        exp = [p for p in picks if p["news"].get("score", 0) > 0]
        rec = {
            "ok": True, "date": date, "slot": "morning926",
            "generated_at": _now(), "elapsed_sec": round(time.time() - t0, 1),
            "candidates": len(cands), "analyzed": len(picks),
            "data_source": {"spot": spot_src, "news": "eastmoney", "kline": "tencent", "sector": "tencent"},
            "excluded": "已硬性排除竞价涨停（主板≥9.8%/创业科创北交≥19.8%）与跌停、低流动性个股",
            "news_positive_count": len(exp),
            "picks": top,
            "disclaimer": "基于集合竞价资金/消息面/K线形态的量化预测，预测涨幅非承诺，"
                          "收盘后可用 verify() 回填真实涨幅检验。不构成投资建议。",
            "verified": False,
        }
        day["morning926"] = rec
        _save(data)
        return rec


def verify(date=None):
    """收盘后回填实际收盘涨幅，检验预测准确度。"""
    date = date or _today()
    with _FileLock(LOCK):
        data = _load()
        rec = (data["days"].get(date) or {}).get("morning926")
        if not rec or not rec.get("ok"):
            return {"ok": False, "error": "无当日推荐记录"}
        quotes = _batch_quotes([p["code"] for p in rec["picks"]])
        errs = []
        for p in rec["picks"]:
            q = quotes.get(p["code"]) or {}
            if q.get("price") and q.get("prev"):
                actual = (q["price"] / q["prev"] - 1) * 100
                p["actual_pct"] = round(actual, 2)
                errs.append(abs(actual - p["pred_pct"]))
        rec["verified"] = True
        rec["verified_at"] = _now()
        rec["mae"] = round(sum(errs) / len(errs), 2) if errs else None
        _save(data)
        return {"ok": True, "mae": rec["mae"], "picks": rec["picks"]}


def start_scheduler():
    """后台守护线程：交易日 9:26 自动生成一次，15:05 自动回填验证。
    每 20 秒检查一次，当天只触发一次（靠记录是否存在去重）。"""
    def loop():
        last_gen_date = None
        last_ver_date = None
        while True:
            try:
                now = datetime.datetime.now()
                hm = now.strftime("%H:%M")
                d = _today()
                weekday = now.weekday() < 5   # 周一~周五
                # 9:26~9:35 窗口内生成
                if weekday and "09:26" <= hm <= "09:35" and last_gen_date != d:
                    data = _load()
                    if not (data["days"].get(d, {}).get("morning926") or {}).get("ok"):
                        generate()
                    last_gen_date = d
                # 15:05~15:30 回填验证
                if weekday and "15:05" <= hm <= "15:30" and last_ver_date != d:
                    data = _load()
                    rec = (data["days"].get(d, {}).get("morning926") or {})
                    if rec.get("ok") and not rec.get("verified"):
                        verify(d)
                    last_ver_date = d
            except Exception:
                pass
            time.sleep(20)
    t = threading.Thread(target=loop, daemon=True, name="morning-pick-scheduler")
    t.start()
    return t


def state():
    """最近 N 天记录（页面展示）。"""
    data = _load()
    days = data.get("days", {})
    out = []
    for d in sorted(days.keys(), reverse=True)[:10]:
        r = days[d].get("morning926")
        if r:
            out.append({"date": d, "ok": r.get("ok"), "generated_at": r.get("generated_at"),
                        "verified": r.get("verified"), "mae": r.get("mae"),
                        "picks": r.get("picks", [])[:10]})
    return {"days": out, "updated_at": data.get("updated_at")}


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "generate"
    if cmd == "generate":
        print(json.dumps(generate(force="--force" in sys.argv), ensure_ascii=False, indent=2))
    elif cmd == "verify":
        print(json.dumps(verify(), ensure_ascii=False, indent=2))
    elif cmd == "state":
        print(json.dumps(state(), ensure_ascii=False, indent=2))
