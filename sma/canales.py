from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from sma import persistencia


@dataclass
class Emision:
    canal: str
    destino: str
    texto: str
    radicado: str
    timestamp: str


class Canal(ABC):
    nombre = "canal"
    prefijo = "GEN"

    def __init__(self) -> None:
        self.enviados: list[Emision] = []

    @abstractmethod
    def _entregar(self, destino: str, texto: str) -> bool:
        pass
    def emitir(self, destino: str, texto: str, tipo: str | None = None) -> str | None:
        if not texto.strip():
            raise ValueError("no se puede emitir un aviso vacio")

        if not self._entregar(destino, texto):
            self._anotar(destino, texto, tipo, None)
            return None

        radicado = f"{self.prefijo}-{len(self.enviados) + 1:04d}"
        self.enviados.append(
            Emision(
                canal=self.nombre,
                destino=destino,
                texto=texto,
                radicado=radicado,
                timestamp=datetime.now().isoformat(timespec="seconds"),
            )
        )
        self._anotar(destino, texto, tipo, radicado)
        return radicado

    def _anotar(
        self, destino: str, texto: str, tipo: str | None, radicado: str | None
    ) -> None:
        try:
            persistencia.registrar_emision(self.nombre, destino, texto, tipo, radicado)
        except Exception as e:  # noqa: BLE001
            print(
                f"   [canal {self.nombre}] AVISO EMITIDO SIN REGISTRAR"
                f" ({type(e).__name__}: {e})"
            )


def _enmarcar(titulo: str, texto: str) -> None:
    print(f"\n   +--- {titulo} ---")
    for linea in texto.splitlines():
        print(f"   | {linea}")
    print("   +" + "-" * 52 + "\n")


class Megafono(Canal):
    nombre = "comunidad"
    prefijo = "MEG"

    def __init__(self, mercado) -> None:
        super().__init__()
        self.mercado = mercado

    def _entregar(self, destino: str, texto: str) -> bool:
        # Aqui `destino` es el id de la zona, porque hay un megafono por zona.
        return self.mercado.difundirAvisoComunidad(destino, texto)


class CanalAutoridades(Canal):
    nombre = "autoridad"
    prefijo = "OF"

    def _entregar(self, destino: str, texto: str) -> bool:
        _enmarcar(f"OFICIO A AUTORIDAD AMBIENTAL - {destino}", texto)
        return True


class CanalMantenimiento(Canal):
    nombre = "mantenimiento"
    prefijo = "TCK"

    def _entregar(self, destino: str, texto: str) -> bool:
        _enmarcar(f"TICKET DE MANTENIMIENTO - {destino}", texto)
        return True


class CanalCaido(Canal):
    nombre = "caido"
    prefijo = "NUL"

    def _entregar(self, destino: str, texto: str) -> bool:
        print(f"   [canal {self.nombre}] entrega RECHAZADA hacia {destino}")
        return False


def canales_por_defecto(mercado) -> dict[str, Canal]:
    return {
        "comunidad": Megafono(mercado),
        "autoridad": CanalAutoridades(),
        "mantenimiento": CanalMantenimiento(),
    }


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.canales`.
    import asyncio
    import sqlite3
    import tempfile
    from contextlib import closing
    from pathlib import Path

    from sma import config
    from sma.entorno import MercadoBazurto

    # Emitir ahora escribe en la base, asi que la comprobacion trabaja sobre
    # una temporal para no ensuciar la de verdad.
    _tmp = Path(tempfile.gettempdir()) / "bazurto_canales_test.db"
    _tmp.unlink(missing_ok=True)
    config.RUTA_BD = str(_tmp)
    asyncio.run(persistencia.iniciar(str(_tmp)))

    mercado = MercadoBazurto(semilla=3)
    canales = canales_por_defecto(mercado)
    assert set(canales) == {"comunidad", "autoridad", "mantenimiento"}

    # Un canal que entrega devuelve radicado y deja rastro.
    r1 = canales["autoridad"].emitir("EPA Cartagena", "Desborde en zona_3.")
    assert r1 == "OF-0001", r1
    r2 = canales["autoridad"].emitir("EPA Cartagena", "Desborde en zona_5.")
    assert r2 == "OF-0002", "el radicado debe ser correlativo"
    assert len(canales["autoridad"].enviados) == 2
    assert canales["autoridad"].enviados[0].timestamp, "la traza lleva marca de tiempo"

    # El megafono pasa por el entorno, que es quien valida la zona.
    assert canales["comunidad"].emitir("zona_3", "Use los contenedores.") == "MEG-0001"
    try:
        canales["comunidad"].emitir("zona_99", "Hola.")
    except KeyError:
        pass
    else:
        raise AssertionError("una zona inexistente debio fallar ruidosamente")

    # Un canal caido devuelve None y no deja rastro: no se aviso a nadie.
    caido = CanalCaido()
    assert caido.emitir("quien sea", "texto") is None
    assert caido.enviados == [], "una entrega fallida no debe figurar como enviada"

    # Un aviso vacio es un error de programacion, no un aviso.
    try:
        canales["mantenimiento"].emitir("tecnico", "   ")
    except ValueError:
        pass
    else:
        raise AssertionError("un aviso vacio debio lanzar ValueError")

    # Y lo que el aviso vacio NO debe hacer es dejar fila: es un error de
    # programacion, no un aviso que se intento dar.
    with closing(sqlite3.connect(str(_tmp))) as db:
        emisiones = list(
            db.execute(
                "SELECT canal, destino, tipo, radicado, entregado FROM emision"
                " ORDER BY id_emision"
            )
        )

    assert len(emisiones) == 4, emisiones
    assert emisiones[0] == ("autoridad", "EPA Cartagena", None, "OF-0001", 1)
    assert emisiones[2] == ("comunidad", "zona_3", None, "MEG-0001", 1)

    # La fila que antes no existia: el canal caido no entrego, y queda
    # constancia de que NO entrego. Sin radicado y con entregado=0.
    assert emisiones[3] == ("caido", "quien sea", None, None, 0), emisiones[3]

    # La zona inexistente lanzo KeyError dentro de `_entregar`, antes de
    # llegar a registrar nada: un fallo de programacion no es una emision.
    assert [e[0] for e in emisiones].count("comunidad") == 1

    # `tipo` llega hasta la tabla, que es lo que permite comprobar por
    # consulta que un reintento de gas no salio como residuos.
    assert canales["autoridad"].emitir("EPA", "Fuga.", "gas") == "OF-0003"
    with closing(sqlite3.connect(str(_tmp))) as db:
        ultima = db.execute(
            "SELECT tipo, entregado FROM emision ORDER BY id_emision DESC LIMIT 1"
        ).fetchone()
    assert ultima == ("gas", 1), ultima

    _tmp.unlink(missing_ok=True)
    print("sma/canales.py OK")
    print(f"  {len(emisiones)} emisiones registradas, una de ellas sin entregar")
