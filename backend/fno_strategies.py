"""
fno_strategies.py — basic option-strategy templates built from a Kotak Neo
chain + positioning analysis (fno_analysis).

Three basic templates:
  Bull Call Spread  — bullish positioning: buy ATM CE, sell CE at/above resistance
  Bear Put Spread   — bearish positioning: buy ATM PE, sell PE at/below support
  Short Strangle    — neutral positioning: sell OTM CE + OTM PE (unlimited risk)

All premiums/legs come straight from the chain snapshot; P/L math is per
point, multiplied by lot size for ₹ values. Deterministic — no AI.
"""
from __future__ import annotations


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _side(row: dict, kind: str) -> dict | None:
    return row.get(kind)


def _ltp(row: dict, kind: str) -> float | None:
    s = _side(row, kind)
    return s.get("ltp") if s else None


def _nearest(strikes: list[float], target: float) -> float:
    return min(strikes, key=lambda k: abs(k - target))


def _step(strikes: list[float]) -> float:
    diffs = [b - a for a, b in zip(strikes, strikes[1:]) if b > a]
    return min(diffs) if diffs else 100.0


def _row(chain: dict, strike: float) -> dict | None:
    for r in chain.get("strikes") or []:
        if r["strike"] == strike:
            return r
    return None


def _fmt(v: float | None) -> str:
    if v is None:
        return "—"
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def _leg(action: str, kind: str, strike: float, ltp: float | None) -> dict:
    return {"action": action, "option": kind, "strike": strike, "ltp": ltp}


def _spread_stats(buy_k: float, sell_k: float, buy_ltp: float | None,
                  sell_ltp: float | None, lot: int | None, put: bool = False) -> dict:
    """Debit-spread P/L (per point and ₹ at lot size)."""
    width = abs(sell_k - buy_k)
    if buy_ltp is None or sell_ltp is None:
        return {"net_points": None, "max_profit_points": None,
                "max_loss_points": width, "breakeven": None}
    debit = buy_ltp - sell_ltp
    be = buy_k - debit if put else buy_k + debit
    return {
        "net_points": round(-debit, 2),                       # negative = debit
        "max_profit_points": round(max(0.0, width - debit), 2),
        "max_loss_points": round(max(0.0, debit), 2),
        "breakeven": round(be, 2),
        **({"net_rupees": round(-debit * lot, 0),
            "max_profit_rupees": round((width - debit) * lot, 0),
            "max_loss_rupees": round(debit * lot, 0)} if lot else {}),
    }


def _strangle_stats(ce_k: float, pe_k: float, ce_ltp: float | None,
                    pe_ltp: float | None, lot: int | None) -> dict:
    if ce_ltp is None or pe_ltp is None:
        return {"net_points": None, "max_profit_points": None,
                "max_loss_points": None, "breakeven": None}
    credit = ce_ltp + pe_ltp
    return {
        "net_points": round(credit, 2),                       # positive = credit
        "max_profit_points": round(credit, 2),
        "max_loss_points": None,                              # unlimited
        "breakeven": round(ce_k + credit, 2),
        "breakevens": [round(ce_k + credit, 2), round(pe_k - credit, 2)],
        **({"net_rupees": round(credit * lot, 0),
            "max_profit_rupees": round(credit * lot, 0)} if lot else {}),
    }


def _pick_spread_strike(strikes: list[float], buy_k: float, step: float,
                        level: float | None, above: bool) -> float | None:
    """Pick the short leg for a spread: within 3 steps of the long strike,
    leaning toward the OI wall (`level`) when it sits inside that window.
    Keeps spreads near-ATM even when the biggest OI wall is far away."""
    cap = buy_k + 3 * step if above else buy_k - 3 * step
    if above:
        cands = [k for k in strikes if buy_k < k <= cap]
    else:
        cands = [k for k in strikes if cap <= k < buy_k]
    if not cands:
        return None
    if level is not None and ((buy_k < level <= cap) if above else (cap <= level < buy_k)):
        return min(cands, key=lambda k: abs(k - level))
    fallback = buy_k + step if above else buy_k - step
    return min(cands, key=lambda k: abs(k - fallback))


