import json
import sqlite3
import sys
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from sma import config, visor

HTML = Path(__file__).resolve().parent / "panel.html"

# Cuantas filas de mensaje_acl se miran por consulta. La base crece sin
# limite y el panel solo pinta lo reciente.
FILAS_RECIENTES = 400
MENSAJES_PANEL = 40
HISTORIAL_GAS = 60

# Un ENVIADO cuyo RECIBIDO aun no se escribio no es un mensaje perdido: cada
# agente guarda con su propia conexion (ver la trampa del visor). Solo se
# da por perdido si sigue sin recibir pasado este margen.
MARGEN_RECEPCION_S = 3

# Los sensores informan cada pocos segundos. Mas separacion que esta entre
# dos lecturas significa que entre medias el sistema no corria.
HUECO_LECTURAS_S = 30

try:
    from sma import entorno_real as _er
    CALIBRACION = {
        "silencioDbfs": _er.SILENCIO_DBFS,
        "ruidoMaximoDbfs": _er.RUIDO_MAXIMO_DBFS,
        "gasesMin": _er.GASES_MIN,
        "gasesMax": _er.GASES_MAX,
        "ventanaPicoS": _er.VENTANA_PICO_S,
        "segundosGasSostenidoReal": _er.SEGUNDOS_GAS_SOSTENIDO_REAL,
    }
    PUERTO_VISTA = _er.PUERTO_VISTA
except ImportError:
    # shortcut: sin requirements-real.txt no hay constantes del microfono; el
    # panel muestra solo ppm. Si se separan de entorno_real, importarlas de alli.
    CALIBRACION = None
    PUERTO_VISTA = 8001

VISTA_URL = f"http://127.0.0.1:{PUERTO_VISTA}/camara.mjpg"


