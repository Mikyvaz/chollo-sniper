# Sniper V2 — Línea base basada en datos

> **Nota (10/12/2026, saneamiento):** el código está ahora en `app/` (`core_engine.py` → `app/core_engine.py`, etc.). Ya están hechos la retirada de las tiendas secundarias y de `multi_sniper.py` (F1.3), la limpieza de agentes y herramientas (F0.5) y la de documentos y tests heredados (F5); los archivos que aquí se citan como candidatos a borrar ya no existen. Estado al día en [`ROADMAP.md`](ROADMAP.md).

**Fecha:** 10/12/2026 · **Producción:** `v2026.11.26-componentes` · **Datos:** copia consistente (API de backup de SQLite, `integrity_check = ok`) de `data/sniper.db` tomada a las 10:33 UTC, logs de `data/logs` y ficheros de `/opt/wallapop-sniper`, todo en solo lectura. Sin llamadas a IA, marketplaces ni CeX. Las cifras detalladas están en [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json).

## 0. Cómo leer este informe

- **La BD empieza el 31/10/2026.** La ventana de 90 días coincide con el histórico completo. Se usan tres ventanas: **30 d** (desde el 10/11), **configuración vigente** (desde el despliegue del 26/11, con la PS5 pausada y los radares de PC añadidos) e **histórico**.
- **Vendido ≠ desaparecido.** «Vendido» es la marca de la plataforma (`sold` en Wallapop y «Vendido» en Vinted). No hay precio efectivo de venta, solo el último precio anunciado. «Desaparecido» (`gone`, 404/410) no dice por qué. Wallapop marca poco como vendido, porque los vendedores suelen borrar el anuncio, así que sus tasas no se comparan con las de Vinted.
- **Tiempos por tramos.** `outcome-tracker` comprueba a los 15 min, 1 h, 3 h, 6 h, 24 h y 72 h. Los tiempos solo se pueden dar como «ya no disponible en la comprobación X». Se excluyen las 506 alertas anteriores al 10/11 cargadas a posteriori (`backfill`).
- **Coste de IA registrado ≠ coste real.** `ai_cost_log` aplica una tarifa propia y nunca se ha conciliado con una factura (§3).
- Vinted estuvo ciego 24 h tras cada arranque entre el 20/11 y el 24/11 (A-071), así que los recuentos de Vinted de la ventana de 30 días están algo deprimidos.

## 1. Resumen ejecutivo

| # | Hallazgo | Evidencia | Impacto | Incertidumbre |
|---|---|---|---|---|
| H1 | **El motor de lotes infla la valoración.** El 14 % de las coincidencias de extras (18/125) son **consolas** asignadas a un juego o a una funda, y suponen 1.373 € de los 2.123 € de efectivo extra (65 %). 15 de los 16 anuncios afectados llegaron a ser alertas. Las 12 alertas cuyo margen CeX solo era positivo gracias a los extras se enviaron, y en 9 de ellas había una consola mal asignada. | `item_embeddings` (30 d), `core_engine.py: evaluate_bundle_cex_bonus`. Clasificación por categoría CeX y regex: el 14 % es una cota inferior | Alertas de «Nivel 1» falsas en Switch/3DS | Baja: causa raíz identificada en el código (§6) |
| H2 | **Los filtros descartan lotes legítimos antes de la IA.** Las búsquedas tienen tope `max_sale_price = max_price` (los 26 radares tienen `offer_sniping=false`) y hay listas negras como «juegos de », «lote juegos» o «juegos switch». | Sonda sintética con 13 lotes: solo pasan 2; 6 se rechazan por precio y 5 por texto incluso al precio mínimo | Oportunidades de lote invisibles | Alta en volumen: lo que no se descarga no se puede contar |
| H3 | **La PS5 generó el 53 % de todas las alertas** (553/1.052) con 0 calificaciones favorables. Ya está pausada. | `deals`, `alert_feedback` | Las ventanas antiguas están dominadas por un radar pausado | Baja |
| H4 | **`switch_std_lite` es el radar más caro por alerta:** 141 llamadas de IA por alerta (30 d) y 0 calificaciones favorables. En Vinted, la Puerta 1 rechazó 384 anuncios frente a 3 alertas en 4 días. | `ai_cost_log`, `metrics.vinted-sniper.jsonl` | Gasto y latencia | Media |
| H5 | **El 70 % de los rechazos de la Puerta 1 son juegos o accesorios sueltos** (1.346 de 1.913 en 7 días; el 78 % de lo que llega a la Puerta 1 se rechaza). Esto se puede resolver con reglas deterministas. | `ai_prescreen_cache` | Hasta ~0,4 USD/mes registrados de los 0,58 que cuesta la Puerta 1 | Media: la clasificación de los motivos es por regex |
| H6 | **El coste de IA registrado es 4–7 veces menor que el real declarado:** ~1,2 USD/30 d (ritmo de 14 días) y 2,06 USD en noviembre, frente a los 7–8 €/mes que indica el propietario. | `ai_cost_log`, `calculate_ai_cost_usd` | El presupuesto y los informes del bot no son fiables | **Bloqueado** sin factura |
| H7 | **Vinted se vende en minutos:** el 66 % de los anuncios marcados como vendidos ya lo estaban en la comprobación de los 15 min (163/246). 12 de las 20 calificaciones favorables llevan «ya vendido» y 10 «demasiado lento». | `alert_outcomes`, `alert_feedback` | La velocidad de alerta y la decisión pesan más que la precisión marginal | Baja |
| H8 | **Feedback escaso y sesgado:** 31 alertas calificadas de 1.052 (2,9 %), 15 de ellas de `new_3ds_family`. «good» mezcla «oportunidad correcta» con «llegué tarde». | `alert_feedback` | No hay base para un modelo supervisado | Baja |
| H9 | **Hay datos útiles que se pierden por retención:** los veredictos de visión duran 30 días, las cachés de la Puerta 1 7 días y `ai_cost_log` 60 (la primera purga de este último será el 02/01/2027). | `run_db_maintenance` | Impide la evaluación retrospectiva de lotes y de SniperBrain | Baja |
| H10 | **Solo hay 3 ventas registradas por el propietario.** Beneficio realizado: 125,47 €, frente a 229 € estimados para esas mismas ventas. Las comisiones de venta figuran como 0, así que 125 € es una cota superior. Hay 4 compras sin vender (153,93 € de capital inmovilizado). | `deals.status` | La rentabilidad real no es medible todavía | Alta (n=3) |