def _bull_call_spread(chain: dict, analysis: dict) -> dict | None:
    spot = chain.get("spot") or chain.get("spot_est")
    strikes = sorted(r["strike"] for r in chain["strikes"])
    if spot is None or len(strikes) < 3:
        return None
    step = _step(strikes)
    buy_k = _nearest(strikes, spot)
    res = (analysis.get("resistances") or [{}])[0].get("strike")
    sell_k = _pick_spread_strike(strikes, buy_k, step, res, above=True)
    if sell_k is None:
        return None
    b, s = _row(chain, buy_k), _row(chain, sell_k)
    buy_ltp, sell_ltp = _ltp(b, "ce"), _ltp(s, "ce")
    st = _spread_stats(buy_k, sell_k, buy_ltp, sell_ltp, chain.get("lot_size"))
    sup = (analysis.get("supports") or [{}])[0].get("strike")
    return {
        "name": "Bull Call Spread",
        "view": "Bullish",
        "risk_level": "defined",
        "legs": [_leg("BUY", "CE", buy_k, buy_ltp), _leg("SELL", "CE", sell_k, sell_ltp)],
        **st,
        "rationale": (
            f"Positioning is bullish (score {analysis.get('sentiment_score')}): "
            f"PCR {analysis.get('pcr_oi')}, strongest put OI at {_fmt(sup)} acts as support, "
            f"strongest call OI at {_fmt(res)} caps upside — buy the ATM call and finance "
            "part of it by selling the call at that ceiling."
        ),
        "risk": "Loss limited to net debit if the underlying stays below the long strike.",
    }


def _bear_put_spread(chain: dict, analysis: dict) -> dict | None:
    spot = chain.get("spot") or chain.get("spot_est")
    strikes = sorted(r["strike"] for r in chain["strikes"])
    if spot is None or len(strikes) < 3:
        return None
    step = _step(strikes)
    buy_k = _nearest(strikes, spot)
    sup = (analysis.get("supports") or [{}])[0].get("strike")
    sell_k = _pick_spread_strike(strikes, buy_k, step, sup, above=False)
    if sell_k is None:
        return None
    b, s = _row(chain, buy_k), _row(chain, sell_k)
    buy_ltp, sell_ltp = _ltp(b, "pe"), _ltp(s, "pe")
    st = _spread_stats(buy_k, sell_k, buy_ltp, sell_ltp, chain.get("lot_size"), put=True)
    res = (analysis.get("resistances") or [{}])[0].get("strike")
    return {
        "name": "Bear Put Spread",
        "view": "Bearish",
        "risk_level": "defined",
        "legs": [_leg("BUY", "PE", buy_k, buy_ltp), _leg("SELL", "PE", sell_k, sell_ltp)],
        **st,
        "rationale": (
            f"Positioning is bearish (score {analysis.get('sentiment_score')}): "
            f"PCR {analysis.get('pcr_oi')}, strongest call OI at {_fmt(res)} acts as resistance, "
            f"max pain at {_fmt(analysis.get('max_pain'))} sits below spot — buy the ATM put and "
            "offset cost by selling the put at the OI support level."
        ),
        "risk": "Loss limited to net debit if the underlying stays above the long strike.",
    }


