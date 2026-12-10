# Chollo Sniper

Detector de chollos 24/7 en Wallapop y Vinted para consolas, videojuegos y tecnología de reventa. Compara cada anuncio con los precios de compra de CeX y con el valor de reventa entre particulares, descarta fraudes con reglas deterministas, revisa texto y fotos con IA y avisa por Discord y ntfy.

## Documentación

- [`AGENTS.md`](AGENTS.md): reglas de operación (desarrollo y producción, despliegue, invariantes). Léelo antes de tocar nada.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): servicios, módulos, embudo de un anuncio, base de datos y herramientas.
- [`docs/ROADMAP.md`](docs/ROADMAP.md): estado y siguientes pasos.
- [`docs/SNIPER_V2_BASELINE.md`](docs/SNIPER_V2_BASELINE.md), [`docs/SNIPER_V2_PLAN.md`](docs/SNIPER_V2_PLAN.md) y [`docs/SNIPER_V2_METRICS.json`](docs/SNIPER_V2_METRICS.json): diagnóstico con datos de producción y plan detallado.

## Estructura

```
app/          Servicios: sniper.py (Wallapop), vinted_sniper.py, bot.py (Discord),
              outcome_tracker.py y los módulos comunes (core_engine.py, fraud_signals.py...)
tools/        deploy.sh, run_isolated.sh, copias de la BD e informes de solo lectura
tests/unit/   Suite unitaria
docs/         Arquitectura, hoja de ruta y diagnóstico V2
config.json   Configuración revisada de radares (la de producción vive en data/config.json)
```

## Uso habitual (en el servidor, desde el checkout de desarrollo)

Ejecutar la suite en un contenedor sin red, con una copia de la BD y sin secretos:

```bash
tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py'
```

Ver las diferencias entre la configuración del repositorio y la de producción:

```bash
python3 -I tools/config_diff.py
```

Desplegar una etiqueta (solo con el visto bueno del propietario; primero `--dry-run`):

```bash
tools/deploy.sh <etiqueta> --dry-run
```

Los secretos van en `.env` en producción (plantilla en [`.env.example`](.env.example)) y nunca se versionan.
