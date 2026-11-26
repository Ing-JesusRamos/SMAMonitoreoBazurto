# Arranca main.py en modo --real con todo el codigo real entre medias y
# dobles de prueba SOLO en los bordes fisicos:
#
#   camara       siempre ve el contenedor "rebosando"
#   microfono    ruido fuerte y sostenido, que el sistema lee como gas
#   altavoces    se anota que audio habria sonado, sin reproducir nada
#   correo       servidor SMTP falso que guarda los mensajes
#   ventana      en vez de esperar la tecla 'q', para sola a los N segundos
#
# El .env NUNCA se lee: se inyectan credenciales falsas, asi que no puede
# salir ningun correo de verdad. Al terminar imprime una linea
# RESUMEN_ARNES con lo que salio hacia personas, que lee test_flujo_real.py.

import asyncio
import json
import os
import smtplib
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
# Como si se lanzara main.py desde la raiz: sin tests/ en la ruta de modulos.
sys.path[:] = [str(RAIZ)] + [d for d in sys.path if Path(d or '.').resolve() != RAIZ / 'tests']
os.chdir(RAIZ)

import spade  # noqa: E402

import main  # noqa: E402
from sma import canales_reales, entorno_real  # noqa: E402
from sma.vision import NIVEL_POR_CLASE  # noqa: E402

SEGUNDOS = float(os.environ.get("ARNES_SEGUNDOS", "70"))
CORREOS: list[dict] = []
VOCES: list[str] = []


class OidoFalso:
    nivel_dbfs = -40.0       # por encima de RUIDO_MAXIMO_DBFS: gas al tope
    nivel_max_dbfs = -40.0
    segundos_sobre_umbral = 10.0  # ruido sostenido de sobra
    indicadores = {"segundos_sin_bloques": 0.1, "segundos_clavado": 0.1,
                   "segundos_saturado": 0.0}

    def __init__(self, dispositivo=None):
        pass

    def cerrar(self):
        pass


class OjoFalso:
    def __init__(self, indice=0):
        pass

    def calentar(self):
        pass

    def indicadores(self):
        return {"luminancia": 120.0, "varianza_espacial": 3000.0, "nitidez": 800.0,
                "recorte_alto": 0.0, "fotogramas_identicos": 0.0}

    def leer(self, max_edad=0.0):
        return None

    def cerrar(self):
        pass


class VigiaFalso:
    def __init__(self, ojo, vista, zona):
        self.clase = "rebosando"
        self.confianza = 0.99

    def cerrar(self):
        pass


class VistaFalsa:
    def nivel_llenado(self, clase):
        return NIVEL_POR_CLASE.get(clase, 0.0)


class SmtpFalso:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **k):
        pass

    def login(self, usuario, clave):
        pass

    def send_message(self, mensaje):
        CORREOS.append({"para": mensaje["To"], "asunto": mensaje["Subject"]})


def reproducir_falso(ruta):
    VOCES.append(ruta.name)
    return ruta.exists()


async def ventana_falsa(mercado, detener):
    await asyncio.sleep(SEGUNDOS)
    detener.set()


# La guarda no es decorativa: el servidor XMPP embebido arranca procesos
# hijos, y en Windows cada hijo vuelve a importar este archivo. Sin ella,
# cada hijo arrancaba un segundo sistema y la conexion fallaba siempre.
if __name__ == "__main__":
    entorno_real._Oido = OidoFalso
    entorno_real._Ojo = OjoFalso
    entorno_real._Vigia = VigiaFalso
    entorno_real.ClasificadorContenedor = VistaFalsa
    canales_reales.cargar_env = lambda *a, **k: {
        "SMTP_HOST": "smtp.prueba.invalid", "SMTP_PORT": "465",
        "SMTP_USER": "sma@prueba.invalid", "SMTP_PASSWORD": "no-es-real",
        "CORREO_AUTORIDAD": "autoridad@prueba.invalid",
        "CORREO_MANTENIMIENTO": "tecnico@prueba.invalid",
    }
    canales_reales._reproducir = reproducir_falso
    smtplib.SMTP_SSL = SmtpFalso
    smtplib.SMTP = SmtpFalso
    main._mostrar_camara = ventana_falsa

    sys.argv = ["main.py", "--real"]
    spade.run(main.main(), embedded_xmpp_server=True)
    print("RESUMEN_ARNES " + json.dumps({"correos": CORREOS, "voces": VOCES}))
