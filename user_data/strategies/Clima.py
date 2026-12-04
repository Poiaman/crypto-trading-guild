# Portao de clima: classifica o regime do BTC (Alta, Baixa, Lateral, Caos) no diario e bloqueia
# entradas conforme o perfil. O regime de um dia usa so dados ate o fechamento do dia anterior.
#
# Duas fontes de dados, mesma regra:
#   - backtest/hyperopt: historico do BTC 1h do disco, agregado em diario (precisa de 1 ano antes
#     do inicio do teste para a regua de volatilidade);
#   - ao vivo/dry-run: candles diarios do BTC baixados da corretora (par informativo "1d",
#     ~1000 dias numa chamada so), atualizados todo dia.
import logging
import os
from datetime import timedelta

import numpy as np
import pandas as pd
import talib
from pandas import DataFrame

from freqtrade.enums import RunMode

logger = logging.getLogger(__name__)

BTC_1H = "BTC_USDT_USDT-1h-futures.feather"
DIAS_MINIMOS = 365 + 60  # janela da volatilidade + aquecimento das medias


def classifica_btc_cru(d: DataFrame, ema=50, slope_dias=10, adx_in=25.0, adx_out=20.0, vol_pct=0.90) -> pd.Series:
    """Regime calculado com o fechamento de cada dia (indice = dia do candle). Vale para o dia SEGUINTE."""
    d = d.copy()
    e = talib.EMA(d["close"], timeperiod=ema)
    slope = e / e.shift(slope_dias) - 1
    adx = talib.ADX(d["high"], d["low"], d["close"], timeperiod=14)
    atrp = talib.ATR(d["high"], d["low"], d["close"], timeperiod=14) / d["close"]
    rank = atrp.rolling(365, min_periods=90).rank(pct=True)

    forte, tendencia = False, []
    for a in adx:
        if np.isnan(a):
            forte = False
        elif not forte and a >= adx_in:
            forte = True
        elif forte and a < adx_out:
            forte = False
        tendencia.append(forte)
    tendencia = pd.Series(tendencia, index=d.index)

    sobe = (d["close"] > e) & (slope > 0)
    desce = (d["close"] < e) & (slope < 0)
    reg = pd.Series(np.where(rank >= vol_pct, "caos",
                    np.where(tendencia & sobe, "alta",
                    np.where(tendencia & desce, "baixa", "lateral"))), index=d.index, dtype=object)
    reg[adx.isna()] = None
    return reg


def classifica_btc(d: DataFrame, **reguas) -> pd.Series:
    """Serie diaria (indice = dia UTC) com o regime valido naquele dia."""
    return classifica_btc_cru(d, **reguas).shift(1)


class ClimaMixin:
    """Misture antes da estrategia: class X(ClimaMixin, DtAgressivo)."""
    fecha_caos = True          # nao abre nada no Caos
    short_lateral = True       # False = nao vende (short) na Lateral
    clima_reguas = dict(ema=50, slope_dias=10, adx_in=25.0, adx_out=20.0, vol_pct=0.90)
    clima_fonte = "btc"
    _clima_cache = None        # backtest: {par: regime}, calculado uma vez
    _clima_vivo = None         # ao vivo: (ultimo dia fechado, serie)

    def _reguas(self) -> dict:
        """CLIMA_REGUAS="ema,adx_in,adx_out,vol_pct" (ex.: "30,20,15,0.85") sobrescreve as reguas (laboratorio)."""
        r = dict(self.clima_reguas)
        env = os.environ.get("CLIMA_REGUAS")
        if env:
            ema, ai, ao, vp = env.split(",")
            r.update(ema=int(ema), adx_in=float(ai), adx_out=float(ao), vol_pct=float(vp))
        return r

    def _ao_vivo(self) -> bool:
        return self.dp.runmode in (RunMode.LIVE, RunMode.DRY_RUN)

    def _par_btc(self) -> str:
        s = self.config["stake_currency"]
        return f"BTC/{s}:{s}" if self.config.get("trading_mode") == "futures" else f"BTC/{s}"

    def informative_pairs(self):
        pares = list(super().informative_pairs())
        if self._ao_vivo():
            pares.append((self._par_btc(), "1d"))
        return pares

    def _fonte(self) -> str:
        """De onde vem o clima: "btc" (padrao), "moeda" (da propria moeda) ou "ambos" (o pior dos dois).
        CLIMA_FONTE no ambiente sobrescreve (laboratorio; ao vivo so "btc" por enquanto)."""
        return os.environ.get("CLIMA_FONTE", self.clima_fonte)

    def _regime_disco(self, par: str) -> pd.Series:
        cache = type(self)._clima_cache
        if cache is None:
            cache = type(self)._clima_cache = {}
        if par not in cache:
            arq = par.replace("/", "_").replace(":", "_") + "-1h-futures.feather"
            h = pd.read_feather(os.path.join(str(self.config["datadir"]), "futures", arq)).set_index("date").sort_index()
            dia = h.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
            cache[par] = classifica_btc(dia, **self._reguas())
        return cache[par]

    def _clima_disco(self, par: str) -> pd.Series:
        fonte = self._fonte()
        btc = self._regime_disco(self._par_btc())
        if fonte == "btc":
            return btc
        moeda = self._regime_disco(par)
        if fonte == "moeda":
            return moeda
        # ambos: Caos se qualquer um estiver em Caos; Lateral se qualquer um estiver em Lateral
        b = btc.reindex(moeda.index)
        return pd.Series(np.where((moeda == "caos") | (b == "caos"), "caos",
                         np.where((moeda == "lateral") | (b == "lateral"), "lateral", moeda)),
                         index=moeda.index, dtype=object).where(moeda.notna())

    def _clima_corretora(self) -> pd.Series:
        d = self.dp.get_pair_dataframe(self._par_btc(), "1d")
        if d is None or d.empty:
            logger.warning("Clima: sem candles diarios do BTC ainda; portao aberto (sem regime).")
            return pd.Series(dtype=object)
        ultimo = d["date"].iloc[-1]
        if self._clima_vivo is None or self._clima_vivo[0] != ultimo:
            if len(d) < DIAS_MINIMOS:
                logger.warning("Clima: so %d dias de BTC (ideal >= %d); regua de volatilidade fica aproximada.",
                               len(d), DIAS_MINIMOS)
            dia = d.set_index("date")[["open", "high", "low", "close"]]
            cru = classifica_btc_cru(dia, **self._reguas())
            cru.index = cru.index + timedelta(days=1)  # fechamento de ontem decide o regime de hoje
            self._clima_vivo = (ultimo, cru)
            logger.info("Clima: regime de %s = %s (%d dias de BTC)", cru.index[-1].date(), cru.iloc[-1], len(d))
        return self._clima_vivo[1]

    def _clima(self, par: str) -> pd.Series:
        if self._ao_vivo():
            if self._fonte() != "btc":
                raise ValueError("Clima ao vivo so suporta CLIMA_FONTE=btc por enquanto")
            return self._clima_corretora()
        return self._clima_disco(par)

    def populate_indicators(self, df: DataFrame, metadata: dict) -> DataFrame:
        df = super().populate_indicators(df, metadata)
        df["clima"] = df["date"].dt.floor("D").map(self._clima(metadata["pair"]))
        return df

    def populate_entry_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        df = super().populate_entry_trend(df, metadata)
        if self.fecha_caos:
            caos = df["clima"] == "caos"
            df.loc[caos, ["enter_long", "enter_short"]] = 0
        if not self.short_lateral:
            df.loc[df["clima"] == "lateral", "enter_short"] = 0
        return df
