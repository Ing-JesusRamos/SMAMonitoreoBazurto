import os
import smtplib
import ssl
import unicodedata
from email.message import EmailMessage
from pathlib import Path

from sma.canales import Canal
from sma.entorno import MercadoBazurto

RUTA_ENV = Path(__file__).resolve().parent.parent / ".env"

# Las locuciones pregrabadas. Se generan una vez y se versionan junto al
# codigo; el sistema solo las reproduce. Son dos plantillas de aviso por
# tres zonas, y el nombre de cada archivo es <tipo>_<zona>.wav.
RUTA_AUDIO = Path(__file__).resolve().parent.parent / "audio"


def cargar_env(ruta: Path = RUTA_ENV) -> dict[str, str]:
    valores: dict[str, str] = {}
    if not ruta.exists():
        return valores
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        # Se saltan las lineas vacias, los comentarios y cualquier cosa que
        # no tenga forma de clave=valor.
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, _, valor = linea.partition("=")
        # Las comillas alrededor del valor se quitan: son habituales en un
        # .env y no forman parte del dato.
        valores[clave.strip()] = valor.strip().strip('"').strip("'")
    return valores


def _slug(nombre: str) -> str:
    palabra = nombre.strip().split()[0]
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", palabra)
        if not unicodedata.combining(c)
    )
    return sin_tildes.lower()


def _reproducir(ruta: Path) -> bool:
    # Los imports van dentro de la funcion para que el modulo se pueda
    # importar y autocomprobar en un equipo sin las dependencias del modo
    # real instaladas.
    import wave

    import numpy as np
    import sounddevice as sd

    try:
        with wave.open(str(ruta), "rb") as w:
            if w.getsampwidth() != 2:
                print(f"   [voz] {ruta.name} no es PCM de 16 bits")
                return False
            crudo = w.readframes(w.getnframes())
            muestras = np.frombuffer(crudo, dtype=np.int16)
            sd.play(muestras.reshape(-1, w.getnchannels()), w.getframerate())
            sd.wait()
        return True
    except Exception as e:  # noqa: BLE001 - cualquier fallo de audio es "no locuto"
        print(f"   [voz] fallo al reproducir {ruta.name}: {type(e).__name__}: {e}")
        return False


class MegafonoVoz(Canal):
    nombre = "comunidad"
    prefijo = "VOZ"

    def __init__(self, mercado=None) -> None:
        super().__init__()
        # Los nombres de las zonas se leen del entorno, no se escriben a
        # mano: anadir una zona al mercado no obliga a tocar este archivo.
        # Sin mercado -el caso de la autocomprobacion- el canal se construye
        # igual y declara que no puede locutar, que es lo correcto.
        self.zonas = (
            {z.nombre: _slug(z.nombre) for z in mercado.zonas} if mercado else {}
        )

    def _archivo(self, texto: str) -> Path | None:
        # El tipo de aviso se deduce del texto porque `_entregar()` recibe
        # solo el aviso ya redactado: la clase Canal no transporta el tipo de
        # evento, y anadirlo a su firma obligaria a tocar los cinco canales
        # para que lo aprovechara uno.
        tipo = "gas" if texto.lstrip().startswith("ATENCION. ALERTA") else "limpieza"
        for nombre, slug in self.zonas.items():
            if nombre in texto:
                return RUTA_AUDIO / f"{tipo}_{slug}.wav"
        return None

    def _entregar(self, destino: str, texto: str) -> bool:
        ruta = self._archivo(texto)
        if ruta is None:
            print("   [voz] el aviso no menciona ninguna zona conocida; NO se locuto")
            return False
        if not ruta.exists():
            print(f"   [voz] falta audio/{ruta.name}; NO se locuto")
            print("   [voz] el texto a locutar es la plantilla de alertas.py")
            return False
        print(f"   [voz] locutando {ruta.name}...")
        return _reproducir(ruta)



