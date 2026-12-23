"""全市场基金「定投 + 20% 止盈」回测核心（离线脚本与调度器日更共用）。

口径约定：
- 定投：每只基金每月首个净值日买入；定投方式八档（DCA_METHODS）——
  amount 等额定投（每期固定 1000 元，金额不影响收益率）/ share 等份额
  定投（每期固定到手份额 = 1000/窗口首日复权净值，现金随净值波动）/
  dd_ladder 回撤梯度加码（买入日按当日回撤分档加倍，见 DD_LADDER）/
  dd_ladder_deep 深回撤加码（更深的回撤才加码）/ profit_dd_ladder 浮盈
  阶梯（浮盈减码+深撤加码）/ pl_ladder 盈亏阶梯（持仓浮亏加码+浮盈减码
  停投，两半边均持仓口径）/ pl_ladder_deep 盈亏阶梯深档（更深浮亏才
  加码）/ pl_ladder_stop 盈亏阶梯即停（加码半边同盈亏阶梯、浮盈>0%
  整期停投）；
- 复权：东财日增长率 pct_chg 已是分红再投资口径（已验证），链乘合成复权净值；
  pct_chg 缺失行用 (unit_nav+每份分红)/前日单位净值 兜底（分红由累计净值差推出）；
- 止盈：任一净值日持仓收益率 = 持仓市值/已投入 - 1 ≥ 20% 即全仓赎回并开启新一轮
  （触发线按市值口径，与用户在 APP 里看到的一致，三场景共用同一条路径）；
- 费用：持有期费用（管理/托管/销售服务费）已在净值口径内，不重复建模；交易
  费用按申购费（外扣法，按买入折份额）+ 赎回费（按每笔份额持有天数套阶梯）
  建模，跑三场景——gross 不含费 / disc 申购费一折 / nom 申购费名义
  （赎回费一律不折扣）。全市场无结构化费率源，按基金类型 + A/C 类估典型档位；
- 年化：XIRR（资金加权，现金流 = 每月 -1000 / 止盈日 +净回款 / 期末清算 +净回款；
  含费场景的回款为扣赎回费后净额，投入现金流仍记全额）；
- 双窗口：full=基金全历史；10y=近 10 年（窗口内成立则从成立起）。

唯一计算编排 `run_backtest_tp()`（2026-11-26 二十二轮：旧口径路径
run_backtest/run_full_backtest 与 CSV 离线脚本入口退役，
fund_dca_result/fund_dca_rounds 旧表 DROP、旧端点一并删除）：
- 本模块 `run_full_backtest_tp_dirty()`：调度器日更（指纹比对 → 脏检测
  增量 / 分阶段逐方法全量 → 直写 fund_dca_tp_result/rounds）；
- `run_full_backtest_tp_method()`：单策略全量（设置页按钮 / 夜更分阶段
  班次共用，二十轮）。

多止盈点市场级对比（2026-11-15 grilling 定案）：`run_backtest_tp()` 用
`simulate_multi()` 单遍扫八档阈值，产出带 tp/method 维度的行
（fund_dca_tp_* 表）——等额+20% 默认视图同源于 tp=0.20 档（二十二轮起
排行单一数据源，不再双表双写）。
"""

import gc
import hashlib
import io
import os
import threading
import uuid
from typing import NamedTuple

import numpy as np
import pandas as pd
import psycopg
from scipy.optimize import brentq

from .risk_metrics import compute_risk_metrics, risk_row
from . import settings_store

AMOUNT = 1000.0
TAKE_PROFIT = 0.20
WINDOW_10Y = pd.DateOffset(years=10)
MIN_SPAN_DAYS = 90  # 窗口短于此天数的年化记 nan
# 市场级阈值对比（2026-11-15 grilling 定案；同日追加 35%/40% → 八档）：
# 止盈点清单，API/排行切换与 fund_dca_tp_* 新表共用这一事实源
TP_THRESHOLDS = (0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40)
_ALIVE_WINDOW_DAYS = 45   # 最后净值日距数据集最新净值日的在市窗口
# 定投方式清单（2026-11-23 定案，与 tp 同为 fund_dca_tp_* 的维度）：
# amount=等额定投（每期固定 1000 元）；share=等份额定投（每期固定到手
# 份额 = AMOUNT/窗口首日复权净值，首期恰好 1000 元——涨时现金花得多、
# 跌时花得少，成本摊平效果最差的反面基准；含费为外扣法对偶：现金 =
# 份额×净值×(1+申购费率)）。API method 白名单与前端 tab 共用此事实源。
DCA_METHODS = ("amount", "share", "dd_ladder", "dd_ladder_deep",
               "profit_dd_ladder", "pl_ladder", "pl_ladder_deep",
               "pl_ladder_stop")
# 回撤梯度加码（dd_ladder，2026-11-23 四轮）：月度买入日按当日回撤分档加倍
# ——回撤 = adj/历史最高（含当日）- 1，因果无前视；取满足 回撤 ≤ 阈值 的
# 最深一档的倍数（reversed 依序匹配，都不中为 1×——浅档在前直接 next 会
# 让深回撤错拿中间档，手算测试当场抓过）。≤-20% 投 2× 沿用熊市加倍实验
# D 组口径（2026-11-19 全市场 9,576 只：68% 基金比坚持等额定投更优），
# 中间档 -10% → 1.5× 为自然梯度；每期现金 = 1000 × 倍数，费用/止盈/XIRR 共用。
DD_LADDER = ((-0.10, 1.5), (-0.20, 2.0))
# 深梯度变体（dd_ladder_deep，2026-11-23 用户定案）：更深的回撤才加码
# ——回撤 ≥20% 投 1.5×、≥30% 投 2×（余者 1×）。比标准梯度保守：浅跌
# （-10%~-20%）不追投，回撤期现金压力更小、加码次数更少；分派/状态机/
# 费用/止盈与 dd_ladder 完全共用，仅档位表不同。
DD_LADDER_DEEP = ((-0.20, 1.5), (-0.30, 2.0))
# method → 梯度表（simulate_multi 按此分派；新增梯度方式即扩此映射 +
# DCA_METHODS + 白名单测试钉值）。profit_dd_ladder 的回撤半边复用深梯度表。
DD_LADDERS = {"dd_ladder": DD_LADDER, "dd_ladder_deep": DD_LADDER_DEEP,
              "profit_dd_ladder": DD_LADDER_DEEP}
# 浮盈阶梯（profit_dd_ladder，2026-11-24 七轮用户定案）：贵时少买、深跌
# 加码的双向调节——当轮浮盈（= 持仓市值/已投入 - 1，与止盈触发线同口径）
# ≥10% 投 0.5×、≥20% 投 0.25×（浮盈档优先，取满足条件的最高浮盈档，
# 与回撤 ≤ 取最深档方向相反）；未触发浮盈档落回撤档（深梯度表
# ≥20% → 1.5×、≥30% → 2×），余者 1×。新轮首买 invested=0 浮盈无定义
# → 直接看回撤档；止盈清算即重置，浮盈档随轮次呼吸。
PROFIT_LADDER = ((0.10, 0.5), (0.20, 0.25))
PROFIT_LADDERS = {"profit_dd_ladder": PROFIT_LADDER,
                  "pl_ladder": ((0.10, 0.5), (0.20, 0.0))}
# 盈亏阶梯（pl_ladder，2026-11-24 八轮用户定案）：持仓浮盈亏双向调节
# ——浮盈/浮亏均用持仓口径（pr = 市值/已投入 - 1，与止盈触发线同口径，
# 与浮盈阶梯亏损半边用价格回撤不同）：浮亏 ≥10% 投 1.5×、≥20% 投 2×
# （≤ 阈值取最深档，越亏越买）；浮盈 ≥10% 投 0.5×、≥20% 投 0×（0× =
# 当期完全停投，无份额无现金流——恰好也是 tp=0.20 的触发区，止盈检查
# 照常运行，停投即避免止盈前追高）；余者与浮盈无定义（invested=0：
# 新轮首买/停投后期）投 1×。无回撤分量（DD_LADDERS 无此键）。
PL_LOSS_LADDER = ((-0.10, 1.5), (-0.20, 2.0))
PL_PROFIT_LADDER = ((0.10, 0.5), (0.20, 0.0))
PL_LOSS_LADDERS = {"pl_ladder": PL_LOSS_LADDER}
# 盈亏阶梯深档（pl_ladder_deep，2026-11-26 十九轮用户定案）：pl_ladder 的
# 加码半边阈值加深变体——浮亏（持仓口径）≥20% 投 1.5×、≥30% 投 2×，
# 减码半边与 pl_ladder 完全同表（浮盈 ≥10% → 0.5×、≥20% → 0× 停投）。
# 比 pl_ladder 只在「账户真的亏了 20% 以上」才出手：加码次数更少、回撤期
# 现金压力更小（阈值与 dd_ladder_deep 的价格回撤档数值相同，但口径不同
# ——持仓浮亏按均价摊薄恒不深于价格回撤，触发更晚更温和）。
PL_LOSS_LADDER_DEEP = ((-0.20, 1.5), (-0.30, 2.0))
PL_LOSS_LADDERS["pl_ladder_deep"] = PL_LOSS_LADDER_DEEP
PROFIT_LADDERS["pl_ladder_deep"] = PL_PROFIT_LADDER
# 盈亏阶梯即停（pl_ladder_stop，2026-11-26 二十三轮用户定案）：pl_ladder 的
# 停投半边激进变体——加码半边与 pl_ladder 完全同表（浮亏（持仓口径）≥10%
# 投 1.5×、≥20% 投 2×），差异在减码半边：只要当轮浮盈 >0% 就整期停投
# （pl_ladder 是浮盈 ≥10% 才减半、≥20% 才停投）——回本即收手，只在亏损期
# 持续投入。浮盈档沿家族 pr ≥ 阈值 匹配口径，(0.0, 0.0) 单档即 pr ≥ 0 命中
# ——恰打平也停投，与「>0%」的差异仅在浮点恰打平、生产不可观测。新轮首买
# invested=0 浮盈无定义投 1×；0× 停投期止盈检查照常运行。无回撤分量
# （DD_LADDERS 无此键）。
PL_PROFIT_LADDER_STOP = ((0.0, 0.0),)
PL_LOSS_LADDERS["pl_ladder_stop"] = PL_LOSS_LADDER
PROFIT_LADDERS["pl_ladder_stop"] = PL_PROFIT_LADDER_STOP
# 回测宇宙白名单（2026-11-25 十四轮用户定案）：仅权益类 8 类产生回测结果
# 行——与排行默认筛选同口径（dca_api.EQUITY_TYPES 别名引用本常量，事实源
# 单一）；债券/FOF/货币/商品/Reits/偏债/未知类型与年轻基金（全史窗口 <
# 运作期限下限）一律不参与回测（此前年轻基金仅年化置空，非权益全量参与）。
# 时机表/波动指标表不受影响（行情派生视图，维持全市场口径）。
BACKTEST_UNIVERSE_TYPES = ("股票型", "混合型-偏股", "混合型-灵活", "混合型-平衡",
                           "指数型-股票", "指数型-海外股票", "QDII-普通股票",
                           "QDII-混合偏股")


def fund_excluded(fund_type, first_date, last_date,
                  min_span_days: int | None = None) -> bool:
    """回测宇宙排除规则（十四轮）：非权益类或年轻基金（全史窗口 <
    运作期限下限，日期闭区间差 ≥ 下限才保留——与年化门槛同 ≥ 约定）
    返回 True；日期缺失一律排除。fund_type 为 None/未知类型视为非权益。"""
    if (fund_type or "") not in BACKTEST_UNIVERSE_TYPES:
        return True
    if first_date is None or last_date is None:
        return True
    if min_span_days is None:
        min_span_days = MIN_SPAN_DAYS
    return pd.Timestamp(last_date) - pd.Timestamp(first_date) \
        < pd.Timedelta(days=min_span_days)


# ===== 费用模型（典型档位近似，见模块 docstring） =====

SUB_DISCOUNT = 0.1   # 三方代销平台申购费一折（disc 场景）
# 申购名义费率（A 类按 fund_type 前缀归档；C 类与货币类为 0）
SUB_RATE_A = {"股票": 0.015, "混合": 0.015, "指数": 0.015, "QDII": 0.015,
              "FOF": 0.012, "商品": 0.015, "债券": 0.008, "货币": 0.0}
