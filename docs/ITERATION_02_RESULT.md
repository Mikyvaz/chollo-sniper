# Iteración 2 · Corrección de lotes y conservación de datos

10/12/2026 · Solo en desarrollo · **Nada desplegado ni aplicado en producción**

## Estado del código

- Rama `claude/sniper-v2-data-diagnosis-3e52a2` sobre `main` (`a494535`); producción sigue en `v2026.11.26-componentes` (`9ae6464`).
- Commits:

| Commit | Contenido |
|---|---|
| `9d68adf` | F0.1: los extras de lote se valoran con su propio contexto |
| `28eef84` | F0.2: se conserva coste, veredictos y decisiones de IA antes de las purgas |
| `309ee80` | Configuración: pausa de 11 radares |
| `69bc453` | Configuración: Vinted experimental en `pokemon_ds_gba` (commit aparte) |
| `646eff3` | Documentación: ROADMAP y ARCHITECTURE |
| `821ae49` | F0.2: la clave de `vision_verdicts` incluye la fase |
| `1409222` | F0.2: relleno de las decisiones de la Puerta 1 ya cacheadas y agregación de coste acotada |
| este documento | Informe de la iteración |

- Archivos modificados:
  - Código: `app/core_engine.py`, `app/text_rules.py`, `app/sniper.py`, `app/vinted_sniper.py` y `app/bot.py`.
  - Configuración: `config.json`.
  - Tests: `tests/unit/test_bundle_extras.py` (nuevo, 26 tests), `tests/unit/test_retention_rollup.py` (nuevo, 21 tests), `tests/unit/test_pc_components.py` y `tests/unit/test_radar_market_update.py`.
  - Documentación: `docs/ROADMAP.md`, `docs/ARCHITECTURE.md` y este archivo.

## Paso 1 · Verificación inicial

- El árbol de trabajo estaba limpio, con `origin/main` = desarrollo = `a494535`.
- F0.5, F1.3 y la parte de documentos de F5 están completos: ya no existen `multi_sniper.py`, `store_breaker.py`, `AUDIT_CONCLUSION.md`, `docs/audits`, `.agents`, `.codex`, `.claude/agents` ni los tests heredados.
- **Suite inicial: 467 tests, OK.**
- **Suite final: 515 tests, OK** en `tools/run_isolated.sh` sobre `1409222`. El dry-run de despliegue (sobre `821ae49`) pasó 513.

## F0.1 · Extras de lote

`evaluate_bundle_cex_bonus(conn, queries, target=, main_box=, model_text=)` sustituye a la versión que buscaba todos los extras con `radar_id="pokemon_ds_3ds_gba"`. Cambios:

- La plataforma se toma de la caja CeX principal (categoría «X Consolas»), luego del radar y por último del texto. Para 3DS también se admiten juegos de DS y para Switch 2 los de Switch.
- Solo se aceptan cajas de las categorías «Juegos» o «Accesorios» de esa plataforma. Una caja cuyo nombre diga consola nunca se valora como extra.
- Una consulta solo coincide si están todas sus palabras del título y los números son iguales («Mario Kart 7» ≠ «Mario Kart 8»). Un título de una sola palabra exige el nombre exacto.
- Si hay varias cajas posibles, se elige primero el título exacto y después la de menor precio en efectivo.
- Se descartan las consultas genéricas («2 juegos», «funda», «mando inalámbrico») y los accesorios que ya trae la caja principal (Joy-Con y dock con una Switch, pero no con una Lite).
- No se cuenta dos veces una consulta ni una caja. Una cantidad solo cuenta si la consulta la dice (2x, x2, «2 unidades»).
- Máximo `BUNDLE_MAX_EXTRAS = 4` extras, el mismo valor en el prompt, el parser y el evaluador.
- El efectivo y el vale se suman por separado.
- Primero se busca en el espejo del catálogo y solo si no hay caja válida en la caché de Algolia, así que no aumentan las llamadas a CeX.
- Los extras descartados quedan en `ai_data["bundled_skipped"]` con su motivo.
- Cambia de igual forma en Wallapop y en Vinted: el bloque de los dos escáneres es idéntico y lo comprueba un test.

### Valoración antes y después

Replay sin llamadas externas sobre la instantánea de producción: 296 veredictos de consola con extras, de los que 212 son de Vinted, 82 de Wallapop y 2 de Milanuncios.

