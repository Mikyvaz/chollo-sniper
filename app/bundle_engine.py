# -*- coding: utf-8 -*-
"""Bundle Intelligence 6A (F2): núcleo determinista de lotes. Sin red, sin IA y sin dependencias nuevas.

La IA (o el propietario, o el texto) IDENTIFICA artículos; este módulo los normaliza, decide qué cuenta, los valora con
referencias contrastables y calcula las estrategias de venta. Ningún campo de un modelo fija precios ni decisiones.

Capas (cada una se puede usar por separado):
  1. Detección temprana (`detect_bundle`, `scanner_shadow`): ¿es un posible lote?, de qué tipo, si el texto basta o
     hacen falta fotos, y si cabe en las búsquedas actuales. Reutiliza `listing_classifier` (mismas reglas, sin
     duplicarlas). En el embudo solo escribe en `outcome_json.bundle` (modo sombra): no cambia ninguna decisión.
  2. Inventario estructurado (`BundleItem`, `Inventory`, `normalize_inventory`): esquema común para texto, visión de
     cualquier proveedor y datos del propietario, con estados confirmado / probable / desconocido / contradictorio y
     reglas contra la doble contabilización.
  3. Tasación individual (`PriceQuote`, `value_item`, `cex_quotes_from_db`): CeX efectivo y vale por separado, rango
     P2P con su tipo de evidencia (venta confirmada, anunciado, estimación), compatibilidad de categoría y variante.
     Solo datos locales (espejo CeX y caché de consultas): nunca consulta fuera.
  4. Motor económico (`compute_strategies`): A todo a CeX en efectivo, B particulares, C híbrida, D conservar parte;
     escenarios conservador, esperado y optimista.
  5. Persistencia (`ensure_schema`, `save_evaluation`, `load_evaluation`, `record_item_sale`): tablas aditivas
     `bundle_evaluations`, `bundle_items` y `bundle_item_sales`, sin tocar las existentes.

`evaluate_bundle_cex_bonus` (core_engine) sigue siendo el motor efectivo de las alertas hasta que este lo sustituya.
"""
import calendar
import hashlib
import json
import re
import time
from dataclasses import dataclass, field, asdict

import product_catalog as _pc
import catalog_intel as _ci
from text_rules import norm
from listing_classifier import (classify, radar_kind, _prepare, _LOT_WORD, _QUANTITY, _GAMES_PLURAL, _GAME_TITLE_RE,
                                _STRONG_CONSOLE, _ACCESSORY_RE, _PIRATE, _HEAD_LOT, _GAME_WORD, _starts_with_product,
                                _identity_tokens)

ENGINE_VERSION = "bundle-2026.12.18.1"

# Estados de conocimiento de un dato (identificación, inclusión, cantidad)
CONFIRMED, PROBABLE, UNKNOWN, CONTRADICTORY = "confirmed", "probable", "unknown", "contradictory"
EXCLUDED = "excluded"  # solo inclusión: visible o mencionado, pero NO entra en la venta
KNOWLEDGE = (CONFIRMED, PROBABLE, UNKNOWN, CONTRADICTORY)

# Cómo cuenta un artículo en la valoración
COUNTS_STANDALONE = "standalone"          # se valora y se puede vender por separado
COUNTS_IN_PARENT = "included_in_parent"   # ya forma parte de la ficha de otro artículo (dock de la Switch)
COUNTS_PACKAGING = "packaging_only"       # caja o manual sin el producto (caja vacía)
COUNTS_DUPLICATE = "duplicate"            # el mismo artículo visto otra vez (otra foto, otra mención)
COUNTS_EXCLUDED = "excluded"              # no incluido en la venta, o digital ligado a una cuenta
COUNTS = (COUNTS_STANDALONE, COUNTS_IN_PARENT, COUNTS_PACKAGING, COUNTS_DUPLICATE, COUNTS_EXCLUDED)

CATEGORIES = ("console", "game", "accessory", "packaging", "pc_component", "other")

# 6B.1: origen de cada dato de un artículo (`BundleItem.provenance`: campo -> lista de orígenes). Una afirmación del
# vendedor NO es una observación: solo el comprador (o el propietario) confirma físicamente.
OBSERVED = "observed"                # visto en una foto (por un modelo o una persona)
INFERRED = "inferred"                # deducido por un modelo sin evidencia directa (ni foto citada ni texto)
SELLER_CLAIM = "seller_claim"        # lo dice el título o la descripción del vendedor
BUYER_CONFIRMED = "buyer_confirmed"  # comprobado por el comprador o el propietario con el artículo en la mano
ORIGIN_UNKNOWN = "unknown"
ORIGINS = (OBSERVED, INFERRED, SELLER_CLAIM, BUYER_CONFIRMED, ORIGIN_UNKNOWN)

# ---------------------------------------------------------------------------------------------------------------
# Plataformas (fuente única; core_engine las importa para los extras de F0.1)
# ---------------------------------------------------------------------------------------------------------------
# Plataforma CeX (prefijo de la categoría, en minúsculas) por radar de consola.
RADAR_EXTRAS_PLATFORM = {
    "new_3ds_family": "3ds",
    "switch_oled": "switch",
    "switch_std_lite": "switch",
    "switch2_consoles": "switch 2",
    "ps_vita": "ps vita",
    "psp_consoles": "psp",
    "ps5_consoles_gta6": "ps5",
}
# Juegos que la consola lee de serie además de los suyos (la 3DS lee DS; la Switch 2, Switch).
EXTRAS_COMPATIBLE_PLATFORMS = {"3ds": ("3ds", "ds"), "switch 2": ("switch 2", "switch")}
# Accesorios que ya incluye la ficha CeX de la consola (no son un extra que se pueda revender aparte).
EXTRAS_INCLUDED_WITH_CONSOLE = {"switch": ("joy con", "dock"), "switch 2": ("joy con", "dock")}
# Plataformas: fuente única en product_catalog (6B.2), mismos nombres para core_engine y los tests.
PLATFORM_PATTERNS = _pc.PLATFORM_PATTERNS
_PLATFORM_RES = _pc._PLATFORM_RES
# Accesorios que van con la consola en la ficha CeX de «consola completa» (además de EXTRAS_INCLUDED_WITH_CONSOLE):
# cargador y cable de vídeo forman parte de una consola completa; la caja cambia el grado («Caja»/«Sin Caja»).
CONSOLE_COMPLETE_PARTS = {
    "switch": ("joy con", "dock", "cargador", "hdmi", "correas joy con", "grip joy con"),
    "switch 2": ("joy con", "dock", "cargador", "hdmi", "grip joy con"),
    "switch oled": ("joy con", "dock", "cargador", "hdmi", "grip joy con"),
    "switch lite": ("cargador",),
    "3ds": ("cargador", "stylus", "tarjetas ar"),
    "ds": ("cargador", "stylus"),
    "ps vita": ("cargador", "cable usb"),
    "psp": ("cargador", "bateria"),
    "game boy": (),
    "gba": ("cargador",),
    "ps5": ("mando", "dualsense", "cable hdmi", "hdmi", "cable alimentacion", "cargador"),
}


platforms_in = _pc.platforms_in



# ---------------------------------------------------------------------------------------------------------------
# 1. Detección temprana (pura, < 1 ms por anuncio)
# ---------------------------------------------------------------------------------------------------------------
LOT_TYPES = ("console_with_extras", "multi_console", "games_only", "pc_components", "accessories_lot",
             "description_extras", "generic_lot", "visual_extras")
# Cómo se puede identificar el contenido
EVIDENCE_MODES = ("text_enumerated",  # el texto nombra lo que se vende (identificable sin fotos)
                  "text_partial",     # el texto da cantidades o franquicias, pero no todos los artículos
                  "needs_photos",     # hay señal de lote y el texto no dice qué contiene: hacen falta fotos
                  "visual")           # ya hay identificaciones visuales (visión existente) que aportan artículos

_NUM_WORDS = {"un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
              "ocho": 8, "nueve": 9, "diez": 10, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6,
              "due": 2, "tre": 3, "quattro": 4, "cinque": 5, "sei": 6, "two": 2, "three": 3, "four": 4, "five": 5}
# \b delante: «ps5 juegos» o «i5 ssd» no son 5 juegos ni 5 discos
_NUM = r"\b(\d{1,3}|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + r")"
_PLAT_WORDS = r"(?:(?:nintendo|sony|psp|ds|3ds|2ds|switch|gba|gameboy|game boy|ps ?vita|vita|ps[1-5]|wii|gamecube)\s+){0,2}"
_COUNT_GAMES = re.compile(_NUM + r"\s+" + _PLAT_WORDS + r"(?:juegos|videojuegos|cartuchos|jeux|cartouches|giochi|"
                                 r"cartucce|games|jogos|"
                                 r"spiele|umds?|titulos)\b")
_COUNT_CONSOLES = re.compile(_NUM + r"\s+(?:consolas|consoles|consolle|konsolen)\b")
_COUNT_CONTROLLERS = re.compile(_NUM + r"\s+(?:mandos|manettes|controllers|joycons|controles)\b")
_GENERIC_LOT_TITLE = re.compile(
    r"^\W*(lote|lot|lots|lotto|pack|bundle|conjunto|coleccion|collection|collezione|mudanza|liquidacion|vaciado|"
    r"cosas|varios|surtido|retro)\b|\b(lote|lot|lotto|pack) (de |di )?(videojuegos|consolas|consoles|retro|nintendo|"
    r"playstation|sony|gaming|cosas|articulos|electronica)\b")
_PC_PART = re.compile(r"\b(cpu|procesador|processeur|processore|i[3579] ?\d{4,5}[a-z]*|ryzen ?\d ?\d{0,4}[a-z]*|"
                      r"placa base|placa madre|motherboard|carte mere|scheda madre|ram|ddr[345]|grafica|gpu|"
                      r"rtx ?\d{4}|gtx ?\d{3,4}|rx ?\d{3,4}|disipador|cooler|fuente|psu|ssd|nvme|hdd|disco duro|"
                      r"discos duros|torre|caja atx)\b")
_COUNT_PC_PARTS = re.compile(_NUM + r"\s+(?:x\s+)?(?:discos?(?: duros)?|hdds?|ssds?|modulos|memorias|graficas|gpus|"
                                     r"cpus|procesadores|placas)\b")
# Solo en cabeza o tras «lote/pack/de…» y con cifras de 2 a 9: «FC 27 Nintendo Switch» no son 27 consolas
_COUNT_PLATFORM = re.compile(r"(?:^\W*|\b(?:lote|lot|lots|lotto|pack|bundle|set|de|di|of)\s+)"
                             r"([2-9]|dos|tres|cuatro|cinco|deux|trois|quatre|due|tre|quattro|two|three|four)"
                             r"\s+(?:x\s+)?(?:nintendo |sony )?(?:switch(?: lite| oled)?|new 3ds|3ds|2ds|ds lite|dsi|"
                             r"psp|ps ?vita|game ?boy(?: advance| color| micro)?|gba)\b")
_MERCH_EXTRA = re.compile(r"\b(tazos?|colgantes?|mcdonald\w*|happy meal|llaveros?|chapas|pegatinas|stickers|"
                          r"figuras?|figurines?|peluches?|cartas?|cards|tcg|booster|sobres?|re ?ment)\b")
_ACCESSORY_HEAD = re.compile(r"^\W*(?:\d+\s+)?(?:mandos?|controller|controllers|adaptador|adapter|cable|fundas?|"
                             r"joycons?|dock|cargador|bolsa|estuche)\b")
# Consolas clónicas con emuladores (se anuncian con «15 consoles», «10000 juegos»): no son lotes ni originales
_EMULATOR = re.compile(r"\b(r36s|r35s|r36h|k36|rg ?35xx\w*|rg ?40xx\w*|rg ?405\w*|anbernic|powkiddy|miyoo|trimui|"
                       r"data ?frog|sup game ?box|game ?stick|retro ?box|retroid|x7 plus|m8 game stick|"
                       r"\d{4,5} (?:juegos|games|jeux|giochi))\b")
_MULTICART = re.compile(r"\b(\d{2,4} ?(?:en|in|em) ?1|\d{2,4} juegos en 1|multi ?juegos?|multi ?games?|multicart|"
                        r"\d{3,4} (?:juegos|games|jeux))\b")
_DIGITAL = re.compile(r"\b(digital(?:es)?|codigo de descarga|codigos?|code|descarga|descargados?|instalados?|"
                      r"en la cuenta|cuenta nintendo|account|eshop|psn|dematerialise\w*|preinstalad\w*|"
                      r"scaricat\w*)\b")
_NOT_INCLUDED = re.compile(r"\b(no (?:se )?incluyen?|no (?:van |esta(?:n)? )?incluid[oa]s?|no entra(?:n)?|"
                           r"no se vende(?:n)?|no esta(?:n)? "
                           r"a la venta|se venden? aparte|por separado|non inclus\w*|non compris\w*|pas inclus\w*|"
                           r"non inclus[oa]|not included|vendus? separement|vendut[oi] a parte)\b")
_MORE_GAMES = re.compile(r"\b(varios|otros|mas|demas|algunos) (?:juegos|games|jeux|giochi|cartuchos)\b")
_LISTING_EMPTY = re.compile(r"\b(caja vacia|cajas vacias|solo (?:la )?caja|sin (?:el )?cartucho|sin (?:el )?disco|"
                            r"sin (?:el )?umd)\b")
