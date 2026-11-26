# Hoja de ruta

## 26/11/2026 · Fuera la PS5; radares de componentes de PC y HDD por tope de chollo

**Datos del 31/10 al 26/11** (944 alertas):
- La PS5 generaba el 58 % de las alertas y el 68 % de los bloqueos antifraude.
- En Wallapop, el 76 % de sus alertas desaparecía sin marcarse como vendido.
- Los 22 vendedores baneados o con la cuenta borrada eran de PS5.
- Se llevaba 79 de los 135 avisos sonoros, mientras que en la New 3DS se escapaban chollos por llegar tarde.
- Radar en pausa (`enabled:false`), sin borrarlo.

**Todos los radares de componentes son compra para uso propio** (`mode: "personal"`, decisión del usuario del 26/11): gráficas, procesadores, placas, RAM, cajas, disipador y HDD. Avisan con sonido al llegar al tope, sin margen mínimo (respetando el límite por hora y las reglas de seguridad), y nunca como «compra asistida».

**`alert_rule: "price_cap"`** (`_evaluate_price_cap_deal`):
- Cada submodelo tiene un `max_price` (tope de chollo) y un `ref_price` (precio habitual).
- Se aprueba si el precio no supera el tope del modelo que identifica la IA, sin margen mínimo ni regateo.
- `require_submodel_match` descarta los modelos que no están en la lista. `must_contain_in_title` exige el modelo en el título.
- La nota 10 (compra asistida) solo se da con el efectivo de CeX ≥ coste + 12 €.
- En modo personal (HDD), llegar al tope basta para el aviso sonoro. Las reglas de 0 valoraciones y alto riesgo se mantienen.

**`product_kind: "pc_component"`**: placa base, caja, disipador y fuente dejan de contarse como despiece en tres sitios: prefijos de título, `SPARE_PARTS_AND_COMPONENTS` y `DEFECT_TOKENS`. Las Puertas 1 y 2 tienen texto propio para estos radares. El resto de radares conserva su texto byte a byte, para no invalidar su caché de IA.

**Radares**:
- `rtx_gpus` reescrito con la 3060 12GB, la 4060 Ti 16GB, la 5060 Ti 16GB y la 3090. CeX paga hoy 207-268 € por una 3060 y 891-978 € por una 3090; los topes antiguos (3060 ≤115 €) estaban muertos.
- Nuevos: `pc_cpus`, `pc_motherboards`, `pc_ram`, `pc_cases` y `pc_coolers`.
- `hdd_server_storage`: solo Exos, Ultrastar y Toshiba MG de 3 a 16 TB, sin SAS. Los topes de 3 a 10 TB salen de la mediana de precios pedidos vista en `market_seen_items`.

**Pruebas**: 491/491 (`test_pc_components.py`, más una prueba de la alerta con tope). Búsqueda real de solo lectura: la oferta es muy escasa (en toda España, «seagate exos» devuelve 2 anuncios y «fractal define r5» 1). La simulación del planificador no ralentiza los radares `hot`.

**Desplegado como `v2026.11.26-componentes`** el 26/11 a las 13:00 (491/491 pruebas sobre la etiqueta). Incluye A-063 a A-070. La configuración se aplicó con `config_diff.py --apply` y la versión anterior quedó en `config_history`. Los cinco servicios pasaron el control de salud. En los 5 minutos siguientes no hubo errores, no se buscó ninguna PS5 y todas las consultas nuevas se sondearon. Vinted trajo 88 anuncios de «seagate exos» y 219 de «ultrastar»; ninguno entraba en los topes. Para volver atrás: `tools/deploy.sh v2026.11.24-vinted-sesion --skip-tests` y restaurar el `config_history/*pre-apply.json`.

**A-071 comprobado en producción** (`v2026.11.24-vinted-sesion`, desplegado el 24/11 a las 17:17): más de 40 h después, Vinted sigue leyendo (480 anuncios nuevos entre las 05:00 y las 11:00 del 26/11) y avisando (34 alertas el 25/11).

**Pendientes**:
- eBay no lee ningún anuncio desde el 19/11 (DataDome 403 y pausas de 12 h; 19 fallos seguidos).
- Milanuncios sigue pausado hasta el 02/12. Las cajas y los disipadores dependen hoy solo de Wallapop.
- `market_seen_items` es común a todos los radares: un anuncio que descarta un radar queda visto para los demás que lo reciban en la misma búsqueda.
- `ai_text` en `send_discord_alert` se construye y no se usa.

## 24/11/2026 · Vinted ciego a las 24 h de cada arranque (A-071)

Desde el 19/11, el catálogo de Vinted usaba una sesión `requests` permanente. El JWT de `access_token_web` caduca a las 24 h y Vinted redirige entonces a `/session-refresh` (HTTP 200, sin anuncios). Hubo dos cortes: del 20/11 19:49 al 23/11 y desde el 24/11 09:45. `VintedDocClient` renueva la sesión antes de que caduque el token y repite una vez la petición si llega la redirección. Tres lecturas fallidas de catálogo pausan y descartan la sesión. Cada consulta registra `catalog_outcome` y `http_status`. Incluye también las correcciones de pausas, fichas, radar vacío y restauración de copias (ver `AUDIT_CONCLUSION.md`). Las rachas de lecturas fallidas avisan en Discord una vez (pausa) y al recuperarse. 460/460 pruebas. **Pendiente de desplegar** y de comprobar la captura pasadas 24 h. El *healthcheck* de Docker sigue midiendo solo el latido.

## 23/11/2026 · Seguimiento de Vinted y eBay en producción

La sesión pública de Vinted usa las valoraciones de la ficha. El seguimiento a 24 h registra el estado de la cuenta como desconocido. El lector de catálogo admite listas JSON y RSC, incluidas las que siguen a una lista vacía o contienen corchetes en el título. Un catálogo HTTP 200 sin anuncios reconocibles ni lista vacía explícita cuenta para el aviso de fallo de lectura. En eBay, un 401/403 registra el control como desconocido y activa la pausa del rastreador.

Desplegado como `v2026.11.23-vinted.2` tras 395 pruebas aisladas sobre la etiqueta. Los cinco servicios pasaron el control de salud. A las 09:50 (Madrid), tras la pausa compartida, Vinted leyó 96 anuncios para «hdd 4tb» (9 nuevos) y 96 para «wd red» (14 nuevos).

## 19/11/2026 · Compra personal

Los radares de HDD y gráficas tienen prioridad `hot`. Los topes de anuncio son 50 € para la GTX 1060 de 6 GB, 65 € para la GTX 1660, 75 € para la GTX 1660 Super y 95 € para la RTX 2060. El radar de gráficas exige 20 € de ahorro mínimo sobre el coste puesto en casa.

Wallapop y Vinted usan sesiones HTTP estables. Cuando reciben un 401, 403 o 429, el escáner y el seguimiento de la misma plataforma comparten la pausa y respetan `Retry-After`, incluso después de reiniciar.

eBay, Cash Converters, TodoColección, Milanuncios y las consultas de precios a CeX respetan también las pausas de la tienda. Milanuncios continúa desactivado en la configuración.

Desplegado como `v2026.11.19-gpu-personal.2`. Los cinco servicios pasaron el control de salud. La configuración en vivo coincide con la etiqueta y Wallapop ya ha procesado anuncios con el radar de gráficas.
