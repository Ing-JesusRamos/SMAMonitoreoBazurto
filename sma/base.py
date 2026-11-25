import asyncio
import json
import traceback
import uuid
from datetime import datetime
from typing import Any

from spade.agent import Agent
from spade.behaviour import CyclicBehaviour, PeriodicBehaviour
from spade.fipa_message import FIPAMessageBuilder
from spade.message import Message

from sma import config, diagnostico, persistencia


def _transferir_metadatos(msg: Message) -> Message:
    sombra = getattr(msg, "metadata", None)
    if isinstance(sombra, dict):
        for clave, valor in sombra.items():
            if valor is not None:
                msg.set_metadata(str(clave), str(valor))
    return msg


class AgenteBazurto(Agent):
    def __init__(self, nombre: str, rol: str):
        super().__init__(config.jid(nombre), config.PASSWORD_AGENTES)
        self.nombre = nombre
        # El rol que cumple en el diseno. Es solo informativo: SPADE no tiene
        # roles, asi que se guarda aqui para poder rastrearlo en los logs.
        self.rol = rol
        # Agentes que pidieron recibir lo que este publique.
        self.suscriptores: set[str] = set()

    def construir(
        self,
        destino: str,
        performativa: str,
        contenido: Any,
        protocolo: str | None = None,
        conversation_id: str | None = None,
        in_reply_to: str | None = None,
        reply_by_min: int | None = None,
    ) -> Message:
        b = (
            FIPAMessageBuilder(sender=str(self.jid), receiver=config.jid(destino))
            .set_performative(performativa)
            .set_ontology(config.ONTOLOGIA)
            .set_body(contenido)
        )
        if protocolo:
            b.set_protocol(protocolo)
        if in_reply_to:
            b.set_in_reply_to(in_reply_to)
        if reply_by_min is not None:
            b.set_reply_by(reply_by_min)

        cid = conversation_id or f"{self.nombre}-{uuid.uuid4().hex[:8]}"
        b.set_conversation_id(cid)

        msg = _transferir_metadatos(b.build())
        # `thread` es el campo propio de SPADE para agrupar los mensajes de
        # una misma conversacion, y ese si viaja siempre. Se le pone el mismo
        # valor que al identificador de FIPA para que coincidan.
        msg.thread = cid
        return msg