_BOX_WORD = re.compile(r"\b(caja|cajas|box|estuche|caratula|boite|scatola)\b")
_EMPTY_CASE = re.compile(r"\b(caja vacia|cajas vacias|solo (?:la )?caja|solo caratula|caratula sin juego|"
                         r"boite vide|scatola vuota|empty (?:box|case)|sin cartucho|sin juego|sin disco)\b")


# Accesorios que por sí solos hacen lote (se revenden aparte). Dock, cargador, cable, caja o funda NO: van con la
# consola o valen poco; «Nintendo Switch con dock y caja» es una consola completa, no un lote.
_VALUE_ACC = re.compile(r"\b(mandos?|manettes?|controllers?|controles|pro controller|dualsense|dualshock|amiibos?|"
                        r"volante|gamepad|tarjeta de memoria|memory stick|micro ?sd|ring fit|labo)\b")


def _prep_keep(text):
    """norm() conservando los cortes de cláusula (. ; : salto de línea) y convirtiendo viñetas en cortes."""
    t = norm(text or "")
    t = re.sub(r"\b[jy]oy[\s\-]?cons?\b", "joycon", t)
    t = re.sub(r"(^|\n)\s*[-•*·]\s*", "\n", t)
    t = re.sub(r"[!?]+", ".", t)
    t = re.sub(r"[_/|–—()\[\]\"“”«»,]+", " ", t)
    return re.sub(r"[ \t]+", " ", t)


def _count(rx, t):
    """Mayor cantidad explícita del patrón en el texto («5 juegos», «dos consolas»), o 0."""
    best = 0
    for m in rx.finditer(t):
        g = m.group(1)
        n = int(g) if g.isdigit() else _NUM_WORDS.get(g, 0)
        if 0 < n < 500:
            best = max(best, n)
    return best


def _count_platform_units(t):
    """«Lot de 2 Nintendo Switch», «3 PSP»: unidades de consola nombradas por la plataforma (sin «consolas»)."""
    return _count(_COUNT_PLATFORM, t)


@dataclass(frozen=True)
class BundleSignal:
    is_candidate: bool
    lot_type: str = ""
    evidence_mode: str = ""
    signals: tuple = ()
    est_items: int = 0                 # artículos respaldados por el texto (cantidades o nombres); 0 = sin cifra
    named_items: tuple = ()            # franquicias o títulos nombrados
    platforms: tuple = ()
    clf: dict = None                   # veredicto del clasificador (las mismas reglas que el embudo)
    engine_version: str = ENGINE_VERSION

    def as_dict(self, compact=False):
        d = {"v": self.engine_version, "cand": self.is_candidate, "type": self.lot_type, "mode": self.evidence_mode,
             "n": self.est_items, "plat": list(self.platforms)[:4], "sig": [list(s) for s in self.signals][:8]}
        if not compact:
            d["named"] = list(self.named_items)[:10]
            d["clf"] = self.clf
        return d


def detect_bundle(title, description="", target=None, visual_queries=None, clf=None) -> BundleSignal:
    """¿Es un posible lote? Puro y determinista. No descarta nada: solo describe.

    - No supone que haya una consola: lotes de juegos, varias consolas, componentes, títulos genéricos.
    - Accesorios, juegos o cajas en el título NO lo descartan: son, precisamente, señales de lote.
    - Distingue lo identificable por texto (`text_enumerated`/`text_partial`) de lo que exige fotos (`needs_photos`).
    - `visual_queries`: artículos que ya identificó una visión existente (p. ej. `bundled_games_queries`)."""
    t = _prepare(title or "")
    d = _prepare(description or "")[:2000]
    target = target if isinstance(target, dict) else {}
    kind = radar_kind(target)
    cls = clf if clf is not None else classify(title or "", description or "", target)
    cls_d = cls.as_dict() if hasattr(cls, "as_dict") else (cls or {})
    sig = []

    plat_t, plat_d = platforms_in(t), platforms_in(d)
    games_t = list(dict.fromkeys(m.group(0).strip() for m in _GAME_TITLE_RE.finditer(t)))
    games_d = [g for g in dict.fromkeys(m.group(0).strip() for m in _GAME_TITLE_RE.finditer(d)) if g not in games_t]
    n_games = max(_count(_COUNT_GAMES, t), _count(_COUNT_GAMES, d))
    n_consoles = max(_count(_COUNT_CONSOLES, t), _count(_COUNT_CONSOLES, d))
    n_ctrl = max(_count(_COUNT_CONTROLLERS, t), _count(_COUNT_CONTROLLERS, d))
    games_plural = bool(_GAMES_PLURAL.search(t))
    game_word = bool(_GAME_WORD.search(t))
    # Consola en el título: la palabra o un código de modelo, o (radar de consola) el título EMPIEZA por el producto
    # («Nintendo Switch Azul y Roja», «Switch + 3 juegos»); «Chicory … Nintendo Switch» no (patrón de juego suelto).
    lot_word = bool(_LOT_WORD.search(_HEAD_LOT.sub("", t))) or bool(_HEAD_LOT.match(t))
    qty_t = bool(_COUNT_GAMES.search(t) or _COUNT_CONSOLES.search(t) or _COUNT_CONTROLLERS.search(t))
    # «NINTENDO SWITCH XENOBLADE 3», «Psvita juego Call of Duty»: empiezan por la plataforma y son un juego suelto.
    # Sin la palabra «consola» ni un código de modelo, la plataforma en cabeza solo cuenta como consola si no hay
    # juego nombrado o si hay conector o cantidad («Switch + Mario Kart», «Switch con 3 juegos»).
    console_t = bool(_STRONG_CONSOLE.search(t)) or (
        kind == "console" and _starts_with_product(t, _identity_tokens(target), kind)
        and not (games_plural and (_HEAD_LOT.match(t) or re.match(r"^\W*\d+\s", t)))  # «13 PSP Games Bundle»
        and (not (game_word or games_t) or lot_word or qty_t)) or (
        kind == "console" and cls_d.get("action") == "advance" and cls_d.get("kind") == "main_product")
    games_t_all = [m.group(0) for m in _GAME_TITLE_RE.finditer(t)]
    merch = bool(_MERCH_EXTRA.search(t)) and not (game_word or games_plural)
    console_d = bool(_STRONG_CONSOLE.search(d))
    if _EMULATOR.search(t):  # consolas clónicas con emuladores («R36S 15 consoles»): ni lote ni consola original
        return BundleSignal(False, signals=(("title", "clonica:" + _EMULATOR.search(t).group(0)),), clf=cls_d,
                            platforms=tuple(plat_t))
    accs_t = list(dict.fromkeys(m.group(1) for m in _ACCESSORY_RE.finditer(t)))
    value_acc_t = bool(_VALUE_ACC.search(t))
    d_keep = _prep_keep(description or "")[:2000]
    generic = bool(_GENERIC_LOT_TITLE.search(t))
    multicart = bool(_MULTICART.search(t) or _MULTICART.search(d))
    visual = [str(q).strip() for q in (visual_queries or []) if str(q).strip()]

    if n_games:
        sig.append(("count", f"juegos:{n_games}"))
    if n_consoles:
        sig.append(("count", f"consolas:{n_consoles}"))
    if n_ctrl:
        sig.append(("count", f"mandos:{n_ctrl}"))
    if games_t:
        sig.append(("title", "juegos:" + ",".join(games_t[:3])))
    if games_d:
        sig.append(("description", "juegos:" + ",".join(games_d[:3])))
    if lot_word:
        sig.append(("title", "conector"))
    if generic:
        sig.append(("title", "titulo_generico"))
    if multicart:
        sig.append(("text", "multicartucho"))
    if visual:
        sig.append(("visual", f"articulos:{len(visual)}"))
    distinct_plats = [p for p in plat_t if not any(p in EXTRAS_COMPATIBLE_PLATFORMS.get(q, ()) and p != q
                                                   for q in plat_t)]

    n_consoles = max(n_consoles, _count_platform_units(t) if not (game_word or games_t) else 0)
    parts = list(dict.fromkeys(m.group(1) for m in _PC_PART.finditer(t)))
    n_parts = _count(_COUNT_PC_PARTS, t)
    lot_type = ""
    if n_consoles >= 2 or (len(distinct_plats) >= 2 and console_t and not games_plural
                           and not _ACCESSORY_HEAD.match(t)):
        lot_type = "multi_console"
    elif parts and (len(parts) >= 2 or n_parts >= 2) and (lot_word or n_parts >= 2) \
            and kind in ("pc_component", "other"):
        # Las especificaciones de un equipo («Mac Mini i5, SSD, 8 GB RAM») no son un lote: hace falta conector o cifra
        lot_type = "pc_components"
        sig.append(("title", "componentes:" + ",".join(parts[:4])))
    if merch and not lot_type:  # merchandising (tazos, figuras, cartas): fuera del alcance de los lotes de juegos
        return BundleSignal(False, signals=(("title", "merchandising"),), clf=cls_d, platforms=tuple(plat_t))
    if not lot_type:
        extras_t = bool(games_t or _count(_COUNT_GAMES, t) or games_plural or game_word or _count(_COUNT_CONTROLLERS, t)
                        or value_acc_t or multicart)
        if console_t and extras_t:
            lot_type = "console_with_extras"
        elif (games_plural or n_games >= 2 or len(games_t) >= 2 or (multicart and not console_t)) \
                and not console_t:
            lot_type = "games_only"
        elif kind == "game" and (lot_word or qty_t) and not console_t \
                and (game_word or len(games_t_all) >= 2) and cls_d.get("kind") not in ("merch", "wanted_ad", "pirate"):
            lot_type = "games_only"
        elif not console_t and (len(set(m.group(1) for m in _VALUE_ACC.finditer(t))) >= 2 and lot_word
                                or _count(_COUNT_CONTROLLERS, t) >= 2):
            lot_type = "accessories_lot"
        elif (console_t or console_d) and (games_d or _COUNT_GAMES.search(d) or _COUNT_CONTROLLERS.search(d)
                                           or _desc_includes_games(d_keep) or _MULTICART.search(d)):
            lot_type = "description_extras"
        elif generic:
            lot_type = "generic_lot"
        elif cls_d.get("kind") == "games_lot" and (game_word or games_plural or len(games_t_all) >= 2):
            lot_type = "games_only"
    if not lot_type and visual:
        lot_type = "visual_extras"
    if not lot_type:
        return BundleSignal(False, clf=cls_d, platforms=tuple(plat_t or plat_d))

    named = tuple(dict.fromkeys(games_t + games_d + visual))
    if lot_type == "multi_console":
        sig.append(("title", "plataformas:" + ",".join(distinct_plats[:4])))
        est = max(n_consoles, len(distinct_plats)) + n_games + len(games_t)
    elif lot_type == "pc_components":
        est = max(len(parts), n_parts)
    else:
        games_n = max(n_games, max(len(games_t), len(games_t_all)) + len(games_d), 1 if (multicart or _desc_includes_games(d_keep)) else 0)
        est = (1 if console_t or console_d else 0) + games_n + n_ctrl
    est = max(est, len(visual) + (1 if console_t else 0)) if visual else est

    if visual:
        mode = "visual"
    elif named and (not n_games or len(games_t) + len(games_d) >= n_games):
        mode = "text_enumerated"
    elif n_games or n_consoles or named or multicart or len(distinct_plats) >= 2 or lot_type == "pc_components":
        mode = "text_partial"
    else:
        mode = "needs_photos"
    return BundleSignal(True, lot_type, mode, tuple(sig), est, named, tuple(plat_t or plat_d), cls_d)


_GAME_NOUNS = r"(juegos?|videojuegos?|cartuchos?|jeux?|giochi|gioco|games?|umds?)"
_DESC_GAMES_BEFORE = re.compile(r"\b(incluye|incluyo|incluido|incluida|con|viene con|regalo|regalo de|de regalo|mas|"
                                r"avec|inclus|insieme a|with|includes|junto (?:con|a)|y)\b[^.;:\n]{0,30}\b"
                                + _GAME_NOUNS + r"\b")
_DESC_GAMES_AFTER = re.compile(r"\b" + _GAME_NOUNS + r"\b(?:\s+\w+){0,3}?\s+(incluid[oa]s?|inclus[ea]?s?|incluso|"
                               r"inclusa|included|de regalo|regalad[oa]s?|offert[se]?)\b")


def _desc_includes_games(d):
    """¿Afirma el texto (con cortes de cláusula, `_prep_keep`) que se incluyen juegos? Sin negación en la cláusula."""
    for rx in (_DESC_GAMES_BEFORE, _DESC_GAMES_AFTER):
        for m in rx.finditer(d or ""):
            clause = _clause_around(d, m.start(), m.end())
            if not _NOT_INCLUDED.search(clause) and not re.search(r"\b(sin|no|ni|sans|senza|without)\s+(\w+\s+)?"
                                                                  + _GAME_NOUNS, clause) \
                    and not _DIGITAL.search(clause):
                return True
    return False


# ---------------------------------------------------------------------------------------------------------------
# Política de topes de lote (diseñada, NO activa) y alcance de las búsquedas actuales
# ---------------------------------------------------------------------------------------------------------------
POLICY_DEFAULTS = {
    "shadow": True,           # detector en sombra en el embudo: solo escribe outcome_json.bundle
    "caps_enabled": False,    # topes propios de lote: DISEÑADOS, NO ACTIVOS (requiere aprobación y búsquedas 6C)
    "cap_multiplier": 2.5,    # tope de lote = tope individual × multiplicador, si el radar no fija el suyo
    "cap_abs_max": 400.0,     # techo absoluto de un lote, en EUR
    "radar_caps": {},         # {"switch_std_lite": 160}: tope de lote por radar (lo fija el propietario)
    "min_items": 2,           # un lote necesita al menos 2 artículos respaldados para usar su tope
    "lot_types": ["console_with_extras", "multi_console", "games_only", "description_extras", "visual_extras"],
    "vision_adapter": False,  # 6C.1: inventario visual v2 en sombra tras la Puerta 2 (bundle_shadow)
    "catalog_queue": False,   # 6C.2: los artículos sin ficha CeX de esos lotes entran en catalog_queue
}


