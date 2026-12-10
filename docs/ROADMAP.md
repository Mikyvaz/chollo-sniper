# Hoja de ruta

Estado del trabajo y siguientes pasos. El detalle de cada tarea (evidencia, archivos, pruebas, aceptación y vuelta atrás) está en [`SNIPER_V2_PLAN.md`](SNIPER_V2_PLAN.md), y los datos que lo justifican en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json). Actualiza este archivo al cerrar cada bloque. Las rutas `core_engine.py`, `sniper.py`… del plan están ahora en `app/`.

## Estado actual

| Bloque | Implementado | Desplegado | Validación funcional pendiente |
|---|---|---|---|
| Saneamiento, iteración 2 (F0.1, F0.2) | sí | sí, 10/12 (`v2026.12.10-iteracion2`) | primera alerta a Discord con el código nuevo |
| Iteración 3 (F0.3, F0.4) | sí | sí, 10/12 17:33 (`v2026.12.10-iteracion3`) | filas de OpenRouter, primera calificación con ejes, `/costes` en Discord, sincronización CeX |
| **4A.1** fiabilidad del motor | sí | sí, 10/12 (`v2026.12.10-iteracion4a1`) | primera reserva liquidada, aplazados recuperados o caducados, aviso `notified_elsewhere` (ver «Aceptación tras desplegar» de 4A.1) |

- **Producción:** etiqueta `v2026.12.10-iteracion4a1-presupuesto` (`a4fd427`), con cuatro servicios sanos (`wallapop-sniper`, `vinted-sniper`, `relister-bot`, `outcome-tracker`) y `multi-sniper` retirado.
- **Plataformas:** Wallapop y Vinted. eBay, Milanuncios, Cash Converters y TodoColección se retiraron del código (18 de 1.052 alertas, ninguna calificada).
- **Desarrollo:** `main` va un paso por delante de producción: etiqueta **`v2026.12.10-iteracion4a1-presupuesto`** (`a4fd427`), dry-run con 612 tests OK, **desplegada el 10/12 a las 18:21 UTC (19:21 en Madrid)** con aprobación del propietario: 612 tests, cuatro servicios *healthy*, configuración sin diferencias; revertir con `tools/deploy.sh v2026.12.10-iteracion4a1 --skip-tests`. Contiene solo el tope mensual de 5 USD en `docker-compose.yml` (los cuatro servicios) y un ajuste de test; la etiqueta `v2026.12.10-iteracion4a1` no se ha tocado.
- **Presupuestos aprobados por el propietario (10/12/2026):** 0,25 USD/día (lo cambia él en `AI_DAILY_BUDGET_USD` de `.env`; **no se ha leído ni verificado**, mientras no lo cambie rige el valor actual, 0,10 USD por defecto si falta), 5 USD/mes (en compose, ya desplegado) y límite externo de Gemini sin cambios. Objetivo futuro: 1–2 EUR/mes. Verificación pendiente tras el despliegue: que el contenedor vea 0,25 y 5 (`tools/cost_report.py` dentro del contenedor) y que `.env` y el entorno coincidan en los cuatro servicios.
- **Radares:** 26 en `config.json`, 11 activos (aplicado en producción el 10/12; el bloque `stores` y las plataformas retiradas ya no están en `data/config.json`). `pokemon_ds_gba` sigue solo en Wallapop. La PS5 está en pausa desde el 26/11 (53 % de las alertas, ninguna calificada como buena).

## Hecho

### 10/12/2026 · 4A.1: fiabilidad del motor (desplegada)

**Despliegue:** `v2026.12.10-iteracion4a1` (`15f2ea9`) el 10/12 a las 18:14 UTC (19:14 en Madrid): 612 tests sobre la etiqueta, cuatro servicios *healthy*, configuración en vivo sin diferencias. Primeros minutos: sin errores, ciclos con «0 nuevos» (sin reevaluación masiva), migración aplicada (huellas de referencia rellenándose), 3 evaluaciones por radar y ninguna reclamación colgada; aún sin llamadas de IA, así que sin reservas que verificar.

