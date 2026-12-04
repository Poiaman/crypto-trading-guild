"""Walk-forward da regua do clima.

1) Roda cada trader com clima para cada uma das 27 reguas (2023 -> hoje), em paralelo, exportando as operacoes.
2) Para cada janela de prova de 6 meses (2024-07 em diante), escolhe a regua com mais lucro SO no passado
   (de 2023-01 ate o inicio da janela) e soma o lucro que essa regua teve na janela.
3) Compara: sem clima | regua fixa 50/25/20/0.90 | walk-forward | melhor regua "olhando o futuro" (teto, nao vale).

Uso: python wf_clima.py [--so-analise] [--paralelo 6]
"""
import argparse
import glob
import itertools
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
from freqtrade.data.btanalysis import load_backtest_data

LAB = os.environ.get("LAB", ".")
UD = os.path.join(LAB, "crypto-bot", "user_data")
FT = os.path.join(LAB, ".venv", "Scripts", "freqtrade.exe")
OUT = os.path.join(LAB, "resultados", "wf-clima")
BASE = os.path.join(LAB, "resultados", "bt-historico")
TRADERS = {"agressivo": "DtAgressivoClima", "conservador": "DtConservadorClima"}
REGUAS = [(e, ai, ao, vp) for e, (ai, ao), vp in
          itertools.product([30, 50, 100], [(20, 15), (25, 20), (30, 25)], [0.85, 0.90, 0.95])]
FIXA = (50, 25, 20, 0.90)
JANELAS = [("2024-07-01", "2025-01-01"), ("2025-01-01", "2025-07-01"),
           ("2025-07-01", "2026-01-01"), ("2026-01-01", "2027-01-01")]
INICIO = "2023-01-01"


def nome(r):
    return f"e{r[0]}_a{r[1]}-{r[2]}_v{int(r[3] * 100)}"


def roda(trader, r):
    pasta = os.path.join(OUT, trader, nome(r))
    if glob.glob(os.path.join(pasta, "*.zip")):
        return f"{trader} {nome(r)} ja feito"
    os.makedirs(pasta, exist_ok=True)
    env = dict(os.environ, CLIMA_REGUAS=f"{r[0]},{r[1]},{r[2]},{r[3]}", PYTHONIOENCODING="utf-8")
    cmd = [FT, "backtesting", "--userdir", UD, "--config", os.path.join(UD, "config.json"),
           "--config", os.path.join(UD, "config-futures.json"), "--config", os.path.join(UD, "bots", f"dt-{trader}.json"),
           "--strategy", TRADERS[trader], "--timerange", "20230101-", "--timeframe-detail", "5m",
           "--export", "trades", "--backtest-directory", pasta]
    with open(os.path.join(pasta, "log.txt"), "w", encoding="utf-8") as log:
        rc = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    return f"{trader} {nome(r)} rc={rc}"


def ops(pasta):
    z = sorted(glob.glob(os.path.join(pasta, "*.zip")))
    if not z:
        return None
    t = load_backtest_data(z[-1])
    t["data"] = pd.to_datetime(t["open_date"], utc=True)
    return t


def lucro(t, de, ate):
    m = (t["data"] >= pd.Timestamp(de, tz="UTC")) & (t["data"] < pd.Timestamp(ate, tz="UTC"))
    return t.loc[m, "profit_abs"].sum()


def analisa():
    for trader in TRADERS:
        zb = sorted(glob.glob(os.path.join(BASE, f"{trader}-*.zip")))
        base = load_backtest_data(zb[-1])
        base["data"] = pd.to_datetime(base["open_date"], utc=True)
        todas = {r: ops(os.path.join(OUT, trader, nome(r))) for r in REGUAS}
        todas = {r: t for r, t in todas.items() if t is not None}
        print(f"\n== {trader} ({len(todas)} reguas)")
        print(f"{'janela':<24}{'sem clima':>11}{'fixa 50':>10}{'walk-fwd':>10}  regua escolhida{'':>8}{'teto':>8}")
        tot = {"base": 0, "fixa": 0, "wf": 0, "teto": 0}
        for de, ate in JANELAS:
            passado = {r: lucro(t, INICIO, de) for r, t in todas.items()}
            esc = max(passado, key=passado.get)
            v = {"base": lucro(base, de, ate), "fixa": lucro(todas[FIXA], de, ate),
                 "wf": lucro(todas[esc], de, ate), "teto": max(lucro(t, de, ate) for t in todas.values())}
            for k in tot:
                tot[k] += v[k]
            print(f"{de} a {ate:<11}{v['base']:>+11.1f}{v['fixa']:>+10.1f}{v['wf']:>+10.1f}  {nome(esc):<22}{v['teto']:>+8.1f}")
        print(f"{'TOTAL prova (USDT)':<24}{tot['base']:>+11.1f}{tot['fixa']:>+10.1f}{tot['wf']:>+10.1f}{'':<24}{tot['teto']:>+8.1f}")
        # estabilidade: quantas reguas batem o "sem clima" na prova inteira
        prova = {r: lucro(t, JANELAS[0][0], JANELAS[-1][1]) for r, t in todas.items()}
        b = lucro(base, JANELAS[0][0], JANELAS[-1][1])
        print(f"reguas que batem 'sem clima' na prova: {sum(v > b for v in prova.values())}/{len(prova)} "
              f"| pior {min(prova.values()):+.1f} | mediana {pd.Series(prova).median():+.1f} | melhor {max(prova.values()):+.1f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--so-analise", action="store_true")
    ap.add_argument("--paralelo", type=int, default=6)
    a = ap.parse_args()
    if not a.so_analise:
        tarefas = [(t, r) for t in TRADERS for r in REGUAS]
        with ThreadPoolExecutor(a.paralelo) as ex:
            for msg in ex.map(lambda x: roda(*x), tarefas):
                print(msg, flush=True)
    analisa()


if __name__ == "__main__":
    main()
