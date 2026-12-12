# -*- coding: utf-8 -*-
"""Clasificador determinista del anuncio según el tipo de radar (4B, F1.1). Sin dependencias ni E/S.

Pregunta una sola cosa: ¿qué se vende, a juzgar por el texto, y basta eso para decidir sin la Puerta 1? Reutiliza
la normalización y los catálogos de `text_rules` (negaciones, títulos de juegos, radares de consolas) y los tokens de
identidad de cada radar (`must_contain_any` de config.json). No toca precios ni reglas económicas.

Resultado (`Classification`):
    action  reject   rechazo suficientemente justificado por el texto (accesorio, juego suelto, embalaje, demanda,
                     averiado, otra categoría)
            advance  candidato claro: el título es solo el producto principal; podría saltarse la Puerta 1
            lot      posible lote con el producto principal (consola con juegos o accesorios, varios productos):
                     NUNCA se rechaza por texto; va a la IA como siempre
            ask_ai   ambiguo: consultar a la IA
    kind     qué parece: main_product | accessory | loose_game | games_lot | lot | empty_box | defective |
             wanted_ad | merch | pirate | other_category | ambiguous
    reason   código estable (text_rules.REJECT_REASONS) o motivo positivo
    evidence [(fuente, señal)] que justifican la decisión
    rules_version  versión de estas reglas (se guarda con cada decisión en sombra)

Diseño (sesgo deliberado): un rechazo falso pierde un chollo; una duda cuesta una llamada barata. Por eso solo se
rechaza sin ninguna señal del producto principal y sin conector de lote hacia él; cualquier combinación de producto y
extras, cantidad o título genérico va a `lot` o `ask_ai`. El clasificador NO es una probabilidad: no hay puntuación.

Modo sombra: el escáner lo calcula y lo guarda junto a la decisión real; solo decide si config.json → classifier lo
activa (ver `policy`). La activación es reversible sin desplegar.
"""
import re
from dataclasses import dataclass, field

from text_rules import (norm, has_token, first_token, NEG_CUE, CONSOLE_RADAR_IDS, VIDEO_GAME_TITLES_AND_TOKENS,
                        is_game_radar, is_pc_component_radar)

RULES_VERSION = "clf-2026.12.12.1"

ACTIONS = ("reject", "advance", "lot", "ask_ai")

# ---------------------------------------------------------------------------------------------------------------
# Vocabulario (minúsculas y sin acentos: se compara contra text_rules.norm). ES, FR, IT, PT, EN, DE.
# ---------------------------------------------------------------------------------------------------------------
_WANTED_HEAD = re.compile(r"^\W*(busco|compro|cambio|permuto|cherche|recherche|achete|cerco|compro|scambio|"
                          r"looking for|wtb|suche|ricerco)\b")
_EMPTY_BOX = re.compile(r"\b(cajas? vacias?|solo (la )?caja|caja sin (la )?consola|"
                        r"boites? vides?|seule boite|boite seule|boite uniquement|scatol[ae] vuot[ae]|solo scatola|"
                        r"empty box|box only|only box|caixa vazia|solo (el )?manual|manual (solo|suelto)|"
                        r"notice seule|solo custodia)\b")
_BOX_HEAD = re.compile(r"^\W*(cajas?|box|boites?|scatol[ae]|caixas?|packaging|embalaje)\b")
_DEFECT = re.compile(r"\b(para piezas|para repuestos?|para reparar|pour pieces?|per (ricambi|pezzi|parti)|"
                     r"for parts|hs|h s|ne s allume pas|en panne|no funciona|no enciende|averiad[oa]s?|"
                     r"rot[oa]s?|rott[oa]|cass[oa]|kaputt|broken|faulty|not working|non funzionante|"
                     r"non si accende|guast[oa]|bloquead[oa]|bloccat[oa]|bloque[e]?|pantalla rota|ecran casse|"
                     r"despiece)\b")
# 5B.1: «leggere descrizione», «lire l'annonce»: pide leer, no afirma una avería («Funzionante Leggere Descrizione»).
# No rechaza por sí sola; impide saltarse la Puerta 1 y no cuenta como palabra de un juego u otro producto.
_READ_DESC = re.compile(r"\b(leggere (bene )?(info|(la )?descrizione)|lire (bien )?l annonce)\b")
# 5B.1: motivos precisos (solo cambian la etiqueta de un rechazo ya decidido, nunca la acción)
_MANUAL_HEAD = re.compile(r"^(libretto|libretti|manuale|manuali|manuel|manual|notice|istruzioni|instrucciones|"
                          r"handleiding|anleitung|bedienungsanleitung|instruction (manual|booklet))\b")
