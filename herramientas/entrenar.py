import sys
from collections import Counter
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import train_test_split
from torchvision import models, transforms

RAIZ = Path(__file__).resolve().parent.parent
# Se pueden pasar otras rutas por argumento, lo que permite probar toda la
# tuberia con un dataset de juguete sin tocar el de verdad.
DATASET = Path(sys.argv[1]) if len(sys.argv) > 1 else RAIZ / "dataset"
SALIDA = (
    Path(sys.argv[2]) if len(sys.argv) > 2 else RAIZ / "modelo" / "clasificador.joblib"
)

MINIMO_POR_CLASE = 15
PROPORCION_PRUEBA = 0.25

# Esta preparacion de la imagen tiene que ser EXACTAMENTE la que se uso al
# entrenar la red preentrenada, o el resumen numerico sale descolocado.
# Estos numeros no son ajustables: son los del dataset con el que la
# entrenaron. Y tienen que coincidir con los de sma/vision.py, que es quien
# usa el modelo despues.
PREPARAR = transforms.Compose([
    transforms.Resize((224, 224)),
    transforms.ToTensor(),
    transforms.Normalize(
        mean=[0.485, 0.456, 0.406],
        std=[0.229, 0.224, 0.225],
    ),
])


def construir_extractor() -> torch.nn.Module:
    red = models.mobilenet_v3_small(
        weights=models.MobileNet_V3_Small_Weights.IMAGENET1K_V1
    )
    # Se conservan el tronco y el promediado; `classifier` es justo la parte
    # que elige entre las mil categorias originales, que no sirven aqui.
    extractor = torch.nn.Sequential(red.features, red.avgpool, torch.nn.Flatten())
    # eval() desactiva los mecanismos que solo tienen sentido entrenando.
    # Sin esto, la misma foto podria dar numeros distintos cada vez.
    extractor.eval()
    return extractor


# no_grad: no se va a entrenar la red, solo usarla. Ahorra memoria y tiempo.
@torch.no_grad()
def extraer(extractor: torch.nn.Module, rutas: list[Path]) -> np.ndarray:
    lote = torch.stack([PREPARAR(Image.open(r).convert("RGB")) for r in rutas])
    return extractor(lote).numpy()


# Se aceptan varias extensiones y en cualquier capitalizacion. Buscar solo
# "*.jpg" dejaria fuera un .jpeg o un .JPG EN SILENCIO, y el script diria
# que no hay fotos con la carpeta llena. Un fallo mudo es peor que un error.
EXTENSIONES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def sesion_de(ruta: Path) -> str:
    tallo = ruta.stem
    return tallo.split("_")[0] if "_" in tallo else "antiguo"


def cargar_rutas() -> tuple[list[Path], list[str]]:
    rutas, etiquetas = [], []
    if not DATASET.exists():
        return rutas, etiquetas
    for carpeta in sorted(p for p in DATASET.iterdir() if p.is_dir()):
        fotos = sorted(
            f for f in carpeta.iterdir()
            if f.is_file() and f.suffix.lower() in EXTENSIONES
        )
        # Lo que se ignora se dice en voz alta, para que nadie se pregunte
        # por que su carpeta de 60 fotos entreno con 40.
        ignorados = [
            f.name for f in carpeta.iterdir()
            if f.is_file() and f.suffix.lower() not in EXTENSIONES
        ]
        if ignorados:
            print(f"  aviso: {len(ignorados)} archivo(s) ignorado(s) en "
                  f"{carpeta.name}/ por extension: {', '.join(ignorados[:3])}")
        for foto in fotos:
            rutas.append(foto)
            etiquetas.append(carpeta.name)
    return rutas, etiquetas


