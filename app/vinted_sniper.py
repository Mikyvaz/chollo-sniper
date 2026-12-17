# -*- coding: utf-8 -*-
"""
Vinted Sniper Engine v4.2 (Boti Arbitrage & Homelab Suite).
- Embudo en 3 fases: Pre-Filtro Determinista -> Visión Multimodal Gemini 2.5 Flash (3 fotos) -> Suelo de Amortización CeX España.
- Sesión HTTP estable y pausa compartida ante denegaciones de acceso.
- Pausa orgánica previa a descarga de ficha individual + desescapado HTML/RSC completo de descripciones.
- Detector de Rebajas de Precio (>=15% y >=10€) + Bloqueo Anti-Repost.
"""

import os
import socket
import copy
import json
import re
import html
import time
import random
import urllib.parse
from curl_cffi import requests
from http_client import MarketplaceClient, SharedPauseResponse, marketplace_requires_pause, vinted_doc_client

from antiban import (
    AntiBanTiming, AntiBanHealthMonitor, ParserHealthTracker,
    default_rate_limiter, TokenBucket, QueryScheduler, set_platform_bucket, get_platform_bucket,
    acquire_item_token
)
from logger import setup_logger, log_metric, compute_pipeline_ms
import evaluation_state as evs
import listing_classifier as _clf
import bundle_engine as _bundles
import bundle_shadow as _lots
from text_rules import ai_mode_off
import service_health as _svc
from core_engine import (
    WEBHOOK_URL, GEMINI_API_KEY, AI_MODEL, AI_ANALYST_MODEL, PROXY_URL, CONFIG_PATH,
    init_db, load_config, run_db_maintenance,
    check_item_seen_or_dropped, is_duplicate_recent_deal, listing_seller_id, mark_item_seen, count_platform_seen,
    passes_filters, fetch_cex_live, download_item_images,
    analyze_and_generate_kit, evaluate_deal_math_and_score,
    build_kit_folder_name, send_discord_alert,
    send_flash_discord_alert, resolve_flash_discord_alert, send_one_tap_ntfy_alert, drain_notification_outbox,
    touch_heartbeat, sleep_with_heartbeat,
    prescreen_item_text, AI_PRESCREEN_SHADOW_MODE,
    evaluate_fraud_risk, log_fraud_event, calculate_dhash, check_and_record_image_hash,
    record_fraud_sample,
    enrich_seller_profile, evaluate_seller_risk,
    find_semantic_duplicate, save_item_embedding, evaluate_semantic_duplicate, make_image_hash_prefetcher, is_ai_budget_paused,
    CONSOLE_RADAR_IDS, evaluate_bundle_cex_bonus, pre_gate_cex_offer_margin, estimate_cex_from_title,
    parse_relative_age_minutes, DB_PATH, PIPELINE_VERSION
)

SCAN_INTERVAL = int(os.getenv("VINTED_SCAN_INTERVAL_SECONDS", os.getenv("SCAN_INTERVAL_SECONDS", "45")))
SCHEDULER_STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "scheduler_state.vinted.json")

timing = AntiBanTiming(night_start_hour=2, night_end_hour=7)
health_monitor = AntiBanHealthMonitor("VINTED SNIPER")
parser_tracker = ParserHealthTracker("VINTED SNIPER", default_threshold=3)
logger = setup_logger("VINTED-SNIPER")
default_rate_limiter.register_platform("VINTED", SCAN_INTERVAL)


_ITEM_PHOTO_RE = re.compile(r"https://images\d*\.vinted\.net/t/[^\"\s\\]+/f800/[^\"\s\\]+")


def _rsc_text(page):
    """Texto de los datos embebidos en la ficha (trozos `self.__next_f.push([1,"…"])` unidos)."""
    parts = []
    for match in re.finditer(r'self\.__next_f\.push\(\[1,(?=")', page):
        try:
            parts.append(json.decoder.scanstring(page, match.end() + 1)[0])
        except ValueError:
            continue
    return "".join(parts)


def parse_vinted_item_description(page, item_url=""):
    """Descripción del anuncio en los datos embebidos de la ficha; "" si no está.

    Se decodifica como cadena JSON: el paso anterior por `unicode_escape` leía el UTF-8 como latin-1
    («Ã©» en lugar de «é»). Entre varias descripciones gana la del bloque con el id del anuncio.
    """
    data = _rsc_text(page or "")
    m_id = re.search(r"/items/(\d+)", item_url or "")
    own = re.compile(r'[^{}]*?"item_id":\s*"?%s"?\s*[,}]' % m_id.group(1)) if m_id else None
    found = ""
    for match in re.finditer(r'"description":\s*(?=")', data):
        try:
            value, end = json.decoder.scanstring(data, match.end() + 1)
        except ValueError:
            continue
        if len(value) < 10:  # incluye las referencias «$2b» a trozos aparte
            continue
        if own and own.match(data, end, end + 300):
            found = value
            break
        found = found or value
    # Un medio par sustituto suelto (emoji cortado) no se puede guardar en la BD
    return html.unescape(found.encode("utf-8", "ignore").decode("utf-8")).strip()


def parse_vinted_item_photos(page, item_url="", limit=4):
    """Fotos de ESTE anuncio, en el orden de la galería.

    La ficha lleva además otras imágenes a 800 px (la foto de perfil del vendedor), así que no vale recoger
    todas las de la página. Se lee la lista `photos` del anuncio en los datos embebidos y, si no está, las
    imágenes de la galería (`item-photo-N`). Lista vacía si no se reconoce ninguna: quien llama se queda
    con las fotos del catálogo.
    """
    text = page or ""
    urls = []
    m_id = re.search(r"/items/(\d+)", item_url or "")
    if m_id:
        data = _rsc_text(text)
        start = re.search(r'"item_id":\s*"?%s"?\s*,\s*"photos":\s*(?=\[)' % m_id.group(1), data)
        if start:
            try:
                photos, _ = json.JSONDecoder().raw_decode(data, start.end())
                photos = sorted((p for p in photos if isinstance(p, dict)), key=lambda p: not p.get("is_main"))
                urls = [p["url"] for p in photos if _ITEM_PHOTO_RE.fullmatch(str(p.get("url") or ""))]
            except ValueError:
                urls = []
    if not urls:
        for tag in re.findall(r"<img\b[^>]*>", text):
            if re.search(r'data-testid="item-photo-\d+--img"', tag):
                m_src = re.search(r'\ssrc="([^"]+)"', tag)
                src = html.unescape(m_src.group(1)) if m_src else ""
                if _ITEM_PHOTO_RE.fullmatch(src):
                    urls.append(src)
    return list(dict.fromkeys(urls))[:limit]


def _empty_catalog_outcome(page):
    """Clasifica una página sin anuncios extraídos según el estado del catálogo de Vinted."""
    decoder = json.JSONDecoder()
    candidates = []
    if page.lstrip().startswith("{"):
        try:
            candidates.append(json.loads(page))
        except ValueError:
            pass
    for match in re.finditer(r'(\\?"(?:catalog|items)\\?")\s*:\s*(?=\{)', page):
        try:
            if match.group(1).startswith("\\"):
                payload, _ = json.decoder.scanstring(page, match.end())
                state, _ = decoder.raw_decode(payload)
            else:
                state, _ = decoder.raw_decode(page, match.end())
            candidates.append(state)
        except ValueError:
            continue

    empty = False
    for state in candidates:
        if not isinstance(state, dict) or state.get("items") != []:
            continue
        if state.get("uiState") not in (None, "SUCCESS") or state.get("error") not in (None, "", False, "$undefined"):
            return "catalog_error"
        pagination = state.get("pagination")
        if isinstance(pagination, dict) and pagination.get("total_entries") not in (None, 0, "0", "$undefined"):
            return "unreadable_items"
        empty = True
    if 'data-testid="product-item-id-' in page or re.search(r'\\?"productItem\\?"\s*:\s*\{', page):
        return "unreadable_items"
    return "empty" if empty else "unrecognized"