_STORAGE_BAG = re.compile(r"\b(opbergtas|draagtas|draagkoffer|tragetasche|aufbewahrungstasche)\b")
# Conectores de lote (con algo detrás): "+", "con", "y", "avec", "with", "pack", "lote", "bundle", cantidades
# «y / e / et / and» no cuentan: unen colores o adjetivos («viola e arancione») más que productos.
_LOT_WORD = re.compile(r"(\+|&|\b(con|avec|with|mit|met|com|mas|incluye|incluyendo|inclus|incluso|include[sd]?|"
                       r"pack|lote|lot|lots|lotto|bundle|conjunto|kit|regalo|cadeau|offert[oe]?)\b)")
_QUANTITY = re.compile(r"\b(\d+\s*(x|uds?|unidades|piezas|pcs|stuks|pz)\b|x\s*\d+\b|\d+\s+(juegos|jeux|giochi|"
                       r"games|jogos|spiele|consolas|consoles|mandos|manettes))")
_GAME_WORD = re.compile(r"\b(juegos?|videojuegos?|jeux?|jeu video|giochi|gioco|videogiochi|jogos?|games?|spiele|"
                        r"spellen|umd|cartuchos?|cartouches?|cartucc[ei]a?|cartridge|pegi|precintad[oa]|"
                        r"sous blister|blister|remaster(ed)?|deluxe|goty|trilogy|trilogia|anthology|collection)\b")
_GAMES_PLURAL = re.compile(r"\b(juegos|jeux|giochi|jogos|games|spiele|cartuchos|cartouches)\b")
_EDITION = re.compile(r"\b(edicion|edition|edizione|limitad[ao]|limited|special|especial|speciale|"
                      r"pack consola|bundle)\b")
_ACCESSORY_NOUNS = (
    "joy con", "joycon", "joy cons", "joycons", "mando", "mandos", "manette", "manettes", "controller", "controllers",
    "controle", "gamepad", "pro controller", "dualshock", "dualsense", "funda", "fundas", "housse", "etui", "custodia",
    "guscio", "coque", "cover", "case", "carcasa", "skin", "sticker", "stickers", "pegatina", "pegatinas",
    "cargador", "cargadores", "chargeur", "chargeurs", "caricatore", "caricabatterie", "alimentador", "charger",
    "cable", "cables", "cavo", "dock", "base de carga", "base", "soporte", "support", "supporto", "stand",
    "protector", "protectores", "cristal templado", "verre trempe", "pellicola", "camara", "camera", "go cam",
    "gps", "altavoz", "altavoces", "speaker", "enceinte", "auriculares", "casque", "cuffie", "headset",
    "bateria", "batterie", "batteria", "battery", "tarjeta de memoria", "tarjetas de memoria", "tarjeta sd", "memory stick", "micro sd", "microsd",
    "carte memoire", "scheda di memoria", "scheda sd", "grip", "grips", "volante", "volant", "correa", "dragonne", "bolsa", "sacoche",
    "pochette", "borsa", "estuche", "maletin", "valigetta", "mochila", "decoracion", "decoration", "lector nfc",
    "nfc", "amiibo", "teclado", "keyboard", "clavier", "tastiera", "magic keyboard", "combo touch", "smart folio",
    "folio", "pencil", "lapiz", "stylet", "penna", "raton", "mouse", "souris", "hub", "adaptador", "adaptateur",
    "adattatore", "repuesto", "recambio", "pieza", "boton", "botones", "joystick", "stick", "palanca",
    "pantalla", "ecran", "schermo", "carcasa trasera", "tapa", "flex", "ventilador", "shell", "accesorios",
    "accesorio", "accessoires", "accessoire", "accessori", "accessorio", "accessories", "accessory", "oplader",
    "hoes", "tas", "lader", "cinturini", "correas", "strap", "straps", "funda protectora", "station", "docking",
    "chargeur secteur", "alimentatore", "fotocamera", "webcam", "go cam", "gocam", "adattatore", "cartao", "cartao de memoria", "memory card", "sd card",
)
_ACCESSORY_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in sorted(_ACCESSORY_NOUNS, key=len, reverse=True))
                           + r")s?\b")
_MERCH = re.compile(r"\b(figuras?|figurines?|figure|figurina|peluches?|plush|cartas?|card|cards|tcg|booster|"
                    r"sobres?|poster|posters|camisetas?|t shirt|tshirt|taza|mug|llaveros?|porte cles|guias?|"
                    r"guide|libro|livre|libri|album|comic|manga|lamina|puzzle|lego|funko|cojin|reloj|lampara)\b")
_PIRATE = re.compile(r"\b(repro|reproduccion|reproduction|riproduzione|replica|copia|copie|bootleg|fake|custom|"
                     r"no original|non original|pirata|r4|r4i|flashcard|flash cart|everdrive|ez flash|ezflash|"
                     r"sky3ds|mig switch|sx core|hwfly)\b")
_PC_COMPLETE = re.compile(r"\b(pc completo|ordenador completo|torre completa|pc gaming|pc gamer|portatil|laptop|"
                          r"ordinateur|notebook|nas completo)\b")
