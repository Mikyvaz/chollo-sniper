# Sniper V2 — Plan ejecutable

> **Nota (10/12/2026, saneamiento):** el código está ahora en `app/` (`core_engine.py` → `app/core_engine.py`, etc.). Ya están hechos la retirada de las tiendas secundarias y de `multi_sniper.py` (F1.3), la limpieza de agentes y herramientas (F0.5) y la de documentos y tests heredados (F5); los archivos que aquí se citan como candidatos a borrar ya no existen. Estado al día en [`ROADMAP.md`](ROADMAP.md).

**Base:** [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json) del 10/12/2026. Este plan sustituye como guía de trabajo al plan del 11/11 (`docs/audits/2026-11-11-plan-maestro.md`) y al plan maestro externo; de ambos conserva solo las invariantes de `AGENTS.md` §5 y la separación entre desarrollo y producción.

**Orden:** primero fiabilidad y verdad de datos (F0), después coste y ruido (F1) y luego **Sniper Bundle Intelligence** (F2) como funcionalidad estratégica. SniperBrain (F3), el dashboard (F4), la estructura (F5) y los radares nuevos (F6) vienen detrás.

**Reglas comunes a todas las tareas:**
- Rama de desarrollo y tests en `tests/unit` con `_harness`.
- `tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py'` en verde (base: 491 OK).
- Commit y etiqueta; `tools/deploy.sh <etiqueta> --dry-run` y después el despliegue, solo con aprobación del propietario.
- Las migraciones de BD son **solo aditivas** (tablas o columnas nuevas). No se borra nada de datos hasta dos versiones después y con copia `--label`.
- **Rollback por defecto:** `tools/deploy.sh <etiqueta anterior> --skip-tests`. Para configuración: `python3 -I tools/config_diff.py --apply` desde el commit anterior, o la versión de `data/config_history/`.
- Todo cambio de política (topes, radares, tiendas, presupuesto) es decisión del propietario y se documenta como tal.

Leyenda: **Impacto** A/M/B; **Incertidumbre** A/M/B; esfuerzo S/M/L.

---

## F0 — Fiabilidad y verdad de datos (P0)

### F0.1 Corregir la valoración de extras de lote · Impacto A · Incertidumbre B · S
- **Evidencia:** el 14 % de las coincidencias de extras son consolas y suman el 65 % del efectivo extra (1.373 € de 2.123 €). 15 de los 16 anuncios afectados llegaron a ser alertas. 12 alertas solo tenían margen CeX gracias a los extras (9 de ellas con una consola mal asignada). La causa raíz está en el código: `radar_id="pokemon_ds_3ds_gba"` por defecto, más una lista blanca de categorías que compara por subcadena.
- **Cambio:**
  - Los extras tienen **su propio contexto de búsqueda**. No se reutiliza el de la pieza principal, porque pasarle el radar real no basta: `RADAR_ALLOWED_CEX_CATEGORIES` limita los radares de consola a «consolas» y `_box_matches_query_and_radar` rechaza juegos y accesorios en esos radares, así que todos los extras darían 0.
  - `evaluate_bundle_cex_bonus(conn, queries, target)` deduce la plataforma del radar y solo acepta categorías de juegos o accesorios **de esa plataforma**. Nunca «Consolas».
  - Se deduplican las consultas normalizadas y las fichas (`box_id`).
  - Se descartan consultas genéricas: menos de 2 tokens significativos o términos como «juego», «mando» o «funda» sin título.
  - Se excluyen los accesorios que ya incluye la ficha principal (p. ej., «+ Joy-Con»).
  - El límite de extras pasa a ser el mismo en el prompt y en el código.
- **Archivos:**
  - `core_engine.py` (`evaluate_bundle_cex_bonus`, uso de `RADAR_ALLOWED_CEX_CATEGORIES` para extras).
  - `sniper.py`, `vinted_sniper.py` y `multi_sniper.py`: pasar `target`. Es el mínimo; el bloque se unifica en F2.
  - Nuevo `tests/unit/test_bundle_extras.py`.
- **Pruebas** (con un espejo CeX en fixture):
  - «Funda Nintendo Switch» → sin coincidencia.
  - «2 juegos» → sin coincidencia.
  - «Mario Kart 7» con el radar 3DS → juego 3DS. Es la prueba de regresión contra el error de anular todos los extras.
  - «juego ps vita» ×3 → 0.
  - La misma ficha dos veces → 1.
  - Extra Joy-Con con una consola que ya lleva Joy-Con → 0.
