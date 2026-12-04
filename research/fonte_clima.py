"""Clima por moeda: o portao deve olhar o BTC, a propria moeda, ou os dois?

Decisao (2023-01 -> 2024-06), nas 27 reguas:
  - Anao/Mago (ja usam clima do BTC): "moeda" ou "ambos" so e aceito se ganhar do "btc" em >= 90% das reguas.
  - Elfo (sem portao hoje): qualquer fonte so e aceita se ganhar do "sem portao" em >= 90% das reguas.
Prova (2024-07 ->): regua padrao, todas as fontes (a escolha ja foi feita antes).

Uso: python fonte_clima.py [--paralelo 6]
"""
import argparse
import glob
import itertools
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

from freqtrade.data.btanalysis import load_backtest_stats

LAB = os.environ.get("LAB", ".")
UD = os.path.join(LAB, "crypto-bot", "user_data")
FT = os.path.join(LAB, ".venv", "Scripts", "freqtrade.exe")
OUT = os.path.join(LAB, "resultados", "fonte-clima")
DECISAO, PROVA = "20230101-20240630", "20240701-"
TRADERS = {  # trader: (sem portao, com portao, referencia atual)
    "conservador": ("DtConservador", "DtConservadorClima", "btc"),
    "moderado": ("DtModerado", "DtModeradoClima", "base"),
    "agressivo": ("DtAgressivo", "DtAgressivoClima", "btc"),
}
FONTES = ["btc", "moeda", "ambos"]
REGUAS = [(e, ai, ao, vp) for e, (ai, ao), vp in
          itertools.product([30, 50, 100], [(20, 15), (25, 20), (30, 25)], [0.85, 0.90, 0.95])]
FIXA = (50, 25, 20, 0.90)


def nome(r):
    return f"e{r[0]}_a{r[1]}-{r[2]}_v{int(r[3] * 100)}"


def roda(trader, fonte, regua, periodo):
    base, clima, _ = TRADERS[trader]
    rot = "base" if fonte == "base" else f"{fonte}_{nome(regua)}"
    pasta = os.path.join(OUT, periodo.replace("-", "_"), trader, rot)
    if glob.glob(os.path.join(pasta, "*.zip")):
        return pasta
    os.makedirs(pasta, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if fonte != "base":
        env.update(CLIMA_FONTE=fonte, CLIMA_REGUAS=",".join(str(x) for x in regua))
    cmd = [FT, "backtesting", "--userdir", UD, "--config", os.path.join(UD, "config.json"),
           "--config", os.path.join(UD, "config-futures.json"), "--config", os.path.join(UD, "bots", f"dt-{trader}.json"),
           "--strategy", base if fonte == "base" else clima, "--timerange", periodo, "--timeframe-detail", "5m",
           "--export", "trades", "--backtest-directory", pasta]
    with open(os.path.join(pasta, "log.txt"), "w", encoding="utf-8") as log:
        subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    return pasta


def stats(pasta):
    z = sorted(glob.glob(os.path.join(pasta, "*.zip")))
    if not z:
        return None
    s = next(iter(load_backtest_stats(z[-1])["strategy"].values()))
    return {"lucro": s["profit_total"] * 100, "queda": s["max_drawdown_account"] * 100, "ops": s["total_trades"]}


def st(trader, fonte, regua, periodo):
    return stats(roda(trader, fonte, regua, periodo))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paralelo", type=int, default=6)
    a = ap.parse_args()

    tarefas = [(t, "base", None, DECISAO) for t in TRADERS]
    tarefas += [(t, f, r, DECISAO) for t in TRADERS for f in FONTES for r in REGUAS]
    tarefas += [(t, "base", None, PROVA) for t in TRADERS]
    tarefas += [(t, f, FIXA, PROVA) for t in TRADERS for f in FONTES]
    with ThreadPoolExecutor(a.paralelo) as ex:
        list(ex.map(lambda x: roda(*x), tarefas))

    for t, (_, _, ref) in TRADERS.items():
        base = st(t, "base", None, DECISAO)
        res = {f: {r: st(t, f, r, DECISAO) for r in REGUAS} for f in FONTES}
        print(f"\n== {t} | DECISAO | sem portao: {base['lucro']:+.2f}% queda {base['queda']:.2f}% | referencia atual: {ref}")
        for f in FONTES:
            v = [s for s in res[f].values() if s]
            med = sum(s["lucro"] for s in v) / len(v)
            vs_base = sum(s["lucro"] > base["lucro"] for s in v)
            linha = f"   {f:<6} media {med:+6.2f}% | bate sem-portao {vs_base}/{len(v)}"
            if f != "btc":
                vs_btc = sum(res[f][r] and res["btc"][r] and res[f][r]["lucro"] > res["btc"][r]["lucro"] for r in REGUAS)
                linha += f" | bate btc {vs_btc}/{len(REGUAS)}"
            fx = res[f][FIXA]
            linha += f" | regua padrao {fx['lucro']:+6.2f}% queda {fx['queda']:5.2f}%"
            print(linha)
        # decisao
        if ref == "btc":
            ok = [f for f in ("moeda", "ambos") if sum(
                res[f][r]["lucro"] > res["btc"][r]["lucro"] for r in REGUAS if res[f][r] and res["btc"][r]) >= 0.9 * len(REGUAS)]
            escolha = ok[0] if len(ok) == 1 else (max(ok, key=lambda f: res[f][FIXA]["lucro"]) if ok else "btc")
        else:
            ok = [f for f in FONTES if sum(s["lucro"] > base["lucro"] for s in res[f].values() if s) >= 0.9 * len(REGUAS)]
            escolha = max(ok, key=lambda f: res[f][FIXA]["lucro"]) if ok else "base"
        print(f"   ESCOLHA (decidida so no periodo de decisao): {escolha}")

        pb = st(t, "base", None, PROVA)
        print(f"   PROVA  sem portao: {pb['lucro']:+6.2f}% queda {pb['queda']:5.2f}% ops {pb['ops']}")
        for f in FONTES:
            s = st(t, f, FIXA, PROVA)
            marca = "  <== escolhida" if f == escolha else ""
            print(f"   PROVA  {f:<10}: {s['lucro']:+6.2f}% queda {s['queda']:5.2f}% ops {s['ops']}{marca}")


if __name__ == "__main__":
    main()