# Palabras que no dicen qué se vende (marca, plataforma, estado, color, venta, relleno): el "resto" del título que
# no está aquí, en los tokens del radar ni en un catálogo es lo que hace sospechar de un juego u otro producto.
_FILLER = set("""
nintendo sony apple microsoft valve asus lenovo playstation play station portable portatil portatile portable
consola console konsole consolle videoconsola console de jeux game boy gameboy advance color colour pocket micro sp dsi
ds 3ds 2ds new xl ll lite light oled v1 v2 switch psp vita psvita ps ps1 ps2 ps3 ps4 ps5 steam deck rog ally
legion go slim fat street e1000 e1004 1000 1004 2000 2004 3000 3004 n1000 1001 2001 1100 2016 2017 2018 2019 2020
2021 2022 2023 2024 2025 pch hac heg hdh ctr spr red ktr jan ags 001 101 tm
de del la el los las le les un una une uno con avec with y e et and en in per para pour for por the il lo i da di
du des al a o ou or of mi my mon ma su sa ses
negra negro noire noir black nera nero blanca blanco blanche blanc white bianca bianco rosa rose pink azul bleu
blue blu azzurro rojo roja rouge red rosso rossa gris grey gray grigio plata silver argent argento verde vert green
turquesa turquoise turchese coral neon morado morada violet viola purple amarillo amarilla jaune yellow giallo
naranja orange arancione dorado dorada gold oro metal metallic metalizado edicion edition edizione
nueva nuevo nuevas nuevos neuve neuf nuova nuovo new usada usado usata usato occasion segunda mano buen bon buon
estado etat stato perfecto perfecta parfait perfetto perfetta impecable impeccable excelente excellent ottimo
ottima como comme come muy tres molto casi quasi funciona funcionando funcional fonctionne fonctionnelle
funzionante funzionanti working works completa completo complete complet completta original originale originali
originales precintada sigillata scellee caja box boite scatola con su sin sans senza without incluido incluida
inclus incluso cargador vendo vends vendesi venta sell selling ocasion oferta offre urgente urge pal ita esp fr
eu uk version versao primera premiere prima generation generacion generazione first gen modelo model modele
modello estandar standard classique clasica clasico classic classica gb go to tb gigas memoria memoire 32gb 64gb
128gb 256gb 512gb 1tb 16gb 8gb 4gb 32 64 128 256 512 tbe tres bon etat bueno buena nitendo nintendo nintento
swich swicht switche switch1 switch2 pequeno pequena regalo nouvelle nouveau nouvel jamais utilise utilisee
utilizzata utilizzato poco pocos peu vendre vente prix precio prezzo negociable negociables negoziabile trattabile
werkt nog conditie condition conditions condizioni condiciones top ensemble fonctionnelle fonctionnel funzionate perfettamente
perfectamente parfaitement argentata argentato nere neri rossa grigia grigio bianche azzurra celeste lilla
garantie garantia garanzia factura facture fattura ticket envio envoi spedizione gratis gratuit consolle seminueva
seminuevo semi nuovissima nuovissimo intacta intacto mint used good great like
""".split())
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class Classification:
    action: str
    kind: str
    reason: str
    radar_kind: str
    evidence: tuple = field(default_factory=tuple)
    rules_version: str = RULES_VERSION

    def as_dict(self):
        return {"v": self.rules_version, "action": self.action, "kind": self.kind, "reason": self.reason,
                "radar_kind": self.radar_kind, "evidence": [list(e) for e in self.evidence][:6]}


def radar_kind(target) -> str:
    """console | game | pc_component | other, a partir de product_kind y del id del radar."""
    if is_game_radar(target):
        return "game"
    if is_pc_component_radar(target):
        return "pc_component"
    t = target if isinstance(target, dict) else {}
    if str(t.get("product_kind") or "").lower() == "console" or t.get("id") in CONSOLE_RADAR_IDS:
        return "console"
    return "other"


def _identity_tokens(target):
    """Tokens que identifican el producto del radar (must_contain_any y topes por submodelo)."""
    t = target if isinstance(target, dict) else {}
    toks = [str(x) for x in (t.get("must_contain_any") or []) if str(x).strip()]
    for cap in (t.get("submodel_price_caps") or []):
        if isinstance(cap, dict):
            toks += [str(x) for x in (cap.get("match_any") or []) if str(x).strip()]
    return tuple(dict.fromkeys(toks))


# Evidencia FUERTE de que se vende la consola: la palabra o un código de modelo. DÉBIL: el modelo o la capacidad
# («oled», «lite», «xl», «slim», «64 gb»), que también aparecen en accesorios y juegos para ese modelo.
_STRONG_CONSOLE = re.compile(
    r"\b(consola|consolas|console|consoles|konsole|consolle|videoconsola|hac 001|heg 001|hdh 001|ctr 001|spr 001|"
    r"red 001|ktr 001|jan 001|pch [12]0\d\d|cfi [12]\d{3}|ags [01]01|psp [123]00[04]|psp e100[04]|n3ds|n2ds)\b")
