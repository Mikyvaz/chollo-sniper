# Diseño — Base de datos de mercado real

**Fecha:** 18/11/2026 · **Estado:** propuesta, pendiente de que el propietario decida los parámetros del §11.
**Relación con otros documentos:** amplía la tarea S4.3 de [`2026-11-18-auditoria-integral.md`](2026-11-18-auditoria-integral.md) y alimenta la fase B del [plan del 17/11](2026-11-17-plan-producto-pulido.md). Las tareas M0–M6 siguen el mismo formato que el plan maestro (bloque **Archivos**, test primero, entrada en `registro.md` y commit atómico).

---

## 0. Objetivo

Registrar qué pasa con los anuncios del mercado de segunda mano, se alerten o no. La meta es responder con datos, y no con intuición, a estas preguntas:

1. **Liquidez:** ¿qué modelos se venden en menos de 24 h y cuáles se quedan semanas?
2. **Precio:** ¿a qué precio se vende realmente cada modelo, relativo a CeX y a la mediana del mercado? ¿Qué precio de compra deja margen?
3. **Rasgos del anuncio:** ¿qué hace que un anuncio se venda antes? Fotos, descripción, caja y accesorios, reputación del vendedor, hora de publicación, envío.
4. **Fraude:** ¿qué patrones comparten los anuncios de cuentas que desaparecen? Ejemplo real: en 24 h salieron 14 anuncios «Playstation 5 standard 300 €», todos de cuentas con 0 valoraciones.
5. **Radares:** ¿qué consultas traen anuncios que de verdad se venden, y cuáles solo consumen cuota?

El resultado no es un modelo de IA, sino tablas fiables que mejoran tres cosas: los precios tope de los radares, la nota de cada chollo y las reglas antifraude. Un modelo predictivo solo tendrá sentido cuando haya miles de etiquetas (§8 de la auditoría).

---

## 1. Qué hay hoy y por qué no basta

| Fuente | Volumen | Qué guarda | Limitación |
|---|---|---|---|
| `market_seen_items` | 91.055 filas; unos 3.000 anuncios nuevos al día en Wallapop y otros tantos en Vinted | id, título, precio, fecha, estado | Nada del anuncio más allá del título y el precio, ni qué pasó después |
| `alert_outcomes` + `alert_outcome_checks` | 806 alertas | Estado a 15 min–72 h, visitas, favoritos, conversaciones, cuenta del vendedor | **Sesgo de selección:** solo sigue lo que el sistema ya alertó, así que únicamente aprende sobre lo que ya le gustaba |
| `price_history` | 1.549 | Precio validado por la IA | Sin modelo normalizado ni resultado de venta |
| `deals.alert_context_json` | 809 (506 vacíos, del 31/10 al 10/11) | Perfil del vendedor, hora de publicación | Solo alertas |

Además:

- **Etiqueta ambigua en Wallapop.** De las 223 alertas de 14 días, 112 quedaron como «desaparecida» frente a 26 «vendida». Un anuncio que desaparece puede estar vendido, retirado o eliminado por fraude.
- **Sesgo de precio.** Las búsquedas piden `max_sale_price` (Wallapop) y `price_to` (Vinted), así que nunca vemos el tramo caro del mercado. Esto se trata en M6.
- **`published_at`** solo está en 295 de las 806 alertas.

---

## 2. Principios