_SUB_RATE_DEFAULT = 0.015   # 未知类型按权益类顶格
# 赎回费阶梯 (持有天数上限, 费率)：天数 < 上限命中该档，超出末档为 0
REDEEM_EQUITY = ((7, 0.015), (365, 0.005), (730, 0.0025))   # 权益类 A
REDEEM_BOND_C = ((7, 0.015),)                                # 债券 A ≥7 天免、一切 C 类、货币


class FeeSchedule(NamedTuple):
    sub_rate: float
    redeem_tiers: tuple


def sub_rate_for(fund_type) -> float:
    ft = fund_type or ""
    for prefix, rate in SUB_RATE_A.items():
        if ft.startswith(prefix):
            return rate
    return _SUB_RATE_DEFAULT


def is_c_class(name) -> bool:
    return bool(name) and name.rstrip().endswith("C")


def redeem_rate(days: int, tiers: tuple) -> float:
    for cap, rate in tiers:
        if days < cap:
            return rate
    return 0.0


def fee_schedules_for(name, fund_type) -> dict:
    """三场景费率调度：gross 无费；disc=申购一折；nom=申购名义。

    赎回费不折扣。C 类/货币类申购费为 0；债券 A 与 C 类/货币类用短赎回阶梯。
    """
    c_or_money = is_c_class(name) or (fund_type or "").startswith("货币")
    sub_nom = 0.0 if c_or_money else sub_rate_for(fund_type)
    tiers = (REDEEM_BOND_C if c_or_money or (fund_type or "").startswith("债券")
             else REDEEM_EQUITY)
    return {"gross": None,
            "disc": FeeSchedule(sub_nom * SUB_DISCOUNT, tiers),
            "nom": FeeSchedule(sub_nom, tiers)}


# —— 净值口径复权链（六十轮，定投计划页专用；2026-12-23 生产库 95.7 万行实测标定）——
_NAV_IRREG_EPS = 5e-5      # 累计分红(accum−unit)变动超过此值才算「变了」（净值 4 位小数）
_NAV_IRREG_FRAC = 0.20     # 尾部区间里「累计分红在变」的占比 ≥ 20% → 累计净值不同尺度
_NAV_TAIL_ROWS = 60        # 规则性只看尾部（约 3 个月）——只关心当前状态
_NAV_SPLIT_DD = 0.08       # 相邻日净值口径比官方低这么多且再低 5pp → 份额拆分/折算
_NAV_SPLIT_DD_GAP = 0.30   # 跨多日区间放宽：实测有两日 −8.8% 的真实下跌（2026-11-17）
_NAV_MERGE_UP = 0.30       # 净值口径比官方高 30% 以上且再高 5pp → 份额合并/反折算


def build_growth(df: pd.DataFrame, *, nav_based: bool = False) -> np.ndarray:
    """每行日增长率（小数）。优先 pct_chg；缺失/离谱时用 单位净值+分红 兜底。

    nav_based=True（2026-12-23 六十轮，仅定投计划页）：改以「单位净值+分红」
    为主口径——区间总收益 = (本行单位净值 + 本行分红) ÷ 前一行单位净值 − 1，
    链上连乘可伸缩（telescoping），任意两日之比恒等于这两日之间的真实持有
    收益：缺行区间不再只计末一日涨跌、日增长率两位小数舍入不再累积漂移、
    官方日增率为 0 占位（QDII 外国节假日/周更基金）也能自愈。持有市值因此
    与「确认份额 × 最新单位净值」（天天基金口径）逐分一致。

    实测标定（生产库 524 只基金）：官方日增率在非分红日 = 单位净值涨跌幅；
    分红日 = 含分红的总收益；累计净值恒满足「单位净值 + 累计分红」的基金
    （约 94%）本口径处处更准。例外两类，退回官方日增率：
    - 份额拆分/折算/合并日：单位净值被整体缩放而官方日增率正常——净值口径
      大幅背离（相邻日 < −8%，跨多日区间 < −30%，或 > +30%）；
    - 累计净值不同尺度的基金（历史上做过拆分，东财累计净值按拆分前份额
      计：accum ≈ r×unit + c）：Δ(accum−unit) 每个交易日都在变，「分红」是
      假的。此类只在跨多日区间改用纯单位净值比（官方日增率只含末日）。
    默认模式（回测链路）逐位不变。
    """
    unit = df["unit_nav"].to_numpy(dtype=float)
    accum = df["accum_nav"].to_numpy(dtype=float)
    pct = df["pct_chg"].to_numpy(dtype=float)

    div_raw = np.zeros(len(df))
    div_raw[1:] = (accum[1:] - unit[1:]) - (accum[:-1] - unit[:-1])
    div = np.maximum(div_raw, 0.0)

    g_total = np.zeros(len(df))
    with np.errstate(divide="ignore", invalid="ignore"):
        g_total[1:] = (unit[1:] + div[1:]) / unit[:-1] - 1.0
    g_fallback = np.nan_to_num(g_total, nan=0.0)

    if not nav_based:
        g = np.where(np.isfinite(pct), pct / 100.0, g_fallback)
        g = np.where((g > 0.5) | (g < -0.5), g_fallback, g)  # 日增>50%必异常
        return np.clip(g, -0.95, 0.5)

    g_price = np.zeros(len(df))
    with np.errstate(divide="ignore", invalid="ignore"):
        g_price[1:] = unit[1:] / unit[:-1] - 1.0
    pos_ok = np.zeros(len(df), dtype=bool)
    if len(df) > 1:
        pos_ok[1:] = (unit[:-1] > 0) & (unit[1:] > 0)
    ok_total = np.isfinite(g_total) & pos_ok
    ok_price = np.isfinite(g_price) & pos_ok
    p = np.where(np.isfinite(pct), pct / 100.0, np.nan)

    # 累计净值是否同尺度：拆分日 Δ(accum−unit) 也会跳，不计入
    split_sig = (g_price < -_NAV_SPLIT_DD) & (g_price < p - 0.05)
    changed = (div_raw > _NAV_IRREG_EPS) & ~split_sig
    tail = changed[-_NAV_TAIL_ROWS:]
    irregular = len(tail) > 2 and float(tail[1:].mean()) >= _NAV_IRREG_FRAC

    bd = np.zeros(len(df), dtype=int)
    if len(df) > 1:
        days = pd.DatetimeIndex(pd.to_datetime(df["nav_date"]))
        if days.tz is not None:
            days = days.tz_localize(None)
        d64 = days.normalize().values.astype("datetime64[D]")
        bd[1:] = np.busday_count(d64[:-1], d64[1:])
    multi = bd > 1

    if irregular:
        g_nav, ok_nav = g_price, ok_price
    else:
        g_nav, ok_nav = g_total, ok_total
    floor = np.where(bd <= 1, -_NAV_SPLIT_DD, -_NAV_SPLIT_DD_GAP)
    share_change = (ok_nav
                    & (((g_nav < floor) & (g_nav < p - 0.05))
                       | ((g_nav > _NAV_MERGE_UP) & (g_nav > p + 0.05))))
    use_nav = ok_nav & ~share_change
    if irregular:
        use_nav &= multi

    g = np.where(use_nav, g_nav, np.where(np.isfinite(p), p, g_fallback))
    g = np.where((g > 0.5) | (g < -0.5), g_fallback, g)  # 日增>50%必异常
    return np.clip(g, -0.95, 0.5)


def xirr(flows: list[tuple[pd.Timestamp, float]]) -> float | None:
    """资金加权年化。flows=[(date, cf)]，投入为负、回收为正。

    定投现金流符号非常规（-…-++…-…+），IRR 可能多根：盈利（cf.sum>0）时
    f(0)>0 且 f(∞)→首笔负现金流<0，正根必存在于 (0,∞)；亏损时同理在
    (-1,0) 找负根。只扫对应半边，取第一个变号区间做 brentq。
    亏损栅格延伸到 -0.99（2026-11-24 用户定案）：根在 -0.95~-0.99 的超深
    亏个例也解出——极端年化正是选股要避开的信号，空值反而掩盖风险；
    NPV 全程不变号（数学无根，如末笔正回收相对投入过小）仍返回 None。
    """
    if len(flows) < 2:
        return None
    t0 = flows[0][0]
    t = np.array([(d - t0).days / 365.25 for d, _ in flows])
    cf = np.array([a for _, a in flows])
    profit = float(cf.sum())
    if abs(profit) < 1e-9:
        return 0.0

    def npv(r):
        return float(np.sum(cf / (1.0 + r) ** t))

    if profit > 0:
        grid = [0.0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0,
                3.0, 5.0, 10.0, 100.0, 1000.0, 1e4, 1e5, 1e6]
    else:
        grid = [0.0, -0.05, -0.1, -0.2, -0.3, -0.4, -0.5, -0.6, -0.7,
                -0.8, -0.9, -0.95, -0.98, -0.99]
    f_prev = npv(grid[0])
    for i in range(1, len(grid)):
        f_cur = npv(grid[i])
        if f_prev * f_cur < 0:
            return float(brentq(npv, grid[i - 1], grid[i], xtol=1e-6))
        if f_prev == 0:
            return grid[i - 1]
        f_prev = f_cur
    return grid[-1] if f_prev == 0 else None


def _net_redeem(lots: list[tuple[int, float]], dates: pd.DatetimeIndex,
                i: int, a: float, fee: "FeeSchedule | None") -> float:
    """按笔清仓：Σ 份额市值×(1-赎回费率(持有天数))；无费调度直通总市值。"""
    if fee is None:
        return sum(sh for _, sh in lots) * a
    return sum(sh * a * (1.0 - redeem_rate((dates[i] - dates[bi]).days,
                                           fee.redeem_tiers))
               for bi, sh in lots)


def _new_tp_state(tp: float) -> dict:
    """单阈值策略的独立状态机（每档止盈线一套，互不干扰）。"""
    return {"tp": tp, "months": set(),
            "lots": [],            # (买入日下标, 份额)
            "basis_units": 0.0,    # Σ 份额，市值 = basis_units*adj(t)
            "invested": 0.0,
            "round_sub_fee": 0.0,  # 本轮累计申购费（外扣法折损）
            "rounds": 0, "realized": 0.0,
            "realized_invested": 0.0,   # 已止盈轮次累计投入现金（开始→上次止盈日）
            "kicked": False,    # not_before 起始期首买是否已完成（计划语义）
            "flows": [], "round_events": [],
            "buy_events": [],   # 每期买入明细（record_buys=True 才记录，计划页用）
            "round_start": None, "last_tp": None}