## 2. Alertas, feedback y resultados

### 2.1 Totales

| Ventana | Alertas | Vinted | Wallapop | eBay | Milanuncios | Compra directa / oferta / alto riesgo | Calif. good / bad / risky |
|---|---|---|---|---|---|---|---|
| Histórico (= 90 d) | 1.052 | 611 | 423 | 15 | 3 | 415 / 596 / 41 | 20 / 4 / 7 |
| 30 d | 562 | 354 | 202 | 3 | 3 | 266 / 264 / 32 | 20 / 4 / 7 |
| Config. vigente (14 d) | 104 | 65 | 39 | 0 | 0 | — | 9 / 2 / 3 |

Cash Converters y TodoColección no han generado ninguna alerta en el histórico. Milanuncios está pausado desde el 18/11 y eBay tiene la pausa HTTP activa (`data/http-pause-ebay`).

### 2.2 Resultado observado (alertas seguidas desde el 10/11, n = 544)

| Plataforma | Seguidas | Marcadas vendidas | …ya en la comprobación de 15 min / 1 h / 24 h | Desaparecidas | …ya en 15 min / 1 h / 24 h | Reservadas en la última comprobación | Disponibles en la última comprobación |
|---|---|---|---|---|---|---|---|
| Vinted | 344 | 246 (72 %) | 163 / 205 / 234 | 70 | 34 / 46 / 67 | 1 | 26 |
| Wallapop | 198 | 40 (20 %) | 4 / 10 / 29 | 71 | 18 / 35 / 61 | 42 | 45 |

Retraso publicación→alerta: el 85 % de Vinted (292/342) y el 61 % de Wallapop (121/198) se alertan en 5 min o menos. Wallapop tiene una cola de hasta 2 h (hasta 30 min: 180/198), que se atribuye al retraso de indexación de su buscador según `cadence_report.py`.

### 2.3 Feedback manual (31 alertas únicas, 32 filas)

- **Veredictos:** good 20, bad 4, risky 7. La mediana de calificación es 17,5 min tras la alerta.
- **Motivos:** `already_sold` 12, `too_slow` 10, `wrong_model` 7, `good_price` 6, `cex_wrong` 4, `bought_it` 3, `seller_new` 2, `price_not_deal` 2, `ambiguous` 2, `margin_inflated` 2, `trusted_seller` 2, `seller_bad` 1, `scam_signs` 1.
- **Contradicciones:** 3 alertas «good» llevan motivos de error (`wrong_model`, `cex_wrong`, `margin_inflated`). Son compras que salieron bien a pesar del error de identificación. La etiqueta no distingue entre «la oportunidad era real», «el sistema acertó» y «llegué a tiempo».
- **Concentración:** `new_3ds_family` 15, `ps5_consoles_gta6` 5 y el resto con 1 cada uno. Ningún radar tiene muestra suficiente para medir su precisión. Un umbral razonable serían 30 calificaciones por radar; `top_deals_report.py` ya exige 30 con un 95 %.

### 2.4 Compras y ventas registradas

| Estado | n | Detalle |
|---|---|---|
| Vendidas | 3 | `switch_oled` +54,26 € (estimado +37), `graphing_calculators` +46,41 € (estimado +141), `apple_high_liquidity` +24,80 € (estimado +51). Comisiones de venta registradas: 0 |
| Compradas sin vender | 4 | `psp_consoles` ×2, `retro_handhelds`, `switch_std_lite`: 153,93 € |
| Descartadas | 2 | — |