def _conectar(ruta: str) -> sqlite3.Connection | None:
    if not Path(ruta).exists():
        return None
    # mode=ro: el panel no puede escribir aunque quisiera (D2 y D4).
    con = sqlite3.connect(f"file:{Path(ruta).as_posix()}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _corto(jid: str) -> str:
    return jid.split("@")[0]


def _segundos_desde(ts: str, ahora: datetime) -> float:
    return (ahora - datetime.fromisoformat(ts)).total_seconds()


def _zonas(filas: list[sqlite3.Row]) -> dict:
    zonas: dict[str, dict] = {}
    # Las filas llegan de la mas nueva a la mas vieja.
    for f in filas:
        if f["direccion"] != "ENVIADO" or f["performativa"] != "inform":
            continue
        emisor = _corto(f["emisor"])
        if emisor not in ("sensor_aire", "sensor_residuos"):
            continue
        try:
            c = json.loads(f["contenido"])
        except ValueError:
            continue
        zona = c.get("idZona")
        if not zona:
            continue
        z = zonas.setdefault(zona, {"aire": None, "residuos": None, "historialGas": []})
        if c.get("concepto") == "Medicion":
            if z["aire"] is None:
                z["aire"] = {k: c.get(k) for k in (
                    "timestamp", "concentracionGases", "anomala", "gasPeligroso", "aumentoProgresivo")}
            if len(z["historialGas"]) < HISTORIAL_GAS:
                z["historialGas"].append([f["timestamp"], c.get("concentracionGases")])
        elif c.get("concepto") == "EventoRiesgo" and z["residuos"] is None:
            z["residuos"] = {"timestamp": f["timestamp"], **{k: c.get(k) for k in (
                "nivel", "claseContenedor", "tiempoSobreLimite", "residuosFueraContenedor")}}

    for z in zonas.values():
        z["historialGas"].reverse()
        z["segundosSobrePeligroso"] = _racha_peligrosa(z["historialGas"])

    # Solo las zonas de la ultima corrida: la simulada usa zona_3 y zona_5 y
    # la real zona_3 y ambiente, y la base guarda todas las corridas.
    ultimas = {k: max((z[s]["timestamp"] for s in ("aire", "residuos") if z[s]), default="")
               for k, z in zonas.items()}
    if ultimas:
        reciente = datetime.fromisoformat(max(ultimas.values()))
        zonas = {k: z for k, z in zonas.items()
                 if ultimas[k] and _segundos_desde(ultimas[k], reciente) <= HUECO_LECTURAS_S}
    return zonas


def _racha_peligrosa(historial: list) -> float:
    # Segundos entre la primera y la ultima lectura de la racha final >= 900.
    # Con lecturas cada 5 s es una aproximacion: el sensor mide la racha con
    # su propio reloj, esto la reconstruye desde lo que informo.
    inicio = None
    for ts, ppm in reversed(historial):
        if ppm is None or ppm < config.UMBRAL_GAS_PELIGROSO:
            break
        # Un hueco entre lecturas corta la racha: es otra corrida o el
        # sistema estuvo parado, no gas sostenido.
        if inicio and (datetime.fromisoformat(inicio) - datetime.fromisoformat(ts)).total_seconds() > HUECO_LECTURAS_S:
            break
        inicio = ts
    if inicio is None:
        return 0.0
    return (datetime.fromisoformat(historial[-1][0]) - datetime.fromisoformat(inicio)).total_seconds()


def _mensajes(filas: list[sqlite3.Row], ahora: datetime) -> list[dict]:
    crudo = [dict(f) for f in reversed(filas)]
    contenido = {f["id_mensaje"]: f["contenido"] for f in crudo}
    eventos = visor.emparejar(crudo)
    salida = []
    for e in eventos:
        if e.get("huerfano"):
            # RECIBIDO cuyo ENVIADO quedo fuera de la ventana de filas.
            continue
        if not e["entregado"] and _segundos_desde(e["timestamp"], ahora) < MARGEN_RECEPCION_S:
            continue
        salida.append({**e, "contenido": contenido.get(e["orden"], "")})
    return salida[-MENSAJES_PANEL:]


def construir_estado(ruta: str = config.RUTA_BD) -> dict:
    ahora = datetime.now()
    estado = {
        "generado": ahora.isoformat(timespec="seconds"),
        "hayBase": False,
        "config": {
            "umbralLlenado": config.UMBRAL_LLENADO,
            "umbralGases": config.UMBRAL_GASES,
            "umbralGasPeligroso": config.UMBRAL_GAS_PELIGROSO,
            "segundosGasSostenido": config.SEGUNDOS_GAS_SOSTENIDO,
            "pesos": {"llenado": config.PESO_LLENADO, "gases": config.PESO_GASES,
                      "persistencia": config.PESO_PERSISTENCIA},
        },
        "calibracion": CALIBRACION,
        "zonas": {}, "mensajes": [], "emisiones": [], "incidencias": [], "agentes": [],
    }
    con = _conectar(ruta)
    if con is None:
        return estado

    with closing(con):
        estado["hayBase"] = True
        filas = con.execute(
            "SELECT * FROM mensaje_acl ORDER BY id_mensaje DESC LIMIT ?", (FILAS_RECIENTES,)
        ).fetchall()
        estado["zonas"] = _zonas(filas)
        estado["mensajes"] = _mensajes(filas, ahora)
        estado["emisiones"] = [dict(f) for f in con.execute(
            "SELECT timestamp, canal, destino, tipo, radicado, entregado, texto "
            "FROM emision ORDER BY id_emision DESC LIMIT 8")]
        estado["incidencias"] = [dict(f) for f in con.execute(
            "SELECT timestamp, tipo, agente, zona, descripcion, radicado "
            "FROM incidencia ORDER BY id_incidencia DESC LIMIT 6")]
        # La ultima declaracion de cada comportamiento de cada agente.
        estado["agentes"] = [dict(f) for f in con.execute(
            "SELECT agente, comportamiento, salud, sintoma, MAX(timestamp) AS timestamp "
            "FROM estado_agente GROUP BY agente, comportamiento ORDER BY agente")]
    return estado


app = FastAPI(title="Panel SMA Bazurto")


@app.get("/")
def pagina() -> FileResponse:
    return FileResponse(HTML)


@app.get("/api/estado")
def api_estado() -> dict:
    return construir_estado()


# La vista en vivo se reenvia por el puerto del panel. Si el navegador la
# pidiera directamente al 8001, algunos la bloquean por ser otro origen.
# El panel tira de ella cuando un navegador la pide; el sistema sigue sin
# saber que el panel existe (D2).
@app.get("/camara.mjpg")
def camara() -> StreamingResponse:
    try:
        origen = urllib.request.urlopen(VISTA_URL, timeout=5)
    except OSError:
        raise HTTPException(503, "sin vista en vivo: main.py --real no esta corriendo")

    def trozos():
        with origen:
            while trozo := origen.read1(65536):
                yield trozo

    return StreamingResponse(trozos(), media_type=origen.headers["Content-Type"])


def _comprobar() -> None:
    import tempfile

    from sma.persistencia import _ESQUEMA

    with tempfile.TemporaryDirectory() as d:
        ruta = str(Path(d) / "prueba.db")

        vacio = construir_estado(ruta)
        assert vacio["hayBase"] is False and vacio["mensajes"] == [], "sin base no se inventa nada"
        assert not Path(ruta).exists(), "el panel no debe crear la base"

        con = sqlite3.connect(ruta)
        con.executescript(_ESQUEMA)
        ahora = datetime.now()
        hace = lambda s: (ahora - timedelta(seconds=s)).isoformat(timespec="seconds")

        def acl(ts, direccion, perf, de, a, contenido, conv):
            con.execute(
                "INSERT INTO mensaje_acl (timestamp, direccion, performativa, emisor, receptor, "
                "contenido, protocolo, conversation_id) VALUES (?,?,?,?,?,?,?,?)",
                (ts, direccion, perf, config.jid(de), config.jid(a), json.dumps(contenido), None, conv))

        # Una corrida anterior: zona_5 ya no existe en la ultima y su gas alto
        # no debe sumarse a la racha de zona_3.
        for zona in ("zona_3", "zona_5"):
            m = {"concepto": "Medicion", "idZona": zona, "timestamp": hace(600),
                 "concentracionGases": 1000, "anomala": True, "gasPeligroso": True}
            acl(hace(600), "ENVIADO", "inform", "sensor_aire", "coordinador", m, "vieja-" + zona)
            acl(hace(600), "RECIBIDO", "inform", "sensor_aire", "coordinador", m, "vieja-" + zona)
        for i, ppm in enumerate([950, 980, 1000]):
            ts = hace(25 - i * 5)
            m = {"concepto": "Medicion", "idZona": "zona_3", "timestamp": ts,
                 "concentracionGases": ppm, "anomala": ppm > 600, "gasPeligroso": ppm >= 900}
            acl(ts, "ENVIADO", "inform", "sensor_aire", "coordinador", m, f"c{i}")
            acl(ts, "RECIBIDO", "inform", "sensor_aire", "coordinador", m, f"c{i}")
        # Enviado hace rato y nunca recibido: perdido de verdad.
        acl(hace(20), "ENVIADO", "request", "coordinador", "alertas", {"accion": "x"}, "p1")
        # Enviado hace un instante: aun puede llegar, no se muestra.
        acl(hace(0), "ENVIADO", "request", "coordinador", "alertas", {"accion": "y"}, "p2")
        con.execute("INSERT INTO emision (timestamp, canal, destino, tipo, radicado, entregado, texto) "
                    "VALUES (?,?,?,?,?,?,?)", (hace(5), "autoridad", "EPA", "gas", None, 0, "oficio"))
        con.commit()
        con.close()

        e = construir_estado(ruta)
        z = e["zonas"]["zona_3"]
        assert z["aire"]["concentracionGases"] == 1000, "la medicion vigente es la ultima"
        assert [p for _, p in z["historialGas"]] == [1000, 950, 980, 1000], "historial en orden"
        assert z["segundosSobrePeligroso"] == 10, "el hueco entre corridas corta la racha"
        assert list(e["zonas"]) == ["zona_3"], "solo zonas de la ultima corrida"
        e["mensajes"] = [m for m in e["mensajes"] if not m["conversacion"].startswith("vieja")]
        perdidos = [m for m in e["mensajes"] if not m["entregado"]]
        assert [m["conversacion"] for m in perdidos] == ["p1"], perdidos
        assert e["mensajes"][0]["emisor"] == "sensor_aire" and "Medicion" in e["mensajes"][0]["contenido"]
        assert e["emisiones"][0]["entregado"] == 0

        # Y de verdad no puede escribir.
        with closing(_conectar(ruta)) as ro:
            try:
                ro.execute("DELETE FROM emision")
            except sqlite3.OperationalError:
                pass
            else:
                raise AssertionError("la conexion del panel debe ser de solo lectura")

    # Sin el modo real no hay vista: se contesta 503, no se cuelga ni revienta.
    global VISTA_URL
    VISTA_URL, original = "http://127.0.0.1:9/camara.mjpg", VISTA_URL
    try:
        camara()
    except HTTPException as e:
        assert e.status_code == 503
    else:
        raise AssertionError("sin vista en vivo debe responder 503")
    finally:
        VISTA_URL = original

    assert HTML.exists(), f"falta {HTML}"
    print("sma/panel.py OK")


if __name__ == "__main__":
    #   python -m sma.panel          sirve el panel en http://127.0.0.1:8000
    #   python -m sma.panel --test   comprueba el modulo con una base temporal
    if "--test" in sys.argv:
        _comprobar()
    else:
        import uvicorn

        print("Panel en http://127.0.0.1:8000  (Ctrl+C para salir)")
        uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