- **Aceptación:**
  - Replay aislado sobre los veredictos guardados: 0 fichas de consola como extra.
  - Informe de cuántas de las 12 aprobaciones que dependían de los extras caen.
  - Suite completa en verde.
- **Rollback:** etiqueta anterior.

### F0.2 Conservar los datos antes de las purgas · Impacto A · Incertidumbre B · M
- **Evidencia:**
  - Los veredictos de visión se purgan a los 30 días y las decisiones de la Puerta 1 a los 7.
  - `ai_cost_log` se purgará a partir del 02/01/2027.
  - El comando de reinicio del bot borra `item_embeddings`.
- **Cambio:** tablas nuevas, sin purga o con purga ≥ 365 días:
  - `ai_cost_daily(day, platform, radar_id, model, call_type, calls, tokens_in, tokens_out, tokens_img, usd)`: se rellena en `run_db_maintenance` **antes** del `DELETE`.
  - `vision_verdicts(item_key, platform, radar_id, created_at, model, n_images, image_dim, is_valid, reject_class, identified_model, bundled_queries_json, bundled_matches_json, tier, cex_cash_net, p2p_net)`.
  - `prescreen_decisions(cache_key, radar_id, platform, created_at, decision, reason_class, model)`. Sin título: se guarda el hash; el texto, solo si F3 lo aprueba.
  - El comando de reinicio deja de borrar estas tablas.
- **Archivos:** `core_engine.py` (`init_db`, `run_db_maintenance`, puntos de escritura de visión y Puerta 1), `bot.py` (comando de reinicio), tests nuevos `test_retention_rollup.py`.
- **Aceptación:**
  - Tras un mantenimiento, la suma de `ai_cost_daily` coincide con la de las filas purgadas, al céntimo de USD.
  - Cada veredicto nuevo aparece en `vision_verdicts`.
  - Crecimiento de la BD menor de 3 MB al mes por estas tablas, medido a 14 días.
- **Rollback:** etiqueta anterior. Las tablas nuevas se quedan; no estorban.

### F0.3 Contabilidad de IA verificable · Impacto A · Incertidumbre M · M
- **Evidencia:** el gasto registrado es 4–7 veces menor que el declarado. La tarifa se asigna por subcadena y no hay atribución por anuncio.
- **Cambio:**
  - Tabla de tarifas en `config.json → ai.pricing` por **identificador exacto** de modelo (entrada, salida, imagen y razonamiento) con fecha de vigencia. Un modelo sin tarifa se registra con la tarifa más alta conocida y un aviso.
  - Columna `item_key` en `ai_cost_log`.
  - `tools/cost_report.py --reconcile <importe_factura> --month YYYY-MM` guarda el factor de calibración (`data/ai_billing.json`), con el IVA y el tipo de cambio USD/EUR como términos explícitos. El presupuesto diario y mensual lo aplica.
  - Corregir la etiqueta «histórico total» del informe.
  - Ninguna llamada fuera de `ai_gateway_call`; un test lo comprueba recorriendo el AST.
- **Archivos:** `core_engine.py` (`calculate_ai_cost_usd`, `log_ai_cost`, `ai_gateway_call`, presupuesto), `config.json`, `tools/cost_report.py`, `tests/unit/test_ai_pricing.py`.
- **Aceptación:**
  - El 100 % de las filas nuevas tienen tarifa exacta y el 100 % de las de visión y Puerta 1 tienen `item_key`.
  - Conciliación de diciembre hecha con la factura. **Bloqueado** hasta que el propietario aporte el importe de Google y OpenRouter y confirme si las claves se comparten con otros servicios del host.
- **Incertidumbre:** si la diferencia viene de otros consumidores de la clave, la solución es una clave dedicada, no código.

### F0.4 Feedback útil para medir precisión · Impacto M · Incertidumbre B · S
- **Evidencia:** 31 calificaciones (2,9 %); «good» mezcla resultado y acierto (12 «ya vendido» y 3 con motivo de error).
- **Cambio:**
  - Dos ejes en `alert_feedback`: `opportunity_real` (sí / no / no sé) y `on_time` (sí / no), además de los motivos actuales.
  - En Discord, un botón rápido «real y tarde» y otro «error: motivo».
  - Objetivo de muestra: 30 calificaciones por radar prioritario. `/resultados` muestra la cobertura por radar.
