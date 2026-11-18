# Plan para un producto pulido — auditoría del 17/11/2026

Objetivo: que el sistema **solo avise cuando hay un chollo real, sin estafa y listo para comprar y revender con el mínimo esfuerzo**, que un **10/10 sea bueno siempre** y que la IA se use **lo menos posible y al menor coste**.

Ordenado de lo más crítico a lo menos. Cada punto indica el problema, la prueba, qué cambiar y cómo comprobarlo.

## Resumen

1. **El 10/10 hoy no es fiable.** Se concede con 12 € de margen (PSP a 50 €), con vendedores sin valoraciones o con denuncias, con precios de anzuelo (PS5 a 170–215 €) y con emparejamientos de CeX con el modelo equivocado (un iPad Air 3 tasado como iPad 9 de 256 GB: 201 € frente a ~68 € reales).
2. **El radar de Switch 2 no funciona:** gemini-3.5-flash-lite cree que la Switch 2 «no existe» y rechaza los anuncios como estafa (42 rechazos con ese motivo, 0 alertas directas en noviembre).
3. **El coste de la IA se contabiliza con una tarifa antigua.** El código cobra Flash-Lite a 0,10/0,40 $ por millón de tokens; la tarifa publicada de 3.5 Flash-Lite es de unos 0,30/2,50 $. El gasto real rondaría **3,7 veces** lo registrado (≈1,7 $/semana). El tope diario de 0,10 $ registrados está al 94 % a las 19:48, justo antes de la hora punta.
4. **El 85 % de las alertas son ruido** (≈40 al día, de las que solo suenan ≈5): regateos de 6–7/10 y vendedores sin valoraciones. Además, el **40 % de las llamadas de visión** se gastan en anuncios por encima del tope de compra directa, solo para proponer regateos.
5. **`min_deal_score: 8` y `min_net_profit_eur: 35` no hacen lo que dicen:** el primero no se usa y el segundo no se aplica a la compra directa.
6. **Los precios de CeX han subido mucho** (subida de la memoria en 2026: PS5 a 649,99 € nueva, Steam Deck OLED a 779/919 €, Quest 3 +100 $). Varios topes del `config.json` están desfasados: unos dejan pasar anzuelos (Switch 2 a 300 € no da margen) y otros pierden chollos (RTX, Steam Deck OLED 1 TB, PS5 Digital).
7. **Milanuncios manda 0 fotos a la IA** (86 de 86 evaluaciones): cada una es una llamada pagada que acaba rechazada.

Lo que funciona bien y conviene conservar: la New 3DS / 2DS XL (67 % de las alertas directas vendidas), la PS5 (57 %) y la Steam Deck (75 %). Los 330 tests unitarios pasan.

---

## 0. Cómo se ha hecho y qué no se ha tocado

- Base de datos de producción leída en **solo lectura** (`?mode=ro`): 802 alertas desde el 31/10, 86.000 anuncios vistos, 9.970 registros de coste de IA, embudo de logs del 03/11 al 17/11.
- **0 llamadas a la IA** (0 $). Unas 57 consultas públicas al buscador de CeX (Algolia) y 2 a la ficha de detalle, para tener los precios de compra de hoy.
- Búsquedas web para los precios de mercado y las tarifas (fuentes al final).
- Suite unitaria en contenedor aislado (`tools/run_isolated.sh`, sin red y con copia de la BD): **330/330 OK**.
- Sonda de emparejamiento CeX en contenedor aislado (10 casos reales que fallaron).
- **No se ha modificado `config.json` ni el código.** Los escáneres recargan `config.json` en caliente, así que cualquier cambio entra en producción al guardar: los valores propuestos están en la sección 7, listos para aplicar.
- No he podido leer `.env` (permiso denegado), así que no conozco el valor cargado de `AI_MONTHLY_BUDGET_USD`.

## 1. Estado actual en cifras

| Métrica (noviembre salvo indicación) | Valor |
|---|---|
| Alertas en los últimos 7 días | 280 (≈40/día); suenan 35 (≈5/día) |
| Motivo de silencio más frecuente | «regateo con margen < 80 €» (180), «vendedor sin valoraciones» (65) |
| Alertas por nota | 10: 94 · 9: 41 · 8: 9 · 7 alto riesgo: 13 · 7 regateo: 340 · 6 regateo: 252 |
| Resultado de los 10/10 | 52 vendidos, 28 eliminados, 7 reservados, 6 disponibles |
| Embudo IA (03–17/11, logs; categorías aproximadas por palabras clave) | Puerta 1 rechaza 3.521 (≈70 % juegos/accesorios); visión rechaza 1.472 (≈47 % juegos/accesorios que pasaron la Puerta 1); 396 rechazos por margen tras la visión |
| Llamadas IA (7 días) | 2.702 Puerta 1 + 960 visión lite + 21 visión flash |
| Coste IA registrado / estimado con la tarifa publicada | 0,47 $ / ≈1,71 $ en 7 días; 1,37 $ / ≈4,70 $ en 30 días |
| Tokens por imagen | ≈1.064 por imagen aunque se reduzca a 384 px |

Rendimiento por radar (noviembre):

| Radar | Directas | % vendidas | Margen medio | Llamadas IA | Lectura |
|---|---|---|---|---|---|
| ps5_consoles_gta6 | 65 | 57 % | 125 € | 2.838 | Rentable, pero la tasación CeX está oculta (P0-3) y hay anzuelos (P0-4) |
| new_3ds_family | 27 | 67 % | 61 € | 863 | El mejor radar: mantener |
| pokemon_ds_gba | 15 | 7 % | 62 € | 467 | Sospecha de réplicas (P1-8) |
| apple_high_liquidity | 11 | 55 % | 54 € | 348 | Emparejamiento iPad defectuoso (P0-2) |
| steam_deck_handhelds | 8 | 75 % | 99 € | 299 | Topes desfasados al alza (sección 7) |
| hdd_server_storage | 8 | 50 % | 57 € | 823 | Uso personal; ahorro estimado solo por la IA (P2-6) |
| switch_std_lite | 4 | 75 % | 56 € | **2.962** | El más caro por alerta (P2-4) |
| switch_oled | 3 | 100 % | 86 € | 205 | Tope demasiado alto para que haya margen (sección 7) |
| switch2_consoles | 0 | — | — | 121 | Roto por la IA (P0-1) |
| Resto (Vita, PSP, volantes, RTX, cámaras, Quest) | 3 | — | — | ≈950 | Casi sin rendimiento: ajustar topes |

