import asyncio
import json
import uuid
from datetime import datetime, timedelta

from spade.behaviour import CyclicBehaviour, OneShotBehaviour, PeriodicBehaviour
from spade.message import Message
from spade.template import Template

from sma import config
from sma.base import AgenteBazurto, ComportamientoBazurto


class AgenteCoordinador(AgenteBazurto):
    def __init__(
        self,
        sensores: list[str] | None = None,
        periodo_cfp: float = config.PERIODO_SUPERVISION,
        plazo_cfp: float = 2.0,
        retraso_suscripcion: float = 1.0,
    ):
        super().__init__("coordinador", rol="Coordinador")
        # Sensores a los que suscribirse y convocar. Con la lista vacia no
        # hay negociacion, lo que permite probar el resto por separado.
        self.sensores = sensores or []
        self.periodo_cfp = periodo_cfp
        self.plazo_cfp = plazo_cfp
        self.retraso_suscripcion = retraso_suscripcion
        # Lo que se sabe de cada zona, juntando lo que aportan los dos
        # sensores: el de residuos da nivel y persistencia, el de aire da
        # gases y tendencia.
        self.eventos: dict[str, dict] = {}
        # Zonas con una peticion de alerta en marcha, todavia sin cerrar.
        self.delegaciones_abiertas: set[str] = set()
        # Zonas con una alerta ya emitida, y hasta cuando cuenta como
        # cubierta. Sin esto el coordinador vuelve a pedir la alerta en
        # cuanto se cierra la anterior, el agente de alertas la rechaza por
        # repetida, y se forma un bucle de peticiones inutiles. El plazo es
        # el mismo que usa el agente de alertas para detectar duplicados,
        # asi los dos comparten criterio.
        self.cubierta_hasta: dict[str, datetime] = {}
        # Negociacion en curso: identificador de la ronda y propuestas que
        # han llegado.
        self.ronda_actual: str | None = None
        self.propuestas: list[dict] = []

    @staticmethod
    def _clave(idZona: str, tipo: str) -> str:
        return f"{idZona}|{tipo}"

    @staticmethod
    def _tipo_de_aviso(datos: dict, riesgo: float) -> str | None:
        if datos.get("gasPeligroso"):
            return "gas"
        if datos.get("zonaLimpiada"):
            return "limpieza"
        if riesgo >= config.UMBRAL_RIESGO_ALERTA:
            return "residuos"
        return None

    def _sigue_vigente(self, idZona: str, tipo: str) -> bool:
        # Antes de reintentar un aviso: lo que anuncia, sigue siendo cierto?
        # Reintentar sin mirar repetia "zona limpia" con el contenedor
        # rebosando (C-20). Se juzga con lo ultimo que dijeron los sensores.
        e = self.eventos.get(idZona, {})
        if tipo == "gas":
            return bool(e.get("gasPeligroso"))
        if tipo == "limpieza":
            return bool(e.get("zonaLimpiada"))
        if tipo == "residuos":
            return self.calcularRiesgo(idZona)[0] >= config.UMBRAL_RIESGO_ALERTA
        return True

    def _zona_ya_cubierta(self, idZona: str, tipo: str) -> bool:
        hasta = self.cubierta_hasta.get(self._clave(idZona, tipo))
        return hasta is not None and datetime.now() < hasta

    def _marcar_cubierta(self, idZona: str, tipo: str) -> None:
        self.cubierta_hasta[self._clave(idZona, tipo)] = datetime.now() + timedelta(
            minutes=config.VENTANA_ALERTA_DUPLICADA
        )

    # --- Lo que sabe hacer el agente ---

    def consultarEventos(self) -> dict[str, dict]:
        return self.eventos

    def calcularRiesgo(self, idZona: str) -> tuple[float, str]:
        e = self.eventos.get(idZona, {})

        # Cada sintoma se lleva a una escala de 0 a 1 para poder sumarlos.
        nR = e.get("nivel", 0.0) / 100.0
        nG = min(e.get("concentracionGases", 0.0) / config.GASES_SATURACION, 1.0)
        nP = min(
            e.get("tiempoSobreLimite", 0) / config.PERSISTENCIA_SATURACION, 1.0
        )
        # Pequeno recargo si la cosa va empeorando: lo que sube preocupa mas
        # que lo estable en el mismo nivel.
        bonus = (
            config.BONUS_AUMENTO_PROGRESIVO if e.get("aumentoProgresivo") else 0.0
        )

        riesgo = min(
            1.0,
            config.PESO_LLENADO * nR
            + config.PESO_GASES * nG
            + config.PESO_PERSISTENCIA * nP
            + bonus,
        )
        riesgo = round(riesgo, 2)

        if riesgo >= config.CORTE_ALTO:
            nivel = "ALTO"
        elif riesgo >= config.CORTE_MEDIO:
            nivel = "MEDIO"
        else:
            nivel = "BAJO"
        return riesgo, nivel

    def priorizarZonas(self) -> list[tuple[str, float, str]]:
        evaluadas = []
        for idZona in self.eventos:
            riesgo, nivel = self.calcularRiesgo(idZona)
            evaluadas.append((idZona, riesgo, nivel))

        return sorted(
            evaluadas,
            key=lambda t: (
                t[1],
                self.eventos[t[0]].get("tiempoSobreLimite", 0),
                self.eventos[t[0]].get("ritmoLlenado", 0.0),
            ),
            reverse=True,
        )

    def _adjudicar(self) -> dict:
        return max(
            self.propuestas,
            key=lambda p: (
                self.calcularRiesgo(p["idZona"])[0],
                self.eventos.get(p["idZona"], {}).get("tiempoSobreLimite", 0),
                self.eventos.get(p["idZona"], {}).get("ritmoLlenado", 0.0),
                p.get("score", 0.0),
            ),
        )

    def delegarAlerta(
        self,
        idZona: str,
        riesgo: float,
        nivel: str,
        reintento: bool = False,
        *,
        tipo: str,
    ) -> Message:
        return self.construir(
            destino="alertas",
            performativa="request",
            contenido={
                "accion": "emitir_alerta",
                "idZona": idZona,
                "riesgo": riesgo,
                "nivel": nivel,
                "reintento": reintento,
                # El TIPO es lo que decide a quien se avisa, y lo que separa
                # los tres flujos del sistema. No se deduce del nivel de
                # riesgo: "residuos" y "gas" pueden tener el mismo riesgo y
                # van a publicos distintos, y "limpieza" ni es un riesgo.
                "tipo": tipo,
                # La evidencia viaja con la peticion porque el agente de
                # alertas tiene que poder explicar POR QUE avisa, y el unico
                # que conoce los datos de todos los sensores es este.
                "evidencia": self.eventos.get(idZona, {}),
            },
            protocolo="fipa-request",
            # Un minuto: emitir por altavoz y correo tarda segundos, y ya no
            # se espera ningun acuse de las personas (correccion C-19).
            reply_by_min=1,
        )

    async def setup(self) -> None:
        print(f"[{self.nombre}] activo como {self.rol}")

        # El reparto de mensajes de este agente es el mas delicado del
        # sistema, porque recibe mensajes de todo el mundo y varios son del
        # mismo tipo. Los `inform` de los sensores son espontaneos (sin
        # protocolo) y los del agente de alertas cierran una peticion, asi
        # que la intencion sola no los distingue: hay que mirar tambien el
        # protocolo. El `~` significa "y que NO cumpla esto".
        inform = Template()
        inform.set_metadata("performative", "inform")
        inform.set_metadata("ontology", config.ONTOLOGIA)

        de_protocolo = Template()
        de_protocolo.set_metadata("protocol", "fipa-request")

        # Y dentro de las peticiones hay dos cosas distintas: las
        # RESPUESTAS del agente de alertas a lo que pedimos, y las ORDENES
        # que manda el supervisor. Comparten protocolo, asi que si no se
        # separan por intencion, un comportamiento le roba los mensajes al
        # otro y el fallo es dificil de ver.
        peticion = Template()
        peticion.set_metadata("performative", "request")

        self.add_behaviour(self.RecibirMediciones(), inform & ~de_protocolo)
        self.add_behaviour(self.SeguirAlertas(), de_protocolo & ~peticion)
        self.add_behaviour(self.AtenderEscalamiento(), de_protocolo & peticion)

        consulta = Template()
        consulta.set_metadata("performative", "query-if")
        self.add_behaviour(self.ResponderSupervision(), consulta)

        # La negociacion solo se monta si hay sensores a los que convocar.
        if self.sensores:
            self.add_behaviour(self.Suscribirse())
            propuesta = Template()
            propuesta.set_metadata("performative", "propose")
            negativa = Template()
            negativa.set_metadata("protocol", "fipa-contract-net")
            # Las DOS claves, no solo el protocolo. Con el protocolo a
            # secas esta plantilla se llevaba tambien las MEDICIONES de un
            # sensor suscrito -que viajan con `fipa-subscribe`-, asi que
            # cada medicion se entregaba dos veces: a `RecibirMediciones` y
            # aqui. SPADE reparte una copia a CADA comportamiento cuya
            # plantilla encaje, no al primero. El sintoma visible era la
            # traza inflada; el riesgo real es que la espera del AGREE lee
            # UN mensaje y se va, asi que una medicion colada en ese
            # instante se comia el AGREE de la suscripcion.
            agree_sub = Template()
            agree_sub.set_metadata("performative", "agree")
            agree_sub.set_metadata("protocol", "fipa-subscribe")
            self.add_behaviour(
                self.RondaContractNet(period=self.periodo_cfp),
                propuesta | negativa | agree_sub,
            )

    class Suscribirse(ComportamientoBazurto, OneShotBehaviour):
        async def run(self) -> None:
            a: "AgenteCoordinador" = self.agent
            # Espera a que los sensores esten registrados en el servidor. Sin
            # esta pausa el mensaje llega antes de que existan y se pierde:
            # SPADE avisa con un "No behaviour matched" que pasa
            # desapercibido, y el sensor nunca queda suscrito.
            #
            # Lo correcto seria un servicio de directorio donde los agentes
            # se anuncien, como el que trae JADE. SPADE no lo tiene.
            #
            # shortcut: espera fija; habria que sustituirla por un
            # descubrimiento real si los agentes llegan a arrancar en orden
            # impredecible.
            await asyncio.sleep(a.retraso_suscripcion)
            for sensor in a.sensores:
                await self.enviar(
                    a.construir(
                        destino=sensor,
                        performativa="subscribe",
                        contenido={"suscripcion": "eventoRiesgo"},
                        protocolo="fipa-subscribe",
                    )
                )
                print(f"[{a.nombre}] SUBSCRIBE -> {sensor}")

    class RondaContractNet(ComportamientoBazurto, PeriodicBehaviour):
        async def run(self) -> None:
            a: "AgenteCoordinador" = self.agent

            candidatas = [
                z for z in a.eventos if a.calcularRiesgo(z)[0] >= config.CORTE_MEDIO
            ]
            if len(candidatas) < 2:
                await self._drenar()
                return

            cid = f"cfp-{uuid.uuid4().hex[:6]}"
            a.ronda_actual, a.propuestas = cid, []
            print(f"\n[{a.nombre}] --- Contract-Net sobre {candidatas} ---")

            for sensor in a.sensores:
                await self.enviar(
                    a.construir(
                        destino=sensor,
                        performativa="cfp",
                        contenido={
                            "accion": "evaluar_riesgo_zonas",
                            "zonas": candidatas,
                        },
                        protocolo="fipa-contract-net",
                        conversation_id=cid,
                        reply_by_min=1,
                    )
                )
            print(f"[{a.nombre}] CFP -> {a.sensores} | {candidatas}")

            # Ventana para recibir propuestas. Lo que llegue tarde no entra
            # en la adjudicacion: si se esperara indefinidamente, un sensor
            # caido dejaria la decision congelada.
            await self._recoger(a.plazo_cfp)

            if not a.propuestas:
                # Nadie propuso a tiempo. Se decide con lo que ya se sabia
                # por las suscripciones, en vez de quedarse bloqueado.
                print(f"[{a.nombre}] sin propuestas antes del reply-by; "
                      f"adjudica con lo conocido")
                zona = a.priorizarZonas()[0][0]
                await self._notificar_adjudicacion(None, cid)
            else:
                ganadora = a._adjudicar()
                zona = ganadora["idZona"]
                await self._notificar_adjudicacion(ganadora, cid)

            riesgo, nivel = a.calcularRiesgo(zona)
            # El tipo se deriva de lo que se sabe de la zona, igual que en
            # `RecibirMediciones`. Antes este camino no lo derivaba y se
            # quedaba con el "residuos" por defecto, asi que una zona
            # adjudicada por una fuga de gas se anunciaba como basuras.
            tipo = a._tipo_de_aviso(a.eventos.get(zona, {}), riesgo)
            if (
                tipo is not None
                and not a._zona_ya_cubierta(zona, tipo)
                and a._clave(zona, tipo) not in a.delegaciones_abiertas
            ):
                a.delegaciones_abiertas.add(a._clave(zona, tipo))
                await self.enviar(a.delegarAlerta(zona, riesgo, nivel, tipo=tipo))
                print(f"[{a.nombre}] REQUEST -> alertas | {zona} (adjudicada, {tipo})")

        async def _recoger(self, plazo: float) -> None:
            a: "AgenteCoordinador" = self.agent
            fin = datetime.now() + timedelta(seconds=plazo)
            while datetime.now() < fin:
                restante = (fin - datetime.now()).total_seconds()
                msg = await self.recibir(timeout=max(restante, 0.1))
                if msg is None:
                    break
                perf = msg.get_metadata("performative")
                if perf == "propose":
                    a.propuestas.append(json.loads(msg.body))
                elif perf == "refuse":
                    print(f"[{a.nombre}] REFUSE <- {msg.sender.user} | no participa")

        async def _drenar(self) -> None:
            # Se leen TODOS los pendientes, no uno: los dos sensores acusan
            # la suscripcion, y uno sin leer se quedaba en el buzon y la
            # traza lo daba por perdido.
            msg = await self.recibir(timeout=0.5)
            while msg is not None:
                if msg.get_metadata("performative") == "agree":
                    print(f"[{self.agent.nombre}] AGREE <- {msg.sender.user} | suscrito")
                msg = await self.recibir(timeout=0.05)

        async def _notificar_adjudicacion(self, ganadora: dict | None, cid: str) -> None:
            a: "AgenteCoordinador" = self.agent
            zona = ganadora["idZona"] if ganadora else "?"
            for p in a.propuestas:
                acepta = p is ganadora
                await self.enviar(
                    a.construir(
                        destino=p["fuente"],
                        performativa="accept-proposal" if acepta else "reject-proposal",
                        contenido={"idZona": p["idZona"], "adjudicada": zona},
                        protocolo="fipa-contract-net",
                        conversation_id=cid,
                    )
                )
            if ganadora:
                print(
                    f"[{a.nombre}] ACCEPT-PROPOSAL -> {ganadora['fuente']} ({zona}) | "
                    f"REJECT-PROPOSAL a los otros {len(a.propuestas) - 1}"
                )

    class ResponderSupervision(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteCoordinador" = self.agent
            zona = json.loads(msg.body).get("idZona", "?")
            # "Atendida" significa que ya se delego una alerta para esa zona,
            # este cerrada o en marcha. Lo contrario seria un evento de
            # riesgo que nadie recogio.
            #
            # Las claves llevan el tipo pegado ("zona_3|residuos"), asi que
            # se compara solo la parte de la zona: al supervisor le basta
            # saber si recibio ALGUNA atencion, del tipo que sea.
            atendido = any(
                k.split("|")[0] == zona
                for k in list(a.cubierta_hasta) + list(a.delegaciones_abiertas)
            )

            await self.enviar(
                a.construir(
                    destino=msg.sender.user,
                    performativa="confirm" if atendido else "disconfirm",
                    contenido={
                        "predicado": "atendido",
                        "idZona": zona,
                        "valor": atendido,
                    },
                    protocolo="fipa-query",
                    conversation_id=msg.get_metadata("conversation-id") or msg.thread,
                    in_reply_to=msg.get_metadata("reply-with"),
                )
            )
            print(
                f"[{a.nombre}] {'CONFIRM' if atendido else 'DISCONFIRM'} "
                f"-> supervisor | {zona} atendido={atendido}"
            )

    class AtenderEscalamiento(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteCoordinador" = self.agent
            datos = json.loads(msg.body)
            accion = datos.get("accion")
            zona = datos.get("idZona", "?")
            cid = msg.get_metadata("conversation-id") or msg.thread

            # Un reintento de algo que ya no es cierto se rechaza ANTES de
            # aceptarlo: es una negativa deliberada, no un fallo (C-20).
            tipo = datos.get("tipo")
            if accion == "escalar" and tipo and not a._sigue_vigente(zona, tipo):
                await self.enviar(
                    a.construir(
                        destino=msg.sender.user,
                        performativa="refuse",
                        contenido={"accion": accion, "idZona": zona, "tipo": tipo,
                                   "motivo": "hecho_no_vigente"},
                        protocolo="fipa-request",
                        conversation_id=cid,
                        in_reply_to=msg.get_metadata("reply-with"),
                    )
                )
                print(f"[{a.nombre}] REFUSE -> supervisor | {zona} {tipo} ya no es cierto")
                return

            # Primero se acepta la orden y luego se ejecuta. El supervisor
            # mide cuanto tardan en contestarle, asi que hacer el trabajo
            # antes de responder podria hacerle creer que este agente cayo.
            await self.enviar(
                a.construir(
                    destino=msg.sender.user,
                    performativa="agree",
                    contenido={"accion": accion, "idZona": zona},
                    protocolo="fipa-request",
                    conversation_id=cid,
                    in_reply_to=msg.get_metadata("reply-with"),
                )
            )
            print(f"[{a.nombre}] AGREE -> supervisor | {accion} {zona}")

            if accion == "escalar":
                # El TIPO viene en la orden del supervisor, que lo obtuvo de
                # alertas. Antes estaba fijo en "residuos" en estas tres
                # lineas, y era el defecto A: un gas no confirmado se
                # reintentaba como residuos, de modo que la gente que lo
                # respiraba no recibia el segundo aviso y la autoridad
                # recibia un oficio de basuras que nadie pidio.
                tipo = datos.get("tipo")
                if tipo is None:
                    # Mejor no reintentar que reintentar a ciegas: suponer
                    # el tipo es justo lo que causaba el defecto.
                    raise ValueError(
                        f"orden de escalar {zona} sin tipo; no se puede reintentar"
                    )

                # Levantar la cobertura es lo que permite reintentar. Si no
                # se hiciera, el propio filtro antiduplicados bloquearia el
                # reintento que el supervisor acaba de ordenar.
                a.cubierta_hasta.pop(a._clave(zona, tipo), None)
                riesgo, nivel = a.calcularRiesgo(zona)
                a.delegaciones_abiertas.add(a._clave(zona, tipo))
                await self.enviar(
                    a.delegarAlerta(zona, riesgo, nivel, reintento=True, tipo=tipo)
                )
                print(f"[{a.nombre}] REQUEST -> alertas | {zona} REINTENTO ({tipo})")

            elif accion == "recalcular_riesgo":
                excluido = datos.get("excluir")
                # Se olvida lo que aporto el sensor caido: sus datos ya no
                # son de fiar, y conservarlos haria que el riesgo pareciera
                # mejor fundado de lo que esta.
                if excluido == "sensor_aire":
                    for e in a.eventos.values():
                        e.pop("concentracionGases", None)
                        e.pop("aumentoProgresivo", None)
                riesgo, nivel = a.calcularRiesgo(zona)
                a.priorizarZonas()
                print(
                    f"[{a.nombre}] recalculado sin {excluido} | "
                    f"{zona} riesgo={riesgo} ({nivel})"
                )

    class RecibirMediciones(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteCoordinador" = self.agent
            datos = json.loads(msg.body)
            zona = datos["idZona"]

            # Se fusiona con lo que ya se sabia de la zona en lugar de
            # reemplazarlo: cada sensor aporta campos distintos del mismo
            # cuadro, y sustituir perderia la mitad.
            a.eventos.setdefault(zona, {}).update(datos)

            a.consultarEventos()
            riesgo, nivel = a.calcularRiesgo(zona)
            prioridad = a.priorizarZonas()

            print(
                f"[{a.nombre}] INFORM <- {msg.sender.user} | {zona} "
                f"riesgo={riesgo} ({nivel}) | prioridad: "
                f"{[(z, r) for z, r, _ in prioridad]}"
            )

            # De que tipo es este aviso. El criterio esta en el agente y no
            # aqui porque la adjudicacion del Contract-Net necesita el
            # mismo. Se le pasa `datos` -el mensaje que acaba de llegar- y
            # no lo acumulado de la zona: un `gasPeligroso` que ya paso no
            # debe seguir disparando avisos de gas.
            tipo = a._tipo_de_aviso(datos, riesgo)
            if tipo is None:
                return  # no hay nada que avisar: el caso mas frecuente

            clave = a._clave(zona, tipo)
            if clave in a.delegaciones_abiertas:
                return  # ya hay una peticion en marcha de este mismo tipo
            if a._zona_ya_cubierta(zona, tipo):
                return  # ya se aviso de esto hace poco: no insistir

            a.delegaciones_abiertas.add(clave)
            await self.enviar(a.delegarAlerta(zona, riesgo, nivel, tipo=tipo))
            print(
                f"[{a.nombre}] REQUEST -> alertas | {zona} tipo={tipo} "
                f"riesgo={riesgo} {nivel}"
            )

    class SeguirAlertas(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteCoordinador" = self.agent
            perf = msg.get_metadata("performative")
            datos = json.loads(msg.body)
            zona = datos.get("idZona", "?")

            if perf == "agree":
                print(f"[{a.nombre}] AGREE <- alertas | {zona} aceptada")
                return  # el compromiso sigue abierto hasta el cierre

            # Las otras tres respuestas cierran la conversacion, y en los
            # tres casos la zona queda cubierta. Incluso cuando falla un
            # canal: reintentar es cosa del supervisor, no de este agente,
            # y su orden de escalar levanta la cobertura para poder hacerlo.
            #
            # El tipo vuelve en la respuesta porque sin el no se sabria cual
            # de las coberturas cerrar, y podria quedar abierta para siempre
            # una peticion de gas.
            tipo = datos.get("tipo", "residuos")
            a.delegaciones_abiertas.discard(a._clave(zona, tipo))
            a._marcar_cubierta(zona, tipo)
            if perf == "inform":
                print(f"[{a.nombre}] INFORM(done) <- alertas | {zona} EMITIDA")
            elif perf == "failure":
                print(f"[{a.nombre}] FAILURE <- alertas | {zona} un canal no entrego")
            elif perf == "refuse":
                print(f"[{a.nombre}] REFUSE <- alertas | {zona} duplicada")


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.agentes.coordinador`.
    # Prueba la formula de riesgo, el reparto de mensajes y la adjudicacion,
    # sin levantar la plataforma.
    c = AgenteCoordinador()
    assert c.consultarEventos() == {}

    # Una zona sin datos tiene riesgo cero, no un riesgo "por defecto".
    assert c.calcularRiesgo("zona_3") == (0.0, "BAJO")

    # Dos casos con el resultado calculado a mano. Si alguien cambia los
    # pesos de config.py, estas dos comprobaciones fallan y obligan a
    # revisar el cambio en vez de dejarlo pasar.
    c.eventos["zona_3"] = {
        "idZona": "zona_3",
        "nivel": 92.0,
        "concentracionGases": 850.0,
        "tiempoSobreLimite": 45,
        "aumentoProgresivo": True,
    }
    riesgo, nivel = c.calcularRiesgo("zona_3")
    assert (riesgo, nivel) == (0.90, "ALTO"), f"esperaba (0.90, ALTO), dio ({riesgo}, {nivel})"

    c.eventos["zona_5"] = {
        "idZona": "zona_5",
        "nivel": 78.0,
        "concentracionGases": 640.0,
        "tiempoSobreLimite": 30,
        "aumentoProgresivo": False,
    }
    assert c.calcularRiesgo("zona_5") == (0.66, "MEDIO")

    # El orden de prioridad va de mas a menos riesgo.
    orden = [z for z, _, _ in c.priorizarZonas()]
    assert orden == ["zona_3", "zona_5"], orden

    # Y solo una de las dos supera el umbral para alertar.
    assert c.calcularRiesgo("zona_3")[0] >= config.UMBRAL_RIESGO_ALERTA
    assert c.calcularRiesgo("zona_5")[0] < config.UMBRAL_RIESGO_ALERTA

    req = c.delegarAlerta("zona_3", 0.90, "ALTO", tipo="residuos")
    assert req.get_metadata("performative") == "request"
    assert req.get_metadata("protocol") == "fipa-request"
    assert str(req.to) == "alertas@localhost"

    # El reparto de mensajes tiene que separar los dos tipos de `inform`:
    # el de un sensor y el cierre de una peticion.
    inform = Template()
    inform.set_metadata("performative", "inform")
    inform.set_metadata("ontology", config.ONTOLOGIA)
    de_protocolo = Template()
    de_protocolo.set_metadata("protocol", "fipa-request")
    mediciones = inform & ~de_protocolo

    espontaneo = c.construir("coordinador", "inform", {"idZona": "zona_3"})
    cierre = c.construir("coordinador", "inform", {"idZona": "zona_3"},
                         protocolo="fipa-request")
    assert mediciones.match(espontaneo), "deberia aceptar el INFORM de un sensor"
    assert not mediciones.match(cierre), "no deberia aceptar el cierre de alertas"
    assert de_protocolo.match(cierre), "el cierre va al otro comportamiento"

    # Y la plantilla de la negociacion NO puede quedarse con las
    # mediciones. SPADE entrega una copia a CADA comportamiento cuya
    # plantilla encaje, asi que una plantilla demasiado ancha no roba el
    # mensaje: lo DUPLICA, y el defecto no se ve hasta contar la traza.
    # Una medicion de un sensor suscrito viaja con `fipa-subscribe`, el
    # mismo protocolo que el AGREE de la suscripcion.
    propuesta = Template()
    propuesta.set_metadata("performative", "propose")
    negativa = Template()
    negativa.set_metadata("protocol", "fipa-contract-net")
    agree_sub = Template()
    agree_sub.set_metadata("performative", "agree")
    agree_sub.set_metadata("protocol", "fipa-subscribe")
    negociacion = propuesta | negativa | agree_sub

    suscrita = c.construir("coordinador", "inform", {"idZona": "zona_3"},
                           protocolo="fipa-subscribe")
    acuse_sub = c.construir("coordinador", "agree", {"idZona": "zona_3"},
                            protocolo="fipa-subscribe")
    assert mediciones.match(suscrita), "la medicion suscrita sigue siendo medicion"
    assert not negociacion.match(suscrita), "la negociacion no puede duplicar mediciones"
    assert negociacion.match(acuse_sub), "pero si tiene que recoger el AGREE"

    # Tras cerrar una alerta la zona queda cubierta y no se vuelve a pedir,
    # hasta que pase la ventana.
    assert c._zona_ya_cubierta("zona_3", "residuos") is False
    c._marcar_cubierta("zona_3", "residuos")
    assert c._zona_ya_cubierta("zona_3", "residuos") is True, "deberia estar cubierta"
    assert c._zona_ya_cubierta("zona_5", "residuos") is False, "otra zona no se afecta"
    c.cubierta_hasta[c._clave("zona_3", "residuos")] = (
        datetime.now() - timedelta(seconds=1)
    )
    assert c._zona_ya_cubierta("zona_3", "residuos") is False, "la ventana expiro"

    # Una alerta de residuos NO puede tapar una de gas en la misma zona: son
    # avisos distintos, para publicos distintos. Es el fallo que evita
    # llevar la cobertura por zona Y tipo en vez de solo por zona.
    c._marcar_cubierta("zona_3", "residuos")
    assert c._zona_ya_cubierta("zona_3", "residuos") is True
    assert c._zona_ya_cubierta("zona_3", "gas") is False, (
        "el gas no debe quedar bloqueado por una alerta de residuos"
    )

    # El tipo viaja en la peticion, que es lo que decide la audiencia.
    req_gas = c.delegarAlerta("zona_3", 0.9, "ALTO", tipo="gas")
    assert json.loads(req_gas.body)["tipo"] == "gas"

    # Y omitirlo ya no supone "residuos": falla. Este assert sustituye al
    # que comprobaba el valor por defecto, porque ese valor por defecto era
    # la causa del defecto A.
    try:
        c.delegarAlerta("zona_3", 0.9, "ALTO")  # type: ignore[call-arg]
    except TypeError:
        pass
    else:
        raise AssertionError("delegarAlerta sin tipo debio fallar")

    # La derivacion del tipo, que ahora comparten los dos caminos que piden
    # alertas. El gas gana al resto porque afecta a la salud ahora mismo.
    assert c._tipo_de_aviso({"gasPeligroso": True}, 0.1) == "gas"
    assert c._tipo_de_aviso({"zonaLimpiada": True}, 0.1) == "limpieza"
    assert c._tipo_de_aviso({"gasPeligroso": True, "zonaLimpiada": True}, 0.9) == "gas"
    assert c._tipo_de_aviso({}, 0.99) == "residuos"
    assert c._tipo_de_aviso({}, 0.1) is None, "sin motivo no se avisa"

    # C-20: un reintento solo procede si lo que anuncia sigue siendo cierto.
    v = AgenteCoordinador()
    v.eventos["zona_3"] = {"zonaLimpiada": True}
    assert v._sigue_vigente("zona_3", "limpieza"), "recien limpia: se puede reintentar"
    v.eventos["zona_3"].update({"concepto": "CambioEstado", "zonaLimpiada": False})
    assert not v._sigue_vigente("zona_3", "limpieza"), "volvio a ensuciarse: no se anuncia limpia"
    v.eventos["zona_5"] = {"gasPeligroso": True}
    assert v._sigue_vigente("zona_5", "gas")
    v.eventos["zona_5"]["gasPeligroso"] = False
    assert not v._sigue_vigente("zona_5", "gas"), "el gas se fue: no se repite la alarma"
    v.eventos["zona_1"] = {"nivel": 100.0, "concentracionGases": 1000.0, "tiempoSobreLimite": 60}
    assert v._sigue_vigente("zona_1", "residuos")
    v.eventos["zona_1"]["nivel"] = 5.0
    v.eventos["zona_1"]["tiempoSobreLimite"] = 0
    assert not v._sigue_vigente("zona_1", "residuos"), "ya la vaciaron"

    # La adjudicacion va por riesgo real, no por la puntuacion propuesta.
    c.propuestas = [
        {"idZona": "zona_5", "score": 0.95, "fuente": "sensor_aire"},
        {"idZona": "zona_3", "score": 0.30, "fuente": "sensor_residuos"},
    ]
    ganadora = c._adjudicar()
    assert ganadora["idZona"] == "zona_3", (
        "debe ganar zona_3 por riesgo real 0.90 aunque zona_5 propusiera score 0.95"
    )
    assert ganadora["fuente"] == "sensor_residuos", "se adjudica a UN proponente"

    # Desempate: zona_7 es identica a zona_3 salvo en el ritmo de llenado,
    # que no entra en la formula. Mismo riesgo y mismo tiempo, asi que
    # decide el tercer criterio.
    c.eventos["zona_3"]["ritmoLlenado"] = 14.5
    c.eventos["zona_7"] = dict(c.eventos["zona_3"], idZona="zona_7", ritmoLlenado=2.0)
    c.propuestas = [
        {"idZona": "zona_3", "score": 0.9, "fuente": "sensor_residuos"},
        {"idZona": "zona_7", "score": 0.9, "fuente": "sensor_aire"},
    ]
    assert c.calcularRiesgo("zona_3") == c.calcularRiesgo("zona_7"), "deben empatar"
    assert c._adjudicar()["idZona"] == "zona_3", (
        "a igual riesgo y tiempo gana mayor ritmoLlenado"
    )

    # Dos propuestas de la MISMA zona: se adjudica a una sola, la de mayor
    # puntuacion.
    c.propuestas = [
        {"idZona": "zona_3", "score": 0.50, "fuente": "sensor_residuos"},
        {"idZona": "zona_3", "score": 0.97, "fuente": "sensor_aire"},
    ]
    assert c._adjudicar()["fuente"] == "sensor_aire", (
        "con la misma zona propuesta dos veces decide el score"
    )
    del c.eventos["zona_7"]

    print("sma/agentes/coordinador.py OK")
    print(f"  zona_3 -> {c.calcularRiesgo('zona_3')}")
    print(f"  zona_5 -> {c.calcularRiesgo('zona_5')}")
