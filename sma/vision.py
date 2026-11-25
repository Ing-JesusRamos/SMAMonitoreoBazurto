from collections import deque
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from torchvision import models, transforms

RUTA_MODELO = Path(__file__).resolve().parent.parent / "modelo" / "clasificador.joblib"

CONFIANZA_MINIMA = 0.60
LECTURAS_PARA_CAMBIAR = 3

# Esta receta de preparacion es la misma que usa herramientas/entrenar.py.
# Si se cambia en un sitio hay que cambiarla en el otro, o el modelo recibe
# imagenes distintas de las que aprendio.
PREPARAR = transforms.Compose([
    transforms.Resize((224, 224)),
    transforms.ToTensor(),
    transforms.Normalize(
        mean=[0.485, 0.456, 0.406],
        std=[0.229, 0.224, 0.225],
    ),
])

# Puente entre lo que dice el modelo y lo que el resto del sistema maneja.
# El clasificador responde con una palabra ("llena"); la formula de riesgo
# trabaja con un porcentaje de llenado. Estos numeros son una decision de
# diseno, no una medicion: son los que hacen que "llena" quede por encima
# del umbral de saturacion y "vacia" claramente por debajo.
NIVEL_POR_CLASE = {
    "vacia": 15.0,
    "llena": 90.0,       # por encima de UMBRAL_LLENADO, que son 85
    "rebosando": 100.0,
}


