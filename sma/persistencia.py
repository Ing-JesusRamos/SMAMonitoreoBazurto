import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

import aiosqlite

from sma import config

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS mensaje_acl (
    id_mensaje      INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       TEXT NOT NULL,
    direccion       TEXT NOT NULL CHECK (direccion IN ('ENVIADO', 'RECIBIDO')),
    performativa    TEXT NOT NULL,
    emisor          TEXT NOT NULL,
    receptor        TEXT NOT NULL,
    contenido       TEXT NOT NULL,
    ontologia       TEXT NOT NULL DEFAULT 'AmbientalBazurto',
    protocolo       TEXT,
    conversation_id TEXT,
    reply_with      TEXT,
    in_reply_to     TEXT,
    reply_by        TEXT
);
CREATE INDEX IF NOT EXISTS idx_acl_conversacion
    ON mensaje_acl (conversation_id, timestamp);

CREATE TABLE IF NOT EXISTS estado_agente (
    id_estado   INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT NOT NULL,
    agente      TEXT NOT NULL,
    rol         TEXT NOT NULL,
    -- Que parte del agente declara esto. Un agente no tiene UNA salud: su
    -- `Monitoreo` puede estar averiado y su `ResponderSupervision` sano. Sin
    -- esta columna, "la salud de sensor_aire" seria la fila mas reciente de
    -- cualquiera de sus comportamientos, que es cualquier cosa.
    comportamiento TEXT,
    zona        TEXT,
    sensor      TEXT,
    salud       TEXT NOT NULL
                CHECK (salud IN ('OK', 'DEGRADADO', 'AVERIADO', 'DESCONOCIDO')),
    sintoma     TEXT,
    indicadores TEXT
);
CREATE INDEX IF NOT EXISTS idx_estado_agente
    ON estado_agente (agente, timestamp);

-- Los problemas que detecta el supervisor. Hasta ahora eran una lista en
-- RAM que moria con el proceso.
CREATE TABLE IF NOT EXISTS incidencia (
    id_incidencia INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp     TEXT NOT NULL,
    tipo          TEXT NOT NULL,
    agente        TEXT NOT NULL,
    zona          TEXT NOT NULL,
    descripcion   TEXT NOT NULL,
    radicado      TEXT              -- el ticket abierto, si se abrio
);

-- Lo que el sistema le dijo a las personas. El equivalente de mensaje_acl
-- para lo que NO es ACL.
CREATE TABLE IF NOT EXISTS emision (
    id_emision INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp  TEXT NOT NULL,
    canal      TEXT NOT NULL,
    destino    TEXT NOT NULL,
    tipo       TEXT,                -- gas | residuos | limpieza | mantenimiento
    radicado   TEXT,                -- NULL si el canal no entrego
    entregado  INTEGER NOT NULL,
    texto      TEXT NOT NULL
);

