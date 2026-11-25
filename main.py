import asyncio
import sys
from collections import Counter
from datetime import datetime

import spade
from spade.behaviour import PeriodicBehaviour

from sma import config, persistencia
from sma import visor
from sma.agentes.alertas import AgenteAlertas
from sma.agentes.coordinador import AgenteCoordinador
from sma.agentes.sensor_aire import AgenteSensorAire
from sma.agentes.sensor_residuos import AgenteSensorResiduos
from sma.agentes.supervisor import AgenteSupervisor
from sma.canales import CanalCaido, canales_por_defecto
from sma.entorno import MercadoBazurto

# --- Ritmos de la demo simulada ---
# Son mucho mas rapidos que los de config.py a proposito: con el periodo real
# de 60 s habria que esperar minutos para ver tres mensajes.
PERIODO_DEMO = 2.0
CICLOS = 4
PERIODO_SUPERVISION_DEMO = 4.0
PERIODO_CFP_DEMO = 5.0
ZONAS = ["zona_3", "zona_5"]

# --- Ritmos del modo con hardware ---
# Mas largos que los de la demo por una razon fisica: locutar un aviso por
# los altavoces tarda segundos. Con los plazos cortos, el supervisor daria
# por caido a un agente que solo estaba esperando a que el altavoz acabara
# de hablar.
PERIODO_REAL = 5.0
# Ciclos de calentamiento antes de que entre el supervisor. En este modo la
# corrida NO termina despues: sigue hasta que alguien la pare.
CICLOS_REAL = 4
PERIODO_SUPERVISION_REAL = 20.0
PERIODO_CFP_REAL = 15.0
REPLY_BY_REAL = 10.0
ZONAS_REALES = ["zona_3", "ambiente"]