- **Archivos:** `core_engine.py` (esquema), `bot.py`, `tools/top_deals_report.py`, `tests/unit/test_feedback_axes.py`.
- **Aceptación:**
  - Las filas nuevas tienen los dos ejes y las antiguas se conservan sin cambios.
  - La cobertura de los radares prioritarios es igual o mayor del 30 % de sus alertas en 30 días. Depende del propietario.

### F0.5 Higiene de agentes y herramientas (sin efecto en ejecución) · Impacto M · Incertidumbre B · S
- **Cambio:**
  - `.claude/agents/implementador.md` y `revisor.md`: modelos válidos o eliminar los agentes; ruta de desarrollo (`/home/miky/wallapop-sniper-dev`); referencias a este plan.
  - `.claude/skills/ejecutar-plan`: archivar.
  - `auditoria-profunda`: ejecutar comandos solo en desarrollo; la BD, en solo lectura y mediante copia.
  - `skills-lock.json`: quitar la skill no instalada.
  - Herramientas que se eliminan (`git rm`, se conservan en el historial): `tools/inspect_status.py`, `tools/audit_ai_logs.py`, `tools/test_data_flow_health.py`, `tools/test_refined_logic.py`, `tools/test_milanuncios.py` y `tools/metrics_report.py`.
- **Aceptación:** `grep -rn "argon\|gemini-3.8\|cd /opt/wallapop-sniper &&" .claude tools` no devuelve nada; los tests siguen verdes.
- **Rollback:** `git revert`.

---

## F1 — Coste y ruido (P0/P1)

### F1.1 Clasificador determinista: suelto, consola o consola con juegos · Impacto A · Incertidumbre M · M
- **Evidencia:**
  - El 70 % de los rechazos de la Puerta 1 son juegos o accesorios sueltos (1.346 de 1.913 en 7 días).
  - `switch_std_lite` hace 141 llamadas por alerta.
  - Las mismas listas negras («juegos de », «juegos para », «lote juegos», «juegos switch») rechazan lotes legítimos (5 de 13 lotes sintéticos, incluso al precio mínimo).
- **Cambio:** un **único** clasificador en `text_rules.py` (amplía `classify_console_listing`) con estas salidas:
  - `loose_game`, `loose_accessory`, `console`, `console_bundle`, `games_lot`, `parts`, `unsure`.
  - `console_bundle` nunca se rechaza por texto.
  - `loose_*` y `parts` se rechazan sin IA.
  - Solo `unsure` va a la Puerta 1.
  - Se retiran de `config.json` las entradas de lista negra que pasan a ser reglas del clasificador.
- **Despliegue en dos pasos:**
  1. **Modo sombra, 7 días:** se registra la decisión del clasificador junto a la de la Puerta 1, que sigue mandando.
  2. **Aplicación**, solo si se cumplen los umbrales.
- **Archivos:** `text_rules.py`, `core_engine.py` (`passes_filters` y la llamada a `prescreen_item_text`), `config.json` (blacklists de `new_3ds_family`, `switch_std_lite`, `switch2_consoles`, `ps_vita`, `psp_consoles` y `switch_oled`), `tests/unit/test_listing_classifier.py`.
- **Pruebas:** conjunto etiquetado a mano por el propietario de unos 300 títulos reales, solo títulos y sin datos del vendedor, muestreados de `market_seen_items` por radar prioritario. Incluye los casos de la sonda sintética.
- **Aceptación:**
  - En el conjunto etiquetado: precisión ≥ 98 % al rechazar `loose_*` y exhaustividad ≥ 95 % en `console_bundle`.
  - En la sombra: acuerdo ≥ 95 % con la Puerta 1 en rechazos.
  - Tras aplicarlo: las llamadas a la Puerta 1 bajan al menos un 50 % y las alertas diarias de los radares prioritarios no bajan, en 14 días frente a la base de la configuración vigente.
- **Rollback:** desactivar con un flag de configuración (`text_rules.classifier_enforce=false`) sin desplegar.

### F1.2 Cambios de configuración de radares (decisión del propietario) · Impacto M · Incertidumbre B · S

| Radar | Cambio | Evidencia |
|---|---|---|
| digicams_premium, mirrorless_cameras, simracing_wheels, meta_quest_vr | `enabled: false` | 4 a 14 alertas en el histórico, 1 «bad» y 1 «risky» |
| personal_gpus, rtx_gpus, pc_cpus, pc_motherboards, pc_ram, pc_cases, pc_coolers | `enabled: false` | 0 a 8 alertas cada uno |
| ps5_consoles_gta6 | se mantiene `enabled: false` | 553 alertas y 0 «good» |
| pokemon_ds_gba | añadir `"vinted"` a `platforms` (ya tiene `vinted_keywords`) durante 14 días | Solo Wallapop y señal de liquidez débil |
| kindle_ereaders, minipc_homelab, graphing_calculators | siguen `enabled: false` hasta F1.4; después `enabled: true` con `ai_mode: "off"` | No existe modo sin IA |
| new_3ds_family, switch_oled, switch_std_lite, ps_vita, psp_consoles | sin cambios de tope; `tier` igual salvo que `cadence_report.py` muestre retraso en las consultas de ps_vita o psp (hoy `standard`) | — |