-- Lo que cada sensor aprende de su zona. La tabla existe desde ya porque
-- es parte del contrato que lee el panel; quien la escribe llega en la
-- pieza 7, y hasta entonces esta vacia a proposito.
CREATE TABLE IF NOT EXISTS linea_base (
    zona        TEXT NOT NULL,
    sensor      TEXT NOT NULL,
    hora        INTEGER NOT NULL,   -- 0..23: la luz y el ruido dependen de la hora
    n           INTEGER NOT NULL,
    media       REAL NOT NULL,
    desviacion  REAL NOT NULL,
    actualizado TEXT NOT NULL,
    PRIMARY KEY (zona, sensor, hora)
);
"""


async def iniciar(ruta: str = config.RUTA_BD) -> None:
    async with aiosqlite.connect(ruta) as db:
        # WAL (write-ahead log): los lectores no bloquean al que escribe.
        await db.execute("PRAGMA journal_mode=WAL")
        # Si dos escrituras coinciden igual, esperar 5 s en vez de fallar.
        await db.execute("PRAGMA busy_timeout=5000")
        await db.executescript(_ESQUEMA)

        # `comportamiento` se anadio el mismo dia que la tabla, asi que una
        # base creada esa manana no la tiene y `CREATE TABLE IF NOT EXISTS`
        # no la anade. Sin esto, el primer INSERT falla con "no such column"
        # en vez de arreglarse solo, y borrar la base perderia la traza de
        # `mensaje_acl`, que es el entregable.
        #
        # shortcut: es la unica migracion que hay; se puede borrar cuando no
        # queden bases anteriores al 19/11/2026.
        async with db.execute("PRAGMA table_info(estado_agente)") as cur:
            columnas = {fila[1] async for fila in cur}
        if "comportamiento" not in columnas:
            await db.execute(
                "ALTER TABLE estado_agente ADD COLUMN comportamiento TEXT"
            )

        await db.commit()


async def registrar(
    direccion: str,
    performativa: str,
    emisor: str,
    receptor: str,
    contenido: str,
    ontologia: str = config.ONTOLOGIA,
    protocolo: str | None = None,
    conversation_id: str | None = None,
    reply_with: str | None = None,
    in_reply_to: str | None = None,
    reply_by: str | None = None,
    ruta: str = config.RUTA_BD,
) -> None:
    async with aiosqlite.connect(ruta) as db:
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute(
            """INSERT INTO mensaje_acl
               (timestamp, direccion, performativa, emisor, receptor, contenido,
                ontologia, protocolo, conversation_id, reply_with, in_reply_to, reply_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                datetime.now().isoformat(timespec="seconds"),
                direccion,
                performativa,
                emisor,
                receptor,
                contenido,
                ontologia,
                protocolo,
                conversation_id,
                reply_with,
                in_reply_to,
                reply_by,
            ),
        )
        await db.commit()