async def main() -> None:
    await persistencia.iniciar()
    # La base acumula corridas anteriores, asi que se guarda la hora de
    # arranque para que el resumen final hable solo de esta. Sin esto los
    # conteos salen inflados con lo de ayer.
    inicio = datetime.now().isoformat(timespec="seconds")

    real = "--real" in sys.argv
    # Averia el megafono, para poder ensenar el camino del fallo y del
    # escalamiento a voluntad: con los canales sanos nunca ocurre.
    canal_caido = "--canal-caido" in sys.argv

    if real:
        # Estos imports van aqui dentro y no arriba: las librerias de camara
        # y audio tardan en cargar y necesitan hardware. Quien solo quiera la
        # demo simulada no debe pagar esa espera ni fallar por no tener
        # camara conectada.
        from sma.canales_reales import canales_reales
        from sma.entorno_real import MercadoReal

        print(">>> modo --real: camara, microfono, altavoces y correo\n")
        mercado = MercadoReal()
        canales = canales_reales(mercado)
        zonas = ZONAS_REALES

        # Esta comprobacion parece trivial y no lo es. Al renombrar las
        # zonas del entorno sin tocar esta lista, los sensores pedian zonas
        # que no existian, cada ciclo moria con un error que nadie veia, y
        # la corrida terminaba sin un solo aviso: noventa segundos de fallo
        # mudo. Estas lineas lo convierten en un error inmediato y legible.
        conocidas = {z.idZona for z in mercado.zonas}
        if not set(zonas) <= conocidas:
            mercado.cerrar()
            raise SystemExit(
                f"Zonas mal configuradas.\n"
                f"  main.py pide: {sorted(zonas)}\n"
                f"  el entorno conoce: {sorted(conocidas)}\n"
                f"Sobran: {sorted(set(zonas) - conocidas)}"
            )
        periodo = PERIODO_REAL
        ciclos = CICLOS_REAL
        periodo_supervision = PERIODO_SUPERVISION_REAL
        periodo_cfp = PERIODO_CFP_REAL
        plazo_cfp = 4.0
        reply_by = REPLY_BY_REAL
        # Se arranca como si la zona llevara ya 60 minutos sobre el limite.
        # Hace falta porque la persistencia se mide en tiempo de reloj: sin
        # este arranque habria que dejar la caja llena una hora de verdad
        # para ver una alerta.
        #
        # Por que 60 y no 30: con 30, una caja rebosando en silencio da un
        # riesgo de 0.63, por debajo del umbral de 0.75, y la demo no
        # dispararia nunca aunque todo funcionara. Con 60 el termino de
        # persistencia llega a su tope y sale 0.755: la caja sola basta.
        #
        # Es un parametro del ESCENARIO, no de la formula: declara en que
        # situacion empieza la zona. Los pesos y umbrales no se tocan.
        offsets = {z: 60 for z in ZONAS_REALES}
    else:
        mercado = MercadoBazurto()
        canales = None  # el agente de alertas construye los simulados
        if canal_caido:
            # Solo el megafono: el oficio sigue saliendo, asi que una alerta
            # de residuos se cierra bien y una de gas falla. Se ve que el
            # fallo es de UN canal, no del agente.
            canales = {**canales_por_defecto(mercado), "comunidad": CanalCaido()}
        zonas = ZONAS
        periodo = PERIODO_DEMO
        ciclos = CICLOS
        periodo_supervision = PERIODO_SUPERVISION_DEMO
        periodo_cfp = PERIODO_CFP_DEMO
        plazo_cfp = 1.5
        reply_by = 2.0
        offsets = {"zona_3": 45, "zona_5": 35}
        if canal_caido:
            print(">>> modo --canal-caido: el megafono no entregara ningun aviso\n")

    # El orden de arranque importa: primero los que RECIBEN. Si un sensor
    # publicara antes de que su destinatario exista, esos primeros mensajes
    # se perderian sin mas.
    alertas = AgenteAlertas(mercado, canales)
    await alertas.start()

    coordinador = AgenteCoordinador(
        sensores=["sensor_residuos", "sensor_aire"],
        periodo_cfp=periodo_cfp,
        plazo_cfp=plazo_cfp,
    )
    await coordinador.start()

    # Las zonas arrancan con tiempo acumulado sobre el limite (los offsets de
    # arriba). Es lo que hace que el riesgo cruce el umbral y se vea la
    # cadena completa sin esperar media hora de reloj.
    # El modo se aplica a LOS DOS sensores, no solo al de aire. El criterio
    # de la pieza 6 pide que la cadena de correccion se dispare igual con
    # cualquiera de ellos, y mientras solo lo tuviera uno no se podia
    # demostrar: era el defecto B visto desde la demo.
    sensor_caido = "--sensor-caido" in sys.argv

    residuos = AgenteSensorResiduos(
        mercado, zonas=zonas, periodo=periodo,
        minutos_sobre_limite_iniciales=offsets,
        responde_supervision=not sensor_caido,
    )
    await residuos.start()

    # `--sensor-caido` simula una averia concreta: el sensor sigue midiendo
    # pero deja de responder al supervisor. Es lo que provoca que el
    # supervisor lo de por caido y arranque la cadena de correccion.
    aire = AgenteSensorAire(
        mercado, zonas=zonas, periodo=periodo,
        responde_supervision=not sensor_caido,
    )
    await aire.start()
    if sensor_caido:
        print(">>> modo --sensor-caido: NINGUN sensor respondera al supervisor\n")

    # El supervisor se crea ahora pero arranca mas abajo, con retraso:
    # auditar antes de que haya pasado nada solo produce incidencias falsas.
    supervisor = AgenteSupervisor(
        zona=zonas[0], periodo=periodo_supervision, reply_by=reply_by
    )

    print(f"\n--- CU-01 en marcha: {ciclos} ciclos cada {periodo}s ---")
    ventana = None
    # Senal de parada del modo real. La activa la tecla 'q' de la ventana.
    detener = asyncio.Event()
    if real:
        print("    PON LA CAJA delante de la camara: llena o rebosando.")
        print("    HAZ RUIDO fuerte 5 segundos seguidos para el gas.")
        print("    VACIA la caja para oir el aviso de concientizacion.")
        print("    Mira la ventana 'SMA Bazurto' para ver que esta clasificando.\n")
        ventana = asyncio.create_task(_mostrar_camara(mercado, detener))
    else:
        print()
    await asyncio.sleep(periodo * ciclos)

    print("\n--- CU-02: entra el Supervisor ---")
    await supervisor.start()

    if real:
        print("\n=== EN MARCHA. Pulsa 'q' en la ventana o Ctrl+C para parar ===\n")
        try:
            # Sin plazo: el sistema vigila hasta que alguien lo pare. Una
            # corrida con reloj sirve para ensenar los casos de uso
            # seguidos, pero no para probar con la caja en la mano.
            await detener.wait()
        except (KeyboardInterrupt, asyncio.CancelledError):
            print("\n>>> parada solicitada")
    else:
        # Lo que dura la fase de supervision en la corrida guionizada. Se
        # expresa en rondas y no en segundos porque lo que hay que ENSENAR
        # es el escalamiento completo: los reintentos hasta agotar el techo
        # y la ronda siguiente, la que ya no insiste y declara
        # ESCALAMIENTO_AGOTADO. Con un plazo fijo se cortaba a mitad del
        # segundo reintento y el techo no se veia nunca.
        rondas = config.MAX_REINTENTOS_ESCALAMIENTO + 2
        await asyncio.sleep(periodo_supervision * rondas + 2)

    if ventana is not None:
        ventana.cancel()

    # Se para en orden inverso al arranque: los que emiten primero, para que
    # nadie se quede hablando con un buzon que ya no existe.
    # Apagado en dos fases. Hay mensajes en las dos direcciones (sensores al
    # coordinador y coordinador a los sensores), asi que ningun orden de
    # parada evita que alguno llegue a un agente ya apagado. Primero nadie
    # abre conversaciones nuevas: se detienen los comportamientos periodicos,
    # que terminan la vuelta en curso. Luego se espera a que cierren las
    # conversaciones abiertas, y solo entonces se paran los agentes.
    for agente in (supervisor, aire, residuos, coordinador):
        for comportamiento in list(agente.behaviours):
            if isinstance(comportamiento, PeriodicBehaviour):
                comportamiento.kill()
    await asyncio.sleep(plazo_cfp + 2.0)
    for agente in (supervisor, aire, residuos, coordinador, alertas):
        await agente.stop()

    # Hay que soltar camara y microfono explicitamente. Si no, quedan
    # tomados hasta que muera el proceso y la siguiente corrida no puede
    # abrirlos.
    if hasattr(mercado, "cerrar"):
        mercado.cerrar()

    if supervisor.incidencias:
        print(f"\n--- Incidencias registradas: {len(supervisor.incidencias)} ---")
        for i in supervisor.incidencias:
            print(f"  {i.timestamp}  {i.tipo:<24} {i.agenteAfectado:<12} {i.descripcion}")

    _volcar_canales(alertas)
    await _volcar_traza(inicio)