def policy(config):
    raw = (config or {}).get("bundles") if isinstance(config, dict) else None
    p = json.loads(json.dumps(POLICY_DEFAULTS))
    if isinstance(raw, dict):
        for k in POLICY_DEFAULTS:
            if k in raw:
                p[k] = raw[k]
    return p


def individual_cap(target):
    t = target if isinstance(target, dict) else {}
    try:
        return float(t.get("direct_buy_max_price") or t.get("max_price") or 0) or None
    except (TypeError, ValueError):
        return None


def bundle_cap(target, pol=None):
    """Tope de lote que aplicaría la política (independiente de los topes individuales). No se aplica en 6A."""
    pol = pol or POLICY_DEFAULTS
    rid = str((target or {}).get("id") or "")
    if rid in (pol.get("radar_caps") or {}):
        return float(pol["radar_caps"][rid])
    base = individual_cap(target)
    if not base:
        return None
    return round(min(base * float(pol.get("cap_multiplier") or 1.0), float(pol.get("cap_abs_max") or 1e9)), 2)


def capture_window(price, target, pol=None):
    """Dónde cae el precio respecto a los topes: dentro del individual, solo dentro del de lote, o por encima."""
    ind, cap = individual_cap(target), bundle_cap(target, pol)
    if price is None or ind is None:
        return "unknown"
    p = float(price)
    if p <= ind:
        return "within_individual_cap"
    if cap and p <= cap:
        return "bundle_cap_only"
    return "above_bundle_cap"


_QUERY_CONSOLE_WORD = re.compile(r"\b(consola|console|consolle)\b")


def search_coverage(target, pol=None):
    """Qué lotes alcanzan las búsquedas actuales del radar (6A, sin peticiones) y cuáles exigen búsquedas propias (6C).

    Las búsquedas de Wallapop y Vinted piden como precio máximo el tope del radar (`max_price`, sin la ampliación
    de ofertas si `offer_sniping` es false): un lote por encima NO llega nunca al embudo. Una consulta con «consola»
    no devuelve lotes que no la nombren (solo juegos, títulos genéricos)."""
    from antiban import _extract_queries_for_platform  # mismas consultas que el planificador (import diferido)
    t = target if isinstance(target, dict) else {}
    kind = radar_kind(t)
    scan_max = individual_cap(t)
    try:
        scan_max = float(t.get("max_price") or scan_max or 0) or None
    except (TypeError, ValueError):
        pass
    cap = bundle_cap(t, pol)
    per_platform = {}
    for plat in [str(p).lower() for p in (t.get("platforms") or ["wallapop"])]:
        qs = _extract_queries_for_platform(t, plat)
        qn = [norm(q) for q in qs]
        console_only = bool(qn) and all(_QUERY_CONSOLE_WORD.search(q) for q in qn)
        cur = "current_if_price_le_scan_max"
        per_platform[plat] = {
            "queries": qs[:6], "console_word_in_all_queries": console_only,
            "reach": {
                "console_with_extras": cur, "description_extras": cur, "multi_console": cur,
                # «consola nintendo switch» no devuelve «lote juegos switch»; «nintendo switch» sí puede
                "games_only": "needs_6c_queries" if kind == "console" and console_only else cur,
                "generic_lot": "needs_6c_queries",   # «lote retro», «cosas de videojuegos»: no nombran el radar
            },
        }
    return {"radar_id": t.get("id"), "kind": kind, "scan_max": scan_max, "bundle_cap": cap,
            "price_gap_needs_6c": bool(cap and scan_max and cap > scan_max), "platforms": per_platform}


_shadow_error_logged = False


def scanner_shadow(title, description, price, target, config, visual_queries=None, clf=None):
    """Punto de entrada de los escáneres (modo sombra), ANTES de los filtros y topes individuales. Nunca lanza y
    nunca decide: devuelve el registro compacto para `outcome_json.bundle` o None (no es lote, sombra apagada o error).
    Solo usa el título, la descripción y el precio que ya tiene el escáner: cero peticiones y cero IA."""
    global _shadow_error_logged
    try:
        pol = policy(config)
        if not pol.get("shadow"):
            return None
        s = detect_bundle(title, description, target, visual_queries=visual_queries, clf=clf)
        if not s.is_candidate:
            return None
        rec = s.as_dict(compact=True)
        rec["win"] = capture_window(price, target, pol)
        return rec
    except Exception as e:  # la sombra nunca rompe el embudo
        if not _shadow_error_logged:
            _shadow_error_logged = True
            print(f"[LOTES] error en la sombra ({type(e).__name__}: {e}); se sigue sin ella")
        return None


# ---------------------------------------------------------------------------------------------------------------
# 2. Inventario estructurado
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Evidence:
    source: str          # title | description | photo:<n> | vision:<proveedor> | owner | cex | catalog
    kind: str            # text | visual | owner | catalog
    excerpt: str = ""
    asserts: str = ""    # qué afirma: present | included | excluded | quantity:<n> | digital | empty | counterfeit


@dataclass
class BundleItem:
    category: str                      # console | game | accessory | packaging | pc_component | other
    product: str                       # nombre normalizable («Nintendo Switch», «Super Mario Party»)
    platform: str = None               # prefijo CeX de la plataforma («switch», «3ds», «psp»…)
    variant: str = None                # «V1», «V2», «OLED», «XL», color…
    edition: str = None
    region: str = None
    quantity: int = 1
    quantity_status: str = PROBABLE
    condition: str = None              # estado aparente (texto libre corto)
    authenticity: str = UNKNOWN        # original | suspect | counterfeit | unknown
    packaging: dict = field(default_factory=dict)   # {"box": True/False/None, "manual": …, "empty_box": bool}
    accessories: list = field(default_factory=list)  # partes que acompañan al artículo
    evidence: list = field(default_factory=list)
    identification: str = PROBABLE
    inclusion: str = PROBABLE
    uncertainty: list = field(default_factory=list)  # notas de lo que falta o choca
    catalog_ref: dict = None           # {"source": "cex_mirror", "box_id":…, "box_name":…, "category":…}
    relations: list = field(default_factory=list)    # [{"type": included_in|duplicate_of|packaging_of, "item": uid}]
    digital: bool = False
    counts_as: str = COUNTS_STANDALONE
    uid: str = ""
    attributes: dict = field(default_factory=dict)   # {"color": "neon", "storage": "32gb"}: afinan la ficha CeX
    provenance: dict = field(default_factory=dict)   # 6B.1: {"identification": ["observed", "seller_claim"], …}

    def key(self):
        """Clave de identidad (sin cantidad ni evidencia): dos menciones con la misma clave son el mismo artículo."""
        return "|".join((self.category, self.platform or "", _norm_name(self.product), norm(self.variant or "").strip(),
                         norm(self.edition or "").strip()))

    def to_dict(self):
        d = asdict(self)
        d["evidence"] = [asdict(e) if isinstance(e, Evidence) else e for e in self.evidence]
        return d


def _norm_name(s):
    t = norm(s or "")
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _uid(listing_ref, key, ordinal):
    return hashlib.sha1(f"{listing_ref}|{key}|{ordinal}".encode("utf-8")).hexdigest()[:12]


@dataclass
class Inventory:
    listing_ref: str                   # «WALLAPOP:p618x15vm7z5»
    items: list = field(default_factory=list)
    claims: list = field(default_factory=list)   # cantidades afirmadas sin artículos identificados (sin inventar)
    complete: bool = False             # True solo si no queda nada afirmado sin identificar
    sources: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def to_dict(self):
        return {"listing_ref": self.listing_ref, "items": [i.to_dict() for i in self.items], "claims": self.claims,
                "complete": self.complete, "sources": self.sources, "notes": self.notes}



_COLORS = (("neon", r"\bneon\b|\bazul(?:es)? y rojo|\brojo y azul|\bbleu et rouge|\brouge et bleu|\bblu e rosso|"
                     r"\brosso e blu|\bred (?:and|&) blue|\bblue (?:and|&) red"),
           ("gris", r"\bgris\b|\bgrey\b|\bgray\b|\bgrigio\b"), ("blanco", r"\bblanc[oa]s?\b|\bwhite\b|\bblanche?\b|\bbianc[oa]\b"),
           ("negro", r"\bnegr[oa]s?\b|\bblack\b|\bnoire?\b|\bner[oa]\b"), ("turquesa", r"\bturquesa\b|\bturquoise\b"),
           ("coral", r"\bcoral\b|\bcorail\b"), ("amarillo", r"\bamarill[oa]\b|\byellow\b|\bjaune\b"),
           ("azul", r"\bazul\b|\bblue\b|\bbleu\b"), ("rojo", r"\broj[oa]\b|\bred\b|\brouge\b"),
           ("rosa", r"\brosa\b|\bpink\b|\brose\b"), ("plata", r"\bplata\b|\bsilver\b|\bargent\b"))


def colors_in(text):
    t = norm(text or "")
    return [c for c, rx in _COLORS if re.search(rx, t)]


def console_color(text):
    """Color principal de la consola según el texto («Joy-Con azul y rojo» → neon), o None."""
    cs = colors_in(text)
    return cs[0] if cs else None


def console_variant(platform, text):
    """Variante canónica de la consola (OLED, Lite, V1, V2, New 3DS XL, 3000…) o None: `product_catalog`."""
    return _pc.console_variant(platform, text)


def _ev(source, kind, excerpt="", asserts="present"):
    return Evidence(source, kind, str(excerpt or "")[:120], asserts)


