# Arquitectura

Detector de chollos 24/7 en **Wallapop** (ES e IT) y **Vinted** (UE), centrado en consolas, videojuegos y tecnología de alta liquidez. Cruza cada anuncio con los precios de compra de **CeX** (efectivo y vale) y con el valor de reventa entre particulares, filtra fraudes con reglas deterministas, evalúa texto y fotos con IA y avisa por **Discord** y **ntfy**.

Las reglas de operación (entorno, despliegue, invariantes) están en [`AGENTS.md`](../AGENTS.md). Los datos de rendimiento y el plan de trabajo, en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`ROADMAP.md`](ROADMAP.md).

## Estructura del repositorio

```
app/              Código de los servicios (en el contenedor queda plano en /app)
tools/            Despliegue, copias, aislamiento de tests e informes de solo lectura
tests/unit/       Suite unitaria (siempre con tools/run_isolated.sh)
docs/             Arquitectura, hoja de ruta y diagnóstico V2
config.json       Configuración revisada (la de producción es data/config.json)
Dockerfile, docker-compose.yml, requirements.txt
```

## Servicios (`docker-compose.yml`, imagen `boti-sniper:v4.1`)

| Contenedor | Entrada | Qué hace |
|---|---|---|
| `wallapop-sniper` | `app/sniper.py` | Escáner de Wallapop. También lanza el mantenimiento de la BD (cada 6 h) y, cuando toca según `cex_sync_runs`, la sincronización del espejo CeX. |
| `vinted-sniper` | `app/vinted_sniper.py` | Escáner de Vinted (cookies de sesión, envío por país, ficha del vendedor). |
| `relister-bot` | `app/bot.py` | Bot de Discord: comandos (`/radares`, `/cartera`, `/estado`, `/costes`, `/calificar`, `/resultados`…), resumen diario a las 21:00 y botones de las alertas. |
| `outcome-tracker` | `app/outcome_tracker.py` | Vuelve a consultar cada alerta a los 15 min, 1 h, 3 h, 6 h, 24 h y 72 h y comprueba la muestra antifraude a las 24 h. |

Todos montan `data/` (BD, logs, configuración en vivo) y cada `.py` de `app/` en solo lectura (un módulo nuevo necesita su línea en los cuatro servicios; `test_deploy_modules` lo comprueba). El *healthcheck* de Docker comprueba el latido `/tmp/heartbeat` (< 5 min); la salud **funcional** (lecturas, rondas, avisos, CeX) es aparte y solo se observa (`service_health`).

## Módulos (`app/`)