class VintedClient:
    def __init__(self, proxy_url="", health_monitor=health_monitor):
        self.proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        self.health_monitor = health_monitor
        self.session = vinted_doc_client
        self.catalog_http_status = None
        self.catalog_outcome = "pending"
        self.catalog_failures = 0
        self.catalog_alerted = False

    def refresh_cookies(self):
        if not self.is_in_cooldown():
            resp = self.session.get("https://www.vinted.es/", timeout=10, proxies=self.proxies)
            self._blocked(resp, "https://www.vinted.es/")

    def is_in_cooldown(self):
        return bool(self.health_monitor and self.health_monitor.is_in_cooldown()) or self._shared_pause() > 0

    def _shared_pause(self):
        return self.session.remaining_pause() if isinstance(self.session, MarketplaceClient) else 0

    def remaining_pause(self):
        local = self.health_monitor.get_remaining_cooldown() if self.health_monitor else 0
        return max(local, self._shared_pause())

    def _blocked(self, resp, url, query=""):
        if isinstance(resp, SharedPauseResponse):
            return True
        if not marketplace_requires_pause(resp):
            return False
        # El cliente HTTP ya ha guardado el plazo de un 405 o 503 con Retry-After.
        if resp.status_code in (405, 503):
            return True
        bucket = get_platform_bucket("VINTED")
        if bucket is not None:
            bucket.penalize()
        result = self.health_monitor.handle_http_response(resp.status_code, url=url, query=query,
                                                        retry_after=resp.headers.get("Retry-After"))
        if isinstance(self.session, MarketplaceClient):
            _, seconds = result
            self.session.pause(seconds)
        return True

    def fetch_items(self, search_cfg, min_price=None, max_price=None):
        """
        Lee el catálogo web de Vinted. Extrae id, título, precio, fotos y país del vendedor.
        Acepta un diccionario search_cfg o un texto de búsqueda directo.
        """
        if self.is_in_cooldown():
            self.catalog_http_status = None
            self.catalog_outcome = "paused"
            return []


        if isinstance(search_cfg, dict):
            kw = search_cfg.get("keywords") or search_cfg.get("search_text") or search_cfg.get("name", "")
            if isinstance(kw, list):
                query_text = " ".join(str(k) for k in kw)
            else:
                query_text = str(kw)
            p_min = search_cfg.get("min_price", min_price if min_price is not None else 0)
            p_max = search_cfg.get("max_price", max_price if max_price is not None else 9999)
        else:
            query_text = str(search_cfg)
            p_min = min_price if min_price is not None else 0
            p_max = max_price if max_price is not None else 9999

        # Enrutar directamente al catálogo web HTML/RSC de Vinted (/catalog)
        return self._fetch_items_catalog_fallback(query_text, p_min, p_max)

    def search_items(self, query_text, min_price, max_price):
        """Compatibilidad hacia atrás con la firma posicional clásica."""
        return self.fetch_items({"keywords": query_text, "min_price": min_price, "max_price": max_price})

    def _catalog_failure(self, outcome, query):
        self.catalog_outcome = outcome
        self.catalog_failures += 1
        parser_tracker.record_empty("VINTED", query, self.health_monitor, reason=outcome)
        if self.catalog_failures >= 3:
            self.session.pause()
            # Tras la pausa se vuelve con cookies nuevas: repetir la misma sesión repetiría el fallo.
            if isinstance(self.session, MarketplaceClient):
                self.session.reset_session()
            self.catalog_failures = 0
            print(f"[VINTED] Pausa compartida tras tres lecturas fallidas de catálogo ({outcome}).")
            # Un aviso por racha: un fallo persistente pausaría y avisaría cada 7 min.
            if not self.catalog_alerted:
                self.catalog_alerted = True
                self.health_monitor.send_health_embed(
                    "Catálogo de Vinted en pausa",
                    f"Tres consultas consecutivas fallaron. Último resultado: {outcome}. "
                    "El escáner reintentará con una sesión nueva al vencer la pausa compartida "
                    "y avisará cuando vuelva a leer el catálogo.", 0xE67E22)
        return []

    def _fetch_items_catalog_fallback(self, query_text, min_price, max_price):
        params = {
            "search_text": query_text,
            "price_from": str(min_price),
            "price_to": str(max_price),
            "order": "newest_first"
        }
        url = f"https://www.vinted.es/catalog?{urllib.parse.urlencode(params)}"
        t0 = time.time()
        self.catalog_http_status = None
        try:
            r = self.session.get(url, timeout=15, proxies=self.proxies)
            if not isinstance(r, SharedPauseResponse):
                self.catalog_http_status = r.status_code
                default_rate_limiter.record_request("VINTED", time.time() - t0, r.status_code)

            if self._blocked(r, url, query_text):
                self.catalog_outcome = "paused" if isinstance(r, SharedPauseResponse) else "http_pause"
                return []

            if r.status_code != 200:
                print(f"[WARN] Vinted HTTP {r.status_code} buscando '{query_text}'")
                return self._catalog_failure("http_error", query_text)

            destination = urllib.parse.urlsplit(getattr(r, "url", None) or url)
            if destination.hostname != "www.vinted.es" or not (
                destination.path == "/catalog" or destination.path.startswith("/catalog/")
            ):
                return self._catalog_failure("unexpected_destination", query_text)

            items_by_id = {}

            # 1. Extractor optimizado de array JSON en payload RSC ("items":[{"id":... "productItem":{...}}])
            page_text = r.text
            decoder = json.JSONDecoder()
            for match in re.finditer(r'(\\"items\\"|"items")\s*:\s*(?=\[)', page_text):
                try:
                    if match.group(1).startswith("\\"):
                        # El array está dentro de una cadena JSON del script RSC.
                        payload, _ = json.decoder.scanstring(page_text, match.end())
                        raw_items_arr, _ = decoder.raw_decode(payload)
                    else:
                        raw_items_arr, _ = decoder.raw_decode(page_text, match.end())
                except ValueError:
                    continue
                for raw_entry in raw_items_arr:
                    try:
                        pi = raw_entry.get("productItem", raw_entry) if isinstance(raw_entry, dict) else {}
                        if not isinstance(pi, dict) or not pi.get("title") or pi.get("price") is None:
                            continue
                        item_id = str(pi.get("id") or "")
                        if not item_id:
                            continue
                        title = pi.get("title") or ""
                        raw_p = pi.get("price") or {}
                        price = float(raw_p.get("amount", 0) if isinstance(raw_p, dict) else (raw_p or 0))
                        raw_tot = pi.get("totalItemPrice") or {}
                        total_with_fee = float(raw_tot.get("amount", 0) if isinstance(raw_tot, dict) else (raw_tot or round(price * 1.05 + 0.70, 2)))
                        raw_url = pi.get("url") or ""
                        full_url = raw_url if raw_url.startswith("http") else f"https://www.vinted.es{raw_url}"
                        full_url = full_url.split("?")[0]

                        # Fotos HD desde array photos
                        photos = []
                        for ph in pi.get("photos", []):
                            if isinstance(ph, dict) and ph.get("url"):
                                photos.append(ph["url"])
                        if not photos and pi.get("thumbnailUrl"):
                            photos.append(pi["thumbnailUrl"])

                        user_data = pi.get("user") or {}
                        user_id = str(user_data.get("id") or "")
                        login = str(user_data.get("login") or user_data.get("username") or "")
                        country_code = str(user_data.get("country_code") or user_data.get("country_iso_code") or "").upper()

                        item_box = pi.get("itemBox") or {}
                        brand = item_box.get("firstLine", "") or ""
                        status_cond = item_box.get("secondLine", "") or "Muy bueno"

                        items_by_id[item_id] = {
                            "id": item_id,
                            "title": title,
                            "brand_title": brand,
                            "status": status_cond,
                            # 4A.2: marca y estado reales (los otros parsers no los traen o los rellenan)
                            "content_complete": bool(item_box.get("secondLine")),
                            "price": price,
                            "total_item_price": total_with_fee,
                            "url": full_url,
                            "checkout_url": full_url,
                            "photo": photos[0] if photos else "",
                            "photos": photos,
                            "raw_title": title,
                            "country_code": country_code,
                            "seller": {
                                "name": login,
                                "id": user_id or login,
                                "country_code": country_code,
                                "age_days": None,
                                "listings_count": None,
                                "rating": None,
                                "sales": None,
                                **({"is_business": bool(user_data["isBusiness"])}
                                   if user_data.get("isBusiness") is not None else {}),
                            }
                        }
                    except (ValueError, TypeError, AttributeError):
                        continue

            # 2. Fallback: Parser HTML de tarjetas de catálogo
            if not items_by_id:
                pattern = re.compile(
                    r'data-testid="product-item-id-(?P<id>\d+)"[^>]*>'
                    r'.*?<img[^>]+src="(?P<img>https://images\d*\.vinted\.net/[^"]+)"[^>]*data-testid="product-item-id-(?P=id)--image--img"'
                    r'.*?<a\s+href="(?P<link>(?:https://www\.vinted\.es)?/items/(?P=id)-[^"]*)"[^>]*title="(?P<title_attr>[^"]*)"',
                    re.DOTALL
                )
                for m in pattern.finditer(r.text):
                    item_id = m.group("id")
                    img_url = m.group("img")
                    link = m.group("link")
                    title_attr = html.unescape(m.group("title_attr"))

                    prices = re.findall(r"(\d+[\.,]\d{2})\s*€", title_attr)
                    price = float(prices[0].replace(",", ".")) if prices else 0.0
                    total_with_fee = float(prices[1].replace(",", ".")) if len(prices) > 1 else (price * 1.05 + 0.70)

                    title = title_attr
                    brand = ""
                    status_cond = ""
                    if ", Marca:" in title_attr:
                        parts = title_attr.split(", Marca:")
                        title = parts[0].strip()
                        rest = parts[1]
                        if ", Estado:" in rest:
                            brand_p, state_p = rest.split(", Estado:", 1)
                            brand = brand_p.strip()
                            status_cond = state_p.split(",")[0].strip()
                        else:
                            brand = rest.split(",")[0].strip()
                    elif "," in title_attr:
                        title = title_attr.split(",")[0].strip()

                    full_url = link if link.startswith("http") else f"https://www.vinted.es{link}"
                    full_url = full_url.split("?")[0]
                    checkout_url = full_url

                    items_by_id[item_id] = {
                        "id": item_id,
                        "title": title,
                        "brand_title": brand,
                        "status": status_cond,
                        "price": price,
                        "total_item_price": total_with_fee,
                        "url": full_url,
                        "checkout_url": checkout_url,
                        "photo": img_url,
                        "photos": [img_url] if img_url else [],
                        "raw_title": title_attr,
                        "country_code": "",
                        "seller": {
                            "name": "",
                            "id": "",
                            "country_code": "",
                            "age_days": None,
                            "listings_count": None,
                            "rating": None,
                            "sales": None
                        }
                    }

            # 3. Fallback adicional individual por regex RSC
            if not items_by_id:
                rsc_pattern = re.compile(
                    r'\\"productItem\\":\{\\"id\\":(?P<id>\d+),\\"title\\":\\"(?P<title>[^\\"]+)\\",'
                    r'\\"url\\":\\"(?P<url>/items/\d+-[^\\"]*)\\".*?'
                    r'\\"price\\":\{\\"amount\\":\\"(?P<price>[\d\.]+)\\".*?'
                    r'\\"thumbnailUrl\\":\\"(?P<img>https://images\d*\.vinted\.net/[^\\"]+)\\"',
                    re.DOTALL
                )
                for m in rsc_pattern.finditer(r.text):
                    item_id = m.group("id")
                    price = float(m.group("price") or 0)
                    link = m.group("url")
                    full_url = f"https://www.vinted.es{link}"
                    img_u = m.group("img")
                    items_by_id[item_id] = {
                        "id": item_id,
                        "title": html.unescape(m.group("title")),
                        "brand_title": "",
                        "status": "Muy bueno",
                        "price": price,
                        "total_item_price": round(price * 1.05 + 0.70, 2),
                        "url": full_url,
                        "checkout_url": full_url,
                        "photo": img_u,
                        "photos": [img_u] if img_u else [],
                        "raw_title": html.unescape(m.group("title")),
                        "country_code": "",
                        "seller": {
                            "name": "",
                            "id": "",
                            "country_code": "",
                            "age_days": None,
                            "listings_count": None,
                            "rating": None,
                            "sales": None
                        }
                    }

            items = list(items_by_id.values())
            if not items:
                outcome = _empty_catalog_outcome(page_text)
                if outcome != "empty":
                    return self._catalog_failure(outcome, query_text)
            self.catalog_outcome = "items" if items else "empty"
            self.catalog_failures = 0
            if self.catalog_alerted:
                self.catalog_alerted = False
                self.health_monitor.send_health_embed(
                    "Catálogo de Vinted recuperado",
                    f"Vuelve a leer el catálogo ('{query_text}': {len(items)} anuncios).", 0x2ECC71)
            self.health_monitor.handle_http_response(200, query=query_text)
            bkt = get_platform_bucket("VINTED")
            if bkt is not None:
                bkt.recover()
            parser_tracker.record_success("VINTED", query_text, len(items), self.health_monitor)
            return items
        except Exception as e:
            outcome = "request_error" if self.catalog_http_status is None else "parser_error"
            print(f"[ERROR] Vinted '{query_text}': {outcome} ({type(e).__name__})")
            return self._catalog_failure(outcome, query_text)

    def fetch_item_details(self, item_url, priority=True):
        if self.is_in_cooldown():
            return None
        bkt = get_platform_bucket("VINTED")
        # La ficha de un anuncio nuevo no espera detrás de la cola de búsquedas (token prioritario). Una
        # recuperación de un aplazado es un reintento: token normal (invariante 8).
        if priority:
            acquire_item_token(bkt)
        elif bkt is not None:
            bkt.acquire()
        t0 = time.time()
        try:
            r = self.session.get(item_url, timeout=12)
            if not isinstance(r, SharedPauseResponse):
                default_rate_limiter.record_request("VINTED", time.time() - t0, r.status_code)
            if self._blocked(r, item_url):
                return None
            if r.status_code != 200:
                return None
            if bkt is not None:
                bkt.recover()

            m_desc = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', r.text)
            desc = html.unescape(m_desc.group(1)).strip() if m_desc else ""

            # Intentar extraer descripción completa desde el payload RSC de la ficha si existe
            rsc_desc = parse_vinted_item_description(r.text, item_url)
            if len(rsc_desc) > len(desc):
                desc = rsc_desc

            clean_photos = parse_vinted_item_photos(r.text, item_url)
            if not clean_photos:
                print("[VINTED FOTOS] Ficha sin galería reconocida: se usan las fotos del catálogo.")

            m_date = re.search(r'itemProp="upload_date"[^>]*>.*?<span[^>]*>([^<]+)</span>', r.text, re.DOTALL)
            upload_date = html.unescape(m_date.group(1)).strip() if m_date else ""

            # Extraer perfil del vendedor en Vinted (P2-4)
            seller_info = {
                "name": "",
                "username": "",
                "id": "",
                "age_days": None,
                "listings_count": None,
                "rating": None,
                "sales": None
            }
            m_uname = re.search(r'data-testid="profile-username"[^>]*>([^<]+)<', r.text)
            if m_uname:
                seller_info["name"] = m_uname.group(1).strip()
                seller_info["username"] = seller_info["name"]

            m_uid = re.search(r'"user":\s*\{\s*"id":\s*(\d+)', r.text) or re.search(r'/member/(\d+)', r.text) or re.search(r'"user_id":\s*(\d+)', r.text)
            if m_uid:
                seller_info["id"] = m_uid.group(1).strip()

            # Reputación del vendedor desde el bloque de datos de la ficha (comillas escapadas en el payload RSC)
            fb_count, fb_rep, fb_business = parse_vinted_seller_feedback(r.text)
            seller_info.update(vinted_seller_fields_from_feedback(fb_count, fb_rep))
            if fb_business is not None:
                seller_info["is_business"] = fb_business

            # Fallback 1: Rating textual en aria-label (ES, FR, IT, EN)
            if seller_info["rating"] is None:
                m_rating = re.search(
                    r'(?:valoraci[oó]n\s+total\s+de|note\s+globale\s+de|valutazione\s+(?:complessiva\s+)?di|overall\s+rating\s+of)\s+([\d\.]+)',
                    r.text, re.IGNORECASE
                )
                if m_rating:
                    try:
                        seller_info["rating"] = float(m_rating.group(1))
                    except Exception:
                        pass

            # Fallback 2: "sin valoraciones" solo si aparece junto al bloque de valoraciones del perfil.
            # (El antiguo fallback cogía el primer número tras la etiqueta, que era el ancho del icono
            # de estrella: «12» para casi todos los vendedores.) Si no hay dato fiable queda None y
            # enrich_seller_profile consulta la API del usuario.
            if seller_info["sales"] is None:
                seller_info["sales"] = parse_vinted_zero_reviews(r.text)

            # Fallback 3: Detección o extracción de país del vendedor
            if not seller_info.get("country_code"):
                m_loc = re.search(r'data-testid="profile-location"[^>]*>([^<]+)<', r.text)
                if m_loc:
                    loc_str = m_loc.group(1).strip().lower()
                    if any(c in loc_str for c in ("francia", "france", "paris", "lyon", "marseille")):
                        seller_info["country_code"] = "FR"
                    elif any(c in loc_str for c in ("italia", "italy", "roma", "milano", "napoli")):
                        seller_info["country_code"] = "IT"
                    elif any(c in loc_str for c in ("portugal", "lisboa", "porto")):
                        seller_info["country_code"] = "PT"
                    elif any(c in loc_str for c in ("bélgica", "belgique", "belgium", "bruxelles", "brussels")):
                        seller_info["country_code"] = "BE"
                    elif any(c in loc_str for c in ("países bajos", "netherlands", "holanda", "amsterdam")):
                        seller_info["country_code"] = "NL"
                    elif any(c in loc_str for c in ("españa", "spain", "madrid", "barcelona", "sevilla", "valencia")):
                        seller_info["country_code"] = "ES"

            if not seller_info.get("country_code"):
                desc_l = f"{desc} {r.text[:5000]}".lower()
                if any(w in desc_l for w in ("bonjour", "vend", "vends", "état", "envoi", "boîte")):
                    seller_info["country_code"] = "FR"
                elif any(w in desc_l for w in ("vendo", "ottimo", "spedizione", "funzionante", "scatola")):
                    seller_info["country_code"] = "IT"
                elif any(w in desc_l for w in ("olá", "ótimo", "comandos")):
                    seller_info["country_code"] = "PT"
                elif any(w in desc_l for w in ("hallo", "goede staat", "verzending")):
                    seller_info["country_code"] = "NL"

            return desc, clean_photos, upload_date, seller_info
        except Exception:
            return None


