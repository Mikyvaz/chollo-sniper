# -*- coding: utf-8 -*-
"""
Capa HTTP coherente con sesiones persistentes por hilo y huella TLS/JA3 actual (T2.2).
- Perfiles soportados por curl_cffi 0.17.0: chrome152, chrome152_macos, safari260.
- Cabeceras XHR coherentes (Sec-Fetch-Mode: cors, Sec-Fetch-Dest: empty, Sec-Fetch-Site: same-site,
  sin Sec-Fetch-User ni Upgrade-Insecure-Requests) y cabeceras Document para navegación HTML.
- Una sesión curl_cffi.requests.Session por plataforma e hilo (threading.local).
"""

import base64
import json
import os
import time
import random
import threading
import fcntl
import math
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
import requests as standard_http
from curl_cffi import requests

PROFILE_ORDER = ("chrome152", "chrome152_macos", "safari260")
CHROME_PROFILES = ("chrome152", "chrome152_macos")

# Cabeceras nativas exactas de curl_cffi 0.17.0 por perfil (evita desalinear UA / sec-ch-ua con TLS)
NATIVE_PROFILE_HEADERS = {
    "chrome152": {
        "sec-ch-ua": '"Not A(Brand";v="8", "Chromium";v="152", "Google Chrome";v="152"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
        ),
        "Accept-Encoding": "gzip, deflate, br, zstd",
    },
    "chrome152_macos": {
        "sec-ch-ua": '"Not A(Brand";v="8", "Chromium";v="152", "Google Chrome";v="152"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
        ),
        "Accept-Encoding": "gzip, deflate, br, zstd",
    },
    "safari260": {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/26.0 Safari/605.1.15"
        ),
        "Accept-Encoding": "gzip, deflate, br",
    },
}

XHR_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-ES,es;q=0.9",
    "Sec-Fetch-Site": "same-site",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
}

DOC_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-User": "?1",
    "Sec-Fetch-Dest": "document",
}


def build_headers(impersonate, kind="xhr", origin=None, referer=None, extra_headers=None, call_headers=None):
    base_prof = NATIVE_PROFILE_HEADERS.get(impersonate, NATIVE_PROFILE_HEADERS["chrome152"])
    out = dict(base_prof)
    if kind == "document":
        out.update(DOC_HEADERS)
        if referer:
            out["Referer"] = referer
            out["Sec-Fetch-Site"] = "same-origin"
    else:
        out.update(XHR_HEADERS)
        if origin:
            out["Origin"] = origin
        if referer:
            out["Referer"] = referer
    if extra_headers:
        out.update(extra_headers)
    if call_headers:
        for k, v in call_headers.items():
            if v is None:
                out.pop(k, None)
            else:
                out[k] = v
    if kind != "document":
        for forbidden in ("Sec-Fetch-User", "sec-fetch-user", "Upgrade-Insecure-Requests", "upgrade-insecure-requests"):
            out.pop(forbidden, None)
    return out


