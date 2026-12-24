# -*- coding: utf-8 -*-
"""
Kronos · 多时段自动选股 + 自进化引擎
=====================================
三个时段各选 30 支"当日/次日最有上涨机会"的股票：
  - auction 竞价档 09:27：集合竞价结束后，抓竞价强度选股，当日收盘验证
  - morning 早盘档 10:00：开盘半小时，抓早盘资金动量选股，当日收盘验证
  - tail    尾盘档 14:40：尾盘资金流入选股，次日开盘价验证

成功判定（二元）：
  - 竞价档 / 早盘档：盘中最高涨幅 > 5% **或** 收盘涨幅 > 2%
  - 尾盘档：次日开盘涨幅 >= 2%

自进化：
  六因子（gap/flow/volume/tech/sector/news）各有独立权重，且每个时段单独一套。
  每次验证后，用"成功组平均因子分 - 失败组平均因子分"作区分度，按学习率
  调整权重并做均值回归正则，使判断逻辑随成功率反馈持续迭代、成功率逐步升高。

纯标准库 + 复用 morning_pick / stock_data / stock_analysis 数据层。
结果落盘 cache/auto_picks.json，网页报告 /auto-pick 读取展示。
"""
import os
import json
import time
import fcntl
import random
import datetime
import threading
import urllib.request

import stock_data as sd
import morning_pick as mp

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)
STORE = os.path.join(CACHE_DIR, "auto_picks.json")
LOCK = os.path.join(CACHE_DIR, "auto_picks.lock")

N_PICKS = 30
SHORTLIST = 90            # 深挖候选数（够选 30，留出涨停/过滤余量）
LR = 0.18                 # 权重学习率
REG = 0.02                # 向 1.0 均值回归正则，防单点过拟合
W_MIN, W_MAX = 0.30, 2.60 # 权重上下限
MIN_SAMPLES = 12          # 触发进化所需最小验证样本数
LOOKBACK = 600            # 进化只取最近 N 个样本

# 六因子 & 三档独立权重
FACTORS = ["gap", "flow", "volume", "tech", "sector", "news"]
DEFAULT_W = {f: 1.0 for f in FACTORS}

SLOTS = {
    "auction": {"name": "竞价档", "time": "09:27", "verify": "close", "desc": "集合竞价强度选股，当日收盘验证"},
    "morning": {"name": "早盘档", "time": "10:00", "verify": "close", "desc": "早盘资金动量选股，当日收盘验证"},
    "tail":    {"name": "尾盘档", "time": "14:40", "verify": "next_open", "desc": "尾盘资金流入选股，次日开盘验证"},
}

# 成功阈值（可在网页弹窗中修改，持久化到 cache/auto_picks.json 的 rules 节点）
DEFAULT_RULES = {
    "version": 1,
    "intraday_target": 5.0,    # 盘中最高涨幅 > 5%
    "close_target": 2.0,       # 收盘涨幅 > 2%
    "next_open_target": 2.0,   # 次日开盘涨幅 >= 2%
    "updated_at": None,
}
RULE_KEYS = ("intraday_target", "close_target", "next_open_target")
LIMIT_UP_MAIN = 9.8
LIMIT_UP_20 = 19.8


# ----------------------------- 基础工具 -----------------------------
def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def _date_offset(d, days):
    """日期字符串 +/- N 天。"""
    x = datetime.datetime.strptime(d, "%Y-%m-%d").date()
    return (x + datetime.timedelta(days=days)).strftime("%Y-%m-%d")


