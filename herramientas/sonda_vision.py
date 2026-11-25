import time

import cv2

from sma.vision import ClasificadorContenedor


def main() -> None:
    c = ClasificadorContenedor()
    cam = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cam.isOpened():
        raise SystemExit("no se pudo abrir la camara")
    # La MISMA resolucion que usa `entorno_real._Ojo`. No es un detalle:
    # a 640x480 la imagen ya es 4:3 y no se reescala, mientras que a
    # 1280x720 el clasificador la aplasta a 4:3 antes de mirarla. Medir
    # con otra resolucion que el sistema es medir otro sistema.
    cam.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cam.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

    clases = list(c.clases)
    print("\nSOSTEN la caja en cada nivel unos segundos y mira los numeros.")
    print("Lo que importa es si `llena` llega a ganar alguna vez.\n")
    print("  " + "".join(f"{k:>12}" for k in clases) + "   ganadora")
    print("  " + "-" * (12 * len(clases) + 12))

    maximos = dict.fromkeys(clases, 0.0)
    try:
        while True:
            ok, frame = cam.read()
            if not ok:
                continue
            probs = c.probabilidades(frame)
            for k, v in probs.items():
                maximos[k] = max(maximos[k], v)
            gana = max(probs, key=probs.get)
            print("  " + "".join(f"{100*probs[k]:11.1f}%" for k in clases)
                  + f"   {gana}")
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        cam.release()
        print("\n--- maximo que alcanzo cada clase en toda la sesion ---")
        for k in clases:
            print(f"  {k:12} {100*maximos[k]:5.1f}%")
        print("\nSi `llena` nunca paso del 50%, el modelo no la reconoce en")
        print("ESTE encuadre, aunque la reconozca en sus propias fotos: eso es")
        print("que memorizo la sesion de captura, no el concepto.")


if __name__ == "__main__":
    main()
