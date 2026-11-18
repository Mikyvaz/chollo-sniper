# Auditoría integral — 18/11/2026: qué está al día, qué no y plan para el siguiente nivel

**Rama:** `plan-fase-3` · **Base:** `e40b07e` + cambios sin commit de la fase A (A-055) · **Producción:** los 5 contenedores corren desde el 17/11 a las 19:18 con ese mismo árbol de trabajo.

**Objetivo:** reunir en un solo documento el estado real del proyecto en todas sus capas (producto, código, pruebas, infraestructura, operación, datos y documentación) y un plan ordenado para subir de nivel en dos ejes:

- **Meticulosidad:** cada cambio se puede trazar, está probado y se puede revertir, y cada cifra que muestra el sistema (margen, nota, coste, valoraciones) es cierta.
- **Eficiencia:** menos IA, menos peticiones y menos trabajo repetido por cada chollo real.

Este documento **no sustituye** al [plan de producto del 17/11](2026-11-17-plan-producto-pulido.md) (notas del 1 al 10, emparejamiento con CeX, coste de la IA y topes). Lo incorpora por referencia: sus puntos se citan como `P0-x`, `P1-x`, etc., y aquí se añade lo que ese plan no cubre.

---

## Resumen

**Lo que está al día**

1. **Dependencias:** fijadas y todas en su última versión publicada (curl_cffi 0.17.0, discord.py 2.7.1, Pillow 13.0.0, requests 2.34.2, aiohttp 3.14.5…).
2. **Producción estable:** 5 de 5 contenedores sanos, 0 reinicios y entre 39 y 198 MiB de RAM.
3. **Verificación:** 332 de 332 tests unitarios pasan en 18 s, en un contenedor aislado sin red. El registro A-001…A-055 anota métricas de antes y después de cada cambio.
4. **Antibaneo y medición:** cubo de tokens con prioridad, planificador adaptativo, `Retry-After`, breakers, métricas por servicio, seguimiento de cada alerta hasta 72 h y muestreo antifraude.
5. **Latencia de publicación a alerta:** mediana de 0,1 min en Vinted. En Wallapop es de 4,5 min (3,7 min en las alertas sonoras), y el límite lo pone su propio índice.

**Lo que no**

1. **Desarrollo y producción son el mismo directorio** (mismo inodo). Cada edición de `config.json` entra en producción en segundos. Si un contenedor se reinicia, carga el código tal y como esté en ese momento, aunque esté a medio editar. Producción corre cambios sin commit de una rama de trabajo, `main` va 55 commits y 15 días por detrás, y no hay etiquetas, CI ni copias automáticas de la base de datos.
2. **Trabajo cerrado en papel pero no en el código:**
   - De los 13 fallos P1 de la auditoría adversarial del 12/11, 9 siguen abiertos y no figuran en el registro.
   - 5 tareas del plan maestro están en producción sin la revisión independiente que el propio plan exige.
   - Las fases B–E del plan del 17/11 están pendientes.
3. **Fallos nuevos, con evidencia de producción:**
   - El tope diario de IA se agotó el 17/11 a las 20:53 y unos 80 candidatos se quedaron sin evaluar en la franja de más actividad.
   - A medianoche, una caché de 60 s mantuvo la pausa y envió 2 avisos falsos de «cortafuegos».
   - El breaker de Milanuncios vuelve a cero con cada petición que sale bien: 44 bloqueos en 16 h y ~60 avisos de salud.
   - 6 posibles duplicados en Discord por conexiones caducadas.
4. **Estructura:**
   - El embudo de cada anuncio está copiado tres veces, en tres `main()` de ~600 líneas que tienen entre un 12 % y un 28 % de cobertura.
   - `core_engine.py` tiene 6.958 líneas.
   - Hay 269 `except Exception` y 125 `try/except/pass`.
   - `config.json` se recarga en caliente sin validar su estructura.
5. **Observabilidad y datos de resultado:**
   - La telemetría de Wallapop solo se conserva unas 36 h.
   - Solo el 1,9 % de las alertas está calificado, así que la precisión del 10/10 no se puede medir.
   - La versión que se guarda con cada alerta no cambia cuando cambia la configuración.
6. **Documentación desfasada:** `AGENTS.md` enlaza un `ROADMAP.md` que ya no existe, describe el modelo pro como activo y omite tablas y módulos.

**Orden recomendado** (detalle en el §5):

1. **Fase 0, red de seguridad (~1–2 días):**
   - separar desarrollo y producción;
   - hacer commit y poner etiqueta a lo desplegado;
   - copia diaria de la base de datos;
   - `.env` con permisos 600;
   - permisos en los comandos del bot;
   - rotación de los logs de Docker.
2. **Fase 1, corrección:**
   - los fallos nuevos N-01 a N-04;
   - los A12 abiertos;
   - la fase B del 17/11, que hace fiable el 10/10.
3. **Fase 2, eficiencia:**
   - la fase C del 17/11 (≈ −65 % de coste de IA estimado);
   - una reserva de presupuesto con cola de aplazados;
   - un embedding más barato y sin colisiones.
4. **Fase 3, estructura:**
   - un pipeline común con tests de caracterización;
   - validación de `config.json`;
   - dividir `core_engine.py`;
   - CI.
5. **Fase 4, observabilidad:**
   - telemetría con retención;
   - calificaciones de un toque para tener datos de resultado;
   - versión de código y de configuración en cada alerta.

---

## 1. Cómo se ha hecho

- **Lectura:** `AGENTS.md`, el plan maestro (11/11), el estado del plan (12/11), el registro A-001…A-055, `AUDIT_CONCLUSION.md` (12/11), el plan de producto (17/11) y los informes del 13 al 17/11.
- **Código:**
  - métricas del árbol sintáctico (tamaño, funciones, manejo de excepciones);
  - `ruff 0.14.5`, instalado en un entorno temporal, con las reglas E9, F, B, BLE, S110/S112, UP, SIM, PERF, C4, DTZ y RET;
  - contraste dirigido de cada hallazgo pendiente con el código actual.
- **Pruebas:**
  - suite unitaria con `tools/run_isolated.sh`, sin red y con una copia de la base de datos: 332/332;
  - cobertura con `coverage 7.10.7`, en el mismo contenedor aislado;
  - una segunda pasada con la base de datos vacía, para medir si los tests dependen de datos de producción.
- **Producción, solo lectura:**
  - `docker compose ps`, `docker stats` y `docker logs --since 16h`;
  - la base de datos abierta con `?mode=ro`;
  - `tools/cadence_report.py --since 12h`.
- **Consultas externas:** versiones en PyPI y fin de soporte de Python (endoflife.date). 0 llamadas a la IA y 0 peticiones a las plataformas.
- **No se ha modificado** código, configuración, base de datos ni contenedores.
- **No se ha podido** leer `.env` ni entrar en los contenedores (`docker exec`): los permisos lo impiden.

---

## 2. Estado en cifras (18/11, 10:45)

