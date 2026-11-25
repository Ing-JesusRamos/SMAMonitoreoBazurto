# Provoca el caso de la correccion C-20: un reintento de algo que ya no es
# cierto. Arranca main.py --canal-caido con el gas peligroso presente SOLO en
# el primer ciclo de medicion: la alerta de gas falla por el megafono
# averiado, el gas desaparece, y cuando el supervisor ordena reintentar, el
# coordinador tiene que negarse en vez de repetir la alarma.

import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path[:] = [str(RAIZ)] + [d for d in sys.path if Path(d or '.').resolve() != RAIZ / 'tests']
os.chdir(RAIZ)

import spade  # noqa: E402

import main  # noqa: E402
from sma.entorno import MercadoBazurto  # noqa: E402

# Cada ciclo el sensor de aire pregunta por las dos zonas: dos llamadas.
LLAMADAS_CON_GAS = 2
llamadas = 0


def gas_solo_al_principio(self, idZona):
    global llamadas
    llamadas += 1
    return llamadas <= LLAMADAS_CON_GAS


# Guarda obligatoria: el servidor XMPP embebido lanza procesos hijos que
# vuelven a importar este archivo.
if __name__ == "__main__":
    MercadoBazurto.evaluarGasPeligroso = gas_solo_al_principio
    sys.argv = ["main.py", "--canal-caido"]
    spade.run(main.main(), embedded_xmpp_server=True)
