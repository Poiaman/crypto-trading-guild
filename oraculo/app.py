"""Oraculo da Guilda: boletim diario do mercado cripto (somente informativo, nao mexe nos bots)
e porta-voz do Conselho de domingo (POST /conselho: o aventureiro propoe no maximo 1 mudanca;
quem testa e aplica e o conselho.py no servidor dos traders).

Todo dia as HORA_BOLETIM (e ao iniciar, se nao houver boletim de hoje):
  1) junta dados publicos: medo/ganancia (alternative.me), precos 24h (Binance), manchetes (RSS);
  2) pede ao Claude Haiku um boletim curto em pt-BR, no tom de oraculo de RPG, em JSON;
  3) serve em GET /boletim.json (o Juiz busca de hora em hora).
Gasto registrado em /usage/oraculo.csv (aparece no painel claude-credito).
"""
import csv
import datetime as dt
import json
import os
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import anthropic

TZ = ZoneInfo(os.environ.get("TZ", "America/Sao_Paulo"))
MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
PRICE = (0.10, 0.50)  # USD por milhao de tokens (entrada, saida)
USAGE_LOG = os.environ.get("USAGE_LOG", "/usage/oraculo.csv")
DATA = os.environ.get("DATA_DIR", "/data")
HORA = int(os.environ.get("HORA_BOLETIM", "8"))
PORTA = int(os.environ.get("PORTA", "8000"))
FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
]
MOEDAS = ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "SUI"]
UA = {"User-Agent": "Mozilla/5.0 (oraculo-guilda)"}

SISTEMA = """Voce e o Oraculo da Guilda dos Traders, um jogo de RPG que acompanha robos de trade com dinheiro de mentira.
Escreva em portugues do Brasil, curto e claro, com um leve tom de oraculo de fantasia (sem exagero).
Voce NAO da conselho financeiro e NAO manda comprar ou vender: apenas descreve o clima do mercado e os riscos do dia.
Baseie-se SOMENTE nos dados fornecidos; se algo nao esta nos dados, nao invente.
As manchetes chegam em ingles: tudo o que voce publicar deve estar em portugues, inclusive os titulos dos destaques.
Publique o boletim usando a ferramenta publicar_boletim."""
FERRAMENTA = {
    "name": "publicar_boletim",
    "description": "Publica o boletim do dia na Guilda.",
    "input_schema": {
        "type": "object",
        "properties": {
            "profecia": {"type": "string", "maxLength": 70, "description": "frase CURTA (no maximo 60 caracteres) para o balao do oraculo"},
            "resumo": {"type": "string", "description": "2 a 3 frases sobre o clima do mercado hoje"},
            "risco": {"type": "string", "enum": ["baixo", "medio", "alto"]},
            "motivo_risco": {"type": "string", "description": "1 frase"},
            "destaques": {"type": "array", "minItems": 3, "maxItems": 5, "description": "manchetes mais relevantes para cripto",
                          "items": {"type": "object", "properties": {
                              "titulo_traduzido_pt_br": {"type": "string", "description": "a manchete traduzida para o portugues do Brasil e resumida (as manchetes originais estao em ingles: TRADUZA)"},
                              "fonte": {"type": "string"},
                              "impacto": {"type": "string", "enum": ["positivo", "negativo", "neutro"]}},
                              "required": ["titulo_traduzido_pt_br", "fonte", "impacto"]}},
        },
        "required": ["profecia", "resumo", "risco", "motivo_risco", "destaques"],
    },
}


def agora():
    return dt.datetime.now(TZ)


def http(url, timeout=20):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def medo_ganancia():
    try:
        d = json.loads(http("https://api.alternative.me/fng/?limit=2"))["data"]
        return {"hoje": int(d[0]["value"]), "classe": d[0]["value_classification"],
                "ontem": int(d[1]["value"]) if len(d) > 1 else None}
    except Exception as e:
        return {"erro": str(e)[:80]}


def precos():
    out = {}
    try:
        tick = json.loads(http("https://api.binance.com/api/v3/ticker/24hr"))
        idx = {t["symbol"]: t for t in tick}
        for m in MOEDAS:
            t = idx.get(m + "USDT")
            if t:
                out[m] = {"preco": float(t["lastPrice"]), "var24h": round(float(t["priceChangePercent"]), 2)}
    except Exception as e:
        out["erro"] = str(e)[:80]
    return out


def manchetes(horas=30, maximo=25):
    lim, itens = agora() - dt.timedelta(hours=horas), []
    for fonte, url in FEEDS:
        try:
            raiz = ET.fromstring(http(url))
        except Exception:
            continue
        for it in raiz.iter("item"):
            titulo = (it.findtext("title") or "").strip()
            data = it.findtext("pubDate")
            try:
                quando = parsedate_to_datetime(data).astimezone(TZ) if data else None
            except Exception:
                quando = None
            if titulo and (quando is None or quando >= lim):
                itens.append({"fonte": fonte, "titulo": re.sub(r"\s+", " ", titulo),
                              "quando": quando.strftime("%d/%m %H:%M") if quando else ""})
    itens.sort(key=lambda x: x["quando"], reverse=True)
    return itens[:maximo]