class CanalCorreo(Canal):
    def __init__(self, nombre: str, prefijo: str, destinatario: str, env: dict) -> None:
        super().__init__()
        self.nombre = nombre
        self.prefijo = prefijo
        self.destinatario = destinatario
        self.host = env["SMTP_HOST"]
        self.puerto = int(env.get("SMTP_PORT", "465"))
        self.usuario = env["SMTP_USER"]
        self._clave = env["SMTP_PASSWORD"]

    def _entregar(self, destino: str, texto: str) -> bool:
        mensaje = EmailMessage()
        # El asunto es la primera linea del aviso, que las plantillas del
        # agente de alertas ya redactan como titular.
        mensaje["Subject"] = f"[SMA Bazurto] {texto.splitlines()[0][:120]}"
        mensaje["From"] = self.usuario
        mensaje["To"] = self.destinatario
        mensaje.set_content(
            texto
            + "\n\n--\nMensaje automatico de SMAMonitoreoBazurto.\n"
            f"Destinatario declarado: {destino}\n"
        )

        print(f"   [correo] enviando a {self.destinatario}...")
        try:
            contexto = ssl.create_default_context()
            # Los dos puertos habituales funcionan distinto: el 587 empieza
            # en claro y sube a cifrado con starttls, y el 465 va cifrado
            # desde el principio. Usar el modo de uno con el puerto del otro
            # da un error de SSL bastante confuso.
            if self.puerto == 587:
                with smtplib.SMTP(self.host, self.puerto, timeout=30) as s:
                    s.starttls(context=contexto)
                    s.login(self.usuario, self._clave)
                    s.send_message(mensaje)
            else:
                with smtplib.SMTP_SSL(self.host, self.puerto, context=contexto, timeout=30) as s:
                    s.login(self.usuario, self._clave)
                    s.send_message(mensaje)
        except Exception as e:
            # La captura es ancha a proposito: un fallo de red o de
            # credenciales no debe tumbar al agente, pero TIENE que notarse.
            # Devolver False hace que no se genere radicado y que el sistema
            # diga que no aviso, en lugar de seguir como si nada.
            print(f"   [correo] fallo el envio: {type(e).__name__}: {e}")
            return False
        return True


class CanalCorreoNoConfigurado(Canal):
    def __init__(self, nombre: str, prefijo: str, motivo: str) -> None:
        super().__init__()
        self.nombre = nombre
        self.prefijo = prefijo
        self.motivo = motivo

    def _entregar(self, destino: str, texto: str) -> bool:
        print(f"\n   +--- CORREO NO ENVIADO ({self.nombre}) -> {destino} ---")
        print(f"   | motivo: {self.motivo}")
        for linea in texto.splitlines():
            print(f"   | {linea}")
        print("   +" + "-" * 52 + "\n")
        return False