Error de estimación en las ventas: −45 % en el agregado (125 € reales frente a 229 € estimados). Con n=3 no es extrapolable. Días de la alerta a la venta propia: 5,0, 23,8 y 39,7 (mediana 23,8). Es la única medida disponible de recuperación del capital.

## 3. Gasto de IA (registrado)

| Ventana | Llamadas | USD registrados | Visión | Puerta 1 | Vinted | Wallapop | Resto de tiendas |
|---|---|---|---|---|---|---|---|
| Histórico (desde 03/11) | 20.314 | 2,395 | 4.818 / 1,690 | 13.826 / 0,700 | 1,632 | 0,712 | 0,051 |
| 30 d | 14.295 | 1,512 | 3.172 / 0,933 | 11.123 / 0,579 | 1,020 | 0,471 | 0,021 |
| Config. vigente (14 d) | 5.846 | 0,555 | 1.119 / 0,307 | 4.727 / 0,248 | 0,390 | 0,164 | 0,002 |

- **Por modelo (30 d):** `gemini-3.5-flash-lite` 13.377 llamadas / 1,296 USD; `gemini-3.5-flash` 21 / 0,079; OpenRouter `gemini-2.5-flash-lite` 737 / 0,068; `gpt-4o-mini` 146 / 0,068. En el histórico aparecen además `gemini-3.8-flash` (83 llamadas, 0,327 USD, 7–8/11) y `gemini-3.5-flash` (752 llamadas antes del 17/11). Desde el 26/11 solo se usan modelos lite.
- **Por radar (30 d):** PS5 0,389, `switch_std_lite` 0,303, `psp_consoles` 0,201, `apple_high_liquidity` 0,109, `new_3ds_family` 0,095 y `pokemon_ds_gba` 0,093. Detalle por radar y tipo de llamada en el JSON (`ai_cost.*.by_radar_call_type`).
- **Llamadas por alerta:** 25,4 en 30 d y 56,2 con la configuración vigente (se pausó el radar con más alertas). Llamadas por alerta calificada «good»: 715 (30 d).
- **Sin atribución:** 3 filas sin radar, 3 de radares de prueba (`test_ipad`, `radar_test`, `switch_oled_v1_lite`) y 1.656 de `SYSTEM`. Estas últimas son embeddings remotos del 03/11 al 07/11, ya retirados (hoy los embeddings son locales). 15 filas de `DISCORD_BOT` (`bot_description`).
- **Errores de contabilización y huecos:**
  1. `calculate_ai_cost_usd` asigna la tarifa por subcadena del nombre: todo lo que contiene «lite» cuesta 0,10/0,40 USD por millón y todo lo que contiene «flash» 0,30/2,50. No distingue versiones (3.5 frente a 2.5) ni tarifas de imagen. **Esta tarifa no está verificada.**
  2. `ai_cost_log` no guarda `item_id` ni `deal_id`, así que el coste por alerta o por lote solo se puede estimar.
  3. `finish_reason` es nulo en 8.325 filas (las anteriores a la columna y las de OpenRouter).
  4. La purga a 60 días borrará la serie a partir del 02/01/2027.
  5. El informe `cost_report.py` llama «histórico total» a lo que en realidad es la ventana de retención.
- **Diferencia con el gasto real (bloqueado):** el sistema registra unos 1,2 USD/30 d al ritmo actual y 2,06 USD en noviembre (28 días), frente a 7–8 €/mes declarados, es decir, entre 4 y 7 veces menos según el mes y el tipo de cambio. Sin la factura de Google y de OpenRouter no se puede atribuir la diferencia. Hipótesis por orden de verificación:
  1. Tarifa real de `gemini-3.5-flash-lite` o de los tokens de imagen distinta de la supuesta.
  2. Otros consumidores de las mismas claves: en el host corre otro servicio de proxy LLM. No se ha verificado si comparte clave.
  3. Recargas de crédito de OpenRouter contadas como gasto mensual.
  4. Llamadas facturadas y no registradas. Es poco probable: en los logs disponibles solo hay 3 timeouts de Gemini.
- **429 de cuota:** 191 en `gemini-3.5-flash-lite`, 191 en `gemini-flash-lite-latest` y 80 en OpenRouter, concentrados en `vinted-sniper.log.4` (20–25/11).

## 4. Rendimiento por radar y marketplace

Leyenda: «vend.» = marcadas vendidas por la plataforma (muy dependiente de la plataforma); «$30d» = USD registrados en los últimos 30 días; «ll/al» = llamadas de IA por alerta (30 d); «€ est. p50» = mediana del beneficio neto estimado por alerta (histórico), que no es beneficio realizado.