def inventory_from_text(listing_ref, title, description="", target=None):
    """Lo que el TEXTO respalda, sin inventar: consola (si hay señal fuerte o el radar es de consola y el título la
    nombra), juegos por franquicia (identificación probable: la edición exacta no consta), accesorios nombrados y
    cantidades afirmadas sin nombre como `claims`. La inclusión se marca `excluded` si va en una cláusula de «no
    incluye» y `confirmed` si el texto la afirma como parte de la venta."""
    inv = Inventory(listing_ref, sources=["text"])
    t, d = _prepare(title or ""), _prep_keep(description or "")[:2000]
    full = f"{t} .\n{d}"
    target = target if isinstance(target, dict) else {}
    kind = radar_kind(target)
    plats = platforms_in(full)
    rid = str(target.get("id") or "")
    main_plat = RADAR_EXTRAS_PLATFORM.get(rid) or (plats[0] if plats else None)

    cls = classify(title or "", description or "", target)
    if cls.kind in ("main_product", "lot") and kind == "console" or _STRONG_CONSOLE.search(t):
        n_cons = max(1, _count(_COUNT_CONSOLES, full))
        if n_cons >= 2 and len(plats) >= 2:
            for p in plats[:n_cons]:
                inv.items.append(BundleItem("console", _console_name(p), platform=p,
                                            variant=console_variant(p, full), quantity=1, quantity_status=PROBABLE,
                                            evidence=[_ev("title", "text", t[:80])], identification=PROBABLE,
                                            inclusion=CONFIRMED))
        else:
            src = "title" if _STRONG_CONSOLE.search(t) or main_plat in platforms_in(t) else "description"
            inv.items.append(BundleItem("console", _console_name(main_plat), platform=main_plat,
                                        variant=console_variant(main_plat, full), quantity=n_cons,
                                        quantity_status=CONFIRMED if n_cons > 1 else PROBABLE,
                                        evidence=[_ev(src, "text", t[:80])],
                                        identification=CONFIRMED if main_plat else UNKNOWN, inclusion=CONFIRMED))
        col = console_color(full)
        if col and len(inv.items) == 1:
            inv.items[-1].attributes["color"] = col
        if re.search(r"\b(caja original|con caja|con su caja|incluye caja|en caja|boite|scatola|box)\b", full) and \
                not re.search(r"\bsin (la )?caja\b", full):
            inv.items[-1].packaging["box"] = True
            inv.items[-1].evidence.append(_ev("description", "text", "caja", "included"))
        elif re.search(r"\bsin (la )?caja\b", full):
            inv.items[-1].packaging["box"] = False

    # 6B.2: títulos canónicos completos («Pokémon Esmeralda», «Mario Kart 7») por cláusula, con la plataforma del
    # anuncio (o las que lee su consola). Sin plataforma conocida no se identifica ningún título.
    plats_ok = {p for p in [main_plat] + list(plats) + list(EXTRAS_COMPATIBLE_PLATFORMS.get(main_plat or "", ()))
                if p}
    canon_cov = {}  # cláusula -> textos de los títulos canónicos encontrados en ella
    pos = 0
    for clause in re.split(r"[.;:\n]+", full):
        start = full.find(clause, pos)
        pos = max(pos, start + len(clause)) if start >= 0 else pos
        if not clause.strip() or not plats_ok:
            continue
        cl_plats = [p for p in platforms_in(clause) if p in plats_ok]
        ct = _pc._strip_platform_words(_pc._canon(clause))
        for gid, _s, _e in _pc.find_titles(clause):
            g = _pc.GAME_BY_ID[gid]
            if g.platform not in plats_ok or (cl_plats and g.platform not in cl_plats
                                              and not any(g.platform in EXTRAS_COMPATIBLE_PLATFORMS.get(p, ())
                                                          for p in cl_plats)):
                continue
            src = "title" if 0 <= start < len(t) else "description"
            inc = EXCLUDED if _NOT_INCLUDED.search(clause) else CONFIRMED
            it = BundleItem("game", g.display, platform=g.platform,
                            evidence=[_ev(src, "text", clause.strip(), "excluded" if inc == EXCLUDED else "included")],
                            identification=PROBABLE, inclusion=inc, attributes={"canonical_id": gid})
            _text_flags(it, src, clause)
            inv.items.append(it)
            canon_cov.setdefault(clause.strip(), []).append(ct[_s:_e])
    for m in _GAME_TITLE_RE.finditer(full):
        name = m.group(0).strip()
        if name in ("blister", "remastered", "trilogy") or name.startswith(("para ", "pour ", "per ", "for ")):
            continue
        src = "title" if m.start() < len(t) else "description"
        clause = _clause_around(full, m.start(), m.end())
        fr = _pc.franchise_of(name)
        tok = _pc._canon(name)
        if any(tok and tok in cov for cov in canon_cov.get(clause.strip(), ())):
            continue  # la franquicia ya está cubierta por un título concreto de la misma cláusula
        inc = EXCLUDED if _NOT_INCLUDED.search(clause) else CONFIRMED
        unc = ["titulo_exacto_pendiente"]
        if fr and _pc.identify(name, "game")["franchise_only"]:
            unc.append(f"solo_franquicia:{fr}")
        it = BundleItem("game", name.title(), platform=_platform_near(full, m.start(), m.end(), main_plat),
                        evidence=[_ev(src, "text", clause, "excluded" if inc == EXCLUDED else "included")],
                        identification=PROBABLE, inclusion=inc, uncertainty=unc)
        _text_flags(it, src, clause)
        inv.items.append(it)

    # «Solo la caja», «sin cartucho» en otra frase: el juego nombrado junto a «caja» es una caja vacía
    if _LISTING_EMPTY.search(full):
        for it in inv.items:
            if it.category == "game" and not it.packaging.get("empty_box") and \
                    any(_BOX_WORD.search(_pc._canon(e.excerpt)) for e in it.evidence):
                it.packaging["empty_box"] = True
                it.evidence.append(_ev("text", "text", _LISTING_EMPTY.search(full).group(0), "empty"))

    mc = _MULTICART.search(full)
    if mc:
        inv.items.append(BundleItem("game", "Multicartucho " + mc.group(1), platform=main_plat,
                                    evidence=[_ev("text", "text", mc.group(0), "present")], identification=PROBABLE,
                                    inclusion=CONFIRMED, authenticity="suspect",
                                    uncertainty=["multicartucho: un solo artículo, no cientos de juegos revendibles"]))

    _collapse_mentions(inv)
    _absorb_franchise_mentions(inv)
    n_games = _count(_COUNT_GAMES, full)
    named_games = len([i for i in inv.items if i.category == "game" and i.inclusion != EXCLUDED])
    games_excluded = any(_NOT_INCLUDED.search(c) and re.search(r"\b" + _GAME_NOUNS + r"\b", c)
                         for c in re.split(r"[.;:\n]+", d))
    if n_games and games_excluded:
        inv.claims.append({"category": "game", "claimed": n_games, "identified": named_games, "source": "text",
                           "status": CONTRADICTORY,
                           "note": "el título afirma juegos y la descripción dice que no se incluyen"})
    elif n_games > named_games:
        inv.claims.append({"category": "game", "claimed": n_games, "identified": named_games,
                           "source": "text", "note": "cantidad afirmada sin títulos: hacen falta fotos o lista"})
    elif named_games and _MORE_GAMES.search(full):
        inv.claims.append({"category": "game", "claimed": None, "identified": named_games, "source": "text",
                           "note": "más juegos sin identificar («varios/otros juegos»)"})
    elif not n_games and not named_games and (_desc_includes_games(d) or _GAMES_PLURAL.search(t)
                                               or (_GAME_WORD.search(t) and _LOT_WORD.search(t))):
        inv.claims.append({"category": "game", "claimed": None, "identified": 0,
                           "source": "description" if _desc_includes_games(d) else "title",
                           "note": "el anuncio dice que incluye juego(s) sin decir cuáles ni cuántos"})
    if re.search(r"\b(accesorios|accessoires|accessori|accessories|extras)\b", full) and \
            not any(i.category == "accessory" for i in inv.items):
        inv.claims.append({"category": "accessory", "claimed": None, "identified": 0, "source": "text",
                           "note": "accesorios sin especificar"})
    n_ctrl = _count(_COUNT_CONTROLLERS, full)
    if n_ctrl:
        inv.claims.append({"category": "accessory", "claimed": n_ctrl, "identified": 0, "source": "text",
                           "note": "mandos afirmados: tipo y originalidad pendientes"})
    inv.complete = not inv.claims and bool(inv.items)
    for it in inv.items:  # todo lo que sale del texto es lo que dice el vendedor
        for f in ("identification", "inclusion", "quantity"):
            add_origin(it, f, SELLER_CLAIM)
    return inv


def add_origin(item, fld, origin):
    """Anota el origen de un dato del artículo (sin duplicar). Origen desconocido no se anota si ya hay otro."""
    if origin not in ORIGINS:
        origin = ORIGIN_UNKNOWN
    lst = item.provenance.setdefault(fld, [])
    if origin not in lst:
        lst.append(origin)
    if len(lst) > 1 and ORIGIN_UNKNOWN in lst:
        lst.remove(ORIGIN_UNKNOWN)


def origins(item, fld):
    return set((item.provenance or {}).get(fld) or ())


def _merge_provenance(dst, src):
    for f, lst in (src.provenance or {}).items():
        for o in lst or ():
            add_origin(dst, f, o)


def _corroborated(item):
    """Identificación confirmada por fuentes independientes: el comprador, o una foto Y el vendedor (sin título
    incompleto ni duda declarada). Una sola fuente (solo el texto, solo un modelo) queda en probable."""
    o = origins(item, "identification")
    if BUYER_CONFIRMED in o:
        return True
    return {OBSERVED, SELLER_CLAIM} <= o and "titulo_exacto_pendiente" not in item.uncertainty \
        and not any(str(u).startswith("solo_franquicia") for u in item.uncertainty)


def _text_flags(it, src, clause):
    """Señales de la cláusula del texto sobre un juego: digital, caja vacía, reproducción."""
    if _DIGITAL.search(clause):
        it.digital = True
        it.evidence.append(_ev(src, "text", clause, "digital"))
    if _EMPTY_CASE.search(clause):
        it.packaging["empty_box"] = True
        it.evidence.append(_ev(src, "text", clause, "empty"))
    if _PIRATE.search(clause):
        it.authenticity = "suspect"
        it.evidence.append(_ev(src, "text", clause, "counterfeit"))


def _absorb_franchise_mentions(inv):
    """Una mención de franquicia («Pokemon») cuando hay títulos concretos de esa franquicia y plataforma en el mismo
    inventario no es otro juego: se quita (con nota) para no contar dos veces. Si no hay título concreto, se queda
    como juego sin identificar (nunca se valora por la franquicia)."""
    specific = [i for i in inv.items if i.category == "game" and "titulo_exacto_pendiente" not in i.uncertainty]
    if not specific:
        return
    keep = []
    for it in inv.items:
        if it.category == "game" and "titulo_exacto_pendiente" in it.uncertainty and it.inclusion != EXCLUDED:
            tok = _pc._canon(it.product)
            cover = [s for s in specific if tok and tok in _pc._canon(s.product)
                     and (not it.platform or not s.platform or it.platform == s.platform
                          or s.platform in EXTRAS_COMPATIBLE_PLATFORMS.get(it.platform, ()))]
            if cover:
                for s in cover:
                    s.evidence += [e for e in it.evidence if e not in s.evidence]
                inv.notes.append(f"mención «{it.product}» cubierta por {len(cover)} título(s) concreto(s)")
                continue
        keep.append(it)
    inv.items = keep


def _collapse_mentions(inv):
    """Varias menciones del mismo artículo en el texto son UNA (mencionar dos veces no es tener dos). Se juntan las
    evidencias; inclusión afirmada y negada a la vez queda `contradictory`."""
    by_key, keep = {}, []
    for it in inv.items:
        k = it.key()
        if k not in by_key:
            by_key[k] = it
            keep.append(it)
            continue
        cur = by_key[k]
        cur.evidence += it.evidence
        cur.inclusion = _merge_state(cur.inclusion, it.inclusion, inclusion=True)
        cur.digital = cur.digital or it.digital
        _merge_provenance(cur, it)
        if it.authenticity == "suspect":
            cur.authenticity = "suspect"
        for pk, pv in it.packaging.items():
            cur.packaging.setdefault(pk, pv)
    inv.items = keep


def _console_name(platform):
    return _pc.console_name(platform)


def _clause_around(text, s, e):
    a = max(text.rfind(c, 0, s) for c in ".;:\n")
    b_candidates = [text.find(c, e) for c in ".;:\n"]
    b = min([x for x in b_candidates if x >= 0] or [len(text)])
    return text[a + 1:b].strip()


def _platform_near(text, s, e, default):
    clause = _clause_around(text, s, e)
    ps = platforms_in(clause)
    return ps[0] if ps else default


def inventory_from_structured(listing_ref, items, source="vision"):
    """Inventario desde una salida estructurada de CUALQUIER proveedor (visión Gemini, Qwen…) o del propietario.

    Cada elemento es un dict con las claves de `BundleItem` (las que se conozcan) y, opcionalmente, `photo` (índice
    de la foto) o `evidence`. Lo que el modelo diga sobre precios se ignora. La salida no válida se descarta con
    una nota (no se inventa nada para completarla)."""
    inv = Inventory(listing_ref, sources=[source])
    allowed = set(BundleItem.__dataclass_fields__)
    for n, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            inv.notes.append(f"elemento {n} descartado: no es un objeto")
            continue
        cat = str(raw.get("category") or "").strip().lower()
        prod = str(raw.get("product") or "").strip()[:120]
        if cat not in CATEGORIES or not prod:
            inv.notes.append(f"elemento {n} descartado: categoría o producto ausente")
            continue
        kw = {k: raw[k] for k in raw if k in allowed and k not in ("evidence", "uid", "counts_as", "relations",
                                                                   "provenance")}
        kw["category"], kw["product"] = cat, prod
        for k, typ in (("packaging", dict), ("attributes", dict), ("accessories", list), ("uncertainty", list)):
            if k in kw and not isinstance(kw[k], typ):
                kw.pop(k)
        for k in ("platform", "variant", "edition", "region", "condition"):
            if k in kw and kw[k] is not None and not isinstance(kw[k], str):
                kw[k] = str(kw[k])[:60]
        try:
            q = int(raw.get("quantity") or 1)
        except (TypeError, ValueError):
            q = 1
        kw["quantity"] = max(1, min(q, 50))
        for k in ("identification", "inclusion", "quantity_status"):
            if kw.get(k) not in KNOWLEDGE + ((EXCLUDED,) if k == "inclusion" else ()):
                kw.pop(k, None)
        if source.startswith("vision"):
            kw.setdefault("identification", PROBABLE)
            kw.setdefault("inclusion", PROBABLE)        # mostrado en la foto: no prueba que entre en la venta
            kw.setdefault("quantity_status", PROBABLE)
        elif source == "owner":
            kw.setdefault("identification", CONFIRMED)
            kw.setdefault("inclusion", CONFIRMED)
            kw.setdefault("quantity_status", CONFIRMED)
        it = BundleItem(**kw)
        ev = raw.get("evidence")
        if isinstance(ev, list):
            it.evidence = [Evidence(**{k: e.get(k, "") for k in ("source", "kind", "excerpt", "asserts")})
                           for e in ev if isinstance(e, dict) and e.get("source")]
        if not it.evidence:
            src = f"photo:{raw['photo']}" if raw.get("photo") is not None else source
            it.evidence = [_ev(src, "visual" if source.startswith("vision") else source, prod)]
        prov = raw.get("provenance")
        if isinstance(prov, dict):
            for f, lst in prov.items():
                for o in (lst if isinstance(lst, (list, tuple)) else [lst]):
                    add_origin(it, str(f)[:30], str(o))
        if source == "owner":
            # el comprador confirma lo que dice confirmar: un «probable» explícito (edición pendiente) no se eleva
            for f, k in (("identification", "identification"), ("inclusion", "inclusion"),
                         ("quantity", "quantity_status")):
                add_origin(it, f, BUYER_CONFIRMED if getattr(it, k) == CONFIRMED else INFERRED)
        elif source.startswith("vision") and not it.provenance:
            seen = any(str(e.source).startswith("photo:") or e.kind == "visual" for e in it.evidence)
            add_origin(it, "identification", OBSERVED if seen else INFERRED)
            add_origin(it, "inclusion", INFERRED)
            add_origin(it, "quantity", OBSERVED if seen else INFERRED)
        inv.items.append(it)
    inv.complete = bool(inv.items) and not inv.notes
    return inv


def inventory_from_vision_queries(listing_ref, queries, main_platform=None, provider="legacy"):
    """Adaptador de la visión actual (`bundled_games_queries`, cadenas sueltas): extras visibles, probables."""
    items = []
    for n, q in enumerate(queries or []):
        q = str(q or "").strip()
        if not q:
            continue
        qn = norm(q)
        cat = "accessory" if _ACCESSORY_RE.search(qn) and not _GAME_WORD.search(qn) else "game"
        ps = platforms_in(qn)
        items.append({"category": cat, "product": q[:120], "platform": ps[0] if ps else main_platform,
                      "evidence": [{"source": f"vision:{provider}", "kind": "visual", "excerpt": q[:120],
                                    "asserts": "present"}]})
    return inventory_from_structured(listing_ref, items, source=f"vision:{provider}")


