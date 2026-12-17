#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略挖掘 campaign —— 不断地找策略、回测、筛选。

思路（对齐历史 manifest 的"粗搜/精搜 + 稳健盈利闸门"）：
  对每只股票 × 每种策略类型 × 每组参数跑一次回测：
    - 用前 train_ratio 的样本内数据挑该股票的"样本内最佳参数"
    - 再用这组参数看样本外(后段)表现
    - 稳健闸门: 样本外成交>=min_trades 且 样本外正收益 且 跑赢买入持有 且 回撤>=dd_floor
  通过的候选按综合得分(样本外夏普为主)排序, 输出 Top N, 并增量落盘累积。

结果文件（artifacts 下，可被多次运行持续累积）：
  mined_candidates.json  全部通过闸门的候选（去重累积）
  mined_top.json         当前 Top N

用法:
  python3 quant/mine.py                       # 默认跑一轮完整 campaign
  python3 quant/mine.py --top 3               # 输出前3
  python3 quant/mine.py --limit-symbols 30    # 只跑前30只(快速自测)
  python3 quant/mine.py --expanded            # 扩展网格(引入全新参数组合, 产出新候选)
  python3 quant/mine.py --max-grid            # 每类型只取前12组参数(快速自测, 网格更小)
"""
import os
import sys
import json
import glob
import time
import argparse
from datetime import datetime

import numpy as np
import pandas as pd

# 让 `python3 quant/mine.py` 与 `python3 -m quant.mine` 都能 import
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for p in (_ROOT, _HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    from quant import engine as eng
    from quant import strategies as st
except ImportError:
    import engine as eng
    import strategies as st

DATA_DIR = os.path.join(_ROOT, 'data')
ART_DIR = os.path.join(_HERE, 'artifacts')
CAND_FILE = os.path.join(ART_DIR, 'mined_candidates.json')
TOP_FILE = os.path.join(ART_DIR, 'mined_top.json')

# ---- 参数网格 ----
GRID = {
    'ma_cross': [
        {'fast': f, 'slow': s}
        for f in (3, 5, 8, 10, 12, 15, 20)
        for s in (20, 30, 40, 60, 90)
        if f < s
    ],
    'macd': [
        {'fast': f, 'slow': s, 'signal': g}
        for f, s in ((8, 21), (12, 26), (10, 30))
        for g in (5, 9, 12)
    ],
    'rsi': [
        {'period': p, 'oversold': lo, 'overbought': hi}
        for p in (7, 14, 21)
        for lo, hi in ((20, 70), (30, 70), (30, 80), (40, 80))
    ],
    'bollinger': [
        {'period': p, 'std': k}
        for p in (10, 20, 30)
        for k in (1.5, 2.0, 2.5)
    ],
}

# ---- 扩展网格（第二轮"继续找"用：与 GRID 不重复的新参数组合）----
EXTRA_GRID = {
    'ma_cross': [
        {'fast': f, 'slow': s}
        for f in (2, 4, 25, 30)
        for s in (45, 120, 150, 200)
        if f < s
    ],
    'macd': [
        {'fast': f, 'slow': s, 'signal': g}
        for f, s in ((5, 13), (6, 26), (20, 40), (16, 32))
        for g in (3, 20)
    ],
    'rsi': [
        {'period': p, 'oversold': lo, 'overbought': hi}
        for p in (5, 10, 28)
        for lo, hi in ((25, 75), (35, 80), (20, 80))
    ],
    'bollinger': [
        {'period': p, 'std': k}
        for p in (5, 15, 25, 60)
        for k in (1.0, 3.0)
    ],
}

INIT_CAPITAL = 100000.0
COMMISSION = 0.0003
SLIPPAGE = 0.001
POS_RATIO = 0.95
TRAIN_RATIO = 0.70
MIN_TRAIN_TRADES = 3       # 样本内至少成交次数才有意义
MIN_OOS_TRADES = 4         # 样本外闸门: 成交次数
DD_FLOOR = -55.0           # 样本外最大回撤下限(%)
MAX_GRID_SYMBOLS = 12      # --max-grid 时每策略类型的雷区


def _run_segment(df, stype, params):
    """engine 底层回测: 返回 (metrics, n_trades)，不绘图。"""
    sig = st.compute_signals(df, stype, params)
    if sig is None:
        return None
    trades, equity = eng._simulate(df, sig, INIT_CAPITAL, COMMISSION, SLIPPAGE, POS_RATIO)
    m = eng._metrics(equity, INIT_CAPITAL, len(df))
    m.update(eng._trade_metrics(trades))
    bh = (df['close'].iloc[-1] / df['open'].iloc[0] - 1) * 100 if len(df) > 1 else 0
    m['buy_hold_pct'] = round(float(bh), 2)
    return m


def _score(m):
    """综合得分: 样本外夏普为主, 正收益/跑赢基准/低回撤加权。"""
    sharpe = max(min(m['sharpe'], 5.0), -2.0)
    excess = m['total_return_pct'] - m['buy_hold_pct']
    s = sharpe * 2.0
    s += min(m['annual_return_pct'], 300) / 50.0
    s += min(excess, 200) / 40.0
    s += m['win_rate_pct'] / 25.0
    s += (m['max_drawdown_pct'] + 100) / 30.0
    # 交易太少/太多都轻微惩罚
    if m['n_trades'] < 6:
        s -= (6 - m['n_trades']) * 0.3
    return round(s, 3)


def _cand_key(c):
    # 不同样本分割点(train_ratio)下的结果视为不同候选, 互不覆盖
    tr = c.get('train_ratio', TRAIN_RATIO)
    return f"{c['symbol']}|{c['type']}|{tr}|" + json.dumps(c['params'], sort_keys=True)


def load_existing(path):
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return []


def mine(data_files, max_grid=False, train_ratio=TRAIN_RATIO, verbose=True, expanded=False):
    grid = ({k: GRID[k] + EXTRA_GRID.get(k, []) for k in GRID} if expanded else GRID)
    candidates = []
    n_backtests = 0
    t0 = time.time()

    for fi, fpath in enumerate(data_files, 1):
        sym = os.path.basename(fpath).split('_')[0]
        try:
            df = pd.read_csv(fpath)
        except Exception:
            continue
        need = {'open', 'close', 'timestamps'}
        if not need.issubset(df.columns) or len(df) < 200:
            continue
        df = df.reset_index(drop=True)
        ntrain = int(len(df) * train_ratio)
        if ntrain < 100 or len(df) - ntrain < 60:
            continue
        train, oos = df.iloc[:ntrain].copy(), df.iloc[ntrain:].copy()

        best = None  # 本股票本轮样本内最优
        for stype, params_list in grid.items():
            plist = params_list[:MAX_GRID_SYMBOLS] if max_grid else params_list
            for params in plist:
                mt = _run_segment(train, stype, params)
                n_backtests += 1
                if mt is None or mt['n_trades'] < MIN_TRAIN_TRADES or mt['total_return_pct'] <= 0:
                    continue
                # 样本内筛选指标: 夏普为主 + 正收益
                itrain = mt['sharpe'] * 2 + min(mt['annual_return_pct'], 300) / 50
                if best is None or itrain > best[0]:
                    # 连同被选中参数对应的样本内指标一起存, 避免循环变量泄漏
                    best = (itrain, stype, params, mt)

        if best is None:
            if verbose and fi % 25 == 0:
                print(f'  [{fi}/{len(data_files)}] {sym}: 样本内无合格参数', flush=True)
            continue

        _, stype, params, mt_best = best
        moos = _run_segment(oos, stype, params)
        n_backtests += 1
        if moos is None:
            continue
        # ---- 稳健闸门（样本外）----
        if moos['n_trades'] < MIN_OOS_TRADES:
            continue
        if moos['total_return_pct'] <= 0:
            continue
        if moos['total_return_pct'] <= moos['buy_hold_pct']:
            continue
        if moos['max_drawdown_pct'] < DD_FLOOR:
            continue

        cand = {
            'symbol': sym,
            'type': stype,
            'params': params,
            'train_ratio': train_ratio,
            'train_range': [str(train['timestamps'].iloc[0]), str(train['timestamps'].iloc[-1])],
            'oos_range': [str(oos['timestamps'].iloc[0]), str(oos['timestamps'].iloc[-1])],
            'oos_metrics': moos,
            'train_metrics': mt_best,
            'score': _score(moos),
            'found_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        candidates.append(cand)
        if verbose:
            print(f'  ✓ [{fi}/{len(data_files)}] {sym} {stype} {params} '
                  f'样本外收益 {moos["total_return_pct"]}% 夏普 {moos["sharpe"]} score {cand["score"]}', flush=True)

    return candidates, n_backtests, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=3)
    ap.add_argument('--limit-symbols', type=int, default=0)
    ap.add_argument('--max-grid', action='store_true')
    ap.add_argument('--expanded', action='store_true', help='扩展网格: 引入与默认网格不重复的新参数组合')
    ap.add_argument('--train-ratio', type=float, default=TRAIN_RATIO)
    ap.add_argument('--no-accumulate', action='store_true', help='不累积历史候选，只输出本轮')
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(DATA_DIR, '*_日线_前复权.csv')))
    if args.limit_symbols:
        files = files[:args.limit_symbols]
    os.makedirs(ART_DIR, exist_ok=True)

    print(f'=== 策略挖掘 campaign ===', flush=True)
    grid_name = "扩展" if args.expanded else ("小" if args.max_grid else "标准")
    print(f'股票数={len(files)}  训练占比={args.train_ratio}  网格={grid_name}', flush=True)
    t0 = time.time()
    new_cands, n_bt, elapsed = mine(files, max_grid=args.max_grid,
                                     train_ratio=args.train_ratio, expanded=args.expanded)
    print(f'\n本轮回测 {n_bt} 次，耗时 {elapsed:.1f}s，通过闸门 {len(new_cands)} 个', flush=True)

    # 增量累积
    existing = [] if args.no_accumulate else load_existing(CAND_FILE)
    all_c = {_cand_key(c): c for c in existing}
    for c in new_cands:
        all_c[_cand_key(c)] = c
    ordered = sorted(all_c.values(), key=lambda c: c['score'], reverse=True)

    top = ordered[:args.top]
    if args.no_accumulate:
        print('  (no-accumulate: 跳过写候选/Top文件, 正式产物不受影响)', flush=True)
    else:
        with open(CAND_FILE, 'w', encoding='utf-8') as f:
            json.dump(ordered, f, ensure_ascii=False, indent=1)
        with open(TOP_FILE, 'w', encoding='utf-8') as f:
            json.dump({
                'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'total_candidates': len(ordered),
                'top': top,
            }, f, ensure_ascii=False, indent=1)

    print(f'\n=== Top {args.top} 策略 ===', flush=True)
    for i, c in enumerate(top, 1):
        m = c['oos_metrics']
        print(f'{i}. {c["symbol"]} {c["type"]} {c["params"]}', flush=True)
        print(f'   样本外: 收益 {m["total_return_pct"]}% 年化 {m["annual_return_pct"]}% '
              f'夏普 {m["sharpe"]} 回撤 {m["max_drawdown_pct"]}% 胜率 {m["win_rate_pct"]}% '
              f'交易 {m["n_trades"]} 基准 {m["buy_hold_pct"]}% score {c["score"]}', flush=True)
    print(f'\n候选库累计 {len(ordered)} 个 → {CAND_FILE}', flush=True)
    print(f'Top 榜 → {TOP_FILE}', flush=True)


if __name__ == '__main__':
    main()