| Área | Medida | Lectura |
|---|---|---|
| Producción | 5/5 sanos, 0 reinicios; 39–198 MiB; base de datos de 38 MB + 5 MB de WAL | Estable |
| Alertas (7 días) | 269 (≈38 al día); suenan 33 (≈4,7 al día); 222 de las 269 eran regateos | Mucho ruido antes de la fase A |
| Desde la fase A (17/11, 20:39) | 2 alertas, ambas 9/10 en Vinted, con la IA pausada de 21:00 a 00:00 | Primera señal: medir 48 h |
| Negocio | 809 alertas, 2 compras y 1 venta; 15 calificaciones (1,9 %) | Sin datos de resultado para calibrar |
| Resultado (14 días) | Vinted: 195 de 282 vendidas. Wallapop: 26 vendidas y 117 desaparecidas de 223 | — |
| IA registrada | 0,036–0,100 $ al día; el 17/11, 0,1001 $ con un tope de 0,10 | El gasto real ronda 3,7 veces lo registrado (P0-5) |
| Cadencia *hot* | Wallapop 25,6 s (objetivo ≤20); Vinted 82,7 s (objetivo ≤75) | No cumple el KPI del plan maestro |
| Cadencia *standard* | Wallapop 113 s; Vinted 384 s | Ya se sondean de día (A-049) |
| Publicación → alerta (7 días) | Wallapop p50 4,5 min / p90 57 min; Vinted p50 0,1 min / p90 12 min | Wallapop depende de su índice |
| Tests | 332/332 en 18 s; 331/332 con la base de datos vacía | Casi independientes de producción |
| Cobertura | 47 % en total: text_rules 100, store_breaker 87, logger 79, http_client 74, antiban 73, core_engine 62, fraud_signals 58, outcome_tracker 31, sniper 28, vinted_sniper 22, bot 18, multi_sniper 12 | Los bucles principales casi sin cubrir |
| Código | `core_engine.py`: 6.958 líneas y 172 funciones, solo 18 con tipos; 15 funciones de más de 150 líneas y 8 de más de 300 | — |
| Lint (ruff) | 618 avisos; 0 nombres indefinidos; 269 BLE001, 125 S110, 42 imports sin uso, 1 redefinición | — |
| Dependencias | Todas en su última versión. Python 3.11.18 (soporte hasta el 31/10/2027; la versión actual es la 3.15) | Al día |
| Milanuncios | 44 bloqueos del WAF en 16 h; 0 fotos en 86 de 86 evaluaciones (P1-2) | Sin valor y con ruido |
| Discord | 6 «posible duplicado» en multi-sniper en 16 h | — |
| Git | `main` = `ca2337f` (03/11), 55 commits y +34.156 líneas por detrás; sin etiquetas, CI ni ganchos | — |

---

## 3. Lo que está al día (conservar)

| Área | Qué hay | Dónde |
|---|---|---|
| Verificación | Contenedor efímero sin red, código en solo lectura, copia de la base de datos y sin secretos. El arnés bloquea los sockets externos | [tools/run_isolated.sh](../../tools/run_isolated.sh), [tests/unit/_harness.py](../../tests/unit/_harness.py) |
| Disciplina de cambios | Registro con antes y después, sondas reproducibles y replays sobre alertas reales (`replay_filters`, `replay_pre_cex`, `replay_valuation`) | [registro.md](registro.md), [tools/](../../tools/) |
| Dependencias | `requirements.txt` fijado y al día | [requirements.txt](../../requirements.txt) |
| Red | Una sesión `curl_cffi` por plataforma e hilo, huellas `chrome152`/`safari260` y cabeceras XHR coherentes | [http_client.py](../../http_client.py) |
| Ritmo | `TokenBucket` con tokens prioritarios a crédito, `QueryScheduler` adaptativo, `SecondPagePolicy`, `Retry-After` y breaker por tienda | [antiban.py](../../antiban.py), [sniper.py](../../sniper.py) |
| Secretos | Clave de Gemini en cabecera y `redact_secrets` en los logs | [text_rules.py](../../text_rules.py) |
| Entrega | Discord con reintentos y `message_id`, ntfy en JSON y avisos de salud en un hilo aparte (`HealthNotifier`) | core_engine / antiban |
| Datos | WAL + `busy_timeout`, retención por tabla, caché del vendedor en RAM y en SQLite | `run_db_maintenance` |
| Medición | Métricas por servicio, latencia por etapa, informes de cadencia, latencia, coste y notas 10, seguimiento a 15 min–72 h y muestreo de bloqueados | [tools/](../../tools/), [outcome_tracker.py](../../outcome_tracker.py) |
| Salud de los parsers | `ParserHealthTracker` avisa tras varias respuestas vacías seguidas | [antiban.py](../../antiban.py) |
| Producto | Fase A aplicada: sin regateo, sin modelo pro y Switch 2 con tope de 240 € y guía corregida | A-055 |

---

## 4. Lo que no está al día

### 4.1 Desarrollo y producción comparten directorio (riesgo operativo n.º 1)

`/home/miky/opt_servidor` y `/opt/wallapop-sniper` son el mismo directorio (inodo `17039361` en ambos). Cada contenedor monta desde ahí 10 ficheros sueltos y `config.json`. Consecuencias:

1. **La configuración entra en producción al guardarla.** Una edición de `config.json` (de un agente, de un test o del bot) llega a producción en segundos por la recarga en caliente. A-055 lo aprovechó a propósito, y P3-2 documenta tests que escriben el `config.json` real.
2. **El código entra al reiniciar.** Con `restart: unless-stopped`, si un contenedor cae mientras se edita `core_engine.py`, arranca con el código a medio escribir.
3. **Git cambia producción.** Un `git checkout` o un `git stash` en ese directorio cambia la configuración de producción al instante.
4. **No se sabe qué está desplegado.** Producción ejecuta hoy cambios sin commit (`config.json`, 4 tests y `registro.md`) de una rama de trabajo. `main` no representa lo desplegado, y no hay forma de volver a «lo que corría el día X» salvo con las copias manuales.

Solución: S0.1 y S0.2 (§5).

### 4.2 Documentación desfasada