- **Procedimiento:** editar `config.json` en desarrollo, `python3 -I tools/config_diff.py`, commit, y `--apply` en producción con aprobación.
- **Aceptación a 7 días:**
  - 0 alertas y 0 filas de `ai_cost_log` de los radares pausados.
  - Las alertas diarias de los prioritarios no bajan frente a la configuración vigente (base: 79 alertas de los 6 radares prioritarios en 14 días).
  - Para `pokemon_ds_gba` en Vinted: alertas y feedback separados por plataforma.
- **Rollback:** `config_diff.py --apply` desde el commit anterior.

### F1.3 Solo Wallapop y Vinted · Impacto M · Incertidumbre B · S
- **Evidencia:** eBay, Milanuncios, Cash Converters y TodoColección suman 18 de 1.052 alertas y 0 calificaciones. eBay está bloqueado.
- **Cambio:**
  1. `stores.{ebay,cashconverters,todocoleccion}.enabled=false` en la configuración.
  2. Pasados 14 días, retirar el servicio `multi-sniper` de `docker-compose.yml` y llevar su código (los scrapers secundarios de `core_engine.py` y `multi_sniper.py`) a `git rm` en F5.
- **Aceptación:**
  - 0 peticiones a tiendas secundarias en los logs.
  - `outcome-tracker` sigue funcionando para los seguimientos de eBay pendientes o los marca como `unknown`.
  - El espejo CeX se sigue sincronizando. Lo lanza `sniper.py` (servicio de Wallapop) cada 6 h, no `multi_sniper.py`; hay que comprobarlo de nuevo antes de retirar el servicio.
  - `run_db_maintenance` sigue corriendo desde los escáneres de Wallapop y Vinted.
- **Rollback:** volver a activar las tiendas en la configuración. El servicio, con la etiqueta anterior.

### F1.4 Modo observación sin IA (`ai_mode: "off"`) · Impacto M · Incertidumbre B · M
- **Cambio:**
  - Los candidatos que pasan los filtros deterministas y el tope se guardan en `observations(platform, radar_id, item_key, price, title_hash, created_at, outcome)`, con resumen diario silencioso.
  - Sin Puerta 1, visión ni alerta sonora.
  - `outcome-tracker` sigue una muestra para medir liquidez.
- **Archivos:** `core_engine.py` (punto de decisión en el embudo), `sniper.py`, `vinted_sniper.py`, `outcome_tracker.py`, `config.json`, `tests/unit/test_ai_mode_off.py`.
- **Aceptación:**
  - 0 filas en `ai_cost_log` para los radares con `ai_mode: "off"`.
  - Resumen diario con candidatos.
  - A los 30 días, informe de cuántos habrían sido chollo, medido con el CeX de referencia y la desaparición.
  - Entonces el propietario decide si se activa la IA.

---

## F2 — Sniper Bundle Intelligence (P1 estratégico; empieza tras F0.1–F0.3 y F1.1)

**Impacto:** A, porque es el diferencial del producto. **Incertidumbre:** A: no se sabe cuánto volumen de lotes rentables hay por encima del tope (bloqueado hasta B3) y la precisión de identificación está sin medir. **Aceptación global:** la de la fase B4.

### Objetivo y principios
- **La IA solo identifica y estructura artículos.** Los precios salen de datos contrastables (CeX, observaciones P2P) y la economía es determinista.
- **Un único módulo `bundles.py`**, usado por Wallapop y Vinted desde un punto común del embudo. El bloque triplicado de los escáneres desaparece. No hay servicio nuevo.
- Nunca se suman efectivo y vale de CeX. La aceptación de CeX nunca se da por garantizada. Desaparecer no es vender.