| | Antes | Después, solo verificable | Después, cota superior* |
|---|---|---|---|
| Veredictos con algún extra valorado | 76 | 20 | — |
| Efectivo total de los extras | 2.123,31 € | 118,71 € | 560,61 € |
| Valoración del veredicto | — | igual en 209 · baja en 74 · sube en 13 | — |

\*La cota superior supone que las cajas antiguas que ya no están en la caché offline (89 de 125, porque la caché de Algolia dura 2 días) eran juegos o accesorios de la plataforma correcta.

- Por plataforma, los veredictos con extras valorados pasan de 57 a 11 en Vinted y de 19 a 9 en Wallapop.
- De las 125 cajas antiguas valoradas como extras, 23 eran juegos, 13 eran consolas y 89 son de tipo desconocido offline.
- Motivos de descarte nuevos: 430 sin caja CeX válida, 28 consultas genéricas, 6 de plataforma desconocida y 3 incluidos con la consola.
- Errores corregidos:
  - «2 juegos» se valoraba como una Switch 2 de 301 €.
  - «Funda Nintendo Switch» se valoraba como un pack de Switch de 101 €.
  - FIFA 23 y FIFA 22 se valoraban como una consola Switch de 66 € dos veces.
  - «Animal Crossing New Leaf» se valoraba como una consola Switch.

### Las 12 alertas que dependían del margen de extras

Las 12 se enviaron en su día: 11 de Vinted y 1 de Wallapop, de los radares `switch_std_lite`, `switch_oled` y `new_3ds_family`. Replay de la aprobación con la configuración actual:

| Escenario | Aprobadas | Rechazadas |
|---|---|---|
| Con los extras antiguos (control: reproduce las originales) | 12 | 0 |
| Sin extras | 3 | 9 |
| Extras corregidos, solo verificables | 3 | 9 |
| Extras corregidos, cota superior | 5 | 7 |

- Con los extras verificables, ninguna de las 12 conserva un margen CeX positivo; con la cota superior, 6 lo conservan.
- La calificada como **mala** (`new_3ds_family`, una consola Switch valorada como extra) ahora se rechaza.
- La calificada como **buena** (`switch_oled`) también se rechaza en las dos cotas. Sus extras eran una caja de consola Switch para «Nintendo Switch Sports», Just Dance 2018 para «Just Dance Switch» y Naruto Storm 4 para «Naruto Switch». Es el coste de exigir una coincidencia demostrable.

## F0.2 · Conservación antes de las purgas

Migración aditiva en `init_db` y en el mantenimiento: tres tablas nuevas, sin purga, y la columna `ai_cost_log.rolled_up`.

- **`ai_cost_daily`**
  - Coste por día UTC, plataforma, radar, modelo y tipo de llamada.
  - Cada fila de `ai_cost_log` se suma una sola vez y queda marcada con `rolled_up = 1`. La agregación se acota al `MAX(id)` leído al empezar, porque `log_ai_cost` escribe por la conexión de quien llama: una fila escrita a mitad de la agregación queda para la siguiente.
  - La purga de 60 días solo borra filas ya sumadas: repetir el mantenimiento no duplica importes, y una fila que llegue tarde se suma una vez.
- **`vision_verdicts`**
  - Guarda la fase (`vision` o `alert`), la validez, la clase y el motivo del rechazo, el modelo identificado, los defectos, la caja, el riesgo, el tipo, el nivel y la puntuación, y los márgenes CeX y P2P.
  - De los extras guarda los consultados, los valorados y los descartados.
  - También guarda el título anonimizado, el precio y las características.
  - Se escribe al guardar el embedding, con la misma marca de tiempo, y el mantenimiento copia lo que falte antes de purgar.
- **`prescreen_decisions`**
  - Guarda las decisiones reales de la Puerta 1: decisión, confianza, clase de motivo, motivo anonimizado, modelo, título anonimizado, precio y características.
  - `ai_prescreen_cache` no guarda el texto del anuncio; esta tabla sí.
  - El *fail-open* ni se cachea ni se registra.
  - Las decisiones que ya estaban en `ai_prescreen_cache` antes de F0.2 se copian en el mantenimiento y en `/purgar_vistas`, pero solo con decisión, confianza y motivo: la caché guarda un hash, no el texto ni el radar. Se reconocen por `features_version` NULL.