_WEAK_CONSOLE = re.compile(
    r"\b(oled|lite|light|xl|ll|slim|v1|v2|steam deck|rog ally|legion go|gba sp|advance sp|game ?boy micro|dsi xl|"
    r"new 3ds|new 2ds|psp go|psp street|\d+ ?(gb|go|tb|to)|portatil|portatile|handheld|1000|2000|3000)\b")
# Accesorio PARA un modelo: «funda para Switch Lite», «carte mémoire pour PS Vita», «cover for 3DS XL»
_FOR = re.compile(r"\b(para|pour|per|for|compatible|compatibile|kompatibel|voor|fur)\b")


def _prepare(title):
    """norm() + uniones que no son conectores de lote («joy con» -> «joycon»)."""
    t = norm(title or "").strip()
    t = re.sub(r"\b[jy]oy[\s\-]?cons?\b", "joycon", t)
    t = t.replace("t-shirt", "tshirt")
    return re.sub(r"[\-_/|–—:()\[\]\"“”«»!?,.]+", " ", t)


def _main_evidence(t, kind, id_tokens):
    """(fuerte, débil, token de identidad del radar) del producto principal en el título."""
    strong = _STRONG_CONSOLE.search(t) if kind == "console" else None
    weak = _WEAK_CONSOLE.search(t) if kind == "console" else None
    tok = first_token(t, id_tokens, negatable=False, prefix=True) if id_tokens else None
    return strong, weak, tok


_LEAD_STRIP = re.compile(r"^(\W|\d+|nintendo|sony|apple|logitech|microsoft|valve|asus|lenovo|official|original|"
                         r"oficial|officiel|ufficiale|genuine|nuevo|nueva|neuf|neuve|nuovo|nuova|new|vendo|vends|je|une|un|una|uno|"
                         r"mon|ma|mi|my|verkaufe|la|le|les|el|il|lo|the|portable|[a-z]|"
                         r"vendesi|venta|sell|rare|raro|rara|super|precintado|nuevo precintado|sealed|playstation|"
                         r"play station)\s+")


def _strip_lead(t):
    s = re.sub(r"^[\W_]+", "", t)
    prev = None
    while prev != s:
        prev = s
        s = _LEAD_STRIP.sub("", s)
    return s


def _head_accessory(t):
    """Accesorio en cabeza del título (tras quitar emojis, marca y «par de / lote de»)."""
    s = _strip_lead(t)
    s = re.sub(r"^(par de|pareja de|paire de|coppia( di)?|pair of|pack( de)?|lote( de)?|lots?( de)?|lotto( di)?|"
               r"set( de)?|kit( de)?|\d+)\s+", "", s)
    s = _strip_lead(s)
    m = _ACCESSORY_RE.match(s)
    return m.group(1) if m else None


def _starts_with_product(t, id_tokens, kind):
    """¿Empieza el título por el producto (plataforma o modelo) tras quitar marca y adornos? «Nintendo Switch 2
    Noire – Magnifique…» sí; «Chicory A Colorful Tale Nintendo Switch» no (patrón típico de un juego suelto)."""
    s = _strip_lead(t)
    if kind == "console" and (_STRONG_CONSOLE.match(s) or _WEAK_CONSOLE.match(s)):
        return True
    for tok in id_tokens:
        n = norm(tok).strip()
        if n and re.match(r"(?<!\w)" + re.escape(n), s):
            return True
    return bool(re.match(r"(switch|psp|ps vita|psvita|vita|3ds|2ds|ds|game ?boy|gba|ipad|mac|steam)\b", s))


def _residue(t, id_tokens):
    """Palabras del título que no son plataforma, marca, estado, color, relleno ni tokens del radar."""
    ids = set()
    for tok in id_tokens:
        ids.update(_TOKEN_RE.findall(norm(tok)))
    out = []
    for w in _TOKEN_RE.findall(t):
        if w in _FILLER or w in ids or w.isdigit() or len(w) <= 2:
            continue
        out.append(w)
    return out


_HEAD_LOT = re.compile(r"^\W*(pack|lote|lot|lots|lotto|kit|set|bundle|conjunto)\b\s*(de|di|of)?\s*")


def _lot_towards_main(t, id_tokens, kind, strong):
    """¿Puede ser un lote CON el producto principal? (protege del rechazo). Hace falta un conector interior y, además,
    señal del producto: en consolas, la palabra «consola» o un código de modelo, o que el título empiece por el
    producto («Switch + juegos»), o que el producto empiece justo después del conector («funda + Switch Lite»).
    La plataforma sola no basta: todo accesorio o juego la nombra («Mando Switch + juego»), y un «Pack/Lote» en
    cabeza seguido de accesorios o juegos es un lote de accesorios o de juegos. Una cantidad sola tampoco basta."""
    body = _HEAD_LOT.sub("", t)
    m = _LOT_WORD.search(body)
    if kind == "console":
        if strong:
            return bool(m or _QUANTITY.search(t) or body != t)
        if not m:
            return False
        if _starts_with_product(body, id_tokens, kind):  # «Switch + juegos», «Pack Nintendo Switch + 3 juegos»
            return True
        return _starts_with_product(body[m.end():].strip(), id_tokens, kind)
    if not (m or body != t):
        return False
    return bool(id_tokens and first_token(t, id_tokens, negatable=False, prefix=True))