class ComportamientoBazurto:
    # Cuanto esperar antes de reintentar tras un fallo. Es un suelo, no un
    # periodo: un comportamiento periodico espera el mayor de los dos.
    _PAUSA_FALLO = 1.0

    _fallos_seguidos = 0

    # Lo ultimo que se declaro, para no repetirlo. Ver `_declarar`.
    _ultima_declaracion: tuple[str, str] | None = None

    async def _run(self) -> None:
        try:
            await super()._run()
        except asyncio.CancelledError:
            # Apagar el agente no es un fallo del comportamiento.
            raise
        except Exception as e:  # noqa: BLE001
            self._fallos_seguidos += 1
            await self._declarar(
                "AVERIADO",
                f"{type(e).__name__}: {e}",
                # La traza completa solo la primera vez de cada racha: un
                # fallo que se repite cada ciclo llenaria la consola y
                # taparia justo lo que hay que leer.
                traza=traceback.format_exc() if self._fallos_seguidos == 1 else None,
            )
            await asyncio.sleep(self._espera_tras_fallo())
        else:
            if self._fallos_seguidos:
                # Se recupero. Sin esta fila el agente se queda AVERIADO
                # para siempre por un fallo que ya paso.
                fallos, self._fallos_seguidos = self._fallos_seguidos, 0
                await self._declarar("OK", f"recuperado tras {fallos} fallo(s)")

    def _espera_tras_fallo(self) -> float:
        periodo = getattr(self, "period", None)
        base = max(periodo.total_seconds() if periodo else 0.0, self._PAUSA_FALLO)
        # 2**(n-1): el primer fallo espera la base, sin castigo anadido.
        #
        # El exponente va acotado y no es cosmetico. `base * 2**n` lanza
        # OverflowError a partir de n=1024, porque el entero deja de caber
        # en un float (comprobado). Con el techo de 300 s, 1024 fallos
        # seguidos son ~3,5 dias de averia continua: un puente con el sensor
        # roto. Y reventaria DENTRO del manejador de excepciones, el unico
        # sitio donde no nos lo podemos permitir, matando justo el
        # comportamiento que vino a salvar.
        veces = min(self._fallos_seguidos - 1, 20)
        return min(base * 2**veces, config.TECHO_ESPERA_FALLO)

    async def _declarar(
        self,
        salud: str,
        sintoma: str,
        traza: str | None = None,
        sensor: str | None = None,
        indicadores: dict[str, Any] | None = None,
    ) -> None:
        nombre = getattr(self.agent, "nombre", "?")
        if (salud, sintoma) == self._ultima_declaracion:
            return
        self._ultima_declaracion = (salud, sintoma)
        print(f"[{nombre}] {salud} | {type(self).__name__}: {sintoma}")
        if traza:
            print(traza.rstrip())
        try:
            await persistencia.declarar_estado(
                agente=nombre,
                rol=getattr(self.agent, "rol", "desconocido"),
                comportamiento=type(self).__name__,
                sensor=sensor,
                salud=salud,
                sintoma=sintoma,
                # Los numeros crudos que llevaron al juicio van con la fila.
                # Sin ellos, "lente cubierto" es una afirmacion sin respaldo
                # y nadie puede revisar despues si el umbral estaba bien.
                indicadores={
                    "fallos_seguidos": self._fallos_seguidos,
                    **(indicadores or {}),
                },
            )
        except Exception as e:  # noqa: BLE001
            print(f"[{nombre}] ademas, no se pudo anotar el estado: {e}")

    async def enviar(self, msg: Message) -> None:
        await self.send(msg)
        await self._registrar("ENVIADO", msg)

    async def recibir(self, timeout: float | None = None) -> Message | None:
        msg = await self.receive(timeout=timeout)
        if msg is not None:
            await self._registrar("RECIBIDO", msg)
        return msg

    @staticmethod
    async def _registrar(direccion: str, msg: Message) -> None:
        await persistencia.registrar(
            direccion=direccion,
            performativa=msg.get_metadata("performative") or "desconocida",
            emisor=str(msg.sender),
            receptor=str(msg.to),
            contenido=msg.body or "",
            ontologia=msg.get_metadata("ontology") or config.ONTOLOGIA,
            protocolo=msg.get_metadata("protocol"),
            conversation_id=msg.get_metadata("conversation-id") or msg.thread,
            reply_with=msg.get_metadata("reply-with"),
            in_reply_to=msg.get_metadata("in-reply-to"),
            reply_by=msg.get_metadata("reply-by"),
        )


class ComportamientoDiagnostico(ComportamientoBazurto, PeriodicBehaviour):
    async def run(self) -> None:
        a = self.agent
        # A UN HILO, no en linea. Medir los indicadores de la camara exige
        # capturar un fotograma, y `cap.read()` es E/S bloqueante de unos
        # 30 ms. Cada segundo, en el bucle de asyncio, serian 30 ms en los
        # que ningun agente avanza y los plazos del supervisor empiezan a
        # mentir. Es la misma regla que ya costo un "database is locked"
        # (§5.9): nada que bloquee el bucle dentro de un comportamiento.
        indicadores = await asyncio.to_thread(
            a.mercado.indicadoresSensor, a.sensor_hardware
        )

        # --- Lo que el sensor ha aprendido de SU zona a ESTA hora (D6) ---
        zona = a.zonas[0]
        hora = datetime.now().hour
        if a.sensor_hardware == "camara" and indicadores:
            base = await persistencia.leer_linea_base(zona, a.sensor_hardware, hora)
            umbral = diagnostico.umbral_varianza(base)
            sintoma = diagnostico.sintoma_camara(indicadores, umbral)
        else:
            umbral = None
            sintoma = diagnostico.SINTOMAS[a.sensor_hardware](indicadores)

        salud, sintoma = a.antirrebote.observar(sintoma, bool(indicadores))

        # Se aprende SOLO cuando el sensor esta sano, y esta condicion es lo
        # mas importante de toda la pieza 7. Si aprendiera con el lente
        # tapado, en unas horas la linea base diria que una varianza de 0.5
        # es lo normal de esa zona, y entonces... el suelo absoluto de D9
        # seguiria detectandolo. Las dos defensas son a proposito: una
        # evita envenenar el aprendizaje y la otra evita que un
        # envenenamiento silencie la alarma. Con una sola, el dia que
        # fallara no habria nada detras.
        if salud == "OK" and umbral is not None:
            nueva = await persistencia.actualizar_linea_base(
                zona, a.sensor_hardware, hora, indicadores["varianza_espacial"]
            )
            nuevo_umbral = diagnostico.umbral_varianza(nueva)
            # "Se recalibra solo y lo declara": sin esta linea el sistema se
            # adaptaria en secreto, y un umbral que cambia sin dejar rastro
            # es imposible de sustentar y peor de depurar.
            if abs(nuevo_umbral - umbral) > config.CAMBIO_UMBRAL_DECLARABLE:
                await self._declarar(
                    "OK",
                    f"recalibrado: el umbral de varianza de {zona} a las"
                    f" {hora}h pasa de {umbral:.2f} a {nuevo_umbral:.2f}"
                    f" con {nueva['n']} muestras",
                    sensor=a.sensor_hardware,
                    indicadores={"umbral_anterior": round(umbral, 3),
                                 "umbral_nuevo": round(nuevo_umbral, 3),
                                 "media": round(nueva["media"], 3),
                                 "desviacion": round(nueva["desviacion"], 3),
                                 "n": nueva["n"]},
                )
                return  # ya se declaro este ciclo

        # El agente se queda con su propio estado, y de ahi lo lee
        # `estado_activo` cuando el supervisor pregunta. Antes contestaba
        # `True` fijo: ese era el defecto D.
        a.salud, a.sintoma = salud, sintoma

        # `_declarar` solo escribe cuando cambia, asi que esto se puede
        # llamar cada segundo sin llenar la tabla.
        await self._declarar(
            salud,
            sintoma or "sin novedad",
            sensor=a.sensor_hardware,
            indicadores=indicadores,
        )


