import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
# Se anade la raiz al path para poder importar el paquete `sma` aunque el
# script se ejecute desde la carpeta herramientas/.
sys.path.insert(0, str(RAIZ))

from sma.canales_reales import RUTA_ENV, cargar_env  # noqa: E402

OBLIGATORIAS = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")


def diagnosticar(e: Exception) -> str:
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return (
            "Las credenciales no son validas.\n"
            "  Con Gmail hay que usar una CONTRASENA DE APLICACION de 16\n"
            "  caracteres, no la de la cuenta, y hace falta tener activada\n"
            "  la verificacion en dos pasos:\n"
            "      https://myaccount.google.com/apppasswords"
        )
    if isinstance(e, ssl.SSLError):
        return (
            "Fallo el cifrado. Casi siempre es el puerto equivocado:\n"
            "  465 habla SSL directo y 587 empieza en claro y sube a TLS.\n"
            "  Usar el modo de uno con el puerto del otro da este error."
        )
    if isinstance(e, (smtplib.SMTPConnectError, TimeoutError, OSError)):
        return (
            "No se pudo conectar con el servidor.\n"
            "  Revisa SMTP_HOST y SMTP_PORT. Gmail usa 465 o 587. Tambien\n"
            "  puede ser el cortafuegos o la red."
        )
    return "Error no reconocido. El mensaje de arriba es lo que dijo el servidor."


def main() -> int:
    enviar = "--enviar" in sys.argv
    env = cargar_env()

    print(f"--- .env ---\n  {RUTA_ENV}")
    if not RUTA_ENV.exists():
        print("\nNo existe. Copia la plantilla y rellenala:")
        print("  copy .env.ejemplo .env")
        return 1

    for clave in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER",
                  "CORREO_AUTORIDAD", "CORREO_MANTENIMIENTO"):
        print(f"  {clave:<22} {env.get(clave) or '(sin definir)'}")

    # La contrasena nunca se imprime: solo si esta y cuanto mide. Eso es
    # suficiente para diagnosticar y no filtra nada.
    secreto = env.get("SMTP_PASSWORD") or ""
    resumen = f"{'*' * 8}  ({len(secreto)} caracteres)" if secreto else "(sin definir)"
    print(f"  {'SMTP_PASSWORD':<22} {resumen}")

    faltan = [c for c in OBLIGATORIAS if not env.get(c)]
    if faltan:
        print(f"\nFaltan claves obligatorias: {', '.join(faltan)}")
        return 1
    if len(secreto.replace(" ", "")) != 16:
        # Es un aviso y no un error, porque otros proveedores si usan
        # contrasenas normales. Con Gmail, en cambio, casi seguro que el
        # usuario puso la de la cuenta.
        print("\n  aviso: una contrasena de aplicacion de Gmail tiene 16\n"
              "  caracteres. Si usas Gmail y esta no los tiene, probablemente\n"
              "  sea la contrasena de la cuenta y no va a funcionar.")

    puerto = int(env.get("SMTP_PORT", "465"))
    print(f"\n--- conectando a {env['SMTP_HOST']}:{puerto} ---")
    try:
        contexto = ssl.create_default_context()
        if puerto == 587:
            servidor = smtplib.SMTP(env["SMTP_HOST"], puerto, timeout=30)
            servidor.starttls(context=contexto)
        else:
            servidor = smtplib.SMTP_SSL(
                env["SMTP_HOST"], puerto, context=contexto, timeout=30
            )
        with servidor:
            servidor.login(env["SMTP_USER"], env["SMTP_PASSWORD"])
            print("  sesion iniciada correctamente")

            # Aqui esta la parte util del script: se puede verificar que las
            # credenciales son buenas sin molestar a nadie con un correo.
            if not enviar:
                print("\nCredenciales OK. NO se envio ningun mensaje.")
                print("Para mandar uno de prueba:")
                print("  .venv\\Scripts\\python.exe herramientas\\"
                      "probar_correo.py --enviar")
                return 0

            # Si no hay destinatario configurado, se escribe a la propia
            # cuenta: una prueba no deberia aterrizar en el buzon de una
            # autoridad de verdad.
            destino = env.get("CORREO_AUTORIDAD", env["SMTP_USER"])
            mensaje = EmailMessage()
            mensaje["Subject"] = "[SMA Bazurto] Prueba del canal de correo"
            mensaje["From"] = env["SMTP_USER"]
            mensaje["To"] = destino
            mensaje.set_content(
                "Esto es una prueba del canal de correo de "
                "SMAMonitoreoBazurto.\n\n"
                "Si lo estas leyendo, el AgenteAlertas ya puede oficiar a la "
                "autoridad ambiental cuando el contenedor de una zona se "
                "detecte lleno o rebosando.\n\n"
                "--\nMensaje automatico. No hace falta responder.\n"
            )
            print(f"  enviando a {destino}...")
            servidor.send_message(mensaje)
            print("  enviado")
    except Exception as e:  # noqa: BLE001 - se traduce justo debajo
        print(f"\nFALLO: {type(e).__name__}: {e}\n")
        print(diagnosticar(e))
        return 1

    print("\nRevisa la bandeja de entrada, y la carpeta de spam.")
    print("Ya puedes correr:  .venv\\Scripts\\python.exe main.py --real")
    return 0


if __name__ == "__main__":
    sys.exit(main())
