"""Matcher de tokens con límites de palabra y negación. Sin dependencias ni E/S.

Criterio de diseño: una negación mal detectada solo envía el anuncio a la IA (cuesta una
llamada); un bloqueo falso pierde el chollo. Por eso la ventana de negación es corta (5
palabras) y se corta en los signos de puntuación.
"""
import re
import html
import unicodedata
from functools import lru_cache

NEG_CUE = re.compile(
    r"\b(sin|no|ni|nunca|nada de|ningun[oa]?|cero|libre de|jamas|sans|pas de|aucune?|senza|nessun[oa]?|without|free of)\b"
)
CLAUSE_BREAK = ".,;:!?\n"


_ELISION = re.compile(r"\b(?:[jldnsmct]|qu|dell|all|nell|sull|un)['’`´](?=\w)")
_FINAL_ACUTE = re.compile(r"(?<=\w)[áéíóú](?!\w)")


def norm(text: str) -> str:
    """Minúsculas, sin acentos y sin apóstrofos.

    Excepción: la vocal acentuada (acento agudo) al FINAL de palabra se conserva, porque ahí el
    acento distingue «compro/achète» (comprar) de «compró/acheté» (ya comprado). Medido en el replay
    de `deals`: sin esta excepción 6 alertas legítimas ("se compró nueva", "acheté en 2025") caían
    por las blacklists "compro" y "achete".
    """
    t = unicodedata.normalize("NFC", html.unescape(text or "").lower())
    keep = {}

    def _protect(m):
        keep[len(keep)] = m.group(0)
        return f"\ue000{len(keep) - 1}\ue001"

    t = _FINAL_ACUTE.sub(_protect, t)
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    t = re.sub(r"\ue000(\d+)\ue001", lambda m: keep[int(m.group(1))], t)
    t = _ELISION.sub(lambda m: m.group(0)[:-1] + " ", t)  # j'achète -> "j achete": la elisión no pega la palabra siguiente
    t = re.sub(r"[’'`´]", "", t)
    return re.sub(r"[ \t\r]+", " ", t)


@lru_cache(maxsize=8192)
def _pattern(token: str, prefix: bool = False) -> re.Pattern:
    words = norm(token).strip().split()
    body = r"[\s\-]+".join(re.escape(w) for w in words)
    if prefix and not (len(words) == 1 and len(words[0]) <= 4):
        # Identificación de modelo ("ipad 9" en "ipad 9th", "ipad 9ème"): solo límite izquierdo.
        return re.compile(rf"(?<!\w){body}")
    plural = r"(?:s|es)?" if len(words) == 1 and len(words[0]) >= 4 and words[0][-1].isalpha() else ""
    return re.compile(rf"(?<!\w){body}{plural}(?!\w)")


@lru_cache(maxsize=8192)
def _token_is_negative(token: str) -> bool:
    return bool(NEG_CUE.match(norm(token).strip()))


def _negated(text_n: str, start: int, window: int = 5) -> bool:
    pre = text_n[max(0, start - 80):start]
    cut = max(pre.rfind(ch) for ch in CLAUSE_BREAK)
    if cut >= 0:
        pre = pre[cut + 1:]
    return bool(NEG_CUE.search(" ".join(pre.split()[-window:])))


def has_token(text_n: str, token: str, negatable: bool = True, prefix: bool = False) -> bool:
    """True si hay al menos una aparición NO negada. text_n debe venir de norm().

    prefix=True: para identificar modelos (must_contain_any, topes por submodelo); los tokens de
    más de 4 caracteres o con espacios solo exigen límite izquierdo, como la subcadena anterior.
    """
    if negatable and _token_is_negative(token):   # "sin joycon", "no enciende" ya son negativos
        negatable = False
    return any(not negatable or not _negated(text_n, m.start()) for m in _pattern(token, prefix).finditer(text_n))


@lru_cache(maxsize=256)
def _prefilter(tokens: tuple) -> re.Pattern:
    """Unión de subcadenas de todos los tokens: si no casa, ningún token puede casar (barato)."""
    bodies = []
    for tk in tokens:
        words = norm(tk).strip().split()
        if words:
            bodies.append(r"[\s\-]+".join(re.escape(w) for w in words))
    return re.compile("|".join(bodies)) if bodies else re.compile(r"(?!x)x")


