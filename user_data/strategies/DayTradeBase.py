# Day trade nas duas pontas (futuros, alavancagem 1x, dry-run).
# Entrada: tendência no 1h + cruzamento de médias no 15m com RSI (e volume).
# Saída (custom_exit): alvo, stop, tempo máximo e regras do dia:
#   - meta do dia batida  -> não abre mais nada até amanhã
#   - stop do dia batido  -> fecha o que está aberto e não abre mais nada até amanhã
# Parâmetros otimizáveis: o otimizador só vê 2023; 2024 em diante é a prova.
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import (BooleanParameter, DecimalParameter, IntParameter, IStrategy,
                                merge_informative_pair)

FUSO = ZoneInfo("America/Sao_Paulo")


class DayTradeBase(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "15m"
    inf_tf = "1h"
    can_short = True
    startup_candle_count = 400
    process_only_new_candles = True
    use_exit_signal = True          # necessário para o custom_exit rodar
    minimal_roi = {"0": 10}         # alvo é tratado no custom_exit
    stoploss = -0.15                # rede de segurança; o stop real está no custom_exit

    # regras do dia (fixas por perfil, escolhidas pelo dono)
    meta_dia = 0.01
    stop_dia = 0.02

    # otimizáveis
    ema_r = IntParameter(5, 15, default=9, space="buy")
    ema_l = IntParameter(18, 60, default=21, space="buy")
    tend_ema = IntParameter(20, 100, default=50, space="buy")
    rsi_min = IntParameter(30, 60, default=45, space="buy")
    rsi_max = IntParameter(60, 85, default=70, space="buy")
    usa_volume = BooleanParameter(default=True, space="buy")
    # v3: stop curto e alvo sempre >= 2x o stop (o Agressivo da v2 mostrou que só isso sobrevive às taxas)
    stop = DecimalParameter(0.004, 0.015, default=0.008, decimals=3, space="sell")
    rr = DecimalParameter(2.0, 6.0, default=3.0, decimals=1, space="sell")
    horas_max = IntParameter(2, 24, default=8, space="sell")

    def informative_pairs(self):
        return [(p, self.inf_tf) for p in self.dp.current_whitelist()]

    def populate_indicators(self, df: DataFrame, metadata: dict) -> DataFrame:
        inf = self.dp.get_pair_dataframe(metadata["pair"], self.inf_tf)
        for n in range(20, 101, 10):
            e = ta.EMA(inf, timeperiod=n)
            t = (inf["close"] > e).astype(int) - (inf["close"] < e).astype(int)
            t = t.where(((e > e.shift(3)) & (t == 1)) | ((e < e.shift(3)) & (t == -1)), 0)
            inf[f"tend{n}"] = t
        df = merge_informative_pair(df, inf[["date"] + [f"tend{n}" for n in range(20, 101, 10)]],
                                    self.timeframe, self.inf_tf, ffill=True)
        for n in set(self.ema_r.range) | set(self.ema_l.range):
            df[f"ema{n}"] = ta.EMA(df, timeperiod=n)
        df["rsi"] = ta.RSI(df, timeperiod=14)
        df["vol_ma"] = df["volume"].rolling(20).mean()
        return df

    def populate_entry_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        r, l = df[f"ema{self.ema_r.value}"], df[f"ema{self.ema_l.value}"]
        tend = df[f"tend{round(self.tend_ema.value / 10) * 10}_{self.inf_tf}"]
        sobe = (r > l) & (r.shift(1) <= l.shift(1))
        desce = (r < l) & (r.shift(1) >= l.shift(1))
        vol = (df["volume"] > df["vol_ma"]) if self.usa_volume.value else True
        lo, hi = self.rsi_min.value, self.rsi_max.value
        df.loc[sobe & (tend == 1) & df["rsi"].between(lo, hi) & vol, ["enter_long", "enter_tag"]] = (1, "tendencia_alta")
        df.loc[desce & (tend == -1) & df["rsi"].between(100 - hi, 100 - lo) & vol, ["enter_short", "enter_tag"]] = (1, "tendencia_baixa")
        return df

    def populate_exit_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        return df

    def leverage(self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kw):
        return 1.0

    # ---------- regras do dia ----------
    def _dia(self, agora: datetime):
        """(resultado do dia em USDT, saldo no começo do dia)"""
        ini = agora.astimezone(FUSO).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        fechados = Trade.get_trades_proxy(is_open=False, close_date=ini)
        dia = sum((t.close_profit_abs or 0.0) for t in fechados)
        total = self.wallets.get_total(self.config["stake_currency"]) if self.wallets else 1000.0
        return dia, max(total - dia, 1e-9)

    def confirm_trade_entry(self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kw) -> bool:
        dia, base = self._dia(current_time)
        if dia >= self.meta_dia * base:      # bateu a meta: comemora
            return False
        if dia <= -self.stop_dia * base:     # stop do dia: de castigo
            return False
        return True

    def custom_exit(self, pair, trade: Trade, current_time, current_rate, current_profit, **kw):
        if current_profit >= self.stop.value * self.rr.value:
            return "alvo"
        if current_profit <= -self.stop.value:
            return "stop"
        if current_time - trade.open_date_utc > timedelta(hours=self.horas_max.value):
            return "tempo_esgotado"
        dia, base = self._dia(current_time)
        if dia + current_profit * trade.stake_amount <= -self.stop_dia * base:
            return "stop_do_dia"
        return None
