"""Futures are sized so P&L at the two targets is about equal AT EXPIRY (user's aim), not today."""
from app.engine.portfolio import Leg, Params, options_pnl
from app.engine.hedge import pdf_balance_qty


def _legs():
    # bull form like the AMD screenshot: debit call spread x2, credit put spread x4, high IV, 8 days
    iv = 1.0
    return [Leg("C", 447.5, 200, 20.0, iv), Leg("C", 482.5, -200, 8.0, iv),
            Leg("P", 400.0, 400, 6.0, iv), Leg("P", 412.5, -400, 9.0, iv)]


def test_expiry_balance_equalises_expiry_pnl():
    S, T, up_t, dn_t = 445.25, 8 / 365, 482.5, 412.5
    p = Params(hedge_factor=1.0, hedge_balance="expiry_exact")
    q = pdf_balance_qty(_legs(), S, up_t, dn_t, T, p)["pdf_qty"]
    up = options_pnl(_legs(), up_t, 0, p) + q * (up_t - S)
    dn = options_pnl(_legs(), dn_t, 0, p) + q * (dn_t - S)
    assert abs(up - dn) < 1e-6


def test_today_rule_still_available_and_differs():
    S, T, up_t, dn_t = 445.25, 8 / 365, 482.5, 412.5
    qe = pdf_balance_qty(_legs(), S, up_t, dn_t, T, Params(hedge_factor=1.0, hedge_balance="expiry_exact"))["pdf_qty"]
    qt = pdf_balance_qty(_legs(), S, up_t, dn_t, T, Params(hedge_factor=1.0, hedge_balance="today"))["pdf_qty"]
    assert abs(qe - qt) > 1


def test_default_expiry_within_tolerance_and_today_improved():
    S, T, up_t, dn_t = 445.25, 8 / 365, 482.5, 412.5
    d = pdf_balance_qty(_legs(), S, up_t, dn_t, T, Params(hedge_factor=1.0))
    x = pdf_balance_qty(_legs(), S, up_t, dn_t, T, Params(hedge_factor=1.0, hedge_balance="expiry_exact"))
    gap = abs(d["net_up_expiry"] - d["net_down_expiry"]) / max(abs(d["net_up_expiry"]), abs(d["net_down_expiry"]))
    assert gap <= 0.15 + 1e-9                                           # expiry still about equal
    assert min(d["net_up_today"], d["net_down_today"]) >= min(x["net_up_today"], x["net_down_today"])  # today no worse