| Dónde | Qué dice | Realidad | Arreglo |
|---|---|---|---|
| [AGENTS.md:33](../../AGENTS.md#L33) y skill `ejecutar-plan` §3.2 | Leer y actualizar `ROADMAP.md` | Se borró el 14/11 | Apuntar a `docs/estado.md` (S5.4) y al registro |
| AGENTS.md §3 paso 9 e invariante 2 | Flash (pro) para lotes de ≥150 € | `ai.pro_model_enabled: false` desde A-055 | Describir el interruptor y su valor actual |
| AGENTS.md §1 | Notifica por ntfy, Telegram y Discord | Telegram no tiene envío: solo existe la variable en [core_engine.py:64](../../core_engine.py#L64) | Quitarlo o marcarlo como legado |
| AGENTS.md §4 | Incluye `cex_cache` | 0 filas, sin uso desde T1.3. Faltan `seller_profile_cache`, `cex_query_hits`, `ai_eval_cache`, `fraud_log` y `deal_events` | Sincronizar |
| AGENTS.md §6 | `py_compile` de 7 módulos | Hay 12: faltan `outcome_tracker`, `logger`, `http_client`, `text_rules` y `store_breaker` | Lista completa |
| AGENTS.md §2 | Mapa de archivos | No incluye `logger.py`, `healthcheck.py` ni `tools/` | Añadirlos |
| [2026-11-12-estado-plan-maestro.md](2026-11-12-estado-plan-maestro.md) | T2.7, T2.8, T3.2 y T3.3 sin implementar | Se implementaron el 14/11 | Marcarlo como histórico |
| [AUDIT_CONCLUSION.md](../../AUDIT_CONCLUSION.md) (raíz) | 13 fallos P1 | 9 siguen abiertos y ninguno está en el registro (§4.3.2) | S5.3 |
| Agentes | implementador y revisor en `.agents/` y `.claude/` | Copias idénticas (mismo md5), más versiones de Codex y Antigravity. El implementador solo acepta el plan maestro | S5.2 |
| `PIPELINE_VERSION` ([core_engine.py:81](../../core_engine.py#L81)) | `2026.11.17-v1` | Los cambios de `config.json` (A-055) no cambian la versión que se guarda con la alerta | S4.4 |

### 4.3 Trabajo comprometido que sigue abierto

#### 4.3.1 Plan maestro (11/11)

- **Revisión pendiente:** T1.8, T2.7, T3.2, T3.3 y T3.10 tienen la casilla abierta («revisión independiente pendiente») desde el 14/11, pero **están en producción desde el 17/11**: entraron con `29315a3`.
- **T2.6** sigue condicionada a métricas. S3.1 la replantea por mantenibilidad.
- **KPIs del §8 sin alcanzar:**
  - Wallapop *hot*: 25,6 s (objetivo ≤20).
  - Vinted *hot*: 82,7 s (objetivo ≤75).
  - Milanuncios: ≈66 bloqueos al día (objetivo ≤8).

#### 4.3.2 Auditoría adversarial del 12/11, contrastada hoy con el código

| ID | Estado | Evidencia |
|---|---|---|
| A12-01 | **Abierto** | [vinted_sniper.py:426-428](../../vinted_sniper.py#L426) ya pasa la reputación a la escala 0–5 y [fraud_signals.py:935](../../fraud_signals.py#L935) vuelve a multiplicarla ×5 si vale ≤1. Un vendedor de Vinted con reputación 0,2 (1★) queda con 5★ |
| A12-02 | **Abierto** | `STOP_WORDS_CACHE` ([core_engine.py:1347](../../core_engine.py#L1347)) quita «no», «sin», «con» y «ni» de las claves de caché de la Puerta 1 y de la visión |
| A12-03 | **Abierto** | La firma de imagen de la caché de visión usa solo los primeros 4 KB de la primera foto ([core_engine.py:4675](../../core_engine.py#L4675)): reintentar con más fotos devuelve la respuesta anterior |
| A12-04 | **Abierto** | `generate_text_embedding` usa `crc32 & 1` por dimensión ([core_engine.py:1491](../../core_engine.py#L1491)) |
| A12-05 | **Abierto** | `is_duplicate_recent_deal` descarta por título normalizado y precio ±10 € en 48 h, sin mirar el vendedor ([core_engine.py:1869](../../core_engine.py#L1869)) |
| A12-06 | **Abierto** | CeX no comprueba la generación (M4/M5, Mark IV–VII) |
| A12-07 y A12-08 | Sin efecto mientras `offer_sniping: false` (A-055) | Reabrir si se vuelve a activar el regateo |
| A12-09 | **Abierto** | `ACCESSORY_TITLE_PREFIXES` se redefine en [core_engine.py:2441](../../core_engine.py#L2441) (tapa la de [fraud_signals.py:122](../../fraud_signals.py#L122)) e incluye «juego » y «juegos » en todos los radares, también en `pokemon_ds_gba` |
| A12-10 | **Abierto** | Los tres escáneres ignoran el valor que devuelve `send_discord_alert` ([sniper.py:935](../../sniper.py#L935), [vinted_sniper.py:1139](../../vinted_sniper.py#L1139), [multi_sniper.py:676](../../multi_sniper.py#L676)) y no hay cola de reenvío |
| A12-11 | Resuelto (A-049) | ntfy sale desde `send_discord_alert` |
| A12-12 | Resuelto (A-049/A-052) | Las consultas *standard* se sondean de día: 113 s / 384 s |
| A12-13 | **Abierto** | [outcome_tracker.py:376](../../outcome_tracker.py#L376) y [:536](../../outcome_tracker.py#L536) aplican el `LIMIT` antes de saltar las plataformas en espera |

#### 4.3.3 Plan de producto del 17/11

La fase A está aplicada (A-055, sin commit). Las fases B–E están pendientes, y el código lo confirma:

- `webShowBuyPrice` no aparece en ningún sitio (P0-3).
- `min_score` solo está en la firma de `evaluate_deal_math_and_score` (P0-6).
- No se usa `mediaResolution` (P2-1).
- No hay regla «sin fotos» (P1-2).
- El filtro previo sigue tratando «mando» y «juego» como lote ([core_engine.py:4374](../../core_engine.py#L4374), P1-6).
- Flash-Lite sigue contabilizándose a 0,10/0,40 $ ([core_engine.py:626](../../core_engine.py#L626), P0-5).

### 4.4 Hallazgos nuevos

**N-01. La caché del gasto diario no se invalida a medianoche.**

- **Evidencia:** `get_today_ai_cost` guarda el gasto 60 s por conexión, sin tener en cuenta la fecha ([core_engine.py:717](../../core_engine.py#L717), [:735](../../core_engine.py#L735)). El 18/11 a las 00:00:00 (Wallapop) y a las 00:00:19 (Vinted) se registró «CORTAFUEGOS IA ACTIVO… 0,1001 $ / 0,1000 $», con aviso de salud a Discord. La IA siguió pausada hasta un minuto después del cambio de día.
- **Además:** si la consulta `SUM` falla, la función devuelve 0,0, así que el día se queda sin tope. El tope mensual, ante el mismo fallo, pausa.
- **Arreglo:** S1.1.

**N-02. El tope diario se agota en hora punta y los anuncios aplazados se pierden.**

- **Evidencia:** el 17/11 el tope se alcanzó a las 20:53 (Vinted) y a las 21:01 (Wallapop). Hasta medianoche se aplazaron 23 candidatos de Wallapop, 55 de Vinted y 2 de Multi, y la Puerta 1 pasó a dejarlo todo pasar sin evaluar (*fail-open*; 87 líneas en 16 h).
- **Por qué se pierden:** un aplazado no se marca como visto (A-001), pero solo se vuelve a evaluar si reaparece en la primera página de resultados. En las consultas ordenadas por novedad, casi nunca ocurre.
- **Arreglo:** S2.2, que complementa a P0-5.

**N-03. El breaker de Milanuncios no escala.**

- **Evidencia:** `record_success` borra el estado con la primera petición buena ([store_breaker.py:76](../../store_breaker.py#L76)). DataDome bloquea de forma intermitente, así que el contador vuelve siempre a 1. En 16 h hubo 44 bloqueos (30 de 15 min y 14 de 30 min, ninguno más largo), es decir, ≈66 al día frente al objetivo de ≤8 de T1.10.
- **Ruido:** cada «primer» bloqueo y cada recuperación llaman a `send_health_embed` ([multi_sniper.py:326-347](../../multi_sniper.py#L326)): ≈60 avisos en 16 h.
- **Arreglo:** S1.2.

**N-04. Posibles duplicados en Discord por conexiones caducadas.**

- **Evidencia:** 6 «[DISCORD WARN] Posible duplicado … RemoteDisconnected» en multi-sniper en 16 h.
- **Causa:** `HTTP_SESSION` ([core_engine.py:34](../../core_engine.py#L34)) reutiliza conexiones *keep-alive* que Discord ya ha cerrado, en un proceso que envía poco (probablemente los avisos de N-03). El reintento posterior puede publicar dos veces.
- **Arreglo:** S1.3.

**N-05. La telemetría que justifica las decisiones dura unas 36 h.**

- **Evidencia:** `metrics.wallapop-sniper.jsonl` rota a los 10 MB con 3 copias, y la más antigua es del 17/11 a las 07:35. El 97 % de las líneas son `query_completed`.
- **Impacto:** no se pueden comparar semanas (por ejemplo, 7 días antes y después de A-055).
- **Además:** queda un `metrics.jsonl` antiguo (9,3 MB, del 12/11) que ya no se usa.
- **Arreglo:** S4.1.

**N-06. Los logs de Docker no tienen límite y duplican los del proyecto.**

- **Evidencia:** los 5 servicios usan `json-file` sin `max-size` y no hay `/etc/docker/daemon.json`. Wallapop escribió 4,5 MB por stdout en 16 h, además de su propio fichero en `data/logs`.
- **Arreglo:** S0.5.

**N-07. No hay copia automática de la base de datos.**

- **Evidencia:** `data/backups` solo tiene copias manuales previas a los despliegues, en el mismo disco.
- **Impacto:** la base de datos es el único registro de la cartera (compras, ventas y calificaciones).
- **Arreglo:** S0.3.

**N-08. `.env` es legible por cualquier usuario del servidor.**

- **Evidencia:** sus permisos son `-rw-rw-r--`, y contiene las claves de la IA y el token del bot.
- **Arreglo:** S0.4.

**N-09. Los comandos del bot no comprueban quién los ejecuta.**

- **Evidencia:** no hay ninguna comprobación de usuario en el árbol de comandos. [/radares](../../bot.py#L2065) edita `config.json`, que entra en producción en caliente, y [/eliminar](../../bot.py#L2272), [/limpiar_alertas](../../bot.py#L2559) y [/purgar_vistas](../../bot.py#L2791) borran datos. Solo los paneles comprueban que quien pulsa es quien los abrió.
- **Impacto:** si el servidor de Discord tiene más miembros, cualquiera puede usarlos.
- **Arreglo:** S0.4.

**N-10. `config.json` no tiene esquema.**

- **Evidencia:** 20 radares con 21 claves distintas, entre ellas 4 sinónimos de palabras clave (`keywords`, `wallapop_keywords`, `vinted_keywords`, `multi_keywords`).
- **Impacto:** la recarga en caliente ([antiban.py:1283](../../antiban.py#L1283)) acepta cualquier JSON válido. Un tipo erróneo o una clave mal escrita se ignora en silencio o rompe el bucle (`target["min_price"]`), y `int()` trunca los decimales de los topes.
- **Arreglo:** S3.3.

**N-11. El embudo está copiado tres veces y es la parte menos probada.**

- **Evidencia:** los tres escáneres orquestan los mismos 19 componentes (filtros, visto o rebaja, duplicado reciente, vendedor, antifraude, muestreo, pre-CeX, Puerta 1, duplicado semántico, foto, visión, CeX, matemáticas, registro, contexto, aviso sonoro, Discord y ntfy). Lo hacen dentro de `main()` de 598, 601 y 577 líneas, con un 28 %, 22 % y 12 % de cobertura.
- **Impacto:**
  - Al menos 6 correcciones se han tenido que aplicar tres veces (A-024, A-030, A-036, A-045, A-046 y A-049).
  - Dos fallos salieron por olvidar una de las tres copias (A-039 punto 3 y A12-11).
- **Arreglo:** S3.1.

**N-12. `core_engine.py` mezcla diez responsabilidades en 6.958 líneas.**

- **Evidencia:** esquema y migraciones de la base de datos, presupuesto, pasarela de IA, embeddings, cachés, CeX, scrapers de eBay y Milanuncios, puntuación, Discord y ntfy.
- **Arreglo:** S3.2.

**N-13. Errores tragados sin dejar rastro.**

- **Evidencia:** 269 `except Exception` y 125 `try/except/pass` (53 en `core_engine.py` y 27 en `fraud_signals.py`). Dos ejemplos con efecto:
  - Si falla la lectura de la caché de visión, se paga otra llamada sin que quede rastro.
  - `get_today_ai_cost` (N-01).
- **Arreglo:** S3.4.

**N-14. Restos y contradicciones menores en el código.**

- `ACCESSORY_TITLE_PREFIXES` está definida dos veces (F811).
- Variables sin uso en `send_discord_alert` ([core_engine.py:6739](../../core_engine.py#L6739), [:6751](../../core_engine.py#L6751)), restos de T3.6.
- Un valor repetido en un conjunto (B033, [core_engine.py:1457](../../core_engine.py#L1457)).
- 42 imports sin uso y 4 `utcnow()` obsoletos.
- Tablas sin uso que `init_db` y el mantenimiento siguen tocando: `seen_items` y `vinted_seen_items` (12.321 y 12.224 filas, última escritura el 03/11) y `cex_cache` (0 filas).
- **Arreglo:** S3.7.

**N-15. Datos sin normalizar.**

- **Evidencia:**
  - 506 alertas (del 31/10 al 10/11) tienen `alert_context_json` vacío o sin JSON válido, y hacen fallar cualquier `json_extract` agregado que no filtre con `json_valid`.
  - 81 alertas posteriores no tienen `pipeline_version`.
- **Arreglo:** S3.7.

**N-16. El mantenimiento se ejecuta tres veces.**

- **Evidencia:** cada escáner ejecuta cada 6 h `purge_old_kits`, `run_db_maintenance` y `sync_cex_catalog_mirror` ([sniper.py:499-504](../../sniper.py#L499) y equivalentes).
- **Además:** la guarda del espejo («hay alguna ficha sincronizada en las últimas 12 h», [core_engine.py:3058](../../core_engine.py#L3058)) hace que una familia nueva de CeX espere hasta 12 h para sincronizarse.
- **Arreglo:** S2.4.

**N-17. Tests acoplados a producción.**

- **Evidencia:**
  - 10 de los 39 ficheros de `tests/unit` leen el `config.json` real: A-055 tuvo que adaptar 9 tests por un cambio de configuración.
  - 1 test depende del contenido de la base de datos de producción: `TestTopDealsReport` falla con la base de datos vacía.
  - Quedan 42 scripts antiguos en `tests/` sin el arnés, con fallos conocidos, y [tests/test_task33.py](../../tests/test_task33.py) escribe el `config.json` real.
- **Arreglo:** S3.5.

**N-18. No hay CI ni ganchos.**

- **Evidencia:** el repositorio está en GitHub sin `.github/` ni ganchos de git. Los tests y `py_compile` solo se ejecutan si un agente se acuerda.
- **Arreglo:** S3.6.

**N-19. La infraestructura tiene margen de mejora.**

- La imagen base `python:3.11-slim` se referencia por etiqueta, no por *digest*.
- Los contenedores corren como root, así que los ficheros de `data/` quedan a nombre de root.
- Los mismos montajes de ficheros sueltos se repiten en 5 servicios.
- El código se copia en la imagen y además se monta encima.
- Python 3.11 tiene soporte hasta el 31/10/2027, y `discord.py` ya avisa de que `audioop` dejará de existir.
- **Arreglo:** S3.8.

**N-20. No se mide el acierto de las cachés de IA.**

- **Evidencia:** `ai_prescreen_cache`, `ai_eval_cache` y `ai_prompt_cache` tienen funciones que se solapan, y ninguna registra aciertos ni fallos.
- **Impacto:** no se puede saber cuánto ahorran.
- **Arreglo:** S2.5.

---

## 5. Plan para el siguiente nivel

**Formato.** Cada tarea indica qué hacer, los archivos, cómo comprobarlo y de qué depende. Así la pueden ejecutar los agentes `implementador` y `revisor` (con S5.2, que les permite recibir este documento como plan).

**Definición de terminado** (vale para todas):

1. Test que falla antes del cambio.
2. Suite aislada en verde.
3. Replay si la tarea toca filtros, CeX, valoración o nota.
4. Entrada en el registro (`A-056` en adelante).
5. Commit.
6. Despliegue con copia previa de la base de datos y etiqueta.
7. Comprobación del KPI a las 2 h y a las 24 h.

### 5.1 Tabla maestra

| ID | Tarea | Origen | Esfuerzo | Depende de | Decisión tuya |
|---|---|---|---|---|---|
| **Fase 0 — Red de seguridad** | | | | | |
| S0.1 | Separar desarrollo y producción | §4.1 | M | — | **Sí** |
| S0.2 | Lo desplegado es siempre un commit etiquetado | §4.1 | S | S1.6 | No |
| S0.3 | Copia diaria de la base de datos, fuera del servidor y con prueba de restauración | N-07 | S | — | Destino externo |
| S0.4 | `.env` en 600 y comandos del bot solo para el propietario | N-08, N-09 | S | — | IDs autorizados |
| S0.5 | Límite a los logs de Docker | N-06 | S | — | No |
| **Fase 1 — Corrección** | | | | | |
| S1.1 | Presupuesto diario correcto a medianoche y ante fallos | N-01 | S | — | No |
| S1.2 | Breaker de Milanuncios con memoria (o desactivarlo) | N-03 | S | — | **Sí** |
| S1.3 | Discord sin conexiones caducadas | N-04 | S | — | No |
| S1.4 | Cerrar los A12 abiertos | §4.3.2 | M–L | — | No |
| S1.5 | Fase B del 17/11: seguridad del 10/10 | P0-2…P0-6, P1-3, P1-8, P2-5 | L | — | Pregunta en CeX (P0-3) |
| S1.6 | Revisión independiente de T1.8, T2.7, T3.2, T3.3 y T3.10 | §4.3.1 | S | — | No |
| **Fase 2 — Eficiencia** | | | | | |
| S2.1 | Fase C del 17/11: coste de IA | P0-5, P1-1, P1-2, P1-6, P2-1…P2-3 | L | S1.1 | Topes reales |
| S2.2 | Reserva de presupuesto y cola de aplazados | N-02 | M | S1.1, P0-5 | No |
| S2.3 | Embedding con un solo hash por rasgo | A12-04 | S | — | No |
| S2.4 | Un único servicio a cargo del mantenimiento y del espejo de CeX | N-16 | S | — | No |
| S2.5 | Métricas de las cachés de IA y una sola caché visual | N-20, P2-3 | M | S2.1 | No |
| S2.6 | Cuota de Vinted y radares de poco rendimiento | Informe de velocidad §6.2 | S | — | **Sí** |
| **Fase 3 — Estructura y pruebas** | | | | | |
| S3.1 | Pipeline común con tests de caracterización | N-11 | L | S3.5 | No |
| S3.2 | Dividir `core_engine.py` por responsabilidades | N-12 | M | S3.1 | No |
| S3.3 | Esquema y validación de `config.json` | N-10 | M | — | No |
| S3.4 | Política de errores | N-13 | M | — | No |
| S3.5 | Tests independientes de producción y retirada de los antiguos | N-17 | M | — | No |
| S3.6 | CI y gancho de pre-commit | N-18 | S | S3.5 | No |
| S3.7 | Limpieza de código y de datos | N-14, N-15 | S | S0.3 | No |
| S3.8 | Imagen y compose | N-19 | M | S0.1 | Paso a Python 3.13 |
| **Fase 4 — Observabilidad y datos de resultado** | | | | | |
| S4.1 | Telemetría agregada con 90 días de retención | N-05 | M | — | No |
| S4.2 | Informe diario de salud del negocio | — | M | S4.1 | No |
| S4.3 | Etiquetas de resultado: calificación de un toque y etiqueta automática | P3-7 | M | — | No |
| S4.4 | Versión de código y de configuración en cada alerta y cada coste | §4.2 | S | S0.2 | No |
| **Fase 5 — Documentación y proceso** | | | | | |
| S5.1 | `AGENTS.md` al día | §4.2 | S | — | No |
| S5.2 | Una sola definición de agentes y plan como parámetro | §4.2 | S | — | No |
| S5.3 | Un único registro de hallazgos | §4.3.2 | S | — | No |
| S5.4 | Página de estado vivo (sustituye a `ROADMAP.md`) | §4.2 | S | — | No |

### 5.2 Fase 0 — Red de seguridad

**S0.1. Separar desarrollo y producción.**

- **Qué hacer:**
  1. **Producción en su propio worktree.** Producción pasa a un `git worktree` propio, fijado a una etiqueta, y se edita en otro directorio, que es el que se comparte por Samba.
  2. **Configuración de producción como estado.** La configuración que usa producción pasa a `data/config.json`, sin versionar. Se crea a partir de `config.json` en el primer despliegue. Cada guardado del bot deja una copia con fecha y hash en `data/config_history/`. Para llevar un cambio del repositorio a producción, `tools/config_diff.py` muestra la diferencia y se aplica de forma explícita.
  3. **Despliegue con una sola orden.** `tools/deploy.sh <etiqueta>`:
     - comprueba que el árbol está limpio y la suite aislada en verde;
     - copia la base de datos;
     - hace `checkout` de la etiqueta en el worktree de producción;
     - lanza `docker compose up -d --build`;
     - anota etiqueta, SHA y hora en `data/deploys.log`.
  4. **Tests contra el código en desarrollo.** `tools/run_isolated.sh` pasa a usar por defecto el directorio de desarrollo.
- **Archivos:**
  - nuevos: `tools/deploy.sh` y `tools/config_diff.py`;
  - modificados: `docker-compose.yml`, `tools/run_isolated.sh`, `core_engine.CONFIG_PATH`, `AGENTS.md` (traducción de rutas) y la memoria del agente.
- **Comprobar:**
  - editar `config.json` en desarrollo no cambia el `config_hash` que registra producción (S4.4);
  - `git -C <prod> describe` devuelve la etiqueta desplegada;
  - `git -C <prod> status --porcelain` sale vacío.
- **Variante mínima**, si mover el share de Samba no es viable ahora: producción en `/opt/wallapop-sniper-prod` (worktree), y `/opt/wallapop-sniper` se queda como desarrollo. Es el mismo cambio, pero sin tocar el share.
- **Decisión tuya:** rutas, y si el bot sigue editando la configuración en caliente (recomendado: sí, con historial).

**S0.2. Lo desplegado es siempre un commit etiquetado.**

- **Qué hacer:**
  1. Commit de A-055 y del plan del 17/11.
  2. Revisión (S1.6) y merge de `plan-fase-3` en `main`.
  3. Etiqueta `v2026.11.18-1`.
  4. A partir de ahí, `main` es producción, cada despliegue es una etiqueta y esa etiqueta es la `PIPELINE_VERSION` (S4.4).
- **Comprobar:** `git log main..<prod>` sale vacío.

**S0.3. Copia diaria de la base de datos.**

- **Qué hacer:**
  1. `tools/backup_db.sh` con la API de backup de SQLite (el mismo patrón que `run_isolated.sh`), a las 04:00 por cron del host.
  2. Retención: 7 copias diarias y 4 semanales.
  3. `PRAGMA integrity_check` sobre cada copia.
  4. Una copia fuera del servidor.
  5. Prueba de restauración mensual: `run_isolated.sh` apuntando a la copia.
- **Comprobar:** `data/backups/daily/` tiene 7 ficheros y `integrity_check = ok`.

**S0.4. Secretos y permisos.**

- **Qué hacer:**
  1. `chmod 600 .env`.
  2. `DISCORD_OWNER_IDS` en `.env.example`.
  3. Un `interaction_check` global en `bot.tree` que rechace a cualquier otro usuario.
  4. `default_permissions(administrator=True)` en `/radares`, `/eliminar`, `/purgar_vistas`, `/limpiar_alertas`, `/editar` y `/deshacer`.
- **Archivos:** `bot.py` y un test nuevo `tests/unit/test_bot_auth.py`.
- **Comprobar:** una interacción simulada de un usuario no autorizado recibe un mensaje efímero «no autorizado» y no escribe nada.

**S0.5. Límite a los logs de Docker.**

- **Qué hacer:** un bloque `x-logging` (`json-file`, `max-size: 10m`, `max-file: 3`) con anclas YAML en los 5 servicios.
- **Comprobar:** `docker inspect --format '{{.HostConfig.LogConfig}}'`.

### 5.3 Fase 1 — Corrección

**S1.1. Presupuesto diario correcto a medianoche y ante fallos (N-01).**

- **Qué hacer:**
  - La caché guarda también la fecha local y se descarta cuando esta cambia.
  - `log_ai_cost` solo suma a la entrada si la fecha coincide.
  - Si falla la lectura del gasto, se pausa (igual que con el tope mensual).
- **Archivos:** `core_engine.py` (`get_today_ai_cost`, `log_ai_cost`) y `tests/unit/test_monthly_budget.py`.
- **Comprobar:**
  - Con un reloj simulado a las 23:59:30 y 0,1001 $ gastados, a las 00:00:05 el gasto vuelve a 0,0 y el estado es `NORMAL`.
  - Si el `SUM` falla, el estado es `PAUSED`.
  - KPI: 0 avisos de «cortafuegos» entre las 00:00 y las 00:02.

**S1.2. Breaker de Milanuncios con memoria (N-03).**

- **Qué hacer:**
  - `record_success` reduce `failures` en lugar de borrarlo, y solo lo pone a cero tras 6 h sin bloqueos.
  - Avisar solo en el primer bloqueo del día, al llegar al tope y al cerrarse tras más de 6 h.
- **Alternativa inmediata:** `stores.milanuncios.enabled: false` hasta arreglar P1-2 (0 alertas útiles y 0 fotos).
- **Archivos:** `store_breaker.py`, `multi_sniper.py` y `tests/unit/test_store_breaker.py`.
- **Comprobar:**
  - La secuencia bloqueo, éxito, bloqueo… da pausas de 15, 30, 60 y 120 min…
  - Como mucho, 2 avisos al día.
  - KPI: ≤8 líneas `COOLDOWN PREVENTIVO` al día.

**S1.3. Discord sin conexiones caducadas (N-04).**

- **Qué hacer:** si la última petición por `HTTP_SESSION` fue hace más de 30 s, cerrar las conexiones abiertas antes del POST (o usar una sesión propia para Discord con *keep-alive* corto).
- **Archivos:** `core_engine.py` (`_discord_send`) y `tests/unit/test_discord_send.py`, con un servidor local que cierra las conexiones inactivas.
- **Comprobar:**
  - 1 solo POST y 0 avisos de duplicado.
  - KPI: `discord_possible_duplicate` = 0 al día.

**S1.4. Cerrar los A12 abiertos.**

- **Pruebas:** cada uno ya tiene su test de aceptación en [AUDIT_CONCLUSION.md](../../AUDIT_CONCLUSION.md).
- **Orden por impacto:**
  1. **A12-10**, cola de reenvío. Tabla `alert_outbox` con los estados `pending` / `delivered` / `failed` / `digest` y un reintento con espera creciente desde SQLite; `delivery_failed` deja de contar como `alerted`.
  2. **A12-02 y A12-03**, claves de caché. Conservar las negaciones, firmar todas las fotos enviadas y estrenar un espacio de nombres nuevo (`v48`).
  3. **A12-05**, duplicado reciente. Exigir el mismo vendedor o la misma foto.
  4. **A12-01**, reputación de Vinted. Convertir la escala según de dónde venga el dato, no según si vale ≤1.
  5. **A12-13**, `outcome_tracker`. Excluir en SQL las plataformas en espera, como ya hace `check_pending_fraud_samples`.
  6. **A12-09**, juegos en el radar de Pokémon. Prefijos según el tipo de radar y una sola definición en `text_rules.py`.
  7. **A12-06**, generación en CeX (M4–M7 y Mark IV–VII).
  8. **A12-04**, colisiones del embedding (con S2.3).
- **Cierre:** registrar cada uno como `A-056` en adelante.

**S1.5. Fase B del plan del 17/11 (seguridad del 10/10).**

- **Qué hacer:**
  - Aplicar P0-2, P0-3, P0-4, P0-6, P1-3, P1-8 y P2-5 y la nueva escala del §6 de ese plan.
  - Escribir la nota como una función pura, `score_deal(hechos) -> (nota, motivos, versión_de_regla)`, con tests de tabla generados a partir de las 802 alertas históricas.
  - Guardar `score_rule_version` en `alert_context_json`.
- **Comprobar:** los objetivos del plan del 17/11: ≤2 alertas 10/10 al día, ≥80 % vendidas o reservadas en 24 h y ninguna calificada como «mala».

**S1.6. Revisión independiente de lo que ya está en producción.**

- **Qué hacer:**
  - Pasar el `revisor` sobre `5e83b0e` y `efc6da7` (T1.8), `1ade184` (T2.7), `6dbba12` (T3.2), `a716184` (T3.3) y `3162d3d` (T3.10).
  - Prioridad: T2.7 (plazo de SQLite) y T1.8 (presupuesto), porque ya están en marcha.
  - Cerrar las casillas o abrir correcciones.

### 5.4 Fase 2 — Eficiencia

**S2.1. Fase C del plan del 17/11.**

- **Orden:**
  1. P0-5 primero (tarifas reales y topes en dólares reales, comprobados con la consola de facturación), para medir lo demás con cifras verdaderas.
  2. Después P1-2 (sin visión cuando no hay fotos), P1-6 (filtro previo sin el atajo «mando/juego»), P2-2 (reglas de juegos y modelo en el título), P2-1 (`MEDIA_RESOLUTION_LOW`, validado con 10 llamadas) y salidas más cortas.
- **Ahorro estimado por ese plan:** de ≈1,7 $ a ≈0,6 $ reales por semana.
- **Comprobar:** `tools/cost_report.py` con la tarifa corregida y replays sin perder ninguna alerta de 9 o 10.

**S2.2. Reserva de presupuesto y cola de aplazados (N-02).**

- **Qué hacer:**
  1. **Reserva.** Por encima del 80 % del tope diario, solo pasan a la IA los candidatos con pre-CeX de confianza media o alta y un margen estimado igual o superior al tope del 9.
  2. **Cola.** Una tabla `ai_deferred` (plataforma, anuncio, radar, datos y hora). Cuando se reanuda el presupuesto, se vuelven a evaluar los N más prometedores si siguen disponibles; la ficha se pide con token prioritario.
  3. **Sin repeticiones.** Un aplazado no vuelve a pedir ficha, foto ni Puerta 1 en los sondeos siguientes.
- **Archivos:** `core_engine.py` (presupuesto y visión), `init_db`, los escáneres (o `pipeline.py` tras S3.1) y un test nuevo.
- **Comprobar:**
  - Replay del 17/11: los candidatos sin evaluar con nota potencial ≥9 pasan de 80 a 0.
  - KPI: 0 pausas en hora punta con el tope real.

**S2.3. Embedding con un solo hash por rasgo.**

- **Qué hacer:**
  - Un `blake2b(digest_size=8)` por palabra o trigrama da los 64 bits de signo de una vez (1 hash en lugar de 64 `crc32`). Corrige A12-04 y debería bajar el coste por embedding de ≈12 ms (sonda del 11/11) a menos de 1 ms.
  - Versionar el vector: no comparar vectores de versiones distintas; dejar caducar o regenerar los 2.696 actuales.
- **Comprobar:** test M4 ≠ M5, una medición de rendimiento y un test de que no se comparan vectores de versiones distintas.

**S2.4. Un único servicio a cargo del mantenimiento.**

- **Qué hacer:**
  - `run_db_maintenance`, `purge_old_kits` y `sync_cex_catalog_mirror` pasan a ejecutarse solo en `outcome-tracker`, con un candado en la base de datos (tabla `jobs(name, last_run)`).
  - La guarda del espejo se comprueba por cada consulta maestra.
- **Comprobar:** una sola ejecución cada 6 h en los logs; una familia nueva de CeX se sincroniza en la siguiente pasada.

**S2.5. Métricas de las cachés de IA y una sola caché visual.**

- **Qué hacer:**
  - `log_metric("ai_cache", gate=…, hit=…)` en la Puerta 1 y en la visión.
  - Con P2-3, unir `ai_eval_cache` y `ai_prompt_cache` en una caché de hechos visuales que no dependa del precio.
- **Comprobar:** el porcentaje de aciertos por puerta aparece en el informe diario (S4.2).

**S2.6. Cuota de Vinted y radares de poco rendimiento.**

- **Decisiones del [informe de velocidad](../reports/2026-11-17-velocidad.md) §6.2:**
  - quitar de Vinted las consultas sin ninguna evaluación en 72 h,
  - o subir la cuota a 0,36 peticiones/s tras una semana estable.
- **Radar del disco duro:** `hdd_server_storage` es de uso personal y está en *hot* con 34 palabras clave en 5 plataformas, así que consume cuota que necesitan los radares de reventa. Propuesta: pasarlo a *standard*.
- **Comprobar:** `tools/cadence_report.py` con Vinted *hot* ≤75 s.

### 5.5 Fase 3 — Estructura y pruebas

**S3.1. Pipeline común con tests de caracterización.**

- **Qué hacer:**
  1. **Primero, tests de caracterización.** Por plataforma, 30–50 anuncios reales congelados (de `deals` y de los logs), con sus dependencias simuladas (vendedor, CeX e IA). La decisión actual del sistema queda como resultado de referencia.
  2. **`pipeline.py`.** Un `ItemContext` (dataclass) y `evaluate_candidate(ctx, deps)` ejecutan los 19 pasos en un solo sitio, con adaptadores por plataforma (precio, envío, ficha y vendedor).
  3. **Escáneres.** Los tres `main()` se quedan en bucle de captura más adaptador, con menos de 150 líneas cada uno.
  4. **Concurrencia.** No cambia: T2.6 sigue condicionada a métricas.
- **Comprobar:**
  - los tests de caracterización dan lo mismo antes y después;
  - cobertura de `pipeline.py` ≥80 %;
  - cada `main()` tiene menos de 150 líneas.
- **Revisión:** obligatoria.

**S3.2. Dividir `core_engine.py`.**

- **Qué hacer:**
  - Mover el código sin cambiar la lógica a módulos propios: `db.py` (conexión, esquema, migraciones y mantenimiento), `budget.py`, `ai_gateway.py`, `cex.py`, `scrapers/ebay.py`, `scrapers/milanuncios.py`, `scoring.py` y `alerts.py` (Discord y ntfy).
  - `core_engine` los reexporta para que el bot y los tests no cambien.
  - Un commit por módulo, con la suite en verde en cada uno.
- **Comprobar:** `test_deploy_modules.py` cubre los módulos nuevos (o S3.8 monta el código como directorio).

**S3.3. Esquema y validación de `config.json` (N-10).**

- **Qué hacer:**
  - `config_schema.py` comprueba:
    - tipos y rangos;
    - claves permitidas (avisa de las desconocidas);
    - `min_price` < `max_price`;
    - `tier` y plataformas válidos;
    - una sola forma de declarar las palabras clave.
  - Se usa al arrancar, en cada recarga y en `/radares` antes de guardar.
  - Si la recarga falla, se conserva la última configuración buena y se envía un aviso de salud.
- **Tests:**
  - El `config.json` real pasa la validación (test de contrato).
  - Cada error típico se rechaza con un mensaje claro.
  - Los 10 ficheros de tests que hoy leen el `config.json` real pasan a usar una configuración de prueba.

**S3.4. Política de errores.**

- **Qué hacer:**
  1. Un helper `swallow(where, exc)` que registra como mucho una vez por minuto y sitio, y emite la métrica `swallowed_error{where}`.
  2. Sustituir con él los `except … pass` de las rutas críticas: caché de IA, presupuesto, base de datos y alertas.
  3. Reglas BLE001 y S110 de ruff con la cifra actual como línea base, para que no crezcan.
- **Comprobar:** 0 `except … pass` en rutas críticas; `swallowed_error` en el informe diario.

**S3.5. Tests independientes de producción y retirada de los antiguos.**

- **Qué hacer:**
  - Configuración de prueba y base de datos creada con `init_db` en cada test; `TestTopDealsReport` con sus propios datos.
  - Pasar a `tests/unit` lo que tenga valor de los 42 scripts antiguos y borrar el resto.
  - Una sola orden, `tools/test.sh`, que ejecuta `py_compile`, ruff y la suite.
- **Objetivos de cobertura:** `core_engine` ≥70 %, `fraud_signals` ≥70 %, escáneres ≥60 % tras S3.1 y ≥65 % en total.
- **Comprobar:** 332/332 con la base de datos vacía; `tests/` sin scripts que escriban fuera del directorio temporal.

**S3.6. CI y gancho de pre-commit.**

- **Qué hacer:**
  - GitHub Actions con la misma imagen base y `requirements.txt`, `SNIPER_ISOLATED=1` y base de datos vacía. Ejecuta `py_compile`, ruff (F, E9, B y PLE, más la línea base) y la suite unitaria.
  - Un gancho de pre-commit local que haga lo mismo.
- **Depende de:** S3.5.

**S3.7. Limpieza de código y de datos.**

- **Qué hacer:**
  - Una sola `ACCESSORY_TITLE_PREFIXES`, en `text_rules.py` (con A12-09).
  - Quitar las variables muertas y los imports sin uso (`ruff --fix` sobre F401, revisado).
  - Cambiar `utcnow()` por `now(timezone.utc)`.
  - Con copia previa (S0.3):
    - archivar y borrar `seen_items`, `vinted_seen_items` y `cex_cache`;
    - poner `alert_context_json` vacío a `NULL`, con valor por defecto `NULL`;
    - borrar el `metrics.jsonl` antiguo.

**S3.8. Imagen y compose.**

- **Qué hacer:**
  - Anclas YAML comunes (`x-common`) para entorno, volúmenes y healthcheck.
  - Código solo en la imagen y sin montajes de ficheros, de modo que cada despliegue sea una imagen etiquetada con su SHA (o, como mínimo, un único montaje de directorio).
  - Usuario sin privilegios (UID 1000) y `chown` de `data/` una sola vez.
  - Imagen base fijada por *digest*.
  - Plan de paso a Python 3.13 cuando haya CI: probar la suite y `discord.py`.

### 5.6 Fase 4 — Observabilidad y datos de resultado

**S4.1. Telemetría agregada.**

- **Qué hacer:**
  - Una tabla `metrics_hourly` en SQLite (plataforma, consulta, sondeos, candidatos, alertas, p50 y p90 de cadencia y latencia), con 90 días de retención.
  - El detalle en JSONL se rota comprimido y se guarda 14 días.
  - Los informes leen los agregados.
- **Comprobar:** `cadence_report --since 7d` responde.

**S4.2. Informe diario de salud del negocio.**

- **Qué incluye** (a las 21:00, junto al resumen diario):
  - alertas por nota y porcentaje vendidas en 24 h por nota;
  - gasto real y porcentaje del tope;
  - aplazados;
  - cadencia *hot* frente al objetivo;
  - bloqueos por plataforma;
  - duplicados de Discord;
  - errores tragados;
  - aciertos de las cachés.
- **Avisos:** cuando un KPI se salga de rango dos días seguidos.
- **Despliegues:** compara automáticamente las 24 h anteriores y posteriores a cada uno.

**S4.3. Etiquetas de resultado.**

- **Qué hacer:**
  - Reacciones ✅/❌ de un toque en la alerta (P3-7), y pedir la calificación de cada 10/10 a las 24 h.
  - Etiqueta automática a partir de `alert_outcomes`:
    - positiva: «vendida en menos de 2 h sin bajar de precio»;
    - negativa: «eliminada con el vendedor suspendido».
- **Objetivo:** ≥30 notas 10 etiquetadas en 14 días, para que `tools/top_deals_report.py` pueda decidir.

**S4.4. Versión de código y de configuración.**

- **Qué hacer:**
  - `PIPELINE_VERSION` = etiqueta de git o SHA.
  - `config_hash` = sha256 del `config.json` normalizado.
  - Los dos se guardan en `alert_context_json`, `ai_cost_log` y `query_completed`.
  - Cada recarga de la configuración queda en el log con su hash.
- **Comprobar:** las alertas posteriores a un cambio de configuración llevan un hash distinto.

### 5.7 Fase 5 — Documentación y proceso

- **S5.1 `AGENTS.md`:**
  - aplicar las correcciones de la tabla del §4.2;
  - añadir la definición de terminado del §5;
  - apuntar a `docs/estado.md` en lugar de `ROADMAP.md`.
- **S5.2 Agentes:**
  - una sola fuente en `.agents/`, con enlaces simbólicos desde `.claude/`;
  - el implementador recibe la ruta del plan como argumento (hoy solo acepta el plan maestro);
  - formato de tarea común: el de este documento.
- **S5.3 Registro único:**
  - registrar los A12 abiertos en `registro.md`;
  - marcar `AUDIT_CONCLUSION.md` y `2026-11-12-estado-plan-maestro.md` como históricos;
  - mover `AUDIT_CONCLUSION.md` a `docs/audits/`.
- **S5.4 `docs/estado.md`:**
  - una sola página: qué está desplegado (etiqueta y fecha), KPIs actuales frente a objetivos, tareas abiertas por fase y decisiones pendientes;
  - se actualiza al cerrar cada tarea.

---

## 6. KPIs del siguiente nivel

| KPI | Hoy | Objetivo | Cómo medirlo |
|---|---|---|---|
| Cambios en producción sin commit | Sí | 0 | `git -C <prod> status --porcelain` |
| Copia de la base de datos de menos de 24 h, también fuera del servidor | No | Sí | `ls data/backups/daily` + `integrity_check` |
| 10/10 vendidas o reservadas en 24 h | 56 % vendidas, sin plazo (52 de 93, plan del 17/11) | ≥80 % | `alert_outcomes` por nota (S4.2) |
| Alertas 10/10 al día | ≈4,6 (11–17/11) | ≤2, todas fiables | ídem |
| 10/10 etiquetadas | 5 de 105 | ≥30 en 14 días | `tools/top_deals_report.py` |
| Coste real de IA al día | ≈0,24 $ (estimado) | ≤0,10 $ | `cost_report` con la tarifa corregida |
| Pausas por presupuesto en hora punta | 1 (17/11, 3 h) | 0 | `grep "BUDGET ALERTA" data/logs/*.log` |
| Candidatos aplazados sin evaluar | 80 (17/11) | 0 con nota potencial ≥9 | Tabla `ai_deferred` |
| Sondeo *hot* en Wallapop / Vinted | 25,6 s / 82,7 s | ≤20 s / ≤75 s | `tools/cadence_report.py` |
| Bloqueos de Milanuncios al día | ≈66 | ≤8, o tienda desactivada | `grep -c "COOLDOWN PREVENTIVO"` |
| Avisos de salud al día | ≈90 (≈60 en 16 h) | ≤5 | Métrica del `HealthNotifier` |
| Posibles duplicados en Discord | 6 en 16 h | 0 | `discord_possible_duplicate` |
| Cobertura total / escáneres | 47 % / 12–28 % | ≥65 % / ≥60 % | `coverage` en aislado (anexo) |
| Tests que pasan con la base de datos vacía | 331/332 | Todos | Suite con `DB_PATH` vacío |
| `except … pass` en rutas críticas | Sin medir (125 en total) | 0 en las críticas y sin crecer en el resto | ruff S110 con línea base |
| Líneas de cada `main()` de escáner | 577–601 | <150 | Árbol sintáctico |
| Retención de la telemetría | ≈36 h | 90 días agregada | `metrics_hourly` |
| Hallazgos abiertos sin registrar | 9 | 0 | `registro.md` |

---

## 7. Decisiones que te corresponden

### 7.1 Tomadas el 18/11

| Tarea | Decisión |
|---|---|
| S0.1 | **Opción A.** Producción sigue en `/opt/wallapop-sniper` y ejecuta una versión etiquetada. Desarrollo pasa a un `git worktree` aparte, con su propio recurso Samba. `config.json` pasa a `data/`, para que lo que se cambie desde el bot (`/radares`) siga aplicándose al momento sin desplegar código. |
| S0.3 | **Copia externa en el portátil.** La copia diaria con rotación se genera en el servidor, y el portátil la descarga del recurso Samba. Así el servidor no guarda credenciales de ningún destino externo. |
| S1.2 | **Milanuncios en pausa dos semanas**, y después se decide con datos. Cash Converters y TodoColección pasan a una cadencia lenta; eBay se queda como está. |
| S2.6 | **Vinted: primero pedir menos** (el radar del disco duro y las consultas sin candidatos pasan a *standard*) y medir una semana. Si las consultas calientes siguen por encima de 75 s, se sube `rate_per_s` de 0,3 a 0,36 y se vigilan los 403/429 otra semana. |
| S0.4 | **Los comandos del bot solo los puede usar el propietario.** El sistema no los necesita: escribe directamente en la base de datos. |
| Nuevo | **Base de datos de mercado:** se diseña en [`2026-11-18-diseno-base-mercado.md`](2026-11-18-diseno-base-mercado.md) (tareas M0–M6). |

### 7.2 Pendientes

1. **Topes reales de IA** cuando se corrija la tarifa (P0-5). El plan del 17/11 propone 0,30 $ al día y 6 $ al mes mientras no se aplique la fase C.
2. **Paso a Python 3.13** cuando haya CI (S3.8).
3. **Precio real de compra de la PS5 en CeX**, preguntado en tienda (P0-3.3).
4. **Parámetros de la base de datos de mercado** (§11 del documento de diseño).

---

## 8. Lo que no se recomienda (no reabrir sin datos nuevos)

- **Reescribir en asyncio, pasar a microservicios o a Postgres.** SQLite con WAL y 38 MB va sobrado. El cuello de botella son las cuotas de las plataformas y el presupuesto de IA, no la CPU (multi-sniper 0–10 %, el resto por debajo del 2 %).
- **Proxies o un navegador sin interfaz para Milanuncios.** Mismo criterio que el §7 del plan maestro.
- **Un modelo que prediga la reventa.** No hay etiquetas suficientes: primero S4.3.
- **Subir la tasa de peticiones** antes de S2.6 y de tener S4.1.
- **Dividir `core_engine.py` antes de tener los tests de caracterización de S3.1:** sin esa red de seguridad, el riesgo de regresión es alto.

---

## Anexo — Comandos usados (solo lectura)

```sh
# Suite aislada (desde /opt/wallapop-sniper)
tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py'
# Independencia de producción: igual que run_isolated.sh, pero con DB_PATH apuntando a un fichero vacío → 331/332
# Cobertura: coverage 7.10.7 instalado en un directorio temporal montado en /deps (PYTHONPATH=/src:/deps)
python -m coverage run --source=/src --omit='/src/tests/*,/src/tools/*,/src/docs/*' -m unittest discover -s tests/unit -p 'test_*.py'
# Lint (ruff 0.14.5 en un entorno temporal)
ruff check --isolated --target-version py311 --select E9,F,B,PLE,S110,S112,BLE,UP,SIM,PERF,C4,DTZ,RET --statistics *.py tools/*.py
# Cadencia real
python3 -I tools/cadence_report.py --since 12h
# Presupuesto, Milanuncios y Discord
grep -h "BUDGET ALERTA" data/logs/*.log
docker logs --since 16h multi-sniper 2>&1 | grep -c "COOLDOWN PREVENTIVO"
docker logs --since 16h multi-sniper 2>&1 | grep -c "Posible duplicado"
# Desarrollo y producción son el mismo directorio
stat -c '%d:%i %n' /opt/wallapop-sniper /home/miky/opt_servidor
# Base de datos en solo lectura (el host no tiene la CLI de sqlite3)
python3 -I -c "import sqlite3; c=sqlite3.connect('file:/opt/wallapop-sniper/data/sniper.db?mode=ro', uri=True); print(c.execute('select json_valid(alert_context_json), count(*) from deals group by 1').fetchall())"
```