| Módulo | Rol |
|---|---|
| `core_engine.py` | Núcleo: BD (`init_db`, `get_db`, `run_db_maintenance`), `load_config`, CeX (`fetch_cex_live`, espejo `cex_catalog_mirror`), umbrales (`resolve_min_profit`), filtros (`passes_filters`), Puerta 1 (`prescreen_item_text`), Puerta 2 (`analyze_and_generate_kit`), valoración y niveles (`evaluate_deal_math_and_score`, `classify_deal_tier`), extras de lote (`evaluate_bundle_cex_bonus`), deduplicación semántica y alertas (Discord, ntfy, `decide_alert_push`). |
| `ai_accounting.py` | Contabilidad de IA (F0.3), sin dependencias: tarifas oficiales por id exacto con vigencia y fuente, normalización del uso de Gemini y OpenRouter, precio por llamada (estimado, confirmado, no verificado, desconocido o sin consumo), esquema aditivo, agregación diaria, histórico sin duplicidades, informe (`/costes`, `cost_report.py`) y conciliación con extractos. 4A.1: reserva atómica del presupuesto (`reserve_budget`, `settle_reservation`, `sweep_expired_reservations`) y gasto efectivo `budget_spend` = comprometido (legacy corregido) + reservas pendientes. |
| `evaluation_state.py` | 4A.1, sin dependencias: observación global del anuncio (precio, disponibilidad, huella del contenido, veredicto común), decisión y estado de evaluación **por radar** (`radar_evaluations`), aplazados persistentes con backoff y caducidad, reclamaciones con concesión y aviso único entre radares y procesos (`notification_claims`). |
| `notification_outbox.py` | 4A.2, sin dependencias: bandeja de salida persistente de avisos (`notification_outbox`). Un trabajo por destino (Discord, ntfy) y generación, con `job_id` idempotente, reclamación *compare-and-set* con concesión de 90 s, estados `pending`, `sending`, `delivered`, `deferred`, `uncertain` y `failed`, backoff persistente (2 s → 15 min) y `Retry-After` (≤ 15 min), 8 intentos, caducidad a las 6 h y política explícita para entregas ambiguas. Los transportes de red están en `core_engine` (`_outbox_discord_transport`, `_outbox_ntfy_transport`); el módulo solo guarda estado. |
| `service_health.py` | 4A.2, sin dependencias: salud funcional de los cuatro servicios (`service_health`: latido funcional, arranques en 24 h, rondas con y sin lecturas, pausas) e informe `report`/`render` para `/estado` y `tools/health_report.py`. Solo observa: no reinicia ni pide nada. |
| `sniper.py` / `vinted_sniper.py` | Captura y embudo por plataforma. |
| `text_rules.py` | Normalización, clasificador consola / juego suelto / accesorio de la Puerta 0 (`classify_console_listing`), catálogo de motivos de rechazo (`REJECT_REASONS`, 4B), listas de juegos y radares de consola (`VIDEO_GAME_TITLES_AND_TOKENS`, `CONSOLE_RADAR_IDS`) y `ai_mode_off`. |
| `listing_classifier.py` | 4B, puro (solo depende de `text_rules`): clasificador por tipo de radar (consola, juego, componente, otro). `classify` → `reject` (con motivo), `advance` (candidato claro), `lot` (posible lote con el producto) o `ask_ai`, con evidencia y versión de reglas (`RULES_VERSION`), sin puntuaciones. Nunca rechaza solo por términos de accesorio o juego si el producto principal puede venir incluido; 5A (`.4`): un rechazo por accesorio, caja vacía, juego suelto o categoría pasa a `ask_ai`/`lot` si la descripción afirma que incluye el producto principal (`main_product_included`: verbo de inclusión o participio junto al producto, en la misma frase y sin negación). 5B.1 (`clf-2026.12.12.1`): «leggere descrizione»/«lire l annonce» ya no rechazan por sí solas (un `advance` pasa a `ask_ai`); manuales y bolsas de guardado se rechazan como `accessory` y los títulos ajenos sin señal de juego como `not_main_product` en vez de `loose_game`. `scanner_gate` aplica la política de `config.json → classifier` (todo apagado salvo la sombra) y no lanza nunca. |
| `bundle_engine.py` | 6A, puro (solo `text_rules` y `listing_classifier`; `core_engine` solo dentro de funciones). Núcleo determinista de lotes, independiente del proveedor de IA: `detect_bundle`/`scanner_shadow` (detección temprana con tipo de lote y modo de evidencia), política de topes de lote (`config.json → bundles`, apagada) y `search_coverage`; inventario (`BundleItem`, `Inventory`: `inventory_from_text`, `inventory_from_structured`, `inventory_from_vision_queries`, `merge_inventories`, `normalize_inventory` con las reglas de qué no cuenta); valoración por artículo (`PriceQuote`, `cex_quotes_from_db` sobre el espejo con las funciones F0.1, `value_item` con compatibilidad de categoría, plataforma, variante, color, caja y estado); estrategias A/B/C/D en tres escenarios (`compute_strategies`, `evaluate`, `summary_lines` para Discord); persistencia aditiva (`save_evaluation`, `record_item_sale`, `realized_results`, `rollback_schema`) y `legacy_view` del motor antiguo. Es dueño de las tablas de plataformas de extras que importa `core_engine` (`evaluate_bundle_cex_bonus` no cambia). 6B (`bundle-2026.12.13.1`): identifica con `product_catalog`, marca las fichas anómalas con `catalog_intel.price_issue`, acepta cotizaciones P2P (`p2p_value`) junto a las de CeX y añade la estrategia E (vender el lote entero; solo con referencia comparable y nunca como mejor estrategia). |
| `product_catalog.py` | 6B, puro (sin dependencias): **el** catálogo de productos. Plataformas y variantes canónicas (Nintendo, PSP, Vita), ~200 juegos con id canónico y alias ES/EN/FR/IT, franquicias, accesorios, ediciones, reproducciones, *flashcarts*, *multicarts*, digitales y cajas vacías; `identify`, `find_titles`, `match_cex_box` (ficha CeX por identidad) y `condition_state`. Lo desconocido queda desconocido. Los alias se compilan al primer uso. |
| `vision_adapter.py` | 6B (depende de `bundle_engine` y `product_catalog`): salida visual v2 de cualquier proveedor → inventario con procedencia por campo (`observed`, `inferred`, `seller_claim`, `buyer_confirmed`, `unknown`); JSON inválido o truncado, campos desconocidos, contradicciones e inyección. Apagado (`bundles.vision_adapter`); hoy solo lo usan `tools/vision_eval.py` (esquema) y las pruebas. |
| `catalog_intel.py` | 6B (solo `product_catalog`; lo importa `core_engine` dentro de la sincronización CeX): cuarentena de fichas (`price_issue`, `classify_row`, `audit_mirror`), cola de productos por catalogar con prioridad (`catalog_queue`) y ampliación selectiva del espejo (`plan_expansion`, `run_expansion`), apagada (`config.json → cex_catalog_expansion`). |
| `p2p_value.py` | 6B (solo `product_catalog`): referencias P2P desde datos locales con tipo de evidencia (`observations_from_db`, `P2PIndex`, `aggregate` robusto con MAD, liquidez y marca de precios truncados por el tope del radar). Un anuncio desaparecido no es una venta y un lote no da precio de componente. Solo lo usan herramientas y pruebas. |
| `lot_search.py` | 6C preparación (solo `product_catalog` y `p2p_value`): familias de búsquedas de lotes, topes de lote, plan de consultas (`query_plan`, todo apagado: `config.json → lot_search`) y salida de oportunidad estructurada (`opportunity_record`, `commercial_view`; nunca envía avisos). Solo lo usan herramientas y pruebas. |
| `fraud_signals.py` | Antifraude de coste cero: perfil del vendedor (`enrich_seller_profile`), reputación, coherencia de precio, teléfonos camuflados y huellas de imagen. |
| `antiban.py` | Rate limiter adaptativo, salud de parsers, `TokenBucket` y `QueryScheduler` (cadencias por cuota, reparto adaptativo; estado en `data/scheduler_state.<plataforma>.json`). |
| `http_client.py` | Cliente HTTP sobre `curl_cffi` con timeouts, reintentos y pausas compartidas por plataforma (`Retry-After`). |
| `outcome_tracker.py` | Seguimiento de alertas y de la muestra antifraude; edita en Discord las alertas reservadas o vendidas. |
| `bot.py` | Bot de Discord. |
| `logger.py` | Logs y métricas JSONL (`data/logs/metrics.<servicio>.jsonl`). |
| `healthcheck.py` | Control de salud de Docker. |

