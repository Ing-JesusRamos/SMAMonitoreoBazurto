# --- Cuando una lectura se considera anomala (lo usan los sensores) ---
UMBRAL_LLENADO = 85.0           # % de llenado a partir del cual el contenedor esta saturado
UMBRAL_GASES = 600.0            # ppm a partir de los cuales la lectura es anomala
UMBRAL_PERSISTENCIA = 30        # min por encima del limite antes de dar la voz de alarma
VENTANA_AUMENTO_PROGRESIVO = 3  # lecturas consecutivas en subida que cuentan como tendencia

# --- Coordinacion y alertas ---
UMBRAL_RIESGO_ALERTA = 0.75     # riesgo minimo para que el coordinador pida una alerta
VENTANA_ALERTA_DUPLICADA = 30   # min durante los que la misma alerta se rechaza por repetida

# --- Ritmos del sistema ---
REPLY_BY_SUPERVISION = 10.0     # s que el supervisor espera antes de dar a un agente por caido
PERIODO_MONITOREO = 60.0        # s entre lectura y lectura de cada sensor
PERIODO_SUPERVISION = 300.0     # s entre rondas de supervision

# Tras un fallo, un comportamiento espera antes de reintentar, y esa espera
# se DUPLICA en cada fallo seguido hasta este techo. El motivo esta en
# `ComportamientoBazurto._espera_tras_fallo`; el valor es el periodo de
# supervision y no un numero nuevo, porque no tiene sentido que un
# comportamiento averiado reintente mas a menudo que la ronda que lo
# vigila: pasado ese punto, quien tiene que actuar es el supervisor.
TECHO_ESPERA_FALLO = PERIODO_SUPERVISION

# Veces que el supervisor ordena reintentar un mismo aviso antes de darse
# por vencido. Sin techo, cada ronda ordenaba otro reintento mientras la
# comunidad no confirmara: una corrida real llego a enviar nueve y luego
# siete correos a la autoridad por el mismo evento. Agotado el techo se
# registra una incidencia ESCALAMIENTO_AGOTADO y se deja de insistir,
# porque a partir de ahi el problema ya no es que no se haya avisado.
MAX_REINTENTOS_ESCALAMIENTO = 3

# --- Autodiagnostico de los sensores ---
# Cada cuanto mira un agente los indicadores de su propio sensor. Es mucho
# mas rapido que el periodo de medicion a proposito: el criterio de la
# pieza 5 pide detectar un lente tapado en unos 3 s, y con el periodo de
# medicion -decenas de segundos- un evento de 3 s no se veria nunca.
# Costar no cuesta: los ocho indicadores salen de una captura que tarda
# unos 30 ms.
PERIODO_DIAGNOSTICO = 1.0

# Lecturas SEGUIDAS del mismo sintoma antes de declarar AVERIADO. Es el
# antirrebote de un pulsador, y hace falta por lo mismo: una mano cruzando
# delante del lente baja la luminancia medio segundo, y sin antirrebote eso
# abriria un ticket. Con 3 lecturas a 1 s, un lente tapado se declara en
# unos 3 s y una mano de paso no llega nunca a declararse.
LECTURAS_PARA_AVERIA = 3

# --- Linea base aprendida (D6 y D9) ---
# Cada cuanto se olvida la mitad de lo aprendido. Es la constante que
# sustituye a las que habia que remedir en cada equipo, y la diferencia
# importa: `SILENCIO_DBFS` describe COMO SUENA ESTE SITIO y hay que
# remedirla al cambiar de maquina o de zona; esta describe CUAN RAPIDO
# adaptarse, y es portatil. La mejora no es "cero configuracion", es que la
# configuracion deja de ser local.
VIDA_MEDIA_LINEA_BASE = 3.0  # dias

# Peso minimo de una medida nueva. Sin suelo, dos lecturas en el mismo
# segundo darian peso cero -no ha pasado tiempo, no se ha olvidado nada- y
# la linea base no avanzaria nunca.
PESO_MINIMO_LINEA_BASE = 0.01

# Muestras antes de fiarse de lo aprendido. Con menos, el umbral sigue
# siendo la constante: una linea base de cuatro lecturas no describe una
# zona, describe los ultimos cuatro segundos.
MUESTRAS_MINIMAS_LINEA_BASE = 30

# Desviaciones por debajo de la media que todavia se consideran normales.
# Con 3, algo tiene que salirse mucho de lo habitual de SU zona para contar
# como anomalia.
SIGMAS_LINEA_BASE = 3.0

# Cuanto tiene que moverse un umbral aprendido para que el sensor lo
# declare. Sin este minimo declararia cada ciclo, porque la media movil
# cambia siempre en el ultimo decimal, y la tabla de estados se llenaria de
# recalibraciones que no cambian nada.
CAMBIO_UMBRAL_DECLARABLE = 0.5

