# ProducerIA — Chayo, productora IA para streams en vivo

> Una productora de televisión en el oído del streamer: escucha lo que dice, le habla por el
> audífono (el público nunca la oye), arma la escaleta del día, marca clips, recuerda lo que el
> streamer cuenta y, al terminar, entrega un reporte objetivo del stream.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)
![Docker](https://img.shields.io/badge/Docker%20Compose-v2-2496ED?logo=docker&logoColor=white)
![OBS](https://img.shields.io/badge/OBS-WebSocket%205-302E31?logo=obsstudio&logoColor=white)
![Gemini](https://img.shields.io/badge/Google-Gemini%20Live-4285F4?logo=google&logoColor=white)
![Whisper](https://img.shields.io/badge/STT-faster--whisper-orange)
![Platform](https://img.shields.io/badge/Host-Windows%2011%20%2B%20WSL2-0078D6?logo=windows&logoColor=white)

---

## Índice

1. [Qué hace](#qué-hace)
2. [Arquitectura](#arquitectura)
3. [Flujos principales](#flujos-principales)
4. [Requisitos](#requisitos)
5. [Instalación](#instalación)
6. [Variables de entorno](#variables-de-entorno)
7. [Uso diario](#uso-diario)
8. [Configuración](#configuración)
9. [API del controller](#api-del-controller)
10. [Scripts](#scripts)
11. [Datos generados](#datos-generados)
12. [Recursos y rendimiento](#recursos-y-rendimiento)
13. [Costos](#costos)
14. [Seguridad y privacidad](#seguridad-y-privacidad)
15. [Principios de diseño](#principios-de-diseño)
16. [Solución de problemas](#solución-de-problemas)
17. [Estructura del repositorio](#estructura-del-repositorio)

---

## Qué hace

| Capacidad | Descripción |
|---|---|
| 🎧 **Voz en el audífono** | Chayo habla solo al audífono del streamer (Astro A50 Voice); nunca sale al stream. Espera a que él termine de hablar antes de responder. |
| 👂 **Escucha** | Transcribe el micrófono (faster-whisper, GPU con respaldo a CPU) **solo** mientras OBS transmite o graba. |
| 💬 **Conversación** | Responde cuando le hablan ("Chayo, …") con Gemini Live (audio nativo), con búsqueda web cuando hace falta. |
| 🔥 **Empuje de energía** | Detecta silencios largos o voz apagada y suelta preguntas personales, comodines o ideas — con un banco de **100+ frases por tipo de intervención** (~4,000) y anti-repetición. |
| 🎬 **Escenas por voz y Stream Deck** | Cambia escenas horizontales + verticales (Aitum Vertical / TikTok) en OBS; macros y botón de pánico. Nunca cambia escenas por su cuenta. |
| 📋 **Escaleta del día** | Genera el guion del stream (juego o plática) por fases: apertura, bloques, comodines y despedida, con ganchos de 3 s para clips. |
| ✅ **Cero datos inventados** | Cada afirmación de la escaleta cita su fuente (memoria, expediente del juego o investigación); un verificador corrige lo que no tenga respaldo y el código borra lo que cite fuentes inexistentes. |
| 📈 **Tendencias** | Sugerencias de temas (Google Trends, Google News, Reddit) filtradas sin política ni religión. |
| 🧠 **Memoria** | Aprende gustos, opiniones y anécdotas que el streamer cuenta en vivo (con filtros que excluyen familia, ubicación, trabajo, salud, dinero, política y religión). Editable desde la página. |
| ✂️ **Bitácora de clips** | Marca clips por voz con posición exacta dentro de la grabación de OBS, para postproducción. |
| 🧪 **Chequeo previo** | Antes de salir: disco suficiente para la grabación, RAM, oído de Chayo, OBS, presupuesto de Gemini y escaleta. |
| 📊 **Reporte post-stream** | Al terminar, transcribe la grabación en GPU y genera un reporte **objetivo** (conducta medida, no psicología), con números calculados en código y citas verificadas contra la transcripción. |
| 🎮 **Detección de juego** | Detecta el juego en primer plano (solo apps de tiendas de juegos o en pantalla completa) y prepara un expediente investigado en la web. |
| 💭 **Chat** | Lee el chat de Twitch/TikTok vía Social Stream Ninja como contexto. |

---

## Arquitectura

Una sola PC con Windows. Los servicios corren en Docker (WSL2); el audio y lo que solo Windows
puede ver (dispositivos, ventana en primer plano, RAM, disco) lo maneja un **puente** en el host.

```mermaid
flowchart LR
    subgraph HOST["🖥️ Windows (host)"]
        MIC["🎙️ Micrófono<br/>ZOOM P4"]
        HP["🎧 Audífono<br/>Astro A50 Voice"]
        BRIDGE["audio_bridge.py<br/>VAD · reproducción · RAM/disco<br/>ventana activa · fin de stream"]
        OBS["OBS Studio<br/>WebSocket :4455"]
        SD["Stream Deck"]
        BROWSER["Navegador<br/>escaleta / reporte"]
        POST["post_stream.py<br/>(oculto, tras el stream)"]
    end

    subgraph DOCKER["🐳 Docker Compose (WSL2)"]
        CTRL["controller :8765<br/>FastAPI · cerebro · escaleta<br/>memoria · clips · chequeo"]
        STT["stt :8767<br/>faster-whisper small<br/>GPU → CPU"]
        GEM["gemini :8768<br/>Gemini Live · /generate<br/>/research · /trends"]
        LLM["llm :11434<br/>Ollama (perfil local)"]
        VOICE["voice :8766<br/>Qwen3-TTS (perfil voz)"]
    end

    CLOUD["☁️ Google Gemini API"]
    SSN["☁️ Social Stream Ninja"]

    MIC --> BRIDGE
    BRIDGE -- "audio de voz" --> STT
    STT -- "texto" --> BRIDGE
    BRIDGE -- "/heard · /context/window · /host/stats" --> CTRL
    CTRL -- "/chayo/next" --> BRIDGE
    BRIDGE -- "stream de audio" --> GEM
    BRIDGE --> HP
    CTRL <--> OBS
    SD -- "HTTP GET" --> CTRL
    BROWSER --> CTRL
    CTRL <--> GEM
    GEM <--> CLOUD
    CTRL <-. "chat (WebSocket)" .-> SSN
    CTRL -. "opcional" .-> LLM
    CTRL -. "opcional" .-> VOICE
    BRIDGE -- "fin de stream" --> POST
    POST -- "docker run (GPU)" --> STT
```

### Servicios

| Servicio | Puerto (solo `127.0.0.1`) | Perfil | Límites | Función |
|---|---|---|---|---|
| `controller` | 8765 | — (siempre) | 1 CPU · 256 MB | API, lógica de Chayo, escaleta, memoria, clips, chequeo, páginas web |
| `stt` | 8767 | — (siempre) | 4 CPU · 3 GB · GPU | Transcripción (Whisper `small`, int8_float16 en GPU / int8 en CPU) |
| `gemini` | 8768 | `gemini` | 1 CPU · 512 MB | Voz y respuestas (Gemini Live), generación de texto, investigación, tendencias, control de presupuesto |
| `llm` | 11434 | `local` | 6 CPU · 10 GB | LLM local (Ollama `qwen3:8b`). **Apagado en streams** (consume demasiada RAM) |
| `voice` | 8766 | `voz` | 4 CPU · 8 GB · GPU | Voz local (Qwen3-TTS, ~4.3 GB VRAM). Alternativa a Gemini |

---

## Flujos principales

### 1. Interacción en vivo

```mermaid
sequenceDiagram
    autonumber
    participant M as Streamer (mic)
    participant B as audio_bridge
    participant S as stt
    participant C as controller
    participant G as gemini
    participant H as Audífono

    B->>C: GET /listening (¿OBS transmite o graba?)
    C-->>B: listening = true
    M->>B: "Chayo, ¿qué opinas de…?"
    B->>B: VAD (webrtcvad) + filtro de volumen
    B->>S: POST /transcribe (wav)
    S-->>B: texto
    B->>C: POST /heard
    C->>C: comandos locales (escena, clip, escaleta)<br/>o decisión del cerebro
    C->>G: job de respuesta (persona + memoria + contexto)
    G-->>C: id del stream de audio
    B->>C: GET /chayo/next
    C-->>B: URL del audio
    B->>B: espera a que el streamer haga pausa
    B->>G: GET /stream/{id}
    G-->>B: audio PCM
    B->>H: reproduce (solo el streamer la oye)
```

### 2. Escaleta sin datos inventados

```mermaid
flowchart TD
    A["Generar escaleta<br/>(juego o plática)"] --> B["Contexto real:<br/>memoria con IDs · expediente del juego<br/>· investigación de temas · dinámicas"]
    B --> C["Gemini escribe la escaleta<br/>cada afirmación con etiqueta<br/>{{m:ID}} · {{exp}} · {{inv}}"]
    C --> D["Verificador (2.ª pasada):<br/>parches exactos 'antes → después'<br/>a frases sin respaldo"]
    D --> E{"¿La etiqueta apunta<br/>a una fuente que existe?"}
    E -- "sí" --> F["Se conserva · se registra en 'fuentes'"]
    E -- "no" --> G["Se BORRA (en código)"]
    F --> H["Escaleta final + tarjeta<br/>'¿De dónde sale cada dato?'"]
    G --> H
```

### 3. Después del stream

```mermaid
flowchart LR
    A["OBS deja de<br/>transmitir/grabar"] --> B["Puente espera 3 min"]
    B --> C["post_stream.py (oculto)"]
    C --> D["Transcribe la pista del mic<br/>en GPU (docker stt)"]
    D -- "si vuelve a salir al aire" --> X["Se detiene;<br/>se retoma después"]
    D --> E["reporte_stream.py<br/>números en código"]
    E --> F["Gemini redacta hallazgos"]
    F --> G["Validación: cifras ∈ métricas,<br/>citas ∈ transcripción"]
    G --> H["data/reportes/*.md<br/>/reporte/view"]
    D --> I["/memoria/aprender"]
```

---

## Requisitos

### Hardware (configuración de referencia)

| Componente | Uso |
|---|---|
| CPU de 8+ hilos | Juego + OBS + servicios; WSL limitado a 8 procesadores |
| 16 GB RAM o más | WSL limitado a 8 GB; el chequeo avisa con menos de 6 GB libres |
| GPU NVIDIA (CUDA 12) | Whisper en vivo (~0.6 GB VRAM) y transcripción post-stream; opcional voz local |
| Disco para grabaciones | ~31 GB por hora de grabación (5 h ≈ 160 GB); el chequeo lo calcula con tus grabaciones recientes |
| Micrófono | Cualquiera compatible con WASAPI (referencia: ZOOM P4) |
| Audífono con salida separada | La voz de Chayo sale por un dispositivo que OBS **no** captura (referencia: Astro A50 Voice) |
| Stream Deck (opcional) | Acciones HTTP GET al controller |

### Software

| Software | Versión | Notas |
|---|---|---|
| Windows 11 + WSL2 | — | Ver `.wslconfig` abajo |
| Docker Desktop | Compose v2 | Con soporte GPU (NVIDIA Container Toolkit vía WSL) |
| Controlador NVIDIA | Con CUDA 12 | El contenedor `stt` incluye cuBLAS y cuDNN 9 |
| Python | 3.12 | Para el puente y los scripts del host (`.venv`) |
| OBS Studio | 30+ | WebSocket 5 activado (puerto 4455, con contraseña) |
| Aitum Vertical (plugin OBS) | — | Opcional: escenas verticales para TikTok |
| Social Stream Ninja | — | Opcional: chat en vivo |
| Cuenta de Google AI Studio | — | Llave de Gemini (prepago) |

#### `%USERPROFILE%\.wslconfig` recomendado

```ini
[wsl2]
memory=8GB
processors=8
swap=4GB

[experimental]
autoMemoryReclaim=dropCache
```

---

## Instalación

```powershell
# 1. Clonar
git clone git@github.com:corona-torre/ProducerIA.git
cd ProducerIA

# 2. Secretos
copy .env.example .env
notepad .env          # ver "Variables de entorno"

# 3. Modelos: los servicios montan V:/AI/models (ajusta la ruta en docker-compose.yml)
#    Whisper "small" se descarga solo la primera vez.

# 4. Servicios
docker compose --profile gemini up -d --build

# 5. Puente de audio (host)
py -3.12 -m venv .venv
.venv\Scripts\pip install -r bridge\requirements.txt
.venv\Scripts\python.exe bridge\audio_bridge.py --list    # ver dispositivos

# 6. Verificar
curl http://127.0.0.1:8765/status
curl http://127.0.0.1:8767/health      # "device": "cuda" o "cpu"
curl http://127.0.0.1:8768/health
```

Después crea los accesos directos de **Iniciar Chayo** y **Detener Chayo** apuntando a los
`.vbs` (abren el puente **sin ninguna ventana**, porque la pantalla se transmite en vivo).

---

## Variables de entorno

### `.env` (no se versiona)

| Variable | Obligatoria | Descripción |
|---|---|---|
| `OBS_PASSWORD` | ✅ | Contraseña del WebSocket de OBS |
| `GEMINI_API_KEY` | ✅ (perfil `gemini`) | Llave de Google AI Studio |
| `SSN_SESSION` | ➖ | Sesión de Social Stream Ninja para leer el chat |

### Definidas en `docker-compose.yml`

| Servicio | Variable | Valor por defecto | Descripción |
|---|---|---|---|
| controller | `OBS_HOST` / `OBS_PORT` | `host.docker.internal` / `4455` | OBS en el host |
| controller | `VOICE_BACKEND` | `gemini` | `gemini` o `local` (Qwen3-TTS) |
| controller | `GEMINI_URL` / `GEMINI_PUBLIC_URL` | `http://gemini:8768` / `http://127.0.0.1:8768` | Interno / el que usa el puente |
| controller | `LLM_URL` / `LLM_MODEL` | `http://llm:11434` / `qwen3:8b` | LLM local opcional |
| controller | `SHOW_CONFIG` / `CHAYO_CONFIG` | `/config/show.yaml` / `/config/chayo.yaml` | Configuración |
| controller, gemini | `TZ` | `America/Mexico_City` | Fechas de escaleta y bitácora |
| controller | `HOST_DATA_DIR` | ruta de `data` en Windows | Solo para mostrar rutas en la página |
| stt | `WHISPER_MODEL` | `small` | Modelo de Whisper |
| stt | `WHISPER_DEVICE` | `auto` | `auto` (GPU y respaldo CPU) o `cpu` |
| stt | `WHISPER_THREADS` | `4` | Hilos en CPU |
| stt | `WHISPER_HOTWORDS` | `Chayo` | Refuerza el nombre al transcribir |
| gemini | `GEMINI_MODEL` | `gemini-2.5-flash-native-audio-latest` | Modelo de voz |
| gemini | `GEMINI_VOICE` | `Kore` | Voz |
| gemini | `GEMINI_TEMPERATURE` | `0.4` | Dicción estable |
| gemini | `BUDGET_USD` | `9` | Tope de gasto mensual; al llegar, deja de llamar a la API |
| gemini | `RESEARCH_MODEL` | `gemini-flash-latest` | Investigación y generación de texto |
| gemini | `FIRST_AUDIO_TIMEOUT_S` / `TOTAL_TIMEOUT_S` | `8` / `25` | Tiempos máximos de respuesta |
| gemini | `GEMINI_OBS_TOOLS` | `0` | Herramientas de OBS para Gemini (apagadas: las escenas se manejan localmente) |

### Argumentos del puente (`bridge/audio_bridge.py`)

| Argumento | Defecto | Descripción |
|---|---|---|
| `--mic` | `ZOOM P4` | Micrófono (coincidencia por nombre) |
| `--device` | `Astro A50 Voice` | Salida de la voz de Chayo |
| `--volume` | `0.15` | Volumen de Chayo (los lanzadores usan `0.05`) |
| `--vad-level` | `2` | Agresividad del VAD (0–3) |
| `--min-rms` | `0.006` | Volumen mínimo (descarta voces lejanas) |
| `--silence-ms` | `700` | Silencio que cierra una frase |
| `--pause-s` | `0.8` | Pausa del streamer antes de que Chayo hable |
| `--max-age-s` | `20` | Descarta respuestas viejas |
| `--no-listen` | — | Solo reproduce, no escucha |
| `--list` | — | Lista dispositivos y sale |

---

## Uso diario

```mermaid
flowchart LR
    A["Iniciar Chayo<br/>(menú Inicio)"] --> B["Abrir OBS"]
    B --> C["/escaleta/view<br/>Preparar escaleta"]
    C --> D["CHEQUEO ANTES DE SALIR<br/>todo en verde"]
    D --> E["Transmitir"]
    E --> F["Terminar"]
    F --> G["📊 Reporte<br/>(unos minutos después)"]
```

1. **Iniciar Chayo** desde el menú Inicio (sin ventanas; log en `data/chayo.log`).
2. Abrir OBS.
3. Entrar a **http://127.0.0.1:8765/escaleta/view** → *Preparar escaleta*: juego (detectado o
   escrito) o **plática** (con temas, con tendencias sugeridas o vacía = plática personal).
4. Revisar la tarjeta **CHEQUEO ANTES DE SALIR** y la de **¿De dónde sale cada dato?**
5. Transmitir. Chayo empieza a escuchar sola al detectar stream o grabación.
6. Al terminar, el reporte aparece en **📊 Reporte** (`/reporte/view`).

### Comandos de voz (ejemplos)

| Dices | Qué pasa |
|---|---|
| "Chayo, …" | Pregunta o comentario directo |
| "Chayo, clip" / "márcalo" / "eso es clip" | Marca un clip en la bitácora |
| "Chayo, empieza clip" … "Chayo, cierra clip" | Clip con inicio y fin |
| "Chayo, vámonos a la escena de juego" | Cambia escena (horizontal + vertical) |
| "Chayo, vamos a pausa" / "regresamos" | Macro de pausa / regreso |
| "Chayo, arma la escaleta de plática de 3 horas" | Genera escaleta por voz |

Avanzar bloques de la escaleta se hace desde la página o el Stream Deck (`/escaleta/siguiente`).

### Stream Deck

Todas las rutas aceptan `GET`, así que una acción *Website / HTTP request* basta:
`http://127.0.0.1:8765/scene/Play`, `/macro/<nombre>`, `/panic`, `/marker`,
`/escaleta/siguiente`, `/chayo/event/<evento>`.

---

## Configuración

Todo en `config/`, editable sin tocar código (montado como solo lectura en los contenedores).

| Archivo | Contenido |
|---|---|
| `show.yaml` | Escenas de OBS (clave → escena real), escenas verticales pareadas, fuentes de audio, macros y botón de pánico |
| `chayo.yaml` | Comportamiento: cerebro, empuje de energía, detección de juego, eventos |
| `personaje.md` | Personalidad, forma de hablar y límites de Chayo (prompt de Gemini) |
| `frases.yaml` | Banco de frases: 32 categorías, ≥100 cada una (`{juego}`, `{seg}`, … como marcadores) |
| `dinamicas.yaml` | 24 dinámicas personales para la escaleta (para no quedarse sin tema) |
| `segmentos.yaml` | Segmentos recurrentes del show |

---

## API del controller

Base: `http://127.0.0.1:8765` (solo accesible desde la PC).

<details>
<summary><b>Estado y control</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/status` | Estado general |
| GET | `/listening` | ¿Está escuchando? y motivo |
| GET | `/listen/{mode}` | `auto` · `on` · `off` |
| GET | `/mode/{mode}` | Modo de operación |
| GET | `/panic` | Botón de pánico: pasa a manual |
| GET | `/chequeo` | Chequeo antes de salir |
| POST | `/host/stats` | RAM y disco reportados por el puente |
</details>

<details>
<summary><b>OBS</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/scene/{key}` | Cambia escena (+ vertical) |
| GET | `/macro/{name}` | Ejecuta macro de `show.yaml` |
| GET | `/marker` | Marca clip en la grabación |
| GET | `/clips/recent` | Clips de la sesión |
</details>

<details>
<summary><b>Chayo</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/chayo/say?text=` | Le hace decir algo |
| GET | `/chayo/event/{event}` | Frase de un evento (banco de frases) |
| GET | `/chayo/next` | Siguiente audio en cola (lo usa el puente) |
| GET | `/chayo/status` | Cola y estado de voz |
| GET | `/energy/{state}` | Forzar estado de energía |
| POST | `/heard` | Texto transcrito (lo usa el puente) |
</details>

<details>
<summary><b>Contexto, juego y chat</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/context/window` | Ventana en primer plano (lo usa el puente) |
| GET | `/game?name=` | Fija el juego a mano |
| GET | `/context/state` · `/context` | Juego actual, expediente y contexto |
| GET | `/chat/recent` | Últimos mensajes del chat |
</details>

<details>
<summary><b>Escaleta</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/escaleta/view` | Página de la escaleta |
| GET | `/escaleta/manual` | Manual de uso |
| GET | `/escaleta/generar?formato=juego\|podcast&horas=&juego=&temas=a\|b` | Genera (y verifica) |
| GET | `/escaleta/verificar` | Vuelve a verificar la escaleta activa |
| GET | `/escaleta/tendencias?refrescar=` | Temas en tendencia |
| GET | `/escaleta/state` | Fase, bloque y reloj |
| GET | `/escaleta/iniciar` · `/detener` · `/siguiente` · `/anterior` | Control |
| GET | `/escaleta/fase/{fase}` · `/comodin/{momento}` | Fase / comodín |
| GET | `/escaleta/guardadas` · `/cargar/{nombre}` | Escaletas anteriores |
</details>

<details>
<summary><b>Memoria y reportes</b></summary>

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/memoria` | Lo que Chayo sabe |
| GET | `/memoria/borrar/{id}` | Borra un dato |
| GET | `/memoria/aprender` | Aprende de transcripciones nuevas (cada archivo una vez) |
| GET | `/reporte?nombre=` | Reportes post-stream (lista + Markdown) |
| GET | `/reporte/view` | Página del reporte |
</details>

**Servicio `gemini` (:8768):** `POST /jobs`, `GET /stream/{id}`, `POST /generate`,
`POST /research`, `POST /trends`, `GET /usage`, `GET /health`.
**Servicio `stt` (:8767):** `POST /transcribe`, `GET /health`.

---

## Scripts

| Script | Dónde corre | Qué hace |
|---|---|---|
| `scripts/post_stream.py` | Host (lo lanza el puente) | Orquesta el post-stream: transcribir → reporte → memoria. Log en `data/post_stream.log` |
| `scripts/transcribir_grabaciones.py` | Imagen `stt` (GPU) | Transcribe la pista del micrófono (pista 2 de OBS) de las grabaciones; guarda volumen por frase; se detiene si sales al aire |
| `scripts/reporte_stream.py` | Host | Reporte objetivo con métricas en código y validación de cifras y citas |
| `scripts/analizar_streams.py` | Host | Análisis de estilo sobre varios streams |
| `scripts/generar_frases.py` | Host | Genera/amplía `frases.yaml` con reglas y lista de prohibidas |
| `scripts/unidades_frases.py` | Host | Normaliza unidades en los marcadores de frases |

Transcripción manual de grabaciones:

```bash
docker run --rm --gpus all -e TZ=America/Mexico_City \
  -v "V:/OBS:/rec:ro" -v "V:/AI/models:/models" \
  -v "$PWD/data:/data" -v "$PWD/scripts:/scripts" \
  produceria-stt python /scripts/transcribir_grabaciones.py
```

---

## Datos generados

Todo vive en `data/` (**no se versiona**; es información personal del streamer).

```text
data/
├── transcript.jsonl        # lo que Chayo oyó en vivo
├── transcripciones/        # grabaciones transcritas (mic) con volumen por frase
├── reportes/               # reportes post-stream (.md / .json)
├── memoria/                # lo que Chayo sabe (+ archivos ya aprendidos)
├── escaletas/              # escaleta del día y guardadas
├── dossiers/               # expedientes de juegos (caché de investigación)
├── tendencias/             # caché horaria de tendencias
├── clips/                  # bitácora de clips por sesión
├── analisis/               # análisis de estilo
├── brain.jsonl, chat.jsonl, actions.jsonl, gemini_usage.jsonl
├── record_dir.txt          # carpeta de grabaciones de OBS
└── chayo.log, post_stream.log
```

---

## Recursos y rendimiento

Medido en la PC de referencia:

| Métrica | Valor |
|---|---|
| Transcripción de 7 s de voz | ~0.56 s GPU · ~1.28 s CPU (`temperature=0`, sin reintentos) |
| Consumo en reposo (no al aire) | controller 0.7 % CPU / 51 MB · gemini 0.1 % / 68 MB · stt 0.15 % / 400 MB |
| Primer audio de Gemini Live | ~1.5–3 s |
| Transcripción post-stream | ~14 h de audio en ~40 min (GPU) |
| Grabación | ~31 GB/h |

Medidas que evitan que se trabe el stream:

- El LLM local está **apagado** en streams; su perfil es opcional.
- Los contenedores tienen límites de CPU y RAM, y WSL está acotado.
- El puente corre con prioridad *AboveNormal*.
- Chayo avisa con RAM libre menor a 3 GB y cuando quedan 45 o 15 min de disco.

---

## Costos

| Concepto | Costo |
|---|---|
| Software, modelos locales, Docker | $0 |
| Gemini (prepago) | Tope `BUDGET_USD` mensual; uso típico de centavos por stream. Una escaleta ≈ $0.01, tendencias ≈ $0.007 |
| X/Twitter API | No se usa (≈ $200/mes) |

---

## Seguridad y privacidad

- **Secretos solo en `.env`** (ignorado por git). Nunca en código ni en logs: el log de
  `obsws_python` que imprime la contraseña está silenciado.
- **Puertos solo en `127.0.0.1`**: nada queda expuesto a la red.
- **No versionado:** `.env`, `data/`, grabaciones y referencias de voz (`samples/`, `voices/`,
  `*.wav`), `.venv/`, logs y configuración local de Claude Code. Ver `.gitignore`.
- **La memoria no guarda datos sensibles.** Hay un filtro en código, además del prompt, que
  excluye familia, nombres de personas cercanas, ubicación o región, trabajo, salud, dinero,
  política y religión. Cada dato se puede borrar desde la página.
- **Escucha mínima:** el micrófono solo se transcribe mientras OBS transmite o graba.
- **Reporte objetivo:** describe conducta observable (volumen, silencios, frases) y nunca
  hace diagnósticos ni supone estados internos.

---

## Principios de diseño

1. **Nada inventado.** Todo dato afirmado tiene fuente verificable; lo que no, se vuelve pregunta o se borra.
2. **Ninguna ventana visible.** La pantalla se transmite: el puente y los procesos post-stream corren ocultos (`.vbs`, `CREATE_NO_WINDOW`).
3. **Sin cambios al aire.** No se reinician servicios mientras `/listening` sea `true`.
4. **El streamer manda.** Chayo no cambia escenas sola; los botones existentes del Stream Deck no se tocan.
5. **Nunca suponer el juego.** Solo se detecta lo que viene de una tienda de juegos o está en pantalla completa, y el juego guardado caduca a las 8 h.
6. **Costo cero para todo lo nuevo**, salvo el prepago de Gemini con tope.

---

## Solución de problemas

| Síntoma | Revisa |
|---|---|
| Chayo no habla | `data/chayo.log`; `GET /listening` (¿OBS transmite o graba?); `GET /chayo/status`; volumen `--volume` |
| No entiende lo que digo | `GET :8767/health` (device); `--min-rms` demasiado alto; el mic correcto con `--list` |
| Respuestas lentas | `GET :8768/usage` (¿presupuesto agotado?); RAM libre en `/chequeo` |
| Detecta un programa como juego | Debe venir de una carpeta de juegos o estar en pantalla completa; fija el juego con `/game?name=` |
| El chequeo marca disco en rojo | Libera espacio: necesita GB/h recientes × horas planeadas × 1.1 |
| No aparece el reporte | `data/post_stream.log`; Docker con GPU; que la grabación sea de los últimos 3 días |
| El stream se trabó | Que el perfil `local` (Ollama) esté apagado; límites de `.wslconfig` |

Detener todo: **Detener Chayo** (menú Inicio) y `docker compose --profile gemini down`.

---

## Estructura del repositorio

```text
ProducerIA/
├── bridge/                 # Puente de audio en Windows (mic, audífono, ventana, RAM/disco, fin de stream)
├── controller/
│   ├── app/
│   │   ├── main.py         # API FastAPI
│   │   ├── brain.py        # decide si y qué decir
│   │   ├── chayo.py        # frases, voz, cola de audio
│   │   ├── energy.py       # empuje de energía / entrevistadora
│   │   ├── escaleta.py     # escaleta, verificador y fuentes
│   │   ├── memoria.py      # memoria del streamer con filtros
│   │   ├── context.py      # juego actual y expediente
│   │   ├── clips.py        # bitácora de clips
│   │   ├── preflight.py    # chequeo antes de salir
│   │   ├── chat.py         # Social Stream Ninja
│   │   ├── scene_cmds.py   # órdenes de escena por voz
│   │   ├── macros.py, obs_client.py
│   │   └── static/         # escaleta.html · reporte.html · manual.html
│   └── Dockerfile
├── gemini-live/            # Gemini Live, generación, investigación, tendencias, presupuesto
├── stt/                    # faster-whisper (GPU/CPU)
├── voice/                  # Qwen3-TTS (opcional)
├── tts/, tts-qwen/         # pruebas de voces
├── research/               # herramientas de análisis de formato
├── scripts/                # post-stream, transcripción, reportes, frases
├── config/                 # show, chayo, personaje, frases, dinámicas, segmentos
├── Iniciar-Chayo.vbs/.bat  # lanzador oculto con reinicio automático
├── Detener-Chayo.vbs/.bat
├── docker-compose.yml
├── concepto.md             # concepto original del proyecto
└── .env.example
```
