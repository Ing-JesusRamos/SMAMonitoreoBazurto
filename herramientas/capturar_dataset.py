import sys
import time
from datetime import datetime
from pathlib import Path

import cv2

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "dataset"

# Lo que ve en pantalla quien captura las fotos.
AYUDA = """
Pon el contenedor en un estado, pulsa su tecla y mueve el objeto mientras
dispara la rafaga. Repite hasta tener unas 40 fotos por clase.

    1  contenedor VACIO
    2  contenedor LLENO (al ras, sin desbordar)
    3  contenedor REBOSANDO (cosas fuera, alrededor)
    4  SIN CAJA: la escena sin ningun contenedor delante
    q  salir
"""

# Cada tecla va asociada a un nombre de clase, que es tambien el nombre de
# la carpeta y la etiqueta que acabara aprendiendo el modelo.
CLASES = {
    ord("1"): "vacia",
    ord("2"): "llena",
    ord("3"): "rebosando",
    ord("4"): "sin_caja",
}

FOTOS_POR_RAFAGA = 10
SEGUNDOS_RAFAGA = 2.5
OBJETIVO_POR_CLASE = 40


def contar(clase: str) -> int:
    carpeta = DESTINO / clase
    if not carpeta.exists():
        return 0
    # Las dos extensiones: las fotos de la primera tanda llegaron como
    # `.jpeg` desde fuera de esta herramienta, y contando solo `.jpg` el
    # contador decia 0 con 40 fotos delante.
    return len(list(carpeta.glob("*.jpg"))) + len(list(carpeta.glob("*.jpeg")))


def guardar(clase: str, fotograma, sesion: str) -> None:
    carpeta = DESTINO / clase
    carpeta.mkdir(parents=True, exist_ok=True)
    marca = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    cv2.imwrite(str(carpeta / f"{sesion}_{marca}.jpg"), fotograma)


def rotular(fotograma, mensaje: str, fila: int, color=(255, 255, 255)) -> None:
    posicion = (12, 26 + fila * 26)
    cv2.putText(fotograma, mensaje, posicion, cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(fotograma, mensaje, posicion, cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                color, 1, cv2.LINE_AA)


def main() -> int:
    # Nombre de la sesion. Dos tandas en ratos distintos -con otra luz y
    # otra posicion- son lo que permite medir si el modelo generaliza.
    sesion = "s1"
    for i, arg in enumerate(sys.argv):
        if arg == "--sesion" and i + 1 < len(sys.argv):
            sesion = sys.argv[i + 1]
    if not sesion.isalnum():
        print("El nombre de sesion debe ser alfanumerico, sin guiones bajos.")
        return 1
    print()
    print(f">>> sesion '{sesion}'. Usa --sesion s2 para la siguiente tanda.")
    print()

    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print("No se pudo abrir la camara. Cierra cualquier app que la use.")
        return 1
    # LA MISMA resolucion con la que corre el sistema (`entorno_real._Ojo`).
    # Sin fijarla, la webcam entrega 640x480 -que ya es 4:3 y no se
    # reescala- mientras que en marcha llegan 1280x720 que el clasificador
    # APLASTA a 4:3 antes de mirarlos. Entrenar con una geometria y
    # ejecutar con otra es entrenar para otro problema.
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    ancho = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    alto = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if (ancho, alto) != (1280, 720):
        print(f"AVISO: la camara entrega {ancho}x{alto}, no 1280x720.")
        print("Las fotos no coincidiran con lo que vera el sistema.")

    print(AYUDA)
    for clase in CLASES.values():
        print(f"  {clase:<10} {contar(clase)} fotos ya guardadas")

    try:
        while True:
            ok, fotograma = cap.read()
            if not ok:
                print("La camara dejo de entregar fotogramas")
                return 1

            # Se pinta sobre una COPIA. Lo que se guarda es el fotograma
            # limpio: si se guardara la vista con los rotulos encima, el
            # modelo acabaria aprendiendo las letras.
            vista = fotograma.copy()
            rotular(vista, "1 vacia  2 llena  3 rebosando  4 sin_caja  q salir", 0)
            for i, clase in enumerate(CLASES.values(), start=1):
                n = contar(clase)
                # Verde cuando ya hay suficientes: se ve de un vistazo lo
                # que falta sin tener que contar archivos.
                color = (0, 220, 0) if n >= OBJETIVO_POR_CLASE else (0, 200, 255)
                rotular(vista, f"{clase:<10} {n:3d} / {OBJETIVO_POR_CLASE}", i, color)

            cv2.imshow("Captura de dataset - SMA Bazurto", vista)
            tecla = cv2.waitKey(1) & 0xFF

            if tecla == ord("q"):
                break
            if tecla not in CLASES:
                continue

            clase = CLASES[tecla]
            print(f"\nrafaga de {clase}: MUEVE la caja mientras dispara...")
            espera = SEGUNDOS_RAFAGA / FOTOS_POR_RAFAGA
            for i in range(FOTOS_POR_RAFAGA):
                ok, fotograma = cap.read()
                if not ok:
                    break
                guardar(clase, fotograma, sesion)

                vista = fotograma.copy()
                rotular(vista, f"CAPTURANDO {clase}  {i + 1}/{FOTOS_POR_RAFAGA}",
                        0, (0, 0, 255))
                rotular(vista, "mueve la caja, cambia el angulo", 1, (0, 0, 255))
                cv2.imshow("Captura de dataset - SMA Bazurto", vista)
                cv2.waitKey(1)
                time.sleep(espera)
            print(f"  {clase}: {contar(clase)} fotos en total")
    finally:
        # La camara y la ventana se sueltan siempre, aunque algo falle: si
        # no, el dispositivo queda tomado hasta que muera el proceso.
        cap.release()
        cv2.destroyAllWindows()

    print("\n--- resumen ---")
    faltan = False
    for clase in CLASES.values():
        n = contar(clase)
        if n < OBJETIVO_POR_CLASE:
            faltan = True
            print(f"  {clase:<10} {n:3d}  faltan {OBJETIVO_POR_CLASE - n}")
        else:
            print(f"  {clase:<10} {n:3d}  ok")

    if faltan:
        print("\nCon menos fotos el modelo entrena igual, pero generaliza peor.")
    else:
        print("\nSiguiente paso:")
        print("  .venv\\Scripts\\python.exe herramientas\\entrenar.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
