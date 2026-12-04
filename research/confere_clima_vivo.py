import os
"""Confere que o clima calculado com candles diarios da corretora (como no ao vivo) bate com o do backtest (disco)."""
import sys
from datetime import timedelta

import ccxt
import pandas as pd

sys.path.insert(0, os.path.join(os.environ.get("LAB", "."), "user_data", "strategies"))
from Clima import BTC_1H, classifica_btc, classifica_btc_cru  # noqa: E402

ex = ccxt.binanceusdm()
velas = ex.fetch_ohlcv("BTC/USDT:USDT", "1d", limit=1000)
d = pd.DataFrame(velas, columns=["date", "open", "high", "low", "close", "volume"])
d["date"] = pd.to_datetime(d["date"], unit="ms", utc=True)
d = d.iloc[:-1]  # freqtrade descarta o candle do dia em andamento
if len(sys.argv) > 1:  # simula quantos dias o bot baixa (ex.: 498)
    d = d.iloc[-int(sys.argv[1]):]
print(f"corretora: {len(d)} dias, {d['date'].iloc[0].date()} -> {d['date'].iloc[-1].date()}")

vivo = classifica_btc_cru(d.set_index("date")[["open", "high", "low", "close"]])
vivo.index = vivo.index + timedelta(days=1)

h = pd.read_feather(os.path.join(os.environ.get("LAB", "."), "user_data", "data", "binance", "futures", BTC_1H)).set_index("date").sort_index()
dia = h.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
disco = classifica_btc(dia)
print(f"disco: ate {dia.index[-1].date()}")

# so compara depois que a janela de 365 dias da corretora esta cheia
ini = d["date"].iloc[0] + timedelta(days=int(sys.argv[2]) if len(sys.argv) > 2 else 400)
comum = vivo.index.intersection(disco.index)
comum = comum[comum >= ini]
a = pd.Series(vivo.reindex(comum).values, index=comum)
b = pd.Series(disco.reindex(comum).values, index=comum)
igual = (a == b)
print(f"dias comparados: {len(comum)} ({comum[0].date()} -> {comum[-1].date()}), iguais: {igual.mean():.1%}")
for dt in comum[~igual][:15]:
    print(f"   {dt.date()} vivo={a[dt]} disco={b[dt]}")
print(f"regime de hoje ({vivo.index[-1].date()}): {vivo.iloc[-1]}")
print("ultimos 10 dias:", ", ".join(f"{i.strftime('%d/%m')}={v}" for i, v in vivo.iloc[-10:].items()))
