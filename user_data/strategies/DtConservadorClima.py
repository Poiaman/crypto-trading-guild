# Conservador com portao de clima. Regras escolhidas SO pelo periodo de decisao (2023-01 a 2024-06):
# fora do Caos e sem short na Lateral.
from Clima import ClimaMixin
from DtConservador import DtConservador


class DtConservadorClima(ClimaMixin, DtConservador):
    fecha_caos = True
    short_lateral = False