## Embudo de un anuncio

1. **Captura:** cada consulta se sondea según `QueryScheduler` (`config.json → scheduling`). Si la cuota (`rate_per_s`) no da para todas, todas las cadencias se alargan en la misma proporción. La 2.ª página de Wallapop se deja de pedir en consultas que la traen vacía (`SecondPagePolicy`).
2. **Puerta 0, observación y filtros locales:** `evaluation_state.observe` anota el anuncio en `market_seen_items` (solo si es nuevo o cambia precio, disponibilidad o huella) y `decide` resuelve por radar: nuevo, rebaja (15 % y 10 €), cruce de un tope del radar, fin de reserva, cambio de contenido (≤ 3; 4A.2: la huella va por partes, título y cuerpo, y solo se comparan las presentes en ambas observaciones: que falte la descripción o cambie el formato no es un cambio), aplazado vencido o nada; reservado, vendido y veredicto común (fraude, sin envío) no se evalúan. `plan` ordena lo nuevo y añade como mucho 3 aplazados; `claim` reclama la evaluación (*compare-and-set*, concesión de 5 min). Después, `passes_filters` + `text_rules` (juegos y accesorios sueltos fuera), rango de precio, `global_blacklist` y la lista negra del radar. Cada salida del embudo cierra la evaluación (`reject`/`approve`/`defer`/`unavailable`/`observe_only`) con su etapa, motivo y, desde 4B, **código de motivo** (`reason_code`, catálogo `text_rules.REJECT_REASONS`): `passes_filters(..., why={})` dice por qué rechaza (precio fuera de rango, categoría, accesorio, juego suelto, embalaje, roto, fraude, lista negra, modelo ausente, tope de submodelo) sin cambiar el booleano; las demás etapas llevan su código por defecto (`STAGE_REASON_CODES`).
   - **4B, clasificador** (`listing_classifier.scanner_gate`, tras la antigüedad en Wallapop y tras los filtros con descripción en Vinted): en sombra guarda su veredicto en `outcome_json.clf` junto a la decisión real (`outcome_json.p1`, `outcome_json.flash`). Con aprobación, `enforce_reject` cierra los `reject` en la etapa `classifier` sin Puerta 1, `bypass_prescreen` salta la Puerta 1 en los `advance` (no compensa con los datos de 4B) y `flash_filter` suprime la *flash* sin producto principal.
   - **6A, lotes en sombra** (`bundle_engine.scanner_shadow`, antes de `passes_filters`; en Vinted antes de 1A con el título y antes de 1B con la descripción): anota `outcome_json.bundle` (tipo de lote, modo de evidencia, señales, artículos estimados y ventana de captura respecto al tope individual y al de lote). No cambia ninguna decisión ni lanza nunca; `bundles.caps_enabled` está apagado.
   - **4B, `ai_mode: "off"`** (radar de observación, F1.4): tras los filtros, el anuncio se cierra como `observed` (etapa `observation`) con la clasificación y sin vendedor, Puerta 1, visión, embeddings, CeX ni avisos; en Vinted, además, sin pedir la ficha. `prescreen_item_text` y `analyze_and_generate_kit` también se niegan (defensa en profundidad).