def _id_before_for(t, id_tokens):
    """¿Aparece un token del radar antes del primer «para / pour / for…»? (o no hay «para»)."""
    f = _FOR.search(t)
    limit = f.start() if f else len(t)
    for tok in id_tokens:
        n = norm(tok).strip()
        m = re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", t) if n else None
        if m and m.start() < limit:
            return True
    return False


def _accessory_in(t):
    """Primer accesorio NO negado del título («sin cargador», «sans chargeur» no cuentan)."""
    for m in _ACCESSORY_RE.finditer(t):
        if has_token(t, m.group(1)):
            return m.group(1)
    return None


_GAME_TITLE_RE = re.compile(r"(?<!\w)(" + "|".join(re.escape(norm(g).strip()) for g in sorted(
    {g for g in VIDEO_GAME_TITLES_AND_TOKENS if len(norm(g).strip()) >= 4 and not norm(g).strip().startswith(
        ("para ", "pour ", "per ", "for ", "jeu", "jeux", "gioco", "giochi", "videojuego", "casque", "mochila",
         "konix", "blister", "remastered", "trilogy"))}, key=len, reverse=True)) + r")(?!\w)")


def _desc_signals(d):
    """Señales de la descripción (solo refuerzan; nunca rechazan por sí solas un título con producto principal)."""
    sig = []
    if d:
        m = _DEFECT.search(d)
        if m and has_token(d, m.group(0)):
            sig.append(("description", "defect:" + m.group(0)))
        m = _EMPTY_BOX.search(d)
        if m and has_token(d, m.group(0)):
            sig.append(("description", "empty_box:" + m.group(0)))
        m = _READ_DESC.search(d)
        if m:
            sig.append(("description", "read_description:" + m.group(0)))
    return sig


# 5A: inclusión EXPLÍCITA del producto principal en la descripción («Incluye consola PSP 3000 y 5 juegos»,
# «Consola incluida»). Contradice un rechazo por el título (funda, caja vacía, juego): se deriva a la IA. Solo verbos o
# participios de inclusión: «compatible con la consola», «funda para consola PSP 3000» o «no incluye consola» no
# cuentan, y una plataforma sola («incluye 2 juegos de Switch») tampoco en un radar de consolas.
_INCL_BEFORE = re.compile(
    r"\b(incluye|incluyen|incluyo|incluimos|se incluye|incluido|incluida|incluidos|incluidas|viene con|vienen con|"
    r"se vende con|se venden con|va con|lleva|trae|junto con|junto a|inclut|inclus|incluse|comprend|comprenant|"
    r"include|includes|including|included|comes with|inclui|incluindo|vem com|incluso|inclusa|compreso|compresa|"
    r"comprende|insieme a|inklusive|inkl|enthalt)\b")
_INCL_AFTER = re.compile(r"^\s*(?:[a-z0-9]+\s+){0,2}?(incluid[oa]s?|inclus[ea]?s?|incluso|inclusa|included|"
                         r"compres[oa]|enthalten)\b")
_INCL_BLOCK = re.compile(r"\b(para|pour|per|for|compatible|compatibile|kompatibel|fur|sin|no|ni|sans|pas|senza|non|"
                         r"without|not|nicht|kein[e]?)\b")
_GAME_NOUN = re.compile(r"\b(juegos?|videojuegos?|cartuchos?|cartouches?|jeux?|giochi|gioco|cartucc[ei]a?|games?|"
                        r"cartridges?|jogos?|spiele)\b")
# Rechazos por el título que la inclusión explícita del producto en la descripción puede contradecir. No: defectuoso,
# pirata ni anuncio de búsqueda (la descripción no los desmiente).
_OVERRIDABLE = frozenset({"accessory", "empty_box", "loose_game", "category_mismatch", "not_main_product"})


def _main_noun_matches(clause, kind, ids):
    """Menciones del producto principal en una cláusula: en consolas solo la palabra «consola» o un código de modelo
    (la plataforma sola la nombran también accesorios y juegos); en juegos, «juego/cartucho» o un token del radar; en el
    resto, los tokens del radar."""
    if kind == "console":
        return list(_STRONG_CONSOLE.finditer(clause))
    found = list(_GAME_NOUN.finditer(clause)) if kind == "game" else []
    for tok in ids:
        n = norm(tok).strip()
        if n:
            found += list(re.finditer(r"(?<!\w)" + re.escape(n) + r"(?!\w)", clause))
    return sorted(found, key=lambda m: m.start())