class ComportamientoRespuestaEstado(ComportamientoBazurto, CyclicBehaviour):
    async def run(self) -> None:
        msg = await self.recibir(timeout=5)
        if msg is None:
            return

        a = self.agent
        # `responde_supervision` en False hace que el agente ignore la
        # pregunta: finge estar caido para demostrar que el supervisor lo
        # detecta. Con `getattr` porque solo los sensores lo tienen.
        if not getattr(a, "responde_supervision", True):
            print(f"[{a.nombre}] (averiado) ignora el QUERY-IF del supervisor")
            return

        operativo = a.salud != "AVERIADO"
        await self.enviar(
            a.construir(
                destino=msg.sender.user,
                performativa="confirm" if operativo else "disconfirm",
                contenido={
                    "predicado": "estado_activo",
                    "valor": operativo,
                    "salud": a.salud,
                    "sensor": getattr(a, "sensor_hardware", None),
                    "descripcion": a.sintoma,
                },
                protocolo="fipa-query",
                conversation_id=msg.get_metadata("conversation-id") or msg.thread,
                in_reply_to=msg.get_metadata("reply-with"),
            )
        )
        etiqueta = "CONFIRM" if operativo else "DISCONFIRM"
        print(
            f"[{a.nombre}] {etiqueta} -> supervisor | estado_activo={operativo}"
            f" salud={a.salud}" + (f" ({a.sintoma})" if a.sintoma else "")
        )


class ComportamientoSuscripcion(ComportamientoBazurto, CyclicBehaviour):
    async def run(self) -> None:
        msg = await self.recibir(timeout=5)
        if msg is None:
            return
        a = self.agent
        a.suscriptores.add(msg.sender.user)
        await self.enviar(
            a.construir(
                destino=msg.sender.user,
                performativa="agree",
                contenido={"suscripcion": "eventoRiesgo", "aceptada": True},
                protocolo="fipa-subscribe",
                conversation_id=msg.get_metadata("conversation-id") or msg.thread,
                in_reply_to=msg.get_metadata("reply-with"),
            )
        )
        print(f"[{a.nombre}] AGREE -> {msg.sender.user} | suscripcion aceptada")


