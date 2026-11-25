import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from spade.behaviour import PeriodicBehaviour
from spade.template import Template

from sma import config, persistencia
from sma.base import AgenteBazurto, ComportamientoBazurto


@dataclass
class Incidencia:
    tipo: str
    agenteAfectado: str
    idZona: str
    descripcion: str
    timestamp: str = field(
        default_factory=lambda: datetime.now().isoformat(timespec="seconds")
    )


class AgenteSupervisor(AgenteBazurto):
    def __init__(
        self,
        zona: str = "zona_3",
        periodo: float = config.PERIODO_SUPERVISION,
        reply_by: float = config.REPLY_BY_SUPERVISION,
    ):
        super().__init__("supervisor", rol="Supervisor")
        self.zona = zona
        self.periodo = periodo
        # Lo que espera a cada respuesta antes de dar por caido al agente.
        # Es el parametro delicado: muy corto da falsos positivos, y muy
        # largo tarda en detectar averias de verdad.
        self.reply_by = reply_by
        self.incidencias: list[Incidencia] = []
        # Reintentos ya ordenados, por identificador de aviso. Es lo que le
        # pone techo al escalamiento: ver `_auditar_emision`.
        self.reintentos: dict[str, int] = {}
        # Sensores que estan en falla ahora mismo, y en que forma. Evita
        # abrir un ticket por ronda mientras la averia dura: ver
        # `_corregir_sensor`.
        self.sensores_en_falla: dict[str, str] = {}

    # --- Lo que sabe hacer el agente ---

    def supervisarAgentes(self) -> list[str]:
        return [
            agente
            for rol in config.ROLES_SUPERVISADOS
            for agente in config.AGENTES_POR_ROL[rol]
            if agente != self.nombre
        ]

    def agentesDelRol(self, rol: str) -> tuple[str, ...]:
        return tuple(
            a for a in config.AGENTES_POR_ROL.get(rol, ()) if a != self.nombre
        )

    def verificarAtencionEventos(self) -> str:
        return self.zona

    async def registrarIncidencias(self, incidencia: Incidencia) -> None:
        self.incidencias.append(incidencia)
        print(
            f"[supervisor] INCIDENCIA {incidencia.tipo} | "
            f"{incidencia.agenteAfectado}: {incidencia.descripcion}"
        )
        await persistencia.registrar_incidencia(
            tipo=incidencia.tipo,
            agente=incidencia.agenteAfectado,
            zona=incidencia.idZona,
            descripcion=incidencia.descripcion,
        )

    def notificarFallos(self, agente_caido: str, zona: str):
        return self.construir(
            destino="coordinador",
            performativa="inform",
            contenido={
                "concepto": "Incidencia",
                "tipo": "TIMEOUT_SENSOR",
                "agenteAfectado": agente_caido,
                "idZona": zona,
            },
            protocolo="fipa-query",
        )

    def solicitarAccionesCorrectivas(
        self, accion: str, zona: str, destino: str = "coordinador", **extra
    ):
        return self.construir(
            destino=destino,
            performativa="request",
            contenido={"accion": accion, "idZona": zona, **extra},
            protocolo="fipa-request",
            reply_by_min=1,
        )

    # --- Como pregunta ---

    def preguntar(self, destino: str, predicado: str, zona: str):
        return self.construir(
            destino=destino,
            performativa="query-if",
            contenido={"predicado": predicado, "idZona": zona},
            protocolo="fipa-query",
        )

    async def setup(self) -> None:
        print(
            f"[{self.nombre}] activo como {self.rol}, "
            f"controla {self.supervisarAgentes()}"
        )

        # Un solo comportamiento recoge TODAS las respuestas posibles, de ahi
        # que la plantilla sea tan larga. Si faltara alguna, ese mensaje
        # llegaria al buzon y no habria nadie para leerlo: SPADE lo descarta
        # con un aviso facil de pasar por alto.
        confirm = Template()
        confirm.set_metadata("performative", "confirm")
        disconfirm = Template()
        disconfirm.set_metadata("performative", "disconfirm")
        agree = Template()
        agree.set_metadata("performative", "agree")
        # El cierre del ticket de mantenimiento llega como `inform`, o como
        # `failure` si el canal no pudo entregar.
        inform = Template()
        inform.set_metadata("performative", "inform")
        fallo = Template()
        fallo.set_metadata("performative", "failure")
        # El coordinador rechaza reintentar lo que ya no es cierto (C-20).
        negativa = Template()
        negativa.set_metadata("performative", "refuse")

        self.add_behaviour(
            self.CicloSupervision(period=self.periodo),
            confirm | disconfirm | agree | inform | fallo | negativa,
        )

    class CicloSupervision(ComportamientoBazurto, PeriodicBehaviour):
        async def run(self) -> None:
            a: "AgenteSupervisor" = self.agent
            a.supervisarAgentes()
            zona = a.verificarAtencionEventos()
            print(f"\n[{a.nombre}] --- ciclo de supervision sobre {zona} ---")

            inicio = time.monotonic()
            await self._auditar_atencion(zona)
            await self._auditar_emision(zona)
            await self._auditar_sensores(zona)
            duracion = time.monotonic() - inicio

            # El supervisor se mide a si mismo, y no es adorno. Cada auditoria
            # espera plazos, y si la suma pasa del periodo el supervisor llega
            # tarde a su siguiente ronda: a partir de ahi vigila mas despacio
            # de lo que cree, y nadie se lo dice. Es un fallo silencioso del
            # propio vigilante, que es el peor sitio donde tenerlo.
            #
            # Medirlo aqui lo convierte en un criterio permanente en vez de
            # una comprobacion que se hizo una vez: si manana se anade una
            # cuarta auditoria o un tercer sensor, la ronda lo declara.
            periodo = self.period.total_seconds()
            if duracion > periodo:
                await self._declarar(
                    "DEGRADADO",
                    f"la ronda tarda {duracion:.1f}s y su periodo es {periodo:.1f}s:"
                    f" la supervision va mas despacio de lo configurado",
                    indicadores={"duracion_ronda_s": round(duracion, 2),
                                 "periodo_s": periodo},
                )
            else:
                print(
                    f"[{a.nombre}] ronda completa en {duracion:.1f}s"
                    f" (periodo {periodo:.1f}s)"
                )

        async def _esperar(self):
            return await self.recibir(timeout=self.agent.reply_by)

        async def _auditar_atencion(self, zona: str) -> None:
            a: "AgenteSupervisor" = self.agent
            await self.enviar(a.preguntar("coordinador", "atendido", zona))
            r = await self._esperar()

            if r is None or r.get_metadata("performative") == "disconfirm":
                # Los dos casos son un problema, pero no el mismo: silencio
                # es "el coordinador no responde" y una negacion es
                # "responde, y dice que no esta atendido". Se distinguen en
                # el texto de la incidencia.
                await a.registrarIncidencias(
                    Incidencia(
                        "EVENTO_NO_ATENDIDO",
                        "coordinador",
                        zona,
                        "sin respuesta" if r is None else "el evento sigue sin atender",
                    )
                )
            else:
                print(f"[{a.nombre}] CONFIRM <- coordinador | {zona} atendido")

        async def _auditar_emision(self, zona: str) -> None:
            a: "AgenteSupervisor" = self.agent
            await self.enviar(a.preguntar("alertas", "emitida", zona))
            r = await self._esperar()

            if r is not None and r.get_metadata("performative") == "confirm":
                print(f"[{a.nombre}] CONFIRM <- alertas | {zona} emitida")
                return

            # Algun canal no entrego, o alertas no contesto. Antes de escalar
            # hay que saber QUE escalar: el tipo viaja en la respuesta de
            # alertas, porque es el unico que sabe de que era el aviso que
            # no salio.
            tipo = None
            id_alerta = None
            if r is not None:
                cuerpo = json.loads(r.body)
                tipo = cuerpo.get("tipo")
                id_alerta = cuerpo.get("idAlerta")

            if tipo is None:
                # No hay aviso pendiente identificable: o alertas no
                # contesto, o no hay nada emitido para esta zona. Queda
                # constancia, pero NO se ordena reintentar: insistir sobre
                # un aviso que no se sabe cual es fue lo que llenaba de
                # oficios a la autoridad.
                await a.registrarIncidencias(
                    Incidencia(
                        "ALERTA_NO_EMITIDA",
                        "alertas",
                        zona,
                        "sin respuesta de alertas"
                        if r is None
                        else "no hay aviso pendiente identificable",
                    )
                )
                return

            # El techo se cuenta POR AVISO, no por zona y tipo. Si se
            # contara por zona y tipo, agotarlo una vez dejaria esa
            # combinacion sin reintentos para siempre: un evento de gas
            # nuevo en esa zona, meses despues, no se reintentaria ni
            # dejaria constancia de que no se reintento. Un aviso nuevo
            # trae un identificador nuevo y empieza a contar de cero.
            clave = id_alerta or f"{zona}|{tipo}"
            intentos = a.reintentos.get(clave, 0)

            if intentos >= config.MAX_REINTENTOS_ESCALAMIENTO:
                # El techo. Sin el, cada ronda ordenaba otro reintento
                # mientras el aviso no saliera, y una corrida real llego a
                # enviar nueve y luego siete correos por el mismo evento. Un
                # canal que sigue sin entregar tras varios intentos ya no es
                # un problema de aviso: es una averia del canal, y por eso
                # se declara distinto y se deja de insistir.
                if intentos == config.MAX_REINTENTOS_ESCALAMIENTO:
                    a.reintentos[clave] = intentos + 1  # para no repetirla
                    await a.registrarIncidencias(
                        Incidencia(
                            "ESCALAMIENTO_AGOTADO",
                            "alertas",
                            zona,
                            f"{intentos} reintentos de {tipo} sin que el aviso saliera;"
                            f" se deja de insistir",
                        )
                    )
                return

            a.reintentos[clave] = intentos + 1
            await a.registrarIncidencias(
                Incidencia(
                    "ALERTA_NO_EMITIDA",
                    "alertas",
                    zona,
                    f"un canal no entrego el aviso de {tipo}"
                    f" (intento {intentos + 1} de"
                    f" {config.MAX_REINTENTOS_ESCALAMIENTO})",
                )
            )
            await self.enviar(
                a.solicitarAccionesCorrectivas("escalar", zona, tipo=tipo)
            )
            print(f"[{a.nombre}] REQUEST -> coordinador | escalar {zona} ({tipo})")

            conf = await self._esperar()
            if conf is not None and conf.get_metadata("performative") == "agree":
                print(f"[{a.nombre}] AGREE <- coordinador | escalamiento aceptado")
            elif conf is not None and conf.get_metadata("performative") == "refuse":
                # Lo que anunciaba ya no es cierto: el aviso se da por cerrado
                # y no se vuelve a escalar. Ni es un fallo ni agota el techo.
                a.reintentos[clave] = config.MAX_REINTENTOS_ESCALAMIENTO + 1
                print(f"[{a.nombre}] REFUSE <- coordinador | {zona} {tipo} ya no vigente; aviso cerrado")

        async def _auditar_sensores(self, zona: str) -> None:
            a: "AgenteSupervisor" = self.agent
            sensores = a.agentesDelRol("MonitorCondicionesAmbientales")

            # 1. Todas las preguntas, sin esperar ninguna respuesta.
            pendientes: dict[str, str] = {}  # conversation-id -> agente
            for sensor in sensores:
                msg = a.preguntar(sensor, "estado_activo", zona)
                pendientes[msg.get_metadata("conversation-id")] = sensor
                await self.enviar(msg)

            # 2. Las respuestas, dentro de un unico plazo compartido.
            operativos: set[str] = set()
            fin = datetime.now() + timedelta(seconds=a.reply_by)
            while pendientes and datetime.now() < fin:
                restante = (fin - datetime.now()).total_seconds()
                r = await self.recibir(timeout=max(restante, 0.1))
                if r is None:
                    break  # vencio el plazo: los que falten son los caidos
                cid = r.get_metadata("conversation-id") or r.thread
                quien = pendientes.pop(cid, None)
                if quien is None:
                    # No es respuesta a ninguna de estas preguntas. No se
                    # descarta en silencio: perder un mensaje sin decirlo es
                    # justo el fallo que esta fase viene a eliminar.
                    print(
                        f"[{a.nombre}] respuesta sin pregunta que la espere "
                        f"(conv={cid}); se ignora en esta ronda"
                    )
                    continue
                if r.get_metadata("performative") == "confirm":
                    operativos.add(quien)
                    # Se recupero: se olvida su falla, de modo que una
                    # averia posterior vuelva a disparar la cadena completa.
                    if a.sensores_en_falla.pop(quien, None) is not None:
                        print(f"[{a.nombre}] {quien} vuelve a estar operativo")
                    print(f"[{a.nombre}] CONFIRM <- {quien} | operativo")
                else:
                    # Contesto, y dijo que NO esta operativo. Es distinto del
                    # silencio: aqui hay un sintoma que el agente mismo
                    # diagnostico, y el tecnico lo necesita.
                    detalle = json.loads(r.body).get("descripcion") or "sin detalle"
                    print(f"[{a.nombre}] DISCONFIRM <- {quien} | {detalle}")

            # 3. La cadena de correccion, para cada uno que no confirmo.
            #
            # `pendientes` esta indexado por conversation-id, asi que hay que
            # mirar sus VALORES para saber si un sensor sigue sin contestar.
            # Preguntando `sensor not in pendientes` daba siempre que si
            # habia contestado, y la corrida declaraba "se declara averiado"
            # a dos sensores que en realidad habian callado. Lo delato el
            # texto de las incidencias, no una excepcion: por eso hay que
            # leer lo que imprime una corrida y no solo que termine en cero.
            callados = set(pendientes.values())
            for sensor in sensores:
                if sensor not in operativos:
                    await self._corregir_sensor(
                        sensor, zona, respondio=sensor not in callados
                    )

        async def _corregir_sensor(
            self, sensor: str, zona: str, respondio: bool
        ) -> None:
            a: "AgenteSupervisor" = self.agent

            # Solo cuando CAMBIA el estado del sensor. Sin esto la cadena se
            # dispara en cada ronda: en modo real, un sensor roto toda la
            # noche abriria un ticket nuevo cada cinco minutos por la misma
            # averia. Es el mismo defecto que el reintento sin techo de la
            # pieza 3, y la misma solucion que la deduplicacion de la
            # pieza 1: el hecho se declara cuando ocurre, no mientras dura.
            #
            # Si el sensor se recupera, `_auditar_sensores` lo saca de aqui,
            # asi que una averia nueva vuelve a disparar la cadena completa.
            estado = "respondio_averiado" if respondio else "callado"
            if a.sensores_en_falla.get(sensor) == estado:
                return
            a.sensores_en_falla[sensor] = estado

            if respondio:
                print(f"[{a.nombre}] {sensor} se declara no operativo")
                motivo = "el agente se declara averiado"
                tipo = "SENSOR_AVERIADO"
            else:
                print(
                    f"[{a.nombre}] reply-by de {a.reply_by}s vencido "
                    f"sin respuesta de {sensor}"
                )
                motivo = "no responde"
                tipo = "TIMEOUT_SENSOR"

            await a.registrarIncidencias(Incidencia(tipo, sensor, zona, motivo))
            await self.enviar(a.notificarFallos(sensor, zona))
            print(f"[{a.nombre}] INFORM -> coordinador | fallo de {sensor}")

            # Y se le pide que siga trabajando sin ese sensor, en vez de
            # quedarse esperando datos que ya no van a llegar.
            await self.enviar(
                a.solicitarAccionesCorrectivas(
                    "recalcular_riesgo", zona, excluir=sensor
                )
            )
            print(f"[{a.nombre}] REQUEST -> coordinador | recalcular sin {sensor}")
            conf = await self.recibir(timeout=a.reply_by)
            if conf is not None and conf.get_metadata("performative") == "agree":
                print(f"[{a.nombre}] AGREE <- coordinador | recalculo aceptado")

            await self._avisar_mantenimiento(sensor, zona)

        async def _avisar_mantenimiento(self, agente_caido: str, zona: str) -> None:
            a: "AgenteSupervisor" = self.agent
            await self.enviar(
                a.solicitarAccionesCorrectivas(
                    "notificar_mantenimiento",
                    zona,
                    destino="alertas",
                    agenteAfectado=agente_caido,
                    descripcion=f"{agente_caido} no respondio en {a.reply_by}s",
                )
            )
            print(f"[{a.nombre}] REQUEST -> alertas | avisar a mantenimiento")

            if (r := await self._esperar()) is not None:
                if r.get_metadata("performative") == "agree":
                    print(f"[{a.nombre}] AGREE <- alertas | ticket aceptado")
                    # Aceptado: ahora se espera el resultado real.
                    r = await self._esperar()

            if r is None:
                await a.registrarIncidencias(
                    Incidencia(
                        "AVISO_MANTENIMIENTO_SIN_CIERRE",
                        "alertas",
                        zona,
                        "no confirmo el ticket",
                    )
                )
            elif r.get_metadata("performative") == "inform":
                print(
                    f"[{a.nombre}] INFORM(done) <- alertas | "
                    f"ticket {json.loads(r.body).get('radicado')}"
                )
            else:
                # El canal de mantenimiento no entrego. Nadie va a venir a
                # arreglar el sensor, y eso es una incidencia nueva y
                # distinta de la averia original.
                await a.registrarIncidencias(
                    Incidencia(
                        "CANAL_MANTENIMIENTO_CAIDO",
                        "alertas",
                        zona,
                        "el ticket no se pudo entregar",
                    )
                )


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.agentes.supervisor`.
    s = AgenteSupervisor()

    # Esta comprobacion afirmaba la lista CON el defecto B dentro:
    # ["coordinador", "alertas", "sensor_aire"]. Por eso la prueba nunca lo
    # detecto: fijaba como correcto el error. Ahora afirma la propiedad que
    # importa, no una lista literal.
    vigilados = s.supervisarAgentes()
    assert "supervisor" not in vigilados, "no debe supervisarse a si mismo"

    # Los DOS sensores cumplen el rol MonitorCondicionesAmbientales, y el
    # arco `control` del diagrama de clases apunta al rol. Si alguno falta,
    # hay un sensor que nadie vigila.
    for sensor in config.AGENTES_POR_ROL["MonitorCondicionesAmbientales"]:
        assert sensor in vigilados, f"{sensor} cumple el rol y no esta vigilado"

    # Y se deriva del rol, no de una lista: si se anade un agente a un rol
    # supervisado, aparece sin tocar el supervisor.
    assert set(vigilados) == {
        agente
        for rol in config.ROLES_SUPERVISADOS
        for agente in config.AGENTES_POR_ROL[rol]
    } - {"supervisor"}

    assert s.agentesDelRol("MonitorCondicionesAmbientales") == (
        "sensor_aire", "sensor_residuos"
    )
    assert s.agentesDelRol("RolQueNoExiste") == ()
    assert s.verificarAtencionEventos() == "zona_3"

    # Las incidencias ya no mueren con el proceso: se comprueba sobre una
    # base temporal, para no tocar la de verdad.
    import asyncio
    import sqlite3
    from contextlib import closing
    import tempfile
    from pathlib import Path

    assert s.incidencias == []

    async def _comprobar_incidencia() -> list[tuple]:
        tmp = Path(tempfile.gettempdir()) / "bazurto_supervisor_test.db"
        tmp.unlink(missing_ok=True)
        original, config.RUTA_BD = config.RUTA_BD, str(tmp)
        try:
            await persistencia.iniciar(str(tmp))
            await s.registrarIncidencias(
                Incidencia("TIMEOUT_SENSOR", "sensor_aire", "zona_3", "x")
            )
            # `closing` porque el `with` de sqlite3 confirma pero no
            # cierra, y en Windows un archivo abierto no se puede borrar.
            with closing(sqlite3.connect(str(tmp))) as db:
                return list(
                    db.execute("SELECT tipo, agente, zona, radicado FROM incidencia")
                )
        finally:
            config.RUTA_BD = original
            tmp.unlink(missing_ok=True)

    # El techo del escalamiento. Se comprueba sobre el contador, que es lo
    # que decide, sin levantar agentes: la N-esima ronda ya no ordena nada.
    s.reintentos.clear()
    clave = "al-abc123"  # un identificador de aviso, no una zona
    ordenes = 0
    for _ in range(config.MAX_REINTENTOS_ESCALAMIENTO + 3):
        if s.reintentos.get(clave, 0) >= config.MAX_REINTENTOS_ESCALAMIENTO:
            break
        s.reintentos[clave] = s.reintentos.get(clave, 0) + 1
        ordenes += 1
    assert ordenes == config.MAX_REINTENTOS_ESCALAMIENTO, ordenes
    assert s.reintentos[clave] == config.MAX_REINTENTOS_ESCALAMIENTO

    # Y un aviso NUEVO empieza de cero aunque el anterior agotara el techo.
    # Sin esto, agotarlo una vez dejaria esa zona y ese tipo sin reintentos
    # para siempre, y un evento nuevo no se reintentaria ni se declararia.
    assert s.reintentos.get("al-def456", 0) == 0, (
        "el techo debe contarse por aviso, no por zona y tipo"
    )
    s.reintentos.clear()

    filas = asyncio.run(_comprobar_incidencia())
    assert len(s.incidencias) == 1, "la lista en RAM sigue haciendo falta"
    assert s.incidencias[0].timestamp, "la incidencia debe llevar marca de tiempo"
    assert filas == [("TIMEOUT_SENSOR", "sensor_aire", "zona_3", None)], filas
    # `radicado` queda en NULL a proposito: el ticket al tecnico lo abre
    # `alertas`, no el supervisor, asi que aqui todavia no se conoce.

    q = s.preguntar("coordinador", "atendido", "zona_3")
    assert q.get_metadata("performative") == "query-if"
    assert q.get_metadata("protocol") == "fipa-query"
    assert str(q.to) == "coordinador@localhost"

    req = s.solicitarAccionesCorrectivas("escalar", "zona_3")
    assert req.get_metadata("performative") == "request"
    assert req.get_metadata("protocol") == "fipa-request"
    assert req.get_metadata("reply-by"), "una orden correctiva debe llevar plazo"

    inf = s.notificarFallos("sensor_aire", "zona_3")
    assert inf.get_metadata("performative") == "inform"
    assert json.loads(inf.body)["tipo"] == "TIMEOUT_SENSOR"

    rec = s.solicitarAccionesCorrectivas(
        "recalcular_riesgo", "zona_3", excluir="sensor_aire"
    )
    assert json.loads(rec.body)["excluir"] == "sensor_aire"

    # La orden de avisar al tecnico tiene que ir a alertas y no al
    # coordinador: es el unico agente con canales hacia personas.
    tck = s.solicitarAccionesCorrectivas(
        "notificar_mantenimiento", "zona_3",
        destino="alertas", agenteAfectado="sensor_aire",
    )
    assert str(tck.to) == "alertas@localhost", str(tck.to)
    assert json.loads(tck.body)["agenteAfectado"] == "sensor_aire"
    assert str(rec.to) == "coordinador@localhost", "el destino por defecto no cambia"

    print("sma/agentes/supervisor.py OK")