def main_product_included(description, kind, ids):
    """Evidencia («incluye consola», «consola incluida») de que el anuncio INCLUYE el producto principal según la
    descripción, o None. Por cláusulas (la puntuación corta), con verbo o participio a ≤ 3 palabras del producto, sin
    negación ni «para/compatible» entre medias."""
    d = norm(description or "")[:1500]
    if not d.strip():
        return None
    for clause in re.split(r"[.;:!?\n]+", d):
        clause = re.sub(r"[\-_/|–—()\[\]\"“”«»,]+", " ", clause)
        clause = re.sub(r"\s+", " ", clause).strip()
        if not clause:
            continue
        for m in _main_noun_matches(clause, kind, ids):
            pre_words = clause[:m.start()].split()[-4:]
            pre = " ".join(pre_words)
            v = None
            for v in _INCL_BEFORE.finditer(pre):
                pass  # el verbo más cercano al producto
            if v is not None:
                between = pre[v.end():]
                if not _INCL_BLOCK.search(between) and not NEG_CUE.search(" ".join(pre[:v.start()].split()[-2:])):
                    return f"{v.group(1)} {m.group(0)}"
            a = _INCL_AFTER.match(clause[m.end():])
            if a and not _INCL_BLOCK.search(clause[m.end():m.end() + a.start(1)]) \
                    and not NEG_CUE.search(" ".join(pre_words[-2:])):
                return f"{m.group(0)} {a.group(1)}"
    return None


def classify(title, description="", target=None) -> Classification:
    """Clasifica un anuncio para el radar `target` (dict de config.json). Puro y determinista.

    5A: si el título llevaría a un rechazo (accesorio, embalaje, juego, categoría) pero la descripción dice
    explícitamente que el producto principal va incluido, la evidencia es contradictoria y decide la IA."""
    c = _classify_text(title, description, target)
    t = _prepare(title)
    if c.action == "advance" and _READ_DESC.search(t):
        c = Classification("ask_ai", c.kind, "description_signal", c.radar_kind,
                           c.evidence + (("title", "pide leer la descripción"),))
    elif c.action == "reject" and c.reason in ("loose_game", "not_main_product") and c.radar_kind == "console":
        m = _MANUAL_HEAD.match(_strip_lead(t)) or _STORAGE_BAG.search(t)
        if m:
            c = Classification("reject", "accessory", "accessory", c.radar_kind, (("title", m.group(0)),))
    if c.action == "reject" and c.reason in _OVERRIDABLE and description:
        inc = main_product_included(description, c.radar_kind, _identity_tokens(target))
        if inc:
            return Classification("ask_ai", "lot", "main_product_in_description", c.radar_kind,
                                  tuple(c.evidence[:1]) + (("description", inc),))
    return c