def first_token(text_n: str, tokens, negatable: bool = True, prefix: bool = False):
    """Primer token de `tokens` con aparición válida (ver has_token) o None. Descarte rápido
    con una sola regex antes de comprobar token a token."""
    tokens = tuple(tokens)
    if not _prefilter(tokens).search(text_n):
        return None
    for tk in tokens:
        if has_token(text_n, tk, negatable=negatable, prefix=prefix):
            return tk
    return None


# ---------------------------------------------------------------------------
# T1.2: clasificador determinista consola / juego suelto / accesorio suelto.
# Mira SOLO el título. Reglas del prototipo v2 (sonda de la auditoría del 11/11/2026, en el historial de git),
# validadas contra datos reales: atrapan el 57 % de los juegos/accesorios que hoy rechaza la IA y no
# pierden ninguna de las consolas reales alertadas. `unknown` sigue yendo a la IA.
# ---------------------------------------------------------------------------
_CC_STRONG = re.compile(r"\b(consola|console|konsole|hac-?001|heg-?001|hdh-?001|ctr-?001|spr-?001|red-?001|ktr-?001|jan-?001|pch-?[12]0\d\d|cfi-?[12]\d{3}|ags-?[01]01|oled|lite|v1|v2|slim|digital(e|a)?|lector|xl|ll|new ?3ds|new ?2ds|2ds ?xl|steam ?deck|rog ally|legion go|gba ?sp|advance ?sp|game ?boy micro|dsi ?xl|vita (1000|2000|slim|oled)|(1ere|primera|first|1a) (edicion|edition)|(edicion|edition|edizione) (digital(e)?|standard|estandar|disco|lector|slim|fat))\b")
_CC_WEAK = re.compile(r"\b(completa|completo|con caja|caja original|con dock|\d{2,4} ?(gb|go|tb|to)|portatil)\b")
_CC_GAME = re.compile(r"\b(juegos?|videojuegos?|jeux?|giochi|gioco|jogos?|games?|cartuchos?|cartouches?|cartucce|cartuccia|cartridge|deluxe|remaster(ed)?|goty|definitive|collection|trilogy|coleccionista|collector|zelda|mario|luigis?|pokemon|kirby|metroid|animal crossing|splatoon|smash|xenoblade|fire emblem|octopath|minecraft|sonic|hogwarts|fifa|fc ?2[4-9]|just dance|ring fit|tomodachi|yo-?kai|monster hunter|disgaea|god eater|jump force|tales of|persona \d|bayonetta|donkey kong|pikmin|layton|inazuma|dragon (ball|quest)|naruto|one piece|call of duty|gta|grand theft auto|red dead|spider-?man|god of war|uncharted|horizon|gran turismo|ghost of|assassins? creed|advance wars)\b")
_CC_ACC_FIRST = re.compile(r"^\W*(\d+\s*)?(accesorios?|accessoires?|accessori|joy-?cons?|mandos?|controllers?|manettes?|dualsense|dualshock|pro controller|fundas?|housse|custodia|dock|base de carga|cargador|chargeur|caricatore|volante|protector|carcasa|skin|bolsa|maletin|estuche|soporte|grip|auriculares|casque|cuffie|cable|adaptador|tarjeta|micro ?sd|lote (de )?(juegos|jogos|jeux|giochi)|pack (de )?juegos|lot de jeux)\b")
_CC_ACC_ANY = re.compile(r"\b(joy-?cons?|mandos?|controllers?|manettes?|dualsense|dualshock)\b")
_CC_BUNDLE = re.compile(r"(\+|&|\b(con|avec|with|pack|lote|bundle|et|y|e|and|plus|mas)\b)")
_CC_CONSOLE_WORD = re.compile(r"\b(consola|console)\b")
_CC_SWITCH2 = re.compile(r"\bswitch ?2\b")


