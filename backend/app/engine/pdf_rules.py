"""Rules reconstructed from Options_strategy.pdf. See docs/STRATEGY_SPEC.md for evidence and match rates."""

PDF = {
    # ---- CONFIRMED -------------------------------------------------------------
    "credit_to_debit_qty_ratio": {"value": 2.0, "status": "CONFIRMED", "evidence": "70/78 rows; exceptions are typos"},
    "futures_opposite_debit": {"value": True, "status": "CONFIRMED", "evidence": "78/78 rows"},
    "short_strikes_at_targets": {"value": True, "status": "CONFIRMED", "evidence": "short call = S+up, short put = S-dn (median error 0.00)"},
    "net_formula": {"value": "option + futures + total_mm_loss", "status": "CONFIRMED", "evidence": "308/312 cells"},
    "fut_pnl_formula": {"value": "qty x distance", "status": "CONFIRMED", "evidence": "154/156 cells"},
    "apy_formula": {"value": "total_pnl/investment*365/max(days,1)*100", "status": "CONFIRMED", "evidence": "33/38 rows"},
    "hedge_balance_factor": {"value": 0.95, "status": "CONFIRMED (approx.)",
                             "evidence": "FutQty / ((dnT-upT)/(up+dn)): median 0.947, range 0.87-1.15"},
    "credit_finances_debit": {"value": [0.68, 0.98], "status": "CONFIRMED (distribution)",
                              "evidence": "credit received / debit paid: median 0.82, IQR 0.68-0.98 (75 rows)"},
    # ---- INFERRED --------------------------------------------------------------
    "debit_long_strike": {"value": "nearest listed strike to spot (ties -> OTM side)", "status": "INFERRED",
                          "evidence": "median +0.32% OTM, range -2.8%..+2.2%"},
    "credit_width_ratio_range": {"value": [0.33, 1.0], "status": "INFERRED", "evidence": "credit/debit width median 0.60"},
    "target_sigma_range": {"value": [0.6, 1.4], "status": "INFERRED (fallback only)",
                           "evidence": "used only when no listed strike falls inside the PDF distance band"},
    "target_distance_sigma": {"value": {"up": 0.82, "down": 0.73}, "status": "CONFIRMED (distribution)",
                              "evidence": "distance / (ATM IV × S × √T), ATM IV backed out from the sheet's own premiums: up median 0.82σ, down 0.73σ (10th–90th pct 0.6–1.1), 74 rows"},
    "target_distance_band": {"value": {"up": [0.044, 0.091], "down": [0.042, 0.090]}, "status": "CONFIRMED (distribution)",
                             "evidence": "10th-90th percentile of up/down distance as % of price over 78 rows; per-ticker min-max used when the ticker has >=3 rows"},
    "investment_to_fut_notional": {"value": 0.88, "status": "INFERRED", "evidence": "median 0.88 (0.72-1.20)"},
    "basket_distance_pct": {"value": 0.0124, "status": "INFERRED", "evidence": "median 1.24% of price"},
    "fut_rounding_shares": {"value": 5, "status": "INFERRED", "evidence": "most sheet quantities are multiples of 5"},
    "mm_reserve_by_price": {"value": [[100, -30], [200, -50], [1e9, -80]], "status": "INFERRED",
                            "evidence": "sheet uses -30..-150; larger for higher-priced names"},
}


def default_mm_reserve(price: float) -> float:
    for cap, v in PDF["mm_reserve_by_price"]["value"]:
        if price < cap:
            return float(v)
    return -80.0


def nice_basket_distance(price: float) -> float:
    raw = price * PDF["basket_distance_pct"]["value"]
    steps = [0.25, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10, 15, 20, 25, 50]
    return min(steps, key=lambda s: abs(s - raw))


def apy(total_pnl: float, investment: float, days: int) -> float | None:
    if not investment:
        return None
    return total_pnl / investment * 365 / max(days, 1) * 100