def merge_inventories(*invs):
    """Une inventarios del mismo anuncio (texto + visión + propietario). Misma clave = mismo artículo: se juntan las
    evidencias y se resuelve el estado (texto/propietario confirman lo que la visión solo muestra; una afirmación
    de exclusión frente a otra de inclusión queda `contradictory`). Las cantidades no se suman entre fuentes."""
    invs = [i for i in invs if i is not None]
    if not invs:
        return None
    out = Inventory(invs[0].listing_ref)
    by_key = {}
    for inv in invs:
        out.sources += [s for s in inv.sources if s not in out.sources]
        out.claims += inv.claims
        out.notes += inv.notes
        for it in inv.items:
            k = it.key()
            if k not in by_key:
                k = _soft_match(it, by_key) or k
            if k not in by_key:
                cp = BundleItem(**{f: getattr(it, f) for f in BundleItem.__dataclass_fields__})
                cp.evidence = list(it.evidence)
                cp.packaging = dict(it.packaging)
                cp.uncertainty = list(it.uncertainty)
                cp.attributes = dict(it.attributes or {})
                cp.provenance = {f: list(v) for f, v in (it.provenance or {}).items()}
                by_key[k] = cp
                out.items.append(cp)
                continue
            cur = by_key[k]
            _merge_provenance(cur, it)
            cur.evidence += it.evidence
            cur.inclusion = _merge_state(cur.inclusion, it.inclusion, inclusion=True)
            cur.identification = _merge_state(cur.identification, it.identification)
            if it.quantity != cur.quantity:
                if it.quantity_status == CONFIRMED and cur.quantity_status != CONFIRMED:
                    cur.quantity, cur.quantity_status = it.quantity, CONFIRMED
                elif it.quantity_status == CONFIRMED and cur.quantity_status == CONFIRMED:
                    cur.quantity_status = CONTRADICTORY
                    cur.uncertainty.append(f"cantidades distintas: {cur.quantity} y {it.quantity}")
                    cur.quantity = min(cur.quantity, it.quantity)
            for f in ("variant", "edition", "region", "condition"):
                a, b = getattr(cur, f), getattr(it, f)
                if not a and b:
                    setattr(cur, f, b)
                elif a and b and norm(a) != norm(b):
                    cur.uncertainty.append(f"{f} contradictorio: {a} / {b}")
            for pk, pv in it.packaging.items():
                cur.packaging.setdefault(pk, pv)
            for ak, av in (it.attributes or {}).items():
                if ak in cur.attributes and cur.attributes[ak] != av:
                    cur.uncertainty.append(f"{ak} contradictorio: {cur.attributes[ak]} / {av}")
                cur.attributes.setdefault(ak, av)
            if it.authenticity in ("suspect", "counterfeit") and cur.authenticity not in ("counterfeit",):
                cur.authenticity = it.authenticity
            cur.digital = cur.digital or it.digital
    for it in out.items:  # 6B.1: foto + vendedor (o el comprador) confirman la identificación; uno solo, no
        if it.identification == PROBABLE and _corroborated(it):
            it.identification = CONFIRMED
            if "identificacion_corroborada" not in it.uncertainty:
                it.uncertainty.append("identificacion_corroborada")  # trazable: no es una comprobación física
    _absorb_franchise_mentions(out)
    unclaimed = [c for c in out.claims if c.get("claimed") is None or c.get("claimed", 0) > len(
        [i for i in out.items if i.category == c.get("category") and i.inclusion != EXCLUDED])]
    out.claims = unclaimed
    out.complete = bool(out.items) and not out.claims and all(i.complete for i in invs if i.items)
    return out


def _soft_match(it, by_key):
    """Clave de un artículo ya visto que es el MISMO aunque la clave exacta difiera: la única consola de esa
    plataforma cuando una de las dos menciones no trae variante (el texto dice «Nintendo 3DS», la foto «New 3DS XL»).
    Con dos consolas de la plataforma, o variantes distintas, no se junta nada (mejor dos que perder una)."""
    if it.category != "console" or not it.platform:
        return None
    same = [k for k, c in by_key.items() if c.category == "console" and c.platform == it.platform]
    if len(same) != 1:
        return None
    c = by_key[same[0]]
    a, b = norm(c.variant or "").strip(), norm(it.variant or "").strip()
    if a and b and a != b:
        return None
    return same[0]


def _merge_state(a, b, inclusion=False):
    if a == b:
        return a
    s = {a, b}
    if inclusion and EXCLUDED in s and CONFIRMED in s:
        return CONTRADICTORY
    if CONTRADICTORY in s:
        return CONTRADICTORY
    if inclusion and EXCLUDED in s:
        return EXCLUDED if PROBABLE in s or UNKNOWN in s else CONTRADICTORY
    for st in (CONFIRMED, PROBABLE, UNKNOWN):
        if st in s:
            return st
    return a


def normalize_inventory(inv):
    """Aplica las reglas de recuento. Devuelve el mismo inventario con `counts_as`, `uid` y relaciones resueltos.

    - Digital ligado a una cuenta, o no incluido → `excluded`.
    - Caja vacía (juego sin cartucho) → `packaging_only`; nunca un juego completo.
    - Accesorio que ya forma parte de la ficha de la consola (dock, cargador, HDMI, Joy-Con…) → `included_in_parent`.
    - Caja o manual de la consola → `packaging_of` la consola (cambia su grado CeX, no se valora aparte).
    - Mismo artículo visto varias veces sin evidencia de varias unidades → una sola unidad (`duplicate` el resto).
    - Multicartucho → un artículo, autenticidad dudosa; nunca se multiplica por los juegos que anuncia."""
    consoles = [i for i in inv.items if i.category == "console" and i.inclusion != EXCLUDED]
    seen = {}
    ordinal = {}
    for it in inv.items:
        k = it.key()
        ordinal[k] = ordinal.get(k, 0) + 1
        it.uid = it.uid or _uid(inv.listing_ref, k, ordinal[k])
    for it in inv.items:
        k = it.key()
        if it.inclusion == EXCLUDED:
            it.counts_as = COUNTS_EXCLUDED
            continue
        if it.digital:
            it.counts_as = COUNTS_EXCLUDED
            it.uncertainty.append("digital ligado a una cuenta: no se vende con el lote")
            continue
        if it.category == "game" and it.packaging.get("empty_box"):
            it.counts_as = COUNTS_PACKAGING
            it.uncertainty.append("caja sin juego: no cuenta como juego completo")
            continue
        if it.category == "packaging":
            parent = _parent_console(it, consoles)
            if parent is not None:
                parent.packaging["box"] = True if "caja" in norm(it.product) or "box" in norm(it.product) else \
                    parent.packaging.get("box")
                it.relations.append({"type": "packaging_of", "item": parent.uid})
            it.counts_as = COUNTS_PACKAGING
            continue
        if it.category == "accessory":
            parent = _parent_console(it, consoles)
            if parent is not None and _is_console_part(parent, it):
                it.counts_as = COUNTS_IN_PARENT
                it.relations.append({"type": "included_in", "item": parent.uid})
                if it.product not in parent.accessories:
                    parent.accessories.append(it.product)
                continue
        if k in seen:
            first = seen[k]
            if _distinct_units(first, it):
                first.quantity += it.quantity
                first.quantity_status = CONFIRMED if CONFIRMED in (first.quantity_status, it.quantity_status) \
                    else first.quantity_status
            it.counts_as = COUNTS_DUPLICATE
            it.relations.append({"type": "duplicate_of", "item": first.uid})
            continue
        seen[k] = it
        it.counts_as = COUNTS_STANDALONE
    return inv


def _parent_console(it, consoles):
    if not consoles:
        return None
    for c in consoles:
        if not it.platform or not c.platform or it.platform == c.platform:
            return c
    return None


def _console_parts_key(console):
    v = norm(console.variant or "")
    if console.platform == "switch" and "lite" in v:
        return "switch lite"
    if console.platform == "switch" and "oled" in v:
        return "switch oled"
    return console.platform or ""


def _is_console_part(console, acc):
    parts = CONSOLE_COMPLETE_PARTS.get(_console_parts_key(console), ())
    p = norm(acc.product)
    p = re.sub(r"\b[jy]oy[\s\-]?cons?\b", "joy con", p)
    # 6C.6: el dock con otros nombres («Estación de acoplamiento», «Base de Nintendo Switch», «docking station»)
    p = re.sub(r"\b(estacion de acoplamiento|docking station|docking|station d accueil|base(?: de carga)?(?= |$))",
               "dock", p)
    if re.search(r"\b(pro controller|mando pro|amiibo|funda|estuche|protector|tarjeta|micro ?sd)\b", p):
        return False
    if re.search(r"\b(original|oficial)\b", p) is None and "joy con" in p and acc.quantity > 2:
        return False
    return any(re.search(rf"\b{re.escape(x)}\b", p) for x in parts)


def _distinct_units(a, b):
    """¿Dos menciones con la misma clave son unidades distintas? Solo con evidencia: una cantidad explícita mayor que 1
    confirmada, o una afirmación «quantity:n». Varias fotos del mismo cartucho son el mismo cartucho."""
    for e in list(a.evidence) + list(b.evidence):
        if isinstance(e, Evidence) and str(e.asserts).startswith("quantity:"):
            return True
    return False


def countable(inv):
    return [i for i in inv.items if i.counts_as == COUNTS_STANDALONE]


# ---------------------------------------------------------------------------------------------------------------
# 3. Tasación individual
# ---------------------------------------------------------------------------------------------------------------
PRICE_KINDS = ("quote", "sold", "listed", "estimate")
# quote: precio de compra publicado por CeX (o cotización comprobada); sold: venta confirmada; listed: precio
# anunciado (lo que se pide, no lo que se cobra); estimate: hipótesis sin dato contrastable.


@dataclass
class PriceQuote:
    source: str                  # cex_mirror | cex_query_cache | owner_cex_offer | p2p_sold | p2p_listed | owner_hypothesis
    kind: str                    # quote | sold | listed | estimate
    category: str                # categoría de la ficha: console | game | accessory | …
    platform: str = None
    cash: float = None           # CeX efectivo
    voucher: float = None        # CeX vale (NUNCA se suma con efectivo)
    sell: float = None           # precio de venta de CeX (referencia, no ingreso)
    p2p_low: float = None
    p2p_mid: float = None
    p2p_high: float = None
    n: int = 0                   # observaciones que respaldan el rango P2P
    as_of: str = ""
    ref: dict = None             # {"box_id":…, "box_name":…, "category":…}
    variant_match: str = UNKNOWN  # exact | compatible | mismatch | unknown
    condition_match: str = UNKNOWN
    verified: bool = True        # una oferta verbal del propietario sin comprobar: False
    stale: bool = False
    note: str = ""


@dataclass
class ItemValuation:
    uid: str
    status: str                  # valued | partial | unknown | not_countable
    cex: PriceQuote = None
    p2p: PriceQuote = None
    alt_quotes: list = field(default_factory=list)   # otras cotizaciones válidas (p. ej. la oferta del propietario)
    rejected: list = field(default_factory=list)     # cotizaciones descartadas y por qué
    reasons: list = field(default_factory=list)
    cex_range: dict = None                            # 6B.2: rango entre fichas plausibles (variante sin fijar)

    def to_dict(self):
        return {"uid": self.uid, "status": self.status, "cex": asdict(self.cex) if self.cex else None,
                "p2p": asdict(self.p2p) if self.p2p else None,
                "alt_quotes": [asdict(q) for q in self.alt_quotes], "rejected": self.rejected,
                "reasons": self.reasons, "cex_range": self.cex_range}


def _quote_category_ok(item, q):
    if q.category != item.category:
        return False, f"categoria_incompatible:{q.category}->{item.category}"
    if item.platform and q.platform:
        allowed = {item.platform}
        if item.category in ("game", "accessory"):
            allowed = set(EXTRAS_COMPATIBLE_PLATFORMS.get(item.platform, (item.platform,))) | {item.platform}
            allowed = {item.platform} if item.category == "game" else allowed
        if q.platform not in allowed:
            return False, f"plataforma_incompatible:{q.platform}->{item.platform}"
    if q.variant_match == "mismatch":
        return False, "variante_incompatible"
    if str(q.note or "").startswith("anomala"):
        return False, "cotizacion_anomala"
    if q.condition_match == "mismatch":
        return False, "estado_incompatible"
    return True, ""