def _finalize_tp_state(st: dict, dates: pd.DatetimeIndex, adj: np.ndarray,
                       fee: FeeSchedule | None,
                       min_span_days: int | None = None) -> dict:
    """期末清算 + 结果组装（与原 simulate 尾部逐字段一致）。

    min_span_days：年化运作期限下限（天），None=读模块常量 MIN_SPAN_DAYS
    （晚绑定，monkeypatch 兼容）；同时管全窗口年化与止盈后当前轮年化。
    """
    if st["basis_units"] > 0:
        end_value = _net_redeem(st["lots"], dates, len(dates) - 1, adj[-1], fee)
        st["flows"].append((dates[-1], end_value))
    else:
        end_value = 0.0
    invested_total = -sum(a for _, a in st["flows"] if a < 0)  # 正数口径
    profit = (st["realized"] + (end_value - st["invested"])
              if st["basis_units"] > 0 else st["realized"])
    span = (dates[-1] - dates[0]).days
    if min_span_days is None:
        min_span_days = MIN_SPAN_DAYS
    # 「截止上次止盈日（已落袋）」口径（2026-12-01 三十二轮用户更正）：
    # 自开始定投至最近一次止盈日已止盈轮次的累计投入、净收益率（已落袋收益 ÷
    # 已落袋投入）与资金加权年化 XIRR（只取 d <= last_tp 的已止盈轮次现金流，
    # 不含上次止盈日之后当前持仓的浮盈浮亏）。rounds=0 从未止盈全 None；
    # 起止跨度 (last_tp - dates[0]).days < min_span_days 时年化置 None。
    # 顺带根治原 309 行对 st["flows"] 重复追加 end_value 导致年化翻倍的 bug
    last_tp = st["last_tp"]
    cur_invested = cur_pr = cur_xirr = None
    if st["rounds"] > 0 and last_tp is not None:
        cur_invested = round(st["realized_invested"], 2)
        if st["realized_invested"] > 0:
            cur_pr = st["realized"] / st["realized_invested"]
            realized_flows = [(d, a) for d, a in st["flows"] if d <= last_tp]
            cur_xirr = (xirr(realized_flows)
                        if (last_tp - dates[0]).days >= min_span_days
                        else None)
    return {
        "start": str(dates[0].date()),
        "end": str(dates[-1].date()),
        "months": len(st["months"]),
        "rounds": st["rounds"],
        "round_events": st["round_events"],
        "round_start": st["round_start"],
        "flows": st["flows"],
        "invested": round(invested_total, 2),
        "final_value": round(invested_total + profit, 2),
        "profit_rate": profit / invested_total if invested_total > 0 else None,
        "xirr": xirr(st["flows"]) if span >= min_span_days else None,
        # 已落袋收益（2026-11-28）：Σ已止盈轮次净落袋（回款−投入，含费），
        # 不含当前持仓浮盈浮亏、从未止盈为 0。逐费率口径状态机独立累计——
        # 外扣费率不同 → 累积份额不同 → 止盈触发日漂移 → 各口径轮次可以
        # 不同，结果表必须逐口径直出落库（SQL 事后派生无法精确还原）
        "realized": round(st["realized"], 2),
        "buy_events": st["buy_events"],
        "last_tp": str(last_tp.date()) if last_tp is not None else None,
        "cur_invested": cur_invested,
        "cur_profit_rate": cur_pr,
        "cur_xirr": cur_xirr,
        # 期末持仓扣赎回费前市值（Σ份额×最新复权净值，= 止盈触发线比较的
        # 左侧；无持仓 None）。个人定投计划页「当前市值/当前浮盈」数据源
        # （2026-12-23：原取 flows 末笔正现金流 = _net_redeem 扣赎回费后的
        # 净额，持有 7~365 天档浮盈被系统性低估 0.5pp，与页面「扣赎回费前」
        # 提示及天天基金持有收益不符）
        "cur_market_value": (float(st["basis_units"] * adj[-1])
                             if st["basis_units"] > 0 else None),
    }


def _or_none(res: dict | None, key: str):
    return res[key] if res else None


def run_backtest_tp(nav: pd.DataFrame, basic: pd.DataFrame,
                    scale_map: dict, thresholds=TP_THRESHOLDS, *,
                    end_ts=None, method: str = "amount",
                    log=print,
                    min_span_days: int | None = None) -> tuple[list[dict], list[tuple]]:
    """多阈值纯计算编排：每基金每窗口每口径一次 simulate_multi 扫描。

    nav/basic/scale_map 同 run_backtest；end_ts：10y 窗口右端（缺省=数据集
    最新净值日）；method 选定投方式（DCA_METHODS，缺省等额）。返回
    (result_rows, rounds_rows)：
    - 结果行 = run_backtest 行结构 + "tp"/"method" 字段
      （每基金 × 每阈值一行）；
    - 轮次行 = (code, method, tp, fee, seq, *ev)，w10 窗口口径与旧表同一约定；
    - method=amount 且 tp=TAKE_PROFIT 的行/轮次与 run_backtest 输出逐字段
      一致（测试锚定），旧表写入即由该档派生。
    """
    if end_ts is None:
        end_ts = pd.Timestamp(nav["nav_date"].max())
    rows, rounds_rows = [], []
    n_funds = 0
    for code, g in nav.groupby("code", sort=True):
        g = g.sort_values("nav_date")
        # 回测宇宙排除（十四轮）：非权益/年轻基金不产生结果行（脚本离线
        # 路径与 worker 路径经此处共享同一规则）
        fd = g["nav_date"]
        if fund_excluded(basic["fund_type"].get(code, ""), fd.iloc[0],
                         fd.iloc[-1], min_span_days):
            continue
        full_p = prep_window(g, None)
        w10_p = prep_window(g, end_ts - WINDOW_10Y)
        if full_p is None and w10_p is None:
            continue
        fee = fee_schedules_for(basic["name"].get(code, ""),
                                basic["fund_type"].get(code, ""))
        base = {
            "code": code,
            "name": basic["name"].get(code, ""),
            "fund_type": basic["fund_type"].get(code, ""),
            "delisted": (bool(basic["delisted"].get(code, False))
                         if "delisted" in basic else False),
            "scale_yi": scale_map.get(code, {}).get("scale_yi"),
            "scale_date": scale_map.get(code, {}).get("scale_date"),
        }
        # per_tp_fee[tp][prefix][fee_name] → 该组合的 simulate 结果
        per_tp_fee = {tp: {"full": {}, "w10": {}} for tp in thresholds}
        for prefix, prep in (("full", full_p), ("w10", w10_p)):
            for fee_name in ("gross", "disc", "nom"):
                multi = (simulate_multi(*prep, fee[fee_name], thresholds,
                                        method=method,
                                        min_span_days=min_span_days)
                         if prep else None)
                for tp in thresholds:
                    per_tp_fee[tp][prefix][fee_name] = (
                        multi[tp] if multi else None)
        for tp in thresholds:
            res = per_tp_fee[tp]
            row = dict(base)
            row["tp"] = tp
            row["method"] = method
            for prefix in ("full", "w10"):
                p_res = res[prefix]
                for k in COLS_FULL:
                    row[f"{prefix}_{k}"] = _or_none(p_res["gross"], k)
                row[f"{prefix}_xirr_disc"] = _or_none(p_res["disc"], "xirr")
                row[f"{prefix}_xirr_nom"] = _or_none(p_res["nom"], "xirr")
                row[f"{prefix}_rounds_disc"] = _or_none(p_res["disc"], "rounds")
                row[f"{prefix}_rounds_nom"] = _or_none(p_res["nom"], "rounds")
                row[f"{prefix}_profit_rate_disc"] = _or_none(p_res["disc"],
                                                             "profit_rate")
                row[f"{prefix}_profit_rate_nom"] = _or_none(p_res["nom"],
                                                            "profit_rate")
                if prefix == "full":
                    # 全史「截止上次止盈日（已落袋）」三口径字段（2026-12-01
                    # 三十二轮：由「止盈后当前轮」改为「开始定投→上次止盈日」
                    # 已止盈轮次累计投入/收益率/年化，三口径独立防费率漂移）
                    row["full_last_tp"] = _or_none(p_res["gross"], "last_tp")
                    row["full_cur_invested"] = _or_none(p_res["gross"],
                                                        "cur_invested")
                    row["full_cur_invested_disc"] = _or_none(p_res["disc"],
                                                             "cur_invested")
                    row["full_cur_invested_nom"] = _or_none(p_res["nom"],
                                                            "cur_invested")
                    row["full_cur_profit_rate"] = _or_none(p_res["gross"],
                                                           "cur_profit_rate")
                    row["full_cur_xirr"] = _or_none(p_res["gross"], "cur_xirr")
                    row["full_last_tp_disc"] = _or_none(p_res["disc"],
                                                        "last_tp")
                    row["full_cur_profit_rate_disc"] = _or_none(
                        p_res["disc"], "cur_profit_rate")
                    row["full_cur_xirr_disc"] = _or_none(p_res["disc"],
                                                         "cur_xirr")
                    row["full_last_tp_nom"] = _or_none(p_res["nom"], "last_tp")
                    row["full_cur_profit_rate_nom"] = _or_none(
                        p_res["nom"], "cur_profit_rate")
                    row["full_cur_xirr_nom"] = _or_none(p_res["nom"],
                                                        "cur_xirr")
                    # 已落袋收益三口径（2026-11-28，逐费率状态机直出）
                    row["full_realized"] = _or_none(p_res["gross"], "realized")
                    row["full_realized_disc"] = _or_none(p_res["disc"],
                                                         "realized")
                    row["full_realized_nom"] = _or_none(p_res["nom"],
                                                        "realized")
            rows.append(row)
            # w10 三口径轮次明细全量入库（与旧表同一窗口口径）
            for fee_name in ("gross", "disc", "nom"):
                res_w = res["w10"].get(fee_name)
                if res_w:
                    for seq, ev in enumerate(res_w["round_events"], 1):
                        rounds_rows.append((code, method, tp, fee_name, seq,
                                            *ev))
        n_funds += 1
        if n_funds % 1000 == 0:
            log(f"  已回测 {n_funds:,} 只 × {len(thresholds)} 档阈值"
                f"（{method}）", flush=True)
    return rows, rounds_rows


