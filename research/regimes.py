"""Diagnostico de regimes: classifica cada dia do BTC (Alta, Baixa, Lateral, Caos) e mede
como cada trader se saiu em cada regime.

Sem espiar o futuro: o regime de um dia usa so dados ate o fechamento do dia anterior.

Uso: python regimes.py <pasta-com-backtests> [--ema 50] [--adx-in 25] [--adx-out 20] [--vol-pct 0.90]
"""
import argparse
import glob
import os
import sys

import numpy as np
import pandas as pd
import talib
from freqtrade.data.btanalysis import load_backtest_data

DATA = os.path.join(os.path.dirname(__file__), "..", "user_data", "data", "binance", "futures")
NOMES = {"alta": "Alta", "baixa": "Baixa", "lateral": "Lateral", "caos": "Caos"}


def btc_diario():
    df = pd.read_feather(os.path.join(DATA, "BTC_USDT_USDT-1h-futures.feather"))
    df = df.set_index("date").sort_index()
    d = df.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return d.dropna()


def classifica(d, ema=50, slope_dias=10, adx_in=25.0, adx_out=20.0, vol_pct=0.90):
    d = d.copy()
    d["ema"] = talib.EMA(d["close"], timeperiod=ema)
    d["slope"] = d["ema"] / d["ema"].shift(slope_dias) - 1
    d["adx"] = talib.ADX(d["high"], d["low"], d["close"], timeperiod=14)
    d["atrp"] = talib.ATR(d["high"], d["low"], d["close"], timeperiod=14) / d["close"]
    d["atrp_rank"] = d["atrp"].rolling(365, min_periods=90).rank(pct=True)

    # tendencia com histerese: entra acima de adx_in, so sai abaixo de adx_out
    tendencia, forte = [], False
    for a in d["adx"]:
        if np.isnan(a):
            forte = False
        elif not forte and a >= adx_in:
            forte = True
        elif forte and a < adx_out:
            forte = False
        tendencia.append(forte)
    d["tendencia"] = tendencia

    sobe = (d["close"] > d["ema"]) & (d["slope"] > 0)
    desce = (d["close"] < d["ema"]) & (d["slope"] < 0)
    reg = np.where(d["atrp_rank"] >= vol_pct, "caos",
          np.where(d["tendencia"] & sobe, "alta",
          np.where(d["tendencia"] & desce, "baixa", "lateral")))
    d["regime_hoje"] = reg
    d["regime"] = d["regime_hoje"].shift(1)  # vale para o dia seguinte
    return d


def resumo_regimes(d, inicio):
    x = d.loc[inicio:].dropna(subset=["regime"])
    trocas = int((x["regime"] != x["regime"].shift()).sum()) - 1
    print(f"\nBTC desde {inicio}: {len(x)} dias, {trocas} trocas de regime "
          f"(duracao media {len(x) / max(trocas, 1):.1f} dias)")
    ret = x["close"].pct_change()
    print(f"{'Regime':<9}{'dias':>6}{'% tempo':>9}{'BTC no regime':>15}")
    for r in ["alta", "baixa", "lateral", "caos"]:
        m = x["regime"] == r
        btc = (1 + ret[m]).prod() - 1
        print(f"{NOMES[r]:<9}{m.sum():>6}{m.mean() * 100:>8.0f}%{btc * 100:>14.1f}%")


def atribui(d, pasta):
    zips = sorted(glob.glob(os.path.join(pasta, "*.zip")))
    if not zips:
        sys.exit(f"nenhum backtest em {pasta}")
    reg = d["regime"].dropna()
    linhas = []
    for z in zips:
        nome = os.path.basename(z).split("-")[0]
        t = load_backtest_data(z)
        t["dia"] = pd.to_datetime(t["open_date"], utc=True).dt.floor("D")
        t["regime"] = t["dia"].map(reg)
        for (r, lado), g in t.dropna(subset=["regime"]).groupby(["regime", "is_short"]):
            ganho = g.loc[g["profit_abs"] > 0, "profit_abs"].sum()
            perda = -g.loc[g["profit_abs"] < 0, "profit_abs"].sum()
            linhas.append({
                "trader": nome, "regime": NOMES[r], "lado": "vendido" if lado else "comprado",
                "ops": len(g), "acerto%": round((g["profit_abs"] > 0).mean() * 100),
                "lucro_usdt": round(g["profit_abs"].sum(), 1),
                "media_%": round(g["profit_ratio"].mean() * 100, 2),
                "fator_lucro": round(ganho / perda, 2) if perda else float("inf"),
            })
    return pd.DataFrame(linhas)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pasta")
    ap.add_argument("--inicio", default="2023-01-01")
    ap.add_argument("--ema", type=int, default=50)
    ap.add_argument("--adx-in", type=float, default=25)
    ap.add_argument("--adx-out", type=float, default=20)
    ap.add_argument("--vol-pct", type=float, default=0.90)
    ap.add_argument("--csv")
    a = ap.parse_args()

    d = classifica(btc_diario(), a.ema, 10, a.adx_in, a.adx_out, a.vol_pct)
    resumo_regimes(d, a.inicio)
    tab = atribui(d, a.pasta)
    pd.set_option("display.width", 200)
    for trader, g in tab.groupby("trader", sort=False):
        print(f"\n== {trader} (total {g['lucro_usdt'].sum():+.1f} USDT)")
        print(g.drop(columns="trader").sort_values(["regime", "lado"]).to_string(index=False))
    if a.csv:
        tab.to_csv(a.csv, index=False)


if __name__ == "__main__":
    main()