**Comprobaciones de producción** (solo lectura, 16:55 UTC, 22 min después de desplegar la iteración 3):
- **Alertas:** ninguna desde las 11:18 UTC, es decir, ninguna con el código de las iteraciones 2 y 3. El embudo no muestra regresión: tras la iteración 2, 68 rechazos de Puerta 1, 9 de visión y 8 de valoración, todos «márgenes insuficientes» contra CeX (no por extras de lote, el cambio de F0.1). Con la proporción de los 7 días anteriores (16 alertas por 85 anuncios que llegan a valoración) se esperaban ≈ 1,5 alertas; ninguna tiene una probabilidad del 15-20 %. La flash (`send_flash_discord_alert`) sigue saliendo antes de la Puerta 1 para accesorios (cámara PSP, GPS, base, tarjeta de memoria, mando): ruido en Discord, no se ha tocado.
- **Feedback F0.4:** 32 calificaciones, todas anteriores (ninguna con `label_source`): sin uso todavía.
- **Coste:** 8 intentos con el código nuevo (7 de Puerta 1 y 1 de visión), todos `estimated`, `model_resolved` exacto, `item_key` 8/8, 0 no verificados. **OpenRouter:** ninguna llamada. `ai_cost_daily` aún sin columnas `*_v2` rellenas (la agregación corre cada 6 h).
- **Tablas nuevas:** `vision_verdicts` +1, `prescreen_decisions` +7 y `ai_tariffs` 1 desde el despliegue.
- **CeX:** espejo de 647 fichas sincronizado por última vez a las 06:00 UTC; la siguiente, ≈ 22:33 UTC (cada reinicio la retrasa 6 h). *Actualización 10/12 18:20 UTC:* el arranque de 4A.1 la ejecutó (591 fichas a las 18:14 UTC); la siguiente toca hacia las 06:14 UTC del 11/12, y un reinicio ahora no la retrasa más (el espejo se considera al día durante 12 h desde la última). Un reinicio **durante** una sincronización la cortaría: desplegar con el espejo ya al día.
- **Escáneres:** ciclos completos sin errores ni bloqueos en Wallapop y Vinted; 35-75 MiB por servicio; disco al 86 %.
- **Presupuesto diario efectivo:** no se ha podido leer (`.env` y el entorno del contenedor están bloqueados por permisos, a propósito). Si `AI_DAILY_BUDGET_USD` no está en `.env`, rige 0,10 USD. **Lo tiene que confirmar el propietario.** Gasto de hoy 0,0199 USD registrado.

**Deduplicación independiente por radar** (`app/evaluation_state.py`, módulo nuevo sin dependencias):
- Tres capas: observación global del anuncio (`market_seen_items`: precio, disponibilidad, huella del contenido y veredicto común: fraude, sin envío, ficha no disponible), evaluación de cada radar (`radar_evaluations`) y aviso (`notification_claims`). Un descarte de un radar ya no impide que otro evalúe el mismo anuncio.
- Reevalúa con rebaja del 15 % y 10 €, con **cruce de cualquier tope del radar** (`max_price`, `direct_buy_max_price`, topes por submodelo) aunque la rebaja sea menor, si el propietario sube el tope, al terminar una reserva y con cambios de contenido (como mucho 3 por anuncio y radar). Reservado y vendido no se evalúan.
- **Sin reevaluación masiva:** las filas anteriores (`first_seen_at` NULL) cuentan como decididas para todos los radares; solo un cambio relevante las reabre. Probado en la copia de producción: 13.514 anuncios de 3 días × 11 radares → 0 reevaluaciones (una escritura única por anuncio para fijar la huella de referencia).
- Aviso único: si dos radares o dos procesos aprueban el mismo anuncio, una reclamación atómica deja pasar solo un aviso (48 h, como `is_duplicate_recent_deal`).
- Vinted: la ficha se guarda 30 min en memoria, así un segundo radar no la vuelve a pedir. Solapamiento real medido: 27 de 30.584 anuncios de 7 días pasan los filtros de título de dos radares (sobre todo `switch_std_lite` con `switch_oled`, `new_3ds_family` y `retro_handhelds`): ≈ 4 Puertas 1 más al día. **Peticiones a marketplaces:** ninguna búsqueda extra; como mucho ≈ 2-3 fichas de Vinted más al día (17 de esos anuncios son de Vinted, menos los que cubre la caché de 30 min), más las reaperturas raras por cruce de tope o cambio de contenido. Los reintentos de ficha siguen siendo 3, ahora espaciados (1 → 15 min) y con token normal; antes eran seguidos y con token prioritario.