class PlatformClient:
    """Una sesión curl_cffi por plataforma y por hilo (threading.local: Session no es thread-safe)."""

    def __init__(
        self,
        platform,
        *,
        impersonate="chrome152",
        origin=None,
        referer=None,
        extra_headers=None,
        bucket=None,
        health_monitor=None,
        proxies=None,
        rotator=None,
        chrome_only=False,
    ):
        self.platform = str(platform or "GLOBAL").upper()
        self.impersonate = impersonate or "chrome152"
        self.origin = origin
        self.referer = referer
        self.extra_headers = dict(extra_headers or {})
        self.bucket = bucket
        self.health_monitor = health_monitor
        self.proxies = proxies
        self.rotator = rotator
        self.chrome_only = chrome_only
        self._local = threading.local()
        self._lock = threading.Lock()
        self._epoch = 0

    def _current_impersonate(self):
        if self.rotator is not None:
            try:
                prof = self.rotator.get_chrome_profile() if self.chrome_only else self.rotator.get_profile()
                if isinstance(prof, dict) and prof.get("impersonate"):
                    return prof["impersonate"]
            except Exception:
                pass
        return self.impersonate

    def _get_session(self):
        sess = getattr(self._local, "session", None)
        sess_epoch = getattr(self._local, "epoch", -1)
        imp = self._current_impersonate()
        sess_imp = getattr(self._local, "impersonate", None)
        if sess is None or sess_epoch != self._epoch or sess_imp != imp:
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass
            proxies = self.proxies
            if proxies is None:
                proxy_env = os.environ.get("PROXY_URL", "").strip()
                if proxy_env:
                    proxies = {"http": proxy_env, "https": proxy_env}
            sess = requests.Session(impersonate=imp, proxies=proxies, default_headers=False)
            self._local.session = sess
            self._local.epoch = self._epoch
            self._local.impersonate = imp
        return sess, imp

    def rotate(self):
        """Fuerza sesión nueva con otro perfil (tras un cooldown o rotación periódica)."""
        with self._lock:
            if self.rotator is not None:
                try:
                    prof = self.rotator.rotate()
                    if isinstance(prof, dict) and prof.get("impersonate"):
                        self.impersonate = prof["impersonate"]
                except Exception:
                    pass
            else:
                pool = CHROME_PROFILES if self.chrome_only else PROFILE_ORDER
                others = [p for p in pool if p != self.impersonate] or list(pool)
                self.impersonate = random.choice(others)
            self._epoch += 1
        sess = getattr(self._local, "session", None)
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
            self._local.session = None
        return self.impersonate

    def request(self, method, url, *, kind="xhr", query="", record_metrics=True, notify_health=False, **kw):
        if self.bucket is not None:
            self.bucket.acquire()
        call_headers = kw.pop("headers", None)
        sess, imp = self._get_session()
        hdrs = build_headers(
            imp,
            kind=kind,
            origin=self.origin,
            referer=self.referer,
            extra_headers=self.extra_headers,
            call_headers=call_headers,
        )
        kw.setdefault("timeout", 15)
        t0 = time.time()
        resp = getattr(sess, method.lower())(url, headers=hdrs, **kw)
        elapsed = time.time() - t0
        if record_metrics:
            try:
                from antiban import default_rate_limiter
                default_rate_limiter.record_request(self.platform, elapsed, resp.status_code)
            except Exception:
                pass
        if notify_health and self.health_monitor is not None:
            if resp.status_code in (401, 403, 429):
                retry_after = (getattr(resp, "headers", None) or {}).get("Retry-After")
                self.health_monitor.handle_http_response(
                    resp.status_code, url=url, query=query, retry_after=retry_after
                )
            elif resp.status_code == 200:
                self.health_monitor.handle_http_response(200, query=query)
        return resp

    def get(self, url, *, kind="xhr", **kw):
        return self.request("GET", url, kind=kind, **kw)

    def post(self, url, *, kind="xhr", **kw):
        return self.request("POST", url, kind=kind, **kw)


def retry_after_seconds(value):
    """Acepta tanto segundos como la fecha HTTP de Retry-After."""
    try:
        return max(0, int(value))
    except (ValueError, TypeError):
        try:
            return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError, OSError):
            return 0


class SharedPauseResponse(standard_http.Response):
    """Respuesta local: el plazo compartido impidió hacer la petición."""


def marketplace_requires_pause(response):
    return response.status_code in (401, 403, 405, 429) or (
        response.status_code == 503 and bool(response.headers.get("Retry-After"))
    )