_RSC_FEEDBACK_COUNT_RE = re.compile(r'\\?"feedback_count\\?"\s*:\s*(\d+)')
_RSC_FEEDBACK_REP_RE = re.compile(r'\\?"feedback_reputation\\?"\s*:\s*(\d+(?:\.\d+)?)')
_RSC_BUSINESS_RE = re.compile(r'\\?"business\\?"\s*:\s*(true|false)')
_ZERO_REVIEWS_RE = re.compile(
    r"(?:Sin valoraciones|Aún no hay valoraciones|Pas encore d.évaluations?|\b0\s+évaluations?|Nessuna recensione|"
    r"\b0\s+recensioni|No reviews(?: yet)?|\b0\s+reviews)",
    re.IGNORECASE,
)


def parse_vinted_seller_feedback(page):
    """(valoraciones, reputación 0-1, es_profesional) del bloque del vendedor de la ficha de Vinted.

    El payload RSC lleva las comillas escapadas (`\\"feedback_count\\":7`); se aceptan ambas formas.
    Reputación y `business` se buscan cerca del contador para no mezclar datos de otro objeto.
    Devuelve None en los campos que no aparezcan.
    """
    text = page or ""
    m = _RSC_FEEDBACK_COUNT_RE.search(text)
    if not m:
        return None, None, None
    window = text[max(0, m.start() - 400): m.end() + 400]
    m_rep = _RSC_FEEDBACK_REP_RE.search(window)
    m_bus = _RSC_BUSINESS_RE.search(window)
    return (int(m.group(1)),
            float(m_rep.group(1)) if m_rep else None,
            (m_bus.group(1) == "true") if m_bus else None)