class ClasificadorContenedor:
    def __init__(
        self,
        ruta: Path = RUTA_MODELO,
        confianza_minima: float = CONFIANZA_MINIMA,
        lecturas_para_cambiar: int = LECTURAS_PARA_CAMBIAR,
    ) -> None:
        if not ruta.exists():
            raise FileNotFoundError(
                f"No hay modelo en {ruta}.\n"
                "Captura el dataset y entrena primero:\n"
                "  .venv\\Scripts\\python.exe herramientas\\capturar_dataset.py\n"
                "  .venv\\Scripts\\python.exe herramientas\\entrenar.py"
            )
        import joblib

        paquete = joblib.load(ruta)
        self.clasificador = paquete["clasificador"]
        # El str() no es decorativo: scikit-learn devuelve sus propios tipos
        # de texto, que al imprimirse salen como np.str_('llena'). Sin esta
        # conversion eso acabaria escrito dentro de un correo oficial.
        self.clases: list[str] = [str(c) for c in paquete["clases"]]
        self.precision_prueba: float = paquete.get("precision_prueba", float("nan"))
        self.confianza_minima = confianza_minima

        # El modelo se divide en dos partes. Esta primera es una red ya
        # entrenada por otros que convierte la imagen en una lista de
        # numeros que la describen; se usa tal cual, sin entrenarla.
        red = models.mobilenet_v3_small(
            weights=models.MobileNet_V3_Small_Weights.IMAGENET1K_V1
        )
        self.extractor = torch.nn.Sequential(
            red.features, red.avgpool, torch.nn.Flatten()
        )
        # eval() desactiva los comportamientos propios del entrenamiento.
        # Sin esto la misma imagen podria dar resultados distintos.
        self.extractor.eval()

        # Historial de lecturas por zona, para el antirrebote.
        self._ultimas: dict[str, deque] = {}
        self._estable: dict[str, str] = {}
        self._lecturas_para_cambiar = lecturas_para_cambiar

        print(
            f"[vision] modelo cargado: {self.clases} "
            f"(precision de prueba {self.precision_prueba:.1%})"
        )

    @torch.no_grad()
    def probabilidades(self, bgr: np.ndarray) -> dict[str, float]:
        # Se reduce el tamano antes de nada, por dos motivos.
        #
        # Velocidad: la camara entrega 1280x720 y la conversion posterior
        # tendria que reescalar casi un millon de pixeles. cv2.resize usa
        # instrucciones vectoriales del procesador y es bastante mas rapido.
        #
        # Y fidelidad, que importa mas: el dataset se capturo a 640x480. Al
        # subir la camara a 720p para que la ventana no se viera borrosa, el
        # modelo empezo a recibir imagenes de un tamano que nunca habia
        # visto, y seguia respondiendo con total seguridad pero mal. Bajarlas
        # aqui lo devuelve a las condiciones en que aprendio.
        if bgr.shape[1] > 640:
            bgr = cv2.resize(bgr, (640, 480), interpolation=cv2.INTER_AREA)

        # OpenCV entrega los colores en orden BGR y la libreria de imagenes
        # los espera en RGB. El [::-1] invierte ese orden. Equivocarse aqui
        # no da ningun error: solo baja la precision en silencio, porque el
        # modelo aprendio con los canales al otro orden.
        imagen = Image.fromarray(bgr[:, :, ::-1])
        lote = PREPARAR(imagen).unsqueeze(0)
        vector = self.extractor(lote).numpy()
        probabilidades = self.clasificador.predict_proba(vector)[0]
        return {c: float(p) for c, p in zip(self.clases, probabilidades)}

    def _clasificar_crudo(self, bgr: np.ndarray) -> tuple[str, float]:
        probs = self.probabilidades(bgr)
        clase = max(probs, key=probs.get)
        return clase, probs[clase]

    def clasificar(self, idZona: str, bgr: np.ndarray) -> tuple[str, float]:
        clase, confianza = self._clasificar_crudo(bgr)

        historial = self._ultimas.setdefault(
            idZona, deque(maxlen=self._lecturas_para_cambiar)
        )
        if confianza >= self.confianza_minima:
            historial.append(clase)
        else:
            # Lectura dudosa: se borra el historial en vez de anotarla. Si se
            # apuntara como un voto mas, la duda acabaria contando como si
            # fuera una observacion buena.
            historial.clear()

        vigente = self._estable.get(idZona)
        if (
            len(historial) == self._lecturas_para_cambiar
            and len(set(historial)) == 1
            and historial[0] != vigente
        ):
            anterior = vigente or "(ninguna)"
            vigente = historial[0]
            self._estable[idZona] = vigente
            print(
                f"[vision] {idZona}: {anterior} -> {vigente} "
                f"(confianza {confianza:.0%})"
            )

        if vigente is None:
            # Arranque: todavia no hay ningun estado confirmado. Lo prudente
            # es suponer que no pasa nada, no inventarse una alerta.
            vigente = "vacia" if "vacia" in self.clases else self.clases[0]
        return vigente, confianza

    def nivel_llenado(self, clase: str) -> float:
        return NIVEL_POR_CLASE.get(clase, 0.0)


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.vision [--camara]`.
    import sys
    import time

    import cv2

    clasificador = ClasificadorContenedor()
    assert set(clasificador.clases) <= set(NIVEL_POR_CLASE), (
        "hay clases sin traduccion a nivel de llenado: "
        f"{set(clasificador.clases) - set(NIVEL_POR_CLASE)}"
    )

    # Un fotograma negro debe dar siempre el mismo resultado. El modelo es
    # determinista: dos llamadas identicas no pueden discrepar. Si lo hacen,
    # algo quedo en modo entrenamiento.
    negro = np.zeros((240, 320, 3), dtype=np.uint8)
    a = clasificador._clasificar_crudo(negro)
    b = clasificador._clasificar_crudo(negro)
    assert a == b, f"el clasificador no es determinista: {a} vs {b}"

    # Y el antirrebote debe exigir varias lecturas iguales antes de fijar
    # un estado.
    aislado = ClasificadorContenedor(lecturas_para_cambiar=3)
    # Las probabilidades son una distribucion: una por clase y suman 1.
    probs = aislado.probabilidades(negro)
    assert set(probs) == set(aislado.clases), probs
    assert abs(sum(probs.values()) - 1.0) < 1e-6, sum(probs.values())
    assert aislado._clasificar_crudo(negro)[0] == max(probs, key=probs.get)

    estados = [aislado.clasificar("z", negro)[0] for _ in range(5)]
    assert len(set(estados[-2:])) == 1, "tras varias lecturas iguales debe estabilizarse"

    if "--camara" in sys.argv:
        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        print("\nclasificando en vivo:")
        try:
            for _ in range(20):
                ok, fotograma = cap.read()
                if not ok:
                    break
                crudo = clasificador._clasificar_crudo(fotograma)
                estable, _ = clasificador.clasificar("cuarto", fotograma)
                print(f"  crudo={crudo[0]:<10} {crudo[1]:5.1%}   estable={estable}")
                time.sleep(0.5)
        finally:
            cap.release()
    else:
        print("(no se probo con la camara; anade --camara para verlo en vivo)")

    print("sma/vision.py OK")
