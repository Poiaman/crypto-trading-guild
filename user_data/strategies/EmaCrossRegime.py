"""EmaCross + filtro de regime (embriao da fase 3).

Regime "liberado" = BTC acima da EMA de 200 dias E a EMA de 50 dias subindo.
Fora desse regime o bot nao entra, e posicoes abertas sao encerradas.
Os periodos das medias sao parametros para o hyperopt (otimizar so com dados de 2023).
"""
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.strategy import IStrategy, IntParameter, informative


class EmaCrossRegime(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "1h"
    can_short = False
    minimal_roi = {"0": 100}
    stoploss = -0.08
    process_only_new_candles = True
    startup_candle_count = 200

    fast = IntParameter(10, 40, default=20, space="buy")
    slow = IntParameter(40, 120, default=50, space="buy")
    trend = IntParameter(100, 200, default=200, space="buy", optimize=False)

    @informative("1d", "BTC/{stake}")
    def populate_indicators_btc_1d(self, df: DataFrame, metadata: dict) -> DataFrame:
        df["ema200"] = ta.EMA(df, timeperiod=200)
        df["ema50"] = ta.EMA(df, timeperiod=50)
        df["regime_ok"] = ((df["close"] > df["ema200"]) & (df["ema50"] > df["ema50"].shift(5))).astype(int)
        return df

    def populate_indicators(self, df: DataFrame, metadata: dict) -> DataFrame:
        for p in sorted(set(self.fast.range) | set(self.slow.range) | set(self.trend.range)):
            df[f"ema_{p}"] = ta.EMA(df, timeperiod=p)
        return df

    def populate_entry_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        f, s, t = df[f"ema_{self.fast.value}"], df[f"ema_{self.slow.value}"], df[f"ema_{self.trend.value}"]
        cross_up = (f > s) & (f.shift(1) <= s.shift(1))
        df.loc[cross_up & (df["close"] > t) & (df["btc_usdt_regime_ok_1d"] == 1) & (df["volume"] > 0), "enter_long"] = 1
        return df

    def populate_exit_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        f, s = df[f"ema_{self.fast.value}"], df[f"ema_{self.slow.value}"]
        cross_down = (f < s) & (f.shift(1) >= s.shift(1))
        df.loc[cross_down | (df["btc_usdt_regime_ok_1d"] == 0), "exit_long"] = 1
        return df
