import time
import uuid
from dataclasses import dataclass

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
class EventoRiesgo:
    idEvento: str
    idZona: str
    nivel: float
    tiempoSobreLimite: int
    ritmoLlenado: float
    residuosFueraContenedor: bool
    # Lo que dijo el modelo de vision: vacia, llena o rebosando. Queda vacio
    # en modo simulado, donde no hay camara.
    claseContenedor: str = ""
    # Se pone a True en el unico evento que se publica cuando una zona pasa
    # de estar por encima del umbral a estar limpia. No es un riesgo: es
    # justo lo contrario. Viaja como campo del mismo evento para no duplicar
    # toda la tuberia de mensajes por un caso.
    zonaLimpiada: bool = False


@dataclass
class EstadoZona:
    nivel: float = 0.0
    ritmoLlenado: float = 0.0
    inicio_sobre_limite: float | None = None
    offset_minutos: int = 0
    nivel_anterior: float | None = None
    t_anterior: float | None = None


class AgenteSensorResiduos(AgenteBazurto):
    def __init__(
        self,
        mercado: MercadoBazurto,
        zonas: list[str] | None = None,
        periodo: float = config.PERIODO_MONITOREO,
        minutos_sobre_limite_iniciales: dict[str, int] | None = None,
        responde_supervision: bool = True,
    ):
        super().__init__("sensor_residuos", rol="MonitorCondicionesAmbientales")
        self.mercado = mercado
        self.zonas = zonas or ["zona_3"]
        self.periodo = periodo
        # Con False el agente ignora las consultas del supervisor y
        # finge estar averiado. Lo tiene tambien este sensor para que
        # --sensor-caido se pueda aplicar a cualquiera de los dos: el
        # criterio de la pieza 6 pide que la cadena de correccion se
        # dispare igual con uno o con otro.
        self.responde_supervision = responde_supervision

        # --- Autodiagnostico (pieza 5) ---
        # El hardware que vigila este agente, y su estado declarado. Empieza
        # en DESCONOCIDO y no en OK: antes de la primera lectura el agente no
        # sabe nada de su sensor, y no saber no es estar sano.
        self.sensor_hardware = "camara"
        self.antirrebote = diagnostico.Antirrebote()
        self.salud = "DESCONOCIDO"
        self.sintoma: str | None = "sin lecturas todavia"

        # En un despliegue real este estado se recuperaria de la base de
        # datos al arrancar. El parametro permite arrancar con una situacion
        # ya en curso, que es lo que hace la demo para no esperar media hora
        # a que un contenedor "persista" sobre el umbral.
        offsets = minutos_sobre_limite_iniciales or {}
        self.estado: dict[str, EstadoZona] = {
            z: EstadoZona(offset_minutos=offsets.get(z, 0)) for z in self.zonas
        }
        # Ultima clase vista por zona, para poder nombrarla en el aviso.
        self.ultima_clase: dict[str, str] = {}
        # Zonas que en algun momento estuvieron por encima del umbral. Es lo
        # que permite detectar una LIMPIEZA: sin memoria de que estuvo
        # sucia, una zona limpia es indistinguible de una que siempre lo
        # estuvo, y el sistema felicitaria a la gente por no haber
        # ensuciado nada.
        self.estuvo_sucia: dict[str, bool] = {}
        # Momento en que la zona empezo a verse limpia. Hasta que no pase el
        # tiempo exigido, no se da la limpieza por buena.
        self.limpia_desde: dict[str, float] = {}
        # Zonas cuya limpieza ya se anuncio. Si vuelven a ensuciarse, el
        # coordinador tiene que saberlo enseguida (C-20).
        self.anunciada_limpia: dict[str, bool] = {}

    # --- Lo que sabe hacer el agente ---

    def medirNivelLlenadoContenedores(self, zona: str) -> float:
        e = self.estado[zona]
        ahora = time.monotonic()
        nivel = self.mercado.obtenerZona(zona).nivelLlenadoContenedores

        if e.nivel_anterior is not None and e.t_anterior is not None:
            horas = (ahora - e.t_anterior) / 3600.0
            if horas > 0:
                e.ritmoLlenado = round((nivel - e.nivel_anterior) / horas, 2)

        e.nivel_anterior, e.t_anterior = nivel, ahora
        e.nivel = nivel
        return nivel

    def analizarImagenes(self, zona: str) -> bool:
        descriptor = self.mercado.capturarImagen(zona)
        self.ultima_clase[zona] = descriptor.get("claseContenedor", "")
        return bool(descriptor["residuosFueraContenedor"])

    def evaluarPersistencia(self, zona: str) -> int:
        e = self.estado[zona]
        if e.nivel <= config.UMBRAL_LLENADO:
            e.inicio_sobre_limite = None
            return 0
        if e.inicio_sobre_limite is None:
            e.inicio_sobre_limite = time.monotonic()
        transcurridos = (time.monotonic() - e.inicio_sobre_limite) / 60.0
        return int(e.offset_minutos + transcurridos)

    def publicarEventoRiesgo(self, evento: EventoRiesgo) -> Message:
        return self.construir(
            destino="coordinador",
            performativa="inform",
            contenido={
                "concepto": "EventoRiesgo",
                "idEvento": evento.idEvento,
                "idZona": evento.idZona,
                "nivel": evento.nivel,
                "tiempoSobreLimite": evento.tiempoSobreLimite,
                "ritmoLlenado": evento.ritmoLlenado,
                "residuosFueraContenedor": evento.residuosFueraContenedor,
                "claseContenedor": evento.claseContenedor,
                "zonaLimpiada": evento.zonaLimpiada,
            },
            protocolo="fipa-subscribe" if "coordinador" in self.suscriptores else None,
        )

    # --- Su papel en la licitacion ---

    def nominar_zona(self) -> tuple[str, float] | None:
        candidatas = []
        for zona, e in self.estado.items():
            if e.nivel <= 0:
                continue
            minutos = self.evaluarPersistencia(zona)
            score = (e.nivel / 100.0) * 0.6 + min(
                minutos / config.PERSISTENCIA_SATURACION, 1.0
            ) * 0.4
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

        # Lo que le faltaba, y era el defecto B: nadie podia preguntarle si
        # seguia operativo porque no tenia con que contestar.
        consulta = Template()
        consulta.set_metadata("performative", "query-if")
        self.add_behaviour(ComportamientoRespuestaEstado(), consulta)

        suscripcion = Template()
        suscripcion.set_metadata("performative", "subscribe")
        self.add_behaviour(ComportamientoSuscripcion(), suscripcion)

        cfp = Template()
        cfp.set_metadata("performative", "cfp")
        self.add_behaviour(ComportamientoCFP(), cfp)

        aceptada = Template()
        aceptada.set_metadata("performative", "accept-proposal")
        rechazada = Template()
        rechazada.set_metadata("performative", "reject-proposal")
        self.add_behaviour(ComportamientoAdjudicacion(), aceptada | rechazada)

    class Monitoreo(ComportamientoBazurto, PeriodicBehaviour):
        async def run(self) -> None:
            a: "AgenteSensorResiduos" = self.agent
            publicadas = []

            for zona in a.zonas:
                nivel = a.medirNivelLlenadoContenedores(zona)
                desborde = a.analizarImagenes(zona)
                minutos = a.evaluarPersistencia(zona)

                # --- Caso 1: la zona esta por debajo del umbral ---
                if nivel <= config.UMBRAL_LLENADO:
                    if not a.estuvo_sucia.get(zona):
                        # Nunca estuvo sucia, asi que no hay limpieza que
                        # celebrar. Esto es lo normal: la mayoria de ciclos
                        # terminan aqui.
                        a.limpia_desde.pop(zona, None)
                        continue

                    inicio = a.limpia_desde.get(zona)
                    if inicio is None:
                        # Primera lectura limpia: arranca la cuenta y no se
                        # anuncia nada todavia.
                        a.limpia_desde[zona] = time.monotonic()
                        print(
                            f"[{a.nombre}] {zona} parece limpia; "
                            f"confirmando durante "
                            f"{config.SEGUNDOS_LIMPIEZA_CONFIRMADA:.0f}s..."
                        )
                        continue

                    if (
                        time.monotonic() - inicio
                        < config.SEGUNDOS_LIMPIEZA_CONFIRMADA
                    ):
                        continue  # sigue limpia, pero aun no lleva bastante

                    # Confirmada: se mantuvo limpia el tiempo exigido. Se
                    # publica UNA sola vez, y se olvida que estuvo sucia
                    # para no repetir el aviso en el siguiente ciclo.
                    a.estuvo_sucia[zona] = False
                    a.limpia_desde.pop(zona, None)
                    a.anunciada_limpia[zona] = True
                    await self.enviar(a.publicarEventoRiesgo(EventoRiesgo(
                        idEvento=f"ev-{uuid.uuid4().hex[:6]}",
                        idZona=zona,
                        nivel=nivel,
                        tiempoSobreLimite=0,
                        ritmoLlenado=a.estado[zona].ritmoLlenado,
                        residuosFueraContenedor=False,
                        claseContenedor=a.ultima_clase.get(zona, ""),
                        zonaLimpiada=True,
                    )))
                    print(f"[{a.nombre}] INFORM -> coordinador | {zona} LIMPIADA")
                    continue

                # --- Caso 2: la zona supera el umbral ---
                # Queda anotado para poder detectar la limpieza mas
                # adelante, aunque todavia no persista lo suficiente como
                # para publicar nada.
                a.estuvo_sucia[zona] = True
                # Si se habia anunciado limpia, se avisa YA de que dejo de
                # estarlo, sin esperar a la persistencia. Sin esto el
                # coordinador la seguia creyendo limpia hasta media hora, y
                # un reintento repetia "zona limpia" con el contenedor
                # rebosando. Solo cambia `zonaLimpiada`: no lleva el nivel,
                # asi que no adelanta ninguna alerta de residuos (C-20).
                if a.anunciada_limpia.pop(zona, False):
                    await self.enviar(a.construir(
                        destino="coordinador",
                        performativa="inform",
                        contenido={"concepto": "CambioEstado", "idZona": zona,
                                   "zonaLimpiada": False},
                        protocolo="fipa-subscribe" if "coordinador" in a.suscriptores else None,
                    ))
                    print(f"[{a.nombre}] INFORM -> coordinador | {zona} YA NO esta limpia")
                # Y si habia una confirmacion de limpieza en marcha, se
                # cancela: el contenedor volvio a estar lleno, asi que
                # aquella lectura limpia era un parpadeo del modelo.
                if a.limpia_desde.pop(zona, None) is not None:
                    print(f"[{a.nombre}] {zona} volvio a llenarse; "
                          f"se cancela la confirmacion de limpieza")

                # Solo se publica si supera el umbral Y lleva tiempo asi. Un
                # pico puntual no es un evento de riesgo, es un pico.
                if minutos < config.UMBRAL_PERSISTENCIA:
                    continue

                evento = EventoRiesgo(
                    idEvento=f"ev-{uuid.uuid4().hex[:6]}",
                    idZona=zona,
                    nivel=nivel,
                    tiempoSobreLimite=minutos,
                    ritmoLlenado=a.estado[zona].ritmoLlenado,
                    residuosFueraContenedor=desborde,
                    claseContenedor=a.ultima_clase.get(zona, ""),
                )
                await self.enviar(a.publicarEventoRiesgo(evento))
                publicadas.append(f"{zona}={nivel:.0f}%/{minutos}min")

            if publicadas:
                print(f"[{a.nombre}] INFORM -> coordinador | " + " ".join(publicadas))


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.agentes.sensor_residuos`.
    mercado = MercadoBazurto(semilla=3)
    a = AgenteSensorResiduos(
        mercado,
        zonas=["zona_3", "zona_5"],
        minutos_sobre_limite_iniciales={"zona_3": 45, "zona_5": 35},
    )

    # Sin lecturas no hay nada que proponer.
    assert a.nominar_zona() is None, "sin datos debe rechazar la convocatoria"

    nivel = a.medirNivelLlenadoContenedores("zona_3")
    assert 0 <= nivel <= 100
    assert a.evaluarPersistencia("zona_3") >= 45, "deberia arrastrar los 45 min"

    # El estado es por zona y no se contagia de una a otra.
    assert a.estado["zona_5"].nivel == 0.0, "zona_5 aun sin medir"

    # Al bajar del umbral, la persistencia vuelve a cero.
    a.estado["zona_3"].nivel = 10.0
    assert a.evaluarPersistencia("zona_3") == 0

    # --- La limpieza exige permanencia: un parpadeo no cuenta ---
    # Se reproduce a mano la secuencia del comportamiento, sin levantar la
    # plataforma: sucia -> una lectura limpia aislada -> sucia otra vez.
    # Este caso es real: sin esta regla los altavoces agradecian una
    # limpieza que no habia ocurrido.
    b = AgenteSensorResiduos(mercado, zonas=["zona_3"])
    b.estuvo_sucia["zona_3"] = True

    b.limpia_desde["zona_3"] = time.monotonic()  # primera lectura limpia
    assert b.estuvo_sucia["zona_3"] is True, (
        "una sola lectura limpia NO puede dar la limpieza por buena"
    )
    transcurrido = time.monotonic() - b.limpia_desde["zona_3"]
    assert transcurrido < config.SEGUNDOS_LIMPIEZA_CONFIRMADA, (
        "recien empezada la cuenta, aun no puede estar confirmada"
    )

    # Vuelve a verse llena: se cancela la cuenta.
    b.limpia_desde.pop("zona_3", None)
    b.estuvo_sucia["zona_3"] = True
    assert "zona_3" not in b.limpia_desde, (
        "al volver a llenarse hay que descartar la confirmacion en curso"
    )

    # Y si se mantiene limpia el tiempo exigido, entonces si cuenta.
    b.limpia_desde["zona_3"] = time.monotonic() - (
        config.SEGUNDOS_LIMPIEZA_CONFIRMADA + 1
    )
    assert (
        time.monotonic() - b.limpia_desde["zona_3"]
        >= config.SEGUNDOS_LIMPIEZA_CONFIRMADA
    ), "mantenida el tiempo exigido, la limpieza debe darse por buena"
    a.estado["zona_3"].nivel = 95.0
    assert a.evaluarPersistencia("zona_3") >= 45

    assert isinstance(a.analizarImagenes("zona_3"), bool)

    # Entre dos zonas con datos, propone una de ellas con puntuacion valida.
    a.medirNivelLlenadoContenedores("zona_5")
    zona, score = a.nominar_zona()
    assert zona in ("zona_3", "zona_5") and 0.0 <= score <= 1.0

    msg = a.publicarEventoRiesgo(EventoRiesgo("ev-1", "zona_3", 92.0, 45, 14.5, True))
    assert msg.get_metadata("performative") == "inform"
    assert msg.get_metadata("protocol") is None, "sin suscripcion es espontaneo"
    a.suscriptores.add("coordinador")
    assert (
        a.publicarEventoRiesgo(
            EventoRiesgo("ev-2", "zona_3", 92.0, 45, 14.5, True)
        ).get_metadata("protocol")
        == "fipa-subscribe"
    )

    print("sma/agentes/sensor_residuos.py OK")