def _classify_text(title, description="", target=None) -> Classification:
    kind = radar_kind(target)
    t = _READ_DESC.sub(" ", _prepare(title)).strip()
    d = _prepare(description or "")[:1500]
    ids = _identity_tokens(target)

    def out(action, what, reason, *evidence):
        return Classification(action, what, reason, kind, tuple(e for e in evidence if e))

    if not t:
        return out("ask_ai", "ambiguous", "ambiguous_identification", ("title", "vacío"))

    m = _WANTED_HEAD.search(t)
    if m:
        return out("reject", "wanted_ad", "wanted_ad", ("title", m.group(1)))

    strong, weak, id_tok = _main_evidence(t, kind, ids)
    lot_main = _lot_towards_main(t, ids, kind, strong)
    desc_sig = _desc_signals(d)
    desc_console = bool(_STRONG_CONSOLE.search(d)) if kind in ("console", "game") else False

    m = _EMPTY_BOX.search(t)
    if m and has_token(t, m.group(0)):
        # 5A: «PSP con 5 juegos y caja vacía», «Nintendo Switch con caja vacía de Mario»: el título empieza por el
        # producto y la caja vacía va detrás de un conector de lote: puede ser un extra del lote, no el embalaje solo
        if (strong or _starts_with_product(t, ids, kind)) and _LOT_WORD.search(t[:m.start()]):
            return out("ask_ai", "lot", "possible_lot", ("title", "producto + " + m.group(0)))
        return out("reject", "empty_box", "empty_box", ("title", m.group(0)))
    if _BOX_HEAD.search(t) and not strong and not lot_main and kind != "pc_component":
        return out("reject", "empty_box", "empty_box", ("title", _BOX_HEAD.search(t).group(1)))

    m = _DEFECT.search(t)
    if m and has_token(t, m.group(0)):
        if lot_main or _QUANTITY.search(t):
            return out("lot", "lot", "possible_lot_with_defect", ("title", m.group(0)))
        return out("reject", "defective", "defective", ("title", m.group(0)))

    if kind == "game":
        return _classify_game(t, out, strong, id_tok, ids, desc_sig)
    if kind == "pc_component":
        m = _PC_COMPLETE.search(t)
        if m and not _LOT_WORD.search(t):
            return out("reject", "other_category", "category_mismatch", ("title", m.group(0)))
        return out("ask_ai", "ambiguous", "ambiguous_identification", ("radar", "pc_component"), *desc_sig)

    head_acc = _head_accessory(t)
    acc = _accessory_in(t)
    acc_for = bool(acc and _FOR.search(t[t.find(acc):]))
    game_hit = _GAME_WORD.search(t) or _GAME_TITLE_RE.search(t)
    merch = _MERCH.search(t)
    starts = _starts_with_product(t, ids, kind)
    lot_word = bool(_LOT_WORD.search(_HEAD_LOT.sub("", t)))

    pirate = _PIRATE.search(t)
    if pirate and has_token(t, pirate.group(0)) and not strong and kind == "console":
        return out("reject", "pirate", "digital_or_pirate", ("title", pirate.group(0)))
    if (head_acc or acc_for) and kind == "other" and _id_before_for(t, ids):
        head_acc, acc_for = None, False  # «Volante Logitech G29 para PS4»: el modelo del radar va antes del «para»: es el producto
    if (head_acc or acc_for) and not strong:
        if lot_main:  # «funda + Switch Lite»: puede llevar la consola; que decida la IA
            return out("ask_ai", "lot", "possible_lot", ("title", "accesorio + producto"))
        return out("reject", "accessory", "accessory", ("title", ("head:" if head_acc else "for:") + (head_acc or acc)))
    if merch and not strong and not lot_main and not game_hit:
        return out("reject", "merch", "category_mismatch", ("title", merch.group(0)))

    if kind == "console":
        if strong or (weak and (starts or not game_hit)):
            ev = ("title", (strong or weak).group(0))
            if lot_main or game_hit or acc or _QUANTITY.search(t):
                return out("lot", "lot", "possible_lot", ev,
                           ("title", game_hit.group(0) if game_hit else (acc or "cantidad")))
            residue = _residue(t, ids)
            if residue:
                return out("ask_ai", "ambiguous", "ambiguous_identification", ev, ("title", " ".join(residue[:4])))
            if desc_sig:
                return out("ask_ai", "main_product", "description_signal", ev, *desc_sig)
            return out("advance", "main_product", "clean_main_product", ev)
        # Sin señal de consola en el título: un posible lote con la consola se protege, pero sin evidencia fuerte
        # no es un candidato a flash: consultar a la IA
        if lot_main or desc_console:
            return out("ask_ai", "lot", "possible_lot", ("title" if lot_main else "description", "conector o consola"))
        if _EDITION.search(t):
            return out("ask_ai", "ambiguous", "possible_special_edition", ("title", _EDITION.search(t).group(0)))
        if _GAMES_PLURAL.search(t) and not starts and (lot_word or _QUANTITY.search(t) or _HEAD_LOT.match(t)):
            return out("reject", "games_lot", "loose_game", ("title", "lote:" + _GAMES_PLURAL.search(t).group(0)))
        residue = _residue(t, ids)
        if game_hit and not starts:
            return out("reject", "loose_game", "loose_game", ("title", game_hit.group(0)),
                       ("title", " ".join(residue[:4])) if residue else None)
        if acc and not starts:
            return out("reject", "accessory", "accessory", ("title", acc))
        if len(residue) >= 2 and not starts:
            # 5B.1: sin ninguna señal de juego no se puede afirmar que lo sea (una llanta, una bolsa, un manual…)
            return out("reject", "other_category", "not_main_product", ("title", "residue:" + " ".join(residue[:4])))
        if not residue and id_tok and not game_hit and not acc:
            # Solo la plataforma ("Nintendo Switch", "Sony PSP"): consola sin adjetivos
            if desc_sig:
                return out("ask_ai", "main_product", "description_signal", ("title", id_tok), *desc_sig)
            return out("advance", "main_product", "clean_main_product", ("title", id_tok))
        return out("ask_ai", "ambiguous", "ambiguous_identification",
                   ("title", " ".join(residue[:4]) or (game_hit.group(0) if game_hit else acc) or t[:40]))

    # Otros productos (Apple, cámaras...): el producto principal lo dan los tokens del radar
    if id_tok:
        if lot_main or acc:
            return out("lot" if lot_main else "ask_ai", "lot" if lot_main else "ambiguous",
                       "possible_lot" if lot_main else "ambiguous_identification", ("title", id_tok))
        return out("ask_ai", "main_product", "main_product_unverified", ("title", id_tok), *desc_sig)
    if acc and not lot_word:
        return out("reject", "accessory", "accessory", ("title", acc))
    return out("ask_ai", "ambiguous", "ambiguous_identification", ("title", t[:40]))


