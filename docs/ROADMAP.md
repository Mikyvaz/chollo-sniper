# Hoja de ruta

Estado del trabajo y siguientes pasos. El detalle de cada tarea (evidencia, archivos, pruebas, aceptación y vuelta atrás) está en [`SNIPER_V2_PLAN.md`](SNIPER_V2_PLAN.md), y los datos que lo justifican en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json). Actualiza este archivo al cerrar cada bloque. Las rutas `core_engine.py`, `sniper.py`… del plan están ahora en `app/`.

## Estado actual

- **Producción:** etiqueta `v2026.12.10-iteracion3` (`1ba1e97`, desplegada el 10/12/2026 a las 17:33), con cuatro servicios sanos (`wallapop-sniper`, `vinted-sniper`, `relister-bot`, `outcome-tracker`) y `multi-sniper` retirado. Incluye el saneamiento y las iteraciones 2 y 3.
- **Plataformas:** Wallapop y Vinted. eBay, Milanuncios, Cash Converters y TodoColección se retiraron del código (18 de 1.052 alertas, ninguna calificada).
- **Desarrollo:** `main` = producción. **Topes de IA sin cambiar** por decisión del propietario (mensual 3 USD; diario en `.env`): con la contabilidad corregida la IA puede pausarse antes (ver «Iteración 3»).
- **Radares:** 26 en `config.json`, 11 activos (aplicado en producción el 10/12; el bloque `stores` y las plataformas retiradas ya no están en `data/config.json`). `pokemon_ds_gba` sigue solo en Wallapop. La PS5 está en pausa desde el 26/11 (53 % de las alertas, ninguna calificada como buena).

## Hecho

### 10/12/2026 · Iteración 3: contabilidad de IA verificable y feedback útil (desplegada)

**Topes (el propietario los deja como están por ahora).** El código antiguo cobraba `gemini-3.5-flash-lite` a 0,10 / 0,40 USD por millón (tarifa de 2.5 Flash-Lite por subcadena «lite»); la tarifa oficial es **0,30 / 2,50**. El gasto real es unas 4 veces el registrado: últimos 7 días 0,26 USD registrados → **1,06 USD** recalculados (≈ 0,15 USD/día); diciembre hasta el 10/12, 0,35 → **1,42 USD**. Con la contabilidad corregida y los topes actuales (mensual 3 USD en `docker-compose.yml`; el diario sale de `.env` y no se ha leído, por defecto 0,10 USD) la IA se pausaría hacia el 27-28/12 por el tope mensual y, si el diario es 0,10 USD, cada tarde por el diario. Opciones: subir los topes (p. ej. 6 USD/mes y 0,25 USD/día) o aceptar las pausas. Diciembre mezcla filas legacy (tarifa antigua) y nuevas: el presupuesto del mes subestima lo ya gastado. Dato que falta: el valor de `AI_DAILY_BUDGET_USD` en `.env`.