def canales_reales(mercado=None) -> dict[str, Canal]:
    env = cargar_env()
    faltan = [
        c for c in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD") if not env.get(c)
    ]

    if faltan:
        motivo = f"faltan en .env: {', '.join(faltan)}"
        correo_autoridad: Canal = CanalCorreoNoConfigurado("autoridad", "OF", motivo)
        correo_tecnico: Canal = CanalCorreoNoConfigurado("mantenimiento", "TCK", motivo)
        print(f"[canales] correo DESACTIVADO: {motivo}")
    else:
        # Si no se indica a quien escribir, se escribe a la propia cuenta.
        # Asi se puede probar el canal sin molestar a nadie.
        destino_autoridad = env.get("CORREO_AUTORIDAD", env["SMTP_USER"])
        destino_tecnico = env.get("CORREO_MANTENIMIENTO", env["SMTP_USER"])
        correo_autoridad = CanalCorreo("autoridad", "OF", destino_autoridad, env)
        correo_tecnico = CanalCorreo("mantenimiento", "TCK", destino_tecnico, env)
        print(
            f"[canales] correo ACTIVO | autoridad={destino_autoridad} "
            f"| mantenimiento={destino_tecnico}"
        )

    return {
        "comunidad": MegafonoVoz(mercado),
        "autoridad": correo_autoridad,
        "mantenimiento": correo_tecnico,
    }


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.canales_reales [--hablar]`.
    # Sin --hablar no habla ni envia nada.
    import sys

    # Emitir escribe en `emision`, asi que la comprobacion monta una base
    # temporal. Sin esto pasaria igual -el fallo de registro no sube- pero
    # avisando de que no registro, y entonces no estaria probando el camino
    # de verdad.
    import asyncio as _asyncio
    import tempfile as _tempfile
    from pathlib import Path as _Path

    from sma import config as _config, persistencia as _persistencia

    _tmp = _Path(_tempfile.gettempdir()) / "bazurto_canales_reales_test.db"
    _tmp.unlink(missing_ok=True)
    _config.RUTA_BD = str(_tmp)
    _asyncio.run(_persistencia.iniciar(str(_tmp)))


    env = cargar_env()
    print(f".env: {'encontrado' if RUTA_ENV.exists() else 'NO existe'} ({RUTA_ENV})")
    # Se imprimen los NOMBRES de las claves leidas, nunca los valores: uno
    # de ellos es una contrasena.
    print(f"claves leidas: {sorted(env)}")

    sin_credenciales = CanalCorreoNoConfigurado("autoridad", "OF", "prueba")
    assert sin_credenciales.emitir("alguien", "texto") is None, (
        "un canal no configurado debe declarar que NO entrego"
    )
    assert sin_credenciales.enviados == [], "lo no entregado no deja traza"

    # Con mercado, porque el megafono necesita los nombres de las zonas
    # para localizar el audio de cada aviso.
    canales = canales_reales(MercadoBazurto())
    assert set(canales) == {"comunidad", "autoridad", "mantenimiento"}
    assert isinstance(canales["comunidad"], MegafonoVoz)

    # El megafono localiza el audio de cada aviso por el nombre de la zona
    # que aparece en el texto. Se comprueba con las dos plantillas porque
    # un fallo aqui no se nota: el aviso sale por pantalla igual y nadie
    # repara en que los altavoces nunca sonaron.
    voz = MegafonoVoz(MercadoBazurto())
    gas = "ATENCION. ALERTA SANITARIA. Peligro de gases en Pescaderia."
    limpio = "Atencion, usuarios del mercado. La zona Frutas y verduras ya."
    assert voz._archivo(gas).name == "gas_pescaderia.wav"
    assert voz._archivo(limpio).name == "limpieza_frutas.wav"
    assert voz._archivo("un aviso sin zona reconocible") is None

    faltantes = [p for p in voz.zonas.values()
                 if not (RUTA_AUDIO / f"gas_{p}.wav").exists()
                 or not (RUTA_AUDIO / f"limpieza_{p}.wav").exists()]
    if faltantes:
        # No es un error: el sistema funciona sin audio y lo declara. Pero
        # conviene decirlo, porque en la demostracion no se oiria nada.
        print(f"aviso: faltan locuciones de {faltantes} en {RUTA_AUDIO}")
    else:
        print(f"las 6 locuciones estan en {RUTA_AUDIO}")

    # La voz solo se prueba si se pide: hace ruido de verdad.
    if "--hablar" in sys.argv:
        texto_de_prueba = (
            "ATENCION. ALERTA SANITARIA. "
            "Se ha detectado una concentracion peligrosa de gases en Pescaderia."
        )
        radicado = canales["comunidad"].emitir(
            "zona_3",
            # Tiene que ser un aviso REAL, con el nombre de una zona
            # dentro: es el nombre lo que localiza el archivo de audio.
            # Un texto de prueba cualquiera no tendria locucion y el
            # canal declararia, correctamente, que no pudo locutar.
            texto_de_prueba,
        )
        assert radicado == "VOZ-0001", f"esperaba VOZ-0001, dio {radicado}"
        print("canal de voz OK")
    else:
        print("(canal de voz no probado; anade --hablar para oirlo)")

    print("sma/canales_reales.py OK")