def main() -> int:
    rutas, etiquetas = cargar_rutas()
    conteo = Counter(etiquetas)

    if not rutas:
        print(f"No hay fotos en {DATASET}.")
        print("Captura el dataset primero:")
        print("  .venv\\Scripts\\python.exe herramientas\\capturar_dataset.py")
        return 1

    print("--- dataset ---")
    for clase, n in sorted(conteo.items()):
        print(f"  {clase:<12} {n:4d} fotos")

    # Se para ANTES de entrenar si el dataset no da. Entrenar con cuatro
    # fotos produce un modelo que parece funcionar y no funciona.
    escasas = [c for c, n in conteo.items() if n < MINIMO_POR_CLASE]
    if escasas:
        print(f"\nDemasiado pocas fotos en: {', '.join(escasas)}")
        print(f"Hacen falta al menos {MINIMO_POR_CLASE} por clase.")
        return 1
    if len(conteo) < 2:
        print("\nHacen falta al menos dos clases para que haya algo que distinguir.")
        return 1

    print(f"\nExtrayendo embeddings de {len(rutas)} fotos (CPU, tarda un poco)...")
    extractor = construir_extractor()
    bloques = []
    # De 32 en 32: cargar todas las fotos de golpe puede agotar la memoria.
    for i in range(0, len(rutas), 32):
        bloques.append(extraer(extractor, rutas[i:i + 32]))
        print(f"  {min(i + 32, len(rutas))}/{len(rutas)}")
    X = np.vstack(bloques)
    y = np.array(etiquetas)
    print(f"  cada foto quedo resumida en {X.shape[1]} numeros")

    # stratify hace que cada clase conserve su proporcion en las dos
    # mitades. Sin eso, con pocas fotos, una clase entera puede quedarse sin
    # representacion en la prueba y la precision deja de medir nada.
    #
    # random_state fijo para que dos ejecuciones den el mismo reparto: si
    # cambia la precision, que sea por un cambio real y no por el sorteo.
    sesiones = np.array([sesion_de(r) for r in rutas])
    distintas = sorted(set(sesiones))
    print()
    print("fotos por tanda de captura:")
    for ses in distintas:
        clases_ses = sorted(set(y[sesiones == ses]))
        print(f"  {ses:<10} {int((sesiones == ses).sum()):3d} fotos"
              f"  ({', '.join(clases_ses)})")

    # Que tanda se aparta para medir. Por defecto la ultima, que responde
    # a la pregunta util: lo que aprendio antes, sirve ahora?
    aparta = None
    for i, arg in enumerate(sys.argv):
        if arg == "--prueba" and i + 1 < len(sys.argv):
            aparta = sys.argv[i + 1]
    if aparta is None and len(distintas) > 1:
        aparta = distintas[-1]

    if aparta is not None and aparta not in distintas:
        print(f"NO existe la tanda {aparta!r}. Hay: {', '.join(distintas)}")
        return 1

    if aparta is None:
        # Una sola tanda. Se reparte al azar porque no hay alternativa,
        # pero el numero que salga NO mide lo que parece, y eso hay que
        # decirlo aqui y no en un documento que nadie abre.
        print()
        print("=" * 68)
        print("AVISO: solo hay UNA tanda de captura, asi que las fotos de")
        print("prueba comparten fondo, luz y posicion con las de")
        print("entrenamiento. La precision de abajo mide si el modelo")
        print("reconoce ESTAS fotos, no si reconoce el llenado de un")
        print("contenedor. Sube facil al 100% y no significa nada.")
        print()
        print("Captura una segunda tanda en otro rato y con otra luz:")
        print("  capturar_dataset.py --sesion s2")
        print("=" * 68)
        X_ent, X_pru, y_ent, y_pru = train_test_split(
            X, y, test_size=PROPORCION_PRUEBA, stratify=y, random_state=42
        )
        print(f"ENTRENANDO con {len(X_ent)} fotos, midiendo con {len(X_pru)}")
    else:
        # El reparto honesto: una tanda ENTERA fuera. El modelo no ha visto
        # ni ese fondo ni esa luz, que es justo la situacion en la que
        # fallo en marcha, dando 99.6% de seguridad a una escena sin caja.
        es_prueba = sesiones == aparta
        X_ent, y_ent = X[~es_prueba], y[~es_prueba]
        X_pru, y_pru = X[es_prueba], y[es_prueba]
        solo_ent = sorted(set(y_ent) - set(y_pru))
        solo_pru = sorted(set(y_pru) - set(y_ent))
        print()
        print(f"Se aparta la tanda {aparta!r} ENTERA para medir.")
        print(f"ENTRENANDO con {len(X_ent)} fotos de otras tandas, midiendo")
        print(f"con {len(X_pru)} de un rato que el modelo no ha visto nunca.")
        if solo_pru:
            print(f"  AVISO: {', '.join(solo_pru)} solo esta en la prueba:")
            print("  el modelo no puede acertarla, no la aprendio.")
        if solo_ent:
            print(f"  aviso: {', '.join(solo_ent)} no se mide, falta en la prueba.")

    clasificador = LogisticRegression(max_iter=2000, C=1.0)
    clasificador.fit(X_ent, y_ent)

    predicho = clasificador.predict(X_pru)
    aciertos = float((predicho == y_pru).mean())
    print(f"\n--- precision sobre fotos NO vistas: {aciertos:.1%} ---\n")
    print(classification_report(y_pru, predicho, zero_division=0))

    # La matriz de confusion dice algo que el porcentaje no: QUE se confunde
    # con QUE. Es la diferencia entre un error aceptable y uno que delata un
    # dataset mal etiquetado.
    clases = sorted(conteo)
    print("matriz de confusion (filas = real, columnas = predicho)")
    print(f"  {'':<12}" + "".join(f"{c:>12}" for c in clases))
    for clase, fila in zip(clases, confusion_matrix(y_pru, predicho, labels=clases)):
        print(f"  {clase:<12}" + "".join(f"{v:>12}" for v in fila))
    print("\n  Lo de fuera de la diagonal son los errores, y dice CUAL con CUAL.")
    print("  Confundir llena con rebosando es normal; confundir vacia con")
    print("  rebosando significa que el dataset tiene algo mal.")

    if aciertos < 0.80:
        print("\nATENCION: por debajo del 80% no conviene conectarlo al sistema.")
        print("Captura mas fotos, con mas variedad de luz, angulo y contenido.")

    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    import joblib

    # Se guarda el modelo Y su contexto: con que clases se entreno, que
    # precision dio y cuantas fotos habia de cada una. Un modelo sin eso es
    # un archivo opaco del que nadie puede decir si es de fiar.
    joblib.dump(
        {
            "clasificador": clasificador,
            "clases": list(clasificador.classes_),
            "precision_prueba": aciertos,
            "fotos_por_clase": dict(conteo),
        },
        SALIDA,
    )
    print(f"\nModelo guardado en {SALIDA}")
    print("Reentrenar es volver a ejecutar esto: el dataset manda.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