def vinted_seller_fields_from_feedback(fb_count, fb_rep):
    """Campos del vendedor a partir del bloque de valoraciones de la ficha.

    `rating` queda en escala 0-5 (reputación 0-1 × 5, con dos decimales: 0,19 -> 0,95). `feedback_reputation`
    conserva el valor original 0-1. A12-01: enrich_seller_profile no debe volver a multiplicar `rating`."""
    fields = {}
    if fb_count is not None:
        fields["sales"] = fb_count
        fields["feedback_count"] = fb_count
    if fb_rep is not None:
        fields["feedback_reputation"] = fb_rep
        if fb_rep > 0:
            fields["rating"] = round(fb_rep * 5.0, 2)
        elif fb_count == 0:
            fields["rating"] = 0.0
    return fields


def parse_vinted_zero_reviews(page):
    """0 si el bloque de valoraciones del perfil dice explícitamente que no tiene ninguna; si no, None."""
    text = page or ""
    m = re.search(r'data-testid="profile-ratings"', text)
    if not m:
        return None
    return 0 if _ZERO_REVIEWS_RE.search(text[m.end(): m.end() + 800]) else None


def merge_catalog_seller(seller_info, item):
    """Completa el vendedor leído en la ficha con lo que ya traía el catálogo.

    El id numérico del catálogo (`productItem.user.id`) es el del vendedor de ESTE anuncio; el de la
    ficha sale del primer enlace /member/ de la página, así que el del catálogo tiene prioridad.
    """
    cat = item.get("seller") if isinstance(item.get("seller"), dict) else {}
    cat_id = str(cat.get("id") or "").strip()
    if cat_id.isdigit():
        seller_info["id"] = cat_id
    if not seller_info.get("name") and cat.get("name"):
        seller_info["name"] = cat["name"]
        seller_info.setdefault("username", cat["name"])
    if seller_info.get("is_business") is None and cat.get("is_business") is not None:
        seller_info["is_business"] = bool(cat["is_business"])
    if not seller_info.get("country_code") and item.get("country_code"):
        seller_info["country_code"] = item["country_code"]
    return seller_info


def handle_vinted_details_result(conn, item_id, title, base_price, details_res, details_fail,
                                 max_retries=2, *, platform_paused=False):
    """
    Gestiona el resultado de fetch_item_details(url):
    - Si es None: no marca el anuncio como visto hasta agotar max_retries (2 reintentos = 3.er fallo),
      momento en que lo marca visto y emite log_metric("item_skipped", ..., reason="details_unavailable").
    - Si es una tupla válida: limpia el contador de fallos y devuelve True.
    """
    if details_res is None:
        if platform_paused:
            return False
        fails = int(details_fail.get(item_id, 0)) + 1
        details_fail[item_id] = fails
        if fails > max_retries:
            details_fail.pop(item_id, None)
            mark_item_seen(conn, "VINTED", item_id, title, base_price)
            log_metric("item_skipped", "vinted-sniper", "VINTED", reason="details_unavailable", item_id=item_id)
        return False
    details_fail.pop(item_id, None)
    return True


VintedScraper = VintedClient

DETAILS_CACHE_TTL_S = 1800.0
DETAILS_CACHE_MAX = 500


def cached_vinted_details(cache, item_id, now=None):
    """Ficha leída hace menos de DETAILS_CACHE_TTL_S (o None). 4A.1: varios radares evalúan el mismo anuncio sin
    multiplicar las peticiones a Vinted."""
    hit = cache.get(str(item_id))
    now = time.monotonic() if now is None else now
    if hit and now - hit[0] < DETAILS_CACHE_TTL_S:
        return hit[1]
    return None