1. **No tocar el camino crítico de las alertas.** La captura es *best-effort*: si falla, se cuenta el error y se sigue. Nunca retrasa ni bloquea una alerta.
2. **Coste de IA cero por defecto.** Los rasgos se calculan de forma determinista (reglas de texto ya existentes en `text_rules.py`). La IA solo interviene en M4, para redactar un resumen semanal a partir de tablas ya agregadas, nunca sobre anuncios sueltos.
3. **Guardar el anuncio en el momento.** Cuando un anuncio desaparece, ya no se puede consultar. Todo lo que no se guarda al capturarlo se pierde.
4. **Muestra con peso conocido.** Cada fila sabe con qué probabilidad entró en la muestra, para que el análisis corrija el sesgo. Las alertas entran siempre (peso 1); el resto, por sorteo determinista.
5. **Etiquetas explícitas con su grado de confianza.** «Vendido» confirmado no es lo mismo que «probablemente vendido».
6. **Las peticiones a las plataformas están acotadas.** El seguimiento de mercado usa el mismo ritmo e IP que `outcome_tracker` y siempre va después de las alertas. El tope se fija en configuración (§4).
7. **Datos personales mínimos.** Ni nombres, ni fotos, ni conversaciones. El id del vendedor se guarda en claro solo mientras se sigue el anuncio (§8).
8. **El sistema sugiere y el propietario decide.** Ningún cambio de configuración se aplica solo (M5).

---

## 3. Modelo de datos

Va en un archivo aparte, **`data/market.db`**:

- **Contención:** no compite por escritura con los escáneres en `sniper.db`.
- **Retención:** su política es distinta y puede crecer sin hinchar la base operativa.
- **Copias:** se copia por separado (S0.3).
- **Análisis:** cruza con `sniper.db` mediante `ATTACH`.

Se abre con un `get_market_db()` que aplica los mismos `PRAGMA` que `get_db()` (WAL y `busy_timeout=30000`, invariante 4).

```sql
-- Un anuncio de la muestra, con lo que se sabía de él al capturarlo
CREATE TABLE market_listings (
    platform        TEXT NOT NULL,
    item_id         TEXT NOT NULL,
    captured_at     DATETIME NOT NULL,
    published_at    DATETIME,             -- fecha real de publicación si la plataforma la da (M0)
    stratum         TEXT NOT NULL,        -- 'alerted' | 'random' | 'focus'
    sample_weight   REAL NOT NULL,        -- 1 / probabilidad de inclusión de ese día
    radar_id        TEXT,
    query           TEXT,
    model_key       TEXT,                 -- modelo normalizado (p. ej. 'ps5_slim_disc'); NULL si no se reconoce
    title           TEXT,
    description     TEXT,                 -- se recorta a rasgos a los 180 días (§8)
    price           REAL,
    shipping_eur    REAL,
    landed_cost     REAL,
    currency        TEXT,
    country         TEXT,
    city            TEXT,
    condition       TEXT,                 -- estado declarado (Vinted 'status'; Wallapop si existe)
    photo_count     INTEGER,
    cex_cash        REAL,                 -- del espejo cex_catalog_mirror en ese momento, sin llamadas
    cex_sell        REAL,
    seller_id       TEXT,                 -- en claro solo mientras done = 0 (§8)
    seller_hash     TEXT,                 -- blake2b con sal; se conserva
    seller_reviews  INTEGER,              -- NULL = no consultado (invariante 7)
    seller_rating   REAL,                 -- escala 0–5 ya normalizada (invariante 5)
    seller_sales    INTEGER,
    seller_age_days INTEGER,
    seller_profile_status TEXT,           -- ok | unavailable | not_applicable
    is_pro_seller   INTEGER,
    features_json   TEXT,                 -- rasgos de texto deterministas (§3.1), versionados
    features_version INTEGER,
    pipeline_stage  TEXT,                 -- hasta dónde llegó en el pipeline (M2); NULL si no se sabe
    pipeline_version TEXT,
    config_hash     TEXT,                 -- S4.4
    deal_id         TEXT,                 -- enlace a deals si se alertó
    next_check_at   DATETIME,
    checks_done     INTEGER DEFAULT 0,
    done            INTEGER DEFAULT 0,
    label           TEXT,                 -- §5, calculada por label_outcome()
    label_confidence TEXT,                -- 'high' | 'medium' | 'low'
    label_version   INTEGER,
    first_unavailable_at DATETIME,
    reserved_seen_at DATETIME,
    last_price      REAL,
    price_drops     INTEGER DEFAULT 0,
    PRIMARY KEY (platform, item_id)
);

-- Cada comprobación de estado (equivalente a alert_outcome_checks)
CREATE TABLE market_checks (
    platform      TEXT NOT NULL,
    item_id       TEXT NOT NULL,
    checked_at    DATETIME NOT NULL,
    status        TEXT,                   -- available | reserved | sold | gone | unavailable | unknown
    http          INTEGER,
    price         REAL,
    views         INTEGER,
    favorites     INTEGER,
    conversations INTEGER,
    detail        TEXT
);
CREATE INDEX idx_market_checks_item ON market_checks(platform, item_id);

-- Cuántos anuncios nuevos se vieron y cuántos entraron cada día, para calcular los pesos exactos
CREATE TABLE market_sampling_days (
    day        TEXT NOT NULL,             -- YYYY-MM-DD, Europe/Madrid
    platform   TEXT NOT NULL,
    stratum    TEXT NOT NULL,
    seen_new   INTEGER DEFAULT 0,
    sampled    INTEGER DEFAULT 0,
    capped     INTEGER DEFAULT 0,         -- descartados por llegar a max_per_day
    PRIMARY KEY (day, platform, stratum)
);
```