def simulate_multi(dates: pd.DatetimeIndex, adj: np.ndarray,
                   fee: FeeSchedule | None = None,
                   take_profits=TP_THRESHOLDS,
                   method: str = "amount",
                   min_span_days: int | None = None,
                   amount: float | None = None,
                   buy_day: int = 1,
                   not_before=None,
                   record_buys: bool = False,
                   skip_buy_dates=None,
                   manual_buys=None) -> dict:
    """单基金单窗口单遍多阈值：同一净值序列上同时跑多档止盈。

    每档阈值一个独立状态机（月度买入/日频触发线/轮次事件与 simulate
    完全同逻辑，仅状态分离），返回 {tp: simulate 同构结果}——单档结果
    与 simulate(take_profit=tp) 逐字段一致。相对跑 N 遍全量模拟，省掉的
    只是窗口 prep/月检等共享开销；状态机本体仍是 N 倍工作量（日更多阈值
    总计算量 ≈ 单阈值日更 ×N，见 run_backtest_tp docstring）。

    可选参数（2026-12-02 三十五轮，个人定投计划 /api/funds/dca/plan 用；
    全部缺省 = 夜更回测原行为逐字节不变）：
    - amount：每期现金基数（None=AMOUNT 常量 1000；等份额法的份额标定
      同步用该基数折算）；
    - buy_day：每月扣款日（1=每月首个净值日原行为；10=每月首个
      「日号 ≥10」的净值日，即 10 号扣款遇非交易日顺延到下一净值日；
      当月没有任何 ≥buy_day 的净值日则该月跳过）；
    - not_before：计划起始日（pd.Timestamp/date，None=不门控）——窗口仍用
      全史（回撤档的历史峰值含计划前），只是计划起始日之前不买入；
      **首期 = 起始日后首个净值日（不受 buy_day 约束）**，其后每期按
      buy_day 日号扣款——「今天第 1 期 + 之后每月 10 号」语义；
    - record_buys：True 时状态机记录每期买入明细 buy_events
      （(日期, 复权净值, 倍数, 现金, 份额)；等份额法倍数为 None）——
      仅计划页开启，夜更全量不记（省内存）；
    - skip_buy_dates（2026-12-02 三十七轮）：手动删除的买入日期集合
      （计划页「该期未买」标记）——该日不买入但**消耗当月**（下期 =
      下月 buy_day，不会顺延到本月更晚的净值日）；None=无跳过；
    - manual_buys（2026-12-03 三十九轮）：手动添加的买入记录列表
      `[{"id", "date", "amount"}]`——一律纳入计划重放（不限 not_before，
      不受 skip_buy_dates 跳过），非交易日顺延至下一净值日确认；所在
      月份替代当月自动推演扣款（消耗当月与 kickoff 资格）；晚于最后
      净值日的记录仅消耗月份、份额待净值入库后生效；None/空列表=原行为
      逐字节不变。

    method 选定投方式（DCA_METHODS，止盈/清算逻辑各方式共用）：
    - amount（等额，缺省）：每期现金固定 AMOUNT，外扣法折份额；
    - share（等份额）：每期到手份额固定 = AMOUNT/窗口首日复权净值，
      现金 = 份额×净值×(1+申购费率)（无费时 ×1），invested 每期可变；
    - dd_ladder（回撤梯度加码）：每期现金 = AMOUNT×档位倍数（DD_LADDER，
      按买入日回撤 = adj/历史最高（含当日）-1 分档），invested 每期可变；
    - dd_ladder_deep（深回撤加码）：同 dd_ladder 换深梯度表（DD_LADDER_DEEP，
      ≥20% → 1.5×、≥30% → 2×），invested 每期可变；
    - profit_dd_ladder（浮盈阶梯）：浮盈档优先——当轮浮盈 = 持仓市值/
      已投入 - 1（与止盈触发线同口径）≥10% → 0.5×、≥20% → 0.25×；
      未触发浮盈档落深梯度回撤档（≥20% → 1.5×、≥30% → 2×），余者 1×。
      新轮首买 invested=0 浮盈无定义直接看回撤档，invested 每期可变；
    - pl_ladder（盈亏阶梯，2026-11-24 八轮）：持仓浮盈亏双向调节（两半边
      均为持仓口径 pr = 市值/已投入 - 1，无回撤分量）——浮亏 ≥10% 投
      1.5×、≥20% 投 2×（≤ 阈值取最深档）；浮盈 ≥10% 投 0.5×、≥20% 投
      0×（当期完全停投：无份额无现金流，止盈检查照常运行）；余者与
      浮盈无定义（invested=0）投 1×，invested 每期可变；
    - pl_ladder_deep（盈亏阶梯深档，2026-11-26 十九轮）：同 pl_ladder 换深
      浮亏档位表（PL_LOSS_LADDER_DEEP，≥20% → 1.5×、≥30% → 2×），减码
      半边与 pl_ladder 同表，invested 每期可变；
    - pl_ladder_stop（盈亏阶梯即停，2026-11-26 二十三轮）：加码半边与
      pl_ladder 完全同表（PL_LOSS_LADDER，≥10% → 1.5×、≥20% → 2×），
      减码半边换为即停表（PL_PROFIT_LADDER_STOP，(0.0, 0.0) 单档：浮盈
      ≥0（含恰打平）即整期停投）——回本即收手，只在亏损期持续投入，
      invested 每期可变。

    min_span_days：年化运作期限下限（天），None=读模块常量 MIN_SPAN_DAYS
    （设置页 backtest_min_span_days 经调用方下传；全窗口年化与止盈后当前
    轮年化同用，窗口 <90 天的次新基金年化置空即出自此规则）。
    """
    if method not in DCA_METHODS:
        raise ValueError(f"unknown dca method: {method!r}")
    # 等份额标定：窗口首日净值折基准金额（首期恰好 amount 元；跨基金可比，
    # 无前视——adj[0] 即首个月度买入价）
    amt = float(amount) if amount is not None else AMOUNT
    unit_shares = amt / adj[0]
    nb = pd.Timestamp(not_before) if not_before is not None else None
    skip = ({pd.Timestamp(d).date() for d in skip_buy_dates}
            if skip_buy_dates is not None else None)
    manual_months = None
    manual_by_idx = None
    if manual_buys:
        manual_months = set()
        manual_by_idx = {}
        for mb in manual_buys:
            ts = pd.Timestamp(mb["date"])
            manual_months.add(np.datetime64(ts.strftime("%Y-%m"), "M"))
            idx = int(dates.searchsorted(ts, side="left"))
            if idx < len(dates):
                manual_by_idx.setdefault(idx, []).append(
                    (mb.get("id"), str(ts.date()), float(mb["amount"]))
                )
    ladder = DD_LADDERS.get(method)   # 梯度加码方式的档位表（amount/share 为 None）
    pr_ladder = PROFIT_LADDERS.get(method)   # 浮盈档位表（profit_dd_ladder/pl_ladder 系）
    pl_loss = PL_LOSS_LADDERS.get(method)   # 盈亏阶梯的浮亏半边（pl_ladder 系）
    states = [_new_tp_state(tp) for tp in take_profits]
    months = dates.to_numpy().astype("datetime64[M]")
    peak = -np.inf          # dd_ladder 用：历史最高（含当日）的运行峰值
    for i in range(len(dates)):
        a = adj[i]
        m = months[i]
        if a > peak:
            peak = a
        dd = a / peak - 1.0
        day_manuals = manual_by_idx.get(i) if manual_by_idx else None
        for st in states:
            if day_manuals:
                for mid, inp_date, cash in day_manuals:
                    if cash <= 0:
                        continue
                    net_amount = (cash if fee is None
                                  else cash / (1.0 + fee.sub_rate))
                    sh = net_amount / a
                    sub_fee = cash - net_amount
                    if st["basis_units"] == 0.0:
                        st["round_start"] = dates[i]
                    st["lots"].append((i, sh))
                    st["basis_units"] += sh
                    st["invested"] += cash
                    st["round_sub_fee"] += sub_fee
                    st["flows"].append((dates[i], -cash))
                    if record_buys:
                        st["buy_events"].append((
                            str(dates[i].date()), round(float(a), 4),
                            round(float(cash / amt), 2),
                            round(float(cash), 2), round(float(sh), 4),
                            mid, inp_date,
                        ))
            in_plan = nb is None or dates[i] >= nb
            # not_before 起始期首买（kickoff）：计划第一期 = 起始日后首个净值日，
            # 不受 buy_day 日号约束——「今天第 1 期 + 之后每月 10 号」语义；
            # 无 not_before（夜更回测）时 kickoff 恒 False，行为与原版一致
            is_kickoff = nb is not None and not st["kicked"]
            if (in_plan and m not in st["months"]
                    and (dates[i].day >= buy_day or is_kickoff)):
                st["months"].add(m)
                st["kicked"] = True
                d_i = dates[i].date()
                if ((skip is not None and d_i in skip)
                        or (manual_months is not None
                            and m in manual_months)):
                    continue   # 手动删除期次或当月已有手动记录：消耗当月、不自动买入
                sh = None   # 本期是否实际买入（pl_ladder 0× 停投期无买入）
                if method == "share":
                    cash = unit_shares * a * (1.0 if fee is None
                                              else 1.0 + fee.sub_rate)
                    sh = unit_shares
                    sub_fee = 0.0 if fee is None else cash - sh * a
                else:
                    # 浮盈档优先（profit_dd_ladder / pl_ladder）：当轮浮盈 =
                    # 市值/已投入 - 1（与止盈触发线同口径）取最高浮盈档；
                    # invested=0 新轮首买浮盈无定义、或浮盈未触发 →
                    # pl_ladder 落浮亏半边（pr ≤ 阈值取最深档），其余方式
                    # 落回撤档（无 pr_ladder 者行为与原回撤分派逐位一致）
                    mult = None
                    if pr_ladder and st["invested"] > 0:
                        pr = st["basis_units"] * a / st["invested"] - 1.0
                        mult = next((mv for th, mv in reversed(pr_ladder)
                                     if pr >= th), None)
                        if mult is None and pl_loss:
                            mult = next((mv for th, mv in reversed(pl_loss)
                                         if pr <= th), None)
                    if mult is None:
                        mult = (next((mv for th, mv in reversed(ladder)
                                      if dd <= th), 1.0) if ladder else 1.0)
                    if mult > 0:   # pl_ladder 0×（浮盈 ≥20%）：当期完全停投
                        cash = amt * mult
                        net_amount = (cash if fee is None
                                      else cash / (1.0 + fee.sub_rate))
                        sh = net_amount / a
                        sub_fee = cash - net_amount
                if sh is not None:
                    if st["basis_units"] == 0.0:
                        st["round_start"] = dates[i]   # 新一轮从本轮首次买入起算
                    st["lots"].append((i, sh))
                    st["basis_units"] += sh
                    st["invested"] += cash
                    st["round_sub_fee"] += sub_fee
                    st["flows"].append((dates[i], -cash))
                    if record_buys:
                        st["buy_events"].append((
                            str(dates[i].date()), round(float(a), 4),
                            (round(float(mult), 2)
                             if mult is not None else None),
                            round(float(cash), 2), round(float(sh), 4)))
            if (st["basis_units"] > 0
                    and st["basis_units"] * a
                    >= st["invested"] * (1.0 + st["tp"])):
                value = st["basis_units"] * a
                net = _net_redeem(st["lots"], dates, i, a, fee)
                redeem_fee = value - net
                st["realized"] += net - st["invested"]
                st["realized_invested"] += st["invested"]
                st["rounds"] += 1
                st["flows"].append((dates[i], net))
                gap = ((dates[i] - st["last_tp"]).days
                       if st["last_tp"] is not None
                       else (dates[i] - st["round_start"]).days)
                st["round_events"].append((
                    str(dates[i].date()),
                    ((dates[i] - st["round_start"]).days
                     if st["round_start"] is not None else None),
                    gap,
                    round(value / st["invested"] - 1.0, 4),
                    round(a, 4),                     # 止盈日复权净值
                    round(st["invested"], 2),        # 本轮累计投入
                    round(st["round_sub_fee"], 2),   # 本轮申购费合计
                    round(redeem_fee, 2),            # 本轮赎回费
                    round(net - st["invested"], 2),  # 本轮净收益（回款-投入）
                ))
                st["last_tp"] = dates[i]
                st["lots"] = []
                st["basis_units"] = 0.0
                st["invested"] = 0.0
                st["round_sub_fee"] = 0.0
    return {st["tp"]: _finalize_tp_state(st, dates, adj, fee,
                                         min_span_days=min_span_days)
            for st in states}


def _load_basic(conn, codes: list[str]) -> pd.DataFrame:
    codes_arr = "{" + ",".join(codes) + "}"
    return pd.read_sql(
        "SELECT code, name, fund_type, delisted FROM fund_basic "
        f"WHERE code = ANY('{codes_arr}'::text[])",
        conn, dtype={"code": str}).set_index("code")


def _load_scale(conn, codes: list[str] | None = None) -> dict:
    """基金规模表 → {code: {scale_yi, scale_date}}。codes 给定时按块过滤
    （2026-12-02：原实现每块全表加载 27,599 行 ×~460 块重复 IO，按块
    WHERE 后结果逐位一致——scale_map 只被本块 codes 的查值引用）。"""
    where = ""
    params: tuple | None = None
    if codes:
        where = " WHERE code = ANY(%(arr)s)"
        params = {"arr": "{" + ",".join(codes) + "}"}
    rows = pd.read_sql("SELECT code, scale_yi, scale_date FROM fund_scale"
                       + where,
                       conn, params=params, dtype={"code": str})
    # PG DATE 列返回 datetime.date（非 Timestamp），统一转 ISO 字符串
    return {r["code"]: {"scale_yi": r["scale_yi"],
                        "scale_date": (str(r["scale_date"])[:10]
                                       if pd.notna(r["scale_date"]) else None)}
            for _, r in rows.iterrows()}


def _load_nav(conn, codes: list[str]) -> pd.DataFrame:
    codes_arr = "{" + ",".join(codes) + "}"
    buf = io.BytesIO()
    with conn.cursor() as cur:
        with cur.copy(
            "COPY (SELECT code, nav_date, unit_nav, accum_nav, pct_chg "
            f"FROM fund_nav WHERE code = ANY('{codes_arr}'::text[]) "
            "ORDER BY code, nav_date) TO STDOUT (FORMAT csv, HEADER)"
        ) as cp:
            for chunk in cp:
                buf.write(chunk)
    buf.seek(0)
    return pd.read_csv(buf, dtype={"code": "category"}, parse_dates=["nav_date"])


def _load_codes(conn) -> list[str]:
    return pd.read_sql("SELECT DISTINCT code FROM fund_nav", conn,
                       dtype={"code": str})["code"].tolist()


def simulate(dates: pd.DatetimeIndex, adj: np.ndarray,
             fee: FeeSchedule | None = None,
             take_profit: float = TAKE_PROFIT,
             method: str = "amount",
             min_span_days: int | None = None,
             amount: float | None = None,
             buy_day: int = 1,
             not_before=None,
             record_buys: bool = False,
             skip_buy_dates=None,
             manual_buys=None) -> dict:
    """单基金单窗口单阈值：每月首个净值日买入，日频检查止盈。

    fee=None 为无费口径（原行为）；给定调度时申购按外扣法折份额
    （净申购 = 金额/(1+费率)，投入现金流仍记全额），止盈/期末清算的
    回款现金流为扣赎回费后净额。止盈触发线按市值口径（持仓市值/已投入
    -1 ≥ take_profit 即全仓赎回并开启新一轮），与用户在 APP 里看到的
    一致。method 选定投方式（amount/share/dd_ladder/dd_ladder_deep/
    profit_dd_ladder，口径见
    simulate_multi 与 DCA_METHODS 注释）。实现为 simulate_multi 单档
    委托，行为逐字段一致。可选参数（amount/buy_day/not_before/
    record_buys，2026-12-02 三十五轮）同 simulate_multi。

    res["flows"]：XIRR 现金流 [(日期, 金额)]。
    res["round_events"]：每轮止盈事件 (tp_date, round_days, gap_days,
    profit, tp_nav, invested, sub_fee, redeem_fee, net_profit)——
    profit 为市值口径收益率（≥阈值，含跳空越过部分）；tp_nav=止盈日
    复权净值；invested=本轮累计投入；sub_fee/redeem_fee=本轮申购费
    合计/赎回费（无费场景为 0）；net_profit=本轮净收益（回款-投入）。
    res["last_tp"]/["cur_invested"]/["cur_profit_rate"]/["cur_xirr"]：
    「截止上次止盈日（已落袋）」四字段（2026-12-01 三十二轮口径）——
    上次止盈日 / 开始定投至上次止盈日已止盈轮次累计投入 / 已落袋净收益率
    （realized / realized_invested）/ 已止盈轮次 XIRR（开始至上次止盈日
    不足 min_span_days 置 None，缺省 90 天）；rounds=0 从未止盈全 None。
    res["buy_events"]：每期买入明细（仅 record_buys=True 时填充）。
    """
    return simulate_multi(dates, adj, fee, [take_profit],
                          method=method,
                          min_span_days=min_span_days,
                          amount=amount, buy_day=buy_day,
                          not_before=not_before, record_buys=record_buys,
                          skip_buy_dates=skip_buy_dates,
                          manual_buys=manual_buys,
                          )[take_profit]


