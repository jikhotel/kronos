#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略挖掘榜单数据聚合。

读取 quant/mine.py 产出的候选池，按 (symbol,type,params) 分组，
统计每个策略在哪些 train_ratio 分割点下通过稳健闸门，据此分层：
  AAA 三重稳健  = 3 个分割点全过
  AA  双重稳健  = 2 个分割点过
  A   单轮候选  = 1 个分割点过

排序主键为「各分割点样本外夏普均值」，辅以最少交易笔数、平均样本外收益。
本模块只读产物文件，不触发回测。
"""
import os
import json

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAND_FILE = os.path.join(_PROJECT_ROOT, 'quant', 'artifacts', 'mined_candidates.json')
TOP_FILE = os.path.join(_PROJECT_ROOT, 'quant', 'artifacts', 'mined_top.json')

SPLITS = (0.6, 0.7, 0.75)
GRADE = {'3': 'AAA', '2': 'AA', '1': 'A'}


def _load(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _params_key(params):
    return json.dumps(params, sort_keys=True, ensure_ascii=False)


def aggregate():
    """返回聚合后的榜单数据与统计。"""
    cands = _load(CAND_FILE) or []
    top = _load(TOP_FILE) or {}

    # 按策略唯一键分组
    groups = {}
    for c in cands:
        key = (c.get('symbol'), c.get('type'), _params_key(c.get('params', {})))
        g = groups.setdefault(key, {'splits': {}})
        tr = c.get('train_ratio', 0.7)
        g['splits'][tr] = c
        g['symbol'] = c.get('symbol')
        g['type'] = c.get('type')
        g['params'] = c.get('params', {})

    rows = []
    for key, g in groups.items():
        splits = g['splits']
        n = len([t for t in SPLITS if t in splits])
        if n == 0:
            continue
        oos_sharpe, oos_ret, oos_dd, trades = [], [], [], []
        per_split = []
        for t in SPLITS:
            c = splits.get(t)
            if not c:
                per_split.append({'tr': t, 'present': False})
                continue
            m = c.get('oos_metrics', {})
            sh = m.get('sharpe')
            ret = m.get('total_return_pct')
            dd = m.get('max_drawdown_pct')
            nt = m.get('n_trades', 0)
            if sh is not None:
                oos_sharpe.append(float(sh))
            if ret is not None:
                oos_ret.append(float(ret))
            if dd is not None:
                oos_dd.append(float(dd))
            trades.append(int(nt))
            per_split.append({
                'tr': t, 'present': True,
                'score': c.get('score'),
                'total_return_pct': ret,
                'annual_return_pct': m.get('annual_return_pct'),
                'sharpe': sh,
                'max_drawdown_pct': dd,
                'win_rate_pct': m.get('win_rate_pct'),
                'n_trades': nt,
                'buy_hold_pct': m.get('buy_hold_pct'),
                'train_range': c.get('train_range'),
                'oos_range': c.get('oos_range'),
                'train_metrics': c.get('train_metrics'),
            })
        avg_sharpe = sum(oos_sharpe) / len(oos_sharpe) if oos_sharpe else 0.0
        avg_ret = sum(oos_ret) / len(oos_ret) if oos_ret else 0.0
        worst_dd = min(oos_dd) if oos_dd else 0.0
        min_trades = min(trades) if trades else 0
        rows.append({
            'symbol': g['symbol'],
            'type': g['type'],
            'params': g['params'],
            'grade': GRADE.get(str(n), 'A'),
            'n_splits': n,
            'splits': per_split,
            'avg_sharpe': round(avg_sharpe, 3),
            'avg_return_pct': round(avg_ret, 2),
            'worst_drawdown_pct': round(worst_dd, 2),
            'min_trades': min_trades,
        })

    # 分层优先(AAA>AA>A)，层内按平均夏普降序，再按最少交易笔数降序
    grade_order = {'AAA': 0, 'AA': 1, 'A': 2}
    rows.sort(key=lambda r: (grade_order.get(r['grade'], 9),
                             -r['avg_sharpe'],
                             -r['min_trades']))

    counts = {'AAA': 0, 'AA': 0, 'A': 0}
    for r in rows:
        counts[r['grade']] = counts.get(r['grade'], 0) + 1

    return {
        'rows': rows,
        'stats': {
            'total_candidates': len(cands),
            'unique_strategies': len(rows),
            'grade_counts': counts,
            'splits': list(SPLITS),
            'symbols': len(set(r['symbol'] for r in rows)),
        },
        'top': top.get('top', []),
        'generated_at': top.get('generated_at', ''),
    }
