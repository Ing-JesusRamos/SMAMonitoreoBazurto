# El flujo completo en modo simulado, de punta a punta: servidor XMPP,
# los cinco agentes y los tres casos de uso. Se ejecuta main.py tal cual en
# sus tres modos y se comprueba en su salida que ocurrio cada hito.
#
# Las corridas van en serie porque todas levantan el servidor XMPP en el
# mismo puerto. Cada una tarda unos 25 s.

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def correr(*opciones: str) -> str:
    r = subprocess.run(
        [sys.executable, "main.py", *opciones],
        cwd=RAIZ, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    salida = r.stdout + r.stderr
    if r.returncode != 0:
        raise AssertionError(f"main.py {' '.join(opciones)} salio con {r.returncode}:\n{salida[-3000:]}")
    return salida


class Comunes:
    salida = ""

    def test_sin_excepciones(self):
        self.assertNotIn("Traceback", self.salida)

    def test_todos_los_mensajes_llegaron(self):
        # El visor empareja cada ENVIADO con su RECIBIDO en la base.
        self.assertIn(" 0 sin constancia de recepcion", self.salida)

    def test_suscripcion_y_contract_net(self):
        for perf in ("SUBSCRIBE", "CFP", "PROPOSE", "ACCEPT-PROPOSAL"):
            self.assertRegex(self.salida, rf"\n\s+{perf}\s+\d+", f"falta {perf}")


class FlujoNormal(Comunes, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.salida = correr()

    def test_cu01_alertas_emitidas_y_cerradas(self):
        self.assertRegex(self.salida, r"\[alertas\] INFORM\(done\) -> coordinador \| \w+ residuos emitida")
        self.assertRegex(self.salida, r"\[coordinador\] INFORM\(done\) <- alertas \| \w+ EMITIDA")

    def test_cu02_supervisor_audita_sin_incidencias_de_aviso(self):
        self.assertIn("[supervisor] CONFIRM <- alertas", self.salida)
        self.assertNotIn("FAILURE -> coordinador", self.salida)
        self.assertNotIn("ESCALAMIENTO_AGOTADO", self.salida)

    def test_avisos_llegan_a_personas(self):
        m = re.search(r"--- Avisos emitidos a personas: (\d+) ---", self.salida)
        self.assertIsNotNone(m)
        self.assertGreater(int(m.group(1)), 0)


class FlujoCanalCaido(Comunes, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.salida = correr("--canal-caido")

    def test_el_gas_falla_por_el_megafono(self):
        self.assertIn("FAILURE -> coordinador | zona_3 no entregado por ['comunidad']", self.salida)

    def test_los_residuos_siguen_saliendo(self):
        # Solo el megafono esta averiado: el oficio a la autoridad sale.
        self.assertRegex(self.salida, r"INFORM\(done\) -> coordinador \| \w+ residuos emitida")

    def test_escalamiento_con_techo(self):
        for n in (1, 2, 3):
            self.assertIn(f"ALERTA_NO_EMITIDA | alertas: un canal no entrego el aviso de gas (intento {n} de 3)", self.salida)
        self.assertNotIn("(intento 4 de 3)", self.salida)
        self.assertIn("INCIDENCIA ESCALAMIENTO_AGOTADO", self.salida)


class FlujoSensorCaido(Comunes, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.salida = correr("--sensor-caido")

    def test_los_dos_sensores_se_detectan_caidos(self):
        for sensor in ("sensor_aire", "sensor_residuos"):
            self.assertIn(f"INCIDENCIA TIMEOUT_SENSOR | {sensor}", self.salida)

    def test_cadena_de_correccion(self):
        for sensor in ("sensor_aire", "sensor_residuos"):
            self.assertIn(f"REQUEST -> coordinador | recalcular sin {sensor}", self.salida)
            self.assertRegex(self.salida, rf"INFORM\(done\) -> supervisor \| ticket TCK-\d+ para {sensor}")


class ReintentoDeAlgoQueYaNoEsCierto(unittest.TestCase):
    # C-20: el gas falla por el megafono y luego desaparece. El reintento
    # que ordena el supervisor tiene que rechazarse, no repetir la alarma.
    @classmethod
    def setUpClass(cls):
        r = subprocess.run(
            [sys.executable, str(RAIZ / "tests" / "arnes_obsoleto.py")],
            cwd=RAIZ, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        cls.salida = r.stdout + r.stderr
        if r.returncode != 0:
            raise AssertionError(f"el arnes salio con {r.returncode}:\n{cls.salida[-3000:]}")

    def test_el_gas_llego_a_fallar(self):
        self.assertRegex(self.salida, r"FAILURE -> coordinador \| \w+ no entregado por \['comunidad'\]")

    def test_el_coordinador_rechaza_el_reintento(self):
        self.assertRegex(self.salida, r"REFUSE -> supervisor \| \w+ gas ya no es cierto")

    def test_el_supervisor_cierra_el_aviso(self):
        self.assertRegex(self.salida, r"REFUSE <- coordinador \| \w+ gas ya no vigente; aviso cerrado")

    def test_no_se_repite_la_alarma_ni_se_agota_el_techo(self):
        self.assertNotIn("REINTENTO (gas)", self.salida)
        self.assertNotIn("(intento 2 de 3)", self.salida)
        self.assertNotIn("ESCALAMIENTO_AGOTADO", self.salida)

    def test_sin_excepciones(self):
        self.assertNotIn("Traceback", self.salida)


if __name__ == "__main__":
    unittest.main()