**Alertas:**

- Las alertas siguen con su seguimiento actual en `alert_outcomes`. `/resultados` no cambia.
- Cada alerta tiene además una fila en `market_listings` (estrato `alerted`, `deal_id` relleno).
- Su resultado se copia de `alert_outcomes` en lugar de pedirse otra vez a la plataforma. Así no se duplican peticiones.

### 3.1 Rasgos de texto (`features_json`)

Se calculan con funciones puras y versionadas (`features_version`). Si cambian las reglas, se recalculan desde `title` y `description` mientras se conserve la descripción:

- longitud del título y de la descripción;
- número de fotos;
- menciona caja, factura o garantía;
- número de mandos o juegos incluidos;
- palabras de defecto («no funciona», «para piezas»; ya en `fraud_signals.py`);
- precintado;
- «urge» / «negociable»;
- envío o solo en mano;
- teléfono camuflado;
- emojis o mayúsculas excesivas.

---

## 4. Muestreo y presupuesto de peticiones

**Sorteo determinista sin estado:** un anuncio entra en el estrato `random` si
`int.from_bytes(blake2b(f"{platform}:{item_id}", digest_size=8)) % 10_000 < rate × 10_000`.
Es reproducible, no necesita tabla de «ya sorteado» y da el mismo resultado si el anuncio se vuelve a ver.

| Estrato | Qué entra | Tasa inicial propuesta | Peso |
|---|---|---|---|
| `alerted` | Todas las alertas | 100 % | 1 |
| `random` | Anuncios nuevos de cualquier radar | Wallapop 10 % (≈290 al día), Vinted 5 % (≈150 al día) | `seen_new / sampled` del día |
| `focus` | Modelos clave definidos en configuración (p. ej. PS5, Switch 2, Steam Deck) | 100 % hasta el tope diario | `seen_new / sampled` del estrato |

**Comprobaciones:** a los 30 min, 3 h, 24 h, 72 h y 7 días (5 por anuncio). Un anuncio se cierra antes si alcanza un estado final (`sold` / `gone`).

**Presupuesto, en el peor caso, sin cierres anticipados:**

| Plataforma | Anuncios al día | Peticiones al día | Peticiones por hora | Capacidad del tracker (ritmo actual) | Escáner como referencia |
|---|---|---|---|---|---|
| Wallapop | ≈290 | ≈1.450 | ≈60 | 600 por hora (1 cada 6 s) | ≈3.600 por hora |
| Vinted | ≈150 | ≈750 | ≈31 | 180 por hora (1 cada 20 s) | ≈1.080 por hora (0,3 por segundo) |

Para Vinted supone un ≈3 % más de peticiones sobre la cuota del escáner, desde la misma IP.

**Reglas:**

- `market.max_per_day` por plataforma es un tope duro.
- El seguimiento de mercado solo corre cuando no quedan comprobaciones de alertas pendientes. Respeta `_backoff_until`: si una plataforma devuelve 403/429, se pausa también el mercado.
- No usa nunca los tokens prioritarios del escáner (invariante 8), porque va por su propio ritmo en otro contenedor.

