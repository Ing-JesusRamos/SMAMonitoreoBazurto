from dataclasses import dataclass
from datetime import datetime

from spade.behaviour import PeriodicBehaviour
from spade.message import Message
from spade.template import Template

from sma import config, diagnostico
from sma.base import (
    AgenteBazurto,
    ComportamientoAdjudicacion,
    ComportamientoBazurto,
    ComportamientoCFP,
    ComportamientoDiagnostico,
    ComportamientoRespuestaEstado,
    ComportamientoSuscripcion,
)
from sma.entorno import MercadoBazurto


@dataclass
class Medicion:
    idZona: str
    timestamp: str
    concentracionGases: float
    temperatura: float
    humedad: float


class AgenteSensorAire(AgenteBazurto):
    def __init__(
        self,
        mercado: MercadoBazurto,
        zonas: list[str] | None = None,
        periodo: float = config.PERIODO_MONITOREO,
        responde_supervision: bool = True,
    ):
        super().__init__("sensor_aire", rol="MonitorCondicionesAmbientales")
        self.mercado = mercado
        self.zonas = zonas or ["zona_3"]
        self.periodo = periodo
        # Con False el agente ignora las consultas del supervisor y finge
        # estar averiado. Sirve para demostrar que el supervisor lo detecta;
        # no tiene ningun uso en produccion.
        self.responde_supervision = responde_supervision

        # --- Autodiagnostico (pieza 5) ---
        # El hardware que vigila este agente, y su estado declarado. Empieza
        # en DESCONOCIDO y no en OK: antes de la primera lectura el agente no
        # sabe nada de su sensor, y no saber no es estar sano.
        self.sensor_hardware = "microfono"
        self.antirrebote = diagnostico.Antirrebote()
        self.salud = "DESCONOCIDO"
        self.sintoma: str | None = "sin lecturas todavia"
        # Un historial por zona: la tendencia es un fenomeno local, y
        # mezclar zonas daria tendencias que no existen en ninguna.
        self.historialMediciones: dict[str, list[Medicion]] = {
            z: [] for z in self.zonas
        }

    # --- Lo que sabe hacer el agente ---

    def medirGases(self, zona: str) -> Medicion:
        z = self.mercado.obtenerZona(zona)
        return Medicion(
            idZona=z.idZona,
            timestamp=datetime.now().isoformat(timespec="seconds"),
            concentracionGases=z.concentracionGases,
            temperatura=z.temperatura,
            humedad=z.humedad,
        )

    def registrarMedicion(self, m: Medicion) -> None:
        self.historialMediciones.setdefault(m.idZona, []).append(m)

    def detectarAumentoProgresivo(self, zona: str) -> bool:
        n = config.VENTANA_AUMENTO_PROGRESIVO
        historial = self.historialMediciones.get(zona, [])
        if len(historial) < n:
            return False
        ultimas = historial[-n:]
        return all(
            ultimas[i].concentracionGases < ultimas[i + 1].concentracionGases
            for i in range(n - 1)
        )

    def publicarMedicion(self, m: Medicion, aumento: bool) -> Message:
        return self.construir(
            destino="coordinador",
            performativa="inform",
            contenido={
                "concepto": "Medicion",
                "idZona": m.idZona,
                "timestamp": m.timestamp,
                "concentracionGases": m.concentracionGases,
                "temperatura": m.temperatura,
                "humedad": m.humedad,
                "aumentoProgresivo": aumento,
                "anomala": m.concentracionGases > config.UMBRAL_GASES,
                # Cuidado con no confundir estos dos campos. `anomala` es
                # una lectura alta ahora mismo, y alimenta la formula de
                # riesgo. `gasPeligroso` exige ademas que se mantenga varios
                # segundos seguidos, y es lo que saca a la gente a ponerse
                # tapabocas: por eso pide mas evidencia.
                "gasPeligroso": self.mercado.evaluarGasPeligroso(m.idZona),
            },
            protocolo="fipa-subscribe" if "coordinador" in self.suscriptores else None,
        )

    # --- Su papel en la licitacion ---

    def nominar_zona(self) -> tuple[str, float] | None:
        candidatas = []
        for zona, historial in self.historialMediciones.items():
            if not historial:
                continue
            ultima = historial[-1]
            score = min(ultima.concentracionGases / config.GASES_SATURACION, 1.0)
            if self.detectarAumentoProgresivo(zona):
                score += config.BONUS_AUMENTO_PROGRESIVO
            candidatas.append((zona, round(min(score, 1.0), 2)))

        if not candidatas:
            return None  # sin lecturas todavia: se rechaza la convocatoria
        return max(candidatas, key=lambda t: t[1])

    async def setup(self) -> None:
        print(f"[{self.nombre}] activo como {self.rol}, vigilando {self.zonas}")
        self.add_behaviour(self.Monitoreo(period=self.periodo))

        # El autodiagnostico va en su propio comportamiento y con su propio
        # periodo, mucho mas corto que el de medicion: un lente tapado tres
        # segundos tiene que detectarse, y al ritmo de la medicion un evento
        # de tres segundos no se veria nunca.
        self.add_behaviour(
            ComportamientoDiagnostico(period=config.PERIODO_DIAGNOSTICO)
        )

        consulta = Template()
        consulta.set_metadata("performative", "query-if")
        self.add_behaviour(ComportamientoRespuestaEstado(), consulta)

        suscripcion = Template()
        suscripcion.set_metadata("performative", "subscribe")
        self.add_behaviour(ComportamientoSuscripcion(), suscripcion)

        cfp = Template()
        cfp.set_metadata("performative", "cfp")
        self.add_behaviour(ComportamientoCFP(), cfp)

        # Una sola plantilla con `|` para las dos respuestas posibles de la
        # licitacion: aceptada o descartada.
        aceptada = Template()
        aceptada.set_metadata("performative", "accept-proposal")
        rechazada = Template()
        rechazada.set_metadata("performative", "reject-proposal")
        self.add_behaviour(ComportamientoAdjudicacion(), aceptada | rechazada)

    class Monitoreo(ComportamientoBazurto, PeriodicBehaviour):
        async def run(self) -> None:
            a: "AgenteSensorAire" = self.agent
            for zona in a.zonas:
                m = a.medirGases(zona)
                a.registrarMedicion(m)
                aumento = a.detectarAumentoProgresivo(zona)
                await self.enviar(a.publicarMedicion(m, aumento))
            print(
                f"[{a.nombre}] INFORM -> coordinador | "
                + " ".join(
                    f"{z}={a.historialMediciones[z][-1].concentracionGases:.0f}ppm"
                    for z in a.zonas
                    if a.historialMediciones[z]
                )
            )


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.agentes.sensor_aire`.
    # No necesita servidor: prueba la logica, no la mensajeria.
    mercado = MercadoBazurto(semilla=1)
    a = AgenteSensorAire(mercado, zonas=["zona_3", "zona_5"])

    m = a.medirGases("zona_3")
    assert m.idZona == "zona_3" and m.concentracionGases > 0

    # Sin lecturas no hay nada que proponer, asi que rechaza la convocatoria.
    assert a.nominar_zona() is None, "sin datos debe rechazar la convocatoria"

    a.registrarMedicion(m)
    assert a.detectarAumentoProgresivo("zona_3") is False, "con 1 lectura no hay tendencia"

    # Serie creciente: hay tendencia. Y el historial es por zona, asi que la
    # tendencia de una no debe aparecer en la otra.
    a.historialMediciones["zona_3"] = [
        Medicion("zona_3", "t1", 700.0, 30.0, 70.0),
        Medicion("zona_3", "t2", 800.0, 30.0, 70.0),
        Medicion("zona_3", "t3", 900.0, 30.0, 70.0),
    ]
    assert a.detectarAumentoProgresivo("zona_3") is True
    assert a.detectarAumentoProgresivo("zona_5") is False, "otra zona no se contagia"

    a.historialMediciones["zona_3"][-1] = Medicion("zona_3", "t3", 750.0, 30.0, 70.0)
    assert a.detectarAumentoProgresivo("zona_3") is False

    # Tres valores iguales no son un aumento: la comparacion es estricta.
    a.historialMediciones["zona_3"] = [
        Medicion("zona_3", "t", 800.0, 30.0, 70.0) for _ in range(3)
    ]
    assert a.detectarAumentoProgresivo("zona_3") is False

    # Entre dos zonas, propone la de mas gases.
    a.historialMediciones["zona_5"] = [Medicion("zona_5", "t", 400.0, 30.0, 70.0)]
    zona, score = a.nominar_zona()
    assert zona == "zona_3", f"deberia nominar zona_3, nomino {zona}"
    assert 0.0 <= score <= 1.0

    # El mensaje lleva protocolo solo si hay suscripcion previa.
    msg = a.publicarMedicion(Medicion("zona_3", "t", 850.0, 32.0, 78.0), True)
    assert msg.get_metadata("protocol") is None, "sin suscripcion es espontaneo"
    a.suscriptores.add("coordinador")
    msg2 = a.publicarMedicion(Medicion("zona_3", "t", 850.0, 32.0, 78.0), True)
    assert msg2.get_metadata("protocol") == "fipa-subscribe"

    print("sma/agentes/sensor_aire.py OK")