**Evaluaciones aplazadas persistentes** (la misma tabla `radar_evaluations`, sin cola aparte): estados `pending`, `evaluating`, `deferred`, `rejected`, `evaluated` y `expired` con motivo, intentos, siguiente intento y caducidad (presupuesto: cada 10 min durante 36 h sin contar intentos; IA: 2 min → 1 h, 6 intentos, 24 h; ficha de Vinted: 1 → 15 min, 3 intentos, 6 h). Reclamación con *compare-and-set* y concesión de 5 min (una reclamación abandonada se recupera sola). La recuperación es **pasiva**: el aplazado se reevalúa cuando su radar lo vuelve a ver en la búsqueda, que da precio y reserva actuales sin peticiones extra; como mucho 3 recuperaciones por sondeo y siempre después de lo nuevo; sin flash repetida ni filtro de antigüedad; ficha de Vinted con token normal (invariante 8). Una caída del proveedor acaba en `expired`, nunca en rechazo. Sustituye a `budget_deferred`, `item_eval_fails` y `details_fail` en memoria.

**Reserva atómica del presupuesto** (`ai_accounting.py`, tabla `ai_budget_reservations`): antes de cada intento facturable, una transacción `BEGIN IMMEDIATE` suma gasto comprometido + reservas pendientes + la cota del intento y, si cabe, reserva; la llamada de red va fuera. La fila de `ai_cost_log` liquida su reserva en la misma transacción (índice único por `reservation_id`). Reservas abandonadas: a los 5 min se cargan como fila `unknown` por su cota, nunca a 0; un coste que llega tarde solo añade la diferencia. El histórico legacy cuenta por el máximo entre lo registrado y la tarifa verificada (o la cota): diciembre pasa de 0,355 USD registrados a **≈ 1,45 USD** efectivos para el tope mensual. **Política de errores revisada:** sin consumo solo 400, 401, 403, 404 y 429 (la guía de facturación de Gemini documenta que una petición fallida con 400 o 500 no se cobra; 429 y los de credenciales o modelo no se procesan); el resto de 4xx, los 5xx, los timeouts y las respuestas 200 **sin uso** se cargan a la cota. El error en el cuerpo de OpenRouter sigue sin consumo (seguro de *zero completion*).

- `PIPELINE_VERSION` = `2026.12.10-iter4a1`. `docker-compose.yml` monta `app/evaluation_state.py` en los cuatro servicios; una prueba exige el mismo tope mensual y el mismo `.env` en todos.
- **Pruebas:** 567 → 612, todas OK (`test_budget_reservation`, `test_evaluation_state`, y `test_cost_history` adaptado). Incluyen 6 procesos compitiendo por el último presupuesto (gana 1, en 3 rondas), 6 procesos reclamando la misma evaluación y el mismo aviso (gana 1), y el `main()` real de Wallapop y Vinted con red, IA y Discord sustituidos.
- **Rendimiento** (copia de producción, contenedor aislado): migración y mantenimiento 0,09 s; anuncio nuevo con 2 radares 1,6 ms y 5 escrituras (antes 0,25 ms y 1); anuncio repetido sin cambios 0,14 ms y 0 escrituras; reserva p50 6,1 ms y p95 7,1 ms por intento de IA; gasto del mes con corrección del legacy 5,5 ms; memoria máxima 53 MiB.
- **Vuelta atrás:** `tools/deploy.sh v2026.12.10-iteracion3 --skip-tests`. Tablas y columnas nuevas se quedan (el código anterior las ignora; probado: su `INSERT OR REPLACE` y su lectura de vistos funcionan sobre el esquema migrado). Los anuncios observados con 4A.1 y aún sin decidir constan como vistos para el código anterior (no se reevalúan). Al volver a 4A.1, lo que escribió el código anterior cuenta como decidido para todos los radares.
- **Aceptación tras desplegar:** `radar_evaluations` crece con estados por radar y ninguna fila queda en `evaluating` más de 5 min; aplazados (`deferred`) que se recuperan o caducan; `ai_budget_reservations` sin pendientes antiguas y cada intento con su `reservation_id`; `/costes` con el mes corregido y las reservas; primera alerta y avisos `notified_elsewhere` si dos radares coinciden.
- **Efecto en el presupuesto al desplegar:** medido con el código nuevo sobre la copia de producción el 10/12 a las 18:30 (Madrid): hoy 0,083 USD efectivos (0,020 registrados) y mes 1,457 USD (0,360 registrados). Con el tope diario por defecto de 0,10 USD, la IA se pausaría el mismo día del despliegue tras unas pocas llamadas; con 0,25 no. con el mes corregido (≈ 1,45 USD el 10/12) y unos 0,15 USD/día, el tope actual de 3 USD se alcanzaría hacia el 20-21/12 (antes del cambio, hacia el 27-28/12). Con la propuesta de 5 USD/mes llegaría a fin de mes; con 0,25 USD/día el diario no corta un día normal.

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