**Datos del primer chequeo sin peticiones extra:**

- **Wallapop:** la ficha de la API v3 que ya pide el tracker trae descripción, contadores e imágenes. Los campos exactos se confirman en M0.
- **Vinted:** el HTML de la ficha que ya se descarga trae la descripción y las valoraciones (`parse_vinted_seller_feedback`).
- **Perfil del vendedor:** en los anuncios no alertados, se pide una vez por vendedor en el primer chequeo, con la caché `seller_profile_cache`. Cuenta dentro del mismo tope.

---

## 5. Etiquetas de resultado

`label_outcome(checks, seller_status) -> (label, confidence)` es una función pura con una tabla de casos en los tests:

| Etiqueta | Regla | Confianza |
|---|---|---|
| `sold` | La plataforma marca «vendido» (`sold.flag` en Wallapop; «Vendido» en Vinted) | high |
| `sold_probable` | Visto reservado y después desaparecido | medium |
| `fraud` | Desaparecido y la cuenta del vendedor eliminada o suspendida a las 24 h | high |
| `relisted` | Desaparecido y el mismo vendedor publica un título y precio parecidos (±10 %) en 7 días | medium |
| `withdrawn` | Desaparecido sin reserva previa, con la cuenta activa y sin republicar | low (puede ser una venta fuera de la app) |
| `unsold_7d` | Disponible a los 7 días | high |
| `unknown` | Más de la mitad de las comprobaciones sin respuesta válida | — |

**Medidas que acompañan a la etiqueta:**

- **Tiempo hasta el resultado:** `first_unavailable_at − published_at`, o `− captured_at` si falta la fecha de publicación (se marca).
- **Precio de cierre aproximado:** `last_price` antes de desaparecer.
- **Bajadas de precio:** `price_drops`.

**Mejora de etiqueta pendiente de M0.** Si Wallapop expone los artículos vendidos del perfil público del vendedor, `withdrawn` se puede convertir en `sold` o descartar. Se investiga en M0; si no existe, se queda en confianza baja y se dice en el informe.

**Validación:** las calificaciones manuales (`alert_feedback`, 📝 Calificar) y las reacciones de S4.3 sirven para medir la precisión de las etiquetas automáticas en las alertas.

---

## 6. Análisis y salidas

**`tools/market_report.py`:**

- **Modo de ejecución:** solo lectura, con `ATTACH` a `sniper.db`. Compatible con `tools/run_isolated.sh`.
- **Peso de cada anuncio:** todos los porcentajes usan `sample_weight`.
- **Celdas pequeñas:** no se muestra ninguna con n < 30; cada porcentaje lleva un intervalo de Wilson al 95 %.

| Informe | Contenido |
|---|---|
| Liquidez por modelo | % vendido o probable en 24 h, 72 h y 7 días; mediana del tiempo de venta |
| Precio por modelo | P25/P50/P75 del precio de los vendidos frente a los no vendidos; relación con `cex_cash` y `cex_sell` |
| Rasgos | Diferencia en el % de venta a 72 h según cada rasgo (fotos ≥ 4, caja, descripción larga, vendedor con ≥ 10 valoraciones, hora de publicación), dentro del mismo modelo |
| Fraude | Rasgos más frecuentes en `fraud` frente al resto; títulos y precios repetidos entre cuentas nuevas |
| Radares | Por consulta: anuncios capturados, % vendidos, alertas, coste en peticiones |
| Calidad de los datos | Cobertura de etiquetas, % `unknown`, errores de captura, peticiones usadas frente al tope |

**Salidas:**

- **Resumen semanal en Discord** (domingo por la noche), sin sonido.
- **Copia en `docs/reports/`.**
- **Párrafo interpretativo opcional** de `gemini-3.5-flash-lite` (menos de 0,001 $), que solo recibe las tablas agregadas y no puede añadir cifras. Si el presupuesto de IA está en pausa, el informe sale sin ese párrafo.