### Modelo de datos (en `bundles.py`, con `dataclasses`)
- `BundleItem` contiene:
  - Identidad: `canonical_id`, `kind` (consola, juego, accesorio o embalaje), `name`, `platform`, `quantity`, `variant`.
  - Estado y evidencia: `apparent_condition`, `packaging` (caja, manual, insertos), `evidence[]` con `{source: title|description|photo_n, kind: text|visual}`.
  - Confianza: `id_confidence` (0–1), `inclusion` (`confirmed`, `shown_not_confirmed`, `excluded`) y `counterfeit_risk` (bajo, medio o alto, con señales).
  - Cotización CeX: `{box_id, cash, voucher, sell, source: mirror|algolia_cache, as_of}`.
  - Rango P2P: `{low, mid, high, n, source, as_of}`.
  - `missing[]`: qué dato falta y por qué.
- `BundleValuation` contiene precio, coste puesto en casa, `items[]`, las estrategias A, B y C por escenario, el precio máximo de compra, el tiempo estimado de recuperación del capital, la incertidumbre global y `incomplete` (si alguna cotización falló).
- Persistencia: `bundle_evaluations` (una fila por anuncio y versión) y `bundle_items` (una por artículo), aditivas y sin purga.

### Identificación
1. **Detección determinista** con el clasificador de F1.1 (`console_bundle`, `games_lot`) y el recuento de artículos por texto.
2. **Catálogo local** `catalog_aliases`, construido desde `cex_catalog_mirror` más alias manuales versionados en el repositorio. Asigna nombres normalizados a `canonical_id` y restringe la búsqueda a la categoría y plataforma correctas.
3. **Caché por componente** `bundle_item_cache(normalized_name → canonical_id, confidence, as_of)`: un juego ya identificado no vuelve a la IA.
4. **Extracción con IA solo de texto** (lite, esquema JSON estricto) para lo que el catálogo no resuelve.
5. **Visión selectiva** solo si el valor conservador supera el umbral o la incertidumbre es alta. Resolución adaptable: 384 px para el cribado y 768 px solo en el paso de identificación, con un máximo de 3 fotos y presupuesto propio (`ai.bundle_budget_usd_day`, `call_type=bundle_extract|bundle_vision`).
6. **Defensa ante instrucciones en el anuncio:**
   - La descripción se pasa como dato delimitado y el prompt declara que se ignore cualquier orden que contenga.
   - La salida se valida con el esquema (campos y longitudes).
   - Ningún campo de la IA fija precios ni decisiones.

### Valoración determinista
- **A · Todo a CeX:** suma del **efectivo** de los artículos con `id_confidence ≥ 0,8`, `inclusion=confirmed` y CeX disponible, por la probabilidad de aceptación (1,0 en el esperado, menor en el conservador). Columna aparte con **vale**; nunca se suman.
- **B · P2P por piezas:** suma de P2P bajo, medio y alto menos comisiones, envío por artículo y coste de tiempo.
- **C · Híbrida:** para cada artículo, el máximo entre su neto CeX y su neto P2P menos el coste de mantenerlo según su liquidez.
- **Escenarios:**
  - Conservador: artículos desconocidos o sin confirmar = 0, P2P bajo y CeX con descuento de aceptación.
  - Esperado: P2P medio.
  - Optimista: P2P alto.
- **Salidas:** beneficio neto, ROI, precio máximo de compra (valor conservador menos margen objetivo) y días para recuperar el capital, a partir de la tabla de liquidez de F3.
- **Reglas:**
  - Los accesorios que ya incluye la ficha de la consola no se cuentan.
  - Las cantidades solo cuentan con evidencia; las fotos repetidas no duplican.
  - Lo mostrado y no incluido vale 0.
  - Una cotización fallida marca `incomplete`, que nunca puede dar «Nivel 1».

### Captura
- `bundle_queries` por radar con su propio techo `bundle_max_price`, que fija el propietario.
- Las consultas comparten la cuota del `QueryScheduler`: **no** aumentan la tasa de peticiones a la plataforma (invariante 8 y regla del plan anterior).

### Fases
| Fase | Contenido | Aceptación |
|---|---|---|
| B0 | F0.1 + F0.2 desplegadas (requisito) | Veredictos de lote persistidos durante ≥ 14 días |
| B1 | `bundles.py` (modelo, catálogo, valoración) + tests unitarios; sin efecto en producción | Tests en verde; replay sobre `vision_verdicts` sin consolas como extras |
| B2 | Modo sombra: el motor valora en paralelo y escribe en `bundle_evaluations`; las alertas no cambian | ≥ 4 semanas; latencia añadida p95 < 1,5 s sin IA |
| B3 | `bundle_queries` en modo sombra para 3DS, Switch, Switch Lite, Vita y PSP | Volumen y valor de los lotes vistos por encima del tope; coste/día ≤ presupuesto de lotes |
| B4 | Alertas de lote, con aprobación del propietario | Métricas de la tabla siguiente durante 4 semanas |
| B5 | Visión selectiva a 768 px (exige aprobar el A/B de `ab_image_resolution.py --live`) | Mejora de la precisión de identificación ≥ 5 puntos con coste ≤ +30 % |

