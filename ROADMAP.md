# Hoja de ruta

## 23/11/2026 · Seguimiento de Vinted y eBay en producción

La sesión pública de Vinted usa las valoraciones de la ficha. El seguimiento a 24 h registra el estado de la cuenta como desconocido. El lector de catálogo admite listas JSON y RSC, incluidas las que siguen a una lista vacía o contienen corchetes en el título. Un catálogo HTTP 200 sin anuncios reconocibles ni lista vacía explícita cuenta para el aviso de fallo de lectura. En eBay, un 401/403 registra el control como desconocido y activa la pausa del rastreador.

Desplegado como `v2026.11.23-vinted.2` tras 395 pruebas aisladas sobre la etiqueta. Los cinco servicios pasaron el control de salud. A las 09:50 (Madrid), tras la pausa compartida, Vinted leyó 96 anuncios para «hdd 4tb» (9 nuevos) y 96 para «wd red» (14 nuevos).

## 19/11/2026 · Compra personal

Los radares de HDD y gráficas tienen prioridad `hot`. Los topes de anuncio son 50 € para la GTX 1060 de 6 GB, 65 € para la GTX 1660, 75 € para la GTX 1660 Super y 95 € para la RTX 2060. El radar de gráficas exige 20 € de ahorro mínimo sobre el coste puesto en casa.

Wallapop y Vinted usan sesiones HTTP estables. Cuando reciben un 401, 403 o 429, el escáner y el seguimiento de la misma plataforma comparten la pausa y respetan `Retry-After`, incluso después de reiniciar.

eBay, Cash Converters, TodoColección, Milanuncios y las consultas de precios a CeX respetan también las pausas de la tienda. Milanuncios continúa desactivado en la configuración.

Desplegado como `v2026.11.19-gpu-personal.2`. Los cinco servicios pasaron el control de salud. La configuración en vivo coincide con la etiqueta y Wallapop ya ha procesado anuncios con el radar de gráficas.