| Iteración | Estado | Tareas | Resultado esperado |
|---|---|---|---|
| 1–2 | desplegada 10/12 | ~~F0.1~~, ~~F0.2~~ y pausas de F1.2. Validación pendiente: primera alerta a Discord con el código nuevo | Datos para evaluar |
| 3 | desplegada 10/12 | ~~F0.3~~ y ~~F0.4~~. Validación pendiente: OpenRouter, `/costes`, CeX, 30 calificaciones con ejes por radar prioritario y conciliar con un extracto por clave y día | Coste real y etiquetas fiables |
| **4A.1** | desplegada 10/12 | ~~Deduplicación por radar~~, ~~aplazados persistentes~~, ~~reserva atómica del presupuesto~~, estructuras para versionar. Topes aprobados (0,25 USD/día, 5 USD/mes); `…-presupuesto` desplegada. Validado a los 3 min: 65 `radar_evaluations` (`rejected`), 3 `ai_budget_reservations` liquidadas, 0 `notification_claims` (aún sin avisos), `cost_report.py` funcional, sin errores en logs, ciclos con «0 nuevos». Pendiente: validar `radar_evaluations`, `ai_budget_reservations`, `notification_claims` e informes de costes tras el despliegue | Sin pérdidas por radar, reinicio o concurrencia |
| **4A.2** | pendiente | *Transactional outbox* para Discord y ntfy en la BD: el aviso se encola en la misma transacción que la decisión, reintentos persistentes con backoff, idempotencia por anuncio y tratamiento de entregas ambiguas (timeout tras enviar: comprobar antes de repetir) | Ningún aviso perdido ni duplicado |
| **4B** | pendiente | Clasificador determinista por tipo de radar (F1.1, consola, juego, componente) en sombra; caché versionada (identificación del producto reutilizable entre radares, decisiones por `criteria_version`, sin reutilizar valoraciones obsoletas); modo observación sin IA (F1.4 `ai_mode: "off"`) | Menos llamadas sin perder alertas |
| — | pendiente | Sincronización CeX basada en la **última ejecución correcta** (guardada en la BD), resistente a reinicios (parte de 4A.2): hoy un reinicio durante la sincronización la corta y el hilo se relanza cada 6 h | Espejo CeX siempre al día |
| — | pendiente | **Sniper Vision Evals** (antes de Bundle Intelligence; diseño abajo) | Modelo y resolución elegidos con datos |
| — | pendiente | **Bundle Intelligence** (F2 motor de lotes en sombra y luego alertas; F3 tablas de liquidez) | Lotes rentables medidos |
| — | pendiente | **Radares 2.0** (F6 radares nuevos con los datos de calificación); **F5** partir `core_engine.py` | Según las métricas |
| — | pendiente | **Diseño conjunto de la web privada** (F4: alertas, costes, veredictos y estados de evaluación de solo lectura): fase de diseño **independiente** del propietario con ChatGPT. **No se diseña ni se implementa aquí** | Diseño aprobado por el propietario |
| — | pendiente | **Implementación de la web**, solo tras aprobar el diseño | Revisión sin abrir la BD |
| — | pendiente | **SniperBrain** (decisiones con los datos de calificación) | Según las métricas |
| — | pendiente | **Inteligencia de mercado y asistente** | Según las métricas |

## Sniper Vision Evals (prioritaria, antes de F2 completo)

Comparar modelos y configuraciones de imagen con verdad humana antes de construir Bundle Intelligence. Diseño (sin ejecutar, sin descargar fotos y sin cambiar el modelo de producción):