def prep_window(df: pd.DataFrame, start: pd.Timestamp | None, *,
                nav_based: bool = False):
    """窗口切片 + 复权净值链，返回 (dates, adj)；数据不足返回 None。

    nav_based=True 走净值口径链（build_growth 说明，仅定投计划页）。"""
    d = df["nav_date"]
    if start is not None:
        df = df[d >= start]
    if len(df) < 2:
        return None
    df = df.reset_index(drop=True)
    dates = pd.DatetimeIndex(pd.to_datetime(df["nav_date"]))
    return dates, np.cumprod(1.0 + build_growth(df, nav_based=nav_based))


COLS_FULL = ["start", "end", "months", "rounds", "invested", "final_value",
             "profit_rate", "xirr"]



def run_full_backtest_tp_method(dsn: str, method: str, *, log=print,
                                progress=None,
                                with_side_tables: bool = False,
                                cutoff_iso: str | None = None
                                ) -> tuple[list[dict],
                                           list[tuple], dict]:
    """单策略全市场重算（设置页「运行单策略全量」按钮的执行体，2026-11-25
    九轮）：复用脏检测版的分片并行机制，但只算选定 method——新策略上线后
    不必等日更全量即可单独出数（其余方法结果不受影响）。

    progress：基金级进度回调（2026-11-25 十轮，与脏检测版同通道）——全市场
    基金集确定后先报 (0, 总数)，每块完成报 (累计基金数, 总数)。

    与 run_full_backtest_tp_dirty 的刻意差异（正确性锚）：
    - 不读/不写输入指纹：fund_dca_fp 的引擎串归日更所有，局部运行改写会让
      日更误判「引擎未变」而跳过其余方法的陈旧行——引擎陈旧判定留给日更
      兜底全量（正确性优先，接受一次重复计算）；
    - 不产旧口径行/时机行/风险行：三者与 method 无关，日更每晚统一维护；
    - end_ts = 全市场 max(nav_date)（索引尾扫，秒级；分片 worker 仍须显式
      下发全局锚，理由同脏检测版）；
    - alive 由本结果集窗口末派生 45 天 cutoff 重盖（合并后调用方再做
      method 域集合刷新兜底）。

    with_side_tables（2026-11-26 二十轮，日更逐方法分阶段根治项）：True 时
    保留 worker 顺带算好的旧口径/时机/风险行挂 stats["side"] 返回——三者
    与 method 无关，分阶段日更由 amount 首班次搭车产出（worker 本来就算、
    原实现丢弃，零额外计算）；旧口径行仅 method="amount" 非空（派生自
    amount+tp=TAKE_PROFIT），调用方负责在**同一事务**内合并（时机/风险
    表的新鲜度与 amount 方法戳绑定，中断不留半套）。缺省 False 不含
    "side" 键——单策略按钮 job 兼容零改动。
    cutoff_iso：alive 45 天锚（ISO 日期）。None（缺省，原行为）= worker
    按全死标注、父进程以本结果集窗口末重盖；提供时下传 worker 让 alive
    门控在计算期真实生效（**时机行=仅 alive 基金**，不给 cutoff 时机行
    恒空——搭车产时机行必须给），父进程重盖同源基准。

    返回 (tp_rows, tp_rounds, stats)；合并导入（merge_tp_*_method method
    域替换 + refresh_alive_method + 对比快照重建）由调用方完成。
    """
    if method not in DCA_METHODS:
        raise ValueError(f"unknown dca method: {method!r}")
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        codes = _load_codes(conn)
        log(f"有净值的基金：{len(codes):,} 只")
        if not codes:
            raise SystemExit("fund_nav 为空，无从回测")
        with conn.cursor() as cur:
            cur.execute("SELECT max(nav_date) FROM fund_nav")
            row = cur.fetchone()
        end_ts = pd.Timestamp(row[0]) if row and row[0] else None
        # 运作期限下限随设置页（与日更同款读取与回退，读失败不崩）
        try:
            min_span_days = settings_store.get_min_span_days(
                conn, default=MIN_SPAN_DAYS)
        except Exception as exc:
            log(f"  设置表读取失败，回退运作期限下限 {MIN_SPAN_DAYS} 天：{exc}")
            min_span_days = MIN_SPAN_DAYS
        # 回测宇宙过滤（十五轮）：fp 表存有上轮逐基金指纹（fund_type+全史
        # 窗口），读出即可把被排除基金从分片与进度分母中剔除（允许一天内
        # 陈旧——worker 层 run_backtest_tp 的权威规则兜底）；fp 未收录的
        # 新基金保留；fp 表缺失/读取失败回落全 codes（不因口径丢基金）
        prev_fps = None
        try:
            from . import dca_store
            prev_fps, _prev_engine = dca_store.load_fingerprints(conn)
        except Exception as exc:
            log(f"  指纹表读取失败：{exc}")
        if prev_fps:
            universe_codes = {
                c for c, fp in prev_fps.items()
                if not fund_excluded(fp[7],
                                     pd.Timestamp(fp[1]) if fp[1] else None,
                                     pd.Timestamp(fp[2]) if fp[2] else None,
                                     min_span_days)}
            codes = [c for c in codes
                     if c in universe_codes or c not in prev_fps]
            log(f"宇宙过滤：{len(codes):,} 只（按上轮指纹剔除 "
                f"{len(prev_fps) - len(universe_codes):,} 只已排除）")
        else:
            # fp 表空（首跑/近次全量被中断未落指纹，2026-11-25 实测）→
            # 直接查库判定宇宙（权益白名单+全史窗口 ≥ 下限，与 worker 规则
            # 同语义；索引扫描约数分钟，仅过渡期发生——日更落指纹后走 fp
            # 快路径）；查库也失败 → 回落全 codes（行级排除兜底）
            try:
                with conn.cursor() as cur:
                    # nav_date 是 DATE 列：max-min 直取整数天数（PG 无
                    # integer >= interval 操作符——旧写法 make_interval
                    # 比较在真实库必抛 UndefinedFunction 被吞掉回落全
                    # 市场，二十一轮用户三次反馈的 26832 分母真凶；
                    # ::date 显式 cast 固定整数天语义，不依赖列类型）
                    cur.execute(
                        "SELECT n.code FROM fund_nav n "
                        "JOIN fund_basic b USING (code) "
                        "WHERE b.fund_type = ANY(%s) GROUP BY n.code HAVING "
                        "(max(n.nav_date)::date - min(n.nav_date)::date) >= %s",
                        (list(BACKTEST_UNIVERSE_TYPES), min_span_days))
                    universe = {r[0] for r in cur.fetchall()}
                codes_all = len(codes)
                codes = [c for c in codes if c in universe]
                log(f"宇宙过滤（直查）：{len(codes):,} 只（fp 表空，全市场 "
                    f"{codes_all:,} 只中剔除 {codes_all - len(codes):,} 只）")
            except Exception as exc:
                log(f"  宇宙直查失败，回落全量分母：{exc}")
    log(f"单策略全量：{method} / 净值截至 {end_ts} / 运作期限下限 "
        f"{min_span_days} 天")
    chunks = _chunk_codes(codes, _chunk_size())
    workers = min(_worker_count(), len(chunks)) or 1
    log(f"并行重算：{len(chunks)} 块 × ≤{_chunk_size()} 只 / {workers} worker")
    args = [(dsn, tuple(c), min_span_days, cutoff_iso, None,
             str(end_ts) if end_ts else None, (method,)) for c in chunks]
    if _distributed_enabled() and len(args) > 1:
        # 分布式派发（2026-12-02）：行写暂存不回传内存，stats["run_key"]
        # 告知调度器走 merge_*_stg 暂存合并分支；window_end 取自暂存行集
        # max(full_end)（与本地路径「结果行集派生」同源同值，alive 重盖仍由
        # 调度器既有 refresh_alive_method 完成）。
        from . import dca_distributed
        run_key = f"method-{method}-{uuid.uuid4().hex[:8]}"
        if progress:
            progress(0, len(codes))
        _run_chunk_tasks_distributed(run_key, args, workers,
                                     total_funds=len(codes),
                                     progress=progress, log=log)
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            stg = dca_distributed.stg_stats(conn, run_key, method)
            conn.commit()
        stats = {"method": method, "fund_count": len(codes),
                 "tp_round_count": stg["rounds"],
                 "thresholds": [float(t) for t in TP_THRESHOLDS],
                 "window_end": stg["window_end"],
                 "engine": engine_version(min_span_days),
                 "workers": workers, "chunks": len(chunks),
                 "distributed": True, "run_key": run_key}
        log(f"单策略重算完成（分布式）：{method} / {stats['fund_count']:,} 只 / "
            f"轮次 {stats['tp_round_count']:,} 行 / {workers} 本地兜底 + 远程 "
            f"worker × {len(chunks)} 块，窗口截至 {stg['window_end']}")
        return [], [], stats
    # 基金级进度（2026-11-25 十轮，与脏检测版同通道）
    on_done = None
    if progress:
        progress(0, len(codes))
        sizes = [len(c) for c in chunks]
        done = {"n": 0}

        def on_done(idx):
            done["n"] += sizes[idx]
            progress(done["n"], len(codes))
    results = (_run_chunk_tasks(args, workers, on_done=on_done)
               if on_done else _run_chunk_tasks(args, workers))
    tp_rows: list[dict] = []
    tp_rounds: list[tuple] = []
    timing_rows: list[tuple] = []
    risk_rows: list[tuple] = []
    for c_tp, c_tp_rounds, c_timing, c_risk in results:
        tp_rows.extend(c_tp)
        tp_rounds.extend(c_tp_rounds)
        timing_rows.extend(c_timing)
        risk_rows.extend(c_risk)
    # alive：本结果集窗口末（max full_end）派生 45 天 cutoff 重盖（worker
    # 传 cutoff None 已标全死，此处为权威值）；调用方下发 cutoff_iso 时
    # 同源基准（worker 计算期门控与父进程重盖逐位一致，见 docstring）
    all_end = max((r["full_end"] for r in tp_rows if r["full_end"]),
                  default=None)
    if cutoff_iso:
        cutoff = pd.Timestamp(cutoff_iso)
    else:
        cutoff = (pd.Timestamp(all_end) - pd.Timedelta(days=_ALIVE_WINDOW_DAYS)) \
            if all_end else None
    for r in tp_rows:
        r["alive"] = bool(cutoff and r["full_end"]
                          and pd.Timestamp(r["full_end"]) >= cutoff)
    stats = {"method": method, "fund_count": len(codes),
             "tp_round_count": len(tp_rounds),
             "thresholds": [float(t) for t in TP_THRESHOLDS],
             "window_end": str(all_end) if all_end else None,
             "engine": engine_version(min_span_days),
             "workers": workers, "chunks": len(chunks)}
    if with_side_tables:
        # 旧口径行 alive 同款重盖（worker 端 cutoff=None 时标全死）；时机
        # 行由 worker 按 alive 门控产出——cutoff_iso 缺省 None 时恒空，
        # 搭车产时机行必须下发 cutoff_iso（docstring 契约）
        stats["side"] = {"timing_rows": timing_rows, "risk_rows": risk_rows}
    log(f"单策略重算完成：{method} / {stats['fund_count']:,} 只 / "
        f"轮次 {stats['tp_round_count']:,} 行 / {workers} worker × "
        f"{len(chunks)} 块，窗口截至 {all_end}")
    return tp_rows, tp_rounds, stats


