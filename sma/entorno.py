import random
import time
from dataclasses import dataclass

from sma import config


@dataclass
class Zona:
    idZona: str
    nombre: str
    nivelLlenadoContenedores: float
    concentracionGases: float
    temperatura: float
    humedad: float


class MercadoBazurto:
    def __init__(self, semilla: int | None = 42):
        # Semilla fija por defecto para que una demo sea reproducible: dos
        # corridas dan exactamente la misma secuencia de lecturas. Con
        # semilla=None pasa a ser aleatorio de verdad.
        self._rnd = random.Random(semilla)
        # Momento en que cada zona cruzo el umbral de gas peligroso. Sirve
        # para exigir que la situacion se mantenga antes de dar la alarma.
        self._gas_desde: dict[str, float] = {}
        self._zonas: dict[str, Zona] = {
            "zona_3": Zona("zona_3", "Pescaderia", 92.0, 850.0, 32.0, 78.0),
            "zona_5": Zona("zona_5", "Frutas y verduras", 78.0, 640.0, 30.0, 74.0),
            "zona_1": Zona("zona_1", "Entrada principal", 45.0, 410.0, 29.0, 70.0),
        }

    @property
    def zonas(self) -> list[Zona]:
        return list(self._zonas.values())

    def obtenerZona(self, idZona: str) -> Zona:
        if idZona not in self._zonas:
            raise KeyError(
                f"Zona desconocida: {idZona!r}. Conocidas: {sorted(self._zonas)}"
            )
        zona = self._zonas[idZona]
        self._derivar(zona)
        return zona

    def indicadoresSensor(self, sensor: str) -> dict[str, float]:
        return {}

    def capturarImagen(self, idZona: str) -> dict:
        zona = self.obtenerZona(idZona)
        # Cuanto mas lleno el contenedor, mas probable es que haya desborde.
        prob_desborde = max(0.0, (zona.nivelLlenadoContenedores - 70.0) / 30.0)
        hay_desborde = self._rnd.random() < prob_desborde
        return {
            "idZona": idZona,
            "residuosFueraContenedor": hay_desborde,
            "fraccionOcupada": round(zona.nivelLlenadoContenedores / 100.0, 2),
        }

    def difundirAvisoComunidad(self, idZona: str, texto: str = "") -> bool:
        if idZona not in self._zonas:
            raise KeyError(f"Zona desconocida: {idZona!r}")
        if texto:
            print(f"\n   +--- AVISO A LA COMUNIDAD · {self._zonas[idZona].nombre} ---")
            for linea in texto.splitlines():
                print(f"   | {linea}")
            print("   +" + "-" * 52 + "\n")
        return True

    def evaluarGasPeligroso(self, idZona: str) -> bool:
        zona = self.obtenerZona(idZona)
        if zona.concentracionGases < config.UMBRAL_GAS_PELIGROSO:
            # Bajo del umbral: el contador vuelve a cero. Se mide un tramo
            # continuo, no la suma de ratos sueltos.
            self._gas_desde.pop(idZona, None)
            return False
        if idZona not in self._gas_desde:
            self._gas_desde[idZona] = time.monotonic()
            return False
        transcurrido = time.monotonic() - self._gas_desde[idZona]
        return transcurrido >= config.SEGUNDOS_GAS_SOSTENIDO

    def _derivar(self, zona: Zona) -> None:
        zona.nivelLlenadoContenedores = _acotar(
            zona.nivelLlenadoContenedores + self._rnd.uniform(-1.5, 2.5), 0.0, 100.0
        )
        zona.concentracionGases = _acotar(
            zona.concentracionGases + self._rnd.uniform(-20.0, 35.0), 300.0, 1200.0
        )
        zona.temperatura = _acotar(
            zona.temperatura + self._rnd.uniform(-0.4, 0.4), 18.0, 45.0
        )
        zona.humedad = _acotar(zona.humedad + self._rnd.uniform(-1.0, 1.0), 30.0, 100.0)


def _acotar(valor: float, minimo: float, maximo: float) -> float:
    return round(max(minimo, min(maximo, valor)), 2)


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.entorno`.
    mercado = MercadoBazurto()

    assert len(mercado.zonas) == 3

    z = mercado.obtenerZona("zona_3")
    assert z.idZona == "zona_3" and z.nombre == "Pescaderia"

    # Las lecturas deben seguir siendo posibles tras muchas iteraciones.
    for _ in range(500):
        for id_zona in ("zona_3", "zona_5", "zona_1"):
            z = mercado.obtenerZona(id_zona)
            assert 0.0 <= z.nivelLlenadoContenedores <= 100.0
            assert 300.0 <= z.concentracionGases <= 1200.0
            assert 18.0 <= z.temperatura <= 45.0
            assert 30.0 <= z.humedad <= 100.0

    # Una zona inexistente tiene que fallar, no devolver datos.
    try:
        mercado.obtenerZona("zona_99")
    except KeyError:
        pass
    else:
        raise AssertionError("obtenerZona() debio lanzar KeyError")

    # --- El gas exige permanencia, no un pico suelto ---
    m = MercadoBazurto(semilla=1)
    m._zonas["zona_3"].concentracionGases = 1100.0

    # El entorno mueve las lecturas en cada consulta, asi que para probar
    # solo la logica del tiempo hay que congelarlas.
    def _forzar(valor: float) -> None:
        m._derivar = lambda zona: None
        m._zonas["zona_3"].concentracionGases = valor

    _forzar(1100.0)
    assert m.evaluarGasPeligroso("zona_3") is False, (
        "la primera lectura por encima del umbral solo arranca el contador"
    )
    assert m.evaluarGasPeligroso("zona_3") is False, "aun no ha pasado el tiempo"

    # Se retrasa el inicio a mano en lugar de dormir: una prueba no debe
    # tardar los segundos reales que exige el umbral.
    m._gas_desde["zona_3"] -= config.SEGUNDOS_GAS_SOSTENIDO + 1
    assert m.evaluarGasPeligroso("zona_3") is True, "sostenido: ya es evento de gas"

    _forzar(400.0)
    assert m.evaluarGasPeligroso("zona_3") is False, "por debajo del umbral, no hay gas"
    assert "zona_3" not in m._gas_desde, "al bajar, el contador debe reiniciarse"

    _forzar(1100.0)
    assert m.evaluarGasPeligroso("zona_3") is False, (
        "tras reiniciarse hay que volver a acumular el tiempo desde cero"
    )

    # Misma semilla, misma secuencia: la demo es repetible.
    a = MercadoBazurto(semilla=7).obtenerZona("zona_3").concentracionGases
    b = MercadoBazurto(semilla=7).obtenerZona("zona_3").concentracionGases
    assert a == b, "con la misma semilla las lecturas deben coincidir"

    print("entorno.py OK")
    print(f"  zonas: {[z.idZona for z in mercado.zonas]}")
    m = MercadoBazurto()
    for _ in range(3):
        z = m.obtenerZona("zona_3")
        print(
            f"  zona_3  llenado={z.nivelLlenadoContenedores:6.2f}%  "
            f"gases={z.concentracionGases:7.2f}ppm  "
            f"temp={z.temperatura:5.2f}C  hum={z.humedad:5.2f}%"
        )