- **Despliegue de `v2026.12.10-iteracion3`** (10/12, 16:33 UTC, `tools/deploy.sh`: 567 pruebas OK, copia de la BD, cuatro servicios *healthy*, `data/config.json` sin diferencias). Migración aplicada (columnas nuevas en `ai_cost_log`, `ai_cost_daily` y `alert_feedback`; `ai_tariffs`), `quick_check` correcto, sin errores en los registros. A las 16:43 UTC: 4 llamadas de Puerta 1 con el código nuevo, todas `estimated` con `gemini:gemini-3.5-flash-lite@2026-07-21`, `model_resolved` exacto, 0 no verificadas e `item_key` 4/4 (0,00023 USD cada una). `cost_report.py` sobre la BD de producción (solo lectura): hoy 0,0199 $, mes 0,3555 $ (recalculado 1,4504 $). **Pendiente de aceptación:** filas de visión y de OpenRouter con el código nuevo, primera alerta a Discord tras los despliegues, `/costes` en Discord y sincronización CeX (≈ 22:33 UTC: el reinicio la retrasa 6 h).
- **Comprobaciones en producción tras `v2026.12.10-iteracion2`** (solo lectura, desplegada el 10/12 a las 12:35 UTC; comprobado a las 12:52 y a las 13:24 UTC): `vision_verdicts` (+2), `prescreen_decisions` (+12) y `ai_cost_log` (+14) escriben; `ai_cost_daily` cuadra con el log (2,3998 USD + 13 filas pendientes de agregar); `quick_check` correcto; sin errores SQLite en los registros; los cuatro servicios *healthy*, CPU y memoria bajas (35-65 MiB por servicio); disco al 86 %. **Confirmado:** el seguimiento procesó con el código nuevo el punto de control de 4320 min de `WAL_wzyrdyxvr565` (13:13 UTC, HTTP 200, «reserved», precio y visitas leídos). **Pendientes:** ninguna alerta a Discord desde el despliegue (la última, 11:18 UTC; depende de que aparezca un chollo); espejo CeX sin sincronizar desde las 06:00 UTC (el arranque no sincroniza si hubo una en las últimas 12 h; la próxima, con el temporizador de 6 h, hacia las 18:35 UTC). Cada reinicio retrasa 6 h el mantenimiento y la sincronización.
- **F0.3 contabilidad (`app/ai_accounting.py`, módulo nuevo sin dependencias):**
  - Tarifas por proveedor e id **exacto** con vigencia, fuente y fecha de verificación (tabla `TARIFFS`); la usada en cada llamada se conserva en `ai_tariffs` (inmutable) y en `ai_cost_log.tariff_id`.
  - Sin tarifa por subcadena. Alias (`*-latest`) y modelos retirados enrutados sin precio documentado (`gemini-3.5-flash` → 3.6 Flash) se tarifican por el modelo que devuelve la respuesta (`modelVersion` de Gemini, `model` de OpenRouter); si no, la fila queda **no verificada** y se carga al presupuesto la **cota máxima** de la tabla, con aviso.
  - Unidades de facturación: entrada = `promptTokenCount` (incluye imagen y caché; la caché a su precio) + prompt de herramientas; salida = candidatos + razonamiento (Gemini) o `completion_tokens` (OpenRouter, que ya incluye el razonamiento). `usage.cost` de OpenRouter se guarda como coste **confirmado**.
  - Cada intento del gateway queda en `ai_cost_log` con `request_id`, número de intento, resultado (`ok`, `max_tokens`, `unparsable`, `http_429`, `timeout`…), latencia y `item_key` (Puerta 1, visión y reintento visual en Wallapop y Vinted). Errores 4xx: sin consumo (0 USD). 5xx, timeouts y respuestas ilegibles: consumo **desconocido** con cota (prompt, fotos y salida máxima) cargada al presupuesto.
  - `usd` sigue siendo lo que se carga al presupuesto; aparte, `usd_estimated` (tarifa) y `usd_provider` (proveedor). Las filas anteriores no se modifican (`cost_status` NULL = legacy).
  - `ai_cost_daily` suma aparte las filas nuevas (`calls_v2`, `usd_v2`, `usd_v2_unknown`…; NULL en lo agregado antes de la migración), de modo que el histórico legacy y el nuevo se separan siempre.