---

## 2. Prioridad 0 — Crítico

### P0-1. La IA cree que la Nintendo Switch 2 no existe

- **Prueba:** hoy, todas las evaluaciones de Switch 2 en Wallapop y Milanuncios se rechazaron con motivos como «Nintendo Switch 2 no existe oficialmente en el mercado», «producto no lanzado» o «prototipo falso» (42 rechazos con ese motivo en los logs; 0 alertas directas en noviembre). Es el corte de conocimiento de `gemini-3.5-flash-lite`.
- **Además:** la Puerta 1 solo ve los primeros 250 caracteres de la guía y la visión, 450 (`prescreen_item_text` y `analyze_and_generate_kit` en [core_engine.py](../../core_engine.py)). En la guía de Switch 2 lo importante queda cortado.
- **Qué hacer:**
  1. Que la guía de `switch2_consoles` empiece así (menos de 250 caracteres): «La Nintendo Switch 2 EXISTE: salió el 5/6/2025 (PVP 469,99 €). No la rechaces por "no existir". Solo consola completa con Joy-Con 2 y dock; rechaza Switch 1/OLED vendidas como Switch 2.»
  2. Añadir a los dos prompts una línea fija de contexto: «Fecha actual: {hoy}. Productos ya lanzados: Switch 2 (2025), PS5 Pro (2024), Steam Deck OLED (2023), Quest 3S (2024)». Son unos 30 tokens.
  3. Sacar las reglas «existe / no existe» del criterio de la IA: si el título casa con la familia del radar, la IA no puede rechazar por inexistencia. Validar en código que `reject_reason` no contenga «no existe|inexistente|no lanzad|aún no» en radares de productos lanzados y, si lo contiene, tratarlo como `unsure` (el anuncio sigue).
- **Comprobar:** volver a pasar los 42 rechazos guardados en los logs con el filtro nuevo, sin llamar a la IA. Después, 5 llamadas reales como máximo con anuncios de Switch 2.

### P0-2. CeX empareja anuncios con el modelo equivocado e infla el 10/10

- **Pruebas** (sonda aislada y alertas reales):
  - «iPad Air 3ª Gen 256GB» → ficha «iPad 9.ª Gen 256GB»: 201 € de efectivo. Un iPad Air 3 de 64 GB grado C se paga a 68 €. Alerta 10/10 falsa del 17/11 a las 16:09.
  - «PS5 slim digital» → ficha de la edición especial «Lobenzo Amarillo» (372 € frente a 359–365 € de la estándar).
  - «Nintendo 3DS XL Azul» (antigua) → alerta 10/10 del 17/11 a las 18:12 con la ficha «NEW 3DS XL Rosa», porque la IA la identificó como New (159 € frente a 107–129 € de la 3DS XL antigua).
  - «Sony A6400» → ficha A6000 (otro modelo).
  - «Ps5 pro» a 200 € → tasada como PS5 estándar (un anzuelo que llega a 10/10).
