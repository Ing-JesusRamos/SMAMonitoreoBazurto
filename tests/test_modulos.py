# Cada modulo trae su autocomprobacion en `if __name__ == "__main__"`.
# Aqui se ejecutan todas, cada una en su propio proceso, para que un fallo
# en una no tape a las demas y para que ninguna herede estado de otra.
#
# sma.entorno_real no entra: su autocomprobacion termina abriendo la camara
# y el microfono. Sus funciones puras se prueban en test_flujo_real.py.

import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

MODULOS = [
    "sma.config",
    "sma.entorno",
    "sma.canales",
    "sma.canales_reales",
    "sma.base",
    "sma.persistencia",
    "sma.diagnostico",
    "sma.vision",
    "sma.visor --test",  # sin --test dibuja la base, que en un clon no existe
    "sma.panel --test",  # sin --test levanta el servidor y no termina
    "sma.agentes.alertas",
    "sma.agentes.coordinador",
    "sma.agentes.supervisor",
    "sma.agentes.sensor_aire",
    "sma.agentes.sensor_residuos",
]


MODELO = RAIZ / "modelo" / "clasificador.joblib"


class AutocomprobacionesDeModulos(unittest.TestCase):
    def test_cada_modulo_pasa_su_autocomprobacion(self):
        for modulo in MODULOS:
            with self.subTest(modulo=modulo):
                # El modelo entrenado no se versiona: depende de la caja, la
                # camara y la luz de quien lo entreno. Sin el no hay vision.
                if modulo == "sma.vision" and not MODELO.exists():
                    self.skipTest("falta modelo/clasificador.joblib: entrenalo con herramientas/entrenar.py")
                r = subprocess.run(
                    [sys.executable, "-m", *modulo.split()],
                    cwd=RAIZ, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=180,
                )
                self.assertEqual(
                    r.returncode, 0,
                    f"{modulo} fallo:\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}",
                )


if __name__ == "__main__":
    unittest.main()