# --- Que agente cumple cada rol MAS-ML ---
# El diagrama de clases declara el arco `control` entre ROLES, no entre
# instancias de agente: va del rol Supervisor al rol
# MonitorCondicionesAmbientales, y ese rol lo cumplen LOS DOS sensores. El
# supervisor tenia su lista de vigilados escrita a mano con un solo sensor,
# y ese era el defecto B.
#
# Esta tabla existe porque SPADE no tiene paginas amarillas: JADE las tiene
# -el Directory Facilitator-, pero SPADE 4.1.4 no, asi que un agente no
# puede preguntar en marcha quien cumple un rol. La alternativa seria
# volver a escribir la lista a mano en el supervisor, que es justo lo que
# produjo el defecto. Aqui al menos esta en un sitio, nombrada por el rol
# del modelo, y se ve de un golpe si falta alguien.
AGENTES_POR_ROL: dict[str, tuple[str, ...]] = {
    "MonitorCondicionesAmbientales": ("sensor_aire", "sensor_residuos"),
    "Coordinador": ("coordinador",),
    "EmisorAlertas": ("alertas",),
    "Supervisor": ("supervisor",),
}

# Los roles sobre los que el rol Supervisor tiene el arco `control`.
ROLES_SUPERVISADOS: tuple[str, ...] = (
    "Coordinador",
    "EmisorAlertas",
    "MonitorCondicionesAmbientales",
)

# --- Pesos de la formula de riesgo ---
# El coordinador no decide con un solo dato: combina los tres sintomas en un
# numero entre 0 y 1. La formula es
#
#   riesgo = min(1, 0.40*llenado + 0.35*gases + 0.25*persistencia + 0.05 si va en subida)
#
# Los tres primeros son los sintomas normalizados a 0..1, y el ultimo es un
# pequeno recargo por tendencia: algo que empeora preocupa mas que algo
# estable en el mismo nivel.
PESO_LLENADO = 0.40
PESO_GASES = 0.35
PESO_PERSISTENCIA = 0.25
BONUS_AUMENTO_PROGRESIVO = 0.05
GASES_SATURACION = 1000.0       # ppm que ya cuentan como 1.0 (el maximo) en la formula
PERSISTENCIA_SATURACION = 60    # min que ya cuentan como 1.0 en la formula

# Etiqueta legible del riesgo: <0.40 BAJO | 0.40-0.74 MEDIO | >=0.75 ALTO
CORTE_MEDIO = 0.40
CORTE_ALTO = 0.75

# --- Vocabulario compartido ---
# Todos los mensajes declaran esta "ontologia". En FIPA es la forma de decir
# "estamos hablando del mismo dominio": un agente que reciba un mensaje con
# otra ontologia sabe que no es asunto suyo.
ONTOLOGIA = "AmbientalBazurto"

# --- Gas peligroso ---
# Un pico de gas no es una fuga. Para que cuente como emergencia, la
# concentracion tiene que mantenerse alta varios segundos seguidos. Sin esa
# condicion, un portazo o una lectura suelta sacarian a la gente del mercado.
UMBRAL_GAS_PELIGROSO = 900.0
SEGUNDOS_GAS_SOSTENIDO = 3.0

# --- Confirmacion de limpieza ---
# Segundos que una zona debe mantenerse limpia antes de dar la limpieza por
# buena y lanzar el mensaje de agradecimiento por los altavoces.
#
# Es la misma idea que SEGUNDOS_GAS_SOSTENIDO, pero aplicada a la transicion
# contraria, y existe porque equivocarse en un sentido no cuesta lo mismo que
# en el otro:
#
#   falso "lleno"  -> un correo de mas a la autoridad. Molesto y poco mas.
#   falso "vacio"  -> los altavoces agradecen en publico una limpieza que no
#                     ocurrio, con el contenedor rebosando delante de todos.
#                     Eso destruye la credibilidad del sistema.
#
# Por eso la limpieza exige mas evidencia que el llenado: un parpadeo del
# clasificador por un reflejo o un cambio de luz ya no la dispara.
#
# Bajado de 10 a 5 tras probarlo con hardware: 10 s se hacian largos en la
# demostracion y el clasificador ya era estable mucho antes. 5 s siguen
# siendo mas del doble del periodo de lectura, que es lo que importa para
# no disparar con un solo fotograma dudoso.
SEGUNDOS_LIMPIEZA_CONFIRMADA = 5.0

# --- A quien se avisa (personas, no agentes) ---
# Aqui van nombres, no direcciones. La direccion real -correo, telefono,
# endpoint- es asunto del canal correspondiente en `canales.py`; al agente
# solo le concierne a que tipo de destinatario esta oficiando.
DESTINO_AUTORIDAD = "EPA Cartagena / Operador de aseo"
DESTINO_MANTENIMIENTO = "Soporte tecnico SMAMonitoreoBazurto"

# --- Plataforma de mensajeria ---
# Los agentes hablan por XMPP (el protocolo de Jabber). En desarrollo se
# levanta un servidor embebido en el propio proceso. Para repartir los agentes
# en varias maquinas basta apuntar HOST a un servidor XMPP real: el codigo de
# los agentes no cambia.
HOST = "localhost"
PASSWORD_AGENTES = "bazurto_dev"   # solo desarrollo local; en produccion iria en el .env


def jid(nombre: str) -> str:
    return f"{nombre}@{HOST}"


# --- Donde se guarda el registro de mensajes ---
RUTA_BD = "bazurto_sma.db"
