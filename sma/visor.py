import asyncio
import sys
from collections import Counter

from sma import persistencia

SALIDA = "diagrama_ejecutado.md"

# Cuantas conversaciones se detallan, de la mas larga a la mas corta. Una
# corrida genera decenas y las interesantes son siempre las largas.
TOPE_CONVERSACIONES = 6


def _corto(jid: str) -> str:
    return jid.split("@")[0]


def _clave(m: dict) -> tuple:
    return (m["emisor"], m["receptor"], m["performativa"], m["conversation_id"])


def _evento(m: dict, orden: int, entregado: bool, huerfano: bool = False) -> dict:
    ev = {
        "orden": m.get("id_mensaje", orden),
        "timestamp": m["timestamp"],
        "emisor": _corto(m["emisor"]),
        "receptor": _corto(m["receptor"]),
        "performativa": m["performativa"],
        "protocolo": m["protocolo"],
        "conversacion": m["conversation_id"],
        "entregado": entregado,
    }
    if huerfano:
        ev["huerfano"] = True
    return ev


def emparejar(mensajes: list[dict]) -> list[dict]:
    eventos: list[dict] = []
    # Posicion de los eventos que aun esperan su RECIBIDO, por clave.
    pendientes: dict[tuple, list[int]] = {}

    # Primera pasada: todos los ENVIADO, en principio sin entregar.
    for i, m in enumerate(mensajes):
        if m["direccion"] != "ENVIADO":
            continue
        pendientes.setdefault(_clave(m), []).append(len(eventos))
        eventos.append(_evento(m, i, entregado=False))

    # Segunda pasada: cada RECIBIDO confirma el ENVIADO que le corresponda,
    # sin importar cual de los dos se guardo antes.
    for i, m in enumerate(mensajes):
        if m["direccion"] != "RECIBIDO":
            continue
        indices = pendientes.get(_clave(m))
        if indices:
            eventos[indices.pop(0)]["entregado"] = True
        else:
            # Un RECIBIDO sin ENVIADO. Aqui ya no puede ser por el orden de
            # escritura, asi que es un dato que hay que mostrar, no esconder.
            eventos.append(_evento(m, i, entregado=True, huerfano=True))

    eventos.sort(key=lambda e: e["orden"])
    return eventos


def generar_mermaid(eventos: list[dict], titulo: str = "") -> str:
    if not eventos:
        return "sequenceDiagram\n    Note over Sistema: sin mensajes"

    lineas = ["sequenceDiagram", "    autonumber"]
    if titulo:
        lineas.insert(1, f"    title {titulo}")

    # Los participantes se declaran en el orden en que aparecen por primera
    # vez, para que el diagrama se lea de izquierda a derecha segun entraron
    # en la conversacion.
    vistos: list[str] = []
    for e in eventos:
        for quien in (e["emisor"], e["receptor"]):
            if quien not in vistos:
                vistos.append(quien)
    lineas += [f"    participant {p}" for p in vistos]

    for e in eventos:
        etiqueta = e["performativa"].upper()
        if e["protocolo"]:
            etiqueta += f" [{e['protocolo']}]"
        if e.get("huerfano"):
            etiqueta += " (recibido sin registro de envio)"
        # Flecha entera si llego, discontinua con cruz si no.
        flecha = "->>" if e["entregado"] else "--x"
        lineas.append(f"    {e['emisor']}{flecha}{e['receptor']}: {etiqueta}")
        if not e["entregado"]:
            lineas.append(f"    Note over {e['receptor']}: no consta recepcion")

    return "\n".join(lineas)


def vista_terminal(eventos: list[dict]) -> str:
    if not eventos:
        return "  (sin mensajes)"
    filas = []
    for e in eventos:
        marca = " " if e["entregado"] else "!"
        flujo = f"{e['emisor']} -> {e['receptor']}"
        filas.append(
            f"  {marca} {e['timestamp'][11:]}  {flujo:<34} "
            f"{e['performativa'].upper():<16} {e['protocolo'] or '-':<18} "
            f"{e['conversacion'] or '-'}"
        )
    return "\n".join(filas)


def _por_conversacion(eventos: list[dict]) -> dict[str, list[dict]]:
    grupos: dict[str, list[dict]] = {}
    for e in eventos:
        grupos.setdefault(e["conversacion"] or "(sin conversacion)", []).append(e)
    return grupos


def componer_documento(eventos: list[dict]) -> str:
    perdidos = [e for e in eventos if not e["entregado"]]
    grupos = _por_conversacion(eventos)
    conteo = Counter(e["performativa"] for e in eventos)

    partes = [
        "# Diagrama de secuencia EJECUTADO",
        "",
        "Generado por `sma/visor.py` desde la tabla `mensaje_acl`. Es lo que "
        "los agentes se dijeron de verdad en la ultima corrida, con la misma "
        "notacion que los diagramas del diseno.",
        "",
        f"- Mensajes: **{len(eventos)}**",
        f"- Conversaciones: **{len(grupos)}**",
        f"- Sin constancia de recepcion: **{len(perdidos)}**",
        "",
        "| Performativa | Veces |",
        "| :--- | ---: |",
    ]
    partes += [f"| {p.upper()} | {n} |" for p, n in conteo.most_common()]

    partes += [
        "",
        "## Vista global",
        "",
        "```mermaid",
        generar_mermaid(eventos, "Corrida completa"),
        "```",
        "",
    ]

    mayores = sorted(grupos.items(), key=lambda kv: len(kv[1]), reverse=True)
    partes.append(f"## Conversaciones mas largas (top {TOPE_CONVERSACIONES})")
    partes.append("")
    for nombre, grupo in mayores[:TOPE_CONVERSACIONES]:
        partes += [
            f"### `{nombre}` - {len(grupo)} mensajes",
            "",
            "```mermaid",
            generar_mermaid(grupo, nombre),
            "```",
            "",
        ]
    return "\n".join(partes)


