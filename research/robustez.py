"""Robustez do diagnostico: varia as reguas do classificador e mede, para cada trader, quanto
mudaria o resultado se ele (a) nao operasse no Caos e (b) nao vendesse (short) na Lateral.

Se a melhora aparece com quase todas as combinacoes, o padrao e solido; se aparece so com uma, e sorte.
Uso: python robustez.py <pasta-com-backtests>
"""
import itertools
import sys

import pandas as pd

from regimes import atribui, btc_diario, classifica

pasta = sys.argv[1]
base = btc_diario()
linhas = []
for ema, (ai, ao), vp in itertools.product([30, 50, 100], [(20, 15), (25, 20), (30, 25)], [0.85, 0.90, 0.95]):
    tab = atribui(classifica(base, ema, 10, ai, ao, vp), pasta)
    for trader, g in tab.groupby("trader"):
        caos = g.loc[g["regime"] == "Caos", "lucro_usdt"].sum()
        lat_short = g.loc[(g["regime"] == "Lateral") & (g["lado"] == "vendido"), "lucro_usdt"].sum()
        linhas.append({"trader": trader, "ema": ema, "adx": f"{ai}/{ao}", "vol": vp,
                       "total": g["lucro_usdt"].sum(), "ganho_sem_caos": -caos, "ganho_sem_short_lateral": -lat_short})

r = pd.DataFrame(linhas)
print(f"{len(r) // r['trader'].nunique()} combinacoes de reguas por trader\n")
for trader, g in r.groupby("trader"):
    print(f"== {trader} (total atual {g['total'].iloc[0]:+.1f} USDT)")
    for col, nome in [("ganho_sem_caos", "Ficar fora do Caos"), ("ganho_sem_short_lateral", "Sem short na Lateral")]:
        pos = (g[col] > 0).mean() * 100
        print(f"  {nome:<22} melhora em {pos:3.0f}% das combinacoes | ganho mediano {g[col].median():+6.1f} "
              f"| pior {g[col].min():+6.1f} | melhor {g[col].max():+6.1f} USDT")
r.to_csv(sys.argv[2] if len(sys.argv) > 2 else "robustez.csv", index=False)
