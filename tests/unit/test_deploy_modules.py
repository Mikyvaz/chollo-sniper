"""Cada módulo local importado por el código de producción debe llegar a los contenedores.

El código vive en app/ y en el contenedor queda plano en /app. Los servicios montan los .py como
volúmenes (docker-compose.yml) y el Dockerfile copia app/*.py. Un módulo nuevo (p. ej. text_rules.py)
que se importe pero no esté montado hace caer el servicio con ModuleNotFoundError al reiniciar, y un
volumen cuyo origen no existe hace que Docker monte un directorio vacío en lugar del módulo.
"""
import ast
import os
import re
import unittest

import _harness  # noqa: F401  (debe ir primero)

ROOT = _harness._ROOT
APP = _harness._APP


def _root_modules():
    return {f[:-3] for f in os.listdir(APP) if f.endswith(".py")}


def _read(name):
    base = APP if name.endswith(".py") and "/" not in name else ROOT
    with open(os.path.join(base, name), encoding="utf-8") as fh:
        return fh.read()


def _closure(entry, local):
    seen, todo = set(), [entry]
    while todo:
        m = todo.pop()
        if m not in seen:
            seen.add(m)
            todo.extend(_local_imports(m, local))
    return seen


def _local_imports(mod, local):
    tree = ast.parse(_read(mod + ".py"))
    found = set()
    for node in ast.walk(tree):  # incluye imports dentro de funciones
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & local - {mod}


def _compose_services():
    services, cur, in_services = {}, None, False
    for line in _read("docker-compose.yml").splitlines():
        if re.match(r"^services:", line):
            in_services = True
        elif in_services and re.match(r"^\S", line):
            in_services = False
        m = re.match(r"^  ([\w-]+):\s*$", line)
        if in_services and m:
            cur = services.setdefault(m.group(1), set())
        c = re.match(r"^\s+command:.*?([\w]+)\.py", line)
        if cur is not None and c:
            cur.add("@" + c.group(1))
        v = re.match(r"^\s+-\s+\./app/([\w]+)\.py:/app/\1\.py(?::ro)?\s*$", line)
        if cur is not None and v:
            cur.add(v.group(1))
    return services


def _dockerfile_copied():
    copied = set()
    for line in _read("Dockerfile").splitlines():
        if line.startswith("COPY "):
            for t in line.split()[1:-1]:
                if t == "app/*.py":
                    copied |= _root_modules()
                elif t.endswith(".py"):
                    copied.add(os.path.basename(t)[:-3])
    return copied


def _compose_bind_sources():
    return re.findall(r"^\s+-\s+(\./[^:\s]+):", _read("docker-compose.yml"), re.MULTILINE)


EXPECTED_SERVICES = {"wallapop-sniper", "vinted-sniper", "relister-bot", "outcome-tracker"}


def _deploy_services():
    m = re.search(r"^SERVICES=\(([^)]*)\)", _read("tools/deploy.sh"), re.MULTILINE)
    return set(m.group(1).split()) if m else set()


class TestModulosDesplegados(unittest.TestCase):
    def test_deploy_espera_a_los_servicios_de_compose(self):
        """deploy.sh espera a 'healthy' exactamente los servicios que define docker-compose.yml."""
        self.assertEqual(_deploy_services(), set(_compose_services()))
        self.assertIn("--remove-orphans", _read("tools/deploy.sh"))

    def test_compose_monta_dependencias_locales(self):
        local = _root_modules()
        services = _compose_services()
        self.assertEqual(set(services), EXPECTED_SERVICES)
        for name, items in services.items():
            mounted = {i for i in items if not i.startswith("@")}
            entries = [i[1:] for i in items if i.startswith("@")]
            self.assertTrue(entries, f"{name}: sin command con .py")
            for entry in entries:
                missing = _closure(entry, local) - mounted
                with self.subTest(servicio=name, entrada=entry):
                    self.assertFalse(missing, f"{name}: {entry}.py necesita {sorted(missing)} sin montarlo en docker-compose.yml")

    def test_dockerfile_copia_dependencias_locales(self):
        local = _root_modules()
        copied = _dockerfile_copied()
        for mod in copied:
            missing = _local_imports(mod, local) - copied
            with self.subTest(modulo=mod):
                self.assertFalse(missing, f"{mod}.py importa {sorted(missing)} que el Dockerfile no copia")

    def test_volumenes_de_compose_existen(self):
        sources = _compose_bind_sources()
        self.assertTrue(sources)
        for src in sources:
            if src in ("./data", "./kits"):
                continue  # estado de producción, no está en el repositorio
            with self.subTest(origen=src):
                self.assertTrue(os.path.exists(os.path.join(ROOT, src)), f"{src} no existe: Docker montaría un directorio vacío")

    def test_text_rules_desplegado(self):
        self.assertIn("text_rules", _dockerfile_copied())
        for name, items in _compose_services().items():
            self.assertIn("text_rules", items, name)


if __name__ == "__main__":
    unittest.main()


class BudgetEnvCoherenceTest(unittest.TestCase):
    """4A.1: la reserva del presupuesto es común a todos los procesos; si un servicio tuviera otro tope, podría gastar
    lo que otro ya no puede. Todos leen el mismo .env (tope diario) y el mismo tope mensual en docker-compose.yml."""

    def test_all_services_share_budget_settings(self):
        text = _read("docker-compose.yml")
        blocks = re.split(r"\n  (?=[\w-]+:\s*\n)", text.split("\nservices:", 1)[1])
        monthly, env_files = set(), set()
        for block in blocks:
            if "command:" not in block:
                continue
            m = re.findall(r"AI_MONTHLY_BUDGET_USD=([\d.]+)", block)
            monthly.add(tuple(m))
            env_files.add(".env" in block)
            self.assertNotIn("AI_DAILY_BUDGET_USD=", block, "el tope diario va solo en .env, común a todos")
        self.assertEqual(len(monthly), 1, monthly)
        self.assertEqual(env_files, {True})