def registra_gasto(msg, segundos):
    custo = msg.usage.input_tokens / 1e6 * PRICE[0] + msg.usage.output_tokens / 1e6 * PRICE[1]
    novo = not os.path.exists(USAGE_LOG)
    with open(USAGE_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if novo:
            w.writerow(["data", "modelo", "tokens_entrada", "tokens_saida", "custo_usd", "segundos"])
        w.writerow([agora().strftime("%Y-%m-%d %H:%M"), msg.model, msg.usage.input_tokens,
                    msg.usage.output_tokens, f"{custo:.6f}", round(segundos, 1)])


def gerar_boletim():
    dados = {"data": agora().strftime("%d/%m/%Y"), "medo_ganancia": medo_ganancia(), "precos_24h": precos(),
             "manchetes": manchetes()}
    t0 = time.time()
    msg = anthropic.Anthropic(timeout=120).messages.create(
        model=MODEL, max_tokens=1200, system=SISTEMA, tools=[FERRAMENTA],
        tool_choice={"type": "tool", "name": "publicar_boletim"},
        messages=[{"role": "user", "content": "Dados de hoje:\n" + json.dumps(dados, ensure_ascii=False)}])
    registra_gasto(msg, time.time() - t0)
    b = next(dict(c.input) for c in msg.content if c.type == "tool_use")
    for d in b.get("destaques", []):
        d["titulo"] = d.pop("titulo_traduzido_pt_br", d.get("titulo", ""))
    b["risco"] = b.get("risco") if b.get("risco") in ("baixo", "medio", "alto") else "medio"
    b.update(gerado=agora().isoformat(timespec="minutes"), dia=agora().date().isoformat(),
             medo_ganancia=dados["medo_ganancia"], precos=dados["precos_24h"], n_manchetes=len(dados["manchetes"]))
    tmp = os.path.join(DATA, "boletim.json.tmp")
    json.dump(b, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(DATA, "boletim.json"))
    # historico simples (um arquivo por dia)
    json.dump(b, open(os.path.join(DATA, f"boletim-{b['dia']}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{agora():%F %T} boletim gerado: risco {b['risco']} | {b.get('profecia')}", flush=True)
    return b


# ---------------- Conselho de domingo: cada aventureiro propoe no maximo 1 mudanca ----------------
MODELO_CONSELHO = os.environ.get("CLAUDE_MODEL_CONSELHO", "claude-opus-5-5")
PRECOS = {"claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0)}
SISTEMA_CONSELHO = """Voce e {nome}, um aventureiro da Guilda dos Traders: um robo de day trade com dinheiro de mentira (dry-run).
Perfil: {perfil}
Todo domingo voce revisa a sua semana e pode propor NO MAXIMO UMA mudanca em UM parametro da sua estrategia.
A proposta passa por um exame automatico de backtest (duas metades dos ultimos 12 meses); so entra se melhorar o lucro nas duas metades sem piorar a queda maxima. Propostas ruins sao reprovadas, entao prefira mudancas com uma razao clara nos dados.
Regras do seu perfil sao imutaveis (moedas, meta e stop do dia, portao de clima, alavancagem): voce so pode mexer nos parametros listados, dentro das faixas dadas.
Nao mudar nada e uma resposta valida e muitas vezes a melhor: uma semana ruim isolada nao prova nada.
Escreva em portugues do Brasil, no tom do seu personagem, de forma curta.
Responda SEMPRE chamando a ferramenta registrar_decisao exatamente uma vez."""
FERRAMENTA_CONSELHO = {
    "name": "registrar_decisao",
    "description": "Registra a decisao de domingo do aventureiro: manter tudo ou propor 1 mudanca de parametro.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "analise": {"type": "string", "description": "2 a 4 frases: o que funcionou e o que nao funcionou na semana, com numeros"},
            "muda": {"type": "boolean", "description": "true para propor uma mudanca, false para manter tudo"},
            "parametro": {"type": "string", "enum": ["nenhum", "ema_r", "ema_l", "tend_ema", "rsi_min", "rsi_max",
                                                     "usa_volume", "stop", "rr", "horas_max"]},
            "novo_valor": {"type": "number", "description": "novo valor (usa_volume: 1 ou 0); se muda=false, repita 0"},
            "motivo": {"type": "string", "description": "1 a 2 frases explicando por que essa mudanca deve ajudar"},
            "fala": {"type": "string", "description": "frase curta (ate 60 caracteres) do personagem para o balao do jogo"},
        },
        "required": ["analise", "muda", "parametro", "novo_valor", "motivo", "fala"],
    },
}


def registra_gasto_modelo(msg, segundos, arquivo):
    preco = PRECOS.get(msg.model, PRECOS["claude-opus-5-5"])
    custo = msg.usage.input_tokens / 1e6 * preco[0] + msg.usage.output_tokens / 1e6 * preco[1]
    novo = not os.path.exists(arquivo)
    with open(arquivo, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if novo:
            w.writerow(["data", "modelo", "tokens_entrada", "tokens_saida", "custo_usd", "segundos"])
        w.writerow([agora().strftime("%Y-%m-%d %H:%M"), msg.model, msg.usage.input_tokens,
                    msg.usage.output_tokens, f"{custo:.6f}", round(segundos, 1)])


def conselho(dossie: dict) -> dict:
    """dossie: {nome, perfil, ...dados da semana}. Devolve a decisao (ou muda=false se o modelo nao usar a ferramenta)."""
    sistema = SISTEMA_CONSELHO.format(nome=dossie.get("nome", "?"), perfil=dossie.get("perfil", "?"))
    cliente = anthropic.Anthropic(timeout=300)
    pedido = [{"role": "user", "content": "Seu dossie da semana (JSON):\n" + json.dumps(dossie, ensure_ascii=False)}]
    for tentativa in range(2):
        t0 = time.time()
        msg = cliente.beta.messages.create(
            model=MODELO_CONSELHO, max_tokens=16000, system=sistema, tools=[FERRAMENTA_CONSELHO],
            tool_choice={"type": "auto"}, output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", messages=pedido)
        registra_gasto_modelo(msg, time.time() - t0, USAGE_LOG.replace("oraculo.csv", "conselho.csv"))
        if msg.stop_reason == "refusal":
            return {"muda": False, "parametro": "nenhum", "novo_valor": 0, "analise": "", "motivo": "recusado pelo modelo",
                    "fala": "hoje não…", "modelo": msg.model}
        uso = next((c for c in msg.content if c.type == "tool_use" and c.name == "registrar_decisao"), None)
        if uso:
            d = dict(uso.input)
            d["modelo"] = msg.model
            return d
        pedido = pedido + [{"role": "assistant", "content": msg.content},
                           {"role": "user", "content": "Registre a decisao chamando a ferramenta registrar_decisao."}]
    return {"muda": False, "parametro": "nenhum", "novo_valor": 0, "analise": "", "motivo": "sem resposta valida",
            "fala": "…", "modelo": MODELO_CONSELHO}


def boletim_atual():
    try:
        return json.load(open(os.path.join(DATA, "boletim.json"), encoding="utf-8"))
    except Exception:
        return None


def agenda():
    while True:
        b, h = boletim_atual(), agora()
        if (not b or b.get("dia") != h.date().isoformat()) and h.hour >= HORA:
            try:
                gerar_boletim()
            except Exception as e:
                print(f"{h:%F %T} erro ao gerar boletim: {e}", flush=True)
                time.sleep(600)  # tenta de novo em 10 min
                continue
        time.sleep(120)


class Handler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        corpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path.startswith("/boletim.json"):
            b = boletim_atual()
            self._json(200 if b else 404, b or {"erro": "ainda sem boletim"})
        elif self.path.startswith("/boletins"):  # boletins dos ultimos 7 dias (para o conselho de domingo)
            arqs = sorted(f for f in os.listdir(DATA) if f.startswith("boletim-"))[-7:]
            out = []
            for f in arqs:
                try:
                    b = json.load(open(os.path.join(DATA, f), encoding="utf-8"))
                    out.append({k: b.get(k) for k in ("dia", "profecia", "resumo", "risco", "medo_ganancia")})
                except Exception:
                    pass
            self._json(200, out)
        elif self.path.startswith("/saude"):
            self._json(200, {"ok": True, "boletim": (boletim_atual() or {}).get("gerado")})
        else:
            self._json(404, {"erro": "use /boletim.json"})

    def do_POST(self):
        # POST gasta API (o Conselho usa um modelo caro): com ORACULO_TOKEN definido, exige o header X-Token
        token = os.environ.get("ORACULO_TOKEN", "")
        if token and not hmac.compare_digest(self.headers.get("X-Token", "").encode(), token.encode()):
            self._json(403, {"erro": "token invalido"})
            return
        if self.path.startswith("/conselho"):
            try:
                n = int(self.headers.get("Content-Length", 0))
                self._json(200, conselho(json.loads(self.rfile.read(n))))
            except Exception as e:
                self._json(500, {"erro": str(e)[:300]})
        elif self.path.startswith("/gerar"):  # forca um boletim novo (manutencao)
            try:
                self._json(200, gerar_boletim())
            except Exception as e:
                self._json(500, {"erro": str(e)[:200]})
        else:
            self._json(404, {"erro": "?"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    threading.Thread(target=agenda, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORTA), Handler).serve_forever()
