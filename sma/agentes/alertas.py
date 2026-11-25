import asyncio
import json
import uuid
from datetime import datetime, timedelta

from spade.behaviour import CyclicBehaviour
from spade.message import Message
from spade.template import Template

from sma import config
from sma.base import AgenteBazurto, ComportamientoBazurto
from sma.canales import Canal, canales_por_defecto
from sma.entorno import MercadoBazurto


class AgenteAlertas(AgenteBazurto):
    def __init__(self, mercado: MercadoBazurto, canales: dict[str, Canal] | None = None):
        super().__init__("alertas", rol="EmisorAlertas")
        self.mercado = mercado
        # Los canales se reciben de fuera para poder sustituir uno por un
        # canal caido en las pruebas sin tocar al agente.
        self.canales = canales if canales is not None else canales_por_defecto(mercado)
        # Avisos vigentes, para detectar repeticiones.
        self.alertas_activas: dict[str, datetime] = {}
        # Resultado del ultimo aviso, indexado por "zona|tipo". Lo consulta
        # el supervisor. La clave lleva el tipo porque sin el no se sabe QUE
        # reintentar: era el defecto A.
        self.confirmadas: dict[str, bool] = {}
        # Identificador del ultimo aviso de cada "zona|tipo". Viaja al
        # supervisor para que pueda contar los reintentos POR AVISO: si
        # contara por zona y tipo, agotar el techo una vez dejaria esa
        # combinacion sin reintentos para siempre, y un evento nuevo meses
        # despues no se reintentaria ni dejaria constancia.
        self.ultima_alerta: dict[str, str] = {}
        # Radicados por aviso y destinatario:
        #   {idAlerta: {"autoridad": "OF-0001"}}
        # Es la prueba de a quien se aviso. Un None ahi significa que el
        # canal no pudo entregar.
        self.radicados: dict[str, dict[str, str | None]] = {}

    # --- Lo que sabe hacer el agente ---

    def recibirSolicitudAlerta(
        self, idZona: str, reintento: bool = False, tipo: str = "residuos"
    ) -> bool:
        if reintento:
            return True
        emitida = self.alertas_activas.get(f"{idZona}|{tipo}")
        if emitida is None:
            return True
        vigente = datetime.now() - emitida < timedelta(
            minutes=config.VENTANA_ALERTA_DUPLICADA
        )
        return not vigente

    def _redactar(
        self,
        idZona: str,
        nivel: str,
        datos: dict,
        destinatario: str,
        tipo: str = "residuos",
    ) -> str:
        if destinatario == "mantenimiento":
            return self._texto_mantenimiento(idZona, nivel, datos)
        if destinatario == "comunidad":
            if tipo == "gas":
                return self._texto_comunidad_gas(idZona, nivel, datos)
            return self._texto_comunidad_limpieza(idZona, nivel, datos)
        if destinatario == "autoridad":
            if tipo == "gas":
                return self._texto_autoridad_gas(idZona, nivel, datos)
            return self._texto_autoridad(idZona, nivel, datos)
        raise KeyError(
            f"Sin plantilla para {destinatario!r} / {tipo!r}. "
            "Destinatarios conocidos: autoridad, comunidad, mantenimiento."
        )

    def _texto_comunidad_limpieza(self, idZona: str, nivel: str, datos: dict) -> str:
        nombre = self.mercado.obtenerZona(idZona).nombre
        return (
            "Atencion, usuarios del mercado.\n"
            f"El contenedor de la zona {nombre} ya fue recogido y esta "
            "disponible de nuevo.\n"
            "Por favor, use correctamente los contenedores de basura y no "
            "deje residuos en el piso ni a su alrededor.\n"
            "Mantener limpio el mercado protege su salud y la de sus "
            "clientes. Cuidar nuestra ciudad es tarea de todos.\n"
            "Gracias por su colaboracion."
        )

    def _texto_comunidad_gas(self, idZona: str, nivel: str, datos: dict) -> str:
        nombre = self.mercado.obtenerZona(idZona).nombre
        return (
            "ATENCION. ALERTA SANITARIA.\n"
            f"Se ha detectado una concentracion peligrosa de gases en "
            f"{nombre}.\n"
            "Por favor, use tapabocas y evite permanecer en la zona.\n"
            "Si siente mareo, dolor de cabeza o dificultad para respirar, "
            "salga del area y busque ayuda.\n"
            "Las autoridades ambientales ya han sido notificadas."
        )

    def _texto_autoridad_gas(self, idZona: str, nivel: str, datos: dict) -> str:
        nombre = self.mercado.obtenerZona(idZona).nombre
        lineas = [
            "NOTIFICACION DE RIESGO AMBIENTAL - CALIDAD DEL AIRE",
            "Origen: Sistema Multiagente de Monitoreo Ambiental - Mercado de Bazurto",
            f"Zona: {nombre} ({idZona})",
        ]
        if "concentracionGases" in datos:
            lineas.append(
                f"Concentracion detectada: {datos['concentracionGases']:.0f} ppm "
                f"(umbral peligroso {config.UMBRAL_GAS_PELIGROSO:.0f} ppm)"
            )
        # Se dice expresamente que la condicion se mantuvo: es la diferencia
        # entre una fuga y un portazo, y quien reciba el oficio tiene que
        # poder distinguirlas.
        lineas.append(
            f"Condicion: sostenida al menos {config.SEGUNDOS_GAS_SOSTENIDO:.0f} "
            "segundos. No es una lectura puntual."
        )
        if datos.get("aumentoProgresivo"):
            lineas.append("Tendencia: la concentracion sigue aumentando.")
        lineas += [
            "SOLICITUD: verificacion de la fuente y atencion sanitaria preventiva.",
            "Se ha emitido simultaneamente aviso a la comunidad por megafonia.",
        ]
        return "\n".join(lineas)

    def _texto_autoridad(self, idZona: str, nivel: str, datos: dict) -> str:
        nombre = self.mercado.obtenerZona(idZona).nombre
        lineas = [
            "NOTIFICACION DE RIESGO AMBIENTAL - RESIDUOS SOLIDOS",
            "Origen: Sistema Multiagente de Monitoreo Ambiental - Mercado de Bazurto",
            f"Zona: {nombre} ({idZona})",
            f"Nivel de riesgo: {nivel}",
        ]
        if datos.get("claseContenedor"):
            # Se declara que la clase la decidio un modelo entrenado y no
            # una persona mirando. Quien reciba el oficio tiene derecho a
            # saber de donde sale el dato.
            lineas.append(
                f"Estado del contenedor: {datos['claseContenedor'].upper()} "
                "(clasificacion automatica por vision)"
            )
        if "riesgo" in datos:
            lineas.append(f"Indice de riesgo: {datos['riesgo']}")

        # Cada medicion se incluye solo si existe. Asi el oficio no sale con
        # huecos ni con ceros que parecerian lecturas de verdad.
        lineas.append("Mediciones:")
        if "nivel" in datos:
            lineas.append(
                f"  - Llenado de contenedores: {datos['nivel']:.0f}% "
                f"(umbral {config.UMBRAL_LLENADO:.0f}%)"
            )
        if "concentracionGases" in datos:
            lineas.append(
                f"  - Concentracion de gases: {datos['concentracionGases']:.0f} ppm "
                f"(umbral {config.UMBRAL_GASES:.0f} ppm)"
            )
        if datos.get("tiempoSobreLimite"):
            lineas.append(
                f"  - Tiempo sobre el limite: {datos['tiempoSobreLimite']} minutos"
            )
        if datos.get("residuosFueraContenedor"):
            lineas.append("  - Residuos fuera del contenedor: SI")

        lineas.append(
            "SOLICITUD: recoleccion extraordinaria de residuos en la zona indicada."
        )
        return "\n".join(lineas)

    def _texto_mantenimiento(self, idZona: str, nivel: str, datos: dict) -> str:
        afectado = datos.get("agenteAfectado", "desconocido")
        return (
            "FALLO DE COMPONENTE DEL SISTEMA\n"
            f"Componente: {afectado}\n"
            f"Zona afectada: {idZona}\n"
            f"Sintoma: {datos.get('descripcion', 'no responde a las consultas')}.\n"
            f"Detectado por: AgenteSupervisor, al vencer el plazo de respuesta.\n"
            "ACCION REQUERIDA: revisar alimentacion y conectividad del sensor.\n"
            "Mientras tanto el riesgo de la zona se calcula sin sus datos, "
            "por lo que queda subestimado."
        )

    def _audiencia(self, tipo: str) -> tuple[str, ...]:
        publicos = {
            "residuos": ("autoridad",),
            "limpieza": ("comunidad",),
            "gas": ("comunidad", "autoridad"),
            "mantenimiento": ("mantenimiento",),
        }
        if tipo not in publicos:
            # Antes caia a ("autoridad",) en silencio, y eso es grave: un
            # tipo mal escrito -"gases" por "gas"- habria mandado la alerta
            # solo a la autoridad, y la gente que respiraba el gas no se
            # habria enterado. Nadie se enteraria del error tampoco.
            #
            # Fallar es mejor que acertar a medias: la red de seguridad de
            # la pieza 1 declara la averia y el supervisor la recoge en su
            # ronda, mientras que un aviso al publico equivocado no deja
            # ninguna senal.
            raise ValueError(
                f"tipo de aviso desconocido: {tipo!r}; validos: {sorted(publicos)}"
            )
        return publicos[tipo]

    def _destino(self, destinatario: str, idZona: str) -> str:
        if destinatario == "comunidad":
            return idZona  # hay un megafono por zona
        if destinatario == "autoridad":
            return config.DESTINO_AUTORIDAD
        return config.DESTINO_MANTENIMIENTO

    def emitirAviso(
        self,
        idZona: str,
        nivel: str = "ALTO",
        datos: dict | None = None,
        destinatarios: tuple[str, ...] | None = None,
        *,
        tipo: str,
        reintento: bool = False,
    ) -> str:
        datos = datos or {}
        publicos = destinatarios if destinatarios is not None else self._audiencia(tipo)

        # Un reintento es EL MISMO aviso intentado otra vez, no un aviso
        # nuevo, asi que conserva su identificador. De eso depende que el
        # techo de reintentos del supervisor funcione: si cada intento
        # estrenara identificador, el contador veria siempre un aviso nuevo
        # y no llegaria nunca al techo. Comprobado al ejecutar: salieron
        # cinco "intento 1 de 3" seguidos.
        #
        # Y al contrario, un evento NUEVO si estrena identificador, que es
        # lo que permite volver a reintentar despues de haber agotado el
        # techo con el evento anterior.
        clave = f"{idZona}|{tipo}"
        if reintento and clave in self.ultima_alerta:
            id_alerta = self.ultima_alerta[clave]
        else:
            id_alerta = f"al-{uuid.uuid4().hex[:6]}"
        self.ultima_alerta[clave] = id_alerta

        # Los radicados del intento anterior se reemplazan: lo que importa
        # aqui es si ESTE intento entrego. El historial completo de los dos
        # intentos esta en la tabla `emision`.
        self.radicados[id_alerta] = {}

        for destinatario in publicos:
            canal = self.canales[destinatario]
            texto = self._redactar(idZona, nivel, datos, destinatario, tipo)
            radicado = canal.emitir(self._destino(destinatario, idZona), texto, tipo)
            self.radicados[id_alerta][destinatario] = radicado
            if radicado is None:
                print(
                    f"[{self.nombre}] canal {destinatario} NO entrego el aviso de {idZona}"
                )

        # La ventana de repeticion se lleva por ZONA Y TIPO. Un ticket de
        # mantenimiento no debe bloquear una alerta de residuos, ni una de
        # residuos una de gas: son avisos distintos para publicos distintos.
        self.alertas_activas[f"{idZona}|{tipo}"] = datetime.now()
        return id_alerta

    def gestionarConfirmacion(self, idAlerta: str) -> bool:
        radicados = self.radicados.get(idAlerta, {})
        return bool(radicados) and all(r is not None for r in radicados.values())

    def generarReporteConfirmacion(self, idAlerta: str, idZona: str) -> dict:
        return {
            "concepto": "done",
            "accion": "emitir_alerta",
            "idAlerta": idAlerta,
            "idZona": idZona,
            "confirmada": True,
            "radicados": self.radicados.get(idAlerta, {}),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }

    def generarReporteSinConfirmacion(self, idAlerta: str, idZona: str) -> dict:
        radicados = self.radicados.get(idAlerta, {})
        return {
            "concepto": "fallo",
            "accion": "emitir_alerta",
            "idAlerta": idAlerta,
            "idZona": idZona,
            "confirmada": False,
            "motivo": "canal_no_entrego",
            "canalesFallidos": sorted(d for d, r in radicados.items() if r is None),
        }

    async def setup(self) -> None:
        print(f"[{self.nombre}] activo como {self.rol}, esperando REQUEST")
        plantilla = Template()
        plantilla.set_metadata("performative", "request")
        plantilla.set_metadata("protocol", "fipa-request")
        self.add_behaviour(self.AtenderSolicitudes(), plantilla)

        consulta = Template()
        consulta.set_metadata("performative", "query-if")
        self.add_behaviour(self.ResponderSupervision(), consulta)

    class ResponderSupervision(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteAlertas" = self.agent
            zona = json.loads(msg.body).get("idZona", "?")

            # `confirmadas` se lleva por zona Y TIPO, y el supervisor
            # pregunta solo por zona. Asi que aqui se busca si queda algun
            # aviso de esa zona sin confirmar, y se le dice DE QUE TIPO era.
            #
            # Sin ese dato el reintento no sabe que volver a emitir, y eso
            # era el defecto A: un gas no confirmado se reintentaba como
            # residuos, asi que la gente que lo respiraba no recibia el
            # segundo aviso y la autoridad recibia un oficio de basuras que
            # nadie habia pedido.
            registros = {
                c: ok for c, ok in a.confirmadas.items() if c.startswith(f"{zona}|")
            }
            pendientes = [c for c, ok in registros.items() if not ok]
            # Sin ningun registro se mantiene el criterio de antes: no
            # confirmada. Es lo prudente; lo contrario daria por buena una
            # alerta de la que no se sabe nada.
            confirmada = bool(registros) and not pendientes
            clave_pendiente = pendientes[0] if pendientes else None
            tipo_pendiente = (
                clave_pendiente.split("|", 1)[1] if clave_pendiente else None
            )
            id_pendiente = (
                a.ultima_alerta.get(clave_pendiente) if clave_pendiente else None
            )

            await self.enviar(
                a.construir(
                    destino=msg.sender.user,
                    performativa="confirm" if confirmada else "disconfirm",
                    contenido={
                        "predicado": "emitida",
                        "idZona": zona,
                        "valor": confirmada,
                        # Lo que faltaba para que el reintento no se
                        # equivoque de publico.
                        "tipo": tipo_pendiente,
                        # Y la identidad del aviso, para que el techo de
                        # reintentos se cuente por aviso y no por zona.
                        "idAlerta": id_pendiente,
                    },
                    protocolo="fipa-query",
                    conversation_id=msg.get_metadata("conversation-id") or msg.thread,
                    in_reply_to=msg.get_metadata("reply-with"),
                )
            )
            etiqueta = "CONFIRM" if confirmada else "DISCONFIRM"
            print(f"[{a.nombre}] {etiqueta} -> supervisor | {zona} emitida={confirmada}")

    class AtenderSolicitudes(ComportamientoBazurto, CyclicBehaviour):
        async def run(self) -> None:
            msg = await self.recibir(timeout=5)
            if msg is None:
                return

            a: "AgenteAlertas" = self.agent
            datos = json.loads(msg.body)
            zona = datos["idZona"]
            cid = msg.get_metadata("conversation-id") or msg.thread
            responder_a = msg.get_metadata("reply-with")

            # El tipo decide la audiencia. Viene del coordinador y vuelve en
            # cada respuesta: sin el, el coordinador no sabria cual de sus
            # coberturas cerrar.
            tipo = datos.get("tipo", "residuos")

            def respuesta(performativa: str, contenido) -> Message:
                return a.construir(
                    destino=msg.sender.user,
                    performativa=performativa,
                    contenido={**contenido, "tipo": tipo},
                    protocolo="fipa-request",
                    conversation_id=cid,
                    in_reply_to=responder_a,
                )

            # --- Caso aparte: orden del supervisor de avisar al tecnico ---
            # Va por su propio camino porque no comparte nada con el flujo
            # normal: ni filtro de repeticiones -un fallo tecnico no es una
            # alerta ambiental repetida- ni registro en `confirmadas` -no es
            # un aviso que el supervisor tenga que auditar-. Lo unico que
            # reutiliza es el canal de salida.
            if datos.get("accion") == "notificar_mantenimiento":
                await self.enviar(
                    respuesta("agree", {"accion": "notificar_mantenimiento", "idZona": zona})
                )
                id_ticket = await asyncio.to_thread(
                    a.emitirAviso, zona, "TECNICO", datos, ("mantenimiento",),
                    tipo="mantenimiento",
                )
                radicado = a.radicados[id_ticket]["mantenimiento"]
                if radicado is None:
                    await self.enviar(
                        respuesta(
                            "failure",
                            {
                                "concepto": "fallo",
                                "accion": "notificar_mantenimiento",
                                "idZona": zona,
                                "motivo": "canal_mantenimiento_no_entrego",
                            },
                        )
                    )
                    print(f"[{a.nombre}] FAILURE -> supervisor | ticket no entregado")
                    return
                await self.enviar(
                    respuesta(
                        "inform",
                        {
                            "concepto": "done",
                            "accion": "notificar_mantenimiento",
                            "idZona": zona,
                            "radicado": radicado,
                        },
                    )
                )
                print(
                    f"[{a.nombre}] INFORM(done) -> supervisor | "
                    f"ticket {radicado} para {datos.get('agenteAfectado', '?')}"
                )
                return

            # --- Esta repetida: se niega sin intentar nada ---
            if not a.recibirSolicitudAlerta(
                zona, datos.get("reintento", False), tipo
            ):
                await self.enviar(
                    respuesta("refuse", {"motivo": "alerta_ya_emitida", "idZona": zona})
                )
                print(f"[{a.nombre}] REFUSE -> coordinador | {zona} ya tiene alerta viva")
                return

            # --- Acepta el encargo ---
            # Se responde ANTES de emitir: emitir tarda, y el coordinador
            # tiene que saber ya que su peticion fue aceptada.
            await self.enviar(respuesta("agree", {"accion": "emitir_alerta", "idZona": zona}))
            print(f"[{a.nombre}] AGREE -> coordinador | {zona}")

            # Emitir va A UN HILO, no en linea. Con canales reales LOCUTA por
            # los altavoces y envia el correo, y eso tarda segundos. En
            # linea bloquearia el bucle de
            # asyncio, y eso tuvo dos consecuencias medidas: los demas
            # agentes no conseguian escribir en la base dentro de su plazo
            # de espera ("database is locked") y los plazos del supervisor
            # se volvian mentira. En modo simulado son instantaneas y el
            # hilo no cuesta nada.
            #
            # CUIDADO con la linea de abajo: no se puede volcar `datos`
            # entero sobre la evidencia. La clave `nivel` significa dos
            # cosas distintas -porcentaje de llenado (un numero) en la
            # evidencia, y nivel de riesgo ("ALTO", texto) en la peticion- y
            # pisar una con otra revienta al formatear el oficio. Solo se
            # trae `riesgo`, que no esta en la evidencia.
            evidencia = {**datos.get("evidencia", {}), "riesgo": datos.get("riesgo")}
            id_alerta = await asyncio.to_thread(
                a.emitirAviso, zona, datos.get("nivel", "ALTO"), evidencia, None,
                tipo=tipo, reintento=datos.get("reintento", False),
            )
            publicos = a._audiencia(tipo)
            print(f"[{a.nombre}] aviso {tipo} en {zona} -> {publicos} ({id_alerta})")

            # Se confirma la EMISION: que cada canal acepto el aviso. No se
            # espera ningun acuse de las personas (correccion C-19), asi que
            # esto vale igual para la comunidad que para la autoridad.
            confirmada = a.gestionarConfirmacion(id_alerta)
            # Por zona Y tipo: si se indexara solo por zona, una alerta de
            # gas emitida borraria el rastro de una de residuos que no salio
            # en la misma zona, y el supervisor nunca sabria que quedaba algo
            # pendiente.
            a.confirmadas[f"{zona}|{tipo}"] = confirmada
            a.ultima_alerta[f"{zona}|{tipo}"] = id_alerta
            if confirmada:
                # Todo salio. El cierre es un `inform` cuyo contenido dice
                # "hecho"; no existe ninguna performativa llamada
                # "inform-done", aunque el nombre circule.
                await self.enviar(
                    respuesta("inform", a.generarReporteConfirmacion(id_alerta, zona))
                )
                print(f"[{a.nombre}] INFORM(done) -> coordinador | {zona} {tipo} emitida")
            else:
                # Acepto, lo intento, y al menos un canal no entrego. Es un
                # fallo de la ejecucion, no una negativa, y el supervisor es
                # quien decide si se reintenta.
                reporte = a.generarReporteSinConfirmacion(id_alerta, zona)
                await self.enviar(respuesta("failure", reporte))
                print(
                    f"[{a.nombre}] FAILURE -> coordinador | {zona} no entregado por"
                    f" {reporte['canalesFallidos']}"
                )


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.agentes.alertas`.
    # Buena parte de estas comprobaciones son sobre el TEXTO de los avisos,
    # porque el texto es el producto final del sistema: si dice algo
    # inadecuado, da igual que los protocolos sean correctos.
    from sma.canales import CanalCaido

    # Emitir escribe en `emision`, asi que la comprobacion monta una base
    # temporal. Sin esto pasaria igual -el fallo de registro no sube- pero
    # avisando de que no registro, y entonces no estaria probando el camino
    # de verdad.
    import asyncio as _asyncio
    import tempfile as _tempfile
    from pathlib import Path as _Path

    from sma import config as _config, persistencia as _persistencia

    _tmp = _Path(_tempfile.gettempdir()) / "bazurto_alertas_test.db"
    _tmp.unlink(missing_ok=True)
    _config.RUTA_BD = str(_tmp)
    _asyncio.run(_persistencia.iniciar(str(_tmp)))


    mercado = MercadoBazurto(semilla=5)
    a = AgenteAlertas(mercado)

    assert a.recibirSolicitudAlerta("zona_3") is True

    evidencia = {
        "nivel": 92.0, "tiempoSobreLimite": 45, "concentracionGases": 850.0,
        "residuosFueraContenedor": True, "aumentoProgresivo": True, "riesgo": 0.90,
    }

    # --- La audiencia sale del TIPO, no del nivel de riesgo ---
    assert a._audiencia("residuos") == ("autoridad",), (
        "un contenedor lleno NO se anuncia por megafono: la gente no puede "
        "hacer nada con esa informacion"
    )
    assert a._audiencia("limpieza") == ("comunidad",), (
        "la concientizacion es solo para la comunidad"
    )
    assert a._audiencia("gas") == ("comunidad", "autoridad"), (
        "el gas es el unico caso en que ambos publicos pueden actuar"
    )

    # --- Megafono tras limpiar: pide conducta, no informa de basura ---
    limpieza = a._redactar("zona_3", "BAJO", evidencia, "comunidad", "limpieza")
    assert "Pescaderia" in limpieza, "debe nombrar la zona en lenguaje humano"
    assert "use correctamente los contenedores" in limpieza, "debe pedir conducta"
    assert "disponible" in limpieza, "debe decir que ya se recogio"
    assert "ppm" not in limpieza and "%" not in limpieza, (
        "por megafono no se dicen cifras tecnicas: nadie actua al oir 850 ppm"
    )
    assert "{" not in limpieza and "idZona" not in limpieza, "no filtra JSON ni claves"

    # --- Megafono por gas: aqui si hay urgencia ---
    gas = a._redactar("zona_3", "ALTO", evidencia, "comunidad", "gas")
    assert "tapabocas" in gas, "debe decir que hacer AHORA"
    assert "ALERTA SANITARIA" in gas
    assert "contenedor" not in gas.lower(), "el aviso de gas no habla de basura"

    oficio_gas = a._redactar("zona_3", "ALTO", evidencia, "autoridad", "gas")
    assert "CALIDAD DEL AIRE" in oficio_gas
    assert "sostenida" in oficio_gas, "debe dejar claro que no es un pico suelto"

    # --- El oficio a la autoridad si lleva cifras y pide una accion ---
    oficio = a._redactar("zona_3", "ALTO", evidencia, "autoridad")
    assert "92%" in oficio and "850 ppm" in oficio, "debe sustentar con mediciones"
    assert "umbral" in oficio, "la medicion sin su umbral no dice nada"
    assert "recoleccion extraordinaria" in oficio, "debe pedir algo concreto"

    # --- El ticket nombra el componente, no el riesgo ambiental ---
    ticket = a._redactar(
        "zona_3", "TECNICO", {"agenteAfectado": "sensor_aire"}, "mantenimiento"
    )
    assert "sensor_aire" in ticket and "ACCION REQUERIDA" in ticket
    assert "subestimado" in ticket, "debe advertir que el riesgo queda incompleto"

    # Un destinatario sin plantilla tiene que fallar, no improvisar un texto.
    try:
        a._redactar("zona_3", "ALTO", {}, "prensa")
    except KeyError:
        pass
    else:
        raise AssertionError("un destinatario desconocido debio lanzar KeyError")

    # Sin mediciones tampoco revienta: el aviso de limpieza no las usa.
    generico = a._redactar("zona_5", "BAJO", {}, "comunidad", "limpieza")
    assert "Gracias por su colaboracion" in generico

    try:
        a._redactar("zona_3", "ALTO", {}, "prensa", "gas")
    except KeyError:
        pass
    else:
        raise AssertionError("un destinatario desconocido debio lanzar KeyError")

    # Residuos: oficio a la autoridad y NADA por megafono.
    id_res = a.emitirAviso("zona_3", "ALTO", evidencia, tipo="residuos")
    assert id_res.startswith("al-")
    assert set(a.radicados[id_res]) == {"autoridad"}, (
        "residuos no debe sonar por los altavoces"
    )
    assert a.radicados[id_res]["autoridad"].startswith("OF-")

    # Gas: los dos canales.
    id_gas = a.emitirAviso("zona_3", "ALTO", evidencia, tipo="gas")
    assert set(a.radicados[id_gas]) == {"comunidad", "autoridad"}

    # Y el gas no quedo bloqueado por la alerta de residuos anterior.
    assert a.recibirSolicitudAlerta("zona_3", tipo="residuos") is False, (
        "residuos si debe estar en su ventana antiduplicados"
    )
    b = AgenteAlertas(MercadoBazurto(semilla=5))
    b.emitirAviso("zona_3", "ALTO", evidencia, tipo="residuos")
    assert b.recibirSolicitudAlerta("zona_3", tipo="gas") is True, (
        "una alerta de gas no puede quedar tapada por una de residuos"
    )

    # Un ticket de mantenimiento tampoco bloquea las alertas de esa zona.
    b.emitirAviso("zona_1", "TECNICO", {"agenteAfectado": "sensor_aire"},
                  destinatarios=("mantenimiento",), tipo="mantenimiento")
    assert b.recibirSolicitudAlerta("zona_1") is True, (
        "un ticket tecnico no debe consumir la ventana antiduplicados"
    )

    # Esta comprobacion existe porque la de arriba NO bastaba: pasaba el
    # tipo, y el codigo de produccion era el que lo omitia. Ahora omitirlo
    # es imposible.
    try:
        b.emitirAviso("zona_1", "TECNICO", {}, ("mantenimiento",))  # type: ignore[call-arg]
    except TypeError:
        pass
    else:
        raise AssertionError("emitirAviso sin tipo debio fallar, no suponer 'residuos'")

    # Un reintento conserva el identificador del aviso, y un evento nuevo
    # estrena uno. De esto depende el techo de reintentos del supervisor:
    # si cada intento estrenara identificador, el contador no llegaria
    # nunca al techo y los avisos no pararian.
    d = AgenteAlertas(MercadoBazurto(semilla=5))
    primero = d.emitirAviso("zona_1", "ALTO", evidencia, tipo="gas")
    otra_vez = d.emitirAviso("zona_1", "ALTO", evidencia, tipo="gas", reintento=True)
    assert otra_vez == primero, "un reintento es el mismo aviso, no uno nuevo"
    nuevo = d.emitirAviso("zona_1", "ALTO", evidencia, tipo="gas")
    assert nuevo != primero, "un evento nuevo si debe estrenar identificador"
    # Y el reintento de un tipo distinto no hereda el del otro tipo.
    otro_tipo = d.emitirAviso("zona_1", "ALTO", evidencia, tipo="residuos",
                              reintento=True)
    assert otro_tipo != nuevo, "los identificadores no se cruzan entre tipos"

    # Y un tipo mal escrito no puede acabar en el publico equivocado.
    try:
        b.emitirAviso("zona_1", "ALTO", {}, tipo="gases")
    except ValueError:
        pass
    else:
        raise AssertionError("un tipo desconocido debio fallar ruidosamente")

    # Un canal caido se nota: el radicado queda en None y no cuenta como
    # avisado.
    c = AgenteAlertas(MercadoBazurto(semilla=5),
                      canales={"comunidad": CanalCaido(), "autoridad": CanalCaido()})
    id_fallido = c.emitirAviso("zona_3", "ALTO", evidencia, tipo="gas")
    assert c.radicados[id_fallido]["comunidad"] is None
    assert a.recibirSolicitudAlerta("zona_3") is False, "deberia detectar el duplicado"
    # Pero una orden del supervisor salta el filtro.
    assert a.recibirSolicitudAlerta("zona_3", reintento=True) is True, (
        "el reintento ordenado por el Supervisor no debe ser rechazado"
    )

    # Otra zona no se ve afectada.
    assert a.recibirSolicitudAlerta("zona_5") is True

    # Y pasada la ventana, vuelve a aceptarse.
    a.alertas_activas["zona_3|residuos"] = datetime.now() - timedelta(
        minutes=config.VENTANA_ALERTA_DUPLICADA + 1
    )
    assert a.recibirSolicitudAlerta("zona_3") is True, "la ventana deberia haber expirado"

    ok = a.generarReporteConfirmacion("al-1", "zona_3")
    assert ok["confirmada"] is True and ok["concepto"] == "done"

    # Lo que se confirma es la emision (C-19): un aviso con todos los
    # canales entregados queda confirmado, uno con un canal caido no, y el
    # reporte de fallo dice CUAL canal fallo.
    assert d.gestionarConfirmacion(primero) is True, "todos los canales entregaron"
    assert c.gestionarConfirmacion(id_fallido) is False, "el canal caido no entrego"
    assert a.gestionarConfirmacion("no-existe") is False, "sin radicados no hay emision"
    ko = c.generarReporteSinConfirmacion(id_fallido, "zona_3")
    assert ko["confirmada"] is False and ko["motivo"] == "canal_no_entrego"
    assert ko["canalesFallidos"] == ["autoridad", "comunidad"]

    print("sma/agentes/alertas.py OK")