async def _mostrar_camara(mercado, detener: asyncio.Event) -> None:
    import cv2

    titulo = "SMA Bazurto - lo que ve el sistema"
    # WINDOW_NORMAL es imprescindible: con el tamano por defecto la ventana
    # se queda del tamano del fotograma y la pantalla completa no surte
    # efecto.
    cv2.namedWindow(titulo, cv2.WINDOW_NORMAL)
    cv2.setWindowProperty(titulo, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)

    try:
        while True:
            vista = mercado.vista_anotada()
            if vista is not None:
                cv2.imshow(titulo, vista)
                # waitKey es lo que de verdad repinta la ventana de OpenCV.
                # Sin esta llamada se queda congelada y parece colgada.
                if (cv2.waitKey(1) & 0xFF) == ord("q"):
                    # No basta con salir del bucle: hay que avisar a main(),
                    # que esta esperando esta senal para cerrar en orden.
                    detener.set()
                    break
            # 0.03 s son unos 30 fotogramas por segundo, que es lo que da la
            # camara. Pedir mas solo gastaria CPU repintando lo mismo.
            await asyncio.sleep(0.03)
    except asyncio.CancelledError:
        pass
    finally:
        cv2.destroyAllWindows()


def _volcar_canales(alertas: AgenteAlertas) -> None:
    emisiones = [e for canal in alertas.canales.values() for e in canal.enviados]
    print(f"\n--- Avisos emitidos a personas: {len(emisiones)} ---")
    if not emisiones:
        print("  ninguno: en esta corrida ningun riesgo llego a comunicarse")
        return
    for e in sorted(emisiones, key=lambda x: x.timestamp):
        primera = e.texto.splitlines()[0]
        print(f"  {e.timestamp}  {e.radicado:<9} {e.canal:<14} {e.destino:<36} {primera}")


async def _volcar_traza(desde: str) -> None:
    mensajes = [m for m in await persistencia.listar() if m["timestamp"] >= desde]

    # El conteo por tipo de mensaje dice de un vistazo que caminos se
    # ejercitaron de verdad: si no aparece ningun `failure`, ese camino no
    # se probo en esta corrida.
    enviados = [m for m in mensajes if m["direccion"] == "ENVIADO"]
    conteo = Counter(m["performativa"] for m in enviados)
    print(f"\n--- Performativas enviadas ({len(enviados)} mensajes) ---")
    for perf, n in conteo.most_common():
        print(f"  {perf.upper():<10} {n}")

    # El visor dibuja ESTA corrida y no el historico, de ahi que se le pase
    # la hora de arranque: la tabla acumula todas las ejecuciones y solo
    # aqui se sabe cuando empezo la actual.
    eventos = await visor.generar_desde_bd(desde=desde)
    perdidos = [e for e in eventos if not e["entregado"]]
    print(f"\n--- Diagrama ejecutado: {visor.SALIDA} ---")
    print(f"  {len(eventos)} mensajes, {len(perdidos)} sin constancia de recepcion")

    print(f"\n--- Traza FIPA-ACL de esta corrida: {len(mensajes)} registros ---")
    print("    Cada mensaje aparece dos veces: lo anota quien lo envia y quien")
    print("    lo recibe. Esa duplicidad es la que permite detectar un mensaje")
    print("    enviado que nunca llego.\n")
    for m in mensajes[-12:]:
        emisor = m["emisor"].split("@")[0]
        receptor = m["receptor"].split("@")[0]
        # La flecha va siempre del emisor al receptor; quien lo anoto lo
        # dice la columna de direccion, no la flecha.
        print(
            f"  {m['timestamp']}  [{m['direccion']:<8}] "
            f"{emisor} -> {receptor}  "
            f"{m['performativa'].upper():<8} conv={m['conversation_id']}"
        )


if __name__ == "__main__":
    # El servidor de mensajeria va embebido en este mismo proceso, asi que no
    # hay que instalar ni arrancar nada aparte para probar el sistema.
    spade.run(main(), embedded_xmpp_server=True)