- **Texto y características**
  - El título y el motivo pasan por `anonymize_listing_text`, que quita correos, URL, teléfonos o números largos y @usuarios, y recorta a 140 caracteres. Los números de modelo se mantienen (RED-001, 128GB).
  - `learning_features` (con `LEARNING_FEATURES_VERSION = 1`) guarda la clase del título según `classify_console_listing`, el número de palabras, la marca de lote y el precio. En la Puerta 1 añade además la longitud de la descripción e indicadores deterministas (defecto, caja, sin caja, cargador, lote).
  - No se guardan fotos, vendedores ni la respuesta completa de la IA.
- **Transacción**
  - `run_db_maintenance` conserva y purga dentro de un único `BEGIN IMMEDIATE`. Si algo falla hace `rollback` y no cambia nada; antes dejaba la transacción a medias.
  - `/purgar_vistas` también conserva antes de borrar, en la misma transacción, y nunca toca estas tablas.

### Validación

- **Tests (`test_retention_rollup.py`, 21):**
  - el coste purgado se conserva al céntimo, con llamadas y tokens;
  - el mantenimiento repetido no duplica;
  - las filas nuevas o tardías se suman una sola vez;
  - una fila sin sumar nunca se purga;
  - reinicio (`init_db` dos veces) y migración idempotente;
  - un fallo en la agregación o en mitad de la purga se deshace entero, y el siguiente mantenimiento lo hace bien;
  - visión y alerta en el mismo segundo se conservan como fases distintas;
  - los veredictos se copian antes de la purga y sobreviven a `/purgar_vistas`;
  - el texto se anonimiza;
  - la decisión de la Puerta 1 se registra, los aciertos de caché no la duplican y el *fail-open* no se registra;
  - las filas antiguas de la caché se copian antes de purgarse, y una decisión en vivo no se copia dos veces.
- **Copia de la BD de producción** (`run_isolated`, sin red; producción no se toca):

| Comprobación | Resultado |
|---|---|
| Coste agregado | 20.349 filas de `ai_cost_log` → 1.895 filas diarias, con el mismo total (2,398532 USD = 2,398532 USD) |
| Veredictos conservados | 3.190 de 3.190 (2.630 de visión y 560 de alerta); 322 con extras |
| Decisiones de la Puerta 1 | 2.436 copiadas de la caché, todas antes de su purga (1.889 `reject`, 498 `proceed`, 49 `unsure`) |
| Segundo mantenimiento | 0 filas agregadas, 0 copiadas, 0 rellenadas, 0 borradas; total sin cambios |
| Duración | 1,1 s la primera vez, 0,01 s la siguiente |
| Tamaño | `integrity_check` correcto; 54,9 → 58,2 MB (las tablas nuevas ocupan unos 2,2 MB) |

## Configuración (solo en el repositorio)

- **Pausados (11):** `digicams_premium`, `mirrorless_cameras`, `simracing_wheels`, `meta_quest_vr`, `personal_gpus`, `rtx_gpus`, `pc_cpus`, `pc_motherboards`, `pc_ram`, `pc_cases` y `pc_coolers`.
- **Activos (11):** `hdd_server_storage`, `new_3ds_family`, `switch_oled`, `switch_std_lite`, `switch2_consoles`, `steam_deck_handhelds`, `apple_high_liquidity`, `ps_vita`, `psp_consoles`, `retro_handhelds` y `pokemon_ds_gba`. Producción tiene hoy 22 activos.
- **Siguen pausados:** PS5, Kindle, Mini PC y calculadoras (estos tres, hasta F1.4).
- **`pokemon_ds_gba`:** `platforms` pasa a `["wallapop", "vinted"]` con sus `vinted_keywords` actuales (heartgold y soulsilver), en el commit `69bc453`.
- No cambia ningún tope, búsqueda ni frecuencia. En Vinted dejan de buscarse 5 radares y entra 1, así que hay menos peticiones.
- Aparte de esto, `config_diff.py` solo encuentra en producción el bloque `stores` y las plataformas retiradas en el saneamiento.

## Despliegue: comprobado, no hecho

- `tools/deploy.sh <etiqueta> --dry-run` se lanzó sobre `821ae49` con una etiqueta temporal, borrada después. Resultado: 513 tests OK y «producción no se ha tocado».
- El último commit de código (`1409222`) solo se ha probado con `run_isolated` (515 OK, misma imagen y copia de la BD). El dry-run definitivo se hará sobre la etiqueta de `main`.
- Después, producción sigue en `9ae6464` y no se creó ninguna etiqueta definitiva.

Pasos propuestos, todos decisión del propietario:

