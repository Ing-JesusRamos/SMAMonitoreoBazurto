import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
import sounddevice as sd

from sma import config
from sma.entorno import MercadoBazurto, Zona, _acotar
from sma.vision import ClasificadorContenedor

# --- Calibracion del microfono -------------------------------------------
# dBFS significa decibelios respecto al maximo que admite la tarjeta: son
# valores negativos, y 0 seria saturacion. Estos dos extremos se traducen al
# rango de ppm que el resto del sistema ya maneja (300..1200).
#
# No son valores a ojo: se midieron en el equipo de desarrollo el 17/11/2026
# grabando el silencio de la habitacion (-81.1 dBFS de media) y el pico que
# capta el microfono mientras los altavoces hablan (-47.3 dBFS). La primera
# version los puso por intuicion en -70 y -12, y el resultado fue que el
# ruido se quedaba clavado en 300 ppm: el suelo estaba por ENCIMA de lo que
# el microfono entrega en silencio, asi que no habia senal que medir.
#
# EN OTRO EQUIPO HAY QUE REPETIR LA MEDICION. Con otro microfono estos
# numeros hacen que el sensor mienta, y que mienta en silencio.
SILENCIO_DBFS = -78.0

# Nivel que ya se considera contaminacion maxima. Bajarlo SUBE la
# sensibilidad, porque hace falta menos ruido para llegar al tope.
#
# Esta calibrado para que un sonido fuerte sostenido cruce el umbral de gas
# peligroso y una conversacion normal no. Con -45 no se activaba ni
# gritando; con -55 bastaba con hablar, y una alerta sanitaria que salta
# cada vez que alguien conversa deja de significar nada.
RUIDO_MAXIMO_DBFS = -50.0

GASES_MIN = 300.0
GASES_MAX = 1200.0

# Segundos que el sensor de gas recuerda el momento mas ruidoso.
#
# El gas NO se mide con el nivel del instante en que alguien pregunta, sino
# con el maximo de esta ventana. Medido en este equipo: gritando, la media
# cruza el umbral de gas peligroso en 0.42 s, y al callarse vuelve a bajarlo
# en 0.22 s. El sistema, en cambio, pregunta cada 5 s. Con el valor del
# instante, un grito de dos segundos caia entre dos lecturas y no se
# detectaba nunca: eso es exactamente lo que paso al probarlo con hardware.
#
# Tiene que ser >= al periodo de lectura, o vuelve a haber huecos ciegos.
# Mas alto no es gratis: un ruido de hace medio minuto seguiria contando
# como contaminacion presente.
VENTANA_PICO_S = 5.0

# Una pausa para respirar no corta un grito sostenido. Mas larga que esto,
# si: es que el ruido paro.
TOLERANCIA_PAUSA_S = 0.5

# En modo real basta 1 s, no los 3 s de config.SEGUNDOS_GAS_SOSTENIDO
# (decision del usuario, 25/11/2026): el microfono de este equipo corta el
# sonido sostenido a los ~1,5 s por su supresor de ruido, y con 3 s el gas
# no se disparaba nunca. Un golpe suelto sigue sin contar: la racha se mide
# sobre la media, que un bloque de 0,1 s no sube hasta el umbral.
SEGUNDOS_GAS_SOSTENIDO_REAL = 1.0


def _db_para_ppm(ppm: float) -> float:
    return SILENCIO_DBFS + (ppm - GASES_MIN) / (GASES_MAX - GASES_MIN) * (
        RUIDO_MAXIMO_DBFS - SILENCIO_DBFS
    )


class _Racha:
    # Cuanto tiempo seguido lleva el ruido por encima del umbral de gas
    # peligroso, medido bloque a bloque (cada 0,1 s). Antes se media con las
    # lecturas del sensor, cada 5 s: hacian falta dos seguidas por encima, y
    # un grito de 6 s caia casi siempre en una sola.
    def __init__(self) -> None:
        self._desde: float | None = None
        self._bajo_desde: float | None = None

    def anotar(self, sobre: bool, ahora: float) -> None:
        if sobre:
            self._bajo_desde = None
            if self._desde is None:
                self._desde = ahora
        elif self._desde is not None:
            if self._bajo_desde is None:
                self._bajo_desde = ahora
            elif ahora - self._bajo_desde > TOLERANCIA_PAUSA_S:
                self._desde = self._bajo_desde = None

    def segundos(self, ahora: float) -> float:
        if self._desde is None:
            return 0.0
        fin = self._bajo_desde if self._bajo_desde is not None else ahora
        return fin - self._desde

# dBFS a partir de los cuales un bloque cuenta como pegado al tope. 0 dBFS
# es el maximo absoluto del formato; se deja un decibelio de margen porque
# el redondeo del conversor no da nunca el 0 exacto.
SATURACION_DBFS = -1.0

FRECUENCIA = 44100

