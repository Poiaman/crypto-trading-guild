#!/usr/bin/env python3
"""Conselho de domingo da Guilda.

Para cada aventureiro:
  1) monta o dossie: semana (operacoes reais do dry-run), parametros atuais e faixas permitidas,
     backtest dos parametros atuais nas duas metades dos ultimos 12 meses, clima e boletins do Oraculo;
  2) pede ao agente (Claude, via Oraculo -> a chave da API nao fica aqui) no maximo 1 mudanca;
  3) EXAME: roda a proposta nas mesmas duas metades. Aprova so se o lucro melhorar nas DUAS
     e a pior queda nao piorar (tolerancia de 10% + 0,5 ponto);
  4) aprovada -> grava o novo .json de parametros e reinicia o bot. Tudo vai para juiz/conselho.json
     e o resumo vai no WhatsApp.

Uso: conselho.py [--nao-aplica] [--so agressivo] [--sem-whatsapp]
Os backtests rodam em container com limite de memoria (o LXC tem 3 GB e os 3 bots ja usam ~1,5 GB).
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from zoneinfo import ZoneInfo

RAIZ = "/opt/crypto-bot"
UD = os.path.join(RAIZ, "user_data")
ST = os.path.join(UD, "strategies")
JUIZ = os.path.join(RAIZ, "juiz")
SAIDA = os.path.join(JUIZ, "conselho.json")
BT_DIR = "backtest_results/conselho"
ORACULO = os.environ.get("ORACULO_URL", "http://localhost:3027").rstrip("/")
TZ = ZoneInfo("America/Sao_Paulo")
IMAGEM = "freqtradeorg/freqtrade:stable"
MEM = "1200m"

sys.path.insert(0, JUIZ)
import juiz  # noqa: E402  (reaproveita ft_client, http_json, CFG)

# parametro: (espaco, tipo, minimo, maximo, casas)
FAIXAS = {
    "ema_r": ("buy", int, 5, 15, 0), "ema_l": ("buy", int, 18, 60, 0), "tend_ema": ("buy", int, 20, 100, 0),
    "rsi_min": ("buy", int, 30, 60, 0), "rsi_max": ("buy", int, 60, 85, 0), "usa_volume": ("buy", bool, 0, 1, 0),
    "stop": ("sell", float, 0.004, 0.015, 3), "rr": ("sell", float, 2.0, 6.0, 1), "horas_max": ("sell", int, 2, 24, 0),
}
NOMES_RPG = {"conservador": "Anão Guerreiro", "moderado": "Elfo Arqueiro", "agressivo": "Mago do Fogo"}


def log(*a):
    print(f"{dt.datetime.now(TZ):%F %T}", *a, flush=True)


def estrategia_do_servico(servico):
    txt = open(os.path.join(RAIZ, "docker-compose.yml"), encoding="utf-8").read()
    bloco = re.search(rf"\n  {servico}:\n(.*?)(?=\n  \w|\Z)", txt, re.S).group(1)
    return re.search(r"--strategy (\w+)", bloco).group(1)


def ler_params(estrategia):
    return json.load(open(os.path.join(ST, f"{estrategia}.json"), encoding="utf-8-sig"))


def planos(params):
    return {**params["params"].get("buy", {}), **params["params"].get("sell", {})}


def periodos(hoje):
    fim = hoje - dt.timedelta(days=1)
    meio = fim - dt.timedelta(days=182)
    ini = meio - dt.timedelta(days=182)
    f = lambda d: d.strftime("%Y%m%d")
    return {"metade_1": f"{f(ini)}-{f(meio)}", "metade_2": f"{f(meio)}-{f(fim)}"}


def atualiza_dados(hoje):
    ini = (hoje - dt.timedelta(days=14)).strftime("%Y%m%d")
    log("atualizando dados desde", ini)
    subprocess.run(["docker", "run", "--rm", "-m", MEM, "-v", f"{UD}:/freqtrade/user_data", IMAGEM, "download-data",
                    "--config", "user_data/config.json", "--config", "user_data/config-futures.json",
                    "--trading-mode", "futures", "--timeframes", "5m", "1h", "--timerange", f"{ini}-"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def backtest(trader, estrategia, periodo, rotulo):
    pasta = os.path.join(UD, BT_DIR, rotulo)
    shutil.rmtree(pasta, ignore_errors=True)
    os.makedirs(pasta, exist_ok=True)
    cmd = ["docker", "run", "--rm", "-m", MEM, "--memory-swap", MEM, "--cpus", "1",
           "-v", f"{UD}:/freqtrade/user_data", IMAGEM, "backtesting",
           "--config", "user_data/config.json", "--config", "user_data/config-futures.json",
           "--config", f"user_data/bots/dt-{trader}.json", "--strategy", estrategia, "--timerange", periodo,
           "--timeframe-detail", "5m", "--export", "trades", "--backtest-directory", f"user_data/{BT_DIR}/{rotulo}"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    zips = sorted(glob.glob(os.path.join(pasta, "*.zip")))
    if r.returncode != 0 or not zips:
        raise RuntimeError(f"backtest {rotulo} falhou (rc={r.returncode}): {(r.stderr or r.stdout)[-300:]}")
    with zipfile.ZipFile(zips[-1]) as z:
        nome = next(n for n in z.namelist() if re.fullmatch(r"backtest-result-[\d_-]+\.json", n))
        s = json.loads(z.read(nome))["strategy"][estrategia]
    saidas = {x["key"]: {"ops": x["trades"], "lucro_pct": round(x.get("profit_total_pct", 0), 2)}
              for x in s.get("exit_reason_summary", []) if x.get("key") != "TOTAL"}
    return {"lucro": round(s["profit_total"] * 100, 2), "queda": round(s["max_drawdown_account"] * 100, 2),
            "ops": s["total_trades"], "acerto": round(s["wins"] / s["total_trades"] * 100, 1) if s["total_trades"] else 0,
            "saidas": saidas}


def cria_estrategia_exame(trader, estrategia, params):
    nome = f"Exame{estrategia}"
    open(os.path.join(ST, f"{nome}.py"), "w").write(
        f"# Gerado pelo conselho de domingo (temporario)\nfrom {estrategia} import {estrategia}\n\n\n"
        f"class {nome}({estrategia}):\n    pass\n")
    p = json.loads(json.dumps(params))
    p["strategy_name"] = nome
    json.dump(p, open(os.path.join(ST, f"{nome}.json"), "w", encoding="utf-8"), indent=1)
    return nome


def remove_estrategia_exame(nome):
    for ext in (".py", ".json"):
        try:
            os.remove(os.path.join(ST, nome + ext))
        except FileNotFoundError:
            pass


def semana_real(t):
    """Operacoes fechadas nos ultimos 7 dias, lidas do bot."""
    get = juiz.ft_client(t["url"])
    trades = get("trades?limit=500").get("trades", [])
    lim = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
    ops = []
    for x in trades:
        if x.get("is_open") or not x.get("close_date"):
            continue
        fech = dt.datetime.fromisoformat(x["close_date"][:19]).replace(tzinfo=dt.timezone.utc)
        if fech >= lim:
            ops.append({"par": x["pair"].split("/")[0], "lado": "venda" if x.get("is_short") else "compra",
                        "lucro_pct": round(x.get("profit_pct", 0), 2), "usdt": round(x.get("profit_abs", 0), 2),
                        "motivo": x.get("exit_reason"), "horas": round((fech - dt.datetime.fromisoformat(
                            x["open_date"][:19]).replace(tzinfo=dt.timezone.utc)).total_seconds() / 3600, 1)})
    bal = get("balance")
    return {"operacoes": ops, "fechadas": len(ops), "ganhos": sum(o["usdt"] > 0 for o in ops),
            "resultado_usdt": round(sum(o["usdt"] for o in ops), 2), "patrimonio": round(float(bal.get("total", 0)), 2),
            "abertas_agora": len(get("status"))}


def valida(decisao, atuais):
    """Confere a proposta contra as faixas. Devolve (parametro, valor) ou (None, motivo)."""
    if not decisao.get("muda") or decisao.get("parametro") in (None, "nenhum"):
        return None, "manteve"
    p = decisao["parametro"]
    if p not in FAIXAS:
        return None, f"parametro {p} nao permitido"
    _, tipo, lo, hi, casas = FAIXAS[p]
    v = decisao.get("novo_valor")
    if tipo is bool:
        v = bool(round(float(v)))
    elif tipo is int:
        v = int(round(min(hi, max(lo, float(v)))))
    else:
        v = round(min(hi, max(lo, float(v))), casas)
    if v == atuais.get(p):
        return None, "proposta igual ao valor atual"
    novo = {**atuais, p: v}
    if novo["ema_r"] >= novo["ema_l"]:
        return None, "ema_r precisa ser menor que ema_l"
    if novo["rsi_min"] >= novo["rsi_max"]:
        return None, "rsi_min precisa ser menor que rsi_max"
    return (p, v), "ok"


def aplica(params, p, v):
    novo = json.loads(json.dumps(params))
    espaco = FAIXAS[p][0]
    novo["params"].setdefault(espaco, {})[p] = v
    return novo


def manda_whatsapp(texto):
    env = dict(l.strip().split("=", 1) for l in open(os.path.join(JUIZ, ".env"), encoding="utf-8-sig")
               if "=" in l and not l.startswith("#"))
    body = json.dumps({"session": env.get("WAHA_SESSION", "default"), "chatId": env["OWNER_CHAT_ID"], "text": texto}).encode()
    juiz.http_json(f"{env['WAHA_URL'].rstrip('/')}/api/sendText",
                   {"X-Api-Key": env["WAHA_API_KEY"], "Content-Type": "application/json"}, data=body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nao-aplica", action="store_true", help="faz tudo, mas nao grava nem reinicia o bot")
    ap.add_argument("--so", help="roda so para este trader")
    ap.add_argument("--sem-whatsapp", action="store_true")
    a = ap.parse_args()

    hoje = dt.datetime.now(TZ).date()
    per = periodos(hoje)
    atualiza_dados(hoje)
    try:
        boletins = juiz.http_json(f"{ORACULO}/boletins", timeout=15)
    except Exception:
        boletins = []
    clima = juiz.clima_atual()

    hist = json.load(open(SAIDA, encoding="utf-8")) if os.path.exists(SAIDA) else {"sessoes": []}
    sessao = {"data": dt.datetime.now(TZ).isoformat(timespec="minutes"), "periodos": per, "aplicou": not a.nao_aplica,
              "traders": {}}

    for t in juiz.CFG["traders"]:
        tid = t["id"]
        if a.so and tid != a.so:
            continue
        reg = {"nome": t["nome"]}
        sessao["traders"][tid] = reg
        exame_nome = None
        try:
            estrategia = estrategia_do_servico(t["servico"])
            params = ler_params(estrategia)
            atuais = planos(params)
            log(tid, "estrategia", estrategia)
            base = {k: backtest(tid, estrategia, v, f"{tid}-atual-{k}") for k, v in per.items()}
            dossie = {
                "nome": f"{t['nome']} ({NOMES_RPG.get(tid, '')})", "perfil": t["perfil"],
                "regras_imutaveis": {"meta_dia_pct": t.get("meta_dia"), "stop_dia_pct": t.get("stop_dia"),
                                     "queda_max_permitida_pct": t["queda_max_permitida"], "moedas": "fixas do perfil",
                                     "portao_de_clima": "fixo"},
                "parametros_atuais": atuais,
                "faixas_permitidas": {k: {"min": lo, "max": hi} for k, (_, _, lo, hi, _) in FAIXAS.items()},
                "explicacao_parametros": {
                    "ema_r/ema_l": "medias rapida/lenta do cruzamento de entrada (vela de 1h)",
                    "tend_ema": "media da tendencia (arredondada para dezenas)",
                    "rsi_min/rsi_max": "faixa de RSI aceita na entrada", "usa_volume": "exige volume acima da media",
                    "stop": "stop da operacao (fracao, 0.008 = 0,8%)", "rr": "alvo = stop x rr",
                    "horas_max": "tempo maximo da operacao"},
                "semana_ao_vivo": semana_real(t),
                "backtest_parametros_atuais": {k: {"periodo": per[k], **v} for k, v in base.items()},
                "clima_btc_hoje": clima, "boletins_do_oraculo": boletins,
            }
            log(tid, "consultando o agente")
            dec = juiz.http_json(f"{ORACULO}/conselho", {"Content-Type": "application/json",
                                                        "X-Token": os.environ.get("ORACULO_TOKEN", "")},
                                 data=json.dumps(dossie, ensure_ascii=False).encode(), timeout=400)
            reg.update(decisao=dec, atual=base, parametros_antes=atuais)
            prop, motivo = valida(dec, atuais)
            if not prop:
                reg["resultado"] = "manteve" if motivo == "manteve" else "invalida"
                reg["motivo_resultado"] = motivo
                log(tid, reg["resultado"], motivo)
                continue
            p, v = prop
            reg["proposta"] = {"parametro": p, "de": atuais.get(p), "para": v}
            exame_nome = cria_estrategia_exame(tid, estrategia, aplica(params, p, v))
            novo = {k: backtest(tid, exame_nome, per[k], f"{tid}-proposta-{k}") for k in per}
            reg["exame"] = novo
            passou = all(novo[k]["lucro"] > base[k]["lucro"] and novo[k]["queda"] <= base[k]["queda"] * 1.1 + 0.5
                         for k in per)
            reg["resultado"] = "aprovada" if passou else "reprovada"
            log(tid, reg["resultado"], p, atuais.get(p), "->", v)
            if passou and not a.nao_aplica:
                arq = os.path.join(ST, f"{estrategia}.json")
                bak = os.path.join(RAIZ, "docs", "conselho", f"{estrategia}-{hoje:%Y%m%d}.json")
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy(arq, bak)
                json.dump(aplica(params, p, v), open(arq, "w", encoding="utf-8"), indent=1)
                subprocess.run(["docker", "compose", "restart", t["servico"]], cwd=RAIZ, capture_output=True)
                reg["aplicada"] = True
                log(tid, "aplicada e bot reiniciado; backup em", bak)
        except Exception as e:
            reg["resultado"] = "erro"
            reg["motivo_resultado"] = str(e)[:300]
            log(tid, "ERRO", e)
        finally:
            if exame_nome:
                remove_estrategia_exame(exame_nome)

    hist["sessoes"] = (hist["sessoes"] + [sessao])[-26:]
    tmp = SAIDA + ".tmp"
    json.dump(hist, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, SAIDA)

    linhas = ["🏛️ *Conselho de domingo da Guilda*" + (" (teste, nada aplicado)" if a.nao_aplica else ""), ""]
    ICONE = {"aprovada": "✅", "reprovada": "❌", "manteve": "🤝", "invalida": "⚠️", "erro": "💥"}
    for tid, r in sessao["traders"].items():
        d = r.get("decisao", {})
        linha = f"{ICONE.get(r.get('resultado'), '?')} *{r['nome']}*: "
        if r.get("proposta"):
            pr = r["proposta"]
            linha += f"propôs {pr['parametro']} {pr['de']} → {pr['para']} — {r['resultado']}"
            ex, at = r.get("exame", {}), r.get("atual", {})
            if ex:
                linha += " (" + " | ".join(f"{k[-1]}ª metade {at[k]['lucro']:+.1f}% → {ex[k]['lucro']:+.1f}%" for k in ex) + ")"
        else:
            linha += {"manteve": "manteve tudo", "erro": "erro: " + r.get("motivo_resultado", "")}.get(
                r.get("resultado"), r.get("motivo_resultado", ""))
        linhas.append(linha)
        if d.get("fala"):
            linhas.append(f"   “{d['fala']}”")
    texto = "\n".join(linhas)
    print(texto)
    if not a.sem_whatsapp:
        try:
            manda_whatsapp(texto)
        except Exception as e:
            log("whatsapp falhou:", e)


if __name__ == "__main__":
    main()