class ComportamientoCFP(ComportamientoBazurto, CyclicBehaviour):
    async def run(self) -> None:
        msg = await self.recibir(timeout=5)
        if msg is None:
            return
        a = self.agent
        cid = msg.get_metadata("conversation-id") or msg.thread
        responder_a = msg.get_metadata("reply-with")

        propuesta = a.nominar_zona()

        if propuesta is None:
            # Si no hay datos para proponer nada, se dice que no ANTES de
            # intentarlo. Callarse dejaria al coordinador esperando.
            await self.enviar(
                a.construir(
                    destino=msg.sender.user,
                    performativa="refuse",
                    contenido={"motivo": "sin_datos_suficientes"},
                    protocolo="fipa-contract-net",
                    conversation_id=cid,
                    in_reply_to=responder_a,
                )
            )
            print(f"[{a.nombre}] REFUSE -> coordinador | nada que proponer")
            return

        zona, score = propuesta
        await self.enviar(
            a.construir(
                destino=msg.sender.user,
                performativa="propose",
                contenido={"idZona": zona, "score": score, "fuente": a.nombre},
                protocolo="fipa-contract-net",
                conversation_id=cid,
                in_reply_to=responder_a,
            )
        )
        print(f"[{a.nombre}] PROPOSE -> coordinador | {zona} score={score}")