| Radar | Alertas hist. / 30 d / config. | Calif. g/b/r | Vend. / desap. (hist.) | $30d | ll/al | € est. p50 | Propuesta del propietario | Lectura de los datos |
|---|---|---|---|---|---|---|---|---|
| new_3ds_family | 83 / 45 / 14 | 13/1/1 | 45 / 30 | 0,095 | 21 | 49 | Prioritario | **Respaldado**: el único radar con feedback positivo consistente |
| switch_oled | 42 / 19 / 10 | 1/0/0 | 28 / 8 | 0,070 | 26 | 47 | Prioritario | Respaldado: 10 de 10 vendidas con la configuración vigente |
| pokemon_ds_gba | 33 / 16 / 6 | 0/1/0 | 3 / 8 (12 reservadas) | 0,093 | 50 | 53 | Prioritario | **Débil.** Solo Wallapop (tiene `vinted_keywords` pero no la plataforma `vinted`), falsificaciones muy frecuentes (121 de 243 veredictos de visión del radar, el 50 %, rechazados por falsificación o reproducción) y 1 «bad» por `cex_wrong` |
| switch_std_lite | 50 / 28 / 17 | 0/0/1 | 31 / 9 | 0,303 | 141 | 42 | Prioritario | Liquidez sí; **coste por alerta muy alto** (H4) |
| ps_vita | 11 / 9 / 2 | 1/0/0 | 6 / 1 | 0,026 | 37 | 29 | Prioritario | Muestra pequeña |
| psp_consoles | 43 / 43 / 30 | 1/0/0 | 24 / 3 | 0,201 | 54 | 23 | Prioritario | Volumen alto, margen estimado bajo (p50 23 €) y 2 compras sin vender |
| steam_deck_handhelds | 43 / 18 / 1 | 1/0/0 | 23 / 9 | 0,030 | 13 | 88 | Optimización | Coherente |
| apple_high_liquidity | 82 / 47 / 2 | 1/0/0 | 48 / 15 | 0,109 | 16 | 37 | Optimización | Coherente; 1 venta realizada (+24,80 €) |
| retro_handhelds | 10 / 4 / 2 | 0 | 8 / 0 | 0,041 | 89 | 43 | Optimización | Coste alto por alerta |
| switch2_consoles | 9 / 9 / 4 | 1/0/0 | 5 / 1 | 0,037 | 31 | 36 | Optimización | Muestra pequeña |
| hdd_server_storage | 38 / 4 / 1 | 0 | 22 / 5 | 0,075 | 154 | 32 | Optimización (personal) | Casi sin IA desde el 26/11 (8 llamadas) |
| kindle_ereaders | 0 | — | — | 0,002 | — | — | Experimental sin IA | **No existe modo sin IA** (§8) |
| minipc_homelab | 0 | — | — | 0 | — | — | Experimental sin IA | Ídem |
| graphing_calculators | 2 / 0 / 0 | 0 | 0 / 1 | 0 | — | 152 | Experimental sin IA | 1 venta realizada (+46,41 €) |
| digicams_premium, mirrorless_cameras, simracing_wheels, meta_quest_vr | 4 / 14 / 12 / 4 | 0/1/0 (mirrorless), 0/0/1 (quest) | — | 0,029 en total | 10–18 | — | Pausar | **Respaldado**: poco volumen y calificaciones negativas |
| personal_gpus, rtx_gpus, pc_cpus, pc_motherboards, pc_ram, pc_cases, pc_coolers | 8 / 8 / 0 / 0 / 1 / 0 / 0 | 1 good (rtx) | — | 0,014 en total | — | — | Pausar | Respaldado. El ahorro es de mantenimiento y ruido, no de coste |
| ps5_consoles_gta6 | 553 / 289 / 0 | 0/1/4 | 221 / 284 | 0,389 | 10 | 94 | Mantener pausado | Respaldado (H3) |

**Marketplaces:** Vinted y Wallapop suman 1.034 de 1.052 alertas y el 98 % del gasto de los últimos 30 días. eBay (15 alertas, 0 calificaciones, bloqueado), Milanuncios (3, pausado), Cash Converters (0) y TodoColección (0) no aportan oportunidades medibles. Mantienen vivo el servicio `multi-sniper` y su código (793 líneas, más los scrapers de `core_engine.py`).

**Embudo (logs del 06 al 10/12, solo lo que conservan los logs rotados):** `p1_reject` 990, `vision_reject` 158, `math_reject` 100, alertado 27, duplicado semántico 10, `p1_unsure_fraud` 10 y fraude por imagen 4. En los 30 días de veredictos de visión hay 1.470 válidos y 1.749 inválidos. Motivos de rechazo más frecuentes: precio sospechosamente bajo y cartucho falso o reproducción.