# Pausa entre clasificaciones del hilo de vision, en segundos. Como el
# antirrebote exige 3 lecturas iguales, aceptar un cambio cuesta unas 3
# veces esta pausa.
#
# Una clasificacion medida tarda unos 21 ms, asi que la pausa es lo que
# domina: con 0.1 s el sistema reacciona en algo mas de un tercio de
# segundo y consume en torno al 17% de un nucleo. Bajarla mas apenas mejora
# y empieza a competir por CPU con los agentes.
PAUSA_VISION = 0.1

# --- La camara ya no necesita calibracion ---------------------------------
# Aqui habia dos umbrales de pixeles, de cuando el llenado se estimaba
# restando la escena actual contra una foto de referencia. Eso media
# "cuanto ha cambiado la imagen", que no es lo mismo que "el contenedor
# esta lleno": una mano delante del objetivo daba el 100%.
#
# Ahora lo decide el modelo entrenado (vision.py), y sus dos parametros
# -confianza minima y lecturas consecutivas- viven alli.


def _a_dbfs(bloque: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(np.square(bloque))))
    return 20.0 * math.log10(max(rms, 1e-9))


def _indicadores_audio(
    ahora: float, t_bloque: float, t_cambio: float, t_saturado: float | None
) -> dict[str, float]:
    return {
        "segundos_sin_bloques": ahora - t_bloque,
        "segundos_clavado": ahora - t_cambio,
        "segundos_saturado": 0.0 if t_saturado is None else ahora - t_saturado,
    }


class _Oido:
    def __init__(self, dispositivo: int | None = None) -> None:
        self._nivel = SILENCIO_DBFS
        # --- Indicadores de salud del propio microfono ---
        # Numeros crudos, sin juicio: aqui no se decide si el microfono esta
        # averiado. El entorno mide y el agente juzga; si este modulo
        # dictaminara, el agente dejaria de ser un agente.
        self._t_bloque = time.monotonic()  # llegada del ultimo bloque
        self._t_cambio = time.monotonic()  # ultima vez que el valor cambio
        self._t_saturado: float | None = None  # desde cuando satura seguido
        self._db_anterior: float | None = None
        # Maximo reciente de la media, con retencion y caida. Es lo que lee
        # el sensor de gas; ver CAIDA_PICO_DB.
        self._nivel_max = SILENCIO_DBFS
        self._t_max = time.monotonic()
        self._racha = _Racha()
        self._umbral_gas_db = _db_para_ppm(config.UMBRAL_GAS_PELIGROSO)
        self._lock = threading.Lock()
        self._stream = sd.InputStream(
            samplerate=FRECUENCIA,
            channels=1,
            device=dispositivo,
            blocksize=int(FRECUENCIA * 0.1),
            callback=self._al_llegar_audio,
        )
        self._stream.start()

    def _al_llegar_audio(self, datos, _frames, _tiempo, _estado) -> None:
        db = _a_dbfs(datos[:, 0])
        with self._lock:
            ahora_bloque = time.monotonic()
            self._t_bloque = ahora_bloque

            # Un microfono vivo nunca repite el valor EXACTO: siempre hay
            # ruido de fondo en el ultimo decimal. Que se repita significa
            # que el driver esta reenviando el mismo bufer, y ese es el
            # fallo peor del sistema: `_Oido` seguiria contestando con total
            # confianza el ultimo valor conocido, para siempre.
            if db != self._db_anterior:
                self._t_cambio = ahora_bloque
                self._db_anterior = db

            # Saturacion SOSTENIDA, no un pico: un golpe seco satura un
            # bloque y no significa nada. Lo que delata una ganancia mal
            # puesta es quedarse pegado al tope.
            if db >= SATURACION_DBFS:
                if self._t_saturado is None:
                    self._t_saturado = ahora_bloque
            else:
                self._t_saturado = None

            # Media movil: cada bloque nuevo pesa un 20%. Asi una rafaga
            # suelta no da la zona por contaminada, pero un ruido sostenido
            # sube el nivel en pocos segundos.
            self._nivel = 0.8 * self._nivel + 0.2 * db
            # Sobre la media, no sobre el pico retenido: el pico se queda
            # arriba 5 s despues de callarse y contaria silencio como grito.
            self._racha.anotar(self._nivel >= self._umbral_gas_db, ahora_bloque)
            # Maximo de la media YA suavizada, no del bloque crudo: un
            # portazo de 0.1 s solo mueve la media un 20% del hueco, asi que
            # sigue sin disparar el gas. Un grito de un segundo si.
            #
            # El maximo se abandona al caducar la ventana y se reengancha al
            # nivel actual. Asi el sensor siempre contesta "lo mas alto de
            # los ultimos VENTANA_PICO_S segundos", que es justo lo que
            # ninguna lectura puede perderse.
            ahora = time.monotonic()
            if self._nivel >= self._nivel_max or ahora - self._t_max > VENTANA_PICO_S:
                self._nivel_max = self._nivel
                self._t_max = ahora

    @property
    def nivel_dbfs(self) -> float:
        with self._lock:
            return self._nivel

    @property
    def nivel_max_dbfs(self) -> float:
        with self._lock:
            return self._nivel_max

    @property
    def segundos_sobre_umbral(self) -> float:
        with self._lock:
            return self._racha.segundos(time.monotonic())

    @property
    def indicadores(self) -> dict[str, float]:
        ahora = time.monotonic()
        with self._lock:
            return _indicadores_audio(
                ahora, self._t_bloque, self._t_cambio, self._t_saturado
            )

    def cerrar(self) -> None:
        self._stream.stop()
        self._stream.close()