3. **Cola *fast-lane*:** primero el mayor descuento relativo (`price / max_price`).
4. **Vendedor y antifraude:** `enrich_seller_profile` (Wallapop 0-100 → 0-5), `seller_reputation`, cuentas nuevas sin ventas, caja vacía y fotos reutilizadas (`seen_image_hashes`). `should_block` o riesgo ≥ 4 descarta sin gastar IA; el 10 % se guarda en `fraud_samples` para medir falsos positivos.
5. **Alerta *flash*** (`notifications.flash_mode`, `off` por defecto): antes de la IA, si `price <= direct_buy_max_price` y el vendedor es fiable.
6. **Pre-CeX:** `pre_gate_cex_offer_margin` contra el espejo local con el umbral de `resolve_min_profit`.
7. **Puerta 1 (texto):** `prescreen_item_text` con `gemini-3.5-flash-lite` (respaldo OpenRouter), en caché `ai_prescreen_cache`. Toda llamada de pago pasa por `ai_gateway_call` (un test recorre el AST): antes de cada intento reserva su cota en `ai_budget_reservations` (`BEGIN IMMEDIATE`, sin transacción abierta durante la red) y anota el intento en `ai_cost_log` con el anuncio (`item_key`) y su `reservation_id`, liquidando la reserva en la misma transacción. Sin presupuesto, cuota o IA, el anuncio queda aplazado para ese radar (nunca rechazado). 5A: con `strict_models=True` (solo evaluaciones) usa únicamente los modelos dados, sin cadena por defecto ni respaldos, y `cache_mode="off"` no lee ni escribe `ai_prompt_cache`; `meta` devuelve el modelo pedido, usado y resuelto.
8. **Deduplicación semántica:** embeddings locales de 64 dimensiones (hashing, coste 0) por vendedor y entre plataformas.
9. **Puerta 2 (visión):** hasta 3 fotos a `ai.image_max_dim` (384 px, JPEG Q76); estado, originalidad, extras y modelo. `select_multimodal_model` solo usa `gemini-3.5-flash` en lotes complejos de ≥ 150 €.
10. **Valoración:** CeX (efectivo/vale/venta) + extras de lote + valor P2P → nota y **nivel** (1 arbitraje CeX, 2 chollo P2P con colchón CeX, 3 reventa P2P). Los radares `alert_rule: "price_cap"` (componentes, HDD) aprueban por tope de submodelo.
11. **Alerta (4A.2):** `send_discord_alert` prepara los mensajes (sin secretos) y confirma en **una** transacción: `claim_notification` (48 h; si otro radar o proceso ya lo tiene, la evaluación se cierra como `notified_elsewhere`), `deals`, el contexto de la alerta, la decisión `alerted` del radar y los trabajos de `notification_outbox`. Si algo falla antes del commit no queda nada y la evaluación vuelve a `pending`. Después, `dispatch_notification_jobs` entrega cada destino por separado (hasta 3 rondas rápidas en línea; lo demás lo reintenta el barrido de los escáneres cada 15 s). La oportunidad se conserva aunque no se pueda avisar. La *flash* no pasa por la bandeja: sale como antes, directa y sin reintentos, antes de la IA (aviso provisional), y la alerta final la borra en su primer intento; su política no cambia (4B).