def _classify_game(t, out, strong, id_tok, ids, desc_sig):
    """Radar de juegos: el juego original es el producto."""
    m = _PIRATE.search(t)
    if m and has_token(t, m.group(0)):
        return out("reject", "pirate", "digital_or_pirate", ("title", m.group(0)))
    if _STRONG_CONSOLE.search(t):
        return out("lot", "lot", "possible_lot", ("title", "consola"))
    m = _MERCH.search(t)
    if m and not _GAME_WORD.search(t):
        return out("reject", "merch", "category_mismatch", ("title", m.group(0)))
    head_acc = _head_accessory(t)
    if head_acc and not _GAME_WORD.search(t):
        return out("reject", "accessory", "accessory", ("title", "head:" + head_acc))
    if _LOT_WORD.search(t) or _QUANTITY.search(t):
        return out("lot", "games_lot", "possible_lot", ("title", "lote"))
    return out("ask_ai", "ambiguous", "ambiguous_identification", ("title", id_tok or t[:40]), *desc_sig)


# ---------------------------------------------------------------------------------------------------------------
# Política (config.json → "classifier"). Todo apagado por defecto: la sombra solo registra.
# ---------------------------------------------------------------------------------------------------------------
POLICY_DEFAULTS = {
    "shadow": True,              # calcular y guardar la clasificación junto a la decisión real
    "enforce_reject": False,     # rechazar sin Puerta 1 los `reject` (requiere aprobación tras la sombra)
    "bypass_prescreen": False,   # saltar la Puerta 1 en los `advance` (solo si compensa: ver la evaluación)
    "flash_filter": False,       # aplicar la política de flash (solo tiene efecto si notifications.flash_mode != off)
    "radars": [],                # si no está vacío, solo estos radares aplican enforce_*/bypass/flash_filter
}


def policy(config):
    """Política efectiva del clasificador a partir de la configuración en vivo (load_config)."""
    raw = (config or {}).get("classifier") if isinstance(config, dict) else None
    p = dict(POLICY_DEFAULTS)
    if isinstance(raw, dict):
        for k in POLICY_DEFAULTS:
            if k in raw:
                p[k] = raw[k]
    p["radars"] = [str(r) for r in (p.get("radars") or [])]
    return p


def applies(pol, target, flag):
    """¿Aplica la decisión `flag` (enforce_reject | bypass_prescreen | flash_filter) a este radar?"""
    if not pol.get(flag):
        return False
    radars = pol.get("radars") or []
    return not radars or str((target or {}).get("id")) in radars


def flash_verdict(cls):
    """Política propuesta de la alerta flash (antes de la IA): (permitida, motivo).

    Sale solo si el texto apunta al producto principal: candidato claro o (posible) lote con el producto. Un rechazo
    (accesorio, juego, embalaje...) o un título sin señal del producto se suprime con su motivo. No retrasa nada:
    no llama a la IA. La alerta final no depende de esto."""
    if cls is None:
        return True, "sin_clasificar"
    if cls.action == "reject":
        return False, cls.reason
    if cls.action in ("advance", "lot"):
        return True, cls.reason
    if cls.kind in ("main_product", "lot"):  # posible lote con el producto: la flash solo adelanta; decide la IA
        return True, cls.reason
    return False, "sin_producto_principal"


# ---------------------------------------------------------------------------------------------------------------
# Punto de entrada de los escáneres (Wallapop y Vinted): una sola llamada, nunca lanza.
# ---------------------------------------------------------------------------------------------------------------
_gate_error_logged = False


def scanner_gate(title, description, target, config):
    """Clasifica y dice qué aplicar según la política. Devuelve None si la sombra está apagada o si algo falla
    (el escáner sigue como sin clasificador). Claves:
      clf          -> registro para outcome_json (acción, motivo, evidencia, versión de reglas)
      reject/code  -> rechazar ya, sin Puerta 1 (solo con enforce_reject aplicable)
      bypass       -> saltar la Puerta 1 (solo con bypass_prescreen aplicable)
      flash_ok/why -> política propuesta de la flash; flash_filter -> si se aplica de verdad"""
    global _gate_error_logged
    try:
        pol = policy(config)
        enforce = applies(pol, target, "enforce_reject")
        bypass = applies(pol, target, "bypass_prescreen")
        flash_filter = applies(pol, target, "flash_filter")
        if not (pol.get("shadow") or enforce or bypass or flash_filter):
            return None
        cls = classify(title, description, target)
        ok, why = flash_verdict(cls)
        return {"clf": cls.as_dict(), "reject": enforce and cls.action == "reject", "code": cls.reason,
                "bypass": bypass and cls.action == "advance", "flash_ok": ok, "flash_why": why,
                "flash_filter": flash_filter}
    except Exception as e:  # el clasificador nunca rompe el embudo
        if not _gate_error_logged:
            _gate_error_logged = True
            print(f"[CLASIFICADOR] error ({type(e).__name__}: {e}); se sigue sin clasificar")
        return None