### Validación
- **Tests unitarios con fixtures:**
  - Juegos repetidos en varias fotos → cantidad 1.
  - Cartucho falsificado → `counterfeit_risk` alto y fuera del escenario conservador.
  - Caja vacía → 0.
  - Mostrado pero no incluido → 0.
  - Precio por artículo frente a precio del lote: se detecta «X € cada uno».
  - Consola sin coincidencia CeX con extras rentables: los extras se valoran igual y la consola queda `missing`.
  - Accesorio ya incluido en la ficha de la consola → 0.
  - Artículos desconocidos: conservador = 0.
  - Fallo parcial de cotización → `incomplete` y sin Nivel 1.
  - Descripción con instrucciones para el modelo: se ignoran y el esquema sigue válido.
- **Métricas en modo sombra:**

| Métrica | Definición | Umbral para B4 |
|---|---|---|
| Precisión de identificación | Artículos bien identificados / artículos revisados (muestra manual ≥ 100) | ≥ 90 % |
| Error de valoración | Mediana de \|valor esperado − precio de venta propio o cotización CeX real\| | ≤ 20 % |
| Falsos positivos | Alertas de lote calificadas como «no era oportunidad» | ≤ 15 % |
| Oportunidades perdidas | Lotes con valor conservador ≥ precio + margen no alertados (muestra) | Medido y en descenso |
| Coste por lote útil | USD calibrados / lotes calificados como oportunidad real | Informado; techo fijado por el propietario |
| Latencia adicional | p95 del paso de lotes, con y sin IA | < 1,5 s sin IA y < 8 s con IA |

---

## F3 — SniperBrain (P2, en paralelo con F2 B2)

**Impacto:** M (latencia y coste de la Puerta 1; liquidez para F2). **Incertidumbre:** M (etiquetas generadas por el propio LLM, wheels sin AVX sin verificar). **Aceptación:** la de cada punto.

1. **`tools/export_dataset.py`** (solo lectura, determinista): extrae conjuntos anonimizados con partición temporal y agrupada por vendedor y anuncio.
2. **Liquidez descriptiva:** tabla de supervivencia por radar × plataforma × banda de precio a partir de `alert_outcomes` (≥ 30 seguimientos por celda). Alimenta la «recuperación del capital» de F2.
3. **Destilación de la Puerta 1:**
   - Clasificador con hashing de rasgos y regresión logística en biblioteca estándar; numpy/scikit-learn solo si se comprueban sus wheels sin AVX en un contenedor de prueba.
   - Modo sombra 14 días.
   - Aceptación: acuerdo ≥ 95 % con la Puerta 1 en la semana siguiente a la de entrenamiento; falsos rechazos ≤ 2 % frente a la auditoría del 10 % que sigue pasando a la IA.
   - Solo entonces se aplica, por radar.
4. **Tasación P2P:** no antes de reunir ≥ 20 observaciones de anuncios de Vinted marcados como vendidos por modelo canónico. Hasta entonces, el ancla es CeX más un rango manual.
- **Fuera de alcance:** redes neuronales y modelos descargados.

## F4 — Dashboard privado de solo lectura (P2)

**Impacto:** M (visibilidad diaria; sustituye a varios informes de terminal). **Incertidumbre:** B.

- **Elección:** **Starlette + Jinja2 + HTMX** (HTMX servido localmente), con uvicorn. Es la misma propuesta que FastAPI, pero sin `pydantic-core`, una dependencia compilada que habría que verificar sin AVX y que no aporta nada a un panel de solo lectura. Si más adelante hace falta una API tipada, FastAPI encaja encima sin rehacer nada.
- **Alternativas descartadas:**
  - HTML estático generado por cron: es más simple, pero no permite filtros. Queda como plan B si no se quieren dependencias.
  - Datasette: expone tablas crudas, incluidos datos de vendedores.
- **Despliegue:**
  - Servicio `dashboard` con la misma imagen más 3 dependencias.
  - Escucha solo en `127.0.0.1` o en la IP de Tailscale; token en `.env`.
  - SQLite con `mode=ro` y `PRAGMA query_only=1`; caché de 60 s.