def classify_console_listing(title: str, radar_id: str = "") -> str:
    """'console' | 'game_only' | 'accessory_only' | 'out_of_scope' | 'unknown' según el TÍTULO."""
    t = norm(title)
    if radar_id in ("switch_std_lite", "switch_oled") and _CC_SWITCH2.search(t):
        return "out_of_scope"                      # Switch 2 (consola o juego) no entra en radares de Switch 1
    strong, weak, bundle = bool(_CC_STRONG.search(t)), bool(_CC_WEAK.search(t)), bool(_CC_BUNDLE.search(t))
    if _CC_ACC_FIRST.search(t) and not _CC_CONSOLE_WORD.search(t):
        return "accessory_only"
    if _CC_GAME.search(t) and not strong and not bundle:
        return "game_only"
    if _CC_ACC_ANY.search(t) and not (strong or weak or bundle):
        return "accessory_only"
    return "console" if (strong or weak) else "unknown"


# ---------------------------------------------------------------------------
# 4B: motivos de rechazo estructurados y estables (radar_evaluations.reason_code). Solo etiquetan decisiones que ya
# toman las reglas existentes: nunca añaden ni quitan un rechazo. El código es estable y consultable; el detalle
# (token, prefijo, tope) va en radar_evaluations.reason.
# ---------------------------------------------------------------------------
REJECT_REASONS = {
    "price_out_of_range": "Precio fuera de rango",
    "category_mismatch": "Categoría o modelo incompatible",
    "missing_model": "Sin el modelo buscado en el texto",
    "submodel_cap": "Por encima del tope del submodelo",
    "accessory": "Accesorio",
    "loose_game": "Juego suelto",
    "not_main_product": "El título no es el producto del radar",
    "empty_box": "Embalaje vacío",
    "defective": "Averiado, para piezas o bloqueado",
    "wanted_ad": "Anuncio de demanda (compro, busco, cambio)",
    "insufficient_description": "Descripción insuficiente",
    "stale": "Antigüedad",
    "fraud_risk": "Fraude o riesgo",
    "digital_or_pirate": "Digital, cuenta o pirata",
    "ambiguous_identification": "Identificación ambigua",
    "blacklist": "Lista negra (otros)",
    "radar_disabled": "Radar desactivado",
    "already_alerted": "Ya avisado",
    "not_shippable": "Sin envío",
    "duplicate": "Duplicado semántico",
    "insufficient_margin": "Margen insuficiente (CeX previo)",
    "valuation": "Valoración insuficiente",
    "ai_prescreen": "Puerta 1 (IA, texto)",
    "ai_vision": "Visión (IA)",
    "unavailable": "Anuncio no disponible",
    "unclassified": "Salida sin clasificar",
}

# Categoría de cada token de lista negra (global o del radar). Solo lectura: el token sigue rechazando igual.
_BLACKLIST_CATEGORIES = (
    ("wanted_ad", ("busco", "compro", "cambio por", "cambio", "alquilo", "alquiler", "cherche", "achete", "achète",
                   "cerco", "scambio", "looking for", "wtb", "permuto")),
    ("empty_box", ("caja vacia", "caja vacía", "solo caja", "solo la caja", "boite vide", "boîte vide", "seule boite",
                   "seule boîte", "scatola vuota", "solo scatola", "empty box", "box only", "caja sola", "sin consola")),
    ("defective", ("para piezas", "no enciende", "averiado", "averiada", "bloqueado", "bloqueada", "mdm", "bypass",
                   "sin funcionar", "no funciona", "sin probar", "para reparar", "servicio tecnico",
                   "servicio técnico", "reparacion", "reparación", "pour pieces", "pour pièces", "ne s'allume pas",
                   "en panne", "bloqué", "bloquée", "per parti", "per pezzi", "non si accende", "guasto", "guasta",
                   "bloccato", "for parts", "not working", "faulty", "for repair", "icloud", "roto", "rota", "drift",
                   "pantalla rota", "despiece")),
    ("fraud_risk", ("virement", "bancaire", "bancaires", "bonifico", "whatsapp", "scrivetemi", "prima di acquistare",
                    "avant d'acheter", "avant d’acheter", "ne pas acheter", "non procedere", "non proced",
                    "aucune remise", "paypal", "bizum", "bancaria", "transferencia", "wasap")),
    ("accessory", ("solo funda", "solo carcasa", "cristal templado", "coque seule", "housse seule", "verre trempé",
                   "verre trempe", "solo custodia", "vetro temperato", "case only", "funda", "carcasa", "protector",
                   "mando", "cargador", "dock", "skin", "soporte")),
    ("digital_or_pirate", ("cartucho r4", "mig switch", "cuenta digital", "cuenta con juegos", "codigo digital",
                           "código digital", "r4", "flashcard", "pirata", "chip")),
)
_BLACKLIST_INDEX = {norm(tok).strip(): cat for cat, toks in _BLACKLIST_CATEGORIES for tok in toks}

