"""Tatica de reversao na Lateral: escolhe os ajustes SO no periodo de decisao e prova depois.

1) Para cada trader, roda a versao sem reversao (referencia) e 36 combinacoes de ajustes no periodo de decisao.
2) Escolhe a combinacao com mais lucro cuja pior queda nao passe de 1,2x a da referencia.
3) Roda referencia e escolhida no periodo de prova.

Uso: python grade_lateral.py [--paralelo 6]
"""
import argparse
import glob
import itertools
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from freqtrade.data.btanalysis import load_backtest_stats

LAB = os.environ.get("LAB", ".")
UD = os.path.join(LAB, "crypto-bot", "user_data")
ST = os.path.join(UD, "strategies")
FT = os.path.join(LAB, ".venv", "Scripts", "freqtrade.exe")
OUT = os.path.join(LAB, "resultados", "lateral")
DECISAO, PROVA = "20230101-20240630", "20240701-"
TRADERS = {  # trader: (referencia, com reversao, estrategia de onde vem o .json de parametros)
    "conservador": ("DtConservadorClima", "DtConservadorLateral", "DtConservador"),
    "moderado": ("DtModerado", "DtModeradoLateral", "DtModerado"),
    "agressivo": ("DtAgressivoClima", "DtAgressivoLateral", "DtAgressivo"),
}
GRADE = list(itertools.product([2.0, 2.5], [25, 30, 35], [0.008, 0.012, 0.02], [0, 1]))


def nome(g):
    return f"d{g[0]}_r{g[1]}_s{g[2]}_sh{g[3]}"


def copia_params():
    for t, (ref, lat, src) in TRADERS.items():
        for alvo in {ref, lat} - {src}:
            j = json.load(open(os.path.join(ST, f"{src}.json"), encoding="utf-8-sig"))
            j["strategy_name"] = alvo
            with open(os.path.join(ST, f"{alvo}.json"), "w", encoding="utf-8") as f:
                json.dump(j, f, indent=2)


def roda(trader, estrategia, periodo, rotulo, lateral=None):
    pasta = os.path.join(OUT, periodo.replace("-", "_"), trader, rotulo)
    if glob.glob(os.path.join(pasta, "*.zip")):
        return pasta
    os.makedirs(pasta, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("LATERAL", None)
    if lateral:
        env["LATERAL"] = ",".join(str(x) for x in lateral)
    cmd = [FT, "backtesting", "--userdir", UD, "--config", os.path.join(UD, "config.json"),
           "--config", os.path.join(UD, "config-futures.json"), "--config", os.path.join(UD, "bots", f"dt-{trader}.json"),
           "--strategy", estrategia, "--timerange", periodo, "--timeframe-detail", "5m",
           "--export", "trades", "--backtest-directory", pasta]
    with open(os.path.join(pasta, "log.txt"), "w", encoding="utf-8") as log:
        subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    return pasta


def stats(pasta):
    z = sorted(glob.glob(os.path.join(pasta, "*.zip")))
    if not z:
        return None
    s = load_backtest_stats(z[-1])["strategy"]
    s = next(iter(s.values()))
    return {"lucro": s["profit_total"] * 100, "queda": s["max_drawdown_account"] * 100, "ops": s["total_trades"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paralelo", type=int, default=6)
    a = ap.parse_args()
    copia_params()
    tarefas = []
    for t, (ref, lat, _) in TRADERS.items():
        tarefas.append((t, ref, DECISAO, "referencia", None))
        tarefas += [(t, lat, DECISAO, nome(g), g) for g in GRADE]
    with ThreadPoolExecutor(a.paralelo) as ex:
        list(ex.map(lambda x: roda(*x), tarefas))

    escolhas = {}
    for t, (ref, lat, _) in TRADERS.items():
        r = stats(os.path.join(OUT, DECISAO.replace("-", "_"), t, "referencia"))
        res = {g: stats(os.path.join(OUT, DECISAO.replace("-", "_"), t, nome(g))) for g in GRADE}
        res = {g: s for g, s in res.items() if s}
        ok = {g: s for g, s in res.items() if s["queda"] <= r["queda"] * 1.2}
        melhor = max(ok, key=lambda g: ok[g]["lucro"]) if ok else None
        batem = sum(s["lucro"] > r["lucro"] for s in res.values())
        print(f"\n== {t} | DECISAO referencia: lucro {r['lucro']:+.2f}% queda {r['queda']:.2f}% ops {r['ops']}")
        print(f"   combinacoes que batem a referencia: {batem}/{len(res)}")
        for g, s in sorted(res.items(), key=lambda x: -x[1]["lucro"])[:5]:
            print(f"   {nome(g):<24} lucro {s['lucro']:+6.2f}% queda {s['queda']:5.2f}% ops {s['ops']}")
        escolhas[t] = melhor
        print(f"   ESCOLHIDA: {nome(melhor) if melhor else 'nenhuma'}")

    print("\n===== PROVA (2024-07 em diante) =====")
    tarefas = []
    for t, (ref, lat, _) in TRADERS.items():
        tarefas.append((t, ref, PROVA, "referencia", None))
        if escolhas[t]:
            tarefas.append((t, lat, PROVA, nome(escolhas[t]), escolhas[t]))
    with ThreadPoolExecutor(a.paralelo) as ex:
        list(ex.map(lambda x: roda(*x), tarefas))
    for t in TRADERS:
        r = stats(os.path.join(OUT, PROVA.replace("-", "_"), t, "referencia"))
        line = f"{t:<12} referencia: lucro {r['lucro']:+6.2f}% queda {r['queda']:5.2f}% ops {r['ops']:4}"
        if escolhas[t]:
            s = stats(os.path.join(OUT, PROVA.replace("-", "_"), t, nome(escolhas[t])))
            line += f" | com reversao: lucro {s['lucro']:+6.2f}% queda {s['queda']:5.2f}% ops {s['ops']:4}"
        print(line)


if __name__ == "__main__":
    main()