- **Páginas:**
  - **Estado:** última consulta por plataforma, pausas HTTP, `store_breakers.json`, etiqueta desplegada, última copia y servicios.
  - **Radares:** tabla de la línea base por ventana.
  - **Oportunidades:** alertas con resultado y feedback; vendedores ocultos por defecto.
  - **IA:** coste diario por modelo, radar y tipo de llamada, con factor de calibración.
  - **Cartera:** compras, ventas, beneficio realizado y capital inmovilizado.
  - **Almacenamiento y fuentes:** tablas, crecimiento, ficheros y retención.
- Las consultas viven en un módulo compartido `reports.py`, que también usan `cost_report`, `top_deals_report` y `latency_report`, para no duplicar SQL.
- **Archivos:** `dashboard/app.py`, `dashboard/templates/*`, `reports.py`, `docker-compose.yml`, `requirements.txt`, `tests/unit/test_reports.py`.
- **Aceptación:**
  - Cada cifra de la página coincide con `SNIPER_V2_METRICS.json` al regenerarlo.
  - p95 por página < 500 ms en el i5-750.
  - RSS < 150 MB.
  - Ninguna escritura en la BD (test con conexión de solo lectura).
- **Rollback:** retirar el servicio. No toca a los demás.

## F5 — Documentación y estructura (P1 para documentos, P2 para código)

**Impacto:** M (menos contexto que leer por sesión y menos instrucciones contradictorias). **Incertidumbre:** B.

**Aceptación:**
- `AGENTS.md` < 8 KB.
- `grep -rn "docs/audits\|AUDIT_CONCLUSION\|ROADMAP.md" AGENTS.md README.md docs .claude tools tests` solo devuelve rutas vigentes. Comprobarlo **antes** del `git rm`.
- Suite en verde.
- `tools/deploy.sh --dry-run` sin cambios de comportamiento.

- **Documentación mínima:**
  - `README.md` (qué es, cómo se arranca y enlaces).
  - `AGENTS.md`: solo reglas operativas (entorno, desarrollo y producción, despliegue, invariantes y comandos de validación). La arquitectura y el esquema salen de aquí; objetivo < 8 KB.
  - `docs/ARCHITECTURE.md`: embudo, módulos, esquema, retención y servicios.
  - `docs/ROADMAP.md`: este plan resumido y el estado de cada tarea. Recoge el diario de `ROADMAP.md` de la raíz.
- **Archivar con `git rm`** (el historial y la etiqueta `docs-archive-2026-12` los conservan): `AUDIT_CONCLUSION.md`, `docs/audits/*`, `docs/reports/*` y, al cerrar F2, los tres `SNIPER_V2_*`, que pasan a `docs/ROADMAP.md`. El plan maestro externo sin versionar no se incorpora.
- **Tests heredados:** `git rm` de `tests/*.py` de la raíz (42 ficheros) tras comprobar que `tests/unit` cubre lo que importa. La cobertura de lotes la sustituyen `test_bundle_extras.py` y los tests de F2.
- **Arquitectura objetivo:** unos 15 módulos de 300 a 900 líneas. Se migra por extracción con `core_engine` como fachada que reexporta, **sin refactor en esta iteración**.

| Módulo | Contenido |
|---|---|
| `config.py` | `load_config` y validación |
| `db.py` | `get_db`, esquema, migraciones y retención |
| `ai_gateway.py` | Gateway, tarifas, presupuesto y caché |
| `cex.py` | Espejo, Algolia en caché y selección de fichas |
| `valuation.py` | Cálculo, niveles y topes |
| `bundles.py` | Motor de lotes (F2) |
| `text_rules.py` | Clasificador (F1.1) |
| `fraud_signals.py` | Antifraude |
| `alerts.py` | Discord, ntfy y política |
| `pipeline.py` | Embudo común de filtros, antifraude, P1, visión, CeX, cálculo y alerta |
| `scanners/wallapop.py`, `scanners/vinted.py` | Solo captura |
| `http_client.py`, `antiban.py` | Red y planificación de consultas |
| `outcome_tracker.py` | Seguimiento de resultados |
| `bot.py` | Bot de Discord |
| `reports.py` | Consultas compartidas |

## F6 — Radares nuevos (P2; primero datos, después topes)

**Impacto:** M. **Incertidumbre:** A (no hay cotizaciones ni demanda medidas). **Aceptación:** ningún tope se fija sin fichas CeX sincronizadas y ≥ 30 días de observación sin IA por candidato.