def _medir_imagen(gris: np.ndarray) -> dict[str, float]:
    return {
        "luminancia": float(gris.mean()),
        "varianza_espacial": float(gris.std()),
        "nitidez": float(cv2.Laplacian(gris, cv2.CV_64F).var()),
        "recorte_alto": float((gris >= 250).mean()),
    }


class _Ojo:
    def __init__(self, indice: int = 0) -> None:
        self.ultimo = None  # ultimo fotograma leido, lo reutiliza la ventana
        self._instante = 0.0
        # CAP_DSHOW es el backend que en Windows abre la camara sin tirones.
        self._cap = cv2.VideoCapture(indice, cv2.CAP_DSHOW)
        if not self._cap.isOpened():
            raise RuntimeError(
                f"No se pudo abrir la camara {indice}. "
                "Comprueba que ninguna otra aplicacion la este usando."
            )
        # Buffer de 1 fotograma. Sin esto la camara los va acumulando y se
        # acaban leyendo escenas de hace varios segundos, lo que para un
        # sensor equivale a mentir.
        self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        # 1280x720 para que la ventana a pantalla completa no se vea
        # borrosa. Antes de clasificar se reduce a 640x480, que es el tamano
        # con que se entreno el modelo.
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self._lock = threading.Lock()
        self._referencia: np.ndarray | None = None
        # Para el indicador de fotograma congelado: ver `indicadores()`.
        self._huella_anterior: np.ndarray | None = None
        self._identicos = 0

    def indicadores(self) -> dict[str, float]:
        # `max_edad=0.0` fuerza una captura NUEVA. Con el valor por defecto
        # de `leer()` se reutiliza el ultimo fotograma si es reciente, y
        # entonces `fotogramas_identicos` mediria la cache en vez de la
        # camara: dos llamadas seguidas daban siempre 1, como si la camara
        # estuviera congelada. Lo detecto la propia autocomprobacion.
        gris = cv2.cvtColor(self.leer(max_edad=0.0), cv2.COLOR_BGR2GRAY)

        # La huella se calcula sobre una version diminuta: comparar
        # 1280x720 pixeles en cada ciclo seria tirar CPU, y para "es la
        # misma imagen" basta con 32x32. Se compara exacta y no aproximada
        # porque un fotograma reenviado por el driver es identico bit a bit.
        huella = cv2.resize(gris, (32, 32), interpolation=cv2.INTER_AREA)
        # Bajo el lock, y DESPUES de `leer()`: el lock no es reentrante, asi
        # que envolver la lectura tambien seria un bloqueo mutuo. Hoy solo
        # llama aqui el agente del sensor, pero el ojo se comparte con el
        # hilo de la ventana y dejar un contador suelto es sembrar una
        # carrera para el dia en que alguien mas pregunte.
        with self._lock:
            if self._huella_anterior is not None and np.array_equal(
                huella, self._huella_anterior
            ):
                self._identicos += 1
            else:
                self._identicos = 0
            self._huella_anterior = huella

        return {**_medir_imagen(gris), "fotogramas_identicos": float(self._identicos)}

    def calentar(self) -> None:
        for _ in range(5):
            self.leer()
            time.sleep(0.15)

    def leer(self, max_edad: float = 0.0):
        ahora = time.monotonic()
        if self.ultimo is not None and (ahora - self._instante) <= max_edad:
            return self.ultimo

        with self._lock:
            self._cap.grab()  # tira el fotograma viejo que haya en el buffer
            ok, fotograma = self._cap.read()
        if not ok or fotograma is None:
            raise RuntimeError("La camara dejo de entregar fotogramas")
        self.ultimo = fotograma
        self._instante = ahora
        return fotograma

    def cerrar(self) -> None:
        self._cap.release()


class _Vigia:
    def __init__(self, ojo: "_Ojo", vista, zona: str) -> None:
        self._ojo = ojo
        self._vista = vista
        self._zona = zona
        self.clase = "vacia"
        self.confianza = 0.0
        self._vivo = True
        # daemon=True: si el programa principal termina, este hilo no lo
        # mantiene vivo.
        self._hilo = threading.Thread(target=self._bucle, daemon=True)
        self._hilo.start()

    def _bucle(self) -> None:
        while self._vivo:
            try:
                fotograma = self._ojo.leer(max_edad=PAUSA_VISION)
                self.clase, self.confianza = self._vista.clasificar(
                    self._zona, fotograma
                )
            except RuntimeError:
                # Fallo la camara. No se tumba el hilo: se conserva la
                # ultima clase conocida y se vuelve a intentar. Un parpadeo
                # del dispositivo no debe dejar al sistema sin vision.
                pass
            time.sleep(PAUSA_VISION)

    def cerrar(self) -> None:
        self._vivo = False
        self._hilo.join(timeout=2.0)


