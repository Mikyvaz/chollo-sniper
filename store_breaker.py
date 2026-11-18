"""T1.10: circuit breaker exponencial por tienda.

Un bloqueo de WAF (DataDome, PerimeterX...) abre el breaker de la tienda con un cooldown que se
duplica en cada bloqueo consecutivo (BASE, 2*BASE, 4*BASE... hasta CAP). Un exito lo cierra.
El estado se persiste en JSON (escritura tmp + os.replace) para sobrevivir a reinicios.
Solo stdlib: no importa core_engine.
"""
import json
import os
import threading
import time


def store_enabled(config, key):
    """config.json -> "stores": {"milanuncios": {"enabled": false}} desactiva una tienda."""
    try:
        return bool(((config or {}).get("stores") or {}).get(key, {}).get("enabled", True))
    except AttributeError:
        return True


class StoreBreaker:
    BASE, CAP = 900, 12 * 3600
    MEMORY_S = 6 * 3600  # horas sin bloqueos para dar la racha por cerrada (S1.2)

    def __init__(self, path, clock=time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass
        return {}

    def _save(self):
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._state, f)
            os.replace(tmp, self.path)
        except OSError as e:
            print(f"[STORE BREAKER WARN] No se pudo persistir el estado: {e}")
            try:
                os.remove(tmp)
            except OSError:
                pass

    def open_until(self, store):
        with self._lock:
            return float(self._state.get(store, {}).get("open_until", 0) or 0)

    def allow(self, store):
        return self._clock() >= self.open_until(store)

    def record_block(self, store):
        """Devuelve (cooldown_s, notify). notify: primer bloqueo de la racha o primera vez que se alcanza CAP."""
        with self._lock:
            st = self._state.setdefault(store, {"failures": 0, "open_until": 0})
            st["failures"] = int(st.get("failures", 0)) + 1
            n = st["failures"]
            cd = min(self.BASE * 2 ** (n - 1), self.CAP)
            prev = min(self.BASE * 2 ** (n - 2), self.CAP) if n > 1 else 0
            now = self._clock()
            st["open_until"] = now + cd
            st["last_block_at"] = now
            self._save()
            return cd, (n == 1 or (cd == self.CAP and prev < self.CAP))

    def record_success(self, store):
        """True si la tienda se da por recuperada (hay que notificar).

        S1.2 (N-03): un éxito entre bloqueos no borra la racha; solo se cierra tras MEMORY_S sin bloqueos. Antes, un
        WAF intermitente devolvía la pausa a 15 min y repetía el aviso de bloqueo y el de «recuperada»."""
        with self._lock:
            st = self._state.get(store)
            if not st or not (st.get("failures") or st.get("open_until")):
                return False
            # Las MEMORY_S cuentan desde que se volvió a consultar (fin de la pausa), no desde el bloqueo: estar en
            # pausa no demuestra que la tienda se haya recuperado. Sirve también para el estado anterior a S1.2.
            quiet_since = max(float(st.get("last_block_at") or 0), float(st.get("open_until") or 0))
            if self._clock() - quiet_since < self.MEMORY_S:
                return False
            del self._state[store]
            self._save()
            return True