**Muestreo antifraude (152 bloqueados, a las 24 h):** 33 tienen el anuncio desaparecido o vendido con la cuenta borrada o baneada, lo que indica fraude probable. 47 siguen con vendedor activo y el anuncio vendido, disponible o reservado (posibles falsos positivos, sin confirmar). 14 desaparecieron con el vendedor activo y 58 son desconocidos.

## 5. Inventario de almacenamiento

**BD (54,9 MB + 6,0 MB de WAL).** Tamaños de tabla e índices medidos con `dbstat`:

| Tabla | Filas | MB (tabla + índices) | Crecimiento/día | Retención | Clase | Dependencias y notas |
|---|---|---|---|---|---|---|
| market_seen_items | 187.813 | 17,9 + 12,4 | 4.314 | 45 d | Imprescindible (deduplicación) + mercado | El 55 % de la BD. Título + precio anunciado, censurado por el tope de cada búsqueda |
| item_embeddings | 3.219 | 4,3 + 0,5 | 81 | 30 d | **ML** (veredictos de visión, lotes) | Deduplicación semántica; único histórico de veredictos y extras |
| deals | 1.052 | 3,6 + 0,1 | 7,7 | — | Imprescindible | `alert_context_json` ≈ 1 MB |
| ai_cost_log | 20.314 | 2,1 + 1,2 | 423 | 60 d | Histórico agregable | Agregar por día, modelo y radar antes de purgar |
| fraud_log | 2.883 | 1,8 + 0,1 | 17 | 60 d | ML (antifraude) | — |
| ai_prompt_cache / ai_prescreen_cache / ai_eval_cache | 2.974 / 2.466 / 511 | 1,6 / 0,9 / 0,5 | — | 7 d | Caché temporal; **la Puerta 1 es ML** | Las decisiones de la Puerta 1 son las etiquetas para destilar (§7) |
| seen_items / vinted_seen_items | 12.321 / 12.224 | 1,7 / 1,7 | 0 | 45 d | **Eliminable** | Última escritura el 03/11; 100 % duplicadas en `market_seen_items`; el código solo las borra. Se vaciarán solas hacia el 18/12 |
| cex_cache | 0 | 0 | 0 | 3 d | **Eliminable** | Sin lectores |
| seller_profile_cache / seller_reputation | 1.528 / 11.706 | 0,8 / 0,9 | — / 261 | 7 d / — | Caché / antifraude | Datos de vendedores: sensibles |
| price_history | 3.429 | 0,4 | 82 | 90 d | Mercado | 411 claves fragmentadas (radar y radar:submodelo) |
| alert_outcomes / alert_outcome_checks | 1.051 / 2.163 | 0,3 / 0,2 | 25 (checks) | — | Imprescindible + ML (liquidez) | — |
| seen_image_hashes | 3.477 (3.210 únicos) | 0,9 | 85 | 30 d | Antifraude | — |
| alert_feedback / fraud_samples / deal_events | 32 / 152 / 14 | <0,2 | — | — | Imprescindible (etiquetas) | — |
| cex_catalog_mirror / cex_query_hits | 647 / 31 | 0,2 / 0,1 | — | Resincronización / 2 d | Mercado / caché | El espejo solo cubre 28 categorías (§9) |

**Ficheros:**

| Ruta | Tamaño | Clase | Nota |
|---|---|---|---|
| `data/logs` (54 ficheros) | 212,8 MB | Temporal; las métricas son agregables | Rotación de 10 MB que retiene ~4 días de métricas de Vinted y ~1 de Wallapop. Incluye `metrics.jsonl` legado (9,3 MB, hasta el 12/11) |
| `data/backups/daily` + `weekly` + `manual` | 118,1 + 62,5 + 74,8 MB | Imprescindible | Rotación 7/4/5 correcta |
| `data/backups/*.db` sueltos (3, sin comprimir, fuera de rotación) | 99,9 MB | Eliminable tras validar | Copias anteriores al 18/11 |
| `data/reports/2026-11-13-204910` (34 CSV) | 100,4 MB | **Sensible**; archivar o eliminar tras validar | Exportación puntual con anuncios y cachés |
| `kits/` (6 kits, 28 ficheros, 16 fotos) | 0,7 MB | Generado; eliminable por antigüedad | Fotos de terceros: no reutilizar |
| `_archive/` (solo en producción) | 0,2 MB | Eliminable | Copias `.bak` de código de octubre |
| `data/config_history` | 0,3 MB | Imprescindible | — |

Disco raíz del host: 86 % ocupado (65 GB libres). La BD no es el problema; el crecimiento en estado estable está acotado por las purgas.

## 6. Auditoría de Sniper Bundle Intelligence

**Evidencias contrastadas con el checkout:** `bundled_games_queries` (prompt de visión, hasta 4 extras), `evaluate_bundle_cex_bonus()` (`core_engine.py`, valora 3), integración en `sniper.py`, `vinted_sniper.py` y `multi_sniper.py` (bloque copiado tres veces), detección textual (`bundle_markers` en la pre-puerta CeX y `has_bundle_words` en visión). `tests/test_task42.py` **existe pero no es un test operativo**: consulta CeX en vivo, usa la BD real y queda fuera de la puerta de despliegue (`tests/unit`).

