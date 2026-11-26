# El modo --real sin hardware. Dos niveles:
#
# 1. Las funciones puras de entorno_real (medir una imagen, traducir el
#    ruido a ppm), que son las que mas facil se rompen sin que nadie lo vea.
# 2. El sistema completo con `arnes_real.py`: main.py --real de verdad, con
#    dobles solo en camara, microfono, altavoces y servidor de correo. Tarda
#    unos 90 s.
#
# Lo que NO cubre: que la camara, el microfono y los altavoces de este
# equipo funcionen. Eso solo se comprueba con el hardware delante.

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from sma import config, entorno_real  # noqa: E402
from sma.entorno import MercadoBazurto  # noqa: E402


class FuncionesPurasDelEntornoReal(unittest.TestCase):
    def test_indicadores_de_imagen(self):
        entorno_real._comprobar_indicadores_imagen()

    def test_un_grito_calibrado_cruza_el_umbral_de_gas(self):
        entorno_real._comprobar_pico(grito_dbfs=-47.3, umbral_ppm=config.UMBRAL_GAS_PELIGROSO)

    def test_el_gas_sostenido_se_mide_en_el_microfono(self):
        entorno_real._comprobar_racha()

    def test_la_vista_en_vivo_sirve_jpeg_solo_en_local(self):
        import urllib.error
        import urllib.request

        import numpy as np

        t = entorno_real._Transmision(lambda: np.full((360, 640, 3), 120, np.uint8), puerto=0)
        try:
            self.assertEqual(t._srv.server_address[0], "127.0.0.1", "la imagen no sale del equipo")
            with urllib.request.urlopen(f"http://127.0.0.1:{t.puerto}/camara.mjpg", timeout=5) as r:
                self.assertIn("multipart/x-mixed-replace", r.headers["Content-Type"])
                trozo = r.read(4096)
            self.assertIn(b"--frame", trozo)
            self.assertIn(b"\xff\xd8", trozo, "debe llegar un JPEG")
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(f"http://127.0.0.1:{t.puerto}/otra", timeout=5)
        finally:
            t.cerrar()

    def test_mercado_real_ofrece_lo_mismo_que_el_simulado(self):
        # Los agentes no saben en que modo corren: todo lo que llaman en el
        # entorno simulado tiene que existir en el real.
        publicos = {n for n in dir(MercadoBazurto) if not n.startswith("_")}
        faltan = publicos - set(dir(entorno_real.MercadoReal))
        self.assertEqual(faltan, set())


class FlujoRealConDobles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run(
            [sys.executable, str(RAIZ / "tests" / "arnes_real.py")],
            cwd=RAIZ, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=400,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        cls.salida = r.stdout + r.stderr
        if r.returncode != 0:
            raise AssertionError(f"el arnes salio con {r.returncode}:\n{cls.salida[-3000:]}")
        linea = next(
            (l for l in r.stdout.splitlines() if l.startswith("RESUMEN_ARNES ")), None
        )
        if linea is None:
            raise AssertionError(f"el arnes no imprimio su resumen:\n{cls.salida[-3000:]}")
        cls.resumen = json.loads(linea.removeprefix("RESUMEN_ARNES "))

    def test_sin_excepciones(self):
        self.assertNotIn("Traceback", self.salida)

    def test_correo_activo_con_credenciales_falsas(self):
        self.assertIn("[canales] correo ACTIVO", self.salida)

    def test_el_contenedor_rebosando_llega_a_la_autoridad(self):
        para = {c["para"] for c in self.resumen["correos"]}
        self.assertIn("autoridad@prueba.invalid", para)

    def test_el_gas_suena_por_los_altavoces(self):
        self.assertTrue(
            any(v.startswith("gas_") for v in self.resumen["voces"]),
            f"no sono ningun aviso de gas: {self.resumen['voces']}",
        )

    def test_los_audios_que_sonaron_existen(self):
        faltan = [v for v in self.resumen["voces"] if not (RAIZ / "audio" / v).exists()]
        self.assertEqual(faltan, [])

    def test_sensores_sanos_no_abren_tickets(self):
        # Camara y microfono falsos estan sanos: nadie debe darlos por averiados.
        self.assertNotIn("tecnico@prueba.invalid", {c["para"] for c in self.resumen["correos"]})
        self.assertNotIn("SENSOR_AVERIADO", self.salida)

    def test_el_supervisor_entro_y_audito(self):
        self.assertIn("ciclo de supervision", self.salida)
        self.assertIn(" 0 sin constancia de recepcion", self.salida)


if __name__ == "__main__":
    unittest.main()