def value_item(item, quotes):
    """Elige, de entre las cotizaciones dadas, las compatibles con el artículo. No completa nada que falte: sin
    cotización compatible, el valor queda desconocido. Prudente: entre fichas CeX válidas, el efectivo más bajo;
    las cotizaciones sin verificar quedan como alternativa (solo escenarios no conservadores)."""
    v = ItemValuation(item.uid, "unknown")
    if item.counts_as != COUNTS_STANDALONE:
        v.status = "not_countable"
        v.reasons.append(item.counts_as)
        return v
    cex_ok, p2p_ok = [], []
    for q in quotes or []:
        ok, why = _quote_category_ok(item, q)
        if not ok:
            v.rejected.append({"source": q.source, "ref": (q.ref or {}).get("box_name"), "reason": why})
            continue
        if q.cash is not None or q.voucher is not None:
            cex_ok.append(q)
        if q.p2p_low is not None or q.p2p_mid is not None or q.p2p_high is not None:
            p2p_ok.append(q)
    verified = [q for q in cex_ok if q.verified and q.cash is not None]
    if len(verified) > 1:  # 6B.2: varias fichas plausibles (variante o grado sin fijar): rango, sin elegir variante
        cs = sorted(float(q.cash) for q in verified)
        v.cex_range = {"cash_low": cs[0], "cash_high": cs[-1], "n": len(cs),
                       "refs": [(q.ref or {}).get("box_name") for q in verified][:6],
                       "variant_identified": any(q.variant_match == "exact" for q in verified)}
    if verified:
        v.cex = min(verified, key=lambda q: (q.variant_match != "exact", float(q.cash)))
    elif cex_ok:
        v.cex = min(cex_ok, key=lambda q: float(q.cash if q.cash is not None else 1e9))
    v.alt_quotes = [q for q in cex_ok if q is not v.cex]
    order = {"sold": 0, "listed": 1, "estimate": 2}
    if p2p_ok:
        v.p2p = min(p2p_ok, key=lambda q: (order.get(q.kind, 3), -(q.n or 0)))
    if v.cex and v.p2p:
        v.status = "valued"
    elif v.cex or v.p2p:
        v.status = "partial"
    else:
        v.reasons.append("sin_cotizacion_compatible")
    return v


# --- Adaptador local de CeX (solo BD: espejo y caché de consultas; nunca red) -------------------------------------
def cex_quotes_from_db(conn, item, max_age_days=7):
    """Cotizaciones CeX para un artículo desde el espejo local y la caché de consultas (`cex_query_hits`), sin
    pedir nada fuera. Reutiliza las reglas de F0.1 (`core_engine._parse_extra_query`, `_extra_box_matches`) para
    juegos y accesorios, y para consolas exige la categoría «<plataforma> Consolas» y la variante compatible."""
    import core_engine as ce  # import diferido: el módulo sigue siendo puro para la detección y el motor
    if conn is None or not item.product:
        return []
    if item.category == "game":  # 6B.2: identidad canónica primero; una franquicia sola no tiene ficha
        ident = _pc.identify(item.product, "game", item.platform,
                             also=EXTRAS_COMPATIBLE_PLATFORMS.get(item.platform or "", ()))
        if ident["franchise_only"] or ident["generic"] or ident["empty_box"] or ident["digital"]:
            return []
        cid = (item.attributes or {}).get("canonical_id") or ident["canonical_id"]
        if cid:
            return _canonical_game_quotes(conn, item, cid, max_age_days)
    rows = []
    cols = "box_id, box_name, category_name, cash_price, voucher_price, sell_price, last_synced"
    try:
        if item.category == "console":
            if not item.platform:
                return []
            # todas las fichas de «<plataforma> Consolas»; la variante, el color y la caja se comprueban después
            res = conn.execute(f"SELECT {cols} FROM cex_catalog_mirror WHERE cash_price > 0 AND "
                               f"lower(category_name) = ?", (f"{item.platform} consolas",)).fetchall()
            q_norm = ""
        else:
            q_norm = ce._normalize_cex_text(item.product)
            toks = [w for w in re.split(r"[^\w]+", q_norm) if len(w) >= 3
                    and w not in ("nintendo", "sony", "edicion", "edition")][:4] or [q_norm]
            where = " AND ".join("box_name LIKE ?" for _ in toks)
            res = conn.execute(f"SELECT {cols} FROM cex_catalog_mirror WHERE cash_price > 0 AND ({where})",
                               [f"%{w}%" for w in toks]).fetchall()
        for r in res:
            rows.append(({"box_id": r[0], "box_name": r[1], "category": r[2], "cash": r[3], "voucher": r[4],
                          "sell": r[5]}, "cex_mirror", str(r[6] or "")))
        if q_norm:
            key = " ".join(toks).lower().strip()
            for r in conn.execute("SELECT query, hits_json, fetched_at FROM cex_query_hits WHERE query = ? OR "
                                  "query = ?", (key, q_norm)).fetchall():
                for h in json.loads(r[1] or "[]"):
                    rows.append((h if "box_name" in h else ce._normalize_algolia_hit(h), "cex_query_cache",
                                 str(r[2] or "")))
    except Exception as e:
        print(f"[LOTES] cotización local fallida para '{item.product}': {type(e).__name__}")
        return []
    out = []
    now = time.time()
    for box, src, as_of in rows:
        plat, kind = ce._cex_category_parts(box.get("category", ""))
        cat = {"consolas": "console", "juegos": "game", "accesorios": "accessory"}.get(kind or "", "other")
        if cat != item.category:
            continue
        if item.category in ("game", "accessory"):
            parsed = ce._parse_extra_query(item.product + (f" {item.platform}" if item.platform and
                                                           item.platform not in norm(item.product) else ""))
            allowed = {item.platform} if item.platform else ({plat} if plat else set())
            if not ce._extra_box_matches(parsed, box, allowed):
                continue
            vm = "exact" if ce._extra_box_rank(parsed, box)[0] == 0 else "compatible"
        else:
            vm = _console_variant_match(item, box)
            if plat != item.platform:
                continue
            if vm == "mismatch" and (item.attributes or {}).get("color") and \
                    _console_variant_match(item, box, use_color=False) != "mismatch":
                vm = "color_only"   # se decide abajo, cuando se sabe si alguna ficha tiene el color
        stale = False
        try:
            age = now - calendar.timegm(time.strptime(as_of[:19], "%Y-%m-%d %H:%M:%S"))  # last_synced: UTC
            stale = age > max_age_days * 86400
        except (ValueError, OverflowError):
            stale = True
        cash, voucher = float(box.get("cash") or 0) or None, float(box.get("voucher") or 0) or None
        # CeX paga siempre menos en efectivo que en vale: si no, la ficha está mal (p. ej. todas las PS5 del espejo
        # el 12/12/2026) y no se usa: valor desconocido mejor que inventado
        issue = _ci.price_issue(cash, voucher, box.get("sell"))
        note = f"anomala: {issue}" if issue else ""
        out.append(PriceQuote(src, "quote", cat, platform=plat, cash=cash, voucher=voucher,
                              sell=float(box.get("sell") or 0) or None,
                              as_of=as_of, ref={"box_id": box.get("box_id"), "box_name": box.get("box_name"),
                                                "category": box.get("category")},
                              variant_match=vm, stale=stale, note=note))
    # 6C.6: el color que ve la visión («negro» es el cuerpo de cualquier Switch; «turquesa» no figura en las fichas
    # 3DS) no es un modelo. Si ninguna ficha del mismo modelo, grado y edición tiene ese color, valen todas ellas como
    # `compatible` (rango y, en el conservador, la más baja); si alguna lo tiene, las de otro color quedan fuera.
    if item.category == "console":
        fallback = not any(q.variant_match in ("exact", "compatible") for q in out)
        for q in out:
            if q.variant_match == "color_only":
                q.variant_match = "compatible" if fallback else "mismatch"
    return out


def _quote_age_stale(as_of, max_age_days, now=None):
    try:
        age = (now or time.time()) - calendar.timegm(time.strptime(str(as_of)[:19], "%Y-%m-%d %H:%M:%S"))
        return age > max_age_days * 86400
    except (ValueError, OverflowError):
        return True


def _canonical_game_quotes(conn, item, cid, max_age_days=7):
    """Fichas CeX del MISMO juego canónico (alias completo y plataforma estricta) y con un grado compatible con lo
    que se sabe del artículo (suelto, con caja, con manual, con Pokéwalker). Espejo y caché de consultas, sin red."""
    import core_engine as ce
    g = _pc.GAME_BY_ID.get(cid)
    if g is None:
        return []
    rows = []
    try:
        for r in conn.execute("SELECT box_id, box_name, category_name, cash_price, voucher_price, sell_price, "
                              "last_synced FROM cex_catalog_mirror WHERE cash_price > 0 AND lower(category_name) = ?",
                              (f"{g.platform} juegos",)).fetchall():
            rows.append(({"box_id": r[0], "box_name": r[1], "category": r[2], "cash": r[3], "voucher": r[4],
                          "sell": r[5]}, "cex_mirror", str(r[6] or "")))
        for r in conn.execute("SELECT hits_json, fetched_at FROM cex_query_hits ORDER BY fetched_at DESC LIMIT 200"):
            for h in json.loads(r[0] or "[]"):
                rows.append((h if "box_name" in h else ce._normalize_algolia_hit(h), "cex_query_cache",
                             str(r[1] or "")))
    except Exception as e:
        print(f"[LOTES] cotización canónica fallida para '{item.product}': {type(e).__name__}")
        return []
    out, seen = [], set()
    for box, src, as_of in rows:
        plat, kind = ce._cex_category_parts(box.get("category", ""))
        if kind != "juegos" or plat != g.platform or not float(box.get("cash") or 0):
            continue
        if not _pc.match_cex_box(cid, box.get("box_name", ""), plat):
            continue
        grade = _pc.cex_box_grade(box.get("box_name", ""))
        if not _pc.box_compatible(item.packaging, grade):
            continue
        bid = box.get("box_id") or box.get("box_name")
        if bid in seen:   # la misma ficha en el espejo y en la caché: una vez (la del espejo va primero)
            continue
        seen.add(bid)
        cash, voucher = float(box.get("cash") or 0) or None, float(box.get("voucher") or 0) or None
        issue = _ci.price_issue(cash, voucher, box.get("sell"))
        note = f"anomala: {issue}" if issue else ""
        exact = item.packaging.get("box") is not None and grade.get("box") is not None
        out.append(PriceQuote(src, "quote", "game", platform=plat, cash=cash, voucher=voucher,
                              sell=float(box.get("sell") or 0) or None, as_of=as_of,
                              ref={"box_id": box.get("box_id"), "box_name": box.get("box_name"),
                                   "category": box.get("category"), "canonical_id": cid},
                              variant_match="exact" if exact else "compatible",
                              stale=_quote_age_stale(as_of, max_age_days), note=note))
    return out


_SPECIAL_EDITION = re.compile(
    r"\b(limited|limitada|especial|special|coleccionista|collector|aniversario|anniversary|30th|animal crossing|"
    r"pokemon|fortnite|zelda|mario|monster hunter|splatoon|xenoblade|kirby|super smash|lobenzo|god of war|"
    r"spider ?man|call of duty|fifa|fc ?2\d|gta|astro bot|horizon|gran turismo|ratchet|minecraft|dlc|bundle|pack|"
    r"lets go|let s go|pikachu|eevee)\b")
# 6C.6: frases de ficha CeX que nombran el modelo base, no una edición: «(Sin DLC)» de la Switch 2 de serie y los
# packs de modelo de la PSP-1000 («Basic Pack», «Value Pack», «Giga Pack»). Se quitan antes de buscar ediciones.
_BASE_MODEL_PHRASES = re.compile(r"\bsin dlc\b|\b(?:basic|value|giga) pack\b")


def _console_variant_match(item, box, use_color=True):
    """Compatibilidad de una ficha CeX de consola con la consola del lote: modelo (OLED/Lite/V2), grado de caja
    (Caja / Sin Caja; «Rebajada» es otro estado) y color si consta. Variante pendiente = `compatible` (no exacta).
    `use_color=False`: la misma comprobación sin el color (respaldo de `cex_quotes_from_db`)."""
    raw = box.get("box_name", "") or ""
    b = re.sub(r"[^\w\s]", " ", norm(raw))
    v = re.sub(r"[^\w\s]", " ", norm(item.variant or ""))
    bt, vt = set(b.split()), set(v.split())
    if "rebajada" in bt:  # grado CeX de producto con marcas o defectos: otro estado
        return "mismatch"
    box_flag = item.packaging.get("box")
    has_box_grade = bool(re.search(r"\bcaja\b", b)) and "sin caja" not in b
    if box_flag is True and "sin caja" in b:
        return "mismatch"
    if box_flag is False and has_box_grade:
        return "mismatch"
    # Ediciones especiales (Animal Crossing, Pokémon, packs con juego o DLC): solo si el artículo dice esa edición.
    # «Edición Digital», «Estándar» o «Slim» son modelos, no ediciones especiales.
    if _SPECIAL_EDITION.search(_BASE_MODEL_PHRASES.sub(" ", b)) and not item.edition:
        return "mismatch"
    color = (item.attributes or {}).get("color") if use_color else None
    if color:
        box_colors = set(colors_in(raw))
        if box_colors and color not in box_colors:
            return "mismatch"
    if item.platform in ("switch", "switch 2"):
        for tok in ("oled", "lite"):
            if (tok in bt) != (tok in vt):
                return "mismatch"
        is_v2_box = "hac 001 01" in b
        if "v1" in vt and is_v2_box:
            return "mismatch"
        if "v2" in vt and is_v2_box:
            return "exact"
        if vt & {"oled", "lite"}:
            return "exact"
        return "compatible"   # V1/V2 sin confirmar: misma familia, no exacta
    # Resto (6B.2): variante canónica del artículo frente a la de la ficha, con la misma tabla para los dos
    # («PSP-3004» = «PSP Slim & Lite 3000»; «New 3DS XL» ≠ «3DS XL»). Variante pendiente: cualquier ficha de la
    # plataforma (rango; la más prudente gana) sin afirmar cuál es.
    iv = _pc.console_variant(item.platform, item.variant or "") if item.variant else None
    if not iv:
        return "compatible"
    bv = _pc.cex_box_variant(item.platform, raw)
    if bv is None:
        return "compatible"
    return "exact" if bv == iv else "mismatch"


