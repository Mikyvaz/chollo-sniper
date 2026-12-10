"""F0.3: ninguna llamada de pago a un proveedor de IA fuera de ai_gateway_call (recorre el AST de app/ y tools/).
La única excepción explícita es tools/ab_image_resolution.py (A/B de resolución: presupuesto y log_ai_cost propios,
solo con --live y aprobación) y las URL de documentación de precios de ai_accounting.py."""
import ast
import os
import unittest

import _harness  # noqa: F401  (debe ir primero)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROVIDER_MARKERS = ("generativelanguage.googleapis.com", "openrouter.ai/api", "api.openai.com", "aiplatform.googleapis",
                    ":generateContent", ":embedContent", ":batchEmbedContents", "chat/completions")
# ai_accounting.py solo contiene las URL de las páginas de precios (fuente de cada tarifa), no hace llamadas.
ALLOWED = {("app/core_engine.py", "ai_gateway_call"), ("tools/ab_image_resolution.py", "*"),
           ("app/ai_accounting.py", "<módulo>")}


def _enclosing_functions(tree):
    owners = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                owners.setdefault(id(node), fn.name)  # ast.walk recorre de fuera adentro: el más externo
    return owners


class GatewayOnlyTest(unittest.TestCase):
    def test_no_provider_endpoint_outside_gateway(self):
        offenders = []
        for folder in ("app", "tools"):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if not name.endswith(".py"):
                    continue
                rel = f"{folder}/{name}"
                with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                owners = _enclosing_functions(tree)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if any(m in node.value for m in PROVIDER_MARKERS):
                            owner = owners.get(id(node), "<módulo>")
                            if (rel, owner) not in ALLOWED and (rel, "*") not in ALLOWED:
                                offenders.append(f"{rel}:{node.lineno} en {owner}")
        self.assertEqual(offenders, [], "Llamadas a proveedores de IA fuera de ai_gateway_call")


if __name__ == "__main__":
    unittest.main()