### Entrega de avisos (4A.2)

| Estado | Significado |
|---|---|
| `pending` | Encolado con la oportunidad; aún sin intento. |
| `sending` | Reclamado por un proceso (concesión de 90 s). Si el proceso muere, otro lo recupera como **ambiguo** (pudo salir). |
| `delivered` | El proveedor confirmó (Discord: id del mensaje; ntfy: id o reconciliación con la caché del tema). |
| `deferred` | Fallo transitorio (red sin conexión, 5xx, 429): reintento en `next_attempt_at` con backoff o `Retry-After`. |
| `uncertain` | Pudo entregarse y no se puede comprobar: no se reenvía. Se informa en `/estado`. |
| `failed` | Error permanente (4xx), intentos agotados o caducado (6 h); la oportunidad sigue en `deals`. |

- **Ambiguo** (timeout tras enviar, proceso muerto en `sending`): Discord por bot se repite **una vez** con el mismo `nonce` y `enforce_nonce` (Discord descarta el duplicado durante unos minutos; a los 2 min se considera inseguro y espera 30 s), nunca saltando al webhook, que no tiene `nonce`; por webhook, un reenvío como mucho. ntfy consulta la caché del tema (`/json?poll=1&since=`): si el mensaje está, `delivered`; si consta que no, se reintenta; si no se puede saber, `uncertain` sin reenviar.
- Un error de conexión (`ConnectTimeout`, nada salió) no es ambiguo. Cada destino es independiente: que falle ntfy no repite Discord y viceversa.
- Mantenimiento: caduca lo vencido y purga lo terminal a los 30 días. Migración sin reenvíos: las alertas anteriores no tienen trabajos.

### Espejo CeX (4A.2)

- `cex_sync_runs` registra cada sincronización (modo, estado `running`/`ok`/`partial`/`error`, duración, consultas correctas y fallidas, fichas escritas, tamaño del espejo, purgadas).
- La siguiente completa toca **12 h después del fin de la anterior completa** guardada en la BD (o de la ficha más reciente del espejo, la primera vez); ni el arranque ni un reinicio la adelantan o la retrasan. `maybe_sync_cex_mirror` lo comprueba desde el bucle de `wallapop-sniper` como mucho cada 5 min y la lanza en un hilo. Una sola a la vez entre los cuatro contenedores (concesión en la BD de 15 min con latido; una abandonada se cierra como `error`).
- Las 15 consultas van sin transacción abierta y se escriben juntas al final. Si alguna falla: se guardan las correctas, se conservan las fichas anteriores, no se purga y se reintentan **una vez, a las 6 h, solo las fallidas**; luego, la completa de las 12 h. Purga de fichas de más de 7 días solo tras una completa correcta. Peor caso (CeX caído): 15 consultas cada 6 h, lo mismo que el temporizador anterior; normal: 15 cada 12 h (antes, además, una en cada arranque si el espejo no estaba al día).
- **6B, ampliación selectiva (apagada):** en las completas, tras las maestras, `catalog_intel.run_expansion` pide hasta `max_queries_per_run` (5) consultas de `catalog_queue` con prioridad ≥ 8, sin repetir maestras y con tope diario (10); un negativo espera 24/72/168 h. Sus filas se escriben con las maestras en la misma transacción; un fallo de la ampliación nunca afecta a la sincronización. Apagada (por defecto) no hace peticiones ni escribe. Las fichas con efectivo ≥ vale (todas las PS5 el 12/12) no se usan para valorar (cuarentena).