async def declarar_estado(
    agente: str,
    rol: str,
    salud: str,
    comportamiento: str | None = None,
    zona: str | None = None,
    sensor: str | None = None,
    sintoma: str | None = None,
    indicadores: dict[str, Any] | None = None,
    ruta: str | None = None,
) -> None:
    async with aiosqlite.connect(ruta or config.RUTA_BD) as db:
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute(
            """INSERT INTO estado_agente
               (timestamp, agente, rol, comportamiento, zona, sensor, salud,
                sintoma, indicadores)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                datetime.now().isoformat(timespec="seconds"),
                agente,
                rol,
                comportamiento,
                zona,
                sensor,
                salud,
                sintoma,
                json.dumps(indicadores, ensure_ascii=False) if indicadores else None,
            ),
        )
        await db.commit()


async def registrar_incidencia(
    tipo: str,
    agente: str,
    zona: str,
    descripcion: str,
    radicado: str | None = None,
    ruta: str | None = None,
) -> None:
    async with aiosqlite.connect(ruta or config.RUTA_BD) as db:
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute(
            """INSERT INTO incidencia
               (timestamp, tipo, agente, zona, descripcion, radicado)
               VALUES (?,?,?,?,?,?)""",
            (
                datetime.now().isoformat(timespec="seconds"),
                tipo,
                agente,
                zona,
                descripcion,
                radicado,
            ),
        )
        await db.commit()


def registrar_emision(
    canal: str,
    destino: str,
    texto: str,
    tipo: str | None = None,
    radicado: str | None = None,
    ruta: str | None = None,
) -> None:
    # `closing` y no solo `with`: el gestor de contexto de sqlite3 confirma
    # la transaccion pero NO cierra la conexion. Sin esto se fugaria una
    # conexion por cada aviso emitido.
    with closing(sqlite3.connect(ruta or config.RUTA_BD)) as db:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute(
            """INSERT INTO emision
               (timestamp, canal, destino, tipo, radicado, entregado, texto)
               VALUES (?,?,?,?,?,?,?)""",
            (
                datetime.now().isoformat(timespec="seconds"),
                canal,
                destino,
                tipo,
                radicado,
                1 if radicado else 0,
                texto,
            ),
        )
        db.commit()


async def leer_linea_base(
    zona: str, sensor: str, hora: int, ruta: str | None = None
) -> dict[str, Any] | None:
    async with aiosqlite.connect(ruta or config.RUTA_BD) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM linea_base WHERE zona=? AND sensor=? AND hora=?",
            (zona, sensor, hora),
        ) as cur:
            fila = await cur.fetchone()
            return dict(fila) if fila else None


async def actualizar_linea_base(
    zona: str,
    sensor: str,
    hora: int,
    valor: float,
    ruta: str | None = None,
) -> dict[str, Any]:
    ahora = datetime.now()
    previo = await leer_linea_base(zona, sensor, hora, ruta)

    if previo is None:
        n, media, varianza = 1, float(valor), 0.0
    else:
        dias = max(
            (ahora - datetime.fromisoformat(previo["actualizado"])).total_seconds()
            / 86400.0,
            0.0,
        )
        # Cuanto pesa la medida nueva. El 0.5**(dias/vida_media) es lo que
        # queda de lo viejo; por eso el peso de lo nuevo es su complemento.
        # Con un suelo, porque dos lecturas en el mismo segundo darian peso
        # cero y la linea base no avanzaria nunca.
        olvidado = 0.5 ** (dias / config.VIDA_MEDIA_LINEA_BASE)
        alfa = max(1.0 - olvidado, config.PESO_MINIMO_LINEA_BASE)

        media_vieja = previo["media"]
        media = media_vieja + alfa * (valor - media_vieja)
        # Varianza movil equivalente: se mezcla la varianza anterior con la
        # sorpresa de esta medida, con los mismos pesos que la media.
        varianza = (1.0 - alfa) * (
            previo["desviacion"] ** 2 + alfa * (valor - media_vieja) ** 2
        )
        n = previo["n"] + 1

    desviacion = varianza**0.5
    async with aiosqlite.connect(ruta or config.RUTA_BD) as db:
        await db.execute("PRAGMA busy_timeout=5000")
        await db.execute(
            """INSERT INTO linea_base
               (zona, sensor, hora, n, media, desviacion, actualizado)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(zona, sensor, hora) DO UPDATE SET
                 n=excluded.n, media=excluded.media,
                 desviacion=excluded.desviacion,
                 actualizado=excluded.actualizado""",
            (
                zona,
                sensor,
                hora,
                n,
                media,
                desviacion,
                ahora.isoformat(timespec="seconds"),
            ),
        )
        await db.commit()

    return {"zona": zona, "sensor": sensor, "hora": hora, "n": n,
            "media": media, "desviacion": desviacion}


async def listar(
    conversation_id: str | None = None, ruta: str = config.RUTA_BD
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM mensaje_acl"
    params: tuple = ()
    if conversation_id is not None:
        sql += " WHERE conversation_id = ?"
        params = (conversation_id,)
    sql += " ORDER BY id_mensaje"

    async with aiosqlite.connect(ruta) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, params) as cur:
            return [dict(fila) async for fila in cur]


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.persistencia`.
    # Trabaja sobre una base temporal para no tocar la de verdad.
    import asyncio
    import tempfile
    from pathlib import Path

    async def _comprobar() -> None:
        tmp = Path(tempfile.gettempdir()) / "bazurto_test.db"
        tmp.unlink(missing_ok=True)

        await iniciar(str(tmp))
        await iniciar(str(tmp))  # llamarlo dos veces no debe fallar

        await registrar(
            "ENVIADO", "inform", "sensor_aire@localhost", "coordinador@localhost",
            '{"zona": "zona_3"}', conversation_id="cu01-zona3-001", ruta=str(tmp),
        )
        await registrar(
            "RECIBIDO", "inform", "sensor_aire@localhost", "coordinador@localhost",
            '{"zona": "zona_3"}', conversation_id="cu01-zona3-001", ruta=str(tmp),
        )
        await registrar(
            "ENVIADO", "request", "coordinador@localhost", "alertas@localhost",
            '{"accion": "emitir_alerta"}', conversation_id="otra-conv", ruta=str(tmp),
        )

        todos = await listar(ruta=str(tmp))
        assert len(todos) == 3, f"esperaba 3 mensajes, hay {len(todos)}"

        filtrados = await listar("cu01-zona3-001", ruta=str(tmp))
        assert len(filtrados) == 2, f"esperaba 2 en la conversacion, hay {len(filtrados)}"
        assert filtrados[0]["direccion"] == "ENVIADO"
        assert filtrados[0]["ontologia"] == "AmbientalBazurto"

        # Una direccion que no sea ENVIADO o RECIBIDO la rechaza la propia
        # base de datos, por el CHECK de la tabla.
        try:
            await registrar(
                "VOLANDO", "inform", "a@localhost", "b@localhost", "{}", ruta=str(tmp)
            )
        except aiosqlite.IntegrityError:
            pass
        else:
            raise AssertionError("el CHECK de direccion no rechazo un valor invalido")

        # --- La linea base aprendida (pieza 7) ---
        # Converge al valor que ve, sin guardar ni una muestra.
        for _ in range(200):
            base = await actualizar_linea_base("zona_3", "camara", 14, 30.0,
                                               ruta=str(tmp))
        assert abs(base["media"] - 30.0) < 0.5, base["media"]
        assert base["desviacion"] < 1.0, "con un valor constante no hay dispersion"
        assert base["n"] == 200

        # Y aprende la dispersion cuando la hay.
        for v in (10.0, 20.0) * 100:
            base = await actualizar_linea_base("zona_5", "camara", 14, v,
                                               ruta=str(tmp))
        assert 12.0 < base["media"] < 18.0, base["media"]
        assert base["desviacion"] > 1.0, "alternar 10 y 20 es dispersion"

        # Una fila por zona, sensor y hora: el coste no crece con el tiempo.
        async with aiosqlite.connect(str(tmp)) as db:
            n_filas = (await (await db.execute(
                "SELECT COUNT(*) FROM linea_base")).fetchone())[0]
        assert n_filas == 2, f"400 medidas dejaron {n_filas} filas"

        # La ventana es MOVIL: un cambio real tiene que reflejarse. Se
        # simula envejeciendo la fila, porque esperar tres dias no es una
        # prueba. Tras dos vidas medias, lo viejo pesa un cuarto.
        viejo = (datetime.now() - timedelta(
            days=2 * config.VIDA_MEDIA_LINEA_BASE)).isoformat(timespec="seconds")
        async with aiosqlite.connect(str(tmp)) as db:
            await db.execute(
                "UPDATE linea_base SET actualizado=? WHERE zona='zona_3'",
                (viejo,),
            )
            await db.commit()
        movido = await actualizar_linea_base("zona_3", "camara", 14, 100.0,
                                             ruta=str(tmp))
        assert movido["media"] > 80.0, (
            f"tras dos vidas medias lo viejo debe pesar poco, y pesa: "
            f"{movido['media']:.1f}"
        )

        # Recien escrita, en cambio, una medida suelta casi no la mueve: eso
        # es lo que evita que un valor raro se lleve la linea base por
        # delante.
        estable = await actualizar_linea_base("zona_3", "camara", 14, 0.0,
                                              ruta=str(tmp))
        assert estable["media"] > movido["media"] * 0.9, (
            "una medida inmediata no debe tirar la linea base"
        )

        # Y las horas no se mezclan: la luz de las 6 no es la de mediodia.
        assert await leer_linea_base("zona_3", "camara", 6, ruta=str(tmp)) is None
        assert await leer_linea_base("zona_3", "microfono", 14, ruta=str(tmp)) is None

        tmp.unlink(missing_ok=True)
        print("persistencia.py OK")
        print(f"  {len(todos)} mensajes registrados y releidos")
        print(f"  filtro por conversation_id devuelve {len(filtrados)}")

    asyncio.run(_comprobar())