| # | Pregunta | Resultado |
|---|---|---|
| 1 | Lotes detectados | 326 veredictos de visión con extras en 30 días (10,1 % de los veredictos) y 86 alertas con extras aplicados en el histórico (75 en 30 d): 31 PS5, 16 `new_3ds`, 12 `psp`, 10 `switch_std_lite`, 10 `switch_oled`, 4 `switch2` y 3 `ps_vita`. El histórico anterior a 30 días **no es medible** (purga) |
| 2 | Aprobados, rechazados y calificados | Veredictos con extras: 300 válidos y 26 inválidos. Alertas con extras: 6 good y 1 bad (de 86). Resultado: 53 marcadas vendidas, 26 desaparecidas, 3 reservadas y 4 disponibles |
| 3 | Beneficio | Estimado p50 de 38 € por alerta con extras (no sumable). **Realizado: 0.** Ninguna compra registrada es un lote |
| 4 | Gasto de IA | **Estimación** proporcional: ~0,094 USD de visión en 30 días (10,1 % de 0,933). No se puede calcular exacto porque `ai_cost_log` no tiene `item_id` |
| 5 | ¿Los topes de precio descartan lotes? | **Sí, de forma estructural.** La búsqueda ya pide `max_sale_price = max_price` (×1,0 en los 26 radares), así que un lote de 3DS + juegos a 135 € nunca se descarga con tope de 105 €. Además, los topes por submodelo (p. ej., DSi XL 42 €, PSP E1000 25 €) ignoran el contenido. Sonda sintética: 6 de 13 lotes rechazados solo por precio. **El volumen real no es medible** sin consultas sin tope (llamada externa: bloqueado) |
| 5b | ¿El texto descarta lotes? | **Sí, 5 de 13.** «Nintendo 3DS XL con 5 juegos», «New 3DS XL + lote juegos», «3DS + 8 juegos» (con «juegos para» en la descripción), «Switch Lite con juegos switch» y «PS Vita + lote juegos» se rechazan **incluso al precio mínimo**, por la lista negra del radar. En títulos reales hay rechazos de consola + juegos mezclados con rechazos correctos de lotes solo de juegos: hace falta etiquetado manual para dar una tasa |
| 6 | ¿Sin coincidencia CeX del artículo principal no se valoran los extras? | **Sí, por código** (`if is_console and bundled_q and cex_data`). En los datos: 35 de 159 lotes de consola válidos que llegaron al cálculo (22 %) no tenían base CeX, y sus extras no se valoraron. Los 30 lotes de radares que no son de consola (`apple`, `pokemon_ds_gba`, `simracing`…) nunca se valoran |
| 7 | ¿Influyen la compresión y el límite de fotos? | Con el modelo lite: 2 fotos si hay palabras de lote (1 si no las hay y el precio es menor de 60 €), a 384 px y JPEG Q76. Descripción truncada a 400 caracteres y título a 90. **El impacto no es medible:** no hay verdad de referencia; `tools/ab_image_resolution.py --live` exige llamadas a IA (bloqueado) |
| 8 | Dobles contabilizaciones y errores | (a) **18 de 125 coincidencias son consolas** asignadas a consultas de juego, funda o accesorio («Funda Nintendo Switch» → Switch 32 GB, 66 €; «2 juegos» → Switch 2, 301 €). Suman 1.373 € de 2.123 €. **Causa raíz:** el valor por defecto `radar_id="pokemon_ds_3ds_gba"` (ningún escáner pasa el radar) activa una lista blanca de categorías que compara por subcadena («switch», «3ds») y admite «Switch Consolas» y «3DS Consolas». (b) Juego equivocado («Pokémon Sun» → «Pokémon Espada») y consultas genéricas («juego ps vita» ×3 → el mismo juego 3 veces; 3 anuncios con la misma ficha contada dos veces). (c) Los extras se suman a efectivo y vale, pero **no al PVP**: el ancla P2P los ignora, así que las estrategias CeX y P2P valoran lotes distintos. (d) Accesorios que ya incluye la ficha de la consola (Joy-Con) se suman aparte. (e) **No se suman efectivo y vale:** `classify_deal_tier` usa la cobertura de efectivo **o** el vale ≥ 90 %; esto es correcto. (f) 12 alertas enviadas tenían margen CeX positivo solo gracias a los extras (en 9 había una consola mal asignada). Los 16 anuncios con consola mal asignada dieron 15 alertas: 13 sin calificar, 1 good y 1 bad |
| 9 | ¿Son adecuados los límites de 3 o 4 extras? | No, porque son incoherentes: el prompt pide 4, se valoran 3, y 23 anuncios (7 %) perdieron el cuarto. Con extras de 9,5 € de mediana en efectivo (p75 26 €), el límite pesa menos que la calidad de la coincidencia. El límite debería basarse en la evidencia y la confianza, no en un número fijo |
| 10 | ¿Permiten los datos una evaluación retrospectiva? | **No de forma suficiente.** Solo hay 30 días de veredictos; `deals` no guarda `bundled_matches` ni el importe de los extras; no se conservan fotos (solo 6 kits); hay 7 calificaciones de lotes. Guardar los veredictos de lote es requisito P0 del motor nuevo |