### Presupuesto de IA (4A.1)

- Cifra única para el cortafuegos, `/costes` y `cost_report.py`: gasto **comprometido** (filas F0.3 por su `usd`; filas legacy, `cost_status` NULL, por el máximo entre lo registrado y la tarifa verificada o la cota) + **reservas pendientes**. Lo registrado se muestra aparte (`month_logged`).
- `reserve_budget` comprueba mes y día (hora de Madrid) con la cota del intento (`unknown_usage_bound`) y reserva o rechaza en una sola transacción. Una reserva sin liquidar a los 5 min se carga como fila `unknown` por su cota (`sweep_expired_reservations`, también en el mantenimiento); un coste que llega tarde añade solo la diferencia.
- Sin consumo: 400, 401, 403, 404, 429 y el error en el cuerpo de OpenRouter. A la cota: otros 4xx, 5xx, timeouts y respuestas 200 sin uso.

### Política de avisos (`config.json → notifications`, `decide_alert_push`)

- Solo suenan (mención + ntfy) las alertas con margen suficiente, sin vendedor de 0 valoraciones ni «alto riesgo», hasta `push_max_per_hour`. El resto se publica en silencio (flag de Discord 4096) con una línea 🔕 y el motivo; con `silent_mode: "digest"` se agrupan en el resumen de las 21:00.
- **Compra asistida** (`is_top_deal`): la nota 10 de arbitraje CeX suena aunque se haya llegado al tope por hora, con su propio mínimo (`push_top_deal_min_profit_eur`) y prioridad 5 en ntfy. No hay compra automática.
- Radares `mode: "personal"` (componentes, HDD): avisan al llegar al tope, sin margen mínimo y nunca como compra asistida.

## Base de datos (`data/sniper.db`, SQLite WAL)