- **Informe:** `tools/cost_report.py` (solo lectura, `mode=ro`), `/costes` (nuevo) y la línea de `/estado` usan el mismo informe y las mismas funciones que el cortafuegos (día y mes de Madrid). Histórico = `ai_cost_daily` + filas aún sin agregar en una sola consulta (sin duplicidades aunque el mantenimiento corra a la vez), en días UTC. Desglose por proveedor, modelo, tipo de análisis, radar, plataforma, estado del coste y anuncio; el recálculo con tarifas verificadas se muestra aparte. `/estado` usaba el día UTC; ahora el de Madrid, como el presupuesto.
- **Conciliación:** `cost_report.py --add-statement` guarda extractos del proveedor en `data/ai_billing.json` (bruto, créditos, neto, moneda, periodo y alcance) y el informe los compara con la estimación del mismo periodo, con el tipo de cambio como parámetro explícito (`--usd-per-eur`). Nunca alimenta el presupuesto. La captura del 10/12 (11,86 € brutos en 90 días, créditos 11,86 €, mensual 1,24 €) queda **pendiente**: es de toda la cuenta y los datos de Sniper empiezan el 03/11. Solo como comparación: Sniper estima 1,42 USD en diciembre, del mismo orden que el contador mensual de toda la cuenta (1,24 €).
- **F0.4 feedback:** tres ejes en `alert_feedback` (`identification_ok`, `opportunity_real`, `on_time`: `yes`/`no`/`unknown`, NULL = no preguntado), `quick_action`, `revision`, `item_key`, `label_source` (NULL = anterior a F0.4) y `features_json` (anonimizado: sin URL ni nombre o id del vendedor; versión del pipeline del momento de la alerta y modelos de IA del anuncio). En el panel 📝 Calificar, cuatro botones rápidos: 🎯 Buen chollo, 🐢 Buen chollo pero tarde, 🏷️ Valoración incorrecta y 🚩 Sospechoso (los dos últimos piden el motivo en un clic, con nota opcional). El veredicto clásico y los botones de las alertas antiguas siguen igual. El feedback antiguo no se convierte en etiquetas. `/calificaciones` añade cobertura por radar, acierto de identificación, oportunidad real, «a tiempo» y retraso publicación→alerta.
- `PIPELINE_VERSION` = `2026.12.10-iter3`. `docker-compose.yml` monta `app/ai_accounting.py` en los cuatro servicios.
- **Pruebas:** 515 → 567, todas OK (`test_ai_pricing`, `test_ai_cost_attribution`, `test_cost_history`, `test_feedback_axes`, `test_ai_gateway_only`). Migración probada en una copia de la BD de producción: aditiva, idempotente, 0,07 s, histórico idéntico (2,40073 USD) y las 32 calificaciones intactas.
- **Vuelta atrás:** `tools/deploy.sh v2026.12.10-iteracion2 --skip-tests`. Las columnas y tablas nuevas se quedan (el código anterior las ignora); las filas escritas con el código nuevo conservan `usd` con la tarifa corregida. Tras volver atrás, el agregado antiguo suma también esas filas, cuenta los intentos fallidos (0 USD) en `calls` y deja sin rellenar las columnas `*_v2`: el desglose legacy/nuevo de esos días deja de ser exacto, aunque el total en USD sigue cuadrando.
- **Aceptación tras desplegar** (primer día): valores distintos de `ai_cost_log.model_resolved` (si `modelVersion` llega con sufijo, las filas de `*-latest` quedarían no verificadas y se cargarían a la cota máxima); proporción de filas `cost_status='unverified'` (objetivo ≈ 0); proporción de filas de Puerta 1 y visión con `item_key` (objetivo 100 %); `/costes` y `cost_report.py` con las mismas cifras de hoy y del mes que `/estado`.
- **Ejemplo del informe** (copia de la BD de producción migrada, tope mensual 3 USD; el diario del servicio no se ha leído): hoy 0,0119 $ de 0,10 $; mes 0,3475 $ de 3 $ (recalculado 1,4204 $); últimos 7 días 2915 llamadas, 0,2598 $ registrados → 1,0630 $ recalculados (visión 0,52 $, Puerta 1 0,54 $; Vinted 0,71 $, Wallapop 0,35 $); histórico desde el 03/11 2,4009 → 7,2347 $. Los apartados por estado del coste y por anuncio se llenan con las filas nuevas, tras desplegar.