---

## 7. Cómo vuelve al sistema (M5)

`tools/market_suggestions.py` genera **propuestas**, que se revisan y se aplican con commit, nunca solas:

1. **Precio tope por radar:** a partir del precio de cierre de los vendidos de cada modelo, menos comisiones y el margen mínimo de `resolve_min_profit`.
2. **Factor de liquidez para la nota (fase B):** un modelo que se vende en horas merece más nota con el mismo margen que uno que tarda semanas.
3. **Señales antifraude nuevas:** candidatas en forma de regla determinista para `fraud_signals.py` (por ejemplo, «mismo título y precio en ≥ 3 cuentas con 0 valoraciones en 24 h»), cada una con su tasa de acierto medida sobre `fraud`.
4. **Cadencia:** las consultas con poca venta real pasan a *standard*; las de venta rápida, a *hot*. Complementa el reparto adaptativo actual, que se basa en candidatos y alertas.

---

## 8. Privacidad y retención

**Qué se guarda y cuánto tiempo:**

- **No se guarda:** nombres o alias de vendedores, fotos, mensajes ni ubicación más precisa que la ciudad.
- **`seller_id`:** en claro solo mientras el anuncio se sigue (`done = 0`). Al cerrarlo se borra y queda `seller_hash`, con una sal en `.env` (`MARKET_SALT`). El hash permite contar anuncios por vendedor sin identificarlo.
- **`description`:** se conserva 180 días y después se borra, conservando `features_json`. Para recalcular rasgos con reglas nuevas solo valen los últimos 180 días.
- **`market_checks`:** también se conserva 180 días; después solo queda la etiqueta en `market_listings`.

**Tamaño estimado:**

- unas 450 filas al día de ≈1,5 KB y unas 2.200 comprobaciones de ≈100 B;
- en total, ≈250 MB al año antes de la purga y bastante menos después;
- la limpieza va en el mismo trabajo de mantenimiento único (S2.4).

---

## 9. Tareas

**Orden:**

1. **M0 primero:** es una investigación que no toca producción.
2. **M1 y M3**, en cuanto estén S0.1 (desarrollo separado de producción) y S0.3 (copias): los datos solo valen si se acumulan desde pronto y sin riesgo de perderlos.
3. **M2 con S3.1:** se apoya en el pipeline común, para no repetir enganches en los tres escáneres.

| Id | Tarea | Tamaño | Depende de | Decisión del propietario |
|---|---|---|---|---|
| M0 | Sonda de campos y de etiquetas | S | — | Autorizar ≈30 peticiones manuales |
| M1 | Almacén y captura en el momento | M | S0.1, S0.3 | Parámetros del §11 |
| M2 | Etapa alcanzada en el pipeline | S | S3.1 | No |
| M3 | Seguimiento y etiquetas | M | M1 | No |
| M4 | Informe de mercado | M | M3 + 14 días de datos | No |
| M5 | Sugerencias para radares, nota y antifraude | M | M4 + 30 días de datos, S1.5 | Aprobar cada propuesta |
| M6 | Barrido de mercado sin tope de precio (opcional) | S | M4 | Sí (cuota) |

**M0. Sonda de campos y de etiquetas.**

- **Archivos:** `docs/audits/2026-11-11-sondas/probe_market_fields.py` (nuevo), `tests/fixtures/market/*.json` (nuevos, sin datos personales).
- **Qué hacer:**
  - Guarda una muestra pequeña y anonimizada de las respuestas reales: búsqueda y ficha v3 de Wallapop; catálogo y ficha de Vinted.
  - Comprueba qué campos existen de verdad: fecha de publicación (`created_at` en Wallapop; en Vinted, la marca de tiempo de la foto), descripción, número de fotos, estado, vendedor profesional, contadores.
  - Comprueba si Wallapop distingue un anuncio vendido de uno eliminado, mirando la ficha y los artículos vendidos del perfil público.