| Candidato | Modelos concretos | Criterios de selección | Falta para fijar topes |
|---|---|---|---|
| Nintendo DS Lite / DSi | DS Lite USG-001, DSi TWL-001 (la DSi XL ya está en `retro_handhelds`) | PAL, bisagra y pantallas sin daños, cargador, ediciones especiales en un subtope aparte | Fichas CeX de consola (no están en el espejo), anuncios vendidos de Vinted por modelo |
| GameCube | DOL-001 (con salida digital) y DOL-101; accesorios DOL-003 (mando), tarjeta de memoria, Game Boy Player | Mando y cables originales, lector probado | CeX de consola y accesorios; prevalencia de mandos y cables clónicos |
| Game Boy Color / Advance | CGB-001, AGB-001 (la SP y la Micro ya existen) | Pantalla original frente a IPS modificada (separar), tapa de pilas, carcasa original | CeX de consola; regla de pantallas modificadas |
| Juegos Zelda, Mario y Fire Emblem cotizados | Lista blanca **generada desde CeX** (categorías de juegos de DS, 3DS, GameCube, Wii U, N64 y GBA con efectivo ≥ umbral), no a mano | PAL, cartucho o disco original, caja y manual por separado; reproducciones fuera | Sincronizar esas categorías del catálogo CeX; los alias en `catalog_aliases` |
| Lotes de consolas y juegos | Vía F2 (`bundle_queries`) | Motor de lotes | F2 en modo sombra |
| Mandos premium y originales | Switch Pro Controller (HAC-013), DualSense Edge, Xbox Elite Series 2, mando de GameCube DOL-003, N64 NUS-005 | Original frente a clon (los Pro Controller falsos son frecuentes), drift, número de modelo visible | Fichas CeX de mandos; tasa de falsificación |
| Nintendo 64 / Wii U | N64 NUS-001 (+ Expansion Pak), Wii U Basic 8 GB / Premium 32 GB + GamePad WUP-010 | GamePad funcional (sin él, la Wii U pierde valor), salida AV | CeX de consola; liquidez P2P |

- **Método:**
  1. Ampliar la sincronización del espejo CeX a esas categorías (`CEX_MASTER_QUERIES`; hoy son 50 resultados por consulta maestra, de ahí las 647 fichas). Es una llamada externa que necesita aprobación y respeta las cuotas.
  2. Activar cada candidato en `ai_mode: "off"` (F1.4) durante 30 días para medir volumen, precios anunciados en su rango y desaparición.
  3. Fijar `max_price` y `submodel_price_caps` a partir de CeX y de los anuncios de Vinted marcados como vendidos.
  4. Activar la IA solo en los candidatos con al menos 1 candidato al día con margen conservador ≥ 35 €.
- Los recuentos de títulos de la línea base **no** se usan para fijar topes.

---

## Calendario propuesto (por iteraciones, no por fechas)

| Iteración | Tareas | Salida |
|---|---|---|
| 1 | F0.1, F0.5, F1.2, F1.3 (configuración) | Alertas de lote sin consolas fantasma; ruido de radares y tiendas reducido |
| 2 | F0.2, F0.3 (código), F0.4 | Datos conservados; coste atribuible; feedback en dos ejes |
| 3 | F1.1 (sombra → aplicación), F1.4 | Menos llamadas a la Puerta 1; radares experimentales sin IA |
| 4–5 | F2 B1–B3, F3.1–F3.2 | Motor de lotes en sombra; tabla de liquidez |
| 6 | F2 B4, F4 | Alertas de lote; dashboard |
| 7+ | F2 B5, F3.3–F3.4, F5 (código), F6 | Según las métricas |

## Métricas de seguimiento (base → objetivo)

| Métrica | Base | Objetivo tras la iteración 3 |
|---|---|---|
| Llamadas de IA por alerta (config. vigente) | 56,2 | ≤ 30 |
| Llamadas a la Puerta 1 por día | ≈ 340 (4.727 en 14 días) | ≤ 170 |
| Coste registrado y calibrado | 1,2 USD/30 d registrados; real desconocido (7–8 € declarados) | Conciliado mensualmente con la factura; techo mensual fijado por el propietario después de conciliar |
| Cobertura de feedback, radares prioritarios | new_3ds 18 % (15/83), resto ≤ 9 % | ≥ 30 % por radar |
| Extras de lote asignados a consolas | 14 % de las coincidencias | 0 |
| Veredictos y costes conservados más allá de 30/60 días | No | Sí |
| Alertas de radares pausados | — | 0 |
