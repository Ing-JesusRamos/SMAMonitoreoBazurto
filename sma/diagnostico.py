from sma import config

# --- Umbrales de la camara -------------------------------------------------
# Medidos sobre las cinco condiciones sintetizadas en
# `entorno_real._comprobar_indicadores_imagen()`, que imprime los numeros:
#
#   tapado   lum=  8.0  var= 0.82  nitidez=  13.34  recorte=0.00
#   noche    lum= 12.3  var=27.59  nitidez= 259.49  recorte=0.00
#   sol      lum=250.1  var=14.32  nitidez=  15.54  recorte=0.96
#   normal   lum=128.3  var=47.40  nitidez= 726.05  recorte=0.00
#   borrosa  lum=128.3  var=39.79  nitidez=   0.65  recorte=0.00
#
# Cada umbral va en el hueco mas ancho entre la averia y lo sano, no pegado
# a ninguno de los dos.

# Por debajo de esto la imagen esta oscura. Tapado 8.0 y noche 12.3 estan
# los DOS por debajo: este numero no distingue nada por si solo, y es a
# proposito.
LUMINANCIA_OSCURA = 30.0

# Y esto es lo que si los distingue. Tapado 0.82 contra noche 27.59: el
# hueco es de 34 veces, asi que el valor exacto no es critico. De noche hay
# variacion -luces, siluetas, movimiento-; un lente tapado es plano.
VARIANZA_PLANA = 5.0

# Fraccion de pixeles pegados al blanco. Sol 0.96 contra menos de 0.1 en
# todo lo demas.
RECORTE_SOBREEXPUESTO = 0.5

# Varianza del laplaciano. Normal 726 y noche 259 por arriba; borrosa 0.65
# por abajo. El umbral tiene que dejar la NOCHE del lado sano, porque de
# noche hay menos bordes y seria facil confundirla con un lente sucio.
NITIDEZ_MINIMA = 50.0

# Lecturas seguidas con la misma imagen exacta. Dos ya son imposibles en una
# camara viva: siempre cambia algo en el ultimo bit.
IDENTICOS_CONGELADA = 2.0

# --- Umbrales del microfono ------------------------------------------------
# Los bloques llegan cada 0.1 s, asi que un segundo sin ninguno son diez
# bloques perdidos: el flujo esta muerto, no es una pausa.
SEGUNDOS_SIN_AUDIO = 1.0

# Un microfono vivo nunca repite el valor exacto, porque siempre hay ruido
# en el ultimo decimal. Dos segundos clavado no es silencio: es el mismo
# bufer reenviado.
SEGUNDOS_AUDIO_CLAVADO = 2.0

# Un golpe seco satura un bloque y no significa nada. Lo que delata una
# ganancia mal puesta es quedarse pegado al tope.
SEGUNDOS_AUDIO_SATURADO = 2.0


def umbral_varianza(linea_base: dict[str, float] | None) -> float:
    if not linea_base or linea_base["n"] < config.MUESTRAS_MINIMAS_LINEA_BASE:
        return VARIANZA_PLANA

    aprendido = (
        linea_base["media"] - config.SIGMAS_LINEA_BASE * linea_base["desviacion"]
    )
    return max(VARIANZA_PLANA, aprendido)


def sintoma_camara(
    ind: dict[str, float], umbral_plana: float = VARIANZA_PLANA
) -> str | None:
    if not ind:
        return None  # sin numeros no hay sintoma; tampoco hay salud

    if ind["fotogramas_identicos"] >= IDENTICOS_CONGELADA:
        # Va primero porque invalida todo lo demas: si la imagen no se
        # actualiza, los otros cuatro numeros describen el pasado.
        return "la camara no actualiza: imagen congelada"

    if ind["recorte_alto"] > RECORTE_SOBREEXPUESTO:
        return "sobreexposicion: reubicar o poner visera"

    if ind["luminancia"] < LUMINANCIA_OSCURA:
        # `umbral_plana` lo endurece la linea base de la zona; nunca lo
        # afloja por debajo de `VARIANZA_PLANA`. Ver `umbral_varianza`.
        if ind["varianza_espacial"] < umbral_plana:
            return "lente cubierto u obstruido"
        # Oscuro pero con escena: es de noche. NO es una averia, y esta es
        # la linea que evita llamar al tecnico todas las noches.
        return None

    if ind["nitidez"] < NITIDEZ_MINIMA:
        return "limpiar o reenfocar el lente"

    return None


def sintoma_microfono(ind: dict[str, float]) -> str | None:
    if not ind:
        return None

    if ind["segundos_sin_bloques"] > SEGUNDOS_SIN_AUDIO:
        return "microfono desconectado: no llegan bloques de audio"

    if ind["segundos_clavado"] > SEGUNDOS_AUDIO_CLAVADO:
        return "microfono congelado o silenciado"

    if ind["segundos_saturado"] > SEGUNDOS_AUDIO_SATURADO:
        return "ganancia mal configurada: la entrada satura"

    return None