| Tabla | Contenido | Retención |
|---|---|---|
| `market_seen_items` | Observación global: último precio y estado (`seen`/`reserved`/`sold`); 4A.1 añade `first_seen_at` (NULL = anterior, cuenta como decidido para todos los radares), `content_sig`, `released_at`, `item_verdict` y `verdict_price` | 45 d |
| `radar_evaluations` | 4A.1. Una fila por anuncio y radar: `status` (`pending`, `evaluating`, `deferred`, `rejected`, `evaluated`, `expired`; 4B: `observed`), etapa y motivo, precio y tope evaluados, huella, `criteria_version`, `pipeline_version`, `outcome_json` (identificación aparte de la decisión), intentos, motivo y siguiente intento del aplazado, reclamación (`claimed_by`, `claim_until`, `row_version`); 4A.2: `recovered` (un aplazado que llegó a decidirse); 4B: `reason_code` | 45 d sin cambios |
| `notification_claims` | 4A.1. Aviso reclamado por anuncio (radar, dueño, fecha) | 7 d |
| `notification_outbox` | 4A.2. Un trabajo por aviso final, destino y generación: tipo (`alert`), canal, anuncio, radar, `deal_id`, estado, payload sin secretos, intentos, ambigüedad, siguiente intento, caducidad, reclamación, último estado HTTP y error, ruta y referencia del proveedor | 30 d tras terminar |
| `cex_sync_runs` | 4A.2. Una fila por sincronización del espejo CeX (ver «Espejo CeX») | — |
| `service_health` | 4A.2. Una fila por servicio: latido funcional, arranques en 24 h, última ronda (leídos, nuevos, evaluados, duración), últimas lecturas y novedades, rondas vacías seguidas, pausa | — |
| `ai_budget_reservations` | 4A.1. Reserva por intento de IA: cota, `pending`/`settled`/`expired`/`settled_late`, caducidad, coste liquidado, proveedor, modelo, radar, anuncio | 60 d |
| `seen_items`, `vinted_seen_items` | Heredadas, duplicadas en `market_seen_items` (sin escrituras desde el 03/11) | 45 d |
| `cex_catalog_mirror`, `cex_query_hits`, `cex_cache` | Espejo del catálogo CeX y cachés de consulta | —, 2 d, 3 d |
| `ai_prescreen_cache`, `ai_eval_cache`, `ai_prompt_cache` | Cachés de IA. 4B: `cache_version` (`ai_cache_version`: versión del prompt, modelos e imagen de la configuración normal, sin el ajuste por presupuesto, y lo que el radar le dice a la IA; sin topes ni costes): una entrada con otra versión no se reutiliza y las anteriores a 4B (NULL) sirven hasta caducar. `ai_eval_cache` guarda además `ident_key` (tipo de radar + anuncio, sin precio ni radar concreto) y `radar_id` para medir en sombra la reutilización tras una rebaja o entre radares (`outcome_json.reuse_shadow`). 5A: la clave de `ai_prompt_cache` es `v2:` + SHA-256 de tipo de llamada, prompt, huella completa de cada imagen, cadena pedida con proveedor, esquema, salida máxima, temperatura y espacio de nombres; las claves antiguas solo se sirven a producción si el modelo guardado está en la cadena pedida, y la fila guarda el modelo que respondió | 7 d |
| `ai_cost_log` | Un intento por fila: tokens (entrada con imagen y caché incluidas; salida con razonamiento), `usd` cargado al presupuesto, `usd_estimated`, `usd_provider`, `cost_status` (NULL = legacy), `tariff_id`, `item_key`, `request_id`, `reservation_id` (único), intento, resultado y latencia (`rolled_up` = ya sumada a `ai_cost_daily`) | 60 d, solo si `rolled_up` |
| `ai_cost_daily` | Coste agregado por día UTC, plataforma, radar, modelo y tipo de llamada; columnas `*_v2` con la parte F0.3 (NULL en lo agregado antes) | — |
| `ai_tariffs` | Tarifas usadas (precios, vigencia, fuente, fecha de verificación), inmutables | — |
| `vision_verdicts` | Veredicto de visión resumido (fase `vision` o `alert`), título anonimizado y características versionadas | — |
| `prescreen_decisions` | Decisiones reales de la Puerta 1 (no el *fail-open*), título anonimizado y características | — |
| `item_embeddings`, `seen_image_hashes` | Deduplicación semántica y huellas de imagen | 30 d |
| `fraud_log`, `fraud_samples` | Señales antifraude y muestra del 10 % | 60 d, — |
| `seller_profile_cache`, `seller_reputation` | Perfil y reputación del vendedor | 7 d, — |
| `price_history` | Precios validados por IA | 90 d |
| `deals` | Alertas y cartera (`ALERTED`, `BOUGHT`, `SOLD`, `DISCARDED`); `alert_context_json` guarda el perfil del vendedor y la decisión de aviso | — |
| `alert_feedback` | Calificaciones manuales (`/calificar`), una fila por revisión. F0.4: ejes `identification_ok`, `opportunity_real`, `on_time` (`yes`/`no`/`unknown`; NULL = no preguntado), `quick_action`, `label_source` (NULL = anterior a F0.4), `item_key` y `features_json` anonimizado | — |
| `bundle_evaluations`, `bundle_items`, `bundle_item_sales` | 6A, aditivas y creadas al primer guardado (no en `init_db`). Evaluación de un lote por anuncio, versión del motor y fuente (`deal_id` si existe, detección, inventario completo, estrategias y resumen); artículos con id estable, estado de conocimiento, cómo cuentan y cotización elegida; ventas reales por artículo y canal (`cex_cash`, `cex_voucher`, `p2p`, `kept`, `returned`, `other`). Nunca modifican `deals`. Vuelta atrás: `bundle_engine.rollback_schema` | — |
| `catalog_queue`, `catalog_expansion_log`, `p2p_observations` | 6B, aditivas y creadas al primer uso (nunca con la ampliación apagada). Cola de productos por catalogar (clave única, ocurrencias, lotes y radares, prioridad con sus componentes, estado `pending`/`review`/`resolved`/`negative`/`exhausted`/`paused`/`error`, reintentos); registro de cada consulta de ampliación; observaciones P2P derivadas (solo herramientas) | — |
| `alert_outcomes`, `alert_outcome_checks` | Seguimiento: disponible/reservado/vendido/eliminado, visitas, retraso publicación→alerta | — |

