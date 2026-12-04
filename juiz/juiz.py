#!/usr/bin/env python3
"""Juiz da competicao de traders (dinheiro de mentira).

De hora em hora: le cada trader pela API do Freqtrade, guarda o patrimonio do dia
e regenera o painel HTML. Com --resumo: manda o fechamento do dia no WhatsApp.

Nota = retorno dos ultimos 30 dias - pior queda dos ultimos 30 dias
       (- 10 pontos se a queda passou do limite do perfil).
Ate 7 dias de historico o trader fica "em observacao".
"""
import base64
import datetime as dt
import html
import json
import os
import sys
import urllib.request
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
TZ = ZoneInfo("America/Sao_Paulo")
CFG = json.load(open(os.path.join(BASE, "traders.json"), encoding="utf-8"))
HIST = os.path.join(BASE, "historico.json")
SITE = os.path.join(BASE, "site")
SECRETS = os.path.join(BASE, "..", "user_data", "config.secrets.json")
JANELA = 30
MIN_DIAS = 7
TEMPORADA = None


def http_json(url, headers=None, data=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ft_client(base_url):
    api = json.load(open(SECRETS))["api_server"]
    basic = base64.b64encode(f"{api['username']}:{api['password']}".encode()).decode()
    tok = http_json(f"{base_url}/api/v1/token/login", {"Authorization": f"Basic {basic}"}, data=b"")["access_token"]
    return lambda path: http_json(f"{base_url}/api/v1/{path}", {"Authorization": f"Bearer {tok}"})


def btc_preco():
    return float(http_json("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT")["price"])


def ema(vals, n):
    k, out = 2 / (n + 1), []
    for v in vals:
        out.append(v if not out else v * k + out[-1] * (1 - k))
    return out


def regime_btc():
    """Mesmo filtro dos traders: BTC diario acima da EMA200 e EMA50 subindo (velas fechadas)."""
    k = http_json("https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=400")[:-1]
    closes = [float(c[4]) for c in k]
    e200, e50 = ema(closes, 200), ema(closes, 50)
    acima, subindo = closes[-1] > e200[-1], e50[-1] > e50[-6]
    return {"liberado": acima and subindo, "btc_acima_ema200": acima, "ema50_subindo": subindo,
            "ema200": round(e200[-1]), "fechamento": round(closes[-1])}


def par_curto(p):
    return p.split("/")[0]


def hora_local(s):
    """'2026-11-24 04:00:00' (UTC, como a API devolve) -> '24/11 01:00' no horario de Brasilia."""
    if not s:
        return ""
    d = dt.datetime.fromisoformat(s[:19]).replace(tzinfo=dt.timezone.utc).astimezone(TZ)
    return f"{d:%d/%m %H:%M}"


def ler_trader(t):
    """Lê o bot e monta o 'dia' dele: resultado de hoje, meta, stop do dia e cada operação com alvo e stop."""
    try:
        get = ft_client(t["url"])
        bal, prof, abertas = get("balance"), get("profit"), get("status")
        trades = get("trades?limit=500").get("trades", [])
        patrimonio = round(float(bal.get("total", 0)), 2)
        hoje = dt.datetime.now(TZ).date()
        fechadas_hoje = []
        for x in trades:
            if x.get("is_open") or not x.get("close_date"):
                continue
            fech = dt.datetime.fromisoformat(x["close_date"][:19]).replace(tzinfo=dt.timezone.utc).astimezone(TZ)
            if fech.date() == hoje:
                fechadas_hoje.append({"par": par_curto(x["pair"]), "lado": "venda" if x.get("is_short") else "compra",
                                      "lucro": round(x.get("profit_pct", 0), 2), "usdt": round(x.get("profit_abs", 0), 2),
                                      "motivo": x.get("exit_reason", ""), "hora": f"{fech:%H:%M}"})
        # diario de bordo: ultimas operacoes fechadas (mais recente primeiro) para a tabelinha da ficha
        historico = []
        fechadas = [x for x in trades if not x.get("is_open") and x.get("close_date")]
        for x in sorted(fechadas, key=lambda x: x["close_date"], reverse=True)[:60]:
            historico.append({"par": par_curto(x["pair"]), "lado": "venda" if x.get("is_short") else "compra",
                              "entrada": x.get("open_rate"), "saida": x.get("close_rate"),
                              "lucro": round(x.get("profit_pct", 0), 2), "usdt": round(x.get("profit_abs", 0), 2),
                              "motivo": x.get("exit_reason", ""), "abriu": hora_local(x.get("open_date")),
                              "fechou": hora_local(x["close_date"])})
        res_dia = sum(f["usdt"] for f in fechadas_hoje)
        base = max(patrimonio - res_dia, 1e-9)
        meta, stop = t.get("meta_dia", 0), t.get("stop_dia", 0)
        if meta and res_dia >= meta / 100 * base:
            situacao = "meta"
        elif stop and res_dia <= -stop / 100 * base:
            situacao = "stop"
        else:
            situacao = "operando"
        ops = []
        for o in abertas:
            short, entrada = bool(o.get("is_short")), float(o.get("open_rate") or 0)
            alvo_pct = t.get("alvo", 0) / 100
            stop_pct = t.get("stop", 0) / 100
            ops.append({
                "par": par_curto(o["pair"]), "lado": "venda" if short else "compra",
                "entrada": entrada, "atual": float(o.get("current_rate") or 0),
                "alvo": round(entrada * (1 - alvo_pct if short else 1 + alvo_pct), 6) if alvo_pct else None,
                "stop": (round(entrada * (1 + stop_pct if short else 1 - stop_pct), 6) if stop_pct
                         else o.get("stop_loss_abs")), "lucro": round(o.get("profit_pct", 0), 2),
                "usdt": round(o.get("profit_abs", 0), 2), "desde": o.get("open_date", "")[:16],
                "abriu": hora_local(o.get("open_date")),
            })
        return {
            "ok": True, "patrimonio": patrimonio,
            "operacoes": prof.get("trade_count", 0),
            "fechadas": prof.get("closed_trade_count", 0),
            "ganhos": prof.get("winning_trades", 0),
            "perdas": prof.get("losing_trades", 0),
            "abertas": [{"par": o["par"], "lucro": o["lucro"], "desde": o["desde"]} for o in ops],
            "operacoes_abertas": ops, "historico": historico,
            "dia": {"resultado": round(res_dia, 2), "pct": round(res_dia / base * 100, 2),
                    "meta_pct": meta, "stop_pct": stop, "situacao": situacao,
                    "em_aberto": round(sum(o["usdt"] for o in ops), 2), "fechadas": fechadas_hoje},
        }
    except Exception as e:
        return {"ok": False, "erro": str(e)[:200]}


def carregar_hist():
    try:
        return json.load(open(HIST, encoding="utf-8"))
    except FileNotFoundError:
        return {"dias": {}}


def salvar_hist(h):
    tmp = HIST + ".tmp"
    json.dump(h, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, HIST)


def serie(hist, chave):
    """[(data, valor)] ordenado, do inicio da competicao ate hoje."""
    return [(d, v[chave]) for d, v in sorted(hist["dias"].items()) if v.get(chave) is not None]


def metricas(pontos):
    if not pontos:
        return None
    janela = pontos[-(JANELA + 1):]
    ini, fim = janela[0][1], janela[-1][1]
    pico, queda = ini, 0.0
    for _, v in janela:
        pico = max(pico, v)
        queda = max(queda, (pico - v) / pico * 100 if pico else 0)
    total = (fim / CFG["capital_inicial"] - 1) * 100
    return {"ret30": (fim / ini - 1) * 100 if ini else 0, "queda30": queda, "total": total, "dias": len(pontos) - 1}


def nota(m, limite):
    if m is None or m["dias"] < MIN_DIAS:
        return None
    n = m["ret30"] - m["queda30"]
    return n - 10 if m["queda30"] > limite else n


def fmt(v, casas=1, sinal=True):
    s = f"{v:+.{casas}f}" if sinal else f"{v:.{casas}f}"
    return s.replace(".", ",")


def num(v, casas=2):
    """1234.5 -> 1.234,50"""
    return f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def svg_curvas(hist, traders):
    """Grafico simples do patrimonio (base 100) de cada trader + BTC."""
    linhas = [(t["emoji"] + " " + t["nome"], serie(hist, t["id"]), f"var(--c{i % 4})") for i, t in enumerate(traders)]
    btc = serie(hist, "btc")
    if btc:
        b0 = btc[0][1]
        linhas.append(("₿ Comprar e segurar BTC", [(d, CFG["capital_inicial"] * v / b0) for d, v in btc], "var(--muted)"))
    datas = sorted({d for _, s, _ in linhas for d, _ in s})
    if len(datas) < 2:
        return '<p class="vazio">O gráfico aparece a partir do 2º dia de competição.</p>'
    vals = [v for _, s, _ in linhas for _, v in s]
    lo, hi = min(vals), max(vals)
    if hi - lo < 1:
        lo, hi = lo - 1, hi + 1
    W, H, P = 720, 260, 36
    x = lambda d: P + (W - 2 * P) * datas.index(d) / (len(datas) - 1)
    y = lambda v: H - P - (H - 2 * P) * (v - lo) / (hi - lo)
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Evolução do patrimônio">']
    for v in (lo, (lo + hi) / 2, hi):
        out.append(f'<line x1="{P}" x2="{W - P}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grade"/>'
                   f'<text x="4" y="{y(v) + 4:.1f}" class="eixo">{v:.0f}</text>')
    legenda = []
    for nome, s, cor in linhas:
        if len(s) >= 2:
            pts = " ".join(f"{x(d):.1f},{y(v):.1f}" for d, v in s)
            tracejado = ' stroke-dasharray="5 4"' if nome.startswith("₿") else ""
            out.append(f'<polyline points="{pts}" fill="none" stroke="{cor}" stroke-width="2.5"{tracejado}/>')
        legenda.append(f'<span><i style="background:{cor}"></i>{html.escape(nome)}</span>')
    out.append(f'<text x="{P}" y="{H - 8}" class="eixo">{datas[0][8:]}/{datas[0][5:7]}</text>'
               f'<text x="{W - P}" y="{H - 8}" class="eixo" text-anchor="end">{datas[-1][8:]}/{datas[-1][5:7]}</text></svg>')
    return "".join(out) + f'<div class="legenda">{"".join(legenda)}</div>'


def gerar_html(hist, leituras, agora):
    traders = CFG["traders"]
    btc = serie(hist, "btc")
    btc_ret = (btc[-1][1] / btc[0][1] - 1) * 100 if len(btc) >= 1 and btc[0][1] else 0
    ranking = []
    for t in traders:
        m = metricas(serie(hist, t["id"]))
        ranking.append((t, m, nota(m, t["queda_max_permitida"]), leituras.get(t["id"], {})))
    ranking.sort(key=lambda r: (r[2] is not None, r[2] or 0, (r[1] or {}).get("total", 0)), reverse=True)

    cards = []
    for pos, (t, m, n, l) in enumerate(ranking, 1):
        medalha = ["🥇", "🥈", "🥉"][pos - 1] if pos <= 3 and n is not None else ""
        if not l.get("ok"):
            corpo = f'<p class="erro">Sem resposta do bot: {html.escape(l.get("erro", "?"))}</p>'
        else:
            nota_txt = fmt(n) if n is not None else f'em observação ({(m or {}).get("dias", 0)}/{MIN_DIAS} dias)'
            alerta = ' <span class="alerta">passou do limite!</span>' if m and m["queda30"] > t["queda_max_permitida"] else ""
            abertas = "".join(f'<li>{html.escape(o["par"])} <b class="{"pos" if o["lucro"] >= 0 else "neg"}">{fmt(o["lucro"])}%</b></li>'
                              for o in l["abertas"]) or "<li class='vazio'>nenhuma</li>"
            corpo = f"""
            <div class="grande">{num(l["patrimonio"])} <small>USDT</small></div>
            <dl>
              <div><dt>Total desde o início</dt><dd class="{"pos" if (m or {}).get("total", 0) >= 0 else "neg"}">{fmt((m or {}).get("total", 0))}%</dd></div>
              <div><dt>Últimos 30 dias</dt><dd>{fmt((m or {}).get("ret30", 0))}%</dd></div>
              <div><dt>Pior queda (30 dias)</dt><dd>{fmt((m or {}).get("queda30", 0), sinal=False)}% <small>/ limite {t["queda_max_permitida"]}%</small>{alerta}</dd></div>
              <div><dt>Operações</dt><dd>{l["fechadas"]} fechadas · {l["ganhos"]}✓ {l["perdas"]}✗</dd></div>
              <div><dt>Nota</dt><dd><b>{nota_txt}</b></dd></div>
            </dl>
            <h4>Posições abertas</h4><ul class="abertas">{abertas}</ul>"""
        cards.append(f"""<article class="card"><header><span class="emoji">{t["emoji"]}</span>
          <div><h3>{medalha} {html.escape(t["nome"])}</h3><p>{html.escape(t["perfil"])}</p></div></header>{corpo}</article>""")

    return f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="900">
<title>Sala do CFO</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--txt:#1d2330;--muted:#6b7385;--line:#e3e6ec;--pos:#13804a;--neg:#c23a3a;
--c0:#2f6fde;--c1:#d98a1c;--c2:#c23a7a;--c3:#2a9d8f}}
@media (prefers-color-scheme: dark){{:root{{--bg:#12151b;--card:#1b2029;--txt:#e7eaf0;--muted:#98a1b3;--line:#2a313d;
--pos:#3ccf7e;--neg:#ff6b6b;--c0:#6ea2ff;--c1:#f0ad4e;--c2:#ff7ab8;--c3:#4fd1c5}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--txt);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:1080px;margin:0 auto;padding:20px 16px 40px}}
h1{{font-size:1.5rem;margin:0}}.sub{{color:var(--muted);margin:4px 0 20px}}
.faixa{{display:flex;flex-wrap:wrap;gap:12px;margin-bottom:20px}}
.faixa div{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px}}
.faixa b{{display:block;font-size:1.15rem}}.faixa span{{color:var(--muted);font-size:.85rem}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}}
.card header{{display:flex;gap:12px;align-items:center}}.emoji{{font-size:2rem}}
.card h3{{margin:0;font-size:1.1rem}}.card header p{{margin:2px 0 0;color:var(--muted);font-size:.82rem}}
.grande{{font-size:1.7rem;font-weight:700;margin:12px 0 6px}}.grande small{{font-size:.9rem;color:var(--muted)}}
dl{{margin:0}}dl div{{display:flex;justify-content:space-between;gap:8px;padding:5px 0;border-bottom:1px solid var(--line)}}
dt{{color:var(--muted)}}dd{{margin:0;text-align:right}}h4{{margin:12px 0 4px;font-size:.85rem;color:var(--muted)}}
.abertas{{margin:0;padding-left:18px}}.pos{{color:var(--pos)}}.neg{{color:var(--neg)}}.vazio{{color:var(--muted)}}
.alerta{{color:var(--neg);font-weight:700}}.erro{{color:var(--neg)}}
section.grafico{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-top:16px}}
svg{{width:100%;height:auto}}.grade{{stroke:var(--line)}}.eixo{{fill:var(--muted);font-size:11px}}
.legenda{{display:flex;flex-wrap:wrap;gap:14px;margin-top:6px;color:var(--muted);font-size:.85rem}}
.legenda i{{display:inline-block;width:12px;height:3px;margin-right:6px;vertical-align:middle}}
footer{{color:var(--muted);font-size:.8rem;margin-top:20px}}
</style></head><body><main>
<h1>🏦 Sala do CFO <a href="index.html" style="font-size:.9rem;margin-left:10px">🎮 ver o escritório</a></h1>
<p class="sub">Competição de traders com dinheiro de mentira (dry-run) · desde {CFG["inicio_competicao"][8:]}/{CFG["inicio_competicao"][5:7]} · atualizado {agora:%d/%m %H:%M}</p>
<div class="faixa">
 <div><span>Régua: comprar e segurar BTC</span><b class="{"pos" if btc_ret >= 0 else "neg"}">{fmt(btc_ret)}%</b></div>
 <div><span>BTC agora</span><b>{num(btc[-1][1], 0) if btc else "?"} USDT</b></div>
 <div><span>Dias de competição</span><b>{max(0, len(hist["dias"]) - 1)}</b></div>
</div>
<div class="grid">{"".join(cards)}</div>
<section class="grafico"><h3 style="margin-top:0">Patrimônio (começa em {CFG["capital_inicial"]})</h3>{svg_curvas(hist, traders)}</section>
<footer>Nota = retorno dos últimos 30 dias − pior queda dos últimos 30 dias (−10 se passar do limite do perfil). Até {MIN_DIAS} dias o trader fica em observação. Tudo é simulado; nenhuma ordem real é enviada.</footer>
</main></body></html>"""


def resumo_whatsapp(hist, leituras, agora):
    texto = open(os.path.join(BASE, ".env"), encoding="utf-8-sig").read()
    env = dict(l.strip().split("=", 1) for l in texto.splitlines() if "=" in l and not l.startswith("#"))
    btc = serie(hist, "btc")
    btc_ret = (btc[-1][1] / btc[0][1] - 1) * 100 if btc else 0
    linhas = [f"🏦 *Sala do CFO — fechamento {agora:%d/%m}*", ""]
    for t in CFG["traders"]:
        l, m = leituras.get(t["id"], {}), metricas(serie(hist, t["id"]))
        if not l.get("ok"):
            linhas.append(f"{t['emoji']} *{t['nome']}*: ⚠️ sem resposta do bot")
            continue
        n = nota(m, t["queda_max_permitida"])
        linhas.append(f"{t['emoji']} *{t['nome']}*: {num(l['patrimonio'])} USDT ({fmt((m or {}).get('total', 0))}%)")
        linhas.append(f"   queda 30d {fmt((m or {}).get('queda30', 0), sinal=False)}% · {len(l['abertas'])} aberta(s) · "
                      + (f"nota {fmt(n)}" if n is not None else "em observação"))
        d = l.get("dia") or {}
        if d:
            sit = {"meta": "🎉 bateu a meta", "stop": "😡 stop do dia", "operando": "operando"}[d["situacao"]]
            linhas.append(f"   hoje {fmt(d['pct'], 2)}% (meta +{d['meta_pct']}% / stop -{d['stop_pct']}%) · "
                          f"{len(d['fechadas'])} operação(ões) · {sit}")
    linhas += ["", f"₿ Comprar e segurar BTC: {fmt(btc_ret)}%", f"📊 {env.get('PAINEL_URL', '')}"]
    body = json.dumps({"session": env.get("WAHA_SESSION", "default"), "chatId": env["OWNER_CHAT_ID"], "text": "\n".join(linhas)}).encode()
    http_json(f"{env['WAHA_URL'].rstrip('/')}/api/sendText", {"X-Api-Key": env["WAHA_API_KEY"], "Content-Type": "application/json"}, data=body)


LOGS = os.path.join(BASE, "..", "user_data", "logs")
ORACULO = os.environ.get("ORACULO_URL", "http://localhost:3027").rstrip("/") + "/boletim.json"


def clima_atual():
    """Ultimo regime calculado pelo portao de clima (linha 'Clima: regime de <dia> = <regime>' no log do bot)."""
    import re
    melhor = None
    for nome in ("dt-agressivo.log", "dt-conservador.log"):
        try:
            with open(os.path.join(LOGS, nome), "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 2_000_000))
                for linha in f.read().decode("utf-8", "ignore").splitlines():
                    m = re.search(r"Clima: regime de (\d{4}-\d{2}-\d{2}) = (\w+)", linha)
                    if m and (melhor is None or m.group(1) >= melhor["dia"]):
                        melhor = {"dia": m.group(1), "regime": m.group(2)}
        except OSError:
            pass
    return melhor


def conselho_ultimo():
    """Resumo da ultima sessao do Conselho de domingo (conselho/conselho.py grava juiz/conselho.json)."""
    try:
        s = json.load(open(os.path.join(BASE, "conselho.json"), encoding="utf-8"))["sessoes"][-1]
    except Exception:
        return None
    out = {"data": s["data"], "aplicou": s.get("aplicou"), "traders": {}}
    for tid, r in s["traders"].items():
        d = r.get("decisao") or {}
        out["traders"][tid] = {"resultado": r.get("resultado"), "proposta": r.get("proposta"),
                               "fala": d.get("fala"), "analise": d.get("analise"), "motivo": d.get("motivo"),
                               "exame": r.get("exame"), "atual": {k: {"lucro": v["lucro"], "queda": v["queda"]}
                                                                  for k, v in (r.get("atual") or {}).items()}}
    return out


def boletim_oraculo():
    try:
        return {"status": "ok", "boletim": http_json(ORACULO, timeout=10)}
    except Exception as e:
        return {"status": "fora_do_ar", "erro": str(e)[:100], "boletim": None}


def salvar_estado(hist, leituras, agora):
    """estado.json: o que o escritorio em pixel art le para mexer os personagens."""
    btc = serie(hist, "btc")
    try:
        regime = regime_btc()
    except Exception as e:
        regime = {"liberado": None, "erro": str(e)[:100]}
    traders = []
    for t in CFG["traders"]:
        l, m = leituras.get(t["id"], {}), metricas(serie(hist, t["id"]))
        traders.append({
            "id": t["id"], "nome": t["nome"], "emoji": t["emoji"], "perfil": t["perfil"],
            "limite": t["queda_max_permitida"], "ok": bool(l.get("ok")),
            "patrimonio": l.get("patrimonio"), "abertas": l.get("abertas", []),
            "fechadas": l.get("fechadas", 0), "ganhos": l.get("ganhos", 0), "perdas": l.get("perdas", 0),
            "total": round((m or {}).get("total", 0), 2), "ret30": round((m or {}).get("ret30", 0), 2),
            "queda30": round((m or {}).get("queda30", 0), 2), "dias": (m or {}).get("dias", 0),
            "nota": None if nota(m, t["queda_max_permitida"]) is None else round(nota(m, t["queda_max_permitida"]), 2),
            "dia": l.get("dia"), "operacoes_abertas": l.get("operacoes_abertas", []),
            "historico": l.get("historico", []),
        })
    ranking = sorted(traders, key=lambda x: (x["nota"] is not None, x["nota"] or 0, x["total"]), reverse=True)
    estado = {
        "atualizado": agora.isoformat(), "inicio": CFG["inicio_competicao"], "capital_inicial": CFG["capital_inicial"],
        "btc": {"preco": btc[-1][1] if btc else None, "ret": round((btc[-1][1] / btc[0][1] - 1) * 100, 2) if btc else 0},
        "regime": regime, "clima": clima_atual(), "traders": traders, "ranking": [x["id"] for x in ranking],
        "pesquisador": boletim_oraculo(), "conselho": conselho_ultimo(),
        "temporada": TEMPORADA,
    }
    tmp = os.path.join(SITE, "estado.json.tmp")
    json.dump(estado, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(SITE, "estado.json"))


def main():
    agora = dt.datetime.now(TZ)
    hoje = agora.date().isoformat()
    hist = carregar_hist()
    leituras = {t["id"]: ler_trader(t) for t in CFG["traders"]}
    dia = hist["dias"].setdefault(hoje, {})
    for tid, l in leituras.items():
        if l.get("ok"):
            dia[tid] = l["patrimonio"]
    try:
        dia["btc"] = btc_preco()
    except Exception as e:
        print("btc:", e, file=sys.stderr)
    salvar_hist(hist)
    global TEMPORADA
    try:
        import temporada
        tp = temporada.carregar()
        if not (tp.get("atual") or {}).get("fechada"):
            temporada.amostra(tp, leituras, agora)
            temporada.salvar(tp)
        TEMPORADA = {"semana": (tp.get("atual") or {}).get("id"), "inicio": (tp.get("atual") or {}).get("inicio"),
                     "bau": tp.get("bau", 0), "traders": temporada.resumo_atual(tp),
                     "proximas_verbas": temporada.calcular_verbas(tp),
                     "historico": [{"id": s["id"], "lucro_guilda": s["lucro_guilda"],
                                    "traders": {k: {"lucro": v["lucro"], "nota": v["nota"]} for k, v in s["traders"].items()}}
                                   for s in tp["semanas"][-8:]]}
    except Exception as e:
        print("temporada:", e, file=sys.stderr)
    os.makedirs(SITE, exist_ok=True)
    tmp = os.path.join(SITE, "painel.html.tmp")
    open(tmp, "w", encoding="utf-8").write(gerar_html(hist, leituras, agora))
    os.replace(tmp, os.path.join(SITE, "painel.html"))
    salvar_estado(hist, leituras, agora)
    print(f"{agora:%F %T} ok: " + ", ".join(f"{k}={v.get('patrimonio', 'ERRO')}" for k, v in leituras.items()))
    if "--resumo" in sys.argv:
        resumo_whatsapp(hist, leituras, agora)
        print("resumo enviado")


if __name__ == "__main__":
    main()
