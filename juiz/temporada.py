#!/usr/bin/env python3
"""Temporada semanal da Guilda (dinheiro de mentira).

  temporada.py --amostra   (a cada 10 min, chamado pelo juiz) guarda o patrimônio da semana
  temporada.py --fechar    (domingo 23:50) todos fecham as posições; o Rei anota o resultado
  temporada.py --abrir     (segunda 00:05) calcula a verba de cada um e religa os traders
  temporada.py --status    mostra a semana atual e as verbas

Nota da semana = retorno % − pior queda % dentro da semana.
Verba = 1000 + 20 × (média das notas das últimas 4 semanas), entre 800 e 1200,
ajustada para que a soma seja sempre 1000 × número de traders.
O lucro (ou prejuízo) de cada semana vai para o baú do Rei.
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import juiz  # noqa: E402

BASE = juiz.BASE
PROJ = os.path.dirname(BASE)
ARQ = os.path.join(BASE, "temporadas.json")
VERBA_BASE, VERBA_MIN, VERBA_MAX, PESO, JANELA_SEMANAS = 1000, 800, 1200, 20, 4


def carregar():
    try:
        return json.load(open(ARQ, encoding="utf-8"))
    except FileNotFoundError:
        return {"bau": 0.0, "semanas": [], "atual": None}


def salvar(t):
    tmp = ARQ + ".tmp"
    json.dump(t, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, ARQ)


def semana_id(d):
    a, s, _ = d.isocalendar()
    return f"{a}-S{s:02d}"


def nova_semana(t, verbas, agora):
    t["atual"] = {"id": semana_id(agora.date()), "inicio": agora.isoformat(timespec="minutes"),
                  "verba": verbas, "amostras": {k: [] for k in verbas}}


def amostra(t, leituras, agora):
    """Chamado pelo juiz a cada leitura."""
    if not t.get("atual"):
        nova_semana(t, {x["id"]: VERBA_BASE for x in juiz.CFG["traders"]}, agora)
    for tid, l in leituras.items():
        if l.get("ok"):
            t["atual"]["amostras"].setdefault(tid, []).append([agora.isoformat(timespec="minutes"), l["patrimonio"]])
            t["atual"]["verba"].setdefault(tid, VERBA_BASE)


def metricas_semana(verba, pts):
    vals = [verba] + [v for _, v in pts]
    pico, queda = vals[0], 0.0
    for v in vals:
        pico = max(pico, v)
        queda = max(queda, (pico - v) / pico * 100 if pico else 0)
    final = vals[-1]
    ret = (final / verba - 1) * 100 if verba else 0
    return {"verba": verba, "final": round(final, 2), "lucro": round(final - verba, 2),
            "ret": round(ret, 2), "queda": round(queda, 2), "nota": round(ret - queda, 2)}


def resumo_atual(t):
    a = t.get("atual") or {}
    return {tid: metricas_semana(a["verba"].get(tid, VERBA_BASE), pts) for tid, pts in a.get("amostras", {}).items()}


def calcular_verbas(t):
    ids = [x["id"] for x in juiz.CFG["traders"]]
    bruto = {}
    for tid in ids:
        notas = [s["traders"][tid]["nota"] for s in t["semanas"][-JANELA_SEMANAS:] if tid in s["traders"]]
        media = sum(notas) / len(notas) if notas else 0.0
        bruto[tid] = min(VERBA_MAX, max(VERBA_MIN, VERBA_BASE + PESO * media))
    # soma fixa: o Rei não cria nem some com ouro na distribuição
    alvo = VERBA_BASE * len(ids)
    for _ in range(10):
        f = alvo / sum(bruto.values())
        bruto = {k: min(VERBA_MAX, max(VERBA_MIN, v * f)) for k, v in bruto.items()}
    return {k: round(v, 2) for k, v in bruto.items()}


def ft_post(base_url, path, body):
    api = json.load(open(juiz.SECRETS))["api_server"]
    import base64
    basic = base64.b64encode(f"{api['username']}:{api['password']}".encode()).decode()
    tok = juiz.http_json(f"{base_url}/api/v1/token/login", {"Authorization": f"Basic {basic}"}, data=b"")["access_token"]
    return juiz.http_json(f"{base_url}/api/v1/{path}", {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                          data=json.dumps(body).encode())


def fechar(t, agora):
    """Domingo à noite: todos fecham as posições e o resultado da semana vai para o histórico."""
    for x in juiz.CFG["traders"]:
        try:
            ft_post(x["url"], "forceexit", {"tradeid": "all"})
        except Exception as e:
            print("forceexit", x["id"], e, file=sys.stderr)
    time.sleep(60)
    leituras = {x["id"]: juiz.ler_trader(x) for x in juiz.CFG["traders"]}
    amostra(t, leituras, agora)
    res = resumo_atual(t)
    lucro_total = round(sum(r["lucro"] for r in res.values()), 2)
    t["bau"] = round(t.get("bau", 0) + lucro_total, 2)
    t["semanas"].append({"id": t["atual"]["id"], "inicio": t["atual"]["inicio"], "fim": agora.isoformat(timespec="minutes"),
                         "traders": res, "lucro_guilda": lucro_total, "bau_depois": t["bau"]})
    t["atual"]["fechada"] = True
    return res, lucro_total


def abrir(t, agora):
    """Segunda 00:05: nova verba, banco da semana arquivado, traders religados."""
    verbas = calcular_verbas(t)
    sem = t["semanas"][-1]["id"] if t["semanas"] else semana_id(agora.date())
    arq = os.path.join(PROJ, "user_data", "db", "arquivo")
    os.makedirs(arq, exist_ok=True)
    for x in juiz.CFG["traders"]:
        srv, cfgf = x.get("servico", x["id"]), os.path.join(PROJ, "user_data", "bots", x.get("config_bot", f"{x['id']}.json"))
        c = json.load(open(cfgf, encoding="utf-8"))
        c["dry_run_wallet"] = verbas[x["id"]]
        json.dump(c, open(cfgf, "w", encoding="utf-8"), indent=1)
        subprocess.run(["docker", "compose", "stop", srv], cwd=PROJ, check=False)
        db = os.path.join(PROJ, "user_data", "db", f"{srv}.sqlite")
        for suf in ("", "-shm", "-wal"):
            if os.path.exists(db + suf):
                shutil.move(db + suf, os.path.join(arq, f"{srv}-{sem}.sqlite{suf}"))
        subprocess.run(["docker", "compose", "up", "-d", srv], cwd=PROJ, check=False)
    nova_semana(t, verbas, agora)
    return verbas


def main():
    agora = dt.datetime.now(juiz.TZ)
    t = carregar()
    if "--fechar" in sys.argv:
        res, lucro = fechar(t, agora)
        print("semana fechada:", json.dumps(res, ensure_ascii=False), "lucro guilda", lucro, "baú", t["bau"])
    elif "--abrir" in sys.argv:
        print("verbas:", abrir(t, agora))
    elif "--status" in sys.argv:
        print(json.dumps({"bau": t.get("bau"), "semana": (t.get("atual") or {}).get("id"),
                          "agora": resumo_atual(t), "proximas_verbas": calcular_verbas(t)}, ensure_ascii=False, indent=1))
        return
    salvar(t)


if __name__ == "__main__":
    main()