Las tablas de cachés y registros se purgan en `run_db_maintenance` (cada 6 h, desde los escáneres), que antes conserva en las tablas sin purga lo útil para evaluar y entrenar, todo en una transacción (si falla, no cambia nada). `/purgar_vistas` también conserva antes de borrar. No se guardan fotos, vendedores ni la respuesta completa de la IA; los títulos van sin correos, URL, teléfonos ni @usuarios. Las alertas antiguas de eBay, Milanuncios, Cash Converters y TodoColección siguen en `deals`; esas tiendas se retiraron en diciembre de 2026.

## Herramientas (`tools/`)

| Herramienta | Uso |
|---|---|
| `deploy.sh` | Despliegue de una etiqueta (tests, copia, checkout, recreación, *healthy*). |
| `run_isolated.sh` | Python en un contenedor sin red con copia de la BD y sin secretos. |
| `backup_db.py`, `pull_backups.ps1` | Copias diarias/semanales y descarga al portátil. |
| `config_diff.py` | Diferencias y sincronización entre `config.json` y `data/config.json`. |
| `health_report.py` | Salud funcional (solo lectura): estado de cada servicio, avisos pendientes, inciertos, fallidos y caducados, espejo CeX y aplazados (`--json`). |
| `cost_report.py` | Coste de IA (solo lectura): presupuesto con las mismas cifras que el cortafuegos, ventana reciente, histórico, recálculo con tarifas verificadas y conciliación (`--add-statement`, `--usd-per-eur`). |
| `top_deals_report.py`, `cadence_report.py`, `latency_report.py`, `metrics_report.py` | Informes de solo lectura (precisión por nota, cadencias, latencias, embudo). |
| `replay_filters.py` | `[días]`: repite la Puerta 0 sobre alertas reales (aislado). `shadow --logs`: el clasificador frente a la Puerta 1, la visión y la valoración de los logs (acuerdo, posibles pérdidas, ahorro por radar y plataforma, *flash*, muestra estratificada para revisión humana). `funnel`: embudo por radar, plataforma, etapa y motivo con la sombra del clasificador (solo lectura). |
| `replay_bundles.py` | 6A, en el contenedor aislado y de solo lectura: `detect` (detección de lotes sobre `radar_evaluations`, pérdidas por filtros individuales, ventana de captura, latencia), `deals` (inventario y valoración nueva frente a `evaluate_bundle_cex_bonus`, dobles conteos evitados, oportunidades), `case` (V-4be80e con los hechos del propietario) y `all`; `--json`, `--save` (solo en la copia) y lista de limitaciones. |
| `vision_eval.py` | Sniper Vision Evals (5A, sustituye al A/B de resolución): `inventory` (fotos locales y alertas con fotos, sin descargar), `pilot` (5B.2: casos con referencias `human`/`buyer`/`assistant_draft` separadas, fuera de Git), salida por artículo, OpenRouter solo con `deny` + `zdr` y sin respaldos, `candidates`, `plan` (análisis y coste máximo por ronda), `run` (simulado por defecto; real solo con `--live --approve <run_id> --max-usd`, por `ai_gateway_call` estricto y sin caché, `platform="EVAL"`), `score` (métricas por artículo, en bloques separados por fuente de referencia; solo la humana decide). Resultados reanudables fuera de Git. |
| `replay_compare.py` | 6B, aislado y de solo lectura: las mismas métricas del replay de alertas para cualquier versión del motor (`REPO=<código> DB_SRC=<instantánea>`), con radares activos y en pausa por separado, motivo de «sin valor», cobertura por plataforma, estrategias, incertidumbre, oportunidades, ficha elegida y rendimiento; `--p2p` añade las referencias P2P locales. |
| `catalog_report.py` | 6B, aislado y de solo lectura: auditoría del espejo CeX (cuarentena y causas), cola de productos por catalogar en memoria y propuesta cuantificada de ampliación. |
| `lot_search_sim.py` | 6C preparación, aislado y de solo lectura: lotes vistos por familia, pérdidas en filtros individuales, coste de IA, plan de consultas (apagado) y oportunidades estructuradas (`--p2p`, `--json`). |