1. Fusionar esta rama en `main`.
2. Etiquetar en `main`.
3. Lanzar `tools/deploy.sh <etiqueta> --dry-run` desde `/home/miky/wallapop-sniper-dev` y después `tools/deploy.sh <etiqueta>`.
4. Con `python3 -I tools/config_diff.py`, revisar y aplicar con `--apply`. Además de las pausas, retira el bloque `stores` del saneamiento.

## Vuelta atrás

- **Código:** `tools/deploy.sh v2026.11.26-componentes --skip-tests`.
  - El esquema nuevo es compatible: el código anterior inserta en `ai_cost_log` e `item_embeddings` con lista de columnas, ignora las tablas nuevas y la columna `rolled_up` tiene valor por defecto.
  - Las tablas nuevas no se borran; al volver a desplegar, las filas de coste escritas mientras tanto se suman entonces.
- **Experimento de Vinted:** `git revert 69bc453` y `config_diff --apply`, o en caliente quitando `vinted` de `platforms` con `/radares`.
- **Pausas:** `git revert 309ee80`, o reactivar cada radar con `/radares`.

## Limitaciones y lo que no se ha probado

- No hay ninguna ejecución real en producción: ni escáneres ni el bot con el código nuevo, ni la Puerta 1 o la visión con IA real.
- Las cotas del replay de F0.1 dependen de la caché offline: 89 cajas antiguas no se pueden verificar. Con el espejo completo de CeX la cifra real estará entre las dos cotas.
- F0.1 rechaza extras ambiguos legítimos (el caso calificado como bueno). No se ha medido cuántos chollos reales se pierden; hace falta F0.4 y el conjunto de referencia humano.
- `reason_class` es una clasificación aproximada por palabras clave: 459 de 3.190 veredictos quedan como `other`. Va versionada para poder recalcularla.
- No se ha probado una concurrencia real entre los escáneres y el bot durante el mantenimiento. `BEGIN IMMEDIATE` y `busy_timeout=30000` serializan las conexiones distintas, y el bloqueo dura menos de 1 s la primera vez y 0,01 s después.
- Las decisiones de la Puerta 1 anteriores al despliegue solo conservan decisión y motivo, sin título ni radar: no sirven para entrenar, solo para contar.
- El experimento de Vinted no se ha ejecutado: no se sabe cuántos anuncios ni qué calidad dará.
- Los textos guardados son títulos anonimizados, no descripciones. La anonimización es por expresiones regulares y puede dejar pasar datos con formatos raros.

## Riesgos

- Hasta que se despliegue F0.2 se siguen perdiendo veredictos: `item_embeddings` purga los de hace 30 días cada día (el más antiguo es del 10/11), y `ai_cost_log` empieza a perder filas el 02/01/2027.
- Habrá menos alertas de lote en Switch y 3DS de Vinted. Es lo esperado, pero conviene vigilarlo las dos primeras semanas.
- Las tablas nuevas crecen sin purga, unos 5 MB al mes al ritmo actual: unos 1,2 MB de veredictos de visión y unos 4 MB de decisiones de la Puerta 1, que serán unas 10.000 al mes.

## Confirmación

No se ha modificado producción: ni el código desplegado (sigue en `9ae6464`, sin cambios), ni `data/config.json`, ni los contenedores, ni la BD. El mantenimiento y la migración se ejecutaron solo sobre copias en `run_isolated`.

El único rastro está en el repositorio git que comparten desarrollo y producción (`/opt/wallapop-sniper/.git`) y viene del dry-run autorizado:

- la etiqueta temporal `it2-dryrun-candidate`, creada y borrada;
- un worktree temporal de `deploy.sh`, añadido y retirado;
- el archivo de bloqueo `data/.deploy.lock`, que `deploy.sh` abre y deja vacío (ya lo estaba).

Los commits de esta rama están en ese mismo repositorio, como siempre con los worktrees de desarrollo. No hubo llamadas a Gemini, OpenRouter, CeX ni a los marketplaces, no se instalaron dependencias, no se borraron datos y no se hizo push.

## Siguiente tarea recomendada

1. Desplegar esta iteración y aplicar la configuración, cuanto antes por la pérdida diaria de veredictos.
2. Después, **F0.4**: feedback en dos ejes (si el veredicto era correcto y si la operación era rentable) sobre `vision_verdicts`, para medir el coste real de F0.1 y empezar el conjunto de referencia humano.