def compute_dip_timing(dates: pd.DatetimeIndex, adj: np.ndarray) -> dict:
    """单基金当前时机指标（定投时机视图，2026-11-16 假设验证结论）。

    dd_current：复权口径当前回撤 = adj[-1]/历史最高 - 1（负数）；
    dip_band 回撤桶（-25~-30% 为验证结论中的"甜蜜点"）：none（>-20%）/
    20-25（-0.25 < dd ≤ -0.20）/ 25-30（-0.30 < dd ≤ -0.25）/ 30+（≤ -0.30）；
    days_since_peak：最后触及历史最高的自然日到末日；净值不足返回空字段。
    """
    if len(adj) < 2:
        return {"dd_current": None, "dip_band": "none",
                "days_since_peak": None}
    cummax = np.maximum.accumulate(adj)
    dd = adj[-1] / cummax[-1] - 1.0
    if not np.isfinite(dd):
        return {"dd_current": None, "dip_band": "none",
                "days_since_peak": None}
    dd = round(float(dd), 4)          # 分桶与存储同精度，消浮点边界
    if dd > -0.20:
        band = "none"
    elif dd > -0.25:
        band = "20-25"
    elif dd > -0.30:
        band = "25-30"
    else:
        band = "30+"
    peak_idx = int(np.where(adj == cummax[-1])[0][-1])
    return {"dd_current": dd, "dip_band": band,
            "days_since_peak": int((dates[-1] - dates[peak_idx]).days)}



def _timing_risk_rows(nav: pd.DataFrame, alive_by_code: dict,
                      all_end) -> tuple[list[tuple], list[tuple]]:
    """时机行（定投时机视图，见 compute_dip_timing）+ 风险指标行
    （risk_metrics，列表波动列/详情指标卡共用）：一次 groupby 双产出；
    时机行只收 alive 基金（"当前时机"语义），风险行不限（退市基金波动
    回顾仍有意义）。全量与脏检测两路编排共用（脏检测只喂 dirty 基金子集）。"""
    timing_rows = []
    risk_rows = []
    for code, g in nav.groupby("code", sort=True):
        g = g.sort_values("nav_date")
        prep = prep_window(g, None)
        if prep is None:
            continue
        if alive_by_code.get(code):
            t = compute_dip_timing(*prep)
            timing_rows.append((code, t["dd_current"], t["days_since_peak"],
                                t["dip_band"],
                                str(all_end)[:10] if all_end else None))
        risk_rows.append(risk_row(code, compute_risk_metrics(*prep)))
    return timing_rows, risk_rows


# ===== 脏检测日更（2026-11-24）：基金级输入指纹 + 引擎版本 → 只重算有变的基金 =====
# 动机：周末/节假日净值零更新，全市场重算产出与前夜完全相同的结果（5 方法
# 全量本机 ~6h）；按基金比对输入指纹，没变的复用库中上次结果行，周末夜更
# 从小时级降到分钟级。口径安全性：复权链 = cumprod(日增长率)（build_growth
# 逐行只依赖当天与前一天），追加新净值不改写历史复权点 → 已关闭轮次与
# 未变基金的全部结果行可安全复用；指纹含精确和值，数据源回头修正历史净值
# 也能抓住并强制重算。

# 引擎版本 base——**改算法/口径逻辑（simulate 状态机、XIRR 求解、窗口口径等
# 代码）时手动 bump**；参数常量（方法清单/止盈档位/费率表/回撤梯度等）由
# engine_version() 自动纳入哈希（调用时读模块全局，改源码即变），改动即
# 自动全量，不依赖人的记性。
ENGINE_VERSION_BASE = "2026-12-01.1"   # 三十二轮：止盈后收益率/年化/投入改「开始→上次止盈日」已落袋口径（并修 cur_xirr 重复追加）


def engine_version(*extra) -> str:
    """引擎版本串 = base + 参与计算的全部常量与 extra 的 sha1 前 8 位。

    常量清单在函数体内调用时取模块全局——凡参与逐基金计算的口径常量都在
    此（新增口径常量须同步补进，漏掉的改了不会触发自动全量 → 脏数据风险）。
    extra 携带运行时配置（如设置页的运作期限下限 min_span_days——DB 值
    不进代码常量，须显式传入），任何一项变化都让版本串变化 → 次日日更
    判定全部指纹失效 → 自动全量重算，杜绝表内混版本。"""
    material = repr((AMOUNT, TAKE_PROFIT, MIN_SPAN_DAYS, TP_THRESHOLDS,
                     DCA_METHODS, DD_LADDER, DD_LADDER_DEEP, DD_LADDERS,
                     PROFIT_LADDER, PROFIT_LADDERS, PL_LOSS_LADDER,
                     PL_PROFIT_LADDER, PL_LOSS_LADDERS,
                     PL_LOSS_LADDER_DEEP, PL_PROFIT_LADDER_STOP,
                     BACKTEST_UNIVERSE_TYPES, SUB_DISCOUNT,
                     SUB_RATE_A, _SUB_RATE_DEFAULT, REDEEM_EQUITY,
                     REDEEM_BOND_C)
                    + tuple(extra))
    digest = hashlib.sha1(material.encode()).hexdigest()[:8]
    return f"{ENGINE_VERSION_BASE}+{digest}"


# 指纹 SQL：一条 GROUP BY 在 PG 侧聚合全市场（~3200 万行扫描，实测 NAS
# ~10 分钟），不拉明细进内存。sum 用 ::numeric 精确累加——顺序无关且确定，
# 历史净值被源修正（count/max_date 不变）时和值必变；带 fund_basic
# （名称→C 类判定/类型→费率档/退市标记）与 fund_scale（规模/日期，
# 季度更新）字段，基础信息变更同样触发重算。nav_count<2 的基金不产生
# 回测结果行，不影响全量口径。
_FP_SQL = """
SELECT n.code,
       count(*)                                  AS nav_count,
       min(nav_date)::date::text                 AS min_date,
       max(nav_date)::date::text                 AS max_date,
       sum(unit_nav::numeric)::text              AS s_unit,
       sum(accum_nav::numeric)::text             AS s_accum,
       sum(coalesce(pct_chg, 0)::numeric)::text  AS s_pct,
       b.name                                    AS name,
       b.fund_type                               AS fund_type,
       b.delisted                                AS delisted,
       s.scale_yi::text                          AS scale_yi,
       s.scale_date::date::text                  AS scale_date
FROM fund_nav n
LEFT JOIN fund_basic b USING (code)
LEFT JOIN fund_scale s USING (code)
GROUP BY n.code, b.name, b.fund_type, b.delisted, s.scale_yi, s.scale_date
"""


def load_input_fingerprints(conn) -> dict[str, tuple]:
    """每基金回测输入指纹（元组，逐位可比）：nav 聚合 + basic + scale。
    只读，不落库；落库由 dca_store.replace_fingerprints 完成。"""
    out: dict[str, tuple] = {}
    with conn.cursor() as cur:
        cur.execute(_FP_SQL)
        for (code, nav_count, min_date, max_date, s_unit, s_accum, s_pct,
             name, fund_type, delisted, scale_yi, scale_date) in cur.fetchall():
            out[str(code)] = (int(nav_count), min_date, max_date,
                              s_unit, s_accum, s_pct,
                              name, fund_type,
                              None if delisted is None else bool(delisted),
                              scale_yi, scale_date)
    return out


def compute_dirty(cur_fps: dict[str, tuple], cur_engine: str,
                  prev_fps: dict[str, tuple] | None,
                  prev_engine: str | None) -> tuple[set[str], set[str]]:
    """脏集合推导（纯函数）：引擎版本变化或上次指纹缺失（首跑/表被清）→
    全量（dirty=全部，gone=∅）；否则指纹变化的基金 + 新基金为脏，消失的
    基金单列 gone（结果表清行用）。指纹值必须是同构元组（两路加载都已
    规范化为 tuple）。"""
    if not prev_fps or prev_engine != cur_engine:
        return set(cur_fps), set()
    dirty = {c for c, fp in cur_fps.items() if prev_fps.get(c) != fp}
    gone = set(prev_fps) - set(cur_fps)
    return dirty, gone


# ===== 单机并行重算（2026-11-24）：脏基金按基金分片 → 进程池动态负载均衡 =====
# 块小（缺省 250 只 ≈ 5 方法 ~3.5 分钟）+ 池按空闲领取下一块 → 历史长短
# 不同的基金天然均衡，无需预排序。worker 自开 PG 连接只加载自己分片的
# 净值（IO 随分片摊掉，父进程不再全量加载）。

def _chunk_codes(codes: list[str], size: int) -> list[list[str]]:
    """基金分片（保持顺序；负载均衡由池的空闲领取语义保证）。"""
    if size <= 0:
        size = 250
    return [list(codes[i:i + size]) for i in range(0, len(codes), size)]


def _chunk_size() -> int:
    """分片大小：BACKTEST_CHUNK_SIZE env 覆盖，缺省 250 只（NAS 内存吃紧
    时可调小，如 100，配合降 worker）。"""
    raw = os.environ.get("BACKTEST_CHUNK_SIZE", "")
    return int(raw) if raw.isdigit() and int(raw) >= 1 else 250


def _worker_count() -> int:
    """worker 进程数：BACKTEST_WORKERS env 覆盖；缺省 min(4, cpu)——NAS
    4 核 8GB 的安全缺省，本机手动全量可设 8~12。=1 串行内联（不拉池，
    单测亦走此路）。"""
    raw = os.environ.get("BACKTEST_WORKERS", "")
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return max(1, min(4, os.cpu_count() or 1))


def _run_chunk_tasks(args_list: list[tuple], workers: int,
                     on_done=None) -> list:
    """分片派发缝：workers≤1 或只有一块 → 串行内联（退化路径/单测）；
    否则 spawn 进程池。worker 异常原样抛回（调度器记 aborted，与顺序版
    一致）。on_done：每块完成回调（传完成块的 args 下标；2026-11-25 十轮
    基金级进度回传缝——闭包仅在本进程内使用不跨 pickle，串行/池两路同
    语义，池路按 as_completed 逐块回调、结果顺序仍与输入一致）。"""
    if workers <= 1 or len(args_list) <= 1:
        results = []
        for i, a in enumerate(args_list):
            results.append(_backtest_chunk_worker(*a))
            if on_done:
                on_done(i)
        return results
    import concurrent.futures
    import multiprocessing
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers,
                                                mp_context=ctx) as pool:
        futures = {pool.submit(_backtest_chunk_worker, *a): i
                   for i, a in enumerate(args_list)}
        results: list = [None] * len(args_list)
        for fut in concurrent.futures.as_completed(futures):
            i = futures[fut]
            results[i] = fut.result()   # 异常原样抛回（原 map 同语义）
            if on_done:
                on_done(i)
        return results


# ===== 分布式派发（2026-12-02）：分片派发缝的队列分支 =====
# BACKTEST_DISTRIBUTED=1 时分片任务经 backtest_chunk_queue 派发：本地进程池
# 子进程转为队列兜底消费者，各设备分布式 worker（app/distributed_worker.py）
# 认领同一队列分摊计算；结果行写 UNLOGGED 暂存表由调用方 merge_*_stg 服务
# 端合并。队列/暂存/门控/重派的存储语义见 app/dca_distributed.py 模块文档。
# 开关关闭时本节代码不参与任何路径（既有本地行为逐字节保持）。

_DISTRIBUTED_POLL_SECONDS = 3.0    # 协调者监督轮询间隔
_HEARTBEAT_SECONDS = 30.0          # 消费者心跳间隔（< stale_seconds 一档）
_POLL_TOLERANCE = int(os.environ.get(
    "BACKTEST_POLL_TOLERANCE", "150") or 150)   # 监督轮询连续失败容忍次数
# （150 × 3s ≈ 7.5 分钟：跨越网络抖动窗口；心跳失败导致失联块由过期重派
#  接手，恢复后消费者重新认领，整场不因瞬断废弃）


