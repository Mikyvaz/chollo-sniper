# Hoja de ruta

Estado del trabajo y siguientes pasos. El detalle de cada tarea (evidencia, archivos, pruebas, aceptación y vuelta atrás) está en [`SNIPER_V2_PLAN.md`](SNIPER_V2_PLAN.md), y los datos que lo justifican en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json). Actualiza este archivo al cerrar cada bloque. Las rutas `core_engine.py`, `sniper.py`… del plan están ahora en `app/`.

## Estado actual

- **Producción:** etiqueta `v2026.11.26-componentes` (26/11/2026), todavía con cinco servicios (incluido `multi-sniper`) y el código en la raíz. Ni el saneamiento ni la iteración 2 **están desplegados**.
- **Plataformas:** Wallapop y Vinted. eBay, Milanuncios, Cash Converters y TodoColección se retiraron del código (18 de 1.052 alertas, ninguna calificada).
- **Radares:** 26 en `config.json`. En el repositorio quedan 11 activos tras la iteración 2; producción sigue con su `data/config.json` (22 activos) hasta que se aplique. La PS5 está en pausa desde el 26/11 (53 % de las alertas, ninguna calificada como buena).

## Hecho

### 10/12/2026 · Iteración 2: lotes y conservación de datos (sin desplegar)

Detalle, mediciones y vuelta atrás en [`ITERATION_02_RESULT.md`](ITERATION_02_RESULT.md).

- **F0.1** (`9d68adf`): `evaluate_bundle_cex_bonus` valora cada extra con la plataforma de la consola principal, solo en categorías de juegos o accesorios de CeX, sin consultas genéricas, sin accesorios que ya trae la caja, sin contar dos veces y con efectivo y vale por separado. Límite de extras común a prompt, parser y evaluador. En el histórico, 9 de las 12 alertas que dependían del margen de extras no se habrían enviado con los datos verificables.
- **F0.2** (`28eef84`, `821ae49`, `1409222`): `ai_cost_daily`, `vision_verdicts` y `prescreen_decisions`, sin purga (las decisiones ya cacheadas se copian sin título); agregación idempotente y purga en una sola transacción; `/purgar_vistas` ya no borra el histórico. Migración aditiva comprobada en una copia de la BD de producción.
- **Configuración** (`309ee80`, `69bc453`, solo en el repositorio): 11 radares en pausa; Vinted experimental en `pokemon_ds_gba` en un commit aparte.
- Suite: 467 → 515 pruebas, todas OK.

**Urgencia:** `item_embeddings` ya pierde cada día los veredictos de hace 30 días (el más antiguo es del 10/11) y `ai_cost_log` empieza a perder filas el 02/01/2027. F0.2 solo los conserva desde que se despliegue.

### 10/12/2026 · Saneamiento del repositorio (sin desplegar)

- Tiendas secundarias fuera: `multi_sniper.py`, `store_breaker.py`, sus scrapers de `core_engine.py`, el seguimiento de eBay y el servicio `multi-sniper`. Se conservan los colores, emojis y URLs de esas plataformas para las alertas antiguas de la BD (cubre F1.3 del plan).
- `deploy.sh` espera solo a los cuatro servicios restantes y recrea con `--remove-orphans`, que retira el contenedor `multi-sniper`.
- Código en `app/` (en el contenedor sigue plano en `/app`). Documentación reducida a `README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md`, esta hoja de ruta y el diagnóstico V2 (cubre la parte de documentos de F5).
- Eliminados: `AUDIT_CONCLUSION.md`, `docs/audits/`, `docs/reports/`, los 40 tests heredados de `tests/` (sin arnés; algunos escribían la BD o el `config.json` reales), siete herramientas de un solo uso y los agentes y skills ligados al plan del 11/11 con modelos inexistentes (cubre F0.5). Todo sigue en el historial de git.
- Suite: 491 → 467 pruebas, todas OK. Las que faltan probaban módulos eliminados.

**Para desplegarlo** (decisión del propietario):
1. Con el checkout de desarrollo (`/home/miky/wallapop-sniper-dev`) en `main` al día, etiquetar y lanzar desde ahí `tools/deploy.sh <etiqueta> --dry-run` y después el despliegue. El `deploy.sh` debe ser el de este saneamiento (commit 962426d o posterior): el de producción y el de `plan-fase-3` todavía esperan a `multi-sniper` y no retiran el contenedor.
   - Si se desplegó con el `deploy.sh` antiguo: `docker rm -f multi-sniper` en producción y comprobar que en la raíz de `/opt/wallapop-sniper` no han aparecido directorios vacíos con nombre `*.py` (Docker los crea si reinicia ese contenedor con sus volúmenes antiguos, y romperían la vuelta atrás).
2. `python3 -I tools/config_diff.py` y `--apply` para quitar de `data/config.json` el bloque `stores` y las plataformas retiradas. Mientras no se aplique, esas entradas no hacen nada.
3. Vuelta atrás: `tools/deploy.sh v2026.11.26-componentes --skip-tests`.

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
| 1–2 | ~~F0.1~~, ~~F0.2~~ y pausas de F1.2 hechos (sin desplegar). Queda: desplegar y aplicar la configuración; **F0.3** coste de IA atribuible y conciliable con la factura; **F0.4** feedback en dos ejes | Datos para evaluar |
| 3 | **F1.1** clasificador determinista en sombra y después aplicado; **F1.4** modo `ai_mode: "off"` | Menos llamadas a la Puerta 1 |
| 4–6 | **F2** motor de lotes (en sombra, luego alertas); **F3** tablas de liquidez; **F4** dashboard privado de solo lectura | Lotes rentables medidos |
| 7+ | **F5** partir `core_engine.py` (7.000 líneas) en módulos; **F6** radares nuevos | Según las métricas |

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

- Coste de IA sin conciliar. Cuenta de Gemini (captura del 10/12/2026, 12/09–10/12/2026, todas las claves API y modelos): consumo bruto 11,86 €, créditos y descuentos 11,86 €, importe neto 0 €; contador mensual 1,24 € sobre un límite de 10 €. Sustituye a la estimación anterior de 7-8 €/mes. No permite atribuir todo el consumo a Sniper (incluye otras claves) ni compararlo con `ai_cost_log`, que registra 2,39 USD entre el 03/11 y el 10/12 y no cubre septiembre ni octubre. Para conciliar hace falta el desglose por clave y por día de la consola de Gemini (F0.3). `ai_cost_daily` conserva el histórico a partir del despliegue de F0.2.
- `market_seen_items` es común a todos los radares: un anuncio descartado por un radar queda visto para los demás de la misma búsqueda.
- Tablas heredadas `seen_items` y `vinted_seen_items` (duplicadas en `market_seen_items`) y `cex_cache` vacía: candidatas a borrarse en una migración posterior, con copia previa.
- En producción, `data/` tiene unos 100 MB de copias sueltas sin comprimir y una exportación CSV de 100 MB con datos sensibles, fuera de la rotación de copias.
- El *healthcheck* de Docker solo mide el latido, no si el escáner lee anuncios.
- `ai_text` en `send_discord_alert` se construye y no se usa.