**Tarifas verificadas el 10/12/2026** (USD por millón, nivel Standard; [precios de Gemini](https://ai.google.dev/gemini-api/docs/pricing), [retiradas](https://ai.google.dev/gemini-api/docs/deprecations), [catálogo de OpenRouter](https://openrouter.ai/api/v1/models)):

| Modelo | Entrada | Salida (incl. razonamiento) | Caché | Notas |
|---|---|---|---|---|
| `gemini-3.5-flash-lite` | 0,30 | 2,50 | 0,03 | Antes registrado a 0,10 / 0,40 |
| `gemini-3.6-flash`, `gemini-3.8-flash` | 0,75 → 1,50 | 3,75 → 7,50 | 0,075 → 0,15 | Cambio el 01/01/2027 |
| `gemini-3.5-flash` | — | — | — | Retirado el 08/10/2026; se enruta a 3.6 Flash sin precio documentado: no verificado salvo `modelVersion` |
| `gemini-flash-lite-latest` | — | — | — | Alias: solo con `modelVersion` |
| `gemini-2.5-flash-lite` | 0,10 | 0,40 | — | |
| OpenRouter `google/gemini-2.5-flash-lite` | 0,10 | 0,40 | 0,01 | |
| OpenRouter `openai/gpt-4o-mini` | 0,15 | 0,60 | 0,075 | |
| OpenRouter `google/gemini-2.5-flash` | — | — | — | **No figura en el catálogo**: sigue en la cadena de respaldo de la visión y probablemente falla; no se ha cambiado (decisión de modelos) |

### 10/12/2026 · Despliegue de `v2026.12.10-iteracion2`

- `tools/deploy.sh`: 515 pruebas OK, copia previa de la BD, contenedores recreados con `--remove-orphans` (`multi-sniper` parado y eliminado), los cuatro servicios *healthy*. Registrado en `data/deploys.log`.
- `config_diff.py --apply` (versión anterior en `data/config_history/…_pre-apply.json`); después `config_diff.py` indica «sin diferencias».
- Comprobado en producción tras el despliegue: ambos escáneres leen anuncios (Wallapop y Vinted, solo los 11 radares activos) sin errores ni bloqueos en los registros; `ai_cost_daily` tiene el mismo total que `ai_cost_log` (2,3998 USD, 4 filas aún sin sumar), `vision_verdicts` y `prescreen_decisions` escriben (2.436 decisiones antiguas copiadas y 3 nuevas completas); `integrity_check` correcto; consumo de CPU y memoria bajo.
- **Sin confirmar todavía:** envío de una alerta real a Discord (no ha habido ninguna desde el despliegue), seguimiento de resultados con el código nuevo (ningún punto de control vencido; el siguiente, hacia las 14:18 UTC) y la sincronización del espejo CeX (última, 06:00 UTC).
- **Vuelta atrás:** `tools/deploy.sh v2026.11.26-componentes --skip-tests` y, para la configuración, restaurar `data/config_history/config_20261210T123527312644Z_26a78f543009_pre-apply.json` en `data/config.json`.
- Este bloque se escribió después de la etiqueta: el código en producción no incluye este cambio de la hoja de ruta.

### 10/12/2026 · Iteración 2: lotes y conservación de datos

Detalle, mediciones y vuelta atrás en [`ITERATION_02_RESULT.md`](ITERATION_02_RESULT.md).

- **F0.1** (`9d68adf`): `evaluate_bundle_cex_bonus` valora cada extra con la plataforma de la consola principal, solo en categorías de juegos o accesorios de CeX, sin consultas genéricas, sin accesorios que ya trae la caja, sin contar dos veces y con efectivo y vale por separado. Límite de extras común a prompt, parser y evaluador. En el histórico, 9 de las 12 alertas que dependían del margen de extras no se habrían enviado con los datos verificables.
- **F0.2** (`28eef84`, `821ae49`, `1409222`): `ai_cost_daily`, `vision_verdicts` y `prescreen_decisions`, sin purga (las decisiones ya cacheadas se copian sin título); agregación idempotente y purga en una sola transacción; `/purgar_vistas` ya no borra el histórico. Migración aditiva comprobada en una copia de la BD de producción.
- **Configuración** (`309ee80`, `69bc453`, solo en el repositorio): 11 radares en pausa; Vinted experimental en `pokemon_ds_gba` en un commit aparte.
- Suite: 467 → 515 pruebas, todas OK.

**Pérdida de datos previa:** los veredictos de visión anteriores a los últimos 30 días y las decisiones de la Puerta 1 anteriores a 7 días ya se habían purgado antes del despliegue; F0.2 conserva todo lo posterior.

### 10/12/2026 · Saneamiento del repositorio

- Tiendas secundarias fuera: `multi_sniper.py`, `store_breaker.py`, sus scrapers de `core_engine.py`, el seguimiento de eBay y el servicio `multi-sniper`. Se conservan los colores, emojis y URLs de esas plataformas para las alertas antiguas de la BD (cubre F1.3 del plan).
- `deploy.sh` espera solo a los cuatro servicios restantes y recrea con `--remove-orphans`, que retira el contenedor `multi-sniper`.
- Código en `app/` (en el contenedor sigue plano en `/app`). Documentación reducida a `README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md`, esta hoja de ruta y el diagnóstico V2 (cubre la parte de documentos de F5).
- Eliminados: `AUDIT_CONCLUSION.md`, `docs/audits/`, `docs/reports/`, los 40 tests heredados de `tests/` (sin arnés; algunos escribían la BD o el `config.json` reales), siete herramientas de un solo uso y los agentes y skills ligados al plan del 11/11 con modelos inexistentes (cubre F0.5). Todo sigue en el historial de git.
- Suite: 491 → 467 pruebas, todas OK. Las que faltan probaban módulos eliminados.

### Hasta el 26/11/2026 (resumen del diario anterior)

- **26/11 · `v2026.11.26-componentes`:** PS5 en pausa; radares de componentes de PC y HDD en modo personal con `alert_rule: "price_cap"` (tope por submodelo, `require_submodel_match`) y `product_kind: "pc_component"` (placas, cajas, disipadores y fuentes no cuentan como despiece).
- **24/11 · `v2026.11.24-vinted-sesion` (A-071):** Vinted dejaba de leer a las 24 h de cada arranque porque caducaba el JWT de sesión; `VintedDocClient` la renueva antes y repite una vez tras `/session-refresh`. Comprobado en producción más de 40 h después.
- **23/11 · `v2026.11.23-vinted.2`:** valoraciones del vendedor de Vinted desde la ficha; lector de catálogo JSON/RSC más robusto; aviso de fallo de lectura.
- **19/11 · `v2026.11.19-gpu-personal.2`:** sesiones HTTP estables y pausas compartidas entre escáner y seguimiento por plataforma, respetando `Retry-After`.
- **18/11 · S0:** separación de desarrollo y producción, despliegue por etiquetas, configuración en vivo en `data/config.json`, copias diarias y tope de logs de Docker.

## Siguientes pasos

Orden del plan V2 (por iteraciones). Las decisiones de radares, topes y presupuesto son del propietario.

| Iteración | Tareas | Resultado esperado |
|---|---|---|
| 1–2 | ~~F0.1~~, ~~F0.2~~ y pausas de F1.2 desplegados el 10/12. Queda confirmar alerta Discord, seguimiento y espejo CeX con el código nuevo | Datos para evaluar |
| 3 | ~~F0.3~~ y ~~F0.4~~ hechos en desarrollo. Antes de desplegar: decisión de topes de IA. Después: conciliar con un extracto por clave y día; 30 calificaciones con ejes por radar prioritario | Coste real y etiquetas fiables |
| 4 | Deduplicación por radar, reserva atómica del presupuesto, recuperación de evaluaciones aplazadas, versionado de cachés y entrega persistente (juntas) | Sin pérdidas ni duplicados |
| 5 | **Sniper Vision Evals** (antes de Bundle Intelligence); **F1.1** clasificador determinista en sombra; **F1.4** `ai_mode: "off"` | Modelo y resolución elegidos con datos |
| 6–8 | **F2** motor de lotes (en sombra, luego alertas); **F3** tablas de liquidez; **F4** dashboard privado de solo lectura | Lotes rentables medidos |
| 7+ | **F5** partir `core_engine.py` (7.000 líneas) en módulos; **F6** radares nuevos | Según las métricas |

## Sniper Vision Evals (prioritaria, antes de F2 completo)

Comparar modelos y configuraciones de imagen con verdad humana antes de construir Bundle Intelligence. Diseño (sin ejecutar, sin descargar fotos y sin cambiar el modelo de producción):

- **Reutiliza** `tools/ab_image_resolution.py` (simulado por defecto, `--live` con presupuesto y `log_ai_cost`) convertido en `tools/vision_eval.py`, el prompt de visión de `analyze_and_generate_kit` y `ai_gateway_call` con `call_type="eval"`, `platform="EVAL"` e `item_key`: coste, intentos, latencia y estado salen de `ai_cost_log` sin código nuevo. Sin servicios Docker nuevos.
- **Ruta de evaluación separada:** el gateway salta los modelos con «3.8» y `select_multimodal_model` reescribe 3.8 a 3.5. Hace falta un parámetro solo para evals (lista de modelos explícita) que no toque el enrutado de producción.
- **Muestra:** 40-60 anuncios de `vision_verdicts` + alertas con calificación de ejes (lotes, variantes y casos dudosos). Verdad humana en un JSONL (modelo y variante exactos, inventario con cantidades, autenticidad si es verificable, valor de referencia CeX/P2P). Fotos: máximo 3 por anuncio, descarga única con aprobación, en `data/evals/` fuera de git y borradas al terminar.
- **Candidatos** (según disponibilidad; tarifas a verificar y añadir a `TARIFFS` antes de ejecutar): Gemini 3.5 Flash-Lite (producción), Gemini 3.8 Flash (0,75 / 3,75 hasta el 31/12, 1,50 / 7,50 después), Qwen3.7 Flash y Qwen3.8 Flash por OpenRouter (aceptan imagen; catálogo del 10/12: 0,03 / 0,13 y 0,113 / 0,382).
- **Configuraciones:** 384, 512 y 768 px; foto completa frente a recorte central o del objeto; 1 frente a 3 fotos.
- **Métricas por modelo y configuración:** acierto de variante; inventario del lote (precisión y exhaustividad por artículo, error de cantidades, artículos inventados, omisiones); autenticidad cuando sea verificable; error económico en € y si cambia la decisión de alerta; JSON inválido y `MAX_TOKENS`; latencia p50/p95; coste por anuncio.
- **Presupuesto** propio aprobado por el propietario; las llamadas de evaluación cuentan en el tope mensual.

## Pendientes añadidos en la iteración 2 (no implementados)

- Verificación de la deduplicación **independiente por radar** (hoy `market_seen_items` es común a todos).
- Entrega persistente de alertas con reintentos ante fallos de Discord o ntfy.
- Recuperación de evaluaciones aplazadas por presupuesto, cuota o caída de la IA.
- Reserva atómica del presupuesto de IA entre procesos.
- Versionado de las cachés de IA por modelo, reglas y criterio de valoración (hoy un cambio de prompt o de reglas reutiliza veredictos antiguos).
- Validación del clasificador determinista por tipo de radar (consola, juego, componente) con las tablas de F0.2.
- Separar disponibilidad de mercado (el anuncio sigue a la venta) de recuperación del capital propio (lo compré y lo vendí).
- Adelantar el dashboard de solo lectura (F4) para revisar alertas, costes y veredictos sin la BD.
- **Sniper Bundle Intelligence** como función estratégica: valorar lotes completos (F2) sobre la base corregida de F0.1.
- Conjunto de referencia humano progresivo: calificaciones y revisiones manuales que sirvan de verdad para medir clasificador y alertas.

## Pendientes y limitaciones conocidas

- Coste de IA sin conciliar (mecanismo listo, F0.3). Cuenta de Gemini (captura del 10/12/2026, 12/09–10/12/2026, todas las claves API y modelos): consumo bruto 11,86 €, créditos y descuentos 11,86 €, importe neto 0 €; contador mensual 1,24 € sobre un límite de 10 €. El histórico de Sniper (03/11–10/12) es 2,40 USD registrados y **7,23 USD recalculados** con tarifas verificadas (0,43 USD de modelos sin tarifa verificada, a su importe original). Para conciliar: extracto por clave y día (o una clave dedicada a Sniper) y el tipo de cambio; se registra con `cost_report.py --add-statement`.
- `ai_cost_log` (60 días) es la única fuente del coste por anuncio; `ai_cost_daily` no guarda `item_key`.
- La versión de código no se guarda por llamada: las calificaciones guardan `pipeline_version` (constante que hay que subir en cada despliegue) y los modelos usados.
- `market_seen_items` es común a todos los radares: un anuncio descartado por un radar queda visto para los demás de la misma búsqueda.
- Tablas heredadas `seen_items` y `vinted_seen_items` (duplicadas en `market_seen_items`) y `cex_cache` vacía: candidatas a borrarse en una migración posterior, con copia previa.
- En producción, `data/` tiene unos 100 MB de copias sueltas sin comprimir y una exportación CSV de 100 MB con datos sensibles, fuera de la rotación de copias.
- El *healthcheck* de Docker solo mide el latido, no si el escáner lee anuncios.
- `ai_text` en `send_discord_alert` se construye y no se usa.
- Las tarifas viven en código (`ai_accounting.TARIFFS`), no en `config.json` como decía el plan: un cambio de precio exige commit y despliegue, y queda versionado. Revisarlas antes del 01/01/2027 (cambio de 3.6 y 3.8 Flash) y en cada cambio de modelo.
