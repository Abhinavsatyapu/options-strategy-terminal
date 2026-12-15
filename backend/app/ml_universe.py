"""Liquid US optionable universe for ML training (strategy outcomes, not price forecasts).

Large, actively traded US stocks/ETFs with deep weekly option chains. The user's 15 backtest tickers are always in the
TRAIN set; a fixed, seeded 20-ticker HOLDOUT is never used for training or model selection, so its scores show how the
models do on a ticker they have never seen.
"""
from __future__ import annotations
import random

USER_TICKERS = ("SNDK", "HOOD", "NBIS", "CRCL", "PLTR", "BE", "MSTR", "AMD", "INTC", "CRWV", "AAPL", "NVDA", "TSLA", "META", "COIN")

LIQUID = (
    # mega caps / tech
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "NFLX", "ORCL", "CRM", "ADBE", "IBM", "CSCO", "DELL",
    # semis
    "AMD", "INTC", "MU", "QCOM", "TXN", "AMAT", "LRCX", "KLAC", "MRVL", "ON", "ARM", "TSM", "ASML", "SMCI", "SNDK",
    # software / internet / growth
    "PLTR", "SHOP", "UBER", "PYPL", "SNOW", "NET", "CRWD", "PANW", "ZS", "DDOG", "MDB", "ROKU", "SNAP", "PINS", "RBLX",
    "DKNG", "AFRM", "UPST", "SOFI", "HOOD", "COIN", "MSTR", "MARA", "RIOT", "NBIS", "CRWV", "CRCL", "BE", "RIVN", "LCID",
    # China ADRs
    "BABA", "PDD", "JD", "NIO",
    # financials
    "JPM", "BAC", "WFC", "C", "GS", "MS",
    # energy / industrials / travel
    "XOM", "CVX", "OXY", "BA", "CAT", "DE", "GE", "CCL", "AAL", "UAL", "DAL",
    # consumer / retail
    "WMT", "COST", "TGT", "HD", "NKE", "SBUX", "MCD", "DIS", "KO", "PEP", "F", "GM",
    # health care / telecom
    "PFE", "MRK", "LLY", "UNH", "JNJ", "ABBV", "CVS", "T", "VZ",
    # ETFs
    "SPY", "QQQ", "IWM", "XLF", "XLE", "SMH", "GLD", "TLT",
)


def split(n_holdout=20, seed=7):
    """(train, holdout): user tickers always train; holdout drawn once with a fixed seed."""
    uni = list(dict.fromkeys(LIQUID))
    pool = sorted(t for t in uni if t not in USER_TICKERS)
    hold = sorted(random.Random(seed).sample(pool, n_holdout))
    train = [t for t in uni if t not in hold]
    return train, hold