async def generar_desde_bd(
    conversacion: str | None = None, desde: str | None = None
) -> list[dict]:
    mensajes = await persistencia.listar(conversacion)
    if desde:
        mensajes = [m for m in mensajes if m["timestamp"] >= desde]
    if not mensajes:
        return []

    eventos = emparejar(mensajes)
    with open(SALIDA, "w", encoding="utf-8") as f:
        f.write(componer_documento(eventos))
    return eventos


async def _principal(conversacion: str | None) -> None:
    eventos = await generar_desde_bd(conversacion)
    if not eventos:
        print("La tabla mensaje_acl esta vacia. Ejecuta main.py primero.")
        return

    mensajes = await persistencia.listar(conversacion)
    print(f"\n--- Traza ACL: {len(mensajes)} filas -> {len(eventos)} mensajes ---")
    print("    '!' marca un mensaje enviado del que no consta recepcion.\n")
    print(vista_terminal(eventos))
    print(f"\nDiagramas escritos en {SALIDA}")


if __name__ == "__main__":
    # Dos formas de usarlo:
    #   python -m sma.visor            dibuja la traza que haya en la base
    #   python -m sma.visor <conv_id>  solo esa conversacion
    #   python -m sma.visor --test     comprueba el modulo sin base de datos
    filtro = sys.argv[1] if len(sys.argv) > 1 else None

    if filtro == "--test":
        # Traza de mentira, escrita a mano para probar el emparejado.
        crudo = [
            {"timestamp": "2026-11-17T10:00:00", "direccion": "ENVIADO",
             "performativa": "inform", "emisor": "sensor_aire@localhost",
             "receptor": "coordinador@localhost", "protocolo": None,
             "conversation_id": "c1"},
            {"timestamp": "2026-11-17T10:00:00", "direccion": "RECIBIDO",
             "performativa": "inform", "emisor": "sensor_aire@localhost",
             "receptor": "coordinador@localhost", "protocolo": None,
             "conversation_id": "c1"},
            # Este se envio y nadie lo anoto como recibido: esta perdido.
            {"timestamp": "2026-11-17T10:00:05", "direccion": "ENVIADO",
             "performativa": "request", "emisor": "coordinador@localhost",
             "receptor": "alertas@localhost", "protocolo": "fipa-request",
             "conversation_id": "c2"},
            # Y en este par el receptor gano la carrera y escribio ANTES que
            # el emisor. Es el caso que motivo las dos pasadas, y esta aqui
            # para que nadie vuelva a simplificarlo sin que salte la prueba.
            {"timestamp": "2026-11-17T10:00:09", "direccion": "RECIBIDO",
             "performativa": "confirm", "emisor": "alertas@localhost",
             "receptor": "supervisor@localhost", "protocolo": "fipa-query",
             "conversation_id": "c3"},
            {"timestamp": "2026-11-17T10:00:08", "direccion": "ENVIADO",
             "performativa": "confirm", "emisor": "alertas@localhost",
             "receptor": "supervisor@localhost", "protocolo": "fipa-query",
             "conversation_id": "c3"},
        ]
        ev = emparejar(crudo)
        assert len(ev) == 3, f"dos filas de un mismo mensaje son un evento: {len(ev)}"
        assert ev[0]["entregado"] is True
        assert ev[1]["entregado"] is False, "un ENVIADO sin RECIBIDO esta perdido"
        assert ev[0]["emisor"] == "sensor_aire", "el JID debe quedar sin @host"

        assert ev[2]["entregado"] is True, "el emparejado no debe depender del orden"
        assert not any(e.get("huerfano") for e in ev), (
            "no debe quedar ningun RECIBIDO sin su ENVIADO"
        )

        mmd = generar_mermaid(ev)
        assert mmd.startswith("sequenceDiagram")
        assert mmd.count("participant ") == 4, "cuatro participantes distintos"
        assert "sensor_aire->>coordinador: INFORM" in mmd, mmd
        assert "coordinador--xalertas: REQUEST [fipa-request]" in mmd, mmd
        assert "no consta recepcion" in mmd, "el perdido debe quedar anotado"
        # Un mensaje espontaneo no debe inventarse un protocolo.
        assert "INFORM [" not in mmd, "el INFORM espontaneo va sin protocolo"

        doc = componer_documento(ev)
        assert "Sin constancia de recepcion: **1**" in doc
        assert doc.count("```mermaid") == 4, "global + una por conversacion"

        assert emparejar([]) == []
        assert "sin mensajes" in generar_mermaid([])

        print("sma/visor.py OK")
    else:
        asyncio.run(_principal(filtro))