def blacklist_reason(token) -> str:
    """Código de motivo de un token de lista negra (`blacklist` si no tiene categoría conocida)."""
    return _BLACKLIST_INDEX.get(norm(str(token or "")).strip(), "blacklist")


_SECRET_RE = re.compile(r"(key=|Bearer\s+|Bot\s+|/webhooks/\d+/)[A-Za-z0-9._\-]+")


def redact_secrets(s):
    """Oculta API keys (`key=`), tokens Bearer/Bot y tokens de webhook de un texto antes de imprimirlo."""
    return _SECRET_RE.sub(r"\1***", str(s))


# ==================== PREFIJOS DE TÍTULO QUE DELATAN UN ACCESORIO O UN JUEGO (A12-09) ====================
# Definición única: la usan core_engine.passes_filters y fraud_signals (antes había dos copias distintas y
# la de core_engine tapaba a la importada). Los prefijos de juego no se aplican en los radares que buscan juegos.
ACCESSORY_TITLE_PREFIXES = (
    "funda ", "funda para ", "carcasa ", "protector ", "caja ", "caja vacia", "caja vacía",
    "cargador ", "cable ", "soporte ", "adaptador ", "correa ", "bateria ", "batería ",
    "manual ", "instrucciones ", "estuche ", "bolsa ", "maletin ", "maletín ", "mochila ",
    "cristal ", "juego ", "juegos ", "videojuego ", "lote de juegos", "pack de juegos",
    "coque ", "housse ", "boite ", "boîte ", "chargeur ", "etui ", "étui ", "verre ",
    "sacoche ", "pochette ", "casque ", "manette ", "jeu ", "jeux ", "lot de jeux",
    "custodia ", "scatola ", "caricatore ", "pellicola ", "borsa ", "zaino ", "cuffie ",
    "gioco ", "giochi ", "lotto giochi", "capa ", "caixa ", "auriculares ",
    "case for ", "cover for ", "box for ", "charger for ", "bag for ", "game for ",
    "placa base ", "placa madre ", "motherboard ", "pantalla ", "display ", "repuesto ", "recambio ",
    "despiece ", "piezas ", "stickers ", "pegatinas ", "skin ", "vinilo "
)

GAME_TITLE_PREFIXES = (
    "juego ", "juegos ", "videojuego ", "lote de juegos", "pack de juegos",
    "jeu ", "jeux ", "lot de jeux", "gioco ", "giochi ", "lotto giochi", "game for ",
)


_PARTS_PREFIXES = ("placa base ", "placa madre ", "motherboard ", "pantalla ", "display ", "repuesto ", "recambio ",
                   "despiece ", "piezas ")
_EMPTY_BOX_PREFIXES = ("caja ", "caja vacia", "caja vacía", "boite ", "boîte ", "scatola ", "caixa ", "box for ")


def prefix_reason(title_l) -> str:
    """Código de motivo del prefijo de título que descarta el anuncio (ver excluded_title_prefixes)."""
    t = str(title_l or "").lower()
    if t.startswith(GAME_TITLE_PREFIXES):
        return "loose_game"
    if t.startswith(_EMPTY_BOX_PREFIXES):
        return "empty_box"
    if t.startswith(_PARTS_PREFIXES):
        return "defective"
    return "accessory"


# Radares de consolas y catálogo de títulos de juegos (antes en core_engine; definición única desde 4B).
CONSOLE_RADAR_IDS = {
    "new_3ds_family", "switch_oled", "switch_std_lite",
    "ps_vita", "retro_handhelds", "steam_deck_handhelds", "ps5_consoles_gta6",
    "switch2_consoles", "psp_consoles",
}