def _short_strangle(chain: dict, analysis: dict) -> dict | None:
    spot = chain.get("spot") or chain.get("spot_est")
    strikes = sorted(r["strike"] for r in chain["strikes"])
    if spot is None or len(strikes) < 3:
        return None
    step = _step(strikes)
    res = (analysis.get("resistances") or [{}])[0].get("strike") or (spot + 2 * step)
    sup = (analysis.get("supports") or [{}])[0].get("strike") or (spot - 2 * step)
    ce_k = min((k for k in strikes if k >= max(spot + step, res)), default=None)
    pe_k = max((k for k in strikes if k <= min(spot - step, sup)), default=None)
    if ce_k is None or pe_k is None or ce_k <= spot or pe_k >= spot:
        return None
    ce_row, pe_row = _row(chain, ce_k), _row(chain, pe_k)
    ce_ltp, pe_ltp = _ltp(ce_row, "ce"), _ltp(pe_row, "pe")
    st = _strangle_stats(ce_k, pe_k, ce_ltp, pe_ltp, chain.get("lot_size"))
    return {
        "name": "Short Strangle",
        "view": "Neutral / range-bound",
        "risk_level": "unlimited",          # flagged — UI styles it
        "legs": [_leg("SELL", "CE", ce_k, ce_ltp), _leg("SELL", "PE", pe_k, pe_ltp)],
        **st,
        "rationale": (
            f"Positioning is balanced (score {analysis.get('sentiment_score')}): max pain at "
            f"{_fmt(analysis.get('max_pain'))} near spot, OI walls at {_fmt(sup)} (puts) and "
            f"{_fmt(res)} (calls) define a range — sell both walls and keep the credit if "
            "spot expires inside."
        ),
        "risk": "UNLIMITED loss on a strong breakout beyond either strike; margin-heavy. "
                "Only for traders who can hedge/monitor intra-week.",
    }


def build_strategies(chain: dict, analysis: dict, risk_profile: str = "balanced") -> list[dict]:
    """All sensible templates for the current positioning, best-fit first."""
    score = analysis.get("sentiment_score") or 0
    out: list[dict] = []

    if score >= 20:
        s = _bull_call_spread(chain, analysis)
        if s:
            out.append(s)
        if score >= 40 and risk_profile == "aggressive":
            # naked long call — highest conviction direction
            spot = chain.get("spot") or chain.get("spot_est")
            r = _row(chain, spot) if spot is not None else None
            ltp = _ltp(r, "ce") if r else None
            if r and ltp is not None:
                lot = chain.get("lot_size")
                out.append({
                    "name": "Long Call (ATM)",
                    "view": "Bullish",
                    "risk_level": "defined",
                    "legs": [_leg("BUY", "CE", spot, ltp)],
                    "net_points": round(-ltp, 2),
                    "max_profit_points": None, "max_loss_points": round(ltp, 2),
                    "breakeven": round(spot + ltp, 2),
                    **({"net_rupees": round(-ltp * lot, 0),
                        "max_loss_rupees": round(ltp * lot, 0)} if lot else {}),
                    "rationale": f"Strong bullish score {score} — outright directional long call at ATM.",
                    "risk": "Premium decays fast; needs a timely move.",
                })
    if score <= -20:
        s = _bear_put_spread(chain, analysis)
        if s:
            out.append(s)
        if score <= -40 and risk_profile == "aggressive":
            spot = chain.get("spot") or chain.get("spot_est")
            r = _row(chain, spot) if spot is not None else None
            ltp = _ltp(r, "pe") if r else None
            if r and ltp is not None:
                lot = chain.get("lot_size")
                out.append({
                    "name": "Long Put (ATM)",
                    "view": "Bearish",
                    "risk_level": "defined",
                    "legs": [_leg("BUY", "PE", spot, ltp)],
                    "net_points": round(-ltp, 2),
                    "max_profit_points": None, "max_loss_points": round(ltp, 2),
                    "breakeven": round(spot - ltp, 2),
                    **({"net_rupees": round(-ltp * lot, 0),
                        "max_loss_rupees": round(ltp * lot, 0)} if lot else {}),
                    "rationale": f"Strong bearish score {score} — outright directional long put at ATM.",
                    "risk": "Premium decays fast; needs a timely move.",
                })
    if -20 < score < 20 and risk_profile != "conservative":
        s = _short_strangle(chain, analysis)
        if s:
            out.append(s)

    return out


def best_strategy(chain: dict, analysis: dict, risk_profile: str = "balanced") -> dict | None:
    cands = build_strategies(chain, analysis, risk_profile)
    return cands[0] if cands else None


def no_setup_note(analysis: dict, risk_profile: str) -> str:
    if risk_profile == "conservative":
        return ("Neutral positioning with a conservative profile — no defined-risk template "
                "fits; wait for directional conviction.")
    return "No template fits the current positioning — check the chain manually."