## 7. Viabilidad de SniperBrain

| Conjunto | Ejemplos | Etiqueta | Calidad / sesgo |
|---|---|---|---|
| `alert_feedback` | 31 alertas únicas | good 20 / bad 4 / risky 7 | **No viable para supervisión:** n mínimo, 48 % de un solo radar, y «good» mezcla resultado y acierto |
| `alert_outcomes` (desde el 10/11) | 544 | Marcada vendida o desaparecida por tramo | Etiqueta débil de liquidez. Solo cubre alertas (sesgo de selección), las compras propias cuentan como «vendido» y la semántica cambia entre plataformas. Utilizable para estadística descriptiva por radar y modelo |
| Veredictos de visión (`item_embeddings`) | 3.219 (30 d móviles) | Válido 1.470 / inválido 1.749 + motivo | Etiquetas generadas por el propio modelo: sirven para **destilar**, no como verdad |
| Decisiones de la Puerta 1 (`ai_prescreen_cache`) | 2.466 (7 d móviles) | proceed 504 / reject 1.913 / unsure 49 | Destilación de la Puerta 1. Con unas 350 decisiones al día, un año daría >100.000 si se guardan |
| `fraud_samples` | 152 | Estado a 24 h de anuncio y vendedor | Etiqueta parcial antifraude (58 desconocidos) |
| `market_seen_items` | 187.813 títulos + precio | Sin etiqueta | Precios **anunciados y censurados** por el tope de cada búsqueda. No sirven como tasación sin muestreo sin tope |
| `price_history` | 3.429 (411 claves) | Precio anunciado de anuncios válidos | Muy fragmentado; solo 7 claves pasan de 130 observaciones |

- **TF-IDF + regresión logística:** viable para **imitar la Puerta 1** (texto → proceed/reject) y como clasificador «juego suelto / consola + juegos», con miles de ejemplos si se dejan de purgar. Riesgos: copiar los errores del LLM y la deriva por radar. El ahorro registrado máximo es de ~0,5 USD/mes, de 0,58 (multiplicado por el factor de calibración de la factura, aún desconocido). El beneficio principal es latencia y consistencia, no dinero.
- **Tasación estadística:** **no viable todavía.** No hay precios efectivos y los anunciados están censurados. Viable a medio plazo con un ancla CeX (efectivo/PVP) más un rango P2P a partir del último precio de anuncios de Vinted marcados como vendidos, con una muestra mínima por modelo canónico.
- **Liquidez:** viable como **tabla de supervivencia por tramos** (radar × plataforma × banda de precio), sin modelo, con 544 seguimientos que crecen ~25 al día.
- **Fuga de información futura:** visitas, favoritos y cambios de precio de comprobaciones posteriores; motivos del feedback (`already_sold`); `deal_score` y `net_profit` calculados con la propia salida de la IA; reposts del mismo anuncio y vendedor que caen en entrenamiento y prueba; claves de caché reutilizadas. Exige partición **temporal** y agrupada por vendedor o anuncio.
- **Hardware:** i5-750 sin AVX (con SSE4.2 y POPCNT), unos 9 GB disponibles y sin GPU. La imagen solo tiene PIL (sin numpy ni scikit-learn). Opciones: (a) implementación en biblioteca estándar (hashing de rasgos ya presente en `core_engine` + LR por SGD o Naive Bayes). Es suficiente para menos de 10⁵ ejemplos y no añade dependencias. (b) numpy/scikit-learn: comprobar las wheels sin AVX en un contenedor de prueba (**bloqueado**: no se instalan dependencias en esta iteración). Se descartan PyTorch y transformers.
- **Evaluación:** entrenar hasta el día D y evaluar D+1…D+7 en ventana deslizante; modo sombra (predicción registrada sin efecto) en paralelo con la Puerta 1 real; métricas de acuerdo, tasa de falsos rechazos frente a la visión (auditoría del 10 % que sí pasa a la IA) y llamadas ahorradas.

## 8. Decisiones propuestas (pendientes del propietario)