# ---------------------------------------------------------------------------------------------------------------
# 4. Motor económico
# ---------------------------------------------------------------------------------------------------------------
COSTS_DEFAULTS = {
    "cex_conservative_factor": 0.90,   # CeX puede bajar el grado o no aceptar: el conservador descuenta un 10 %
    "cex_trip_cost": 0.0,              # desplazamiento a la tienda (EUR por operación)
    "p2p_fee_pct": 0.0,                # comisión del vendedor en Wallapop/Vinted (hoy la paga el comprador)
    "p2p_packaging_per_item": 1.0,     # embalaje por envío
    "p2p_shipping_per_item": 0.0,      # envío a cargo del vendedor (por defecto lo paga el comprador)
    "p2p_listed_factor": 0.85,         # un precio anunciado no es una venta: se descuenta en conservador y esperado
    "holding_cost_per_item": 2.0,      # tiempo y riesgo de vender por separado (estrategia híbrida)
    "target_margin_eur": 35.0,         # margen objetivo para el precio máximo de compra (resolve_min_profit)
    "max_quote_age_days": 7,           # cotizaciones más viejas no entran en el conservador
}
SCENARIOS = ("conservative", "expected", "optimistic")
STRATEGIES = ("A_cex_cash", "B_p2p", "C_hybrid", "D_keep")


def _r(x):
    return None if x is None else round(float(x), 2)


def _scenario_ok(item, scenario):
    """¿Entra el artículo en el escenario? Conservador: solo lo confirmado (inclusión, identificación) y no dudoso."""
    if item.counts_as != COUNTS_STANDALONE:
        return False
    if item.inclusion in (EXCLUDED, CONTRADICTORY, UNKNOWN) and scenario != "optimistic":
        return False
    if item.inclusion in (EXCLUDED, CONTRADICTORY):
        return False
    if item.authenticity == "counterfeit":
        return False
    if scenario == "conservative":
        return (item.inclusion == CONFIRMED and item.identification == CONFIRMED
                and item.authenticity not in ("suspect",) and item.quantity_status != CONTRADICTORY)
    return item.identification in (CONFIRMED, PROBABLE)


def _qty(item, scenario):
    if scenario == "conservative" and item.quantity_status != CONFIRMED:
        return 1
    return max(1, int(item.quantity or 1))


def _cex_unit(val, scenario, costs):
    """Efectivo CeX por unidad en el escenario, o None. Conservador: solo cotización publicada y verificada, fresca,
    con el descuento de aceptación. Esperado/optimista: también la oferta sin verificar (la mejor alternativa)."""
    if val is None:
        return None
    cands = [q for q in ([val.cex] if val.cex else []) + list(val.alt_quotes) if q and q.cash]
    if scenario == "conservative":
        cands = [q for q in cands if q.verified and not q.stale and q.kind == "quote"]
        if not cands:
            return None
        return min(float(q.cash) for q in cands) * float(costs["cex_conservative_factor"])
    if not cands:
        return None
    verified = [q for q in cands if q.verified]
    base = min(float(q.cash) for q in verified) if verified else None
    unverified = [float(q.cash) for q in cands if not q.verified]
    if scenario == "expected":
        # una oferta en tienda pendiente de comprobar sustituye al publicado solo si es MENOR (prudencia)
        return min([base] + unverified) if base is not None else (min(unverified) if unverified else None)
    return max([x for x in [base] + unverified if x is not None])


def _cex_voucher_unit(val, scenario):
    if val is None or not val.cex or not val.cex.voucher:
        return None
    if scenario == "conservative" and (not val.cex.verified or val.cex.stale):
        return None
    return float(val.cex.voucher)


def _p2p_unit(val, scenario, costs):
    """Precio P2P bruto por unidad según el tipo de evidencia: venta confirmada en todos los escenarios; anunciado
    con descuento (conservador: bajo; esperado: medio); estimación solo en el optimista."""
    q = val.p2p if val else None
    if q is None:
        return None
    lf = float(costs["p2p_listed_factor"])
    if q.kind == "sold":
        pick = {"conservative": q.p2p_low, "expected": q.p2p_mid, "optimistic": q.p2p_high}[scenario]
        return float(pick) if pick is not None else None
    if q.kind == "listed":
        pick = {"conservative": q.p2p_low, "expected": q.p2p_mid, "optimistic": q.p2p_high}[scenario]
        if pick is None:
            return None
        return float(pick) * (lf if scenario != "optimistic" else 1.0)
    if q.kind == "estimate":
        if scenario != "optimistic":
            return None
        return float(q.p2p_high if q.p2p_high is not None else (q.p2p_mid or q.p2p_low or 0)) or None
    return None


def _p2p_net(gross, costs):
    if gross is None:
        return None
    return gross * (1 - float(costs["p2p_fee_pct"])) - float(costs["p2p_packaging_per_item"]) \
        - float(costs["p2p_shipping_per_item"])


def compute_strategies(inv, valuations, price, landed_cost, keep=None, costs=None, lot_quote=None):
    """Estrategias A–D (y E si hay evidencia de lotes comparables) en tres escenarios. Distingue ingreso, gastos de venta, beneficio neto, capital recuperable a
    corto plazo y valor de inventario conservado. Nada de plazos: no hay evidencia de liquidez todavía (F3)."""
    c = dict(COSTS_DEFAULTS)
    c.update(costs or {})
    vals = {v.uid: v for v in valuations}
    items = countable(inv)
    keep = set(keep or [])
    landed = float(landed_cost if landed_cost is not None else price)
    overhead = landed - float(price)
    out = {}
    for strat in STRATEGIES:
        sres = {}
        for sc in SCENARIOS:
            income = sale_costs = inventory_value = voucher_total = 0.0
            cex_cash_income = 0.0
            pending, channels, n_sold = [], {}, 0
            for it in items:
                v = vals.get(it.uid)
                if not _scenario_ok(it, sc):
                    if sc == "conservative" or it.inclusion != EXCLUDED:
                        pending.append({"uid": it.uid, "product": it.product, "why": "sin_respaldo_en_escenario"})
                    continue
                q = _qty(it, sc)
                cex_u = _cex_unit(v, sc, c)
                p2p_g = _p2p_unit(v, sc, c)
                p2p_n = _p2p_net(p2p_g, c)
                vou_u = _cex_voucher_unit(v, sc)
                if strat == "D_keep" and it.uid in keep:
                    best_keep = cex_u if cex_u is not None else p2p_n
                    if best_keep is not None:
                        inventory_value += best_keep * q
                    channels[it.uid] = "kept"
                    continue
                choice = None
                if strat == "A_cex_cash":
                    choice = ("cex_cash", cex_u * q, 0.0) if cex_u is not None else None
                    if vou_u is not None:
                        voucher_total += vou_u * q
                elif strat == "B_p2p":
                    choice = ("p2p", p2p_g * q, (p2p_g - p2p_n) * q) if p2p_g is not None else None
                else:  # C_hybrid y el resto de D
                    hold = float(c["holding_cost_per_item"])
                    opts = []
                    if cex_u is not None:
                        opts.append(("cex_cash", cex_u * q, 0.0, cex_u * q))
                    if p2p_g is not None:
                        opts.append(("p2p", p2p_g * q, (p2p_g - p2p_n) * q, (p2p_n - hold) * q))
                    if opts:
                        best = max(opts, key=lambda o: o[3])
                        choice = (best[0], best[1], best[2])
                if choice is None:
                    pending.append({"uid": it.uid, "product": it.product, "why": "sin_valor_para_el_canal"})
                    continue
                ch, inc, cost = choice
                income += inc
                sale_costs += cost
                n_sold += q
                channels[it.uid] = ch
                if ch == "cex_cash":
                    cex_cash_income += inc
            if strat in ("A_cex_cash", "C_hybrid", "D_keep") and cex_cash_income > 0:
                sale_costs += float(c["cex_trip_cost"])
            net = income - sale_costs - landed
            sres[sc] = {
                "investment": _r(landed), "income": _r(income), "sale_costs": _r(sale_costs),
                "net_profit": _r(net), "roi": _r(net / landed) if landed > 0 else None,
                "capital_recovered_short_term": _r(cex_cash_income - (float(c["cex_trip_cost"])
                                                                      if cex_cash_income > 0 else 0.0))
                if cex_cash_income > 0 else None,
                "capital_recovery_note": "efectivo CeX sujeto a comprobación y aceptación en tienda"
                if cex_cash_income > 0 else "sin evidencia de liquidez P2P: no se estima plazo",
                "inventory_value_kept": _r(inventory_value) if strat == "D_keep" else None,
                "voucher_total_alternative": _r(voucher_total) if strat == "A_cex_cash" and voucher_total else None,
                "items_sold": n_sold, "channels": channels, "pending": pending,
            }
            if strat == "D_keep":
                sres[sc]["effective_cost_of_kept"] = _r(landed - (income - sale_costs))
        cons, exp, opt = sres["conservative"], sres["expected"], sres["optimistic"]
        tm = float(c["target_margin_eur"])
        for sc in SCENARIOS:
            r = sres[sc]
            r["max_purchase_price"] = _r(r["income"] - r["sale_costs"] - tm - overhead) if r["income"] else None
        spread = (opt["net_profit"] or 0) - (cons["net_profit"] or 0)
        share = None
        if exp["income"]:
            share = _r(1 - (cons["income"] or 0) / exp["income"])
        sres["uncertainty"] = {"spread_eur": _r(spread), "share_income_not_in_conservative": share,
                               "pending_conservative": len(cons["pending"]), "pending_expected": len(exp["pending"]),
                               "inventory_incomplete": not inv.complete, "open_claims": len(inv.claims)}
        out[strat] = sres
    out["E_lot_sale"] = _lot_sale(inv, lot_quote, landed, overhead, c)
    return out


def _lot_sale(inv, lot_quote, landed, overhead, c):
    """6B.4 · Escenario E: revender el lote entero. Solo con evidencia de lotes COMPARABLES (misma composición) en
    `lot_quote`; nunca se suma el valor de los componentes como si fuera el del lote. Sin evidencia: sin cifra."""
    res = {}
    for sc in SCENARIOS:
        r = {"investment": _r(landed), "income": None, "sale_costs": None, "net_profit": None, "roi": None,
             "max_purchase_price": None, "status": "sin_evidencia_comparable"}
        if lot_quote is not None and not (sc == "conservative" and not inv.complete):
            gross = _p2p_unit(ItemValuation("lot", "partial", p2p=lot_quote), sc, c)
            if gross is not None:
                net_in = _p2p_net(gross, c)
                net = net_in - landed
                r.update(income=_r(gross), sale_costs=_r(gross - net_in), net_profit=_r(net),
                         roi=_r(net / landed) if landed > 0 else None, status=f"evidencia_{lot_quote.kind}",
                         max_purchase_price=_r(net_in - float(c["target_margin_eur"]) - overhead))
        elif lot_quote is not None:
            r["status"] = "inventario_incompleto"
        res[sc] = r
    res["evidence"] = ({"source": lot_quote.source, "kind": lot_quote.kind, "n": lot_quote.n,
                        "note": lot_quote.note} if lot_quote is not None else None)
    return res


def best_strategy(strategies):
    """La mejor por beneficio neto conservador (empate: esperado). D solo si el propietario elige qué conservar."""
    cands = [s for s in ("A_cex_cash", "B_p2p", "C_hybrid") if s in strategies]
    return max(cands, key=lambda s: ((strategies[s]["conservative"]["net_profit"] or -1e9),
                                     (strategies[s]["expected"]["net_profit"] or -1e9))) if cands else None


def evaluate(listing, inventory, quotes_by_uid, costs=None, keep=None, detection=None, lot_quote=None):
    """Evaluación completa de un lote: inventario normalizado, valoraciones, estrategias y resumen.

    `listing`: {"platform", "item_id", "radar_id", "price", "landed_cost", "title"}.
    `quotes_by_uid`: {uid: [PriceQuote]} o una función(item) -> [PriceQuote] (p. ej. cex_quotes_from_db)."""
    normalize_inventory(inventory)
    vals = []
    for it in inventory.items:
        qs = quotes_by_uid(it) if callable(quotes_by_uid) else (quotes_by_uid or {}).get(it.uid, [])
        vals.append(value_item(it, qs))
    price = float(listing.get("price") or 0)
    strategies = compute_strategies(inventory, vals, price, listing.get("landed_cost"), keep=keep, costs=costs,
                                    lot_quote=lot_quote)
    best = best_strategy(strategies)
    counted = countable(inventory)
    return {
        "engine_version": ENGINE_VERSION, "listing": dict(listing), "detection": detection,
        "inventory": inventory.to_dict(), "valuations": [v.to_dict() for v in vals], "strategies": strategies,
        "best_strategy": best,
        "summary": {
            "items_total": len(inventory.items), "items_countable": len(counted),
            "items_valued": sum(1 for v in vals if v.status in ("valued", "partial")),
            "items_unknown": sum(1 for v in vals if v.status == "unknown"),
            "items_p2p": {k: sum(1 for v in vals if v.p2p and v.p2p.kind == k) for k in ("sold", "listed", "estimate")},
            "not_counted": {k: sum(1 for i in inventory.items if i.counts_as == k) for k in COUNTS
                            if k != COUNTS_STANDALONE},
            "conservative_net": strategies[best]["conservative"]["net_profit"] if best else None,
            "expected_net": strategies[best]["expected"]["net_profit"] if best else None,
            "max_purchase_price": strategies[best]["conservative"]["max_purchase_price"] if best else None,
            "incomplete": (not inventory.complete) or any(v.status == "unknown" for v in vals),
        },
    }


