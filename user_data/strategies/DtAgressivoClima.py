# Agressivo com portao de clima. Regra escolhida SO pelo periodo de decisao (2023-01 a 2024-06): fora do Caos.
from Clima import ClimaMixin
from DtAgressivo import DtAgressivo


class DtAgressivoClima(ClimaMixin, DtAgressivo):
    fecha_caos = True
    short_lateral = True
