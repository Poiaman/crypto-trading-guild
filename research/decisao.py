"""Os padroes ja apareciam no periodo de decisao (antes da prova)? Mesmo teste de robustez,
mas so com operacoes abertas entre --de e --ate.
Uso: python decisao.py <pasta-com-backtests> --de 2023-01-01 --ate 2024-06-30
"""
import argparse
import itertools

import pandas as pd

import regimes

ap = argparse.ArgumentParser()
ap.add_argument("pasta")
ap.add_argument("--de", default="2023-01-01")
ap.add_argument("--ate", default="2024-06-30")
a = ap.parse_args()

original = regimes.load_backtest_data


def filtrado(z):
    t = original(z)
    d = pd.to_datetime(t["open_date"], utc=True)
    return t[(d >= pd.Timestamp(a.de, tz="UTC")) & (d < pd.Timestamp(a.ate, tz="UTC") + pd.Timedelta(days=1))]


regimes.load_backtest_data = filtrado
base = regimes.btc_diario()
linhas = []
for ema, (ai, ao), vp in itertools.product([30, 50, 100], [(20, 15), (25, 20), (30, 25)], [0.85, 0.90, 0.95]):
    tab = regimes.atribui(regimes.classifica(base, ema, 10, ai, ao, vp), a.pasta)
    for trader, g in tab.groupby("trader"):
        linhas.append({"trader": trader,
                       "caos": -g.loc[g["regime"] == "Caos", "lucro_usdt"].sum(),
                       "short_lat": -g.loc[(g["regime"] == "Lateral") & (g["lado"] == "vendido"), "lucro_usdt"].sum()})
r = pd.DataFrame(linhas)
print(f"Periodo de decisao {a.de} a {a.ate} (27 combinacoes de reguas)")
for trader, g in r.groupby("trader"):
    print(f"  {trader:<12} fora do Caos: melhora em {(g['caos'] > 0).mean() * 100:3.0f}% (mediana {g['caos'].median():+6.1f})"
          f" | sem short na Lateral: melhora em {(g['short_lat'] > 0).mean() * 100:3.0f}% (mediana {g['short_lat'].median():+6.1f})")
