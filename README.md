# SMAMonitoreoBazurto

Sistema multiagente de monitoreo ambiental para el Mercado de Bazurto
(Cartagena, Colombia). Cinco agentes autónomos vigilan el llenado de los
contenedores y la calidad del aire por zonas, negocian a cuál atender
primero y avisan a quien puede hacer algo: a la autoridad ambiental por
correo y a la gente del mercado por altavoz.

Funciona de dos maneras: con lecturas simuladas, o con la cámara y el
micrófono del equipo como sensores reales.

---

## Cómo está hecho

**Los agentes son procesos de verdad.** Son cinco agentes
[SPADE](https://github.com/javipalanca/spade), cada uno con su buzón,
hablando por XMPP con mensajes del estándar **FIPA-ACL**. El servidor de
mensajería va embebido: no hay que instalar ni arrancar nada aparte.

**Los agentes se comunican con protocolos FIPA**, no con llamadas entre
objetos:

| Protocolo | Para qué |
| :--- | :--- |
| FIPA-Subscribe | El coordinador pide a los sensores que le informen de cada novedad |
| FIPA-Request | El coordinador pide una alerta; el supervisor ordena correcciones |
| FIPA-Query | El supervisor pregunta si una zona se atendió y si los demás siguen vivos |
| FIPA-Contract-Net | Con dos o más zonas en riesgo, se licita cuál atender primero |

**El hardware entra por una sola costura.** Los agentes nunca leen un
sensor: le preguntan al entorno. Para pasar de simulado a real hay una
subclase del entorno (`sma/entorno_real.py`) y los cinco agentes no cambian.

**Deja rastro de todo.** Cada mensaje queda en SQLite, y `sma/visor.py` lo
convierte en un diagrama de secuencia en `diagrama_ejecutado.md`: quién
habló con quién, en qué orden y si algún mensaje salió y nunca llegó.

**Se puede ver en vivo.** Un panel web (FastAPI) lee esa misma base y
muestra el contenedor, el gas, los mensajes entre agentes viajando por sus
cables, los avisos, las incidencias y la salud de cada agente. El panel solo
lee: el sistema no sabe que existe.

---

## Los cinco agentes

| Agente | Qué hace |
| :--- | :--- |
| `sensor_residuos` | Mide el llenado de los contenedores y detecta cuándo una zona se limpia |
| `sensor_aire` | Mide gases y detecta si la concentración va en aumento o es peligrosa |
| `coordinador` | Junta los datos, calcula un riesgo, negocia entre zonas y pide las alertas |
| `alertas` | Redacta y emite los avisos a cada público, y confirma que salieron |
| `supervisor` | Audita que las zonas se atiendan, que los avisos salgan y que los demás respondan |

**El destinatario de un aviso depende del tipo de evento, no de su
gravedad:**

- **contenedor lleno** → solo a la autoridad, por correo;
- **zona ya limpia** → solo a la comunidad, por altavoz;
- **gas peligroso** → a las dos.

**Lo que se confirma es que el aviso salió**, no que alguien lo oyera: cada
canal devuelve un número de radicado cuando acepta el mensaje. Si un canal
no entrega, el agente de alertas responde con un fallo que dice cuál, y el
supervisor ordena reintentar, hasta tres veces. Antes de reintentar, el
coordinador comprueba que lo que anuncia el aviso **siga siendo cierto**; si
ya no lo es, rechaza el reintento en vez de repetir una alarma vieja.

**Cada agente vigila su propio sensor.** Una cámara tapada sigue entregando
fotogramas y un micrófono desconectado deja el último valor congelado. Por
eso los agentes miran los indicadores de su hardware y declaran si está
sano, degradado o averiado. Cuando un sensor deja de responder, el
supervisor pide recalcular el riesgo sin él y abre un ticket al técnico.

---

## Puesta en marcha

Python 3.14, siempre en un entorno virtual:

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Con doble clic

`Iniciar SMA.bat` pregunta si arrancar en modo **real** o **simulado**,
levanta el panel, abre el navegador en <http://127.0.0.1:8000> y lanza el
sistema. Al terminar, el panel sigue abierto con la última corrida.

### A mano

```bash
.venv\Scripts\python.exe main.py
```

Es una corrida simulada y reproducible de algo menos de un minuto: los
sensores miden, el coordinador decide, salen los avisos, entra el
supervisor, y al final se imprime el resumen y se escribe el diagrama.

Dos modos para ver los caminos que normalmente no ocurren:

```bash
.venv\Scripts\python.exe main.py --canal-caido
```

Avería el megáfono: los avisos de gas no llegan a la comunidad y se ve el
escalamiento completo, con sus tres reintentos y el techo que hace que el
sistema deje de insistir.

```bash
.venv\Scripts\python.exe main.py --sensor-caido
```

Calla a los dos sensores ante el supervisor y dispara su cadena de
corrección: incidencia, recálculo del riesgo y ticket al técnico.

### El panel

```bash
.venv\Scripts\python.exe -m sma.panel
```

En otra terminal, con el sistema corriendo o después; se abre en
<http://127.0.0.1:8000>. Cabe en una pantalla y se adapta a tableta y
móvil. Abre la base en solo lectura y refresca cada 2 s. El gas y el
llenado salen de los mensajes que envían los sensores, así que avanzan al
ritmo de sus lecturas (cada 5 s en modo real), no en tiempo real.

---

## Tests

```bash
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tardan unos cinco minutos y no necesitan dependencias extra:

- **`test_modulos.py`**: la autocomprobación de cada módulo, panel incluido.
- **`test_flujo_simulado.py`**: el sistema completo en sus tres modos, más
  el caso de un reintento que ya no tiene sentido.
- **`test_flujo_real.py`**: el modo `--real` completo, con dobles de prueba
  solo en la cámara, el micrófono, los altavoces y el servidor de correo.
  Nunca lee el `.env` ni envía correos de verdad.

Sin un modelo entrenado, la comprobación del clasificador se salta y lo
avisa. Lo que los tests no cubren es que el hardware de cada equipo
funcione: eso se comprueba con el hardware delante.

---

## Modo real: cámara y micrófono

```bash
.venv\Scripts\python.exe -m pip install -r requirements-real.txt
```

Antes hay que entrenar el clasificador del contenedor. **No viene uno
hecho, a propósito**: un modelo entrenado en otro sitio responde con mucha
seguridad y se equivoca, porque aprendió con otra caja, otra cámara y otra
luz.

```bash
.venv\Scripts\python.exe herramientas\capturar_dataset.py --sesion s1
```

Se capturan ráfagas de fotos de cada estado: vacío, lleno, rebosando y sin
caja. Conviene capturar al menos dos sesiones, en momentos y con luz
distintos.

```bash
.venv\Scripts\python.exe herramientas\entrenar.py
```

Entrena y mide con una sesión entera que el modelo no vio. Con una sola
sesión, la precisión que da no significa nada, y lo advierte.

```bash
.venv\Scripts\python.exe main.py --real
```

Abre una ventana con lo que ve la cámara y lo que el sistema cree que ve.
Vigila sin límite de tiempo: se para con `q` en la ventana o con `Ctrl+C`.
Esa misma imagen aparece en el panel, en el bloque del contenedor.

**El gas se dispara con ruido sostenido**, medido en el propio micrófono
cada 0,1 s. En modo real basta 1 s por encima del umbral (el simulado pide
3 s), porque el micrófono con que se probó corta el sonido mantenido a los
1,5 s por su supresor de ruido. Un golpe suelto no cuenta.

### Correo

Las credenciales van en un archivo `.env`, que nunca entra al repositorio.
La plantilla es [`.env.ejemplo`](.env.ejemplo).

```bash
.venv\Scripts\python.exe herramientas\probar_correo.py
```

Comprueba las credenciales sin mandar nada; con `--enviar` manda uno de
prueba. Sin `.env` el sistema funciona igual, pero **declara** que el correo
no se envió.

---

## Lo que este sistema no hace

- **El ruido no es contaminación del aire.** No hay sensor de gases: el
  nivel sonoro del micrófono es un sustituto declarado. La medición es
  real; lo que representa, no. Lo demostrado es la cadena completa
  —sensor, agente, negociación, alerta, actuador—, no la química del aire.
- **Las cifras de gas son un índice genérico** en ppm, sin un gas concreto
  detrás. Los umbrales son valores de diseño por calibrar.
- **Temperatura y humedad valen 0.0** porque no se miden.
- **Los umbrales del micrófono se midieron en un equipo concreto.** Con
  otro micrófono hay que recalibrar.
- **Los pesos de la fórmula de riesgo son una propuesta.** Están todos en
  `sma/config.py` para poder discutirlos.
- **El supervisor audita una sola zona**, la primera, como alcance acotado
  del ejemplo.
- **De la cámara y el micrófono solo salen números.** No se guarda ningún
  fotograma ni audio, y nada sale del equipo salvo los avisos. La única
  excepción es la vista en vivo del panel, que solo escucha en `127.0.0.1`
  (este equipo) y no graba nada.
- **Todo corre en local.** El panel no tiene usuario ni contraseña: no está
  pensado para publicarse en internet.

---

## Estructura

```
Iniciar SMA.bat             arranque con doble clic (pregunta el modo)
main.py                     punto de entrada
sma/config.py               todos los umbrales y parametros
sma/entorno.py              el mercado y sus zonas (simulado)
sma/entorno_real.py         el mismo entorno con camara y microfono
sma/base.py                 lo que comparten los cinco agentes
sma/agentes/                un agente por archivo
sma/diagnostico.py          de los numeros del sensor a un estado de salud
sma/canales.py              las salidas hacia personas
sma/canales_reales.py       altavoces y correo
sma/vision.py               el clasificador del contenedor
sma/visor.py                de los mensajes guardados a diagramas
sma/panel.py + panel.html   el panel web de solo lectura
sma/persistencia.py         el registro en SQLite
herramientas/               capturar fotos, entrenar, probar el correo
tests/                      autocomprobaciones y flujos completos
audio/                      las locuciones del megafono
```

---

## Contexto

Es un trabajo académico: el sistema se modeló con MAS-ML y la comunicación
sigue el estándar FIPA-ACL. La documentación de diseño no forma parte de
este repositorio; aquí está el código.