def _load():
    if not os.path.exists(STORE):
        return {"days": {}, "weights": {s: dict(DEFAULT_W) for s in SLOTS},
                "evolution": [], "rules": dict(DEFAULT_RULES)}
    try:
        d = json.load(open(STORE, encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("days", {})
    d.setdefault("weights", {})
    for s in SLOTS:
        d["weights"].setdefault(s, dict(DEFAULT_W))
    d.setdefault("evolution", [])
    d.setdefault("rules", dict(DEFAULT_RULES))
    return d


def _save(data):
    data["asof"] = _now()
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


# ----------------------------- 判断规则（可配置） -----------------------------
def get_rules(data=None):
    """读取当前判断阈值；老数据/异常值自动回落到默认值。"""
    d = data if data is not None else _load()
    r = dict(DEFAULT_RULES)
    for k, v in (d.get("rules") or {}).items():
        if k in r:
            r[k] = v
    for k in RULE_KEYS:
        try:
            v = float(r[k])
            r[k] = round(v, 2) if -50 <= v <= 50 else DEFAULT_RULES[k]
        except (TypeError, ValueError):
            r[k] = DEFAULT_RULES[k]
    try:
        r["version"] = int(r.get("version") or 1)
    except (TypeError, ValueError):
        r["version"] = 1
    return r


def rule_text(mode, rules=None):
    """给页面展示的规则文案。"""
    r = rules or get_rules()
    if mode == "close":
        return "盘中最高涨幅 > %g%% 或 收盘涨幅 > %g%%" % (r["intraday_target"], r["close_target"])
    return "次日开盘涨幅 >= %g%%" % r["next_open_target"]


def _rule_snapshot(mode, rules):
    """写入每条记录的规则快照：弹窗可看到判定当时用的是哪版阈值。"""
    if mode == "close":
        return {"version": rules["version"], "intraday_target": rules["intraday_target"],
                "close_target": rules["close_target"]}
    return {"version": rules["version"], "next_open_target": rules["next_open_target"]}


def _judge(p, mode, rules):
    """按给定规则判定单只股票。返回 (success, 依据文本)。"""
    if mode == "close":
        hp, cp = p.get("high_pct"), p.get("close_pct")
        a = hp is not None and hp > rules["intraday_target"]
        b = cp is not None and cp > rules["close_target"]
        why = ("盘中最高 %s%% %s %g%%" % (sg_num(hp), ">" if a else "≤", rules["intraday_target"])) + "；" + \
              ("收盘 %s%% %s %g%%" % (sg_num(cp), ">" if b else "≤", rules["close_target"]))
        return bool(a or b), why
    nop = p.get("next_open_pct")
    ok = nop is not None and nop >= rules["next_open_target"]
    return bool(ok), ("次日开盘 %s%% %s %g%%" % (sg_num(nop), "≥" if ok else "<", rules["next_open_target"]))


def sg_num(v):
    return "—" if v is None else ("%+.2f" % v)


def _reverify_locked(data, rules=None):
    """用当前规则重算所有已验证记录（复用已存的实际涨幅，不重新抓行情）。调用时已持锁。"""
    r = rules or get_rules(data)
    cnt = {"records": 0, "picks": 0}
    for d in sorted(data["days"].keys()):
        for slot in ("auction", "morning", "tail"):
            rec = data["days"][d].get(slot) or {}
            if not rec.get("verified"):
                continue
            mode = SLOTS[slot]["verify"]
            succ = 0
            for p in rec.get("picks", []):
                p["success"], p["judge_basis"] = _judge(p, mode, r)
                p["rule_snapshot"] = _rule_snapshot(mode, r)
                succ += 1 if p["success"] else 0
            rec["success_count"] = succ
            rec["success_rate"] = round(succ / len(rec["picks"]) * 100, 1) if rec.get("picks") else 0
            rec["rule_version"] = r["version"]
            cnt["records"] += 1
            cnt["picks"] += len(rec.get("picks", []))
    # 重算成功标记后，同步按新胜率回放寻优三档权重
    for slot in SLOTS:
        _auto_tune_locked(data, slot, "review")
    data["reverified_at"] = _now()
    _save(data)
    return cnt


def reverify_all():
    """对外：按当前规则重算历史成功标记。不重新抓行情，秒级完成。"""
    with _FileLock(LOCK):
        data = _load()
        rules = get_rules(data)
        cnt = _reverify_locked(data, rules)
    return {"ok": True, "version": rules["version"], "rules": rules, **cnt}


def set_rules(new_rules, reverify=True):
    """修改判断阈值并持久化。reverify=True 时立即重算历史成功标记。"""
    updates = {}
    for k in RULE_KEYS:
        if k not in new_rules:
            continue
        try:
            v = float(new_rules[k])
        except (TypeError, ValueError):
            raise ValueError("%s 必须是数字" % k)
        if not (-50 <= v <= 50):
            raise ValueError("%s 超出允许范围 -50 ~ 50" % k)
        updates[k] = round(v, 2)
    if not updates:
        raise ValueError("没有可更新的阈值")
    with _FileLock(LOCK):
        data = _load()
        old = get_rules(data)
        rules = dict(old)
        rules.update(updates)
        rules["version"] = old["version"] + 1
        rules["updated_at"] = _now()
        data["rules"] = rules
        # 记录变更历史，便于追溯
        hist = list(data.get("rule_history") or [])
        hist.append({"version": rules["version"], "time": _now(), "old":
                     {k: old[k] for k in RULE_KEYS}, "new": {k: rules[k] for k in RULE_KEYS}})
        data["rule_history"] = hist[-30:]
        cnt = _reverify_locked(data, rules) if reverify else None
    return {"ok": True, "old": old, "rules": rules, "reverified": cnt,
            "note": "历史成功率已按新规则重算；因子权重在下一次验证时按新规则继续进化。" if reverify
                    else "阈值已保存，历史标记未重算。"}


def _is_limit_up(code, pct):
    if pct is None:
        return False
    c = (code or "").lstrip("shszbjhk")
    if c.startswith(("30", "68", "4", "8")):
        return pct >= LIMIT_UP_20
    return pct >= LIMIT_UP_MAIN


def _batch_quotes(codes):
    """腾讯批量行情：现价/昨收/开盘/最高/最低/涨幅/成交额/换手/量比。
    f[3]现价 f[4]昨收 f[5]开盘 f[6]最高? -> 实测 f[33]最高 f[34]最低 f[32]涨幅 f[37]成交额(万) f[38]换手 f[46]量比
    """
    out = {}
    codes = list(dict.fromkeys(codes))
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        q = ",".join(sd._full_code(c) for c in chunk)
        url = "http://qt.gtimg.cn/q=" + q
        try:
            req = urllib.request.Request(url, headers={"User-Agent": sd.UA, "Referer": "http://gu.qq.com/"})
            raw = urllib.request.urlopen(req, timeout=8).read().decode("gbk", "ignore")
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
                out[code] = {
                    "price": sd._num(f[3]), "prev": sd._num(f[4]), "open": sd._num(f[5]),
                    "pct": sd._num(f[32]), "high": sd._num(f[33]), "low": sd._num(f[34]),
                    "amount": (sd._num(f[37]) or 0) * 1e4,   # 万元 -> 元
                    "turnover": sd._num(f[38]),
                    "vr": sd._num(f[46]) if len(f) > 46 else None,
                }
            except Exception:
                continue
    return out


# ----------------------------- 因子打分 -----------------------------
def _factor_scores(c, q, ts, news, sec):
    """计算六因子原始分（可正可负，量级约 -3 ~ +3）。返回 dict。"""
    pct = q.get("pct") if q.get("pct") is not None else (c.get("pct_change") or 0)
    vr = q.get("vr") or c.get("volume_ratio") or 0
    to = q.get("turnover") or 0
    amt = q.get("amount") or c.get("amount") or 0
    main = c.get("main_net") or 0
    main_ratio = (main / amt) if amt > 0 else 0
    vr = min(vr, 10.0) if vr else vr   # 盘前委比异常封顶

    # gap 竞价/开盘强度：温和高开最强，过高回落风险，低开扣分
    if 0.5 <= pct <= 5:
        gap = 2.0
    elif 0 < pct < 0.5:
        gap = 1.0
    elif pct >= 5:
        gap = 0.8
    elif pct < 0:
        gap = -0.5
    else:
        gap = 0.0

    # flow 资金面
    if main_ratio > 0.15:
        flow = 2.2
    elif main_ratio > 0.05:
        flow = 1.2
    elif main_ratio < -0.05:
        flow = -1.0
    else:
        flow = 0.0

    # volume 量能
    if vr >= 3:
        volume = 1.5
    elif vr >= 1.5:
        volume = 0.9
    elif vr >= 1.0:
        volume = 0.4
    elif vr and vr < 0.5:
        volume = -0.5
    else:
        volume = 0.0

    # tech 技术形态
    ts_score = ts if isinstance(ts, (int, float)) else 50
    tech = (ts_score - 50) * 0.05

    # sector 板块效应
    spct = (sec or {}).get("pct")
    if spct is not None:
        if spct > 1:
            sector = 1.0
        elif spct < -1:
            sector = -0.8
        else:
            sector = 0.0
    else:
        sector = 0.0

    # news 消息面
    news = (news or {}).get("score", 0)
    news = news * 0.4

    return {
        "gap": round(gap, 3), "flow": round(flow, 3), "volume": round(volume, 3),
        "tech": round(tech, 3), "sector": round(sector, 3), "news": round(news, 3),
    }


def _weighted(factors, weights):
    return round(sum(factors.get(f, 0) * weights.get(f, 1.0) for f in FACTORS), 3)


# ----------------------------- 候选池 -----------------------------
def _candidates():
    """复用 morning_pick 候选池（东财 spot + 腾讯兜底），已排除 ST/涨停/低流动性。"""
    cands, src = mp._candidates()
    return cands, src


def _activity_rank(r):
    """粗排：竞价/早盘活性。盘前骨架用历史概率+量比+资金方向。"""
    pct = r.get("pct_change") or 0
    vr = r.get("volume_ratio") or 0
    amt = r.get("amount") or 0
    if pct == 0 and vr == 0 and amt == 0:
        prob = r.get("prob") or 0
        mn = r.get("main_net") or 0
        return prob + min(vr, 10) * 2 + (3 if mn > 0 else 0)
    return abs(pct) + min(vr, 10) * 0.5


# ----------------------------- 选股主流程 -----------------------------
def generate(slot, date=None, force=False):
    """生成某时段选股。slot ∈ SLOTS。"""
    if slot not in SLOTS:
        return {"ok": False, "error": "未知时段: %s" % slot}
    date = date or _today()
    with _FileLock(LOCK):
        data = _load()
        day = data["days"].setdefault(date, {})
        if day.get(slot) and not force:
            return day[slot]

        t0 = time.time()
        cands, spot_src = _candidates()
        # 接口偶发抖动（东财限流 + 腾讯批量失败）不要直接写死失败记录：
        # 指数退避重试 2 次，并标记 retryable 供 catch_up / 页面补做再次触发。
        retries = 0
        while not cands and retries < 2:
            retries += 1
            time.sleep(3 * retries)
            cands, spot_src = _candidates()
        if not cands:
            rec = {"ok": False, "date": date, "slot": slot, "retryable": True,
                   "error": "候选池为空（行情接口不可用，已重试 %d 次）" % retries,
                   "generated_at": _now()}
            day[slot] = rec
            _save(data)
            return rec

        cands.sort(key=_activity_rank, reverse=True)
        shortlist = cands[:SHORTLIST]

        quotes = mp._batch_quotes([c["code"] for c in shortlist])
        inds = mp._industry_map([c["code"] for c in shortlist])
        sec = mp._sector_map()

        # 并发抓取 K线形态 + 消息面
        from concurrent.futures import ThreadPoolExecutor
        def _enrich(item):
            c = item
            code = c["code"]
            ts, tinfo = mp._tech_score(code)
            news = mp._news_score(c.get("name") or "", code)
            return code, ts, tinfo, news

        enriched = {}
        with ThreadPoolExecutor(max_workers=12) as ex:
            for code, ts, tinfo, news in ex.map(_enrich, shortlist):
                enriched[code] = (ts, tinfo, news)

        weights = data["weights"][slot]
        picks = []
        import stock_analysis as sa
        for c in shortlist:
            code = c["code"]
            q = quotes.get(code) or {}
            pct = q.get("pct") if q.get("pct") is not None else c.get("pct_change")
            if _is_limit_up(code, pct):     # 硬性排除当日已涨停
                continue
            if pct is not None and pct <= -9.5:  # 排除跌停
                continue
            ts, tinfo, news = enriched.get(code, (50, {}, {"score": 0, "items": []}))
            name = c.get("name") or ""
            industry = inds.get(code, "")
            secrow = None
            if industry:
                board = sa._map_industry_to_board(industry, list(sec.keys()))
                secrow = sec.get(board) if board else None
            fac = _factor_scores(c, q, ts, news, secrow)
            pred = _weighted(fac, weights)
            reasons = _reasons(fac, pct)
            picks.append({
                "code": code, "name": name,
                "open_pct": round(pct, 2) if pct is not None else None,
                "price": q.get("price"), "amount": q.get("amount") or c.get("amount"),
                "main_net": c.get("main_net"), "turnover": q.get("turnover") or c.get("turnover"),
                "volume_ratio": q.get("vr") or c.get("volume_ratio"),
                "industry": industry, "tech": tinfo, "news": news,
                "factors": fac, "pred_pct": pred, "reasons": reasons[:5],
            })

        picks.sort(key=lambda x: x["pred_pct"], reverse=True)
        top = picks[:N_PICKS]
        for i, p in enumerate(top, 1):
            p["rank"] = i

        rules = get_rules(data)
        rec = {
            "ok": True, "date": date, "slot": slot, "slot_name": SLOTS[slot]["name"],
            "generated_at": _now(), "elapsed_sec": round(time.time() - t0, 1),
            "candidates": len(cands), "analyzed": len(picks), "picks": top,
            "weights": dict(weights),
            "excluded": "已硬性排除当日涨停（主板≥9.8%/创业科创北交≥19.8%）、跌停与 ST/退市股",
            "verify_rule": SLOTS[slot]["verify"],
            "disclaimer": "量化预测，非收益承诺。竞价/早盘档%s算成功；尾盘档%s算成功。不构成投资建议。"
                          % (rule_text("close", rules), rule_text("next_open", rules)),
            "rule_version": rules["version"],
            "verified": False,
        }
        day[slot] = rec
        _save(data)
        return rec


def _reasons(fac, pct):
    """把因子分转成可读理由。"""
    out = []
    if fac["gap"] >= 2:
        out.append("竞价/开盘高开适中%.1f%%" % (pct or 0))
    elif fac["gap"] >= 1:
        out.append("开盘微高开%.1f%%" % (pct or 0))
    elif fac["gap"] < 0:
        out.append("开盘低开%.1f%%" % (pct or 0))
    if fac["flow"] >= 2:
        out.append("主力大幅净流入")
    elif fac["flow"] >= 1:
        out.append("主力净流入")
    elif fac["flow"] < 0:
        out.append("主力净流出")
    if fac["volume"] >= 1.5:
        out.append("量能活跃")
    elif fac["volume"] >= 0.9:
        out.append("量比放大")
    if fac["tech"] >= 0.75:
        out.append("K线形态强")
    if fac["sector"] >= 1:
        out.append("板块强势")
    elif fac["sector"] < 0:
        out.append("板块偏弱")
    if fac["news"] >= 0.4:
        out.append("消息面偏正面")
    elif fac["news"] < 0:
        out.append("消息面偏负面")
    return out


# ----------------------------- 验证 -----------------------------
def verify_close(date=None):
    """收盘后验证竞价档 + 早盘档：阈值来自可配置规则。"""
    date = date or _today()
    with _FileLock(LOCK):
        data = _load()
        rules = get_rules(data)
        day = data["days"].get(date, {})
        quotes = None
        out = {}
        for slot in ("auction", "morning"):
            rec = day.get(slot)
            if not rec or not rec.get("ok") or rec.get("verified"):
                out[slot] = {"ok": False, "reason": "无未验证记录"}
                continue
            if quotes is None:
                codes = []
                for s in ("auction", "morning"):
                    r = day.get(s) or {}
                    codes += [p["code"] for p in r.get("picks", [])]
                quotes = _batch_quotes(codes)
            succ = 0
            for p in rec["picks"]:
                q = quotes.get(p["code"]) or {}
                prev = q.get("prev")
                high = q.get("high")
                price = q.get("price")
                if prev and high:
                    p["high_pct"] = round((high / prev - 1) * 100, 2)
                if prev and price:
                    p["close_pct"] = round((price / prev - 1) * 100, 2)
                    p["actual_pct"] = p["close_pct"]
                p["success"], p["judge_basis"] = _judge(p, "close", rules)
                p["rule_snapshot"] = _rule_snapshot("close", rules)
                if p["success"]:
                    succ += 1
            rec["verified"] = True
            rec["verified_at"] = _now()
            rec["success_count"] = succ
            rec["success_rate"] = round(succ / len(rec["picks"]) * 100, 1) if rec["picks"] else 0
            rec["rule_version"] = rules["version"]
            out[slot] = {"ok": True, "success_count": succ, "success_rate": rec["success_rate"]}

        # 验证后按历史胜率回放寻优并更新两档权重
        tuned = {}
        for slot in ("auction", "morning"):
            tuned[slot] = _auto_tune_locked(data, slot, "verify_close")
        _save(data)
        out["tuned"] = tuned
        return {"ok": True, "date": date, "slots": out}


def _latest_unverified_tail(data, today=None):
    """找最近一个未验证的尾盘档（跨周末：周一能找到上周五）。"""
    today = today or _today()
    for d in sorted(data["days"].keys(), reverse=True):
        if d > today:
            continue
        r = data["days"][d].get("tail") or {}
        if r.get("ok") and not r.get("verified"):
            return d
    return None


def verify_tail(date=None):
    """开盘后验证尾盘档：阈值来自可配置规则。
    date 为选股日；不传则自动找最近未验证的尾盘档（跨周末安全）。开盘价取实时行情 f[5]。"""
    if date is None:
        date = _latest_unverified_tail(_load())
    if not date:
        return {"ok": False, "error": "无未验证的尾盘档记录"}
    with _FileLock(LOCK):
        data = _load()
        rules = get_rules(data)
        day = data["days"].get(date, {})
        rec = day.get("tail")
        if not rec or not rec.get("ok") or rec.get("verified"):
            return {"ok": False, "error": "无未验证的尾盘档记录", "date": date}
        quotes = _batch_quotes([p["code"] for p in rec["picks"]])
        succ = 0
        for p in rec["picks"]:
            q = quotes.get(p["code"]) or {}
            op = q.get("open")
            base = p.get("price")   # 选股时点（14:40）价格
            if op and base:
                p["next_open_pct"] = round((op / base - 1) * 100, 2)
                p["actual_pct"] = p["next_open_pct"]
            p["success"], p["judge_basis"] = _judge(p, "next_open", rules)
            p["rule_snapshot"] = _rule_snapshot("next_open", rules)
            if p["success"]:
                succ += 1
        rec["verified"] = True
        rec["verified_at"] = _now()
        rec["success_count"] = succ
        rec["success_rate"] = round(succ / len(rec["picks"]) * 100, 1) if rec["picks"] else 0
        rec["rule_version"] = rules["version"]
        tuned = _auto_tune_locked(data, "tail", "verify_tail")
        _save(data)
        return {"ok": True, "date": date, "success_count": succ,
                "success_rate": rec["success_rate"], "tuned": tuned}


# ----------------------------- 自进化 -----------------------------
def _evolve_locked(data, slot):
    """根据成功组/失败组的因子分差异调整该时段权重（调用时已持锁）。"""
    samples = []   # (factors, success_bool)
    for d in sorted(data["days"].keys()):
        rec = data["days"][d].get(slot) or {}
        if rec.get("verified"):
            for p in rec.get("picks", []):
                if isinstance(p.get("factors"), dict) and isinstance(p.get("success"), bool):
                    samples.append((p["factors"], p["success"]))
    samples = samples[-LOOKBACK:]
    succ = [f for f, s in samples if s]
    fail = [f for f, s in samples if not s]
    result = {"slot": slot, "adjusted": False, "samples": len(samples),
              "success_rate": round(len(succ) / len(samples) * 100, 1) if samples else 0}
    if len(samples) < MIN_SAMPLES:
        result["reason"] = "样本不足（需≥%d，现有%d）" % (MIN_SAMPLES, len(samples))
        return result
    if not succ or not fail:
        result["reason"] = "样本全为%s，无区分度暂不进化" % ("成功" if succ else "失败")
        return result

    w = data["weights"][slot]
    old = dict(w)
    diffs = {}
    for fac in FACTORS:
        ms = sum(f.get(fac, 0) for f in succ) / len(succ)
        mf = sum(f.get(fac, 0) for f in fail) / len(fail)
        diff = ms - mf
        diffs[fac] = round(diff, 3)
        # 权重 += 学习率*区分度 - 正则*(偏离1.0)
        new = w.get(fac, 1.0) + LR * diff - REG * (w.get(fac, 1.0) - 1.0)
        w[fac] = round(max(W_MIN, min(W_MAX, new)), 3)
    data.setdefault("evolution", []).append({
        "date": _today(), "time": _now(), "slot": slot,
        "samples": len(samples), "success_rate": result["success_rate"],
        "old": old, "new": dict(w), "diffs": diffs,
    })
    data["evolution"] = data["evolution"][-120:]
    result.update({"adjusted": True, "old": old, "new": dict(w), "diffs": diffs})
    return result


# ----------------------------- 胜率寻优（回放搜索） -----------------------------
OPT_TOPK = 10          # 回放时按权重取排名前 K 只评估胜率（主目标）
OPT_TOPK2 = 20         # 次级评估窗口，降低小样本方差
OPT_TRIALS = 1200      # 随机搜索次数
OPT_REG = 1.0          # 偏离默认权重 1.0 的二次惩罚，抑制小样本过拟合
_OPT_SEED = {"auction": 11, "morning": 22, "tail": 33}


def _collect_samples(data, slot):
    """收集某档所有已验证样本 (date, factors, success)。"""
    out = []
    for d in sorted(data["days"].keys()):
        rec = data["days"][d].get(slot) or {}
        if not rec.get("verified"):
            continue
        for p in rec.get("picks", []):
            if isinstance(p.get("factors"), dict) and isinstance(p.get("success"), bool):
                out.append((d, p["factors"], p["success"]))
    return out


def _replay_rate(samples, w, topk=OPT_TOPK):
    """按权重 w 给每天样本打分取 TopK，返回各天胜率的平均值（0~100）。"""
    by_day = {}
    for d, fac, succ in samples:
        score = sum(fac.get(f, 0) * w.get(f, 1.0) for f in FACTORS)
        by_day.setdefault(d, []).append((score, succ))
    rates = []
    for items in by_day.values():
        items.sort(key=lambda x: x[0], reverse=True)
        top = items[:topk]
        if top:
            rates.append(sum(1 for _, s in top if s) / len(top) * 100.0)
    return sum(rates) / len(rates) if rates else 0.0


def _opt_objective(samples, w):
    r10 = _replay_rate(samples, w, OPT_TOPK)
    r20 = _replay_rate(samples, w, OPT_TOPK2)
    reg = OPT_REG * sum((w.get(f, 1.0) - 1.0) ** 2 for f in FACTORS)
    return 0.65 * r10 + 0.35 * r20 - reg


def optimize_weights(slot, data=None, trials=OPT_TRIALS):
    """在已验证历史样本上回放搜索，找到使 TopK 胜率最高的六因子权重。"""
    if slot not in SLOTS:
        return {"ok": False, "error": "未知时段: %s" % slot}
    d = data if data is not None else _load()
    samples = _collect_samples(d, slot)
    if len(samples) < 12:
        return {"ok": False, "error": "样本不足（需≥12，现有%d）" % len(samples), "samples": len(samples)}

    w0 = dict(d["weights"].get(slot) or DEFAULT_W)
    base = {f: 1.0 for f in FACTORS}
    best = max([w0, base], key=lambda w: _opt_objective(samples, w))
    best_obj = _opt_objective(samples, best)

    rng = random.Random(20261224 + _OPT_SEED.get(slot, 0))
    for _ in range(trials):
        cand = {f: round(rng.uniform(W_MIN, W_MAX), 3) for f in FACTORS}
        obj = _opt_objective(samples, cand)
        if obj > best_obj:
            best, best_obj = cand, obj

    # 坐标细化：逐步缩小步长做局部爬山
    for step in (0.15, 0.06, 0.02):
        improved = True
        while improved:
            improved = False
            for f in FACTORS:
                for delta in (-step, step):
                    cand = dict(best)
                    cand[f] = round(max(W_MIN, min(W_MAX, best[f] + delta)), 3)
                    obj = _opt_objective(samples, cand)
                    if obj > best_obj + 1e-9:
                        best, best_obj = cand, obj
                        improved = True

    old_rate = _replay_rate(samples, w0, OPT_TOPK)
    new_rate = _replay_rate(samples, best, OPT_TOPK)
    return {
        "ok": True, "slot": slot, "slot_name": SLOTS[slot]["name"],
        "samples": len(samples), "days": len(set(x[0] for x in samples)),
        "old_weights": w0, "new_weights": best,
        "old_rate": round(old_rate, 1), "new_rate": round(new_rate, 1),
        "gain": round(new_rate - old_rate, 1), "objective": round(best_obj, 3),
        "topk": OPT_TOPK, "trials": trials,
    }


def _auto_tune_locked(data, slot, trigger):
    """验证后自动寻优并写入权重与调参记录（调用时已持锁）。"""
    res = optimize_weights(slot, data)
    if not res.get("ok"):
        return {"ok": False, "slot": slot, "reason": res.get("error")}
    old, new = res["old_weights"], res["new_weights"]
    changed = any(abs(old[f] - new[f]) >= 0.001 for f in FACTORS)
    if changed:
        data["weights"][slot] = dict(new)
    rec = {
        "date": _today(), "time": _now(), "slot": slot, "slot_name": SLOTS[slot]["name"],
        "trigger": trigger, "samples": res["samples"], "days": res["days"],
        "old_weights": old, "new_weights": new,
        "old_rate": res["old_rate"], "new_rate": res["new_rate"], "gain": res["gain"],
        "changed": changed,
    }
    hist = data.setdefault("tuning", [])
    hist.append(rec)
    data["tuning"] = hist[-200:]
    # 兼容旧页面的进化历史表
    diffs = {f: round(new[f] - old[f], 3) for f in FACTORS}
    evo = data.setdefault("evolution", [])
    evo.append({"date": _today(), "time": _now(), "slot": slot,
                "samples": res["samples"], "success_rate": res["new_rate"],
                "old": old, "new": new, "diffs": diffs, "by": "optimize"})
    data["evolution"] = evo[-120:]
    return rec


def optimize_all(trigger="manual"):
    """对外：对三档分别回放寻优并更新权重（手动触发）。"""
    with _FileLock(LOCK):
        data = _load()
        out = {}
        for slot in SLOTS:
            out[slot] = _auto_tune_locked(data, slot, trigger)
        _save(data)
    return {"ok": True, "trigger": trigger, "results": out,
            "config": {"topk": OPT_TOPK, "topk2": OPT_TOPK2,
                       "trials": OPT_TRIALS, "reg": OPT_REG,
                       "w_min": W_MIN, "w_max": W_MAX}}


# ----------------------------- 报告数据 -----------------------------
def state():
    """报告页数据：最近 N 天三档记录 + 权重 + 进化历史 + 成功率趋势。"""
    data = _load()
    days = data["days"]
    rules = get_rules(data)
    recent = []
    # 返回最近 120 天，供页面按时间段筛选（单日 / 近3日 / 近7日 / 近30日 / 全部）
    for d in sorted(days.keys(), reverse=True)[:120]:
        day = days[d]
        row = {"date": d}
        for slot in SLOTS:
            r = day.get(slot)
            if r:
                row[slot] = {
                    "ok": r.get("ok"), "generated_at": r.get("generated_at"),
                    "verified": r.get("verified"), "success_rate": r.get("success_rate"),
                    "success_count": r.get("success_count"),
                    "candidates": r.get("candidates"), "analyzed": r.get("analyzed"),
                    "picks": r.get("picks", [])[:N_PICKS],
                    "weights": r.get("weights"),
                    "rule_version": r.get("rule_version"),
                    "verified_at": r.get("verified_at"),
                }
        recent.append(row)

    # 成功率趋势（按档）
    trend = {slot: [] for slot in SLOTS}
    for d in sorted(days.keys()):
        day = days[d]
        for slot in SLOTS:
            r = day.get(slot) or {}
            if r.get("verified"):
                trend[slot].append({"date": d, "rate": r.get("success_rate", 0)})

    # 可重试的失败任务（接口抖动导致候选池为空），供页面提示手动/自动补做
    retryable = []
    for d in sorted(days.keys(), reverse=True)[:5]:
        for slot in SLOTS:
            r = days[d].get(slot) or {}
            if r.get("ok") is False and r.get("retryable"):
                retryable.append({"date": d, "slot": slot, "error": r.get("error")})

    return {
        "days": recent,
        "weights": data["weights"],
        "evolution": data["evolution"][-40:],
        "tuning": (data.get("tuning") or [])[-60:],
        "trend": trend,
        "retryable": retryable,
        "asof": data.get("asof"),
        "config": {
            "n_picks": N_PICKS,
            "slots": SLOTS,
            "rules": {
                "close": rule_text("close", rules),
                "next_open": rule_text("next_open", rules),
            },
            "rules_thresholds": {k: rules[k] for k in RULE_KEYS},
            "rule_version": rules["version"],
            "rule_updated_at": rules.get("updated_at"),
            "rule_history": (data.get("rule_history") or [])[-10:],
            "reverified_at": data.get("reverified_at"),
            "days_available": len(days),
        },
    }


def tuning_state():
    """调参复盘页数据：每日调参记录、各档每日胜率、走势、当前权重回放胜率。"""
    data = _load()
    days = data["days"]
    tuning = data.get("tuning") or []
    rates = {}
    summary = {}
    for slot in SLOTS:
        series = []
        for d in sorted(days.keys()):
            r = days[d].get(slot) or {}
            if r.get("verified"):
                series.append({"date": d, "rate": r.get("success_rate", 0),
                               "success": r.get("success_count", 0),
                               "total": len(r.get("picks", []))})
        rates[slot] = series
        samples = _collect_samples(data, slot)
        w = data["weights"].get(slot) or DEFAULT_W
        replay = round(_replay_rate(samples, w, OPT_TOPK), 1) if samples else None
        base = round(_replay_rate(samples, {f: 1.0 for f in FACTORS}, OPT_TOPK), 1) if samples else None
        stune = [t for t in tuning if t.get("slot") == slot]
        summary[slot] = {
            "name": SLOTS[slot]["name"], "time": SLOTS[slot]["time"],
            "verify": SLOTS[slot]["verify"],
            "samples": len(samples), "days": len(set(x[0] for x in samples)),
            "current_weights": w, "replay_rate": replay, "base_rate": base,
            "tune_count": len(stune),
            "avg_rate": round(sum(x["rate"] for x in series) / len(series), 1) if series else None,
            "latest_rate": series[-1]["rate"] if series else None,
            "best_rate": max((x["rate"] for x in series), default=None),
        }
    return {
        "slots": SLOTS,
        "factors": FACTORS,
        "weights": data["weights"],
        "default_weights": {f: 1.0 for f in FACTORS},
        "tuning": tuning[-80:][::-1],   # 最新在前
        "rates": rates,
        "summary": summary,
        "opt_config": {"topk": OPT_TOPK, "topk2": OPT_TOPK2,
                       "trials": OPT_TRIALS, "reg": OPT_REG,
                       "w_min": W_MIN, "w_max": W_MAX},
        "rules": {"close": rule_text("close"), "next_open": rule_text("next_open")},
        "asof": data.get("asof"),
    }


def catch_up():
    """页面/命令加载时按当前时间补做应触发但未做的动作（容错定时任务漏跑）。"""
    now = datetime.datetime.now()
    hm = now.strftime("%H:%M")
    if now.weekday() >= 5:
        return
    d = _today()
    actions = []
    # 选股窗口
    if "09:27" <= hm <= "09:50":
        actions.append(("generate", "auction"))
    if "10:00" <= hm <= "10:30":
        actions.append(("generate", "morning"))
    if "14:40" <= hm <= "15:05":
        actions.append(("generate", "tail"))
    # 收盘验证
    if hm >= "15:10":
        actions.append(("verify", "close"))
    # 尾盘开盘验证（次日 9:35 之后验证上一交易日）
    if "09:35" <= hm <= "09:59":
        actions.append(("verify", "tail"))

    results = []
    for act, arg in actions:
        try:
            if act == "generate":
                data = _load()
                if not (data["days"].get(d, {}).get(arg) or {}).get("ok"):
                    results.append((act, arg, generate(arg, d, force=True)))
            elif act == "verify" and arg == "close":
                data = _load()
                need = any((data["days"].get(d, {}).get(s) or {}).get("ok") and
                           not (data["days"][d][s]).get("verified") for s in ("auction", "morning"))
                if need:
                    results.append((act, arg, verify_close(d)))
            elif act == "verify" and arg == "tail":
                data = _load()
                yd = _latest_unverified_tail(data, d)
                if yd:
                    results.append((act, arg, verify_tail(yd)))
        except Exception as e:
            results.append((act, arg, {"ok": False, "error": str(e)}))
    return results


# ----------------------------- 调度线程 -----------------------------
def start_scheduler():
    """内置守护线程：交易日定点触发（作为 automation 之外的兜底）。"""
    def loop():
        last = {}
        while True:
            try:
                now = datetime.datetime.now()
                hm = now.strftime("%H:%M")
                d = _today()
                if now.weekday() < 5:
                    jobs = [
                        ("gen_auction", "09:27", "09:35", lambda: generate("auction", d, True)),
                        ("gen_morning", "10:00", "10:10", lambda: generate("morning", d, True)),
                        ("gen_tail", "14:40", "14:50", lambda: generate("tail", d, True)),
                        ("ver_close", "15:10", "15:30", lambda: verify_close(d)),
                        ("ver_tail", "09:35", "09:50", lambda: verify_tail()),
                    ]
                    for key, lo, hi, fn in jobs:
                        if lo <= hm <= hi and last.get(key) != d:
                            ok = False
                            try:
                                r = fn()
                                ok = bool(r.get("ok")) if isinstance(r, dict) else True
                            except Exception:
                                ok = False
                            # 失败不锁定当天，下个 20 秒周期继续重试（窗口内）
                            last[key] = d if ok else None
            except Exception:
                pass
            time.sleep(20)
    t = threading.Thread(target=loop, daemon=True, name="auto-pick-scheduler")
    t.start()
    return t


# ----------------------------- CLI -----------------------------
if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    if cmd == "generate":
        slot = sys.argv[2] if len(sys.argv) > 2 else "auction"
        force = "--no-force" not in sys.argv
        r = generate(slot, force=force)
        print(json.dumps({"slot": slot, "ok": r.get("ok"), "generated_at": r.get("generated_at"),
                          "picks": r.get("picks", [])[:N_PICKS], "error": r.get("error")}, ensure_ascii=False))
    elif cmd == "verify":
        which = sys.argv[2] if len(sys.argv) > 2 else "close"
        if which == "close":
            r = verify_close()
        elif which == "tail":
            r = verify_tail()
        else:
            r = {"ok": False, "error": "未知验证类型"}
        print(json.dumps(r, ensure_ascii=False))
    elif cmd == "optimize":
        print(json.dumps(optimize_all(trigger="manual"), ensure_ascii=False))
    elif cmd == "tuning-state":
        print(json.dumps(tuning_state(), ensure_ascii=False))
    elif cmd == "catchup":
        print(json.dumps(catch_up(), ensure_ascii=False, default=str))
    elif cmd == "rules":
        if len(sys.argv) > 2 and sys.argv[2] == "set":
            kv = {}
            for a in sys.argv[3:]:
                if "=" in a:
                    k, v = a.split("=", 1)
                    kv[k] = v
            print(json.dumps(set_rules(kv), ensure_ascii=False))
        else:
            print(json.dumps(get_rules(), ensure_ascii=False))
    elif cmd == "reverify":
        print(json.dumps(reverify_all(), ensure_ascii=False))
    elif cmd == "state":
        print(json.dumps(state(), ensure_ascii=False))
    else:
        print("用法: auto_pick.py {generate <auction|morning|tail> | verify <close|tail> | catchup | rules [set k=v ...] | reverify | state}")