- **Modo seguro:**
  - La ejecuta el propietario a mano, o el agente con autorización expresa: ≈30 peticiones a ritmo lento y nunca desde los tests.
  - Las fixtures se publican sin ids reales de vendedores.
- **Comprobar:** tabla de campos disponibles añadida a este documento; las fixtures cargan en los tests.

**M1. Almacén y captura en el momento.**

- **Archivos:** `market_store.py` (nuevo), `core_engine.py` (`get_market_db`), `sniper.py`, `vinted_sniper.py`, `multi_sniper.py` (una llamada cada uno), `config.json` (sección `market`), `tests/unit/test_market_store.py` (nuevo).
- **Qué hacer:**
  - **`market_store.py`:** crea las tablas del §3 y ofrece estas funciones:
    - `should_sample(platform, item_id, rate)` (pura);
    - `extract_snapshot(platform, raw_item, radar)` (pura; cubre los campos confirmados en M0);
    - `compute_features(title, description)` (pura, versionada);
    - `capture(conn, platform, raw_item, radar, stratum)`: `INSERT OR IGNORE`, que actualiza `market_sampling_days` y nunca lanza excepciones (`try/except` con contador de errores y log de nivel aviso).
  - **Escáneres:** cada uno llama a `capture` en el punto donde `check_item_seen_or_dropped` confirma que el anuncio es nuevo. Es un solo enganche por escáner; el pipeline no cambia.
  - **Alertas:** se enlazan desde `register_new_alerts` en el tracker, no desde los escáneres.
  - **Configuración:** `market.enabled` (por defecto `false` hasta desplegar), `sample_rate`, `max_per_day` y `focus_models` por plataforma. Se lee con `load_config` (invariante 10).
- **Test primero:**
  - el sorteo es determinista y respeta la tasa (±1 % en 100.000 ids sintéticos);
  - las fixtures de M0 producen un snapshot completo;
  - el tope diario se cumple y se cuenta;
  - un fallo de la base de datos dentro de `capture` no propaga la excepción.
- **Comprobar:**
  - con `enabled=false`, la latencia y la salida de los escáneres no cambian (tests existentes);
  - en el entorno aislado, una réplica de un día de `market_seen_items` genera unos 290 + 150 snapshots.

**M2. Etapa alcanzada en el pipeline.**

- **Archivos:** `pipeline.py` (de S3.1), `market_store.py`, `tests/unit/test_market_store.py`.
- **Qué hacer:**
  - `set_stage(conn, platform, item_id, stage, reason)`: un `UPDATE` barato que solo actúa si la fila existe, en cada salida del pipeline común. Etapas: `filtered`, `fraud_blocked`, `pregate_rejected`, `prescreen_rejected`, `duplicate`, `vision_rejected`, `alerted`.
  - Hacerlo antes de S3.1 obligaría a tocar 39 llamadas a `mark_item_seen` repartidas entre los tres escáneres.
- **Comprobar:** cada etapa aparece en al menos un test de caracterización de S3.1.

**M3. Seguimiento y etiquetas.**

- **Archivos:** `outcome_tracker.py`, `market_store.py` (`label_outcome`, `complete_snapshot`), `tests/unit/test_market_labels.py` (nuevo).
- **Qué hacer:**
  - En `run_cycle`, después del lote de alertas y solo si no quedan comprobaciones de alertas vencidas, procesar hasta `BATCH` comprobaciones de mercado con los mismos `_wait_pace`, `_backoff_until` y comprobadores (`check_wallapop`, `check_vinted`).
  - En el primer chequeo, completar el snapshot (descripción y perfil del vendedor) con la misma respuesta, sin peticiones extra salvo el perfil, que va con caché.
  - Las filas del estrato `alerted` copian el resultado de `alert_outcomes` y no hacen peticiones.
  - Al cerrar un anuncio: `label_outcome`, borrar `seller_id` y guardar `seller_hash`.
  - Detectar `relisted` con el título normalizado (`normalize_text_for_cache`) y el mismo `seller_hash` en 7 días.