def _distributed_enabled() -> bool:
    """分布式派发开关（env 直读——本模块不可模块级导入 dca_distributed，
    它反向导入本模块；与 dca_distributed.distributed_enabled 同判据）。"""
    return os.environ.get("BACKTEST_DISTRIBUTED", "") == "1"


def run_chunk_and_store(dsn: str, chunk: dict, worker_id: str) -> None:
    """消费单块：纯计算核心 + 暂存写入 + 标完成（本地消费者与远程
    distributed_worker 共用此入口，行为逐位一致）。chunk 为认领返回 dict。"""
    from . import dca_distributed
    tp_rows, tp_rounds, timing_rows, risk_rows = _backtest_chunk_core(
        dsn, list(chunk["codes"]), chunk["min_span_days"], chunk["cutoff_iso"],
        chunk["computed_at_iso"], chunk["end_ts_iso"],
        tuple(chunk["methods"]))
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        dca_distributed.store_chunk_and_done(
            conn, chunk["run_key"], chunk["id"], worker_id,
            tp_rows, tp_rounds, timing_rows, risk_rows)


def _local_queue_consumer(dsn: str, engine: str,
                          poll_seconds: float = 2.0) -> int:
    """本地兜底消费者（spawn 池子进程内常驻循环）：领块→算→写暂存→标完成，
    直到本引擎的队列彻底清空（queued=0 且 running=0）——远程 worker 全下线
    时由本地独立跑完整个 run（兜底＝本地路径行为）。返回完成块数。

    心跳：计算阻塞数十分钟，后台线程每 30s 续 claimed_at（短连接自提交），
    失败静默（失联兜底＝协调者过期重派）。块计算异常落 failed 状态转下一
    块（终败与否由协调者按 attempts 上限判定，与本地路径「异常抛回中止」
    不同——分布式下坏块不应拖死整场，终败统一由监督循环裁决）。"""
    import threading
    import time as _time
    from . import dca_distributed
    worker_id = f"local:{os.getpid()}"
    done_count = 0
    while True:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            chunk = dca_distributed.claim_chunk(conn, worker_id, engine)
            if chunk is None:
                summary = dca_distributed.queue_summary(conn, engine=engine)
                if (summary.get("queued", (0, 0))[0] == 0
                        and summary.get("running", (0, 0))[0] == 0):
                    return done_count      # 本 run 队列清空，退出让池收尾
                # 队列非空但本消费者没领到（剩余块正被远端 worker 计算中）：
                # 等待重派/远端完成后再领——**必须 continue，穿透下去会拿
                # chunk=None 进计算（2026-12-02 五轮金丝雀终点线炸场根因：
                # 58/58 全算完却在合并前被此 TypeError 废弃整场）**
                _time.sleep(poll_seconds)
                continue
        hb_chunk_id = chunk["id"]          # 心跳闭包捕获定值（防 chunk 重绑定竞态）
        stop_hb = threading.Event()

        def _heartbeat() -> None:
            while not stop_hb.wait(_HEARTBEAT_SECONDS):
                try:
                    with psycopg.connect(dsn,
                                         connect_timeout=10) as hb_conn:
                        dca_distributed.heartbeat_chunk(hb_conn, hb_chunk_id,
                                                        worker_id)
                except Exception:          # noqa: BLE001 —— 心跳失败不中断
                    pass                   # 计算（过期重派兜底）

        hb_thread = threading.Thread(target=_heartbeat, daemon=True)
        hb_thread.start()
        try:
            run_chunk_and_store(dsn, chunk, worker_id)
            done_count += 1
        except dca_distributed.ChunkLostError as exc:
            print(f"[consumer {worker_id}] {exc}", flush=True)
        except Exception as exc:           # noqa: BLE001 —— 块失败落状态
            print(f"[consumer {worker_id}] chunk {chunk['seq']} 失败: "
                  f"{type(exc).__name__}: {str(exc)[:200]}", flush=True)
            try:
                with psycopg.connect(dsn, connect_timeout=10) as fail_conn:
                    dca_distributed.mark_chunk_failed(
                        fail_conn, chunk["id"], worker_id, chunk["attempts"],
                        f"{type(exc).__name__}: {exc}")
            except Exception:              # noqa: BLE001 —— 落状态失败不吞
                pass                       # 原始失败（过期重派会再裁决）
        finally:
            stop_hb.set()
        _time.sleep(0)                     # 让出 GIL（心跳线程收尾）


def _run_chunk_tasks_distributed(run_key: str, args_list: list[tuple],
                                 workers: int, *, total_funds: int,
                                 progress=None, log=print) -> dict:
    """分片派发缝·分布式分支：入队 → 本地消费者兜底 + 远程 worker 分摊 →
    监督循环（过期重派 / 基金级进度 / 终败裁决）。全部块完成后返回
    {"chunks": n}——行在暂存表，调用方经 dca_distributed.stg_stats 取数并
    merge_*_stg 合并。任何块终败（重派超限）→ 取消余块并抛 RuntimeError
    （调用方记 aborted、不合并，次晚重算——同本地路径失败语义）。"""
    import concurrent.futures
    import multiprocessing
    import time as _time
    from . import dca_distributed

    dsn = args_list[0][0]
    engine = engine_version(int(args_list[0][2]))
    queue_rows = dca_distributed.rows_from_args(run_key, args_list, engine)
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        dca_distributed.begin_run(conn, run_key)
        dca_distributed.enqueue_chunks(conn, run_key, queue_rows)
        conn.commit()
    total_chunks = len(args_list)
    log(f"[分布式] {run_key}: 入队 {total_chunks} 块 × {total_funds:,} 只 / "
        f"engine={engine} / 本地兜底消费者 {workers}")
    futures = []
    pool = None
    consumer_thread = None
    if workers <= 1:
        # workers≤1 免池开销：消费者放后台线程（并发语义与池路一致——
        # 监督循环必须同时活着做过期重派，串行内联会让失联块无人重派）；
        # 离线单测亦走此路（spawn 子进程不继承 monkeypatch）
        fut = concurrent.futures.Future()

        def _run_inline() -> None:
            try:
                fut.set_result(_local_queue_consumer(dsn, engine))
            except BaseException as exc:       # noqa: BLE001 —— 原样转 result
                fut.set_exception(exc)

        consumer_thread = threading.Thread(target=_run_inline, daemon=True)
        consumer_thread.start()
        futures.append(fut)
    else:
        ctx = multiprocessing.get_context("spawn")
        pool = concurrent.futures.ProcessPoolExecutor(
            max_workers=workers, mp_context=ctx)
        futures = [pool.submit(_local_queue_consumer, dsn, engine)
                   for _ in range(workers)]
    try:
        reported = -1
        poll_fails = 0                    # 监督轮询连续失败计数（瞬态容错）
        while True:
            _time.sleep(_DISTRIBUTED_POLL_SECONDS)
            try:
                with psycopg.connect(dsn, connect_timeout=10) as conn:
                    re = dca_distributed.requeue_stale(conn, run_key)
                    conn.commit()
                    summary = dca_distributed.queue_summary(
                        conn, run_key=run_key)
                    conn.commit()
            except psycopg.Error as exc:
                # 监督轮询瞬态容错（2026-12-02 四轮金丝雀教训：ZeroTier
                # 网络抖动期间 supervisor 自己崩掉 = 整场废弃 + 僵尸运行行；
                # 心跳同时段也在失败 → 恢复后过期重派自动接手，容忍窗口
                # BACKTEST_POLL_TOLERANCE 次连续失败，缺省 ~7.5 分钟）
                poll_fails += 1
                if poll_fails > _POLL_TOLERANCE:
                    raise
                log(f"[分布式] {run_key}: 监督轮询第 {poll_fails} 次失败"
                    f"（容忍窗口内重试）: {type(exc).__name__}: "
                    f"{str(exc)[:120]}")
                continue
            poll_fails = 0
            done = summary.get("done", (0, 0))
            queued = summary.get("queued", (0, 0))[0]
            running = summary.get("running", (0, 0))[0]
            failed = summary.get("failed", (0, 0))[0]
            if re["requeued"] or re["failed"]:
                log(f"[分布式] {run_key}: 过期重派 {re['requeued']} 块 / "
                    f"终败 {re['failed']} 块")
            if progress and done[1] != reported:
                progress(done[1], total_funds)   # 基金级进度（同本地通道）
                reported = done[1]
            if failed:
                with psycopg.connect(dsn, connect_timeout=10) as conn:
                    dca_distributed.cancel_run(conn, run_key)
                    conn.commit()
                raise RuntimeError(
                    f"分布式分块终败 {failed} 块（重派超限），本方法不合并："
                    f"run_key={run_key}")
            if done[0] >= total_chunks:
                break
            if queued == 0 and running == 0 and done[0] < total_chunks:
                # 防御：不该发生（canceled 只出自终败/停机分支）——出现即
                # 中止而不是挂死监督循环
                with psycopg.connect(dsn, connect_timeout=10) as conn:
                    dca_distributed.cancel_run(conn, run_key)
                    conn.commit()
                raise RuntimeError(
                    f"队列 done({done[0]})<total({total_chunks}) 但无 "
                    f"queued/running 块，疑似外部干预：run_key={run_key}")
        done_local = 0
        for fut in futures:                # 消费者在队列清空后自行退出
            done_local += fut.result()     # 异常原样抛回（同本地池语义）
    finally:
        if pool is not None:
            pool.shutdown(wait=True)       # 消费者见队列清空自退出（含异常路径）
    log(f"[分布式] {run_key}: 全部 {total_chunks} 块完成（本地消费者 "
        f"{done_local} 块 / 远程 worker {total_chunks - done_local} 块）")
    return {"chunks": total_chunks, "done_local": done_local}


def _backtest_chunk_worker(dsn: str, codes, min_span_days: int,
                           cutoff_iso: str | None, computed_at_iso: str | None,
                           end_ts_iso: str | None,
                           methods: tuple = DCA_METHODS) -> tuple[
        list[dict], list[tuple], list[dict], list[tuple],
        list[tuple], list[tuple]]:
    """并行分片 worker（模块级函数可被 spawn pickle，教训②）——本地进程池
    路径入口，委托 _backtest_chunk_core（2026-12-02 拆分：核心与分布式
    消费者 run_chunk_and_store 共用，行为逐位一致）。"""
    return _backtest_chunk_core(dsn, codes, min_span_days, cutoff_iso,
                                computed_at_iso, end_ts_iso, methods)


def _backtest_chunk_core(dsn: str, codes, min_span_days: int,
                         cutoff_iso: str | None, computed_at_iso: str | None,
                         end_ts_iso: str | None,
                         methods: tuple = DCA_METHODS) -> tuple[
        list[dict], list[tuple], list[dict], list[tuple]]:
    """纯计算核心：自加载本块 basic/scale/nav → methods（缺省全部定投方式；
    单策略全量运行传单方法元组）× 8 阈值全算（end_ts 必须用父进程下发的
    全局值——缺省会取本块 nav 的最大净值日，各块窗口右端漂移）→ 时机/风险
    行（按 cutoff 门控 alive）。返回 (tp_rows, tp_rounds, timing_rows,
    risk_rows)；alive 交由父进程统一重盖（2026-11-26 二十二轮：旧口径行
    派生随旧表退役删除）。"""
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        basic = _load_basic(conn, list(codes))
        scale_map = _load_scale(conn, list(codes))
        nav = _load_nav(conn, list(codes))
    end_ts = pd.Timestamp(end_ts_iso) if end_ts_iso else None
    thresholds = TP_THRESHOLDS
    tp_rows: list[dict] = []
    tp_rounds: list[tuple] = []
    for method in methods:
        m_rows, m_rounds = run_backtest_tp(nav, basic, scale_map, thresholds,
                                           end_ts=end_ts, method=method,
                                           log=print,
                                           min_span_days=min_span_days)
        tp_rows.extend(m_rows)
        tp_rounds.extend(m_rounds)
        print(f"[chunk {codes[0]}~{codes[-1]}] {method} 完成 "
              f"{len(m_rows):,} 行", flush=True)
    cutoff = pd.Timestamp(cutoff_iso) if cutoff_iso else None
    alive_by_code = {}
    for r in tp_rows:
        alive_by_code.setdefault(r["code"], True)
        r["alive"] = bool(cutoff is not None and r["full_end"]
                          and pd.Timestamp(r["full_end"]) >= cutoff)
        alive_by_code[r["code"]] = r["alive"]
    timing_rows, risk_rows = _timing_risk_rows(nav, alive_by_code,
                                               computed_at_iso)
    # 本块算完即释放净值（worker 进程会被池复用跑下一块）
    del nav, basic, scale_map
    gc.collect()
    return tp_rows, tp_rounds, timing_rows, risk_rows