class MarketplaceClient:
    """Cliente HTTP ordinario. La pausa por plataforma es común a los contenedores y sobrevive al reinicio."""

    def __init__(self, platform, state_dir=None):
        db = Path(os.environ.get("DB_PATH", "/app/data/sniper.db"))
        self.pause_file = Path(state_dir or db.parent) / f"http-pause-{platform.lower()}"
        self._local = threading.local()

    def get(self, url, **kwargs):
        return self._request("get", url, kwargs)

    def post(self, url, **kwargs):
        return self._request("post", url, kwargs)

    def pause(self, retry_after=None):
        until = time.time() + max(420, retry_after_seconds(retry_after))
        with self.pause_file.open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            until = max(until, os.fstat(f.fileno()).st_mtime)
            os.utime(f.fileno(), (until, until))

    def remaining_pause(self):
        try:
            until = self.pause_file.stat().st_mtime
        except FileNotFoundError:
            return 0
        return max(0, math.ceil(until - time.time()))

    def reset_session(self):
        """Descarta la sesión (y sus cookies) de este hilo; la siguiente petición abre otra."""
        session = getattr(self._local, "session", None)
        if session is None:
            return
        try:
            session.close()
        except Exception:
            pass
        del self._local.session

    def _session(self):
        if not hasattr(self._local, "session"):
            self._local.session = standard_http.Session()
            proxy = os.environ.get("PROXY_URL", "").strip()
            if proxy:
                self._local.session.proxies.update({"http": proxy, "https": proxy})
            self._local.session.headers.update({"User-Agent": "wallapop-sniper/1.0", "Accept-Language": "es-ES"})
        return self._local.session

    def _request(self, method, url, kwargs):
        remaining = self.remaining_pause()
        if remaining > 0:
            response = SharedPauseResponse()
            response.status_code = 429
            response.headers["Retry-After"] = str(remaining)
            response.url = url
            return response

        response = getattr(self._session(), method)(url, **kwargs)
        if marketplace_requires_pause(response):
            self.pause(response.headers.get("Retry-After"))
        return response


VINTED_TOKEN_COOKIE = "access_token_web"
VINTED_TOKEN_MARGIN_S = 600


def jwt_expiry(token):
    """Campo `exp` de un JWT sin verificar la firma; None si no se puede leer."""
    try:
        payload = str(token).split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return float(exp) if exp is not None else None
    except (IndexError, ValueError, TypeError, AttributeError):
        return None


def is_session_refresh(response):
    """Vinted redirige a /session-refresh cuando el token de acceso de la sesión ha caducado."""
    return urlsplit(str(getattr(response, "url", "") or "")).path.startswith("/session-refresh")


class VintedDocClient(MarketplaceClient):
    """La cookie access_token_web dura 7 días, pero el JWT que contiene caduca a las 24 h.

    Un navegador lo renueva con JavaScript; esta sesión no. Con el token caducado, Vinted responde
    307 → /session-refresh con HTTP 200 y sin anuncios. La sesión se renueva antes de que caduque
    y, si aun así llega la redirección, se repite la petición una vez con una sesión nueva.
    """

    def _token_expiring(self):
        session = getattr(self._local, "session", None)
        if session is None:
            return False
        limit = time.time() + VINTED_TOKEN_MARGIN_S
        for cookie in session.cookies:
            if cookie.name == VINTED_TOKEN_COOKIE:
                exp = jwt_expiry(cookie.value)
                if exp is not None and exp <= limit:
                    return True
        return False

    def _request(self, method, url, kwargs):
        if self._token_expiring():
            print("[VINTED] El token de sesión caduca en breve: se abre una sesión nueva.")
            self.reset_session()
        response = super()._request(method, url, kwargs)
        if not isinstance(response, SharedPauseResponse) and is_session_refresh(response):
            print("[VINTED] Sesión caducada (/session-refresh): se repite la petición con una sesión nueva.")
            self.reset_session()
            response = super()._request(method, url, kwargs)
        return response


wallapop_client = MarketplaceClient("wallapop")
vinted_doc_client = VintedDocClient("vinted")
secondary_clients = {name: MarketplaceClient(name) for name in ("MILANUNCIOS", "EBAY", "CASHCONVERTERS", "TODOCOLECCION")}
cex_client = MarketplaceClient("cex")

image_client = PlatformClient(
    "IMAGES",
    impersonate="safari260",
)