def summary_lines(ev, max_lines=8):
    """Texto corto para Discord o la web privada (sin URL ni datos del vendedor)."""
    s, best = ev.get("summary", {}), ev.get("best_strategy")
    st = ev.get("strategies", {}).get(best or "", {})
    lines = [f"📦 Lote · {s.get('items_countable', 0)} artículos valorables ({s.get('items_unknown', 0)} sin valor)"]
    if best:
        c, e = st["conservative"], st["expected"]
        lines.append(f"Mejor estrategia: {best} · neto conservador {c['net_profit']} € · esperado {e['net_profit']} €")
        if c.get("max_purchase_price") is not None:
            lines.append(f"Precio máximo de compra (margen objetivo): {c['max_purchase_price']} €")
        if c.get("capital_recovered_short_term"):
            lines.append(f"Recuperable a corto plazo: {c['capital_recovered_short_term']} € ({c['capital_recovery_note']})")
    nc = {k: v for k, v in (s.get("not_counted") or {}).items() if v}
    if nc:
        lines.append("No contados: " + ", ".join(f"{k}={v}" for k, v in nc.items()))
    if s.get("incomplete"):
        lines.append("⚠️ Inventario o valoración incompletos")
    return lines[:max_lines]


# ---------------------------------------------------------------------------------------------------------------
# Comparación con el motor anterior (evaluate_bundle_cex_bonus + valoración de la alerta)
# ---------------------------------------------------------------------------------------------------------------
def legacy_view(deal, vision_row=None):
    """Lo que dijo el motor anterior de una alerta guardada en `deals` (y `vision_verdicts` si se da)."""
    d = dict(deal or {})
    matches = []
    if vision_row and vision_row.get("bundled_matches_json"):
        try:
            matches = json.loads(vision_row["bundled_matches_json"]) or []
        except (TypeError, ValueError):
            matches = []
    extra_cash = sum(float(m.get("cash") or 0) * int(m.get("qty") or 1) for m in matches)
    return {"cex_box_name": d.get("cex_box_name"), "cex_cash_total": d.get("cex_cash"),
            "cex_cash_main": _r((d.get("cex_cash") or 0) - extra_cash) if d.get("cex_cash") is not None else None,
            "extras": [{"box_name": m.get("box_name"), "cash": m.get("cash"), "qty": m.get("qty")} for m in matches],
            "extra_cash": _r(extra_cash), "net_profit": d.get("net_profit"), "optimal_price": d.get("optimal_price"),
            "landed_cost": d.get("landed_cost"), "deal_score": d.get("deal_score")}


# ---------------------------------------------------------------------------------------------------------------
# 5. Persistencia (aditiva: tablas nuevas, ninguna columna en tablas existentes; se crean al guardar)
# ---------------------------------------------------------------------------------------------------------------
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS bundle_evaluations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL, item_id TEXT NOT NULL, radar_id TEXT, deal_id TEXT,
        engine_version TEXT NOT NULL, source TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        price REAL, landed_cost REAL, lot_type TEXT, evidence_mode TEXT,
        inventory_complete INTEGER, best_strategy TEXT, conservative_net REAL, expected_net REAL,
        max_purchase_price REAL, detection_json TEXT, strategies_json TEXT, summary_json TEXT,
        status TEXT DEFAULT 'shadow',
        UNIQUE(platform, item_id, engine_version, source))""",
    """CREATE TABLE IF NOT EXISTS bundle_items (
        evaluation_id INTEGER NOT NULL, uid TEXT NOT NULL, category TEXT, platform TEXT, product TEXT,
        variant TEXT, edition TEXT, region TEXT, quantity INTEGER, quantity_status TEXT, identification TEXT,
        inclusion TEXT, authenticity TEXT, counts_as TEXT, catalog_ref_json TEXT, valuation_json TEXT,
        evidence_json TEXT, relations_json TEXT, uncertainty_json TEXT, provenance_json TEXT,
        PRIMARY KEY (evaluation_id, uid))""",
    """CREATE TABLE IF NOT EXISTS bundle_item_sales (
        id INTEGER PRIMARY KEY AUTOINCREMENT, evaluation_id INTEGER, deal_id TEXT, uid TEXT,
        channel TEXT NOT NULL, amount REAL NOT NULL, fees REAL DEFAULT 0, currency TEXT DEFAULT 'EUR',
        sold_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, notes TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_bundle_eval_item ON bundle_evaluations(platform, item_id)",
    "CREATE INDEX IF NOT EXISTS idx_bundle_sales_deal ON bundle_item_sales(deal_id)",
)
SALE_CHANNELS = ("cex_cash", "cex_voucher", "p2p", "kept", "returned", "other")
ROLLBACK_SQL = ("DROP TABLE IF EXISTS bundle_item_sales", "DROP TABLE IF EXISTS bundle_items",
                "DROP TABLE IF EXISTS bundle_evaluations")


def ensure_schema(conn):
    for sql in SCHEMA:
        conn.execute(sql)
    # 6B.1, aditiva: tablas creadas por 6A sin la columna de procedencia
    if "provenance_json" not in {r[1] for r in conn.execute("PRAGMA table_info(bundle_items)")}:
        conn.execute("ALTER TABLE bundle_items ADD COLUMN provenance_json TEXT")


def inventory_complete_flag(ev):
    """6C.6 · Valor de la columna `bundle_evaluations.inventory_complete`: el mismo criterio que `summary["incomplete"]`
    (inventario cerrado Y todos los artículos contables valorados), para que la columna y el resumen no se contradigan.
    Una evaluación sin ese campo en el resumen cae al inventario."""
    s = ev.get("summary") or {}
    if "incomplete" in s:
        return 0 if s.get("incomplete") else 1
    return 1 if (ev.get("inventory") or {}).get("complete") else 0


def save_evaluation(conn, ev, source="shadow", deal_id=None, status="shadow"):
    """Guarda (o sustituye) la evaluación de un anuncio para esta versión y origen, con sus artículos, en UNA
    transacción. Devuelve el id. No toca `deals` ni ninguna tabla existente: el vínculo es `deal_id`."""
    ensure_schema(conn)
    li = ev.get("listing") or {}
    det = ev.get("detection") or {}
    s = ev.get("summary") or {}
    with conn:
        complete = inventory_complete_flag(ev)
        conn.execute("DELETE FROM bundle_items WHERE evaluation_id IN (SELECT id FROM bundle_evaluations WHERE "
                     "platform=? AND item_id=? AND engine_version=? AND source=?)",
                     (li.get("platform"), li.get("item_id"), ev.get("engine_version"), source))
        conn.execute("DELETE FROM bundle_evaluations WHERE platform=? AND item_id=? AND engine_version=? AND source=?",
                     (li.get("platform"), li.get("item_id"), ev.get("engine_version"), source))
        cur = conn.execute(
            "INSERT INTO bundle_evaluations (platform, item_id, radar_id, deal_id, engine_version, source, price, "
            "landed_cost, lot_type, evidence_mode, inventory_complete, best_strategy, conservative_net, expected_net, "
            "max_purchase_price, detection_json, strategies_json, summary_json, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (li.get("platform"), li.get("item_id"), li.get("radar_id"), deal_id, ev.get("engine_version"), source,
             li.get("price"), li.get("landed_cost"), det.get("type"), det.get("mode"),
             complete, ev.get("best_strategy"),
             s.get("conservative_net"), s.get("expected_net"), s.get("max_purchase_price"),
             json.dumps(det, ensure_ascii=False), json.dumps(ev.get("strategies"), ensure_ascii=False),
             json.dumps(s, ensure_ascii=False), status))
        eid = cur.lastrowid
        vals = {v["uid"]: v for v in ev.get("valuations") or []}
        for it in (ev.get("inventory") or {}).get("items") or []:
            conn.execute(
                "INSERT INTO bundle_items (evaluation_id, uid, category, platform, product, variant, edition, region, "
                "quantity, quantity_status, identification, inclusion, authenticity, counts_as, catalog_ref_json, "
                "valuation_json, evidence_json, relations_json, uncertainty_json, provenance_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, it["uid"], it["category"], it.get("platform"), it.get("product"), it.get("variant"),
                 it.get("edition"), it.get("region"), it.get("quantity"), it.get("quantity_status"),
                 it.get("identification"), it.get("inclusion"), it.get("authenticity"), it.get("counts_as"),
                 json.dumps(it.get("catalog_ref"), ensure_ascii=False),
                 json.dumps(vals.get(it["uid"]), ensure_ascii=False),
                 json.dumps(it.get("evidence"), ensure_ascii=False),
                 json.dumps(it.get("relations"), ensure_ascii=False),
                 json.dumps(it.get("uncertainty"), ensure_ascii=False),
                 json.dumps(it.get("provenance") or {}, ensure_ascii=False)))
    return eid


SHADOW_SOURCES = ("vision_shadow", "text_shadow")
SHADOW_RETENTION_DAYS = 60


def purge_shadow_evaluations(c):
    """Mantenimiento (6C.1): borra las evaluaciones en sombra de más de SHADOW_RETENTION_DAYS días, salvo las que tengan
    ventas registradas. No crea las tablas si no existen. Va en la transacción de quien llama."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bundle_evaluations'").fetchone():
        return {}
    old = ("SELECT id FROM bundle_evaluations WHERE source IN (?, ?) AND created_at < datetime('now', ?) AND id NOT IN "
           "(SELECT evaluation_id FROM bundle_item_sales WHERE evaluation_id IS NOT NULL)")
    args = SHADOW_SOURCES + (f"-{SHADOW_RETENTION_DAYS} days",)
    c.execute(f"DELETE FROM bundle_items WHERE evaluation_id IN ({old})", args)
    items = c.rowcount
    c.execute(f"DELETE FROM bundle_evaluations WHERE id IN ({old})", args)
    return {"bundle_items": items, "bundle_evaluations": c.rowcount}


def load_evaluation(conn, platform, item_id, source=None):
    """Última evaluación guardada de un anuncio (para Discord o la web), con sus artículos y ventas, o None."""
    try:
        q = "SELECT * FROM bundle_evaluations WHERE platform=? AND item_id=?"
        args = [platform, item_id]
        if source:
            q += " AND source=?"
            args.append(source)
        conn_rf = conn.row_factory
        conn.row_factory = None
        cols = [r[1] for r in conn.execute("PRAGMA table_info(bundle_evaluations)")]
        row = conn.execute(q + " ORDER BY id DESC LIMIT 1", args).fetchone()
        if not row:
            conn.row_factory = conn_rf
            return None
        ev = dict(zip(cols, row))
        icols = [r[1] for r in conn.execute("PRAGMA table_info(bundle_items)")]
        ev["items"] = [dict(zip(icols, r)) for r in conn.execute(
            "SELECT * FROM bundle_items WHERE evaluation_id=? ORDER BY rowid", (ev["id"],))]
        scols = [r[1] for r in conn.execute("PRAGMA table_info(bundle_item_sales)")]
        ev["sales"] = [dict(zip(scols, r)) for r in conn.execute(
            "SELECT * FROM bundle_item_sales WHERE evaluation_id=? OR (deal_id IS NOT NULL AND deal_id=?) ORDER BY id",
            (ev["id"], ev.get("deal_id")))]
        conn.row_factory = conn_rf
        for k in ("detection_json", "strategies_json", "summary_json"):
            ev[k[:-5]] = json.loads(ev.pop(k) or "null")
        return ev
    except Exception as e:
        if "no such table" in str(e):
            return None
        raise


def record_item_sale(conn, channel, amount, evaluation_id=None, deal_id=None, uid=None, fees=0.0, notes=""):
    """Registra una venta individual posterior (o que un artículo se conserva). Efectivo y vale son canales
    distintos y no se suman en los informes."""
    if channel not in SALE_CHANNELS:
        raise ValueError(f"canal desconocido: {channel}")
    if evaluation_id is None and not deal_id:
        raise ValueError("hace falta evaluation_id o deal_id")
    ensure_schema(conn)
    with conn:
        cur = conn.execute("INSERT INTO bundle_item_sales (evaluation_id, deal_id, uid, channel, amount, fees, notes) "
                           "VALUES (?,?,?,?,?,?,?)", (evaluation_id, deal_id, uid, channel, float(amount),
                                                       float(fees or 0), str(notes or "")[:300]))
    return cur.lastrowid


def realized_results(conn, deal_id=None, evaluation_id=None):
    """Resultados comerciales registrados: por canal (efectivo y vale por separado), neto de gastos."""
    ensure_schema(conn)
    rows = conn.execute("SELECT channel, SUM(amount), SUM(fees), COUNT(*) FROM bundle_item_sales WHERE "
                        "(? IS NOT NULL AND deal_id = ?) OR (? IS NOT NULL AND evaluation_id = ?) GROUP BY channel",
                        (deal_id, deal_id, evaluation_id, evaluation_id)).fetchall()
    return {r[0]: {"amount": _r(r[1]), "fees": _r(r[2]), "n": r[3], "net": _r((r[1] or 0) - (r[2] or 0))}
            for r in rows}


def rollback_schema(conn):
    """Vuelta atrás de la migración (solo si se pide expresamente): borra las tres tablas nuevas. El código anterior
    no las lee, así que también se pueden dejar sin borrar."""
    with conn:
        for sql in ROLLBACK_SQL:
            conn.execute(sql)