- **Reutiliza** `tools/ab_image_resolution.py` (simulado por defecto, `--live` con presupuesto y `log_ai_cost`) convertido en `tools/vision_eval.py`, el prompt de visión de `analyze_and_generate_kit` y `ai_gateway_call` con `call_type="eval"`, `platform="EVAL"` e `item_key`: coste, intentos, latencia y estado salen de `ai_cost_log` sin código nuevo. Sin servicios Docker nuevos.
- **Ruta de evaluación separada:** el gateway salta los modelos con «3.8» y `select_multimodal_model` reescribe 3.8 a 3.5. Hace falta un parámetro solo para evals (lista de modelos explícita) que no toque el enrutado de producción.
- **Muestra:** 40-60 anuncios de `vision_verdicts` + alertas con calificación de ejes (lotes, variantes y casos dudosos). Verdad humana en un JSONL (modelo y variante exactos, inventario con cantidades, autenticidad si es verificable, valor de referencia CeX/P2P). Fotos: máximo 3 por anuncio, descarga única con aprobación, en `data/evals/` fuera de git y borradas al terminar.
- **Candidatos** (según disponibilidad; tarifas a verificar y añadir a `TARIFFS` antes de ejecutar): Gemini 3.5 Flash-Lite (producción), Gemini 3.8 Flash (0,75 / 3,75 hasta el 31/12, 1,50 / 7,50 después), Qwen3.7 Flash y Qwen3.8 Flash por OpenRouter (aceptan imagen; catálogo del 10/12: 0,03 / 0,13 y 0,113 / 0,382).
- **Configuraciones:** 384, 512 y 768 px; foto completa frente a recorte central o del objeto; 1 frente a 3 fotos.
- **Métricas por modelo y configuración:** acierto de variante; inventario del lote (precisión y exhaustividad por artículo, error de cantidades, artículos inventados, omisiones); autenticidad cuando sea verificable; error económico en € y si cambia la decisión de alerta; JSON inválido y `MAX_TOKENS`; latencia p50/p95; coste por anuncio.
- **Presupuesto** propio aprobado por el propietario; las llamadas de evaluación cuentan en el tope mensual.

## Pendientes añadidos en la iteración 2

- ~~Deduplicación independiente por radar~~, ~~recuperación de evaluaciones aplazadas~~ y ~~reserva atómica del presupuesto~~: 4A.1 (sin desplegar).
- Entrega persistente de alertas con reintentos ante fallos de Discord o ntfy: 4A.2.
- Versionado de las cachés de IA por modelo, reglas y criterio de valoración (hoy un cambio de prompt o de reglas reutiliza veredictos antiguos): 4B. 4A.1 ya guarda `criteria_version`, `pipeline_version` y la identificación aparte de la decisión en cada evaluación por radar.
- Validación del clasificador determinista por tipo de radar (consola, juego, componente) con las tablas de F0.2.
- Separar disponibilidad de mercado (el anuncio sigue a la venta) de recuperación del capital propio (lo compré y lo vendí).
- Adelantar el dashboard de solo lectura (F4) para revisar alertas, costes y veredictos sin la BD.
- **Sniper Bundle Intelligence** como función estratégica: valorar lotes completos (F2) sobre la base corregida de F0.1.
- Conjunto de referencia humano progresivo: calificaciones y revisiones manuales que sirvan de verdad para medir clasificador y alertas.

## Pendientes y limitaciones conocidas

- Coste de IA sin conciliar (mecanismo listo, F0.3). Cuenta de Gemini (captura del 10/12/2026, 12/09–10/12/2026, todas las claves API y modelos): consumo bruto 11,86 €, créditos y descuentos 11,86 €, importe neto 0 €; contador mensual 1,24 € sobre un límite de 10 €. El histórico de Sniper (03/11–10/12) es 2,40 USD registrados y **7,23 USD recalculados** con tarifas verificadas (0,43 USD de modelos sin tarifa verificada, a su importe original). Para conciliar: extracto por clave y día (o una clave dedicada a Sniper) y el tipo de cambio; se registra con `cost_report.py --add-statement`.
- `ai_cost_log` (60 días) es la única fuente del coste por anuncio; `ai_cost_daily` no guarda `item_key`.
- La versión de código no se guarda por llamada: las calificaciones guardan `pipeline_version` (constante que hay que subir en cada despliegue) y los modelos usados.
- 4A.1: un aplazado que deja de aparecer en la búsqueda de su radar antes de caducar se pierde (recuperación pasiva, sin peticiones extra). Las identificaciones de visión no se reutilizan entre radares (prompt y caché dependen del radar): 4B.
- La alerta *flash* sale antes de la Puerta 1 y avisa de accesorios que la IA descarta después.
- Tablas heredadas `seen_items` y `vinted_seen_items` (duplicadas en `market_seen_items`) y `cex_cache` vacía: candidatas a borrarse en una migración posterior, con copia previa.
- En producción, `data/` tiene unos 100 MB de copias sueltas sin comprimir y una exportación CSV de 100 MB con datos sensibles, fuera de la rotación de copias.
- El *healthcheck* de Docker solo mide el latido, no si el escáner lee anuncios.
- `ai_text` en `send_discord_alert` se construye y no se usa.
- Las tarifas viven en código (`ai_accounting.TARIFFS`), no en `config.json` como decía el plan: un cambio de precio exige commit y despliegue, y queda versionado. Revisarlas antes del 01/01/2027 (cambio de 3.6 y 3.8 Flash) y en cada cambio de modelo.