- **Causa** (en `_box_matches_query_and_radar`, [core_engine.py:2714](../../core_engine.py#L2714)):
  - iPad: solo se exige que «ipad 9», «ipad 10» o «air 5» del anuncio aparezcan en la ficha. Una consulta «ipad air 3» no contiene ninguno, así que cualquier ficha de iPad vale.
  - `SPECIAL_EDITION_CONSOLE_TOKENS` no incluye «lobenzo», «ghost of yotei», «30.º aniversario» ni «astro bot».
  - New frente a antigua: la regla compara la palabra «new» del anuncio con la de la ficha, pero el contexto incluye la consulta que inventa la IA, de modo que una «New» alucinada pasa.
- **Qué hacer:**
  1. Emparejamiento **estricto por atributos** para el 10/10: extraer de título y ficha `{familia, generación, variante (air/pro/mini/lite/oled/xl/new/slim/digital), almacenamiento, edición}` y exigir que coincidan todos. Si la IA y el título no coinciden en la variante, como máximo 8.
  2. iPad: extraer `ipad (air|pro|mini)? (\d+)` en ambos lados y exigir igualdad exacta.
  3. Ampliar la lista de ediciones especiales con los nombres que ya están en el espejo (`SELECT DISTINCT box_name FROM cex_catalog_mirror` agrupando por modelo).
  4. Para New / XL / Digital / Pro, el contexto debe ser **el título del vendedor**, no la `cex_search_query` de la IA.
- **Comprobar:** convertir los 10 casos de la sonda en tests de `tests/unit/test_cex_lookup.py` y repetir `tools/replay_pre_cex.py` sobre los 110 10/10 históricos para contar cuántos cambian de ficha.

### P0-3. PS5 (y Xbox Series): CeX oculta su precio de compra y el sistema no lo detecta

- **Prueba:** en Algolia y en la API de detalle (`wss2.cex.es.webuy.io/v3/boxes/SPS5S1TBW002/detail`), las PS5 salen con `webShowBuyPrice=0` y `webShowSellPrice=0` (también las Xbox Series y la PlayStation Portal). El resto de familias tienen `1`. La ficha da `cashPrice=437` y `cannotBuy=0`, pero CeX **no muestra** ese precio en su web y no se ha actualizado desde el 08/09/2026.
- **Impacto:** 44 de las 94 alertas 10/10 de noviembre vienen del radar de PS5 y todas se apoyan en un efectivo que CeX no publica. Puede que la tienda pague menos o que no compre.
- **Qué hacer:**
  1. Guardar `webShowBuyPrice`, `cannotBuy`, `boxBuyAllowed` y `priceLastChanged` en `cex_catalog_mirror` y `cex_query_hits` (`sync_cex_catalog_mirror` y `_normalize_algolia_hit`).
  2. Si `webShowBuyPrice=0`, `cannotBuy=1` o el precio tiene más de 60 días, **no hay Nivel 1**: como máximo 9, con la etiqueta «efectivo CeX no publicado: confirmar en tienda».
  3. **Acción manual (5 minutos):** preguntar en una tienda CeX de Sevilla (Nervión, Santa Justa, Asunción o Imagen) cuánto pagan hoy por una PS5 Slim con lector sin caja. Si confirman ≈430 €, añadir a una lista blanca `cex_hidden_price_ok: ["ps5"]` con fecha de caducidad de 30 días.

### P0-4. La regla del 10/10 es demasiado permisiva

Hoy, en `classify_deal_tier` ([core_engine.py:4865](../../core_engine.py#L4865)), el 10 es el Nivel 1: efectivo CeX − coste ≥ 12 €, ≥18 % y riesgo antifraude ≤ 2. Eso permite:

| Caso real | Por qué no debería ser 10 |
|---|---|
| PSP 3000 a 50 € → +12 € (17/11 a las 17:34) | 12 € no compensan ir a CeX ni el riesgo de que la rebajen de grado |
| Vendedor con 0 valoraciones (riesgo 2) | Lo silencia el aviso sonoro, pero la etiqueta sigue siendo 10/10 |
| Vendedor con 8 denuncias (riesgo 3, −1 por su rating) | Riesgo final 2 → puede ser 10 |
| PS5 a 170–215 € (47–50 % del efectivo CeX) | La regla de precio anómalo solo salta por debajo del 45 % del efectivo |
| Grado CeX optimista (P1-3) | El margen real puede ser 5–40 € menor |

Además, de los 110 10/10 históricos, 77 no guardan ni el perfil del vendedor ni la confianza visual: no hay forma de auditarlos después. La especificación nueva del 1 al 10 está en la **sección 6**.

### P0-5. El coste de la IA está mal contabilizado y el tope diario va a pausar en hora punta

- **Prueba:** `calculate_ai_cost_usd` ([core_engine.py:615](../../core_engine.py#L615)) cobra todos los modelos «lite» a 0,10 $ de entrada y 0,40 $ de salida por millón de tokens, que es la tarifa de Gemini 2.5 Flash-Lite. Para **3.5 Flash-Lite**, las tarifas publicadas son ≈0,30 $ de entrada y 2,50 $ de salida (incluye el razonamiento). Recalculado con los tokens reales: **1,71 $ en 7 días frente a 0,47 $ registrados**.
- **Consecuencias:**
  1. Los topes (`AI_DAILY_BUDGET_USD=0.10`, mensual) no limitan lo que creen limitar.
  2. Aun así, el tope diario registrado ya está al 94 % a las 19:48 (registro `[BUDGET AVISO]` de hoy). Al llegar al 100 % la visión se aplaza hasta medianoche (`budget_deferred`) y se pierden los chollos de la noche, que es la franja con más anuncios. El gasto diario va subiendo (0,069 → 0,078 → 0,094 $ del 15 al 17/11) por los radares nuevos.
  3. El informe del 14/11 decía que con `AI_MONTHLY_BUDGET_USD=0.10` la IA quedaría pausada todo el mes, pero sigue funcionando. O el valor cargado es otro, o no se aplica: hay que comprobarlo.
- **Qué hacer:**
  1. Tabla de tarifas por modelo exacto en `calculate_ai_cost_usd` (`gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-flash-lite-latest`, los modelos de OpenRouter), **contrastada con la consola de facturación de Google** del mes. Recalcular `ai_cost_log.usd` con un script de migración que guarde una copia.
  2. Fijar los topes en dólares reales. Propuesta: 0,30 $/día y 6 $/mes, que es el gasto real actual sin ninguna optimización. Tras aplicar la sección 8, el gasto previsto es de 0,6–0,8 $/semana.
  3. Cuando falte menos del 20 % del tope diario, reservar el presupuesto restante para candidatos ≤ tope de 10/10 (sección 7) y saltar la Puerta 1 y la visión del resto, en lugar de pausar todo.

### P0-6. `min_deal_score` y `min_net_profit_eur` no hacen lo que dicen

- `evaluate_deal_math_and_score(..., min_score=8)` recibe `min_score`, pero **no lo usa** ([core_engine.py:4957](../../core_engine.py#L4957)). Por eso salen alertas de 6 y 7.
- `min_net_profit_eur: 35` solo se aplica a los regateos. La compra directa usa umbrales fijos: Nivel 1 ≥ 12 €, Nivel 2 ≥ 25 €, Nivel 3 ≥ 30 €.
- **Qué hacer:** aplicar `min_score` al final de la función (si `score < min_score`, rechazar) y que los umbrales de los niveles salgan de `resolve_min_profit`. Así `config.json` manda de verdad.

---

## 3. Prioridad 1 — Alto

### P1-1. Apagar el regateo (notas 6 y 7)

- **Prueba:** 592 de las 749 alertas de noviembre son regateos. En Wallapop, el 43 % de las llamadas de visión son anuncios por encima del tope directo, que solo se miran para proponer una oferta. Un regateo no es «listo para comprar».
- **Qué hacer:** `"offer_sniping": false` en los 20 radares, o un interruptor global `offers_enabled: false` leído en `load_config`. Con eso `max_price` deja de multiplicarse por 1,30 y `evaluate_deal_math_and_score` deja de devolver `offer_opportunity`.
- **Ahorro esperado:** −35/40 % de las llamadas de visión y −85 % de las alertas silenciosas.
- **Si se quiere conservar algo:** como mucho, un resumen diario sin IA de los anuncios ≤ tope ×1,15 de vendedores fiables. Nunca como alerta.

### P1-2. Milanuncios: 0 fotos en todas las evaluaciones

- **Prueba:** `[EVALUANDO MILANUNCIOS IA + 0 FOTOS]` en 86 de 86 casos. La IA responde «Cero fotos aportadas» y rechaza. `fetch_milanuncios` ([core_engine.py:3561](../../core_engine.py#L3561)) busca `ad["images"]` como texto o con `url`/`src`, y el formato actual no casa.
- **Qué hacer:**
  1. Regla general: **no llamar a la visión sin fotos** en modo reventa (rechazo determinista «sin fotos», sin coste).
  2. Guardar una muestra de `ad.keys()` y de `ad["images"][0]` en el log (una vez) para corregir el parser. Probablemente la URL haya que componerla con `images.milanuncios.com` a partir de un id.
  3. Milanuncios lleva 0 alertas útiles y bloqueos de DataDome constantes. Valorar desactivarlo hasta arreglar el parser.

### P1-3. Grado de CeX optimista

- `_score_cex_candidate` ([core_engine.py:2958](../../core_engine.py#L2958)) prefiere «Sin Caja» o «B» y penaliza «Rebajada»/«C». Pero CeX gradúa al recibir el aparato: un iPad «B» se paga a 147 € y un «C» a 134 €; un iPad 10 «B» a 238 € y un «C» a 196 €.
- **Qué hacer:** para el 10/10, usar el **efectivo del peor grado plausible** (Rebajada/C) del mismo modelo exacto. Mostrar en la alerta el rango «efectivo 134–174 € según grado».

### P1-4. Guías de valoración demasiado largas y cortadas

- La Puerta 1 corta la guía a 250 caracteres y la visión a 450. La del HDD tiene 1.056; la de PS5, 691; la de Switch estándar, 635. Lo que se pierde suele ser lo antiestafa y la forma de identificar el modelo.
- **Qué hacer:** dos campos por radar. `ai_guide_short` (≤200 caracteres) con lo que rechazar y lo que es el producto, para la Puerta 1. `ai_guide` (≤400) con la identificación del modelo y los extras, para la visión. Todo lo que pueda decidir el código (precio, «no envía», «versión HK») se quita del prompt.

### P1-5. El modelo pro (gemini-3.5-flash) gasta mucho y razona

- **Prueba:** 21 llamadas en 7 días que suman el 17 % del coste registrado (≈24 % del de visión), con 1.293 tokens de salida y 1.078 de razonamiento de media y 2 cortes por `MAX_TOKENS`. Se activa con «lote ≥150 €», justo los anuncios que P1-1 deja fuera.
- **Qué hacer:** `"ai": {"pro_model_enabled": false}`. La invariante 1 prohíbe `thinkingConfig`, así que no hay forma de limitar el razonamiento de ese modelo.

### P1-6. El filtro previo de CeX se salta casi siempre

- `pre_gate_cex_offer_margin` ([core_engine.py:4374](../../core_engine.py#L4374)) deja pasar sin comprobar cualquier anuncio que contenga «mando», «juego», «+ » o «pack». Casi todos los anuncios de consola dicen «con mando», así que el filtro de margen previo a la IA no actúa en PS5, Switch ni Steam Deck.
- **Qué hacer:** tratar como lote solo «juegos» en plural con número, «lote/pack/bundle» o «+ N juegos». Un mando incluido es lo normal, no un extra que cambie el valor. Comprobar con `tools/replay_pre_cex.py`: cuántas llamadas de visión se habrían evitado sin perder ninguna alerta 9–10.

### P1-7. Pokémon (DS/GBA): riesgo alto de réplicas

- 15 alertas directas en noviembre, solo el 7 % vendidas, y precios de 25–30 € frente a 99–107 € de efectivo CeX. La propia IA detectó «cartucho falso o reproducción china» en algunos. CeX rechaza las réplicas al probarlas.
- **Qué hacer:** máximo 8 (sin aviso sonoro) salvo foto de la etiqueta y de la placa, y vendedor con ≥10 valoraciones. O desactivar el radar: ya está en `standard` y genera 467 llamadas al mes.

### P1-8. El 10/10 y el 9/10 aceptan vendedores con denuncias o sin historial

- `evaluate_seller_risk` ([fraud_signals.py:995](../../fraud_signals.py#L995)) suma +2/+3 por denuncias (`seller_reports`) y +2 por 0 valoraciones, pero el umbral de bloqueo es 4 y el 10 admite riesgo ≤2. Hoy se ha alertado a un vendedor con 8 denuncias (`seller_reports: 8`).
- **Qué hacer:** exigir para el 10 y el 9 los requisitos de vendedor de la sección 6. Cualquier denuncia excluye del 10.

---

## 4. Prioridad 2 — Medio

### P2-1. Las imágenes cuestan ≈1.064 tokens aunque se reduzcan a 384 px

- **Prueba:** `ai_cost_log.tokens_img` vale 1.064–1.100 por imagen en el 80 % de las llamadas de visión. En Gemini 3, el número de tokens de una imagen lo fija la resolución de medios (por defecto alta, ≈1.120), no los píxeles. Reducir a 384 px (T3.10) no ahorra tokens.
- **Qué hacer:** probar `"mediaResolution": "MEDIA_RESOLUTION_LOW"` en `generationConfig` (no es `thinkingConfig`, así que no choca con la invariante 1). La documentación da 280 tokens (Vertex) o 64 (Gemini API) para la resolución baja. Validar con **10 llamadas** con `tools/ab_image_resolution.py`, comparando el veredicto frente a la resolución alta y los tokens que devuelve `usageMetadata`.
- **Ahorro:** −45 % en los tokens de entrada de la visión, unos 0,15 $/semana reales.

### P2-2. Reglas deterministas para juegos que hoy pagan la Puerta 1

- El 70 % de los rechazos de la Puerta 1 son juegos o accesorios. Al clasificador (`classify_console_listing`, [text_rules.py:119](../../text_rules.py#L119)) le faltan PSP/Vita/PS1/PS2 y otros casos: «UMD», «UMD Video», «(PSP)» como sufijo, «PS1/PSX/PS2/PS3/PS4» en el radar de PS5, «VR2», «visor», «monitor», «silla», «simulador», «SSD/NVMe», «manga», «libro», «figura», «amiibo».
- **Qué hacer:** añadir esos marcadores y exigir que el **título** (no la descripción) contenga un token de `must_contain_any` en los radares de consola. Según los logs, el 7 % de los rechazos de la Puerta 1 no tienen el modelo en el título y otro 12 % tienen palabras de juego u otro producto sin la palabra «consola».
- **Comprobar:** `tools/replay_filters.py` sobre las 723 alertas (no debe caer ninguna 9–10) y sobre los 3.521 rechazos de la Puerta 1 guardados en los logs.

### P2-3. La caché de visión incluye el precio

- La clave de `analyze_and_generate_kit` lleva el precio. Si el anuncio baja de precio, se repite la visión aunque la foto, el estado y el modelo sean los mismos.
- **Qué hacer:** separar dos cachés. Los **hechos visuales** (modelo, estado, piezas, caja, cargador) por `hash(foto) + título + descripción`, y el **cálculo** (márgenes, nota) en código. Solo el cálculo depende del precio.

### P2-4. Switch estándar en Vinted: 2.962 llamadas para 4 alertas directas

- La consulta «consola nintendo switch» de Vinted devuelve sobre todo juegos y accesorios: 161 rechazos de la Puerta 1 de 182 evaluaciones en las métricas.
- **Qué hacer:** aplicar P2-2 a este radar en particular. En Vinted, usar el filtro de catálogo de consolas (`catalog_ids`) en lugar del texto libre, si `vinted_sniper.py` lo permite. Si no, bajar el radar a `standard` en Vinted.

### P2-5. Umbral de precio anómalo demasiado bajo

- `is_anomalously_low` se activa por debajo del 45 % del efectivo CeX. Una PS5 Slim (437 € de efectivo) a 200 € (46 %) pasa como 10/10.
- **Qué hacer:** por debajo del **60 %** del efectivo del peor grado, «alto riesgo» (sin aviso sonoro, solo informativo). Entre el 60 % y el 70 %, como máximo 9 y con vendedor de ≥10 valoraciones.

### P2-6. Uso personal (HDD): «ahorro» medido contra lo que inventa la IA

- En modo `personal`, el 10/10 sale de `estimated_resale_price`, que estima la IA sin ninguna referencia. CeX sí tiene discos duros: WD Red 4 TB a 49 € de efectivo y 90 € de PVP; WD Red Plus 4 TB a 52/95 €; Seagate 4 TB a 30–35/70–80 €.
- **Qué hacer:** anclar el ahorro al PVP de CeX del mismo modelo y capacidad. Recordar que los discos nuevos han subido un 40–60 % en 2026 (Western Digital tiene vendida toda su producción del año), así que los topes actuales (2 TB 35 €, 4 TB 65 €, 6 TB 90 €) siguen siendo buenas compras y no hace falta tocarlos.

### P2-7. Topes dinámicos a partir de CeX en lugar de números fijos

- Los topes y las referencias (`cex_cash_ref`, `est_resale`) se escribieron a mano y se quedaron atrás con la subida de septiembre. El Black Friday (27/11) puede bajar los precios nuevos y CeX puede ajustar su compra.
- **Qué hacer:** calcular cada noche, desde el espejo de CeX, el tope de 10/10 y el de 9/10 de cada submodelo con las fórmulas de la sección 7, y guardarlos en `data/dynamic_caps.json`. `config.json` queda como techo manual y el menor de los dos manda.

### P2-8. Sin perfil del vendedor en el contexto de la alerta, no hay auditoría

- 77 de los 110 10/10 no tienen `seller` ni la confianza visual en `alert_context_json`.
- **Qué hacer:** que `save_alert_context` guarde siempre el perfil, la ficha de CeX elegida con su grado y `webShowBuyPrice`, y la versión de la regla del 10 (`score_rule_version`).

---

## 5. Prioridad 3 — Bajo (limpieza)

| # | Problema | Dónde | Qué hacer |
|---|---|---|---|
| P3-1 | Clave suelta `"_iter": 49` en el `config.json` de producción | [config.json](../../config.json) | Borrarla. Viene de una prueba que editaba el fichero real |
| P3-2 | `tests/test_task33.py` y otros tests heredados escriben en el `config.json` real, que producción recarga en caliente | [tests/test_task33.py](../../tests/test_task33.py) | Que fallen si `CONFIG_PATH` es el de producción, o moverlos a `tests/unit` con un directorio temporal |
| P3-3 | `AGENTS.md` pide leer y actualizar `ROADMAP.md`, que se borró | [AGENTS.md](../../AGENTS.md) | Apuntar a este documento o a `docs/audits/registro.md` |
| P3-4 | El log `[⚡ FLASH ... Enviando alerta instantánea]` sale con `flash_mode: "off"` (no se envía nada, pero confunde) | [sniper.py:704](../../sniper.py#L704), [vinted_sniper.py:901](../../vinted_sniper.py#L901) | Imprimir solo si `send_flash_discord_alert` devuelve un mensaje |
| P3-5 | `cex_cash_ref` desfasados (PS5 «285 €» cuando CeX paga 430–444 €; RTX; Steam Deck) que se muestran cuando no hay ficha CeX | [config.json](../../config.json) | Actualizarlos con la sección 7 o generarlos con P2-7 |
| P3-6 | eBay: 13 alertas sin ninguna comprobación de resultado (403 y verificaciones) | [outcome_tracker.py](../../outcome_tracker.py) | Marcarlas como `unknown` con su motivo para que no cuenten como pendientes |
| P3-7 | Solo 12 calificaciones manuales (1,8 % de las alertas): no hay verdad para medir la precisión del 10 | [bot.py](../../bot.py) | Reacciones ✅/❌ de un toque en el mensaje de Discord, y pedir la calificación de cada 10/10 a las 24 h |
| P3-8 | El mensaje de migración «anulados flags leves antiguos (A-004)» se repite en cada BD nueva | [fraud_signals.py](../../fraud_signals.py) | Mostrarlo solo si cambió alguna fila |

---

## 6. Nueva definición de las notas del 1 al 10

Principio: **la nota la pone el código, no la IA.** La IA solo aporta hechos (modelo, estado, piezas, caja, señales de estafa en fotos y texto). Todo lo que se pueda comprobar de forma determinista se comprueba antes y después.

| Nota | Requisitos (todos) | Notificación |
|---|---|---|
| **10** — «Cómpralo ya» | (1) Ficha CeX **exacta**: familia, generación, variante, almacenamiento y edición coinciden entre título y ficha (P0-2). (2) `webShowBuyPrice=1`, `cannotBuy=0` y precio cambiado hace ≤60 días, o familia en la lista blanca confirmada en tienda (P0-3). (3) Efectivo del **peor grado** − coste puesto en casa − 5 € (desplazamiento) ≥ **máx(25 €, 20 % del coste)**. (4) Precio ≥ 60 % del efectivo CeX. (5) Vendedor con perfil `ok`, ≥5 valoraciones, nota ≥4,5, 0 denuncias y cuenta de ≥30 días (o Cash Converters). (6) Riesgo antifraude determinista = 0 y la IA sin señales. (7) Confianza visual **alta**, ≥2 fotos reales (no de catálogo), sin piezas que falten (cargador, Joy-Con, mandos, dock). (8) Pago dentro de la plataforma con envío protegido, o en mano en Sevilla. (9) Categorías excluidas del 10: juegos sueltos y cartuchos (réplicas). | Sonido + ntfy prioridad 5 + botón «Comprar ya». Sin tope por hora |
| **9** — «Chollo con suelo CeX» | Ficha exacta (1). Efectivo del peor grado ≥ 90 % del coste (pérdida máxima del 10 % si se vende a CeX). Reventa P2P neta ≥ 40 € y ROI ≥ 30 % con `valuation_confidence` alta (ancla CeX). Vendedor con ≥2 valoraciones, nota ≥4,0 y 0 denuncias. Riesgo ≤ 1. Confianza visual alta o media con ≥2 fotos | Sonido + ntfy prioridad 4, con tope por hora |
| **8** — «Interesante» | Reventa P2P neta ≥ 45 € y ROI ≥ 40 % con confianza media o alta. Riesgo ≤ 1 | Sin sonido, solo en el resumen diario de las 21:00 |
| **≤7** | Todo lo demás, incluidos los regateos y el precio anómalo | **No se publica.** Solo se registra para auditoría |

Cambios de configuración que acompañan: `min_deal_score: 9` (con P0-6 implementado), `notifications.silent_mode: "digest"`, `offer_sniping: false` (P1-1), `push_top_deal_min_profit_eur: 25` (queda dentro de la regla 3 del 10).

**Comprobación antes de desplegar, sin IA:** pasar las 802 alertas históricas por la regla nueva con los datos guardados y contar cuántos 10 quedan, con qué resultado en `alert_outcomes`. Con la regla estricta y los pocos perfiles guardados, de los 110 10/10 históricos solo pasan 10 (7 vendidos, 2 disponibles, 1 eliminado). Es lo esperado: el 10 debe ser escaso.

---

## 7. Precios: CeX hoy frente a `config.json`

Contexto de mercado (fuentes al final):

- La subida de la memoria en 2026 ha encarecido el hardware nuevo. PS5 desde el 2/4/2026: lector 649,99 €, Digital 599,99 €, Pro 899,99 €. Steam Deck OLED desde el 27/5/2026: 779 € (512 GB) y 919 € (1 TB); la LCD ya no se fabrica. Meta Quest 3 512 GB: +100 $ en abril (≈599 € en tiendas). Switch 2: 469,99 €.
- CeX ha subido su compra en la misma línea. El efectivo de PS5 que da el espejo (430–444 € por una Slim con lector) es coherente con un PVP nuevo de 650 €, pero sigue oculto en la web (P0-3).
- El 19/11 sale GTA 6, que tirará de la demanda de PS5, y el 27/11 es el Black Friday, que puede bajar los precios nuevos. Conviene revisar los topes de PS5 la semana del 30/11 (o automatizarlo con P2-7).

**Fórmulas** (coste puesto en casa = precio × 1,05 + envío; 3,49 € estándar y 6,95 € pesado):

- Tope de 10/10: coste ≤ mín(efectivo_peor − 30, (efectivo_peor − 5) / 1,2).
- Tope de 9/10: coste ≤ mín(efectivo_peor / 0,9; 0,782 × PVP_peor − 40; 0,782 × PVP_peor / 1,3). El factor 0,782 son 0,85 de descuento sobre el PVP de CeX × 0,92 de comisión y negociación.

Precios de CeX España consultados hoy (peor grado plausible, sin caja o rebajada):

| Producto | Efectivo CeX | PVP CeX | Tope 10/10 | Tope 9/10 | Tope actual | **Propuesta** (`direct_buy_max_price` o submodelo) |
|---|---|---|---|---|---|---|
| PS5 Slim lector 1 TB | 430–444 | 615–635 | 331 | 346 | 300 | **330** (solo 9 hasta resolver P0-3) |
| PS5 lector 825 GB (fat) | 365–378 | 600–610 | 279 | 337 | 300 | **300** (sin cambio) |
| PS5 Digital 825 GB | 341–353 | 550–570 | 260 | 308 | 220 | **260** |
| PS5 Slim Digital 1 TB | 359–372 | 580–600 | 274 | 326 | 220 | **270** |
| Switch 2 256 GB | 288–308 | 430–460 | 221 | 243 | **300** | **240**: a 300 € no hay ni Nivel 1 ni Nivel 3 |
| Switch OLED | 88–103 | 200–235 | 52 | 90 | 130 | **100** (habrá pocas alertas; por debajo de 100 € abundan los anzuelos) |
| Switch V1/V2 | 63–70 | 145–160 | 28 | 63 | 70 | **65** |
| Switch Lite | 48–66 | 110–150 | 14 | 41 | 42 | 42 (sin cambio) |
| New 3DS XL | 140–209 | 255–380 | 101 | 143 | 105 | **110** |
| 3DS XL (antigua) | 107–148 | 195–235 | 70 | 104 | 95 | 95 (sin cambio) |
| New 2DS XL | 132–181 | 240–330 | 94 | 134 | 105 | **110** (submodelo nuevo) |
| New 3DS | 129–145 | 235–265 | 91 | 131 | 105 | **105** (submodelo nuevo) |
| 3DS | 72–90 | 165–205 | 37 | 73 | 40 | **55** |
| Steam Deck OLED 512 GB | 334–390 | 540–630 | 258 | 306 | 255 | **280** |
| Steam Deck OLED 1 TB | 415–558 | 670–900 | 322 | 381 | 255 | **340** (submodelo nuevo; el radar sube a 340) |
| Steam Deck LCD 64/256/512 GB | 198 / 223 / 248 | 320 / 360 / 400 | 150 / 170 / 190 | 180 / 203 / 226 | 175 / 188 / 255 | **170 / 190 / 210** |
| ROG Ally (Z1E) 512 GB | 204–275 | 330–445 | 155 | 186 | 255 | **170** (submodelo nuevo) |
| ROG Ally X 1 TB | 356–418 | 575–675 | 275 | 326 | 255 | **300** (submodelo nuevo) |
| PSP 3000 | 57–68 | 130–155 | 22 | 55 | 50 | 50 (sin cambio; no llegará a 10) |
| PSP 1000/2000 | 44–59 | 100–135 | 10 | 33 | 50 | **35** (submodelo nuevo) |
| PS Vita 1000/2000 | 70–92 | 160–210 | 35 | 71 | 68 | 68 (sin cambio) |
| Meta Quest 3 512 GB | 257–306 | 415–495 | 197 | 234 | 230 | 230 (sin cambio) |
| Meta Quest 3 128 GB | 229–260 | 370–420 | 174 | 209 | 230 | **205** (submodelo nuevo) |
| Meta Quest 3S 128 / 256 GB | 121–145 / 148–181 | 220–265 / 270–330 | 83 / 109 | 122 / 151 | 130 | **115 / 145** |
| Logitech G29 | 68 | 155 | 30 | 65 | 85 | **65**: a 85 € no sale ninguna compra directa |
| Thrustmaster T300 RS | 74–96 | 170–220 | 35 | 72 | 85 | **75** |
| Logitech G923 | 79–92 | 180–210 | 40 | 77 | 85 | **80** |
| iPad 9 64 GB WiFi | 134 (C) – 174 (A) | 200–260 | 96 | 108 | 118 | **108** |
| iPad 10 64 GB WiFi | 196 (C) – 259 (A) | 280–370 | 148 | 157 | 175 | **157** |
| Mac mini M1 8/256 | 204–241 | 330–390 | 155 | 186 | 188 | **185** |
| RTX 3060 12 GB | ≈190–194 | 285–290 | 144 | 160 | 115 | **155** |
| RTX 3060 Ti | 184–201 | 275–300 | 139 | 154 | 152 | 150 |
| RTX 3070 | 204–224 | 305–335 | 155 | 171 | 152 | **165** |
| RTX 4060 | 211–254 | 315–380 | 160 | 177 | 175 | 175 (sin cambio) |
| Sony A6000 cuerpo / con 16-50 | 112–140 / 181–228 | 255–320 / 330–415 | 75 / 136 | 115 / 186 | 195 | **110 / 180** (dos submodelos) |
| Sony ZV-E10 cuerpo | 229–291 | 370–470 | 174 | 209 | 260 | **205** |
| Canon G7X (I) / G7X II | 110–123 / 220–264 | 250–280 / 500–600 | 73 / 167 | 113 / 229 | 180 | **110 / 180** (submodelo para la I) |
| Sony RX100 (I) / M3 | 83–101 / 149–167 | 190–230 / 340–380 | 47 / 110 | 85 / 154 | 82 / 180 | 82 / **150** |

Notas:

- La propuesta queda por debajo o cerca del tope de 9/10 para que cada anuncio que pase el tope tenga opciones reales de ser 9 o 10. Hoy, varios topes (Switch 2, G29, A6000, ZV-E10, G7X) solo dejan entrar anuncios que acaban en regateo o en rechazo por margen, y cada uno cuesta una Puerta 1 y una visión.
- Los precios de CeX son de hoy y pueden cambiar. Si se implementa P2-7, esta tabla se regenera sola cada noche.
- Radares desactivados sin cambios: Kindle, mini PC y calculadoras. Fuera del 10: Pokémon (P1-7).

### Candidatos nuevos (opcionales y en orden)

| Producto | CeX efectivo / PVP | Comentario |
|---|---|---|
| ROG Ally y Ally X | 204–275 / 330–445; 356–418 / 575–675 | Ya están en las palabras clave de Steam Deck, pero sin topes propios: añadirlos como submodelos (tabla) |
| MacBook Air M1 8/256 (teclado español) | 220–246 / 500–560 | Mucha liquidez; exigir «sin bloqueo de activación» y foto de «Acerca de este Mac». Radar `standard`, tope ≈180 |
| Xbox Series S 512 GB | 162–176 / 370–400 | CeX también oculta el precio (`webShowBuyPrice=0`); solo con P0-3 resuelto |

No recomendados por riesgo de estafa o falsificación: iPhone (bloqueo de iCloud), AirPods (falsificaciones), drones (robados). Ya estaban descartados en el informe de radares del 17/11 y siguen descartados.

---

## 8. Plan para usar la IA lo mínimo y lo más barato

Coste real estimado actual: ≈1,7 $/semana (≈7 $/mes). Reparto: Puerta 1 ≈0,58 $, visión lite ≈1,0 $, visión flash ≈0,14 $ (a tarifa lite; probablemente más).

| Medida | Punto | Ahorro estimado (real/semana) | Riesgo |
|---|---|---|---|
| Apagar el regateo | P1-1 | −0,6 $ (−35/40 % de visión y parte de la Puerta 1) | Ninguno para el objetivo |
| Modelo pro desactivado | P1-5 | −0,1 $ | Lotes grandes valorados por lite |
| `MEDIA_RESOLUTION_LOW` | P2-1 | −0,15 $ | Validar con 10 llamadas |
| Juegos y accesorios por reglas + modelo en el título | P2-2, P2-4 | −0,1/0,15 $ | Replay sin perder ninguna 9–10 |
| Sin visión cuando no hay fotos | P1-2 | −0,05 $ | Ninguno |
| Filtro previo de CeX sin el atajo «mando/juego» | P1-6 | −0,05/0,1 $ | Replay |
| Salida más corta: Puerta 1 con `{"d":"r|p|u","r":"motivo solo si r"}`; visión con los campos imprescindibles | — | −0,1 $ (la salida cuesta 8 veces más que la entrada) | Bajo |
| Caché visual sin el precio | P2-3 | Pequeño | Ninguno |
| **Total** | | **≈−1,1 $/semana → ≈0,6 $/semana (≈2,5 $/mes, −65 %)** | |

Reglas del pipeline después del cambio (de más barato a más caro):

1. Filtros de texto, lista negra, título con el modelo, clasificador de juegos y accesorios (0 €).
2. Antifraude determinista y perfil del vendedor. Si el vendedor no cumple los mínimos del 9, **se descarta antes de la IA**: no podría ser 9 ni 10.
3. Espejo de CeX con el tope de 9/10 del submodelo. Si el precio supera el tope y no es un lote real, se descarta (0 €).
4. Puerta 1 solo si quedan dudas (`unknown` del clasificador).
5. Visión con 1 foto en resolución baja. Una segunda foto solo si el resultado está entre 9 y 10 y la confianza es media.
6. La nota la calcula el código (sección 6).

Para comprobar sin gastar: todas las medidas se validan con los replays que ya existen (`tools/replay_filters.py`, `tools/replay_pre_cex.py`, `tools/replay_valuation.py`) sobre alertas y logs guardados. Solo P0-1 y P2-1 necesitan llamadas reales, con un máximo de 15 en total (≈0,01 $).

---

## 9. Orden de ejecución propuesto

| Fase | Contenido | Despliegue | Cómo medir el éxito |
|---|---|---|---|
| **A — Hoy, solo config** (sin código) — **aplicada el 17/11 a las 20:39 (A-055)** | `pro_model_enabled: false`; `offer_sniping: false` en todos los radares; Switch 2 con tope 240 y la guía nueva (P0-1.1); topes de G29, A6000, ZV-E10 y G7X de la sección 7; borrar `_iter` | Guardar `config.json`: recarga en caliente | Alertas/día y gasto/día durante 48 h (`tools/cost_report.py`, `tools/metrics_report.py`) |
| **B — Seguridad del 10** | P0-2, P0-3, P0-4, P0-6, P1-3, P1-8, P2-5 y la sección 6 | Rama + tests + replay de las 802 alertas | ≤2 alertas 10/10 al día; ≥80 % vendidas o reservadas en 24 h; 0 calificadas como «mala» |
| **C — Coste de IA** | P0-5 (tarifas y topes reales), P1-1 en código, P1-2, P1-6, P2-1, P2-2, P2-3, salidas cortas | Rama + replays + 15 llamadas de validación | Coste real ≤0,1 $/día y 0 pausas por presupuesto |
| **D — Precios vivos** | P2-7 (topes dinámicos), P2-6 (HDD), P1-4 (guías cortas), P2-8 | Rama | Topes regenerados cada noche; diferencias con CeX <5 % |
| **E — Limpieza** | Sección 5 | Cuando convenga | — |

Antes de desplegar la fase B, preguntar en CeX Sevilla el precio real de compra de una PS5 Slim (P0-3.3).

---

## 10. Fuentes

Precios y mercado:

- [Xataka — nueva subida de precio de la PS5 en Europa](https://www.xataka.com/videojuegos/nueva-subida-precio-ps5-comprarla-costara-100-euros-europa-muy-pronto)
- [El Español / Omicrono — Sony sube precios de PlayStation por la memoria (27/03/2026)](https://www.elespanol.com/omicrono/hardware/20260327/sony-sube-precios-playstation-ahora-cuesta-euros-situacion-global-memoria-ram/1003744186828_0.html)
- [Hipertextual — subida de PS5, PS5 Pro y PS Portal en abril de 2026](https://hipertextual.com/videojuegos/nueva-subida-de-precio-ps5-ps5-pro-playstation-portal-abril-2026/)
- [Chollometro — PS5 Slim con lector a 650 € y el Black Friday](https://www.chollometro.com/temas/comprar-ya-ps5-slim-con-lector-a-pvp-650eur-o-creeis-que-habra-ofertas-potentes-las-proximas-dos-semanas-2058933)
- [Vandal — Steam Deck OLED sube hasta 240 €](https://vandal.elespanol.com/noticia/1350790191/steam-deck-oled-vuelve-a-estar-disponible-pero-valve-sube-su-precio-mas-de-200-euros/)
- [Geeknetic — la Steam Deck OLED más barata cuesta 779 €](https://www.geeknetic.es/Noticia/38757/Valve-sube-el-precio-de-la-Steam-Deck-OLED-ahora-el-modelo-mas-economico-cuesta-779-euros.html)
- [PC Gamer — Meta sube el precio de Quest 3 y 3S](https://www.pcgamer.com/hardware/vr-hardware/meta-is-raising-the-price-of-the-quest-3-and-quest-3s-due-to-memory-price-rises-made-worse-by-meta/)
- [Road to VR — subida de Quest 3/3S por la memoria](https://roadtovr.com/meta-raises-quest-3-3s-prices-memory-shortage/)
- [Nintenderos — falsificaciones en accesorios de Switch 2 de segunda mano](https://nintenderos.com/nintendo-switch-2/5-accesorios-de-nintendo-switch-2-que-nunca-debes-comprar-de-segunda-mano/)
- [Xataka — MediaMarkt liquida Switch 2 y OLED en su outlet](https://www.xataka.com/seleccion/mediamarkt-esta-liquidando-estas-nintendo-switch-2-switch-oled-su-outlet-chollos-184-euros)
- [Vandal — los discos duros también suben por la demanda de la IA](https://vandal.elespanol.com/noticia/1350787485/los-discos-duros-tampoco-se-libran-de-la-subida-de-precios-la-demanda-de-la-ia-agota-el-stock-de-los-hdd/)
- [Xataka — montar un NAS se encarece](https://www.xataka.com/componentes/ia-nos-ha-fastidiado-mejorar-pc-ahora-va-a-dificultar-que-montemos-nas-para-crear-nube-casera)
- CeX España: buscador público `search.webuy.io/1/indexes/prod_cex_es/query` y ficha `wss2.cex.es.webuy.io/v3/boxes/{id}/detail`, consultados el 17/11/2026.

IA:

- [eesel — tarifas de Gemini 3.5 Flash-Lite](https://eesel.ai/blog/gemini-3-5-flash-lite-pricing)
- [pricepertoken — Gemini 3.5 Flash-Lite](https://pricepertoken.com/pricing-page/model/google-gemini-3.5-flash-lite)
- [Google AI — Media resolution](https://ai.google.dev/gemini-api/docs/generate-content/media-resolution)
- [Google Cloud — Get started with Gemini 3 (tokens por resolución)](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start/get-started-with-gemini-3)

Las tarifas de 3.5 Flash-Lite vienen de agregadores que citan la tabla de Google. Antes de cambiar `calculate_ai_cost_usd`, confirmarlas en la consola de facturación.