def run_full_backtest_tp_dirty(dsn: str, *, log=print,
                               progress=None,
                               cur_fps: dict[str, tuple] | None = None
                               ) -> tuple[
        list[dict], list[tuple], list[dict], list[tuple], list[tuple],
        list[tuple], dict, dict[str, tuple]]:
    """日更全量回测（脏检测版）：逐基金比对输入指纹，只重算"净值或基础
    信息有变"的基金，其余复用库中上次结果行；引擎版本变化（含设置页口径
    变更）或首跑自动退化为全量；BACKTEST_FORCE_FULL=1 强制全量。

    progress：基金级进度回调（2026-11-25 十轮）——dirty 集算出后先报
    (0, 需重算总数)，此后每块完成报 (累计基金数, 总数)；分母=本次需要
    回测的基金数（dirty 集，含强制全量的全市场）。调度器传
    functools.partial(task_runtime.write_progress, dsn, task_id) 跨 spawn
    池落库 task_runtime.progress。

    cur_fps：调用方预计算的全市场指纹（2026-11-26 二十轮——日更 job 为
    分支判定/收尾落库已先做过 ~10 分钟全市场 GROUP BY 聚合，传入复用，
    避免同一夜晚重复聚合两次；None（缺省）引擎内部计算，既有调用方
    （脚本/旧测试）零改动。

    返回 (tp_rows, tp_rounds, timing_rows, risk_rows,
    stats, fingerprints)——结果行只含 dirty 基金；stats 增补
    engine/dirty_count/skipped_count/gone_count/full_run/dirty/gone 键；
    fingerprints 为本轮全市场指纹（调用方经
    dca_store.replace_fingerprints 落库）。合并导入（按 code 范围替换 +
    alive 全表刷新 + 时机死行清理 + 分位回填）由调用方用 dca_store.merge_*
    在单事务内完成；纯 CPU，调用方放子进程跑。"""
    from . import dca_store          # 惰性导入：引擎不依赖存储的依赖方向
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        if cur_fps is None:
            cur_fps = load_input_fingerprints(conn)
        prev_fps, prev_engine = dca_store.load_fingerprints(conn)
        # 运作期限下限随设置页（与 run_full_backtest_tp 同款读取与回退）：
        # DB 值不进代码常量哈希，须作为 extra 纳入版本串
        try:
            min_span_days = settings_store.get_min_span_days(
                conn, default=MIN_SPAN_DAYS)
        except Exception as exc:
            log(f"  设置表读取失败，回退运作期限下限 {MIN_SPAN_DAYS} 天：{exc}")
            min_span_days = MIN_SPAN_DAYS
    engine = engine_version(min_span_days)
    if os.environ.get("BACKTEST_FORCE_FULL") == "1":
        prev_fps, prev_engine = None, None
        log("BACKTEST_FORCE_FULL=1，强制全量重算")
    dirty, gone = compute_dirty(cur_fps, engine, prev_fps, prev_engine)
    # 回测宇宙排除（十四轮）：指纹即可判定（fund_type + 全史窗口），无需
    # 加载明细；被排除基金的历史行由「版本变化→全量→merge 全删重插」自动
    # 清理（规则变化必 bump 版本 → 必走全量），无需专门清理机制
    excluded = {code for code, fp in cur_fps.items()
                if fund_excluded(fp[7],
                                 pd.Timestamp(fp[1]) if fp[1] else None,
                                 pd.Timestamp(fp[2]) if fp[2] else None,
                                 min_span_days)}
    log(f"回测宇宙：全市场 {len(cur_fps):,} 只，权益类且窗口 ≥ "
        f"{min_span_days} 天 {len(cur_fps) - len(excluded):,} 只（排除 "
        f"{len(excluded):,} 只）")
    # 全局窗口末日 = 全市场 max(末次净值日)（nav_count≥2 的基金——单行基金
    # 不产生结果行，排除以与旧口径 all_end=max(full_end) 逐位一致）
    all_end = max((fp[2] for fp in cur_fps.values() if fp[2] and fp[0] >= 2),
                  default=None)
    total = len(cur_fps)
    thresholds = TP_THRESHOLDS
    stats = {"fund_count": 0, "round_count": 0, "tp_round_count": 0,
             "timing_count": 0, "risk_count": 0,
             "thresholds": [float(t) for t in thresholds],
             "methods": list(DCA_METHODS),
             "window_end": str(all_end) if all_end else None,
             "engine": engine, "dirty_count": len(dirty),
             "skipped_count": total - len(dirty), "gone_count": len(gone),
             "universe_count": total - len(excluded),
             "excluded_count": len(excluded),
             "full_run": not prev_fps or prev_engine != engine,
             "dirty": sorted(dirty), "gone": sorted(gone)}

    if not dirty:
        # 周末/节假日快路径：无任何输入变化，零计算——alive 刷新/时机时间戳/
        # 分位回填/meta 由调用方的 merge_* 集合 SQL 完成
        log(f"指纹无变化：基金 {total:,} 只全部跳过重算"
            f"（清理 gone {len(gone):,} 只），仅刷新派生列")
        stats["fund_count"] = total
        return [], [], [], [], stats, cur_fps

    codes_dirty = sorted(dirty - excluded)   # 排除基金不进分片/分母（十五轮）；
    # stats["dirty"] 仍含它们——merge 按 code 范围 DELETE 清历史行
    log(f"脏检测：基金 {total:,} 只，重算 {len(dirty):,} 只 / 跳过 "
        f"{total - len(dirty):,} 只（清理 gone {len(gone):,} 只），引擎 {engine}")
    # 两个全局锚点由父进程从指纹派生后下发 worker（分片后不能各自取局部
    # max）：end_ts=全市场 max 净值日（含单行基金，与全量 nav.max() 逐位
    # 一致——最新净值日基金必然有新指纹=必然在重算集内）；computed_at/
    # all_end=按 nav_count≥2 过滤（单行基金无结果行，同旧口径）；cutoff=
    # alive 45 天窗口
    end_ts = max((fp[2] for fp in cur_fps.values() if fp[2]), default=None)
    computed_at = str(all_end)[:10] if all_end else None
    cutoff_iso = (str((pd.Timestamp(all_end)
                       - pd.Timedelta(days=_ALIVE_WINDOW_DAYS)).date())
                  if all_end else None)
    chunks = _chunk_codes(codes_dirty, _chunk_size())
    workers = min(_worker_count(), len(chunks)) or 1
    log(f"并行重算：{len(chunks)} 块 × ≤{_chunk_size()} 只 / {workers} worker")
    args = [(dsn, tuple(c), min_span_days, cutoff_iso, computed_at,
             str(end_ts) if end_ts else None) for c in chunks]
    if _distributed_enabled() and len(args) > 1:
        # 分布式派发（2026-12-02）：脏路径块携带全部方式（每基金净值整夜
        # 只加载一次），行写暂存，调度器走 merge_*_stg 合并分支。
        from . import dca_distributed
        run_key = f"dirty-{uuid.uuid4().hex[:8]}"
        if progress:
            progress(0, len(codes_dirty))
        _run_chunk_tasks_distributed(run_key, args, workers,
                                     total_funds=len(codes_dirty),
                                     progress=progress, log=log)
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            stg = dca_distributed.stg_stats(conn, run_key)
            conn.commit()
        stats.update({"fund_count": total, "tp_round_count": stg["rounds"],
                      "timing_count": stg["timing"], "risk_count": stg["risk"],
                      "workers": workers, "chunks": len(chunks),
                      "distributed": True, "run_key": run_key})
        log(f"重算完成（分布式）：{len(dirty):,} 只 / {workers} 本地兜底 + "
            f"远程 worker × {len(chunks)} 块 / 多阈值轮次 {stg['rounds']:,} 行 / "
            f"时机行 {stg['timing']:,} / 风险行 {stg['risk']:,}，"
            f"窗口截至 {all_end}")
        return ([], [], [], [], stats, cur_fps)
    # 基金级进度（2026-11-25 十轮）：先报 (0, 重算总数)，每块完成累加；
    # on_done 闭包仅在本进程内使用（外层池只 pickle worker fn+args），分母
    # =本次需要回测的基金数
    on_done = None
    if progress:
        dirty_total = len(codes_dirty)
        progress(0, dirty_total)
        sizes = [len(c) for c in chunks]
        done = {"n": 0}

        def on_done(idx):
            done["n"] += sizes[idx]
            progress(done["n"], dirty_total)
    results = (_run_chunk_tasks(args, workers, on_done=on_done)
               if on_done else _run_chunk_tasks(args, workers))
    tp_rows: list[dict] = []
    tp_rounds: list[tuple] = []
    timing_rows: list[tuple] = []
    risk_rows: list[tuple] = []
    for c_tp, c_tp_rounds, c_timing, c_risk in results:
        tp_rows.extend(c_tp)
        tp_rounds.extend(c_tp_rounds)
        timing_rows.extend(c_timing)
        risk_rows.extend(c_risk)
    # alive 统一重盖（worker 已按同谓词标过，父进程再盖一次保证与顺序版
    # 逐位一致；跳过基金的 alive 由 merge 后的全表刷新 SQL 统一翻转）
    cutoff = (pd.Timestamp(all_end) - pd.Timedelta(days=_ALIVE_WINDOW_DAYS)) \
        if all_end else None
    alive_by_code = {}
    for r in tp_rows:
        alive_by_code.setdefault(r["code"], True)
        r["alive"] = bool(cutoff and r["full_end"]
                          and pd.Timestamp(r["full_end"]) >= cutoff)
        alive_by_code[r["code"]] = r["alive"]
    stats.update({"fund_count": total, "tp_round_count": len(tp_rounds),
                  "timing_count": len(timing_rows),
                  "risk_count": len(risk_rows),
                  "workers": workers, "chunks": len(chunks)})
    log(f"重算完成：{len(dirty):,} 只 / {workers} worker × {len(chunks)} 块 / "
        f"多阈值轮次 {len(tp_rounds):,} 行 / 时机行 {len(timing_rows):,} / "
        f"风险行 {len(risk_rows):,}，窗口截至 {all_end}")
    return (tp_rows, tp_rounds, timing_rows, risk_rows, stats, cur_fps)


def import_scale_csv(csv_path: str, dsn: str, *, log=print) -> int:
    """fund_scale.csv（code,scale_yi,scale_date）→ fund_scale 表整体替换。

    一次性迁移/季度规模刷新用：scripts/fund_scale_fetch*.py 产出 CSV 后
    执行本命令，日更回测即可从 PG 读规模（后端容器内无 scripts/data）。
    """
    import csv as _csv
    rows = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        for r in _csv.DictReader(f):
            if not r.get("code"):
                continue
            rows.append((r["code"].strip(),
                         float(r["scale_yi"]) if r.get("scale_yi") else None,
                         r.get("scale_date") or None))
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS fund_scale ("
                        "code VARCHAR(10) PRIMARY KEY, scale_yi DOUBLE PRECISION,"
                        " scale_date DATE)")
            cur.execute("DELETE FROM fund_scale")
            cur.executemany("INSERT INTO fund_scale (code, scale_yi, scale_date) "
                            "VALUES (%s, %s, %s::date)", rows)
        conn.commit()
    log(f"fund_scale 导入 {len(rows):,} 行")
    return len(rows)


if __name__ == "__main__":
    import argparse
    import os
    ap = argparse.ArgumentParser(description="定投回测辅助：规模 CSV → PG")
    ap.add_argument("--import-scale", metavar="CSV",
                    help="fund_scale.csv 导入 fund_scale 表（整体替换）")
    ap.add_argument("--dsn", default=os.environ.get(
        "DATABASE_URL",
        "postgresql://honey_money:honey_money@host.docker.internal:5433/honey_money"))
    args = ap.parse_args()
    if args.import_scale:
        import_scale_csv(args.import_scale, args.dsn)
    else:
        ap.print_help()