def remember_vinted_details(cache, item_id, details, now=None):
    now = time.monotonic() if now is None else now
    if len(cache) >= DETAILS_CACHE_MAX:
        for key in sorted(cache, key=lambda k: cache[k][0])[:DETAILS_CACHE_MAX // 5]:
            cache.pop(key, None)
    cache[str(item_id)] = (now, details)


def is_vinted_item_fresh(upload_date):
    """
    Filtra cuentas inactivas / abandonadas en Vinted.
    Un chollo real en Vinted se vende en menos de 15-30 minutos.
    Cualquier anuncio con semanas, meses o años es un vendedor inactivo que no enviará el producto.
    """
    if not upload_date:
        return True
    ud = upload_date.lower().strip()
    stale_tokens = [
        "año", "an ", "ans", "anno", "anni", "year",
        "mes", "mois", "mese", "mesi", "month",
        "semana", "semaine", "settimana", "week"
    ]
    if any(st in ud for st in stale_tokens):
        return False
    day_match = re.search(r'(\d+)\s*(?:días|dias|jours|giorni|days)', ud)
    if day_match:
        try:
            return int(day_match.group(1)) <= 2
        except Exception:
            return False
    return True


def get_vinted_queries_for_target(target):
    if "vinted_keywords" in target:
        vk = target["vinted_keywords"]
        return vk if isinstance(vk, list) else [vk]
    return [target.get("keywords", "").strip()]


DEFAULT_VINTED_SHIPPING_EUR = {
    "ES": 3.29,
    "PT": 5.5,
    "FR": 7.5,
    "IT": 7.5,
    "BE": 8.5,
    "NL": 8.5,
    "default": 8.0,
}


def get_vinted_shipping_eur(country=None, shipping_table=None) -> float:
    """Devuelve el coste de envío estimado en EUR para Vinted según el país del vendedor."""
    table = dict(DEFAULT_VINTED_SHIPPING_EUR)
    if isinstance(shipping_table, dict):
        for k, v in shipping_table.items():
            try:
                key_norm = "default" if str(k).strip().lower() == "default" else str(k).strip().upper()
                table[key_norm] = float(v)
            except (TypeError, ValueError):
                pass
    code = str(country or "").strip().upper()
    if code and code in table:
        return float(table[code])
    return float(table.get("default", 8.0))


def parse_vinted_price(item, country=None, shipping_table=None):
    base_price = float(item.get("price", 0.0))
    buyer_fee = round((base_price * 0.05) + 0.70, 2)
    if country is None and isinstance(item, dict):
        seller_obj = item.get("seller")
        country = (
            item.get("country_code")
            or (seller_obj.get("country_code") if isinstance(seller_obj, dict) else None)
        )
    if shipping_table is None:
        try:
            shipping_table = load_config().get("vinted_shipping_eur")
        except Exception:
            shipping_table = None
    shipping_est = get_vinted_shipping_eur(country, shipping_table=shipping_table)
    landed_cost = round(base_price + buyer_fee + shipping_est, 2)
    return base_price, landed_cost, round(buyer_fee + shipping_est, 2)


def send_startup_ping(total_targets, min_profit, min_score):
    if not WEBHOOK_URL or "http" not in WEBHOOK_URL:
        return
    engine = f"Google Gemini ({AI_ANALYST_MODEL} Multimodal 3-Fotos)" if GEMINI_API_KEY else f"OpenRouter ({AI_MODEL})"
    msg = {
        "content": (
            f"💎 **Boti Arbitrage Sniper v4.2 (VINTED ENGINE • MULTIMODAL + RESPALDO CEX) ONLINE**\n"
            f"🧠 Motor IA: **`{engine}`** | Radares activos: **{total_targets}**\n"
            f"🔒 **Regla de Oro 99%:** Inspección visual de hasta 3 fotos reales + Suelo de Amortización CeX España + Rating Persistente."
        )
    }
    try:
        requests.post(WEBHOOK_URL, json=msg, timeout=10)
    except Exception:
        pass


def main():
    conn = init_db()
    vinted = VintedClient(proxy_url=PROXY_URL, health_monitor=health_monitor)
    config = load_config()

    targets = [t for t in config.get("targets", []) if t.get("enabled", True) and "vinted" in t.get("platforms", ["vinted"])]
    min_profit = float(config.get("min_net_profit_eur", 35))
    min_score = int(config.get("min_deal_score", 8))

    seen_cnt = count_platform_seen(conn, "VINTED")
    warmup = seen_cnt == 0
    # 4A.1: evaluación por radar y aplazados persistentes (evaluation_state): sobreviven a reinicios
    eval_owner = f"vinted:{socket.gethostname()}:{os.getpid()}"
    # Fichas leídas hace poco: un segundo radar que evalúa el mismo anuncio no vuelve a pedirla a Vinted
    details_cache = {}
    round_num = 0

    engine_name = f"Google Gemini ({AI_ANALYST_MODEL} Multimodal)" if GEMINI_API_KEY else f"OpenRouter ({AI_MODEL})"
    print(f"[STARTUP] Vinted Sniper v4.2 activo | {len(targets)} radares | {seen_cnt} en BD | IA: {engine_name}")
    send_startup_ping(len(targets), min_profit, min_score)

    scheduler = QueryScheduler.from_config(
        config, platform="vinted", config_path=CONFIG_PATH, heartbeat=touch_heartbeat,
        state_path=SCHEDULER_STATE_PATH, config_loader=load_config
    )
    bucket = scheduler.bucket
    set_platform_bucket("VINTED", bucket)
    print(f"[PLANIFICADOR VINTED] {scheduler.describe()}")

    global_blacklist = config.get("global_blacklist", [])
    min_personal_savings = float(config.get("min_personal_savings_eur", 25))
    drop_pct = float(config.get("price_drop_threshold_pct", 15))
    drop_eur = float(config.get("price_drop_min_eur", 10))

    _svc.record_start(conn, "vinted-sniper", platform="VINTED")  # 4A.2: salud funcional
    last_maintenance = time.time()
    round_start = time.time()
    round_new = 0
    round_evaluated = 0
    round_total_fetched = 0
    queries_in_round = 0
    last_is_night = None
    touch_heartbeat()

    while True:
        touch_heartbeat()
        drain_notification_outbox(conn)  # 4A.2: reintentos y reclamaciones abandonadas (cada 15 s)
        _svc.beat(conn, "vinted-sniper")
        if time.time() - last_maintenance > 21600:
            run_db_maintenance(conn)
            last_maintenance = time.time()

        if scheduler.reload_if_changed():
            config = scheduler.config
            all_targets = config.get("targets", [])
            targets = [t for t in all_targets if t.get("enabled", True) and "vinted" in t.get("platforms", ["vinted"])]
            global_blacklist = config.get("global_blacklist", [])
            min_profit = float(config.get("min_net_profit_eur", 35))
            min_personal_savings = float(config.get("min_personal_savings_eur", 25))
            min_score = int(config.get("min_deal_score", 8))
            drop_pct = float(config.get("price_drop_threshold_pct", 15))
            drop_eur = float(config.get("price_drop_min_eur", 10))

        if not scheduler.tasks:
            sleep_with_heartbeat(max(1, SCAN_INTERVAL))
            continue

        # Cooldown no bloqueante (P3-3): Si Vinted está en pausa, saltar escaneo manteniendo vivo el contenedor
        rem = vinted.remaining_pause()
        if rem > 0:
            print(f"[VINTED EN COOLDOWN] Restan {rem // 60}m {rem % 60}s. Saltando consulta sin bloquear proceso...")
            _svc.beat(conn, "vinted-sniper", cooldown_s=rem)
            sleep_with_heartbeat(min(SCAN_INTERVAL, max(5, rem)))
            continue

        is_night_now = scheduler.is_night_time()
        if last_is_night is not None and last_is_night != is_night_now:
            health_monitor.notify_transition("ENTER_NIGHT" if is_night_now else "ENTER_DAY")
        last_is_night = is_night_now

        task = scheduler.next()
        target = task.target or {}
        q = task.query
        mode = target.get("mode", "resale")
        q_start = time.time()
        target_items_count = 0
        target_new_count = 0
        target_candidates = 0   # nuevos que superan los filtros locales: alimenta el reparto adaptativo
        target_alerts = 0       # alertas enviadas en este sondeo (pesan más que un candidato)
        fresh_ages = []         # edad (s) de los candidatos al verlos por primera vez (texto relativo de la ficha)
        eval_before = round_evaluated

        for _ in (0,):
            raw_items = []
            seen_target_ids = set()
            items = vinted.search_items(q, task.min_price, task.max_price)
            _t_fetch = time.perf_counter()
            target_items_count += len(items)
            round_total_fetched += len(items)
            for itm in items:
                iid = itm.get("id")
                if iid and iid not in seen_target_ids:
                    if isinstance(itm, dict):
                        itm.setdefault("_t_fetch", _t_fetch)
                    seen_target_ids.add(iid)
                    raw_items.append(itm)

            tgt_max = max(1.0, float(target.get("max_price", 9999)))
            direct_max = float(target.get("direct_buy_max_price") or tgt_max)

            def _get_vinted_price(it):
                p = it.get("price", 0)
                if isinstance(p, dict):
                    return float(p.get("amount", 0) or 0)
                try:
                    return float(p or 0)
                except (ValueError, TypeError):
                    return 0.0

            fast_lane_key = lambda it: (0 if _get_vinted_price(it) <= direct_max else 1, _get_vinted_price(it) / tgt_max)
            raw_items.sort(key=fast_lane_key)

            # 4A.1: observación global y decisión de ESTE radar (sin reclamar aún). Primero lo nuevo y los cambios
            # relevantes; después, con tope por sondeo, las recuperaciones de aplazados y abandonados.
            observations = []
            for item in raw_items:
                if not item.get("id"):
                    continue
                o_title = item.get("title", "")
                o_price = parse_vinted_price(item, shipping_table=config.get("vinted_shipping_eur"))[0]
                if warmup:
                    evs.mark_cold_start(conn, "VINTED", item["id"], o_title, o_price)
                    continue
                observations.append((evs.observe(
                    conn, "VINTED", item["id"], o_title, o_price,
                    reserved=bool(item.get("is_reserved")), sold=bool(item.get("is_closed")),
                    content_sig=evs.content_signature(o_title, *((item.get("brand_title", ""), item.get("status", ""))
                                                                  if item.get("content_complete") else ()))),
                    item))
            planned = evs.plan(conn, target, observations, drop_pct=drop_pct, drop_eur=drop_eur,
                               budget_paused=lambda: is_ai_budget_paused(conn))

            ev = None
            for decision, _obs, item in planned:
                    if ev is not None:
                        ev.close_if_open()
                        ev = None
                    if vinted.is_in_cooldown():
                        break
                    ev = evs.start(conn, decision, _obs, target, eval_owner, pipeline_version=PIPELINE_VERSION)
                    if ev is None:
                        continue  # otro proceso la reclamó
                    item_id = item.get("id")

                    t = {"fetch": float(item.get("_t_fetch") or time.perf_counter())}
                    radar_id = target.get("id", "")

                    def _emit_pipeline(outcome):
                        ms = compute_pipeline_ms(t)
                        log_metric("item_pipeline", service="vinted", platform="VINTED", radar_id=radar_id, outcome=outcome, **ms)
                        return ms

                    title = item.get("title", "")
                    brand = item.get("brand_title", "")
                    status_cond = item.get("status", "")
                    base_price, landed_cost, fees = parse_vinted_price(
                        item, shipping_table=config.get("vinted_shipping_eur")
                    )

                    ev.sample = evs.capture_context(
                        config, os.path.dirname(os.path.abspath(DB_PATH)), "VINTED", item_id, radar_id, title, "",
                        base_price, item.get("photos") or ([item["photo"]] if item.get("photo") else []))
                    price_drop_info = decision.price_drop_info
                    # Recuperación (aplazado por presupuesto o IA, reclamación abandonada): sin repetir la alerta
                    # flash, sin descartarlo por antigüedad y con token normal para la ficha
                    was_budget_deferred = decision.was_deferred

                    target_new_count += 1
                    round_new += 1

                    extra_meta_str = f"{brand} {status_cond}"
                    # 6A: detector de lotes en sombra ANTES de filtros y topes individuales (solo el título, que ya
                    # está en memoria: cero peticiones). Solo anota outcome_json.bundle; no decide nada.
                    _bshadow = _bundles.scanner_shadow(title, "", base_price, target, config)
                    if _bshadow:
                        ev.outcome["bundle"] = _bshadow
                    # FASE 1A: Pre-Filtro sobre título/marca antes de abrir la ficha
                    t["filters"] = time.perf_counter()
                    _why = {}
                    if not passes_filters(title, "", base_price, target, global_blacklist, extra_text=extra_meta_str,
                                          why=_why):
                        ev.reject("filters", _why.get("detail", ""), code=_why.get("code"))
                        continue

                    if is_duplicate_recent_deal(conn, "VINTED", title, base_price, item_id=item_id,
                                                seller_id=listing_seller_id(item)):
                        ev.reject("already_alerted")
                        continue

                    # 4B (F1.4): radar de observación: sin ficha, sin perfil del vendedor y sin IA (cero peticiones
                    # extra al marketplace y cero llamadas de pago); se anota con la clasificación del título
                    if ai_mode_off(target):
                        gate = _clf.scanner_gate(title, "", target, config)
                        if gate:
                            ev.outcome["clf"] = gate["clf"]
                        ev.observe_only("ai_mode off", code="observation")
                        continue

                    if vinted.is_in_cooldown():
                        ev.release()
                        break
                    details_res = cached_vinted_details(details_cache, item_id)
                    if details_res is None:
                        details_res = vinted.fetch_item_details(item["url"], priority=not was_budget_deferred)
                        if details_res is not None:
                            remember_vinted_details(details_cache, item_id, details_res)
                    if details_res is None:
                        if vinted.is_in_cooldown():
                            ev.release()  # pausa de la plataforma: no cuenta como intento
                            break
                        ev.defer("details")  # 3 intentos con espera; después, no disponible para todos los radares
                        log_metric("item_skipped", "vinted-sniper", "VINTED", reason="details_unavailable", item_id=item_id)
                        continue
                    desc, extra_photos, upload_date, seller_info = details_res
                    _age_min = parse_relative_age_minutes(upload_date)
                    vinted_published_ts = (time.time() - _age_min * 60.0) if _age_min is not None else None
                    if seller_info:
                        merge_catalog_seller(seller_info, item)
                        item["seller"] = seller_info
                        if seller_info.get("country_code") and not item.get("country_code"):
                            item["country_code"] = seller_info["country_code"]

                    # T3.4: recalcular coste puesto en casa con el país real del vendedor tras fetch_item_details
                    _seller_obj = item.get("seller") or {}
                    _country_code = (
                        item.get("country_code")
                        or (_seller_obj.get("country_code") if isinstance(_seller_obj, dict) else "")
                        or ""
                    ).strip().upper()
                    base_price, landed_cost, fees = parse_vinted_price(
                        item, country=_country_code, shipping_table=config.get("vinted_shipping_eur")
                    )

                    if not was_budget_deferred and not is_vinted_item_fresh(upload_date):
                        print(f"[VINTED DESCARTADO - ANUNCIO ANTIGUO ({upload_date})] {title} ({base_price:.0f}€)")
                        ev.reject("stale")
                        continue

                    if ev.sample:  # la ficha ya está en memoria: descripción y fotos completas, sin peticiones
                        ev.sample.update(description=desc, urls=list(extra_photos or ev.sample["urls"]))
                    # 6A: la ficha ya trajo la descripción: el detector de lotes se repite con ella (sombra)
                    _bshadow = _bundles.scanner_shadow(title, desc, base_price, target, config)
                    if _bshadow:
                        ev.outcome["bundle"] = _bshadow
                    # FASE 1B: Pre-Filtro sobre descripción completa desescapada
                    _why = {}
                    if not passes_filters(title, desc, base_price, target, global_blacklist, extra_text=extra_meta_str,
                                          why=_why):
                        ev.reject("filters_description", _why.get("detail", ""), code=_why.get("code"))
                        continue

                    # 4B: clasificador determinista (sombra por defecto)
                    gate = _clf.scanner_gate(title, desc, target, config)
                    if gate:
                        ev.outcome["clf"] = gate["clf"]
                        if gate["reject"]:
                            print(f"[VINTED DESCARTADO CLASIFICADOR] {title} ({base_price:.0f}€) -> {gate['code']}")
                            ev.reject("classifier", gate["code"], code=gate["code"])
                            continue

                    item["platform"] = "VINTED"
                    target_candidates += 1
                    if price_drop_info is None and _age_min is not None and _age_min <= 60.0:
                        fresh_ages.append(_age_min * 60.0)
                    t["enrich"] = time.perf_counter()
                    enrich_seller_profile(item, http_session=vinted.session, health_monitor=health_monitor)
                    item["landed_cost"] = landed_cost
                    item["_pre_cex"] = estimate_cex_from_title(conn, title, desc, target)

                    # EVALUACIÓN DE FRAUDE DETERMINISTA EN CAPAS (P2)
                    fraud_eval = evaluate_fraud_risk(
                        title, desc, base_price, radar_id=target.get("id", ""),
                        conn=conn, platform="VINTED", item_id=item_id,
                        seller=item.get("seller"), cex_cash=item["_pre_cex"].get("cash", 0),
                        product_kind=target.get("product_kind", ""),
                    )

                    if fraud_eval.get("is_fraud") or fraud_eval.get("should_block") or fraud_eval.get("risk", 0) >= 4:
                        log_fraud_event(conn, "VINTED", item_id, title, base_price, fraud_eval["risk"], fraud_eval["hits"])
                        record_fraud_sample(
                            conn, "VINTED", item_id, risk=fraud_eval.get("risk", 0),
                            codes=fraud_eval.get("hits"), item_url=item.get("url", ""),
                            seller=item.get("seller"),
                        )
                        print(f"[VINTED FRAUDE BLOQUEADO] {title} ({base_price:.0f}€) -> {[h['label'] for h in fraud_eval['hits']]}")
                        ev.reject("fraud", item_verdict="fraud")
                        continue

                    # ALERTA FLASH + 1-TAP (Vendedor fiable reviews >= 2 y rating >= 4.0)
                    s_rev = int(item.get("seller_reviews_count", 0) or 0)
                    s_rat = item.get("seller_rating")
                    can_flash = (s_rev >= 2 and (s_rat is not None and s_rat >= 4.0))

                    flash_msg = None
                    flash_eligible = fraud_eval["risk"] < 2 and can_flash and not was_budget_deferred and base_price <= direct_max
                    flash_blocked = bool(flash_eligible and gate and gate["flash_filter"] and not gate["flash_ok"])
                    if flash_eligible:
                        ev.outcome["flash"] = {"eligible": True, "proposed_ok": gate["flash_ok"] if gate else None,
                                               "why": gate["flash_why"] if gate else "", "filtered": flash_blocked}
                    if flash_blocked:
                        print(f"[VINTED FLASH SUPRIMIDA] {title} ({base_price:.0f}€) -> {gate['flash_why']}")
                    if flash_eligible and not flash_blocked:
                        print(f"[⚡ FLASH VINTED <80ms] {title} ({base_price:.0f}€) -> Pre-validado por Puerta 0 y Antifraude. Enviando alerta instantánea...")
                        flash_msg = send_flash_discord_alert(
                            platform="VINTED",
                            item_id=item_id,
                            title=title,
                            price=base_price,
                            landed_cost=landed_cost,
                            item_url=item.get("url", ""),
                            image_url=item.get("photo", ""),
                            seller_city=f"Vinted ({brand or item.get('country_code', '')})",
                            target=target
                        )
                        send_one_tap_ntfy_alert(item, {"cex_cash": 0, "p2p_net_profit": 0}, is_flash=True)

                    # Pre-gating matemático CeX antes de IA (TASK-03)
                    ok_pregate, pregate_reason = pre_gate_cex_offer_margin(conn, item, target, config)
                    if not ok_pregate:
                        print(f"[VINTED PRE-GATE CEX DESCARTADO] {title} ({base_price:.0f}€) -> {pregate_reason}")
                        if flash_msg:
                            resolve_flash_discord_alert(flash_msg, approved=False, reason=f"Pre-gate CeX: {pregate_reason}", title=title, price=base_price, item_url=item.get("url", ""))
                        ev.reject("pre_cex", pregate_reason)
                        continue

                    # La foto de portada se descarga ya, en paralelo con la Puerta 1 (ahorra su latencia
                    # antes de la visión); si la Puerta 1 rechaza, solo se pierde una descarga de CDN.
                    photo_urls = extra_photos if extra_photos else (item.get("photos") or ([item["photo"]] if item.get("photo") else []))
                    cover_url = photo_urls[0] if photo_urls else ""
                    _img_hash_provider, _img_prefetch = make_image_hash_prefetcher(
                        photo_urls, http_client=vinted_doc_client, timings=t, eager=True
                    )

                    # PUERTA 1: Criba ultra-ligera por texto (0 fotos, 0 thinking tokens)
                    t["p1"] = time.perf_counter()
                    if gate and gate["bypass"]:  # candidato claro con bypass_prescreen aprobado: sin Puerta 1
                        ps_decision, ps_reason, ps_conf, from_cache = "proceed", "clf_bypass", "media", False
                    else:
                        ps_decision, ps_reason, ps_conf, from_cache = prescreen_item_text(
                            "VINTED", title, desc, base_price, landed_cost, target, conn=conn, health_monitor=health_monitor,
                            item_key=f"VINTED:{item_id}"
                        )
                    t["p1_end"] = time.perf_counter()
                    ev.outcome["p1"] = {"decision": ps_decision, "cache": bool(from_cache)}

                    if ps_decision == "reject":
                        if AI_PRESCREEN_SHADOW_MODE:
                            print(f"[VINTED SHADOW PRESCREEN RECHAZARÍA] {title} ({base_price:.0f}€) -> {ps_reason} | Pasando a visión por shadow mode...")
                        else:
                            print(f"[VINTED DESCARTADO TEXTO PUERTA 1] {title} ({base_price:.0f}€) -> {ps_reason}")
                            if flash_msg:
                                resolve_flash_discord_alert(
                                    flash_msg, approved=False, reason=f"Descartado texto Puerta 1: {ps_reason}",
                                    title=title, price=base_price, item_url=item.get("url", "")
                                )
                            ev.reject("prescreen", ps_reason)
                            _emit_pipeline("p1_reject")
                            continue

                    # Si hay riesgo moderado (2-3) y Puerta 1 no está segura ('unsure'), descartar y registrar evento
                    if fraud_eval["risk"] in (2, 3) and ps_decision == "unsure":
                        log_fraud_event(conn, "VINTED", item_id, title, base_price, fraud_eval["risk"], fraud_eval["hits"])
                        print(f"[VINTED RIESGO MODERADO DESCARTADO] {title} ({base_price:.0f}€) -> {fraud_eval['warning_banner']}")
                        if flash_msg:
                            resolve_flash_discord_alert(
                                flash_msg, approved=False, reason=f"Riesgo moderado antifraude",
                                title=title, price=base_price, item_url=item.get("url", "")
                            )
                        ev.reject("prescreen_fraud")
                        _emit_pipeline("p1_unsure_fraud")
                        continue

                    # FASE 5: Comprobación de duplicado semántico (P1-6)
                    seller = item.get("seller")
                    current_seller_id = ""
                    if isinstance(seller, dict):
                        current_seller_id = str(seller.get("id") or seller.get("user_id") or "").strip()
                    elif seller:
                        current_seller_id = str(seller).strip()

                    text_for_embed = f"{title}\n{desc}".strip()
                    sem_action, ai_data, sem_rej, item_vec, _ = evaluate_semantic_duplicate(
                        conn, "VINTED", item_id, title, desc, base_price,
                        radar_id=target.get("id", ""),
                        current_seller_id=current_seller_id,
                        image_hash_provider=_img_hash_provider,
                    )
                    if sem_action == "reject":
                        if flash_msg:
                            resolve_flash_discord_alert(flash_msg, approved=False, reason=f"Duplicado semántico rechazado: {sem_rej}", title=title, price=base_price, item_url=item.get("url", ""))
                        ev.reject("semantic_duplicate", sem_rej)
                        _emit_pipeline("sem_dup_reject")
                        continue

                    if ai_data is None:
                        # PUERTA 2: Visión adaptativa (1 foto primero, hasta 3 si la confianza visual es baja)
                        _img_hash_provider()  # recoge la foto descargada en paralelo con la Puerta 1
                        if _img_prefetch["photos"] is not None:
                            raw_photos = _img_prefetch["photos"]
                        else:
                            t["image"] = time.perf_counter()
                            raw_photos = download_item_images(photo_urls, http_client=vinted_doc_client, max_images=1)

                        # Comprobación de dHash para fotos reutilizadas (P2-5)
                        if raw_photos and len(raw_photos) > 0 and raw_photos[0]:
                            img_h = _img_prefetch["dhash"] or calculate_dhash(raw_photos[0])
                            if img_h:
                                is_reused, r_info = check_and_record_image_hash(conn, img_h, "VINTED", item_id, target.get("id", ""))
                                if is_reused and r_info:
                                    re_banner = f"⚠️ **FOTO REUTILIZADA:** Ya vista en {r_info['platform']} (anuncio {r_info['item_id']})"
                                    existing_w = fraud_eval.get("warning_banner", "")
                                    fraud_eval["warning_banner"] = f"{re_banner}\n{existing_w}".strip()
                                    fraud_eval["risk"] = min(5, fraud_eval.get("risk", 0) + 3)
                                    fraud_eval.setdefault("hits", []).append({
                                        "code": "REUSED_IMAGE",
                                        "category": "image",
                                        "label": f"Foto reutilizada de {r_info['platform']} ({r_info['item_id']})",
                                        "weight": 3
                                    })
                                    if fraud_eval["risk"] >= 4:
                                        fraud_eval["is_fraud"] = True
                                        log_fraud_event(conn, "VINTED", item_id, title, base_price, fraud_eval["risk"], fraud_eval["hits"])
                                        print(f"[VINTED FRAUDE POR FOTO REUTILIZADA] Bloqueado anuncio {item_id} (riesgo={fraud_eval['risk']})")
                                        if flash_msg:
                                            resolve_flash_discord_alert(flash_msg, approved=False, reason=f"Foto reutilizada de {r_info['platform']} ({r_info['item_id']})", title=title, price=base_price, item_url=item.get("url", ""))
                                        ev.reject("image_fraud", item_verdict="fraud")
                                        _emit_pipeline("image_fraud_reject")
                                        continue

                        round_evaluated += 1
                        drop_tag = f" [REBAJA -{price_drop_info['drop_eur']:.0f}€]" if price_drop_info else ""
                        print(f"[EVALUANDO VINTED IA + {len(raw_photos)} FOTOS]{drop_tag} {title} ({base_price:.0f}€ | Casa: {landed_cost:.0f}€)...")
                        t["vision"] = time.perf_counter()
                        ai_data = analyze_and_generate_kit(
                            "VINTED", title, desc, base_price, landed_cost, False, target=target,
                            conn=conn, health_monitor=health_monitor,
                            extra_meta=f"(Marca: {brand} | Estado: {status_cond})",
                            raw_images=raw_photos, call_type="vision", pre_cex=item["_pre_cex"],
                            item_key=f"VINTED:{item_id}"
                        )

                        # Reintento con 3 fotos si la IA aprueba pero duda visualmente y hay más fotos disponibles
                        if ai_data and ai_data.get("is_valid_deal", False) and ai_data.get("visual_confidence") == "baja" and len(photo_urls) > 1:
                            print(f"[VINTED REINTENTO VISUAL] Confianza baja con 1 foto para '{title}'. Descargando hasta 3 fotos...")
                            more_photos = download_item_images(photo_urls, http_client=vinted_doc_client, max_images=3)
                            if len(more_photos) > 1:
                                ai_data_retry = analyze_and_generate_kit(
                                    "VINTED", title, desc, base_price, landed_cost, False, target=target,
                                    conn=conn, health_monitor=health_monitor,
                                    extra_meta=f"(Marca: {brand} | Estado: {status_cond})",
                                    raw_images=more_photos, call_type="vision_retry", pre_cex=item["_pre_cex"],
                                    item_key=f"VINTED:{item_id}"
                                )
                                if ai_data_retry:
                                    ai_data = ai_data_retry
                                raw_photos = more_photos
                        t["vision_end"] = time.perf_counter()
                        # 6C.1: candidato a lote con veredicto real: evaluación visual v2 en sombra, en otro hilo
                        _lots.after_gate2(ev.outcome, "VINTED", item_id, title, desc, base_price, landed_cost, target,
                                          config, raw_photos, ai_data)

                        if ai_data and not ai_data.get("_api_error"):
                            save_item_embedding(
                                conn, f"VINTED:{item_id}", target.get("id", ""),
                                vector_or_text=item_vec or text_for_embed,
                                model="models/gemini-embedding-2",
                                verdict_json=json.dumps(ai_data, ensure_ascii=False),
                                title=title, price=base_price,
                                seller_id=current_seller_id,
                                precomputed_vec=item_vec
                            )

                    if ai_data and ai_data.get("_budget_paused"):
                        ev.defer("budget")
                        print(f"[VINTED BUDGET] '{title}' ({base_price:.0f}€) aplazado hasta que se reanude el presupuesto IA.")
                        _emit_pipeline("budget_paused")
                        continue

                    if not ai_data or ai_data.get("_api_error"):
                        print(f"[VINTED WARN] Fallo temporal IA en {title} ({base_price:.0f}€). Aplazado con reintento.")
                        ev.defer("ai_error")  # una caída del proveedor nunca es un rechazo definitivo
                        _emit_pipeline("vision_error")
                        continue

                    ev.outcome.update(prescreen=ps_decision, identified_model=ai_data.get("identified_model"),
                                      vision_valid=bool(ai_data.get("is_valid_deal")),
                                      reuse_shadow=ai_data.get("_reuse_shadow"))

                    if not ai_data.get("is_valid_deal", False) or ai_data.get("is_pro_seller", False) or ai_data.get("has_defect_or_missing_parts", False):
                        reason = ai_data.get("reject_reason") or "Descartado en inspección visual IA"
                        print(f"[VINTED DESCARTADO IA] {title} ({base_price:.0f}€) -> {reason}")
                        if flash_msg:
                            resolve_flash_discord_alert(flash_msg, approved=False, reason=reason, title=title, price=base_price, item_url=item.get("url", ""))
                        ev.reject("vision", reason)
                        _emit_pipeline("vision_reject")
                        continue

                    # FASE 3: Verificación CeX España en vivo + Regla de Amortización + Rating Determinista
                    cex_data = None
                    t["cex"] = time.perf_counter()
                    if mode == "resale":
                        cex_query = ai_data.get("cex_search_query") or ai_data.get("identified_model") or q
                        cex_data = fetch_cex_live(
                            conn, cex_query, reference_price=base_price, target=target,
                            title_context=title, desc_context=desc,
                            includes_box=bool(ai_data.get("includes_original_box", False)),
                            includes_lens=bool(ai_data.get("includes_kit_lens", True))
                        )

                        # BUNDLE SUM ENGINE (Task 4.2): Valoración acumulativa de juegos/mandos extra en CeX
                        bundled_q = ai_data.get("bundled_games_queries", [])
                        is_console = (radar_id in CONSOLE_RADAR_IDS) or any(c_id in radar_id for c_id in CONSOLE_RADAR_IDS)
                        if is_console and bundled_q and cex_data and isinstance(cex_data, dict):
                            bundle_bonus = evaluate_bundle_cex_bonus(
                                conn, bundled_q, target=target, main_box=dict(cex_data),
                                model_text=str(ai_data.get("identified_model") or cex_query)
                            )
                            if bundle_bonus.get("skipped_extras"):
                                ai_data["bundled_skipped"] = bundle_bonus["skipped_extras"]
                            extra_cash = bundle_bonus.get("extra_cash", 0.0)
                            extra_voucher = bundle_bonus.get("extra_voucher", 0.0)
                            matched_extras = bundle_bonus.get("matched_extras", [])
                            if matched_extras:
                                cex_data["cash"] = round(float(cex_data.get("cash", 0.0) or 0.0) + extra_cash, 2)
                                cex_data["voucher"] = round(float(cex_data.get("voucher", 0.0) or 0.0) + extra_voucher, 2)
                                cex_data["box_name"] = f"{cex_data.get('box_name', cex_query)} + {len(matched_extras)} extra(s)"
                                ai_data["bundled_matches"] = matched_extras
                                print(f"[BUNDLE SUM ENGINE] Añadido bonus de {len(matched_extras)} extra(s) (+{extra_cash:.1f}€ cash / +{extra_voucher:.1f}€ vale) a '{cex_query}'")
                    t["cex_end"] = time.perf_counter()

                    ai_data["fraud_risk_score"] = int(fraud_eval.get("risk", 0) or 0)
                    approved, score, optimal_price, best_net_profit, charger_penalty, reject_msg = evaluate_deal_math_and_score(
                        price=base_price, landed_cost=landed_cost, target=target, ai_data=ai_data, cex_data=cex_data,
                        min_profit=min_profit, min_personal_savings=min_personal_savings, min_score=min_score,
                        filter_pro_seller=True, conn=conn
                    )
                    if not approved:
                        print(f"[VINTED DESCARTADO - {score}/10] {title} ({base_price:.0f}€ | Casa: {landed_cost:.0f}€) -> {reject_msg}")
                        if flash_msg:
                            resolve_flash_discord_alert(
                                flash_msg, approved=False, reason=reject_msg,
                                title=title, price=base_price, item_url=item.get("url", "")
                            )
                        ev.outcome.update(score=score, net_profit=best_net_profit)
                        ev.reject("valuation", reject_msg)
                        _emit_pipeline("math_reject")
                        continue

                    ev.outcome.update(score=score, net_profit=best_net_profit)
                    # Duplicado de aviso ≠ duplicado de evaluación: un solo aviso por anuncio aunque lo aprueben dos
                    # radares o dos procesos a la vez. 4A.2: la reclamación, deals, la decisión y los trabajos de
                    # aviso (Discord y ntfy) se confirman en una sola transacción dentro de send_discord_alert
                    kit_folder = build_kit_folder_name("VINTED", item_id, ai_data)
                    print(f"[🔥 CHOLLO VINTED ({score}/10) +{best_net_profit:.0f}€] {title} ({landed_cost:.0f}€ en casa) -> Alertando Discord!")
                    seller_info_obj = item.get("seller") or {}
                    country_tag = (
                        item.get("country_code")
                        or (seller_info_obj.get("country_code") if isinstance(seller_info_obj, dict) else "")
                        or "EU"
                    ).upper()

                    t["alert"] = time.perf_counter()
                    ai_data["_pipeline_ms"] = compute_pipeline_ms(t)
                    alert_res = {}
                    send_discord_alert(
                        conn=conn,
                        platform="VINTED",
                        item_id=item_id,
                        title=title,
                        description=desc or f"Marca: {brand} | Estado: {status_cond}",
                        price=base_price,
                        landed_cost=landed_cost,
                        fees=fees,
                        target=target,
                        ai_data=ai_data,
                        cex_data=cex_data,
                        enhanced_cover_bytes=None,
                        kit_folder=kit_folder,
                        optimal_price=optimal_price,
                        charger_penalty=charger_penalty,
                        net_profit=best_net_profit,
                        item_url=item["url"],
                        checkout_url=item.get("checkout_url", item["url"]),
                        image_url=cover_url,
                        seller_city=f"Vinted ({brand or country_tag})",
                        is_local=False,
                        country_tag=country_tag,
                        shipping_label="📦 Punto Pack + Tasa",
                        price_drop_info=price_drop_info,
                        image_urls=photo_urls,
                        flash_message=flash_msg,
                        fraud_banner=fraud_eval.get("warning_banner", ""),
                        seller=item.get("seller"),
                        item_vec=item_vec,
                        listing_published_at=vinted_published_ts,
                        listing_age_text=upload_date,
                        evaluation=ev,
                        radar_id=radar_id,
                        owner=eval_owner,
                        result=alert_res,
                    )
                    if alert_res.get("status") == "notified_elsewhere":
                        _emit_pipeline("notify_duplicate")
                        continue
                    if alert_res.get("status") == "lost":  # transacción deshecha: evaluación devuelta a pendiente
                        _emit_pipeline("alert_lost")
                        continue
                    t["alert_end"] = time.perf_counter()
                    target_alerts += 1
                    ms_final = _emit_pipeline("alerted")
                    try:
                        conn.execute(
                            "UPDATE deals SET alert_context_json = json_set(COALESCE(NULLIF(alert_context_json,''),'{}'), "
                            "'$.pipeline_ms.ms_alert', ?) WHERE deal_id = ?",
                            (ms_final["ms_alert"], f"VIN_{item_id}"[:40]),
                        )
                        conn.commit()
                    except Exception:
                        pass

            if ev is not None:
                ev.close_if_open()
            print(f"[RADAR VINTED] {target.get('name', task.radar_id)} ('{q}'): {target_items_count} items ({target_new_count} nuevos)")

        observed = vinted.catalog_outcome in ("items", "empty")
        scheduler.done(task, yield_count=scheduler.yield_score(target_candidates, target_alerts) if observed else None)
        q_dur = round(time.time() - q_start, 3)
        _fresh_sorted = sorted(fresh_ages)
        log_metric(
            event="query_completed",
            service="vinted",
            platform="VINTED",
            radar_id=task.radar_id,
            query=q,
            tier=task.tier,
            catalog_outcome=vinted.catalog_outcome,
            http_status=vinted.catalog_http_status,
            duration_s=q_dur,
            items_fetched=target_items_count,
            items_new=target_new_count,
            items_evaluated=round_evaluated - eval_before,
            rate_per_s=round(bucket.rate, 3),
            candidates=target_candidates,
            alerts=target_alerts,
            interval_eff_s=round(task.effective_interval, 1),
            cost=round(task.cost, 2),
            yield_per_h=round(task.yield_rate * 3600.0, 3),
            fresh_new=len(_fresh_sorted),
            fresh_age_min_s=round(_fresh_sorted[0], 1) if _fresh_sorted else None,
            fresh_age_med_s=round(_fresh_sorted[len(_fresh_sorted) // 2], 1) if _fresh_sorted else None,
        )

        queries_in_round += 1
        cycle_size = max(1, len(scheduler.tasks))
        if queries_in_round >= cycle_size:
            if round_total_fetched > 0:
                parser_tracker.record_platform_success("VINTED", round_total_fetched, health_monitor)
            elif not warmup and targets:
                parser_tracker.record_platform_empty("VINTED", health_monitor, threshold=6, reason="0 anuncios en toda la ronda de Vinted")

            if warmup:
                print(f"[INFO] Warm-up Vinted completado ({count_platform_seen(conn, 'VINTED')} items). Escaneo activo.")
                warmup = False

            round_num += 1
            duration = round(time.time() - round_start, 1)
            reason = f"TokenBucket {bucket.rate:.2f} req/s ({'nocturno x' + str(int(scheduler.night_multiplier)) if scheduler.is_night_time() else 'diurno'})"

            log_metric(
                event="round_completed",
                service="vinted",
                platform="VINTED",
                round=round_num,
                duration_s=duration,
                items_new=round_new,
                items_evaluated=round_evaluated,
                interval_s=0,
                reason=reason
            )

            print(f"[VINTED] Ciclo #{round_num} ({queries_in_round} consultas) en {duration}s ({round_new} nuevos, {round_evaluated} IA). {reason}.\n")
            _svc.record_round(conn, "vinted-sniper", items=round_total_fetched, new=round_new,
                              evaluated=round_evaluated, duration_s=duration)
            round_start = time.time()
            round_new = 0
            round_evaluated = 0
            round_total_fetched = 0
            queries_in_round = 0


if __name__ == "__main__":
    main()