class ComportamientoAdjudicacion(ComportamientoBazurto, CyclicBehaviour):
    async def run(self) -> None:
        msg = await self.recibir(timeout=5)
        if msg is None:
            return
        a = self.agent
        perf = msg.get_metadata("performative")
        zona = json.loads(msg.body).get("idZona", "?")
        if perf == "accept-proposal":
            print(f"[{a.nombre}] ACCEPT-PROPOSAL <- coordinador | {zona} adjudicada")
        else:
            print(f"[{a.nombre}] REJECT-PROPOSAL <- coordinador | {zona} descartada")


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.base`.
    # No levanta agentes ni necesita servidor: solo arma un mensaje y
    # comprueba que el parche de metadatos hizo su trabajo.
    from spade.fipa_message import InvalidPerformativeError
    from spade.template import Template

    a = AgenteBazurto("sensor_aire", "MonitorCondicionesAmbientales")
    msg = a.construir(
        destino="coordinador",
        performativa="inform",
        contenido={"zona": "zona_3", "concentracionGases": 850.0},
        protocolo="fipa-request",
        conversation_id="cu01-zona3-001",
    )

    # Esto es justo lo que el fallo de SPADE rompia.
    assert msg.get_metadata("performative") == "inform", "el parche no aplico"
    assert msg.get_metadata("ontology") == "AmbientalBazurto"
    assert msg.get_metadata("protocol") == "fipa-request"
    assert msg.get_metadata("conversation-id") == "cu01-zona3-001"
    assert msg.thread == "cu01-zona3-001"

    # Y esto, que los datos van a viajar de verdad por la red.
    assert len(msg._metadata) > 0, "los metadatos no llegarian por XMPP"

    # El filtrado por tipo de mensaje tiene que funcionar: es como cada
    # agente reparte lo que le llega entre sus comportamientos.
    t_ok = Template()
    t_ok.set_metadata("performative", "inform")
    assert t_ok.match(msg), "el Template deberia hacer match"

    t_no = Template()
    t_no.set_metadata("performative", "request")
    assert not t_no.match(msg), "el Template no deberia hacer match"

    # Una intencion inventada debe fallar al construir el mensaje.
    # 'inform-done' suena a FIPA pero no existe: es el nombre de un paso
    # dentro de un protocolo, no una intencion valida.
    try:
        a.construir("coordinador", "inform-done", {})
    except InvalidPerformativeError:
        pass
    else:
        raise AssertionError("inform-done deberia ser rechazada: no es FIPA")

    assert json.loads(msg.body)["zona"] == "zona_3"
    assert str(msg.to) == "coordinador@localhost"

    # --- La red de seguridad ---------------------------------------------
    # Se le inyecta una excepcion a un comportamiento y se comprueba lo que
    # pide el criterio de la pieza 1: que siga vivo en el siguiente ciclo y
    # que el fallo quede en `estado_agente` como AVERIADO.
    import asyncio
    import tempfile
    from pathlib import Path

    class Explosivo(ComportamientoBazurto, CyclicBehaviour):
        _PAUSA_FALLO = 0.01  # para no tardar segundos en la comprobacion

        def __init__(self) -> None:
            super().__init__()
            self.vueltas = 0

        async def run(self) -> None:
            self.vueltas += 1
            if self.vueltas <= 2:
                raise ValueError("sensor desconectado")
            if self.vueltas == 3:
                raise OSError("puerto ocupado")

    async def _comprobar_red() -> None:
        tmp = Path(tempfile.gettempdir()) / "bazurto_base_test.db"
        tmp.unlink(missing_ok=True)
        # `declarar_estado` resuelve la ruta al llamar, asi que basta con
        # mover la de config para no tocar la base de verdad.
        original, config.RUTA_BD = config.RUTA_BD, str(tmp)
        try:
            await persistencia.iniciar(str(tmp))

            b = Explosivo()
            b.agent = None  # la red no debe depender de tener agente
            # Esto es lo que hace el bucle de SPADE en cada ciclo.
            for _ in range(5):
                await b._run()

            assert b.vueltas == 5, f"el comportamiento murio en la vuelta {b.vueltas}"
            assert not b.is_killed(), "SPADE no deberia haber llegado a matarlo"
            assert b._fallos_seguidos == 0, "no se marco la recuperacion"

            async with aiosqlite.connect(str(tmp)) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    "SELECT salud, sintoma, comportamiento, indicadores FROM estado_agente"
                    " ORDER BY id_estado"
                ) as cur:
                    filas = [dict(f) async for f in cur]

            # Tres fallos, DOS averias declaradas: el segundo era identico al
            # primero y no se repite. Eso es lo que convierte una noche de
            # ~8.600 filas en dos.
            # La red cuelga de un metodo PRIVADO de SPADE. Si una version
            # futura renombra `_run` o deja de llamarlo desde `_step`,
            # nuestro `_run` no se ejecutaria nunca y la red desapareceria
            # sin un solo mensaje de error: un fallo silencioso dentro de lo
            # que existe para que no haya fallos silenciosos. Estos dos
            # asserts lo convierten en un fallo ruidoso aqui.
            assert "_run" in CyclicBehaviour._step.__code__.co_names, (
                "SPADE ya no llama a _run desde _step: la red no se aplica"
            )
            # La progresion del reintento, sin dormir: es una funcion pura
            # del contador de fallos, asi que se comprueba moviendo el
            # contador a mano. Con el periodo real de 5 s.
            from datetime import timedelta

            lento = Explosivo()
            lento._PAUSA_FALLO = 0.0
            lento.period = timedelta(seconds=5)
            esperas = []
            for n in range(1, 9):
                lento._fallos_seguidos = n
                esperas.append(lento._espera_tras_fallo())
            assert esperas == [5, 10, 20, 40, 80, 160, 300, 300], esperas

            # El primer reintento NO se castiga: un fallo pasajero se cura
            # igual de rapido que antes de espaciar nada.
            assert esperas[0] == 5.0

            # Y lo que de verdad importa: mil fallos no desbordan. Sin el
            # tope del exponente esto lanzaria OverflowError dentro del
            # manejador de excepciones y mataria el comportamiento.
            lento._fallos_seguidos = 100_000
            assert lento._espera_tras_fallo() == config.TECHO_ESPERA_FALLO

            mro = Explosivo.__mro__
            assert mro.index(ComportamientoBazurto) < mro.index(CyclicBehaviour), (
                "ComportamientoBazurto debe ir ANTES del tipo de SPADE"
            )

            saludes = [f["salud"] for f in filas]
            assert saludes == ["AVERIADO", "AVERIADO", "OK"], saludes
            assert "sensor desconectado" in filas[0]["sintoma"]
            assert "puerto ocupado" in filas[1]["sintoma"], "el sintoma nuevo se perdio"
            assert filas[1]["comportamiento"] == "Explosivo"
            assert json.loads(filas[1]["indicadores"])["fallos_seguidos"] == 3
            assert "recuperado tras 3" in filas[2]["sintoma"]

            # Un valor de salud inventado lo rechaza la propia tabla.
            try:
                await persistencia.declarar_estado("x", "y", "REGULARCITO")
            except aiosqlite.IntegrityError:
                pass
            else:
                raise AssertionError("el CHECK de salud no rechazo un valor invalido")
        finally:
            config.RUTA_BD = original
            tmp.unlink(missing_ok=True)

        print(
            f"  red de seguridad: {b.vueltas} vueltas vivas, 3 fallos,"
            f" {len(filas)} estados declarados"
        )

    import aiosqlite

    asyncio.run(_comprobar_red())

    print("sma/base.py OK")
    print(f"  JID emisor   : {msg.sender}")
    print(f"  JID receptor : {msg.to}")
    print(f"  thread       : {msg.thread}")
    print("  metadatos que viajaran por XMPP:")
    for k, v in sorted(msg._metadata.items()):
        print(f"    {k:20} = {v}")