SINTOMAS = {"camara": sintoma_camara, "microfono": sintoma_microfono}


class Antirrebote:
    def __init__(self) -> None:
        self.sintoma: str | None = None
        self.seguidas = 0

    def observar(
        self, sintoma: str | None, hay_numeros: bool
    ) -> tuple[str, str | None]:
        if not hay_numeros:
            self.sintoma = None
            self.seguidas = 0
            return "DESCONOCIDO", "sin indicadores del sensor"

        if sintoma is None:
            self.sintoma = None
            self.seguidas = 0
            return "OK", None

        if sintoma == self.sintoma:
            self.seguidas += 1
        else:
            self.sintoma = sintoma
            self.seguidas = 1

        if self.seguidas >= config.LECTURAS_PARA_AVERIA:
            return "AVERIADO", sintoma
        return "DEGRADADO", sintoma


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.diagnostico`.
    # No necesita camara, microfono ni base de datos: todo esto es logica.

    # Los mismos numeros que mide `entorno_real` sobre las cinco condiciones
    # sintetizadas. Si esos cambian, estos asserts avisan.
    TAPADO = {"luminancia": 8.0, "varianza_espacial": 0.82, "nitidez": 13.34,
              "recorte_alto": 0.0, "fotogramas_identicos": 0.0}
    NOCHE = {"luminancia": 12.3, "varianza_espacial": 27.59, "nitidez": 259.49,
             "recorte_alto": 0.0, "fotogramas_identicos": 0.0}
    SOL = {"luminancia": 250.1, "varianza_espacial": 14.32, "nitidez": 15.54,
           "recorte_alto": 0.96, "fotogramas_identicos": 0.0}
    NORMAL = {"luminancia": 128.3, "varianza_espacial": 47.40, "nitidez": 726.05,
              "recorte_alto": 0.0, "fotogramas_identicos": 0.0}
    BORROSA = {"luminancia": 128.3, "varianza_espacial": 39.79, "nitidez": 0.65,
               "recorte_alto": 0.0, "fotogramas_identicos": 0.0}

    assert sintoma_camara(TAPADO) == "lente cubierto u obstruido"
    assert sintoma_camara(SOL) == "sobreexposicion: reubicar o poner visera"
    assert sintoma_camara(BORROSA) == "limpiar o reenfocar el lente"
    assert sintoma_camara(NORMAL) is None

    # La fila que separa un diagnostico de un umbral ingenuo.
    assert sintoma_camara(NOCHE) is None, (
        "de noche la imagen esta oscura y NO es una averia; si esto falla, el "
        "sistema llama al tecnico todas las noches"
    )

    # La camara congelada gana a todo lo demas, porque invalida el resto de
    # los numeros: describen el pasado.
    assert sintoma_camara({**NORMAL, "fotogramas_identicos": 2.0}) == (
        "la camara no actualiza: imagen congelada"
    )
    assert sintoma_camara({**TAPADO, "fotogramas_identicos": 3.0}) == (
        "la camara no actualiza: imagen congelada"
    )
    # Un fotograma repetido NO es suficiente: a 30 fps dos lecturas muy
    # seguidas pueden traer legitimamente el mismo.
    assert sintoma_camara({**NORMAL, "fotogramas_identicos": 1.0}) is None

    # Y el orden importa de verdad: un lente tapado tiene la nitidez tan baja
    # (13.34) como para pasar por lente sucio si se comprobara antes.
    assert TAPADO["nitidez"] < NITIDEZ_MINIMA, "el riesgo del orden es real"
    assert SOL["nitidez"] < NITIDEZ_MINIMA, "el sol tambien baja la nitidez"

    # --- Microfono ---
    VIVO = {"segundos_sin_bloques": 0.05, "segundos_clavado": 0.05,
            "segundos_saturado": 0.0}
    assert sintoma_microfono(VIVO) is None
    assert sintoma_microfono({**VIVO, "segundos_sin_bloques": 30.0}) == (
        "microfono desconectado: no llegan bloques de audio"
    )
    assert sintoma_microfono({**VIVO, "segundos_clavado": 30.0}) == (
        "microfono congelado o silenciado"
    )
    assert sintoma_microfono({**VIVO, "segundos_saturado": 5.0}) == (
        "ganancia mal configurada: la entrada satura"
    )
    # Desenchufado gana a congelado: un flujo muerto deja el valor clavado
    # por definicion, y el tecnico tiene que buscar un cable, no un ajuste.
    assert sintoma_microfono(
        {"segundos_sin_bloques": 30.0, "segundos_clavado": 30.0,
         "segundos_saturado": 0.0}
    ) == "microfono desconectado: no llegan bloques de audio"

    # --- El antirrebote ---
    # Lo que pide el criterio de aceptacion de la pieza 5.
    N = config.LECTURAS_PARA_AVERIA

    # Una mano cruzando: una sola lectura tapada, y vuelta a la normalidad.
    # No puede acabar en AVERIADO ni abrir un ticket.
    ar = Antirrebote()
    salud, _ = ar.observar(sintoma_camara(TAPADO), True)
    assert salud == "DEGRADADO", salud
    salud, sintoma = ar.observar(sintoma_camara(NORMAL), True)
    assert (salud, sintoma) == ("OK", None), (salud, sintoma)

    # El lente tapado de verdad: N lecturas seguidas.
    ar = Antirrebote()
    for i in range(1, N):
        salud, _ = ar.observar(sintoma_camara(TAPADO), True)
        assert salud == "DEGRADADO", f"lectura {i} no deberia ser averia todavia"
    salud, sintoma = ar.observar(sintoma_camara(TAPADO), True)
    assert (salud, sintoma) == ("AVERIADO", "lente cubierto u obstruido")

    # Y sigue averiado mientras siga tapado.
    assert ar.observar(sintoma_camara(TAPADO), True)[0] == "AVERIADO"

    # De noche, por muchas lecturas que pasen, no hay averia.
    ar = Antirrebote()
    for _ in range(N + 5):
        assert ar.observar(sintoma_camara(NOCHE), True) == ("OK", None)

    # Dos sintomas alternandose no son una averia confirmada: es una lectura
    # inestable, y el contador se reinicia.
    ar = Antirrebote()
    for _ in range(N + 3):
        assert ar.observar(sintoma_camara(TAPADO), True)[0] == "DEGRADADO"
        assert ar.observar(sintoma_camara(SOL), True)[0] == "DEGRADADO"

    # Sin numeros, DESCONOCIDO. No OK: un agente que no sabe nada de su
    # sensor no puede declararse sano.
    ar = Antirrebote()
    salud, sintoma = ar.observar(sintoma_camara({}), False)
    assert salud == "DESCONOCIDO" and sintoma == "sin indicadores del sensor"

    # --- La linea base aprendida, y la regla dura de D9 ---
    N_OK = config.MUESTRAS_MINIMAS_LINEA_BASE

    # Sin historia, la constante.
    assert umbral_varianza(None) == VARIANZA_PLANA
    assert umbral_varianza({"n": 4, "media": 30.0, "desviacion": 5.0}) == (
        VARIANZA_PLANA
    ), "cuatro lecturas no describen una zona, describen cuatro segundos"

    # Zona con escena rica: lo aprendido ENDURECE el umbral, y entonces se
    # detecta un lente medio tapado que la constante habria dejado pasar.
    rica = {"n": N_OK, "media": 30.0, "desviacion": 5.0}
    u_rica = umbral_varianza(rica)
    assert u_rica == 15.0, u_rica
    medio_tapado = {**NORMAL, "luminancia": 10.0, "varianza_espacial": 9.0}
    assert sintoma_camara(medio_tapado, VARIANZA_PLANA) is None, (
        "con el umbral fijo, una varianza de 9 pasa por buena"
    )
    assert sintoma_camara(medio_tapado, u_rica) == "lente cubierto u obstruido", (
        "con el umbral aprendido tiene que detectarse"
    )

    # LA REGLA DURA. Zona de escena plana: lo aprendido daria un umbral por
    # debajo de la constante, o negativo. Si se usara, el sistema habria
    # aprendido que la ceguera es normal ahi y un lente tapado dejaria de
    # detectarse para siempre.
    plana = {"n": N_OK, "media": 3.0, "desviacion": 1.0}
    assert 3.0 - config.SIGMAS_LINEA_BASE * 1.0 < VARIANZA_PLANA, (
        "el caso que la regla tiene que evitar debe ser real"
    )
    assert umbral_varianza(plana) == VARIANZA_PLANA, (
        "la adaptacion NUNCA puede bajar el umbral: seria silenciar la alarma"
    )
    # Y con ese umbral el lente tapado se sigue detectando.
    assert sintoma_camara(TAPADO, umbral_varianza(plana)) == (
        "lente cubierto u obstruido"
    )

    # Hasta el caso absurdo: una zona que lleva dias tapada no puede
    # convencer al sistema de que estar ciego es su normal.
    ciega = {"n": 100000, "media": 0.5, "desviacion": 0.05}
    assert umbral_varianza(ciega) == VARIANZA_PLANA
    assert sintoma_camara(TAPADO, umbral_varianza(ciega)) is not None, (
        "ni con cien mil muestras puede el sistema aprender a ignorar un "
        "lente tapado"
    )

    print("sma/diagnostico.py OK")
    print(f"  antirrebote: {N} lecturas seguidas para declarar averia")
    print("  tapado -> averia | noche -> nada | mano de paso -> DEGRADADO y vuelta")