- **Test primero:**
  - la tabla de casos de §5, fila por fila;
  - las alertas siempre van antes que el mercado;
  - un 429 pausa ambos;
  - el `seller_id` desaparece al cerrar.
- **Comprobar:**
  - en el entorno aislado sin red, con comprobadores falsos, un día simulado no supera `max_per_day`;
  - las peticiones por hora quedan dentro del §4.

**M4. Informe de mercado.**

- **Archivos:** `tools/market_report.py` (nuevo), `bot.py` (tarea semanal), `tests/unit/test_market_report.py` (nuevo).
- **Qué hacer:** los informes del §6, con pesos, n mínimo e intervalos de Wilson, más el resumen semanal en Discord sin sonido.
- **Test primero:** una base sintética con resultados conocidos reproduce los porcentajes ponderados esperados; una celda con n < 30 no se muestra.
- **Comprobar:** se ejecuta sobre una copia real dentro de `run_isolated.sh` en menos de 10 s.

**M5. Sugerencias.**

- **Archivos:** `tools/market_suggestions.py` (nuevo), `tests/unit/test_market_suggestions.py` (nuevo).
- **Qué hacer:** las cuatro propuestas del §7, cada una con su cifra de respaldo (n, intervalo, periodo). La salida es un diff de `config.json` propuesto o una regla candidata, que no se aplica.
- **Comprobar:** cada propuesta incluye el número de anuncios en que se basa y no se emite ninguna con n < 50.

**M6. Barrido de mercado (opcional).**

- **Archivos:** `config.json`, `sniper.py`, `vinted_sniper.py`.
- **Qué hacer:** una consulta por modelo clave sin tope de precio, a cadencia muy lenta (≤ 1 cada 30 min), solo para alimentar la muestra.
- **Por qué es opcional:** corrige el sesgo de precio del §1, pero consume cuota del escáner. Se decide después de M4.

---

## 10. Riesgos

| Riesgo | Mitigación |
|---|---|
| Las peticiones extra provocan un bloqueo en Vinted | Tope diario, ritmo compartido con el tracker, pausa ante un 403/429 y el mercado siempre después de las alertas. Se empieza al 5 % y se mide una semana antes de subir |
| Etiquetas malas en Wallapop (`withdrawn`) | Confianza explícita, M0 investiga una fuente mejor y las calificaciones manuales miden la precisión |
| Conclusiones con pocos datos | n mínimo, intervalos y peso de muestreo en todos los informes; las sugerencias necesitan n ≥ 50 |
| La captura ralentiza los escáneres | Un único `INSERT OR IGNORE` en un archivo de base de datos separado; prueba de latencia en M1; `enabled=false` como interruptor |
| Pérdida de datos acumulados | Depende de S0.3; `market.db` entra en la copia diaria y en la del portátil |
| Cambios de la API de las plataformas | El snapshot sale de los mismos campos que ya usa el escáner; los campos opcionales que faltan se guardan como `NULL` y se cuentan en el informe de calidad |

**Lo que no hará este diseño:**

- un modelo predictivo de aprendizaje automático;
- IA por anuncio;
- compra automática;
- seguimiento de vendedores fuera de los anuncios de la muestra.

---

## 11. Parámetros que debe decidir el propietario

| Parámetro | Propuesta | Alternativa |
|---|---|---|
| Tasa del estrato `random` | Wallapop 10 %, Vinted 5 % | Más alta cuando la primera semana confirme que no hay bloqueos |
| Modelos `focus` | PS5 (todas las versiones), Switch 2, Steam Deck | Los 5 radares con más alertas |
| Comprobaciones | 30 min, 3 h, 24 h, 72 h, 7 días | Añadir 30 días para medir la venta lenta (+1 petición por anuncio sin cerrar) |
| Retención de descripciones | 180 días | 365 días (≈ +100 MB) |
| Resumen semanal | Domingo 21:00, sin sonido, en el canal de salud | Solo en `docs/reports/` |
| Plataformas | Wallapop y Vinted | Añadir eBay (sus volúmenes son pequeños) |