# Vista en vivo para el panel. Solo 127.0.0.1: la imagen no sale de este
# equipo y no se guarda en disco. Se sirve el ultimo fotograma anotado de la
# ventana de OpenCV, asi que no anade ninguna lectura de la camara.
PUERTO_VISTA = 8001
FPS_VISTA = 10


class _Transmision:
    def __init__(self, fuente, puerto: int = PUERTO_VISTA) -> None:
        self._vivo = True
        transmision = self

        class Manejador(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != "/camara.mjpg":
                    self.send_error(404)
                    return
                self.send_response(200)
                # MJPEG: una respuesta que no termina, con un JPEG detras de
                # otro. El navegador lo pinta en un <img> como video.
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    while transmision._vivo:
                        vista = fuente()
                        if vista is not None:
                            alto = int(640 * vista.shape[0] / vista.shape[1])
                            ok, jpg = cv2.imencode(
                                ".jpg", cv2.resize(vista, (640, alto)),
                                [cv2.IMWRITE_JPEG_QUALITY, 70],
                            )
                            if ok:
                                self.wfile.write(
                                    b"--frame\r\nContent-Type: image/jpeg\r\n"
                                    + f"Content-Length: {len(jpg)}\r\n\r\n".encode()
                                    + jpg.tobytes() + b"\r\n"
                                )
                        time.sleep(1 / FPS_VISTA)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # el navegador cerro la pestana

            def log_message(self, *args) -> None:
                pass

        try:
            self._srv = ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
        except OSError as e:
            # Sin vista en vivo el sistema sigue igual: es una comodidad del
            # panel, no algo de lo que dependan los agentes.
            print(f"[entorno real] sin vista en vivo: puerto {puerto} ocupado ({e})")
            self._srv = None
            self.puerto = None
            return
        self._srv.daemon_threads = True
        self.puerto = self._srv.server_address[1]
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def cerrar(self) -> None:
        self._vivo = False
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()


class MercadoReal(MercadoBazurto):
    def __init__(self, indice_camara: int = 0, dispositivo_audio: int | None = None):
        super().__init__(semilla=None)
        self._oido = _Oido(dispositivo_audio)
        self._ojo = _Ojo(indice_camara)
        self._vista = ClasificadorContenedor()

        # Dos zonas, cada una con su sensor. No son dos mitades del
        # encuadre: el dataset se capturo con fotogramas completos, y
        # clasificar medias imagenes le daria al modelo algo que no conoce.
        # Haciendolo asi cada zona tiene un sensor real y el coordinador
        # sigue teniendo dos candidatas entre las que elegir.
        #
        # En las pruebas, el contenedor de zona_3 es una caja de zapatos
        # delante de la camara. Representa el contenedor de una zona del
        # mercado, no "una caja con cosas", y asi debe nombrarlo el aviso.
        self._zonas = {
            "zona_3": Zona("zona_3", "Pescaderia", 0.0, GASES_MIN, 0.0, 0.0),
            "ambiente": Zona(
                "ambiente", "Aire del pasillo central", 0.0, GASES_MIN, 0.0, 0.0
            ),
        }
        # Solo una zona tiene camara; la otra se vigila con el microfono.
        self.zona_con_camara = "zona_3"
        # Ultimo estado estable por zona, para que el sensor pueda publicarlo
        # y detectar cuando se limpio.
        self.clase_actual: dict[str, str] = {}
        self.confianza_actual: dict[str, float] = {}

        self._ojo.calentar()
        self._vigia = _Vigia(self._ojo, self._vista, self.zona_con_camara)
        self.ultima_vista = None  # la deja vista_anotada; la sirve _Transmision
        self._transmision = _Transmision(lambda: self.ultima_vista)
        print("[entorno real] listo.")
        if self._transmision.puerto:
            print(f"   vista en vivo:       http://127.0.0.1:{self._transmision.puerto}/camara.mjpg")
        print("   zona_3 (Pescaderia): la camara clasifica su contenedor")
        print("   ambiente:            el nivel de ruido como sustituto del gas")

    # --- Los metodos que consumen los agentes ---

    def obtenerZona(self, idZona: str) -> Zona:
        if idZona not in self._zonas:
            raise KeyError(
                f"Zona desconocida: {idZona!r}. Conocidas: {sorted(self._zonas)}"
            )
        zona = self._zonas[idZona]

        if idZona == self.zona_con_camara:
            # Aqui es donde el modelo entrenado entra en el sistema. El
            # modelo responde con una palabra ("llena") y la traduccion a
            # porcentaje la hace vision.nivel_llenado(), porque la formula
            # de riesgo trabaja con numeros y no con etiquetas.
            #
            # Fijarse en que aqui NO se clasifica: solo se lee lo que el
            # vigia ya decidio. Por eso da igual que los agentes llamen a
            # este metodo seis u ocho veces por ciclo.
            self.clase_actual[idZona] = self._vigia.clase
            self.confianza_actual[idZona] = self._vigia.confianza
            nivel = self._vista.nivel_llenado(self._vigia.clase)
        else:
            # El ambiente no tiene contenedor que llenarse: su riesgo viene
            # solo del gas. Ponerle un llenado inventado falsearia la
            # formula de riesgo.
            nivel = 0.0

        zona.nivelLlenadoContenedores = round(_acotar(nivel, 0.0, 100.0), 2)
        zona.concentracionGases = round(self._gases_desde_ruido(), 2)
        # Sin sensor no hay dato, y se dice. Un valor verosimil inventado
        # seria indistinguible de una medicion.
        zona.temperatura = 0.0
        zona.humedad = 0.0
        return zona

    def evaluarGasPeligroso(self, idZona: str) -> bool:
        self.obtenerZona(idZona)  # KeyError si la zona no existe, como el simulado
        # Un solo microfono: la racha vale para las dos zonas (limitacion conocida).
        return self._oido.segundos_sobre_umbral >= SEGUNDOS_GAS_SOSTENIDO_REAL

    def _gases_desde_ruido(self) -> float:
        db = self._oido.nivel_max_dbfs
        fraccion = (db - SILENCIO_DBFS) / (RUIDO_MAXIMO_DBFS - SILENCIO_DBFS)
        fraccion = max(0.0, min(1.0, fraccion))
        return GASES_MIN + fraccion * (GASES_MAX - GASES_MIN)

    def capturarImagen(self, idZona: str) -> dict:
        zona = self.obtenerZona(idZona)
        clase = self.clase_actual.get(idZona, "vacia")
        return {
            "idZona": idZona,
            "claseContenedor": clase,
            "residuosFueraContenedor": clase == "rebosando",
            "fraccionOcupada": round(zona.nivelLlenadoContenedores / 100.0, 2),
        }

    def indicadoresSensor(self, sensor: str) -> dict[str, float]:
        if sensor == "camara":
            return self._ojo.indicadores()
        if sensor == "microfono":
            return self._oido.indicadores
        raise ValueError(
            f"sensor desconocido: {sensor!r}; validos: ['camara', 'microfono']"
        )

    def difundirAvisoComunidad(self, idZona: str, texto: str = "") -> bool:
        if idZona not in self._zonas:
            raise KeyError(f"Zona desconocida: {idZona!r}")
        if texto:
            print(f"   [entorno real] (sin voz) aviso pendiente para {idZona}")
        return True

    # --- Ventana de monitoreo ---

    def vista_anotada(self):
        # Lectura fresca: la ventana marca su propio ritmo y no depende de
        # cuando toque clasificar. Si pintara solo lo que leen los sensores,
        # el video iria a dos fotogramas por segundo.
        try:
            vista = self._ojo.leer().copy()
        except RuntimeError:
            return None
        zona = self.zona_con_camara
        # Se lee del vigia y no de clase_actual: la ventana debe mostrar lo
        # que el sistema ve AHORA, no lo que leyo el ultimo sensor hace 5 s.
        clase = self._vigia.clase
        confianza = self._vigia.confianza
        gases = self._zonas["ambiente"].concentracionGases

        # Verde si el contenedor esta bien, rojo si no. El color se capta de
        # reojo; el texto hay que leerlo.
        color = (0, 220, 0) if clase == "vacia" else (0, 80, 255)
        filas = [
            (f"{zona}: {clase.upper()}  ({confianza:.0%})", color),
            (f"gas: {gases:.0f} ppm-eq  ({self._oido.nivel_dbfs:.0f} dBFS)",
             (255, 200, 0)),
            ("q para cerrar la ventana", (200, 200, 200)),
        ]
        # El tamano del texto se calcula desde el ancho del fotograma. Si se
        # fijara en pixeles, a 640 se comeria la pantalla y a 1280, a
        # pantalla completa, seria ilegible desde lejos.
        escala = vista.shape[1] / 640.0 * 1.1
        alto_fila = int(44 * escala)
        for i, (texto, c) in enumerate(filas):
            posicion = (int(16 * escala), alto_fila * (i + 1))
            # Se dibuja dos veces: primero un contorno negro grueso y encima
            # el color. Sin el contorno, el texto claro desaparece sobre una
            # pared clara, justo cuando mas falta hace leerlo.
            cv2.putText(vista, texto, posicion, cv2.FONT_HERSHEY_SIMPLEX,
                        escala, (0, 0, 0), int(9 * escala), cv2.LINE_AA)
            cv2.putText(vista, texto, posicion, cv2.FONT_HERSHEY_SIMPLEX,
                        escala, c, max(2, int(3 * escala)), cv2.LINE_AA)
        self.ultima_vista = vista
        return vista

    def cerrar(self) -> None:
        self._transmision.cerrar()
        # El orden importa: primero el vigia. Si se soltara la camara con el
        # hilo todavia leyendo, reventaria al usar un dispositivo cerrado.
        self._vigia.cerrar()
        self._oido.cerrar()
        self._ojo.cerrar()


def _comprobar_indicadores_imagen() -> None:
    rng = np.random.default_rng(7)

    # Lente tapado: oscuro y PLANO. Casi nada de variacion entre pixeles.
    tapado = np.full((480, 640), 8, dtype=np.uint8)
    tapado = np.clip(tapado + rng.integers(-1, 2, tapado.shape), 0, 255).astype(
        np.uint8
    )

    # Noche: igual de oscuro de media, pero CON escena: unas luces y unas
    # siluetas. Es la fila del plan que separa un diagnostico de un umbral.
    noche = np.full((480, 640), 6, dtype=np.uint8)
    for cx, cy, r in ((100, 120, 18), (380, 90, 12), (520, 300, 25)):
        cv2.circle(noche, (cx, cy), r, 230, -1)
    cv2.rectangle(noche, (200, 250), (300, 430), 70, -1)

    # Sol directo: casi todo pegado al blanco.
    sol = np.full((480, 640), 253, dtype=np.uint8)
    cv2.rectangle(sol, (10, 10), (120, 120), 180, -1)

    # Escena normal, con bordes marcados.
    normal = np.full((480, 640), 120, dtype=np.uint8)
    for i in range(0, 640, 40):
        cv2.line(normal, (i, 0), (i, 479), 30, 3)
    cv2.rectangle(normal, (150, 150), (400, 380), 210, -1)

    # La misma escena desenfocada: mismo brillo, bordes deshechos.
    borrosa = cv2.GaussianBlur(normal, (31, 31), 0)

    m = {k: _medir_imagen(v) for k, v in {
        "tapado": tapado, "noche": noche, "sol": sol,
        "normal": normal, "borrosa": borrosa,
    }.items()}

    # 1. Tapado y noche son casi igual de oscuros: la luminancia NO los
    #    distingue, y por eso hace falta la varianza.
    assert m["tapado"]["luminancia"] < 30 and m["noche"]["luminancia"] < 30
    assert m["noche"]["varianza_espacial"] > 10 * m["tapado"]["varianza_espacial"], (
        "la varianza tiene que separar un lente tapado de la noche; sin eso "
        "el sistema llamaria al tecnico cada noche"
    )

    # 2. El sol recorta el histograma, y es el unico que lo hace.
    assert m["sol"]["recorte_alto"] > 0.9
    assert all(
        m[k]["recorte_alto"] < 0.1 for k in ("tapado", "noche", "normal", "borrosa")
    )

    # 3. El desenfoque se ve en la nitidez y SOLO en la nitidez: el brillo y
    #    la varianza apenas se mueven, que es lo que lo hace indetectable
    #    con un umbral de brillo.
    assert m["borrosa"]["nitidez"] < m["normal"]["nitidez"] / 10
    assert abs(m["borrosa"]["luminancia"] - m["normal"]["luminancia"]) < 5

    # 4. Y una escena normal no se parece a ninguna averia.
    assert m["normal"]["varianza_espacial"] > 20
    assert m["normal"]["nitidez"] > 50

    print("  indicadores de imagen OK (tapado != noche por la varianza)")
    for nombre, v in m.items():
        print(
            f"    {nombre:8} lum={v['luminancia']:6.1f} "
            f"var={v['varianza_espacial']:6.2f} "
            f"nitidez={v['nitidez']:9.2f} recorte={v['recorte_alto']:.2f}"
        )


def _comprobar_pico(grito_dbfs: float, umbral_ppm: float) -> None:
    umbral_db = SILENCIO_DBFS + ((umbral_ppm - GASES_MIN) / (GASES_MAX - GASES_MIN)) * (
        RUIDO_MAXIMO_DBFS - SILENCIO_DBFS
    )

    def simular(bloques_de_ruido: int, bloques_de_silencio: int) -> float:
        nivel = maximo = SILENCIO_DBFS
        t_max = 0.0
        for i in range(bloques_de_ruido + bloques_de_silencio):
            db = grito_dbfs if i < bloques_de_ruido else SILENCIO_DBFS
            ahora = i * 0.1
            nivel = 0.8 * nivel + 0.2 * db
            if nivel >= maximo or ahora - t_max > VENTANA_PICO_S:
                maximo, t_max = nivel, ahora
        return maximo

    # Un grito de 1 s sigue por encima del umbral 4 s despues: ninguna
    # lectura del sistema, que llegan cada 5 s, se lo puede perder.
    assert simular(10, 40) > umbral_db, (
        "un grito de 1 s deberia seguir visible 4 s despues"
    )
    # Y pasada la ventana ya no cuenta, o un ruido viejo se tomaria por
    # contaminacion presente.
    assert simular(10, 70) < umbral_db, "pasada la ventana, el grito no cuenta"

    # Un golpe de 0.1 s no cuenta como gas. Si esto falla, un portazo
    # dispararia una alerta sanitaria.
    assert simular(1, 0) < umbral_db, "un golpe suelto no debe disparar el gas"
    # Y el silencio prolongado vuelve al suelo, o el pico se quedaria
    # clavado arriba para siempre.
    assert simular(10, 200) <= SILENCIO_DBFS + 0.1, "el pico debe volver al suelo"
    print(f"  pico retenido OK (umbral {umbral_ppm:.0f} ppm-eq = {umbral_db:.1f} dBFS)")


def _comprobar_racha() -> None:
    def medir(tramos: list[tuple[bool, float]]) -> float:
        # tramos: (por encima del umbral, segundos), en bloques de 0,1 s.
        r, t = _Racha(), 0.0
        for sobre, dur in tramos:
            for _ in range(round(dur * 10)):
                r.anotar(sobre, t)
                t += 0.1
        return r.segundos(t)

    s = config.SEGUNDOS_GAS_SOSTENIDO
    assert medir([(True, 3.5)]) >= s, "3,5 s de grito seguido es gas sostenido"
    assert medir([(True, 2.0)]) < s, "2 s no llegan"
    assert medir([(True, 2.0), (False, 0.3), (True, 1.5)]) >= s, "respirar no corta la racha"
    assert medir([(True, 1.5), (False, 1.0), (True, 1.5)]) < s, "una pausa larga la corta"
    assert medir([(True, 4.0), (False, 0.3)]) >= s, "recien callado aun cuenta lo gritado"
    assert medir([(True, 4.0), (False, 1.0)]) == 0.0, "callado del todo, vuelve a cero"
    # Lo que mide de verdad el modo real con este microfono: gritos de ~1,5 s.
    assert medir([(True, 1.5)]) >= SEGUNDOS_GAS_SOSTENIDO_REAL, "un grito de 1,5 s basta en modo real"
    assert medir([(True, 0.5)]) < SEGUNDOS_GAS_SOSTENIDO_REAL, "medio segundo no"
    print(f"  racha de gas OK (umbral {_db_para_ppm(config.UMBRAL_GAS_PELIGROSO):.1f} dBFS; "
          f"modo real exige {SEGUNDOS_GAS_SOSTENIDO_REAL:.0f} s)")


if __name__ == "__main__":
    # Comprobacion del modulo: `python -m sma.entorno_real`.
    # Necesita camara y microfono de verdad, y el modelo ya entrenado.
    _comprobar_pico(grito_dbfs=-47.3, umbral_ppm=config.UMBRAL_GAS_PELIGROSO)
    _comprobar_racha()
    _comprobar_indicadores_imagen()

    # El microfono desenchufado no se puede provocar en una prueba -hay que
    # desenchufarlo-, asi que se comprueba el calculo con un reloj simulado.
    # Es la averia peor del sistema: si el flujo muere, el callback deja
    # simplemente de llamarse, no hay excepcion que capturar, y `_Oido`
    # seguiria contestando el ultimo valor conocido con total confianza.
    vivo = _indicadores_audio(ahora=100.0, t_bloque=99.95, t_cambio=99.95,
                              t_saturado=None)
    assert vivo["segundos_sin_bloques"] < 0.1
    assert vivo["segundos_clavado"] < 0.1
    assert vivo["segundos_saturado"] == 0.0

    # Flujo muerto: el ultimo bloque llego hace 30 s y nadie lanzo nada.
    muerto = _indicadores_audio(ahora=130.0, t_bloque=100.0, t_cambio=100.0,
                                t_saturado=None)
    assert muerto["segundos_sin_bloques"] == 30.0, (
        "sin esto, un microfono desenchufado parece sano para siempre"
    )

    # Congelado: SIGUEN llegando bloques, pero con el valor exacto repetido.
    # Es distinto de desenchufado, y hay que poder distinguirlo: uno es un
    # cable y el otro es el sistema operativo silenciando la entrada.
    congelado = _indicadores_audio(ahora=130.0, t_bloque=129.95, t_cambio=100.0,
                                   t_saturado=None)
    assert congelado["segundos_sin_bloques"] < 0.1, "los bloques siguen llegando"
    assert congelado["segundos_clavado"] == 30.0

    # Saturado: pegado al tope desde hace rato.
    saturado = _indicadores_audio(ahora=130.0, t_bloque=129.95, t_cambio=129.95,
                                  t_saturado=125.0)
    assert saturado["segundos_saturado"] == 5.0
    print("  indicadores de audio OK (desenchufado != congelado)")

    mercado = MercadoReal()
    try:
        assert set(mercado._zonas) == {"zona_3", "ambiente"}

        for _ in range(6):
            c = mercado.obtenerZona("zona_3")
            a = mercado.obtenerZona("ambiente")
            img = mercado.capturarImagen("zona_3")

            assert 0.0 <= c.nivelLlenadoContenedores <= 100.0
            assert GASES_MIN <= c.concentracionGases <= GASES_MAX
            assert isinstance(img["residuosFueraContenedor"], bool)
            assert img["claseContenedor"] in mercado._vista.clases
            # Las dos salidas del mismo fotograma tienen que ser coherentes:
            # si el modelo dice "rebosando", la bandera dice lo mismo.
            assert img["residuosFueraContenedor"] == (
                img["claseContenedor"] == "rebosando"
            )
            # El ambiente no tiene contenedor; inventarle llenado falsearia
            # la formula de riesgo.
            assert a.nivelLlenadoContenedores == 0.0

            print(
                f"  zona_3 contenedor={img['claseContenedor']:<10} "
                f"nivel={c.nivelLlenadoContenedores:6.2f}%  "
                f"ruido={a.concentracionGases:7.2f} ppm-eq "
                f"({mercado._oido.nivel_dbfs:6.1f} dBFS)  "
                f"gas_peligroso={mercado.evaluarGasPeligroso('ambiente')}"
            )
            time.sleep(1.0)

        # --- Los indicadores de salud del hardware (pieza 4) ---
        # Numeros crudos: ni aqui ni en el entorno aparece la palabra
        # AVERIADO. Juzgarlos es de la pieza 5, y del agente.
        cam = mercado.indicadoresSensor("camara")
        mic = mercado.indicadoresSensor("microfono")

        print("\n  --- camara ---")
        for k, v in cam.items():
            print(f"    {k:22} {v:10.3f}")
        print("  --- microfono ---")
        for k, v in mic.items():
            print(f"    {k:22} {v:10.3f}")

        assert set(cam) == {
            "luminancia", "varianza_espacial", "nitidez",
            "recorte_alto", "fotogramas_identicos",
        }, sorted(cam)
        assert set(mic) == {
            "segundos_sin_bloques", "segundos_clavado", "segundos_saturado",
        }, sorted(mic)
        assert all(isinstance(v, float) for v in {**cam, **mic}.values())

        # Rangos de lo que acaba de medirse de verdad.
        assert 0.0 <= cam["luminancia"] <= 255.0
        assert 0.0 <= cam["recorte_alto"] <= 1.0
        assert cam["nitidez"] >= 0.0 and cam["varianza_espacial"] >= 0.0

        # Con el microfono vivo, los bloques llegan cada 0.1 s: si llevara
        # mas de un segundo sin bloques, el flujo estaria muerto.
        assert mic["segundos_sin_bloques"] < 1.0, (
            f"el flujo de audio parece muerto: {mic['segundos_sin_bloques']:.1f}s"
        )
        # Y el valor no puede estar clavado: un microfono vivo nunca repite
        # el valor exacto, porque siempre hay ruido en el ultimo decimal.
        assert mic["segundos_clavado"] < 1.0, (
            f"el valor lleva {mic['segundos_clavado']:.1f}s sin cambiar: "
            "el microfono estaria congelado"
        )

        # Dos lecturas de una camara viva dan imagenes distintas. Si este
        # contador sube, la camara no esta actualizando.
        #
        # La pausa es necesaria y no es un parche: a 30 fotogramas por
        # segundo, dos lecturas separadas por milisegundos pueden traer
        # legitimamente el mismo. El agente consulta esto una vez por ciclo,
        # cada varios segundos, asi que 0.2 s ya es mas exigente que el uso
        # real.
        time.sleep(0.2)
        assert mercado.indicadoresSensor("camara")["fotogramas_identicos"] == 0.0, (
            "dos lecturas dieron el mismo fotograma: la camara no actualiza"
        )

        # El entorno simulado contesta a la misma pregunta con un vacio, que
        # significa "no se sabe" y no "todo bien".
        assert MercadoBazurto().indicadoresSensor("camara") == {}

        try:
            mercado.indicadoresSensor("termometro")
        except ValueError:
            pass
        else:
            raise AssertionError("un sensor inexistente debio fallar ruidosamente")

        # Cuanto tarda de verdad una clasificacion. De este numero depende el
        # tiempo de reaccion: el antirrebote exige 3 lecturas seguidas, asi
        # que aceptar un cambio cuesta unas 3 veces esto mas la pausa.
        inicio = time.monotonic()
        VECES = 15
        for _ in range(VECES):
            mercado._vista._clasificar_crudo(mercado._ojo.leer(max_edad=1.0))
        por_clasificacion = (time.monotonic() - inicio) / VECES
        reaccion = 3 * (por_clasificacion + PAUSA_VISION)
        print(
            f"\n  clasificacion: {por_clasificacion * 1000:.0f} ms  "
            f"-> cambio de estado aceptado en ~{reaccion:.1f} s"
        )
        assert por_clasificacion < 1.0, (
            f"{por_clasificacion:.2f}s por clasificacion es demasiado para "
            "vigilar en continuo"
        )

        try:
            mercado.obtenerZona("zona_99")
        except KeyError:
            pass
        else:
            raise AssertionError("una zona inexistente debio lanzar KeyError")

        print("sma/entorno_real.py OK")
    finally:
        mercado.cerrar()
