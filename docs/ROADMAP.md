# Hoja de ruta

Estado del trabajo y siguientes pasos. El detalle de cada tarea (evidencia, archivos, pruebas, aceptación y vuelta atrás) está en [`SNIPER_V2_PLAN.md`](SNIPER_V2_PLAN.md), y los datos que lo justifican en [`SNIPER_V2_BASELINE.md`](SNIPER_V2_BASELINE.md) y [`SNIPER_V2_METRICS.json`](SNIPER_V2_METRICS.json). Actualiza este archivo al cerrar cada bloque. Las rutas `core_engine.py`, `sniper.py`… del plan están ahora en `app/`.

## Estado actual

- **Producción:** etiqueta `v2026.11.26-componentes` (26/11/2026), todavía con cinco servicios (incluido `multi-sniper`) y el código en la raíz. Lo de abajo («Saneamiento») **no está desplegado**.
- **Plataformas:** Wallapop y Vinted. eBay, Milanuncios, Cash Converters y TodoColección se retiraron del código (18 de 1.052 alertas, ninguna calificada).
- **Radares:** 26 en `config.json`; la PS5 está en pausa desde el 26/11 (53 % de las alertas, ninguna calificada como buena).

## Hecho

### 10/12/2026 · Saneamiento del repositorio (sin desplegar)

- Tiendas secundarias fuera: `multi_sniper.py`, `store_breaker.py`, sus scrapers de `core_engine.py`, el seguimiento de eBay y el servicio `multi-sniper`. Se conservan los colores, emojis y URLs de esas plataformas para las alertas antiguas de la BD (cubre F1.3 del plan).
- `deploy.sh` espera solo a los cuatro servicios restantes y recrea con `--remove-orphans`, que retira el contenedor `multi-sniper`.
- Código en `app/` (en el contenedor sigue plano en `/app`). Documentación reducida a `README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md`, esta hoja de ruta y el diagnóstico V2 (cubre la parte de documentos de F5).
- Eliminados: `AUDIT_CONCLUSION.md`, `docs/audits/`, `docs/reports/`, los 40 tests heredados de `tests/` (sin arnés; algunos escribían la BD o el `config.json` reales), siete herramientas de un solo uso y los agentes y skills ligados al plan del 11/11 con modelos inexistentes (cubre F0.5). Todo sigue en el historial de git.
- Suite: 491 → 467 pruebas, todas OK. Las que faltan probaban módulos eliminados.

**Para desplegarlo** (decisión del propietario):
1. Poner el checkout de desarrollo (`/home/miky/wallapop-sniper-dev`, hoy en `plan-fase-3`) en `main` (`git switch main`), etiquetar y lanzar desde ahí `tools/deploy.sh <etiqueta> --dry-run` y después el despliegue. El `deploy.sh` debe ser el de este saneamiento (commit 962426d o posterior): el de producción y el de `plan-fase-3` todavía esperan a `multi-sniper` y no retiran el contenedor.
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
| 1 | **F0.1** extras de lote con su propio contexto de búsqueda (hoy el 14 % de los extras valorados son consolas mal asignadas); **F1.2** cambios de radares propuestos | Alertas de lote sin consolas fantasma; menos ruido |
| 2 | **F0.2** conservar veredictos y costes antes de las purgas (`vision_verdicts`, `ai_cost_daily`; la primera pérdida es el 02/01/2027); **F0.3** coste de IA atribuible y conciliable con la factura; **F0.4** feedback en dos ejes | Datos para evaluar |
| 3 | **F1.1** clasificador determinista en sombra y después aplicado; **F1.4** modo `ai_mode: "off"` | Menos llamadas a la Puerta 1 |
| 4–6 | **F2** motor de lotes (en sombra, luego alertas); **F3** tablas de liquidez; **F4** dashboard privado de solo lectura | Lotes rentables medidos |
| 7+ | **F5** partir `core_engine.py` (7.000 líneas) en módulos; **F6** radares nuevos | Según las métricas |

## Pendientes y limitaciones conocidas

- Coste real de IA sin conciliar: se registran unos 1,2 USD/30 días frente a los 7-8 €/mes declarados (falta la factura).
- `market_seen_items` es común a todos los radares: un anuncio descartado por un radar queda visto para los demás de la misma búsqueda.
- Tablas heredadas `seen_items` y `vinted_seen_items` (duplicadas en `market_seen_items`) y `cex_cache` vacía: candidatas a borrarse en una migración posterior, con copia previa.
- En producción, `data/` tiene unos 100 MB de copias sueltas sin comprimir y una exportación CSV de 100 MB con datos sensibles, fuera de la rotación de copias.
- El *healthcheck* de Docker solo mide el latido, no si el escáner lee anuncios.
- `ai_text` en `send_discord_alert` se construye y no se usa.
