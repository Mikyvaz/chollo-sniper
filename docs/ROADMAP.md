# Hoja de ruta

Estado del trabajo y siguientes pasos. El detalle de cada tarea (evidencia, archivos, pruebas, aceptación y vuelta atrás) está en [`SNIPER_V2_PLAN.md`](SNIPER_V2_PLAN.md), y los datos que lo justifican en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json). Actualiza este archivo al cerrar cada bloque. Las rutas `core_engine.py`, `sniper.py`… del plan están ahora en `app/`.

## Estado actual

- **Producción:** etiqueta `v2026.12.10-iteracion2` (`d9a93f7`, desplegada el 10/12/2026 a las 13:35), con cuatro servicios sanos (`wallapop-sniper`, `vinted-sniper`, `relister-bot`, `outcome-tracker`) y `multi-sniper` retirado. Incluye el saneamiento y la iteración 2.
- **Plataformas:** Wallapop y Vinted. eBay, Milanuncios, Cash Converters y TodoColección se retiraron del código (18 de 1.052 alertas, ninguna calificada).
- **Radares:** 26 en `config.json`, 11 activos (aplicado en producción el 10/12; el bloque `stores` y las plataformas retiradas ya no están en `data/config.json`). `pokemon_ds_gba` sigue solo en Wallapop. La PS5 está en pausa desde el 26/11 (53 % de las alertas, ninguna calificada como buena).

## Hecho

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
| 1–2 | ~~F0.1~~, ~~F0.2~~ y pausas de F1.2 hechos (sin desplegar). Desplegados el 10/12. Queda: confirmar alerta Discord, seguimiento y espejo CeX con el código nuevo; **F0.3** coste de IA atribuible y conciliable con la factura; **F0.4** feedback en dos ejes | Datos para evaluar |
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