VIDEO_GAME_TITLES_AND_TOKENS = (
    "zelda", "ocarina", "majora", "tri force", "triforce", "between worlds", "breath of the wild",
    "tears of the kingdom", "skyward sword", "hyrule warriors", "professeur layton", "professor layton",
    "profesor layton", "pokemon", "pokémon", "mario kart", "super mario", "paper mario", "mario party",
    "mario & luigi", "mario et luigi", "luigi's mansion", "luigis mansion", "luigi mansion",
    "animal crossing", "tomodachi", "nintendogs", "kirby", "yo-kai", "yokai", "fire emblem",
    "dragon quest", "bravely", "metroid", "smash bros", "splatoon", "xenoblade", "bayonetta",
    "octopath", "persona ", "uncharted", "god of war", "killzone", "littlebigplanet", "tearaway",
    "gravity rush", "mortal kombat", "resident evil", "silent hill", "castlevania", "final fantasy",
    "kingdom hearts", "inazuma", "monster hunter", "donkey kong", "pikmin", "wario", "rayman",
    "minecraft", "assassin's creed", "assassins creed", "call of duty", "need for speed",
    "lego ", "sonic ", "sims ", "cooking mama", "rhythm paradise", "kid icarus", "starfox",
    "star fox", "detective pikachu", "miitopia", "ever oasis", "fantasy life", "story of seasons",
    "harvest moon", "rune factory", "shin megami", "etrian odyssey", "ace attorney", "phoenix wright",
    "danganronpa", "persona 4", "metal gear", "sly cooper", "jak and daxter", "ratchet", "borderlands",
    "fifa ", "fifa2", "fc 24", "fc 25", "pes ", "just dance", "ring fit", "switch sports",
    "arceus", "escarlata", "purpura", "violet", "scarlet", "espada", "escudo", "sword", "shield",
    "let's go", "lets go", "ultrasol", "ultraluna", "ultra sun", "ultra moon", "omega ruby",
    "alpha sapphire", "rubi omega", "zafiro alfa", "overcooked", "witcher", "wonderful 101",
    "puzzle bobble", "hogwarts legacy", "dark souls", "skyrim", "diablo", "cuphead", "hollow knight",
    "stardew valley", "it takes two", "subnautica", "terraria", "dragon ball", "naruto", "one piece",
    "grand theft auto", "red dead", "nba 2k", "blister", "remastered", "trilogy",
    "para nintendo switch", "pour nintendo switch", "per nintendo switch", "for nintendo switch",
    "para nintendo 3ds", "pour nintendo 3ds", "per nintendo 3ds",
    "jeu ", "jeux ", "gioco ", "giochi ", "videojuego", "casque ", "mochila ", "konix"
)


def is_game_radar(target) -> bool:
    """Radar cuyo producto buscado es un juego: config.json -> targets[].product_kind = "game"."""
    return isinstance(target, dict) and str(target.get("product_kind") or "").strip().lower() == "game"


# Radares de componentes de PC (placas base, cajas, disipadores...): el «repuesto» es el producto.
# config.json -> targets[].product_kind = "pc_component".
PC_COMPONENT_TITLE_PREFIXES = ("caja ", "placa base ", "placa madre ", "motherboard ")
PC_COMPONENT_WORDS = (
    "placa base", "placa madre", "motherboard", "carte mere", "carte mère", "scheda madre", "mainboard",
    "disipador", "ventilador interno", "fuente de alimentacion", "fuente de alimentación",
)


def is_pc_component_kind(product_kind) -> bool:
    return str(product_kind or "").strip().lower() == "pc_component"


def is_pc_component_radar(target) -> bool:
    """Radar cuyo producto es un componente suelto de PC: config.json -> targets[].product_kind = "pc_component"."""
    return isinstance(target, dict) and is_pc_component_kind(target.get("product_kind"))


