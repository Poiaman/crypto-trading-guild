# crypto-trading-guild

Três robôs de *day trade* de cripto competindo **com dinheiro de mentira**, contados como um RPG em pixel art.
Os traders rodam no [Freqtrade](https://www.freqtrade.io) em modo simulação (`dry_run`), um **Juiz** dá nota,
um **Oráculo** (Claude) lê as notícias todo dia e, no domingo, um **Conselho** de agentes de IA propõe ajustes,
que só entram se passarem num exame automático de backtest.
Feito em *vibecoding* com o Claude.

> ⚠️ **Projeto de estudo. Não é recomendação de investimento.** Vem configurado em `dry_run: true`, sem chave de
> corretora. Os números abaixo são simulados. Operar com dinheiro real exige meses de teste e é por sua conta e risco.

![A Guilda dos Traders](docs/guilda.png)

![Fichas dos aventureiros](docs/aventureiros.png)

## Os personagens

| Personagem | Quem é | O que faz |
|---|---|---|
| 🛡️ **Anão Guerreiro** | trader Conservador | BTC/ETH/BNB, stop 0,8%, meta do dia +0,5% / stop do dia −1%, com portão de clima |
| ⚖️ **Elfo Arqueiro** | trader Moderado | 5 pares, meta do dia +1% / −2% |
| 🔥 **Mago do Fogo** | trader Agressivo | 10 pares, meta do dia +2% / −4%, com portão de clima |
| 👑 **Rei da Guilda** | Juiz (`juiz/juiz.py`) | lê os traders pela API do Freqtrade, dá nota (retorno − pior queda em 30 dias), gera a página e manda o resumo das 21h |
| 🔮 **Oráculo** | `oraculo/` (Claude Haiku) | boletim diário às 8h: medo/ganância, preços e manchetes (CoinDesk, Cointelegraph, Decrypt). Só informa |
| 🏛️ **Conselho** | `conselho/conselho.py` (domingo 19h) | cada trader, via Claude, propõe **no máximo 1 mudança**; ela só é aplicada se ganhar nas duas metades dos últimos 12 meses de backtest sem piorar a queda |

Na página, quem tem posição aberta desce para a **dungeon** e luta com monstros. Quem fecha volta ao castelo com o
loot (ou o dano). Ouro = patrimônio, HP = quanto falta para a pior queda permitida, baús = vendas com lucro.

**Portão de clima** (`user_data/strategies/Clima.py`): classifica o BTC diário em Alta, Baixa, Lateral ou **Caos**
(volatilidade entre as 10% maiores do ano). No Caos a dungeon pega fogo e o Anão e o Mago ficam no castelo.
A regra foi escolhida só com dados de 2023-01 a 2024-06 e conferida depois, em 2024-07 em diante (`research/`).

## Estrutura

```
docker-compose.yml        3 traders (Freqtrade) + serviço "freqtrade" para comandos
user_data/                config.json (dry_run), config-futures.json, bots/dt-*.json, strategies/
juiz/                     juiz.py, temporada.py, traders.example.json, site/ (página + assets PixelLab)
conselho/conselho.py      Conselho de domingo (backtests em docker com limite de memória)
oraculo/                  container do Oráculo (API Anthropic)
systemd/                  timers: juiz (10 min), resumo 21h, conselho domingo 19h, servidor da página :8090
research/                 scripts de estudo dos regimes e do portão de clima (pandas, rodar com LAB=<pasta>)
scripts/dados-futuros.sh  baixa os candles de futuros desde 2023
```

## Como rodar

Pré-requisitos: Docker, Python 3.11+ e, se quiser o Oráculo/Conselho, uma chave da API Anthropic.

```bash
git clone https://github.com/Poiaman/crypto-trading-guild /opt/crypto-bot && cd /opt/crypto-bot
cp user_data/config.secrets.example.json user_data/config.secrets.json   # troque usuário, senha e jwt
cp juiz/traders.example.json juiz/traders.json
cp juiz/.env.example juiz/.env                                           # WhatsApp e Oráculo (opcionais)
bash scripts/dados-futuros.sh                                            # candles para o portão de clima
docker compose up -d conservador moderado agressivo

# Juiz, página e Conselho
sudo cp systemd/* /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now juiz.timer juiz-resumo.timer juiz-web.service conselho.timer
# página: http://localhost:8090

# Oráculo (outra máquina ou a mesma)
cd oraculo && cp .env.example .env && docker compose up -d --build
```

O Conselho aceita `--nao-aplica` (só ensaia), `--so <trader>` e `--sem-whatsapp`.

## Segurança

- **Não publique na internet** as portas 8081–8083 (API e FreqUI dos traders) nem a 3027 (Oráculo). Só a página
  estática (:8090) pode ir para fora, atrás de um proxy.
- Os segredos ficam em `user_data/config.secrets.json`, `juiz/.env` e `oraculo/.env`, todos no `.gitignore`.
- Com `ORACULO_TOKEN` definido, o Oráculo só aceita os POST (`/conselho`, `/gerar`) com o header `X-Token`.
  Sem ele, qualquer um na sua rede poderia gastar a sua API.
- O Conselho reinicia os traders (`docker compose restart`) quando aprova uma mudança. A cópia anterior dos
  parâmetros fica em `docs/conselho/`.

## Licença

MIT. Arte gerada no [PixelLab](https://pixellab.ai).