1. **Radares.** Aplicar la propuesta del propietario con tres matices basados en datos: `pokemon_ds_gba` pasa a prioritario **condicionado** (añadir Vinted y validar falsificaciones); `switch_std_lite` sigue como prioritario, pero tras el clasificador determinista (H4/H5); la reactivación «sin IA» necesita un modo nuevo, porque hoy no existe y los radares `price_cap` también usan las dos puertas.
2. **Tiendas.** Dejar solo Wallapop y Vinted. Desactivar eBay, Cash Converters y TodoColección, y retirar el servicio `multi-sniper` cuando lo decida el propietario.
3. **Corrección de fiabilidad antes del motor de lotes.** Corregir el contexto del radar en la valoración de extras (H1), porque hoy genera alertas de Nivel 1 falsas.
4. **Contabilidad.** Conciliar mensualmente con la factura, fijar la tarifa por modelo exacto y atribuir cada llamada al anuncio.
5. **Retención.** Agregar los datos antes de purgarlos y guardar los veredictos de visión y de lote.
6. **Feedback.** Separar «la oportunidad era real» de «llegué a tiempo» y fijar 30 calificaciones por radar prioritario como objetivo de muestra.

## 9. Nuevos radares: lo que hay y lo que falta

El espejo CeX local (647 fichas en 28 categorías, sincronizado del 03/12 al 10/12) **no tiene fichas de consola** de DS Lite, DSi, GameCube, Game Boy Color, Game Boy Advance, Nintendo 64 ni Wii U. No tiene juegos de Zelda, Mario o Fire Emblem (solo aparecen como ediciones de consola Switch o 3DS) ni mandos de consola, salvo los de Meta Quest. Los títulos ya capturados por las consultas actuales (sesgados por las palabras clave y el tope) muestran presencia en ambas plataformas: DS Lite 418, DSi no XL 236, GameCube 206, GBC 518, GBA no SP 1.942, N64 298, Wii U 153, Fire Emblem 477, «lote/pack» 11.184 y mandos premium 1.288. **Esto no mide demanda ni precio.** No se proponen topes; el método y los datos que faltan están en el plan (fase F6).

## 10. Documentación, agentes y estructura

- **Documentos solapados (≈395 KB en `docs/`, más 66 KB en la raíz):**
  - `AGENTS.md` (21 KB) mezcla reglas operativas, arquitectura y esquema.
  - `ROADMAP.md` (6,5 KB) es un diario de despliegues.
  - `AUDIT_CONCLUSION.md` (39 KB) es la auditoría del 24/11 y ordena ejecutar `run_isolated` desde la ruta de producción.
  - `docs/audits` (plan maestro de 94 KB, registro de 76 KB, auditoría integral de 53 KB y sondas) y `docs/reports` (4 informes de noviembre).
  - Un `AGENTS.md` en el directorio padre que repite las reglas de SSH.
  - Fuera del repositorio, un plan maestro externo sin versionar en el checkout principal.
- **Agentes:**
  - `.claude/agents/implementador.md` y `revisor.md` declaran modelos inexistentes (`gemini-3.8-max`, `argon-4`).
  - `implementador.md` ordena ejecutar en `/opt/wallapop-sniper`, lo que contradice la separación entre desarrollo y producción.
  - `ejecutar-plan` y ambos agentes están atados al plan del 11/11.
  - `auditoria-profunda` usa rutas de producción para ejecutar comandos.
  - `skills-lock.json` referencia una skill que no está instalada.
- **Tests:** `tests/unit` tiene 49 ficheros y 491 tests, que pasan en aislamiento en 21,6 s. `tests/` (raíz) tiene 42 ficheros y 63 métodos legados, fuera de la puerta de despliegue, sin `_harness`; 10 tocan red, IA o CeX.
- **Herramientas obsoletas o con riesgo:**
  - `inspect_status.py`: ruta de producción fija y conexión de escritura.
  - `audit_ai_logs.py`: ruta relativa fija y referencia a un documento inexistente.
  - `test_data_flow_health.py`: llama a la IA real.
  - `test_refined_logic.py` y `test_milanuncios.py`: scripts ad hoc.
  - `metrics_report.py`: lee el `metrics.jsonl` legado y solapa con `latency_report` y `cadence_report`.
- **Código:**
  - `core_engine.py` tiene 7.126 líneas y concentra BD, IA, CeX, valoración, alertas y scrapers secundarios.
  - El embudo está triplicado en `sniper.py`, `vinted_sniper.py` y `multi_sniper.py` (por ejemplo, el bloque de extras de lote).
  - `bot.py` tiene 2.991 líneas.

## 11. Comprobaciones bloqueadas

1. Coste real por proveedor: falta la factura de Google/OpenRouter.
2. Volumen de lotes por encima del tope: exige consultas externas sin tope.
3. Efecto de la resolución de imagen y del límite de fotos: exige llamadas a IA con aprobación.
4. Cotizaciones CeX y P2P de las categorías nuevas: exige sincronizar el catálogo (llamada externa).
5. Precio efectivo de venta P2P: las plataformas no lo exponen.
6. Wheels sin AVX: exige instalar en un contenedor de prueba.
7. Uso compartido de las claves de IA: exige acceso a secretos.