def excluded_title_prefixes(target) -> tuple:
    """Prefijos que descartan un anuncio en este radar: sin los de juego si el radar busca juegos y
    sin los de componente («caja », «placa base ») si el radar busca componentes de PC."""
    if is_game_radar(target):
        return tuple(p for p in ACCESSORY_TITLE_PREFIXES if p not in GAME_TITLE_PREFIXES)
    if is_pc_component_radar(target):
        return tuple(p for p in ACCESSORY_TITLE_PREFIXES if p not in PC_COMPONENT_TITLE_PREFIXES)
    return ACCESSORY_TITLE_PREFIXES


# ---------------------------------------------------------------------------
# F0.2: texto mínimo y anonimizado para el histórico de aprendizaje (vision_verdicts, prescreen_decisions).
# Se guarda el título (no la descripción) sin datos de contacto: correos, URL, teléfonos, @usuarios ni
# números largos. Las características derivadas llevan versión (LEARNING_FEATURES_VERSION).
# ---------------------------------------------------------------------------
LEARNING_FEATURES_VERSION = 1

_ANON_RULES = (
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE), "<url>"),
    (re.compile(r"(?<!\w)@\w{2,}"), "<usuario>"),
    (re.compile(r"(?<![\w.,])(?:\+?\d[\s.\-]?){7,}\d(?![\w.,])"), "<numero>"),
)

_DESC_FLAGS = (
    ("defect", re.compile(r"\b(roto|rota|averiad[oa]|no funciona|no enciende|despiece|para piezas|defecto|grieta|rayad[oa])")),
    ("box", re.compile(r"\b(con caja|caja original|en su caja|completa|completo)\b")),
    ("no_box", re.compile(r"\b(sin caja)\b")),
    ("charger", re.compile(r"\b(con cargador|cargador incluido|cargador original)\b")),
    ("no_charger", re.compile(r"\b(sin cargador)\b")),
    ("bundle", re.compile(r"(\+|\b(lote|pack|juegos|con juego|mandos)\b)")),
)


def anonymize_listing_text(text, max_len=140):
    """Título sin datos de contacto ni identificadores, recortado a max_len."""
    t = html.unescape(str(text or "")).replace("\n", " ").strip()
    for rx, repl in _ANON_RULES:
        t = rx.sub(repl, t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:max_len]


def learning_features(title, price=None, radar_id="", description=None):
    """Características deterministas y reproducibles de un anuncio (versión LEARNING_FEATURES_VERSION)."""
    t = norm(title or "")
    feats = {
        "v": LEARNING_FEATURES_VERSION,
        "title_class": classify_console_listing(title or "", radar_id or ""),
        "n_title_words": len(t.split()),
        "title_has_bundle": bool(_CC_BUNDLE.search(t)),
        "price": round(float(price), 2) if price not in (None, "") else None,
    }
    if description is not None:
        d = norm(description or "")
        feats["desc_len"] = len(d)
        feats["desc_flags"] = sorted(name for name, rx in _DESC_FLAGS if rx.search(d))
    return feats


_REASON_CLASSES = (
    ("loose_game_or_accessory", re.compile(r"juego|accesori|mando|funda|cartucho|game|umd|solo la caja|caja vacia")),
    ("defect_or_parts", re.compile(r"\brot[oa]s?\b|defect|pieza|averi|no funciona|no enciende|repar|despiece|grieta")),
    ("price_or_scam", re.compile(r"precio|estafa|scam|sospech|fraude|falso|replica")),
    ("other_model", re.compile(r"modelo|otra consola|otro producto|no es|vita|ps4|ps3|3ds|lite|oled|switch 2")),
)


def reason_class(reason):
    """Clase aproximada (versionada con LEARNING_FEATURES_VERSION) de un motivo de rechazo de la IA."""
    r = norm(reason or "")
    if not r:
        return ""
    for name, rx in _REASON_CLASSES:
        if rx.search(r):
            return name
    return "other"


def ai_mode_off(target) -> bool:
    """4B (F1.4): radar de observación. `ai_mode: "off"` = cero llamadas de pago en cualquier camino
    (Puerta 1, visión, reintentos, embeddings, respaldos y avisos). Ausente o cualquier otro valor = normal."""
    return isinstance(target, dict) and str(target.get("ai_mode") or "").strip().lower() == "off"
