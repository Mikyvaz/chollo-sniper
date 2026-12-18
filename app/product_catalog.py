# -*- coding: utf-8 -*-
"""6B.2 · Product Intelligence: identidad canónica de productos. Puro (solo `text_rules.norm`): sin red, IA ni BD.

Fuente única de:
- Plataformas (`PLATFORM_PATTERNS`, `platforms_in`, `canonical_platform`) — `bundle_engine` y `core_engine` las
  importan de aquí (antes vivían en `bundle_engine`; mismos valores salvo Game Boy Micro, que es de la familia GBA).
- Familias y variantes de consola (`CONSOLE_VARIANTS`, `console_variant`, `variant_candidates`, `cex_box_variant`):
  Switch / Lite / OLED / Switch 2, 3DS / 2DS / New, DS / Lite / DSi / DSi XL, Game Boy / Color / Advance / SP /
  Micro, PSP 1000 / 2000 / 3000 / Go / E1000, PS Vita 1000 / 2000.
- Títulos canónicos (`GAMES`) con alias en español, inglés, francés, italiano y alemán, por plataforma: Pokémon
  completo y los juegos más frecuentes en el histórico. La misma tabla sirve para el texto, la visión y las fichas
  CeX (`match_cex_box`): no hay diccionarios paralelos.

Principios: una franquicia no es un juego («Mario Kart» ≠ «Mario Kart 7»); una variante desconocida queda
desconocida (`variant_candidates` da el rango, no elige); coincidencia léxica ≠ identificación (los alias se
comparan como frases completas, con la plataforma); reproducción, caja vacía, digital y multicartucho son
señales explícitas, nunca un juego original completo.
"""
import re

from text_rules import norm

CATALOG_VERSION = "pcat-2026.12.13.1"

# ---------------------------------------------------------------------------------------------------------------
# Plataformas
# ---------------------------------------------------------------------------------------------------------------
# Prefijo CeX de la categoría («3DS Juegos» → «3ds»). Orden: lo más específico primero. `core_engine` usa esta misma
# tupla para las categorías CeX de los extras (F0.1).
PLATFORM_PATTERNS = (
    ("switch 2", r"\bswitch ?2\b"),
    ("3ds", r"\b(?:new ?)?[23]ds\b"),
    ("gba", r"\bgame ?boy micro\b|\bgb ?micro\b"),   # 6B.2: la Micro solo lee GBA
    ("game boy color", r"\bgame ?boy colou?r\b|\bgbc\b"),
    ("gba", r"\bgba\b|\bgame ?boy advance\b|\badvance sp\b"),
    ("game boy", r"\bgame ?boy\b"),
    ("ds", r"\bn?dsi?\b|\bds lite\b|\bnintendo ds\b"),
    ("switch", r"\bswitch\b"),
    ("ps vita", r"\b(?:ps ?)?vita\b"),
    ("psp", r"\bpsp\b"),
    ("ps5", r"\bps ?5\b|\bplaystation 5\b"),
    ("gamecube", r"\bgame ?cube\b|\bngc\b"),
)
_PLATFORM_RES = tuple((p, re.compile(rx)) for p, rx in PLATFORM_PATTERNS)
# Plataformas que aparecen en lotes pero que ningún radar busca: solo para no confundirlas con las anteriores.
EXTRA_PLATFORM_PATTERNS = (
    ("wii u", r"\bwii ?u\b"), ("wii", r"\bwii\b"), ("ps4", r"\bps ?4\b|\bplaystation 4\b"),
    ("ps3", r"\bps ?3\b|\bplaystation 3\b"), ("ps2", r"\bps ?2\b|\bplaystation 2\b"),
    ("ps1", r"\bpsx\b|\bps ?1\b|\bplaystation 1\b"), ("n64", r"\bn ?64\b|\bnintendo 64\b"),
    ("snes", r"\bsnes\b|\bsuper nintendo\b"), ("nes", r"\bnes\b"), ("xbox", r"\bxbox\b"),
    ("mega drive", r"\bmega ?drive\b|\bgenesis\b"),
)
_EXTRA_RES = tuple((p, re.compile(rx)) for p, rx in EXTRA_PLATFORM_PATTERNS)
PLATFORM_DISPLAY = {"switch": "Nintendo Switch", "switch 2": "Nintendo Switch 2", "3ds": "Nintendo 3DS",
                    "ds": "Nintendo DS", "psp": "Sony PSP", "ps vita": "Sony PS Vita", "ps5": "Sony PlayStation 5",
                    "game boy": "Nintendo Game Boy", "gba": "Nintendo Game Boy Advance",
                    "game boy color": "Nintendo Game Boy Color", "gamecube": "Nintendo GameCube"}
PRIORITY_PLATFORMS = ("switch", "switch 2", "3ds", "ds", "game boy", "game boy color", "gba", "psp", "ps vita")


def platforms_in(text):
    """Plataformas nombradas en un texto, de la más específica a la menos, sin solapes."""
    t = norm(text or "")
    found, spans = [], []
    for plat, rx in _PLATFORM_RES:
        for m in rx.finditer(t):
            if any(m.start() < e and s < m.end() for s, e in spans):
                continue
            spans.append((m.start(), m.end()))
            if plat not in found:
                found.append(plat)
    return found


_PLAT_ALIASES = {"nintendo 3ds": "3ds", "3ds": "3ds", "new nintendo 3ds": "3ds", "nintendo ds": "ds", "ds": "ds",
                 "nds": "ds", "nintendo switch": "switch", "switch": "switch", "nintendo switch 2": "switch 2",
                 "psp": "psp", "playstation portable": "psp", "ps vita": "ps vita", "psvita": "ps vita",
                 "playstation vita": "ps vita", "game boy": "game boy", "gameboy": "game boy",
                 "game boy color": "game boy color", "game boy advance": "gba", "gba": "gba"}


def canonical_platform(text):
    """Plataforma canónica (prefijo CeX) de un texto libre («Nintendo 3DS», «PlayStation Portable»), o None."""
    t = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", norm(text or ""))).strip()
    if not t:
        return None
    if t in _PLAT_ALIASES:
        return _PLAT_ALIASES[t]
    ps = platforms_in(t)
    if ps:
        return ps[0]
    for p, rx in _EXTRA_RES:
        if rx.search(t):
            return p
    return None


# ---------------------------------------------------------------------------------------------------------------
# Familias y variantes de consola
# ---------------------------------------------------------------------------------------------------------------
# (variante canónica, patrón). Orden: lo más específico primero. El texto llega sin marca ni la palabra «consola».
CONSOLE_VARIANTS = {
    "switch": (("OLED", r"\boled\b|\bheg ?001\b"), ("Lite", r"\blite\b|\bhdh ?001\b"),
               ("V2", r"\bv2\b|\bhac ?001 ?01\b|\bbateria mejorada\b|\bcaja roja\b"),
               ("V1", r"\bv1\b|\bhac ?001\b(?! ?01)")),
    "switch 2": (),
    "3ds": (("New 3DS XL", r"\bnew 3ds (xl|ll)\b|\bred ?001\b"), ("New 2DS XL", r"\bnew 2ds (xl|ll)\b|\bjan ?001\b"),
            ("New 3DS", r"\bnew 3ds\b|\bktr ?001\b"), ("3DS XL", r"\b3ds (xl|ll)\b|\bspr ?001\b"),
            ("2DS", r"\b2ds\b|\bftr ?001\b"), ("3DS", r"\b3ds\b|\bctr ?001\b")),
    "ds": (("DSi XL", r"\bdsi (xl|ll)\b|\butl ?001\b"), ("DSi", r"\bdsi\b|\btwl ?001\b"),
           ("DS Lite", r"\bds ?lite\b|\busg ?001\b|\blite\b"), ("DS", r"\bntr ?001\b|\b(fat|phat|primera)\b")),
    "game boy": (("Pocket", r"\bpocket\b|\bmgb ?001\b"), ("Light", r"\blight\b"),
                 ("DMG", r"\bdmg ?01\b|\bclasic[oa]\b|\btocho\b|\bladrillo\b|\bbrick\b"),
                 ("Micro", r"\bmicro\b")),   # compatibilidad 6A: «Game Boy Micro» con la plataforma Game Boy
    "game boy color": (),
    "gba": (("Micro", r"\bmicro\b|\boxy ?001\b"), ("SP", r"\bsp\b|\bags ?[01]01\b"), ("GBA", r"\bagb ?001\b")),
    "psp": (("E1000", r"\be ?100[04]\b|\bstreet\b"), ("Go", r"\bgo\b|\bn ?10\d\d\b"),
            ("3000", r"\b300[0-4]\b|\bbrite\b"), ("2000", r"\b200[0-4]\b"),
            ("1000", r"\b100[0-4]\b|\bfat\b|\bphat\b|\bbasic pack\b|\bvalue pack\b")),
    "ps vita": (("2000", r"\bpch ?2\d{3}\b|\b2000\b|\bslim\b|\blcd\b"),
                ("1000", r"\bpch ?1\d{3}\b|\b1000\b|\boled\b|\bfat\b|\b3g\b")),
}
_VARIANT_RES = {p: tuple((v, re.compile(rx)) for v, rx in vs) for p, vs in CONSOLE_VARIANTS.items()}
# Palabras que reducen las variantes sin fijar una: «PSP Slim» es 2000 o 3000.
AMBIGUOUS_VARIANT_WORDS = {"psp": ((r"\bslim\b", ("2000", "3000")),),
                           "3ds": ((r"\bxl\b|\bll\b", ("3DS XL", "New 3DS XL")),),
                           "ds": ((r"\bxl\b", ("DSi XL",)),)}
_BRAND = re.compile(r"\b(nintendo|sony|consola|console|consolle|playstation portable|playstation)\b")


def _variant_text(text):
    return re.sub(r"\s+", " ", _BRAND.sub(" ", re.sub(r"[^\w\s]", " ", norm(text or "")))).strip()


def console_variant(platform, text):
    """Variante canónica de la consola según el texto (OLED, Lite, V1, V2, New 3DS XL, 3000, 2000…), o None si no
    consta. Nunca elige entre variantes plausibles: para eso está `variant_candidates`."""
    t = _variant_text(text)
    for name, rx in _VARIANT_RES.get(platform or "", ()):
        if rx.search(t):
            return name
    return None


def variant_candidates(platform, text):
    """Variantes plausibles: [la variante] si consta; las que deja una palabra ambigua («slim»); si no, todas."""
    v = console_variant(platform, text)
    if v:
        return [v]
    t = _variant_text(text)
    for rx, vs in AMBIGUOUS_VARIANT_WORDS.get(platform or "", ()):
        if re.search(rx, t):
            return list(vs)
    return [name for name, _ in CONSOLE_VARIANTS.get(platform or "", ())]


def cex_box_variant(platform, box_name):
    """Variante de una ficha CeX de consola, o None si la ficha no la fija (Switch sin código: V1 o V2)."""
    t = _variant_text(box_name)
    if platform == "switch":
        if re.search(r"\boled\b", t):
            return "OLED"
        if re.search(r"\blite\b", t):
            return "Lite"
        if re.search(r"\bhac 001 01\b", t):
            return "V2"
        return None
    if platform == "psp":
        if re.search(r"\b(e1000|street)\b", t):
            return "E1000"
        if re.search(r"\bgo\b", t):
            return "Go"
        if re.search(r"\b300[04]\b", t):
            return "3000"
        if re.search(r"\b200[04]\b", t):
            return "2000"
        if re.search(r"\b(basic pack|value pack|giga pack|1 5 2 0|100[04])\b", t):
            return "1000"
        return None
    if platform == "ps vita":
        return "2000" if re.search(r"\bslim\b", t) else ("1000" if re.search(r"\b(wifi|3g)\b", t) else None)
    return console_variant(platform, box_name)


def console_name(platform):
    return PLATFORM_DISPLAY.get(platform or "", "Consola (plataforma pendiente)")


# ---------------------------------------------------------------------------------------------------------------
# Títulos canónicos
# ---------------------------------------------------------------------------------------------------------------
# (id, plataforma, franquicia, alias separados por «|»; el primero es el nombre que se muestra). Solo plataformas
# reales del título: un remake es otra entrada con su plataforma (Rojo GB ≠ Rojo Fuego GBA; Ocarina 3D ≠ N64).
_G = (
    # --- Pokémon: Game Boy / Color ---
    ("pkmn-red-gb", "game boy", "pokemon", "Pokémon Edición Roja|pokemon rojo|pokemon roja|pokemon red|pokemon rouge|pokemon rossa|pokemon rot"),
    ("pkmn-blue-gb", "game boy", "pokemon", "Pokémon Edición Azul|pokemon azul|pokemon blue|pokemon bleu|pokemon blu|pokemon blau"),
    ("pkmn-yellow-gb", "game boy", "pokemon", "Pokémon Edición Amarilla|pokemon amarillo|pokemon amarilla|pokemon yellow|pokemon jaune|pokemon gialla|pokemon gelb|pokemon edicion especial pikachu"),
    ("pkmn-gold-gbc", "game boy color", "pokemon", "Pokémon Edición Oro|pokemon oro|pokemon gold|pokemon or|pokemon goldene"),
    ("pkmn-silver-gbc", "game boy color", "pokemon", "Pokémon Edición Plata|pokemon plata|pokemon silver|pokemon argent|pokemon argento|pokemon silberne"),
    ("pkmn-crystal-gbc", "game boy color", "pokemon", "Pokémon Edición Cristal|pokemon cristal|pokemon crystal|pokemon cristallo|pokemon kristall"),
    ("pkmn-pinball-gbc", "game boy color", "pokemon", "Pokémon Pinball|pokemon pinball"),
    ("pkmn-tcg-gbc", "game boy color", "pokemon", "Pokémon Trading Card Game|pokemon trading card game|pokemon tcg"),
    # --- Pokémon: GBA ---
    ("pkmn-ruby-gba", "gba", "pokemon", "Pokémon Rubí|pokemon rubi|pokemon ruby|pokemon rubis|pokemon rubino|pokemon rubin"),
    ("pkmn-sapphire-gba", "gba", "pokemon", "Pokémon Zafiro|pokemon zafiro|pokemon sapphire|pokemon saphir|pokemon zaffiro"),
    ("pkmn-emerald-gba", "gba", "pokemon", "Pokémon Esmeralda|pokemon esmeralda|pokemon emerald|pokemon emeraude|pokemon smeraldo|pokemon smaragd"),
    ("pkmn-firered-gba", "gba", "pokemon", "Pokémon Rojo Fuego|pokemon rojo fuego|pokemon firered|pokemon fire red|pokemon rouge feu|pokemon rosso fuoco|pokemon feuerrote"),
    ("pkmn-leafgreen-gba", "gba", "pokemon", "Pokémon Verde Hoja|pokemon verde hoja|pokemon leafgreen|pokemon leaf green|pokemon leaf verde|pokemon vert feuille|pokemon verde foglia|pokemon blattgrune"),
    ("pkmn-md-red-gba", "gba", "pokemon", "Pokémon Mundo Misterioso: Equipo de Rescate Rojo|pokemon mundo misterioso equipo rescate rojo|pokemon mystery dungeon red rescue team|pokemon mystery dungeon rojo rescue|pokemon donjon mystere equipe secours rouge"),
    ("pkmn-pinball-rs-gba", "gba", "pokemon", "Pokémon Pinball: Rubí y Zafiro|pokemon pinball rubi zafiro|pokemon pinball ruby sapphire"),
    # --- Pokémon: DS ---
    ("pkmn-diamond-ds", "ds", "pokemon", "Pokémon Edición Diamante|pokemon diamante|pokemon diamond|pokemon diamant"),
    ("pkmn-pearl-ds", "ds", "pokemon", "Pokémon Edición Perla|pokemon perla|pokemon pearl|pokemon perle|pokemon perl"),
    ("pkmn-platinum-ds", "ds", "pokemon", "Pokémon Edición Platino|pokemon platino|pokemon platinum|pokemon platine|pokemon platin"),
    ("pkmn-heartgold-ds", "ds", "pokemon", "Pokémon Edición Oro HeartGold|pokemon heartgold|pokemon heart gold|pokemon oro heartgold|pokemon or heartgold"),
    ("pkmn-soulsilver-ds", "ds", "pokemon", "Pokémon Edición Plata SoulSilver|pokemon soulsilver|pokemon soul silver|pokemon plata soulsilver|pokemon argent soulsilver"),
    ("pkmn-black-ds", "ds", "pokemon", "Pokémon Edición Negra|pokemon negra|pokemon negro|pokemon black|pokemon noire|pokemon nera|pokemon schwarze"),
    ("pkmn-white-ds", "ds", "pokemon", "Pokémon Edición Blanca|pokemon blanca|pokemon blanco|pokemon white|pokemon blanche|pokemon bianca|pokemon weisse"),
    ("pkmn-black2-ds", "ds", "pokemon", "Pokémon Edición Negra 2|pokemon negra 2|pokemon black 2|pokemon noire 2|pokemon nera 2|pokemon schwarze 2"),
    ("pkmn-white2-ds", "ds", "pokemon", "Pokémon Edición Blanca 2|pokemon blanca 2|pokemon white 2|pokemon blanche 2|pokemon bianca 2|pokemon weisse 2"),
    ("pkmn-ranger-ds", "ds", "pokemon", "Pokémon Ranger|pokemon ranger"),
    ("pkmn-ranger-almia-ds", "ds", "pokemon", "Pokémon Ranger: Sombras de Almia|pokemon ranger sombras almia|pokemon ranger shadows almia|pokemon ranger nuit sombre almia|pokemon ranger ombre almia"),
    ("pkmn-ranger-signs-ds", "ds", "pokemon", "Pokémon Ranger: Trazos de Luz|pokemon ranger trazos luz|pokemon ranger guardian signs|pokemon ranger sillages lumiere|pokemon ranger tracce luce"),
    ("pkmn-md-blue-ds", "ds", "pokemon", "Pokémon Mundo Misterioso: Equipo de Rescate Azul|pokemon mundo misterioso equipo rescate azul|pokemon mystery dungeon blue rescue team"),
    ("pkmn-md-time-ds", "ds", "pokemon", "Pokémon Mundo Misterioso: Exploradores del Tiempo|pokemon mundo misterioso exploradores tiempo|pokemon mystery dungeon explorers time"),
    ("pkmn-md-dark-ds", "ds", "pokemon", "Pokémon Mundo Misterioso: Exploradores de la Oscuridad|pokemon mundo misterioso exploradores oscuridad|pokemon mystery dungeon explorers darkness"),
    ("pkmn-md-sky-ds", "ds", "pokemon", "Pokémon Mundo Misterioso: Exploradores del Cielo|pokemon mundo misterioso exploradores cielo|pokemon mystery dungeon explorers sky"),
    ("pkmn-conquest-ds", "ds", "pokemon", "Pokémon Conquest|pokemon conquest"),
    # --- Pokémon: 3DS ---
    ("pkmn-x-3ds", "3ds", "pokemon", "Pokémon X|pokemon x"),
    ("pkmn-y-3ds", "3ds", "pokemon", "Pokémon Y|pokemon y"),
    ("pkmn-oras-or-3ds", "3ds", "pokemon", "Pokémon Rubí Omega|pokemon rubi omega|pokemon omega ruby|pokemon rubis omega|pokemon rubino omega|pokemon omega rubin"),
    ("pkmn-oras-as-3ds", "3ds", "pokemon", "Pokémon Zafiro Alfa|pokemon zafiro alfa|pokemon alpha sapphire|pokemon saphir alpha|pokemon zaffiro alpha|pokemon alpha saphir"),
    ("pkmn-sun-3ds", "3ds", "pokemon", "Pokémon Sol|pokemon sol|pokemon sun|pokemon soleil|pokemon sole|pokemon sonne"),
    ("pkmn-moon-3ds", "3ds", "pokemon", "Pokémon Luna|pokemon luna|pokemon moon|pokemon lune|pokemon mond"),
    ("pkmn-usun-3ds", "3ds", "pokemon", "Pokémon Ultrasol|pokemon ultrasol|pokemon ultra sol|pokemon ultra sun|pokemon ultra soleil|pokemon ultrasole|pokemon ultrasonne"),
    ("pkmn-umoon-3ds", "3ds", "pokemon", "Pokémon Ultraluna|pokemon ultraluna|pokemon ultra luna|pokemon ultra moon|pokemon ultra lune|pokemon ultramond"),
    ("pkmn-smd-3ds", "3ds", "pokemon", "Pokémon Mundo Megamisterioso|pokemon mundo megamisterioso|pokemon super mystery dungeon|pokemon mega donjon mystere"),
    ("pkmn-gti-3ds", "3ds", "pokemon", "Pokémon Mundo Misterioso: Portales al Infinito|pokemon mundo misterioso portales infinito|pokemon mystery dungeon gates infinity"),
    ("pkmn-rumble-3ds", "3ds", "pokemon", "Pokémon Rumble Blast|pokemon rumble blast"),
    ("pkmn-artacademy-3ds", "3ds", "pokemon", "Pokémon Art Academy|pokemon art academy"),
    ("pkmn-detective-3ds", "3ds", "pokemon", "Detective Pikachu|detective pikachu"),
    # --- Pokémon: Switch / Switch 2 ---
    ("pkmn-letsgo-pika-sw", "switch", "pokemon", "Pokémon: Let's Go, Pikachu!|pokemon lets go pikachu|pokemon let s go pikachu"),
    ("pkmn-letsgo-eevee-sw", "switch", "pokemon", "Pokémon: Let's Go, Eevee!|pokemon lets go eevee|pokemon let s go eevee"),
    ("pkmn-sword-sw", "switch", "pokemon", "Pokémon Espada|pokemon espada|pokemon sword|pokemon epee|pokemon spada|pokemon schwert"),
    ("pkmn-shield-sw", "switch", "pokemon", "Pokémon Escudo|pokemon escudo|pokemon shield|pokemon bouclier|pokemon scudo|pokemon schild"),
    ("pkmn-bdiamond-sw", "switch", "pokemon", "Pokémon Diamante Brillante|pokemon diamante brillante|pokemon brilliant diamond|pokemon diamant etincelant|pokemon diamante lucente|pokemon strahlender diamant"),
    ("pkmn-spearl-sw", "switch", "pokemon", "Pokémon Perla Reluciente|pokemon perla reluciente|pokemon shining pearl|pokemon perle scintillante|pokemon perla splendente|pokemon leuchtende perle"),
    ("pkmn-arceus-sw", "switch", "pokemon", "Leyendas Pokémon: Arceus|leyendas pokemon arceus|pokemon legends arceus|legendes pokemon arceus|leggende pokemon arceus|pokemon legenden arceus|pokemon arceus"),
    ("pkmn-scarlet-sw", "switch", "pokemon", "Pokémon Escarlata|pokemon escarlata|pokemon scarlet|pokemon ecarlate|pokemon scarlatto|pokemon karmesin"),
    ("pkmn-violet-sw", "switch", "pokemon", "Pokémon Púrpura|pokemon purpura|pokemon violet|pokemon violetto|pokemon purpur"),
    ("pkmn-za-sw", "switch", "pokemon", "Leyendas Pokémon: Z-A|leyendas pokemon z a|pokemon legends z a|legendes pokemon z a|pokemon legends za|pokemon leyendas za"),
    ("pkmn-za-sw2", "switch 2", "pokemon", "Leyendas Pokémon: Z-A – Nintendo Switch 2 Edition|leyendas pokemon z a nintendo switch 2|pokemon legends z a switch 2|pokemon legends za switch 2"),
    ("pkmn-mdx-sw", "switch", "pokemon", "Pokémon Mundo Misterioso: Equipo de Rescate DX|pokemon mundo misterioso equipo rescate dx|pokemon mystery dungeon rescue team dx"),
    ("pkmn-snap-sw", "switch", "pokemon", "New Pokémon Snap|new pokemon snap"),
    ("pkmn-pokken-sw", "switch", "pokemon", "Pokkén Tournament DX|pokken tournament dx|pokken tournament"),
    ("pkmn-pokopia-sw2", "switch 2", "pokemon", "Pokémon Pokopia|pokemon pokopia"),
    # --- Nintendo 3DS ---
    ("mk7-3ds", "3ds", "mario kart", "Mario Kart 7|mario kart 7"),
    ("sm3dland-3ds", "3ds", "super mario", "Super Mario 3D Land|super mario 3d land"),
    ("nsmb2-3ds", "3ds", "super mario", "New Super Mario Bros. 2|new super mario bros 2"),
    ("acnl-3ds", "3ds", "animal crossing", "Animal Crossing: New Leaf|animal crossing new leaf"),
    ("acnl-amiibo-3ds", "3ds", "animal crossing", "Animal Crossing: New Leaf – Welcome amiibo|animal crossing new leaf welcome amiibo|animal crossing welcome amiibo"),
    ("achhd-3ds", "3ds", "animal crossing", "Animal Crossing: Happy Home Designer|animal crossing happy home designer"),
    ("tomodachi-3ds", "3ds", "tomodachi", "Tomodachi Life|tomodachi life"),
    ("ssb-3ds", "3ds", "smash bros", "Super Smash Bros. for Nintendo 3DS|super smash bros for nintendo 3ds|super smash bros 3ds"),
    ("lm2-3ds", "3ds", "luigis mansion", "Luigi's Mansion 2|luigi s mansion 2|luigis mansion 2|luigi mansion 2"),
    ("oot3d-3ds", "3ds", "zelda", "The Legend of Zelda: Ocarina of Time 3D|zelda ocarina time 3d|ocarina of time 3d"),
    ("mm3d-3ds", "3ds", "zelda", "The Legend of Zelda: Majora's Mask 3D|zelda majora s mask 3d|majoras mask 3d|majora s mask 3d"),
    ("albw-3ds", "3ds", "zelda", "The Legend of Zelda: A Link Between Worlds|zelda link between worlds|link between worlds"),
    ("tfh-3ds", "3ds", "zelda", "The Legend of Zelda: Tri Force Heroes|zelda tri force heroes|tri force heroes|triforce heroes"),
    ("mpit-3ds", "3ds", "mario party", "Mario Party: Island Tour|mario party island tour"),
    ("mpsr-3ds", "3ds", "mario party", "Mario Party: Star Rush|mario party star rush"),
    ("mptop100-3ds", "3ds", "mario party", "Mario Party: The Top 100|mario party top 100"),
    ("mldt-3ds", "3ds", "mario luigi", "Mario & Luigi: Dream Team Bros.|mario luigi dream team"),
    ("mlpj-3ds", "3ds", "mario luigi", "Mario & Luigi: Paper Jam Bros.|mario luigi paper jam"),
    ("pmss-3ds", "3ds", "paper mario", "Paper Mario: Sticker Star|paper mario sticker star"),
    ("kirbypr-3ds", "3ds", "kirby", "Kirby: Planet Robobot|kirby planet robobot"),
    ("kirbytd-3ds", "3ds", "kirby", "Kirby: Triple Deluxe|kirby triple deluxe"),
    ("feaw-3ds", "3ds", "fire emblem", "Fire Emblem Awakening|fire emblem awakening"),
    ("mhgen-3ds", "3ds", "monster hunter", "Monster Hunter Generations|monster hunter generations"),
    ("mh4u-3ds", "3ds", "monster hunter", "Monster Hunter 4 Ultimate|monster hunter 4 ultimate"),
    ("layton-azran-3ds", "3ds", "layton", "El profesor Layton y el legado de los ashalanti|profesor layton legado ashalanti|professor layton azran legacy|professeur layton heritage aslantes"),
    ("layton-miracle-3ds", "3ds", "layton", "El profesor Layton y la máscara de los prodigios|profesor layton mascara prodigios|professor layton miracle mask|professeur layton masque miracles"),
    ("nintendogs-cats-3ds", "3ds", "nintendogs", "Nintendogs + Cats|nintendogs cats"),
    ("miitopia-3ds", "3ds", "miitopia", "Miitopia|miitopia"),
    ("dkcr3d-3ds", "3ds", "donkey kong", "Donkey Kong Country Returns 3D|donkey kong country returns 3d"),
    ("sf64-3ds", "3ds", "star fox", "Star Fox 64 3D|star fox 64 3d"),
    ("kidicarus-3ds", "3ds", "kid icarus", "Kid Icarus: Uprising|kid icarus uprising"),
    ("msr-3ds", "3ds", "metroid", "Metroid: Samus Returns|metroid samus returns"),
    ("braintraining-3ds", "3ds", "brain training", "Brain Training del Dr. Kawashima: ¿Cuántos años tiene tu cerebro? (3DS)|brain training 3ds|devilish brain training"),
    ("yokai-3ds", "3ds", "yo kai watch", "Yo-kai Watch|yo kai watch|yokai watch"),
    ("mcraft-3ds", "3ds", "minecraft", "Minecraft: New Nintendo 3DS Edition|minecraft new nintendo 3ds edition|minecraft 3ds"),
    ("msss-3ds", "3ds", "mario", "Mario Sports Superstars|mario sports superstars"),
    # --- Nintendo DS ---
    ("nsmb-ds", "ds", "super mario", "New Super Mario Bros.|new super mario bros ds|new super mario bros"),
    ("sm64ds-ds", "ds", "super mario", "Super Mario 64 DS|super mario 64 ds"),
    ("mkds-ds", "ds", "mario kart", "Mario Kart DS|mario kart ds"),
    ("mpds-ds", "ds", "mario party", "Mario Party DS|mario party ds"),
    ("acww-ds", "ds", "animal crossing", "Animal Crossing: Wild World|animal crossing wild world"),
    ("zph-ds", "ds", "zelda", "The Legend of Zelda: Phantom Hourglass|zelda phantom hourglass|phantom hourglass"),
    ("zst-ds", "ds", "zelda", "The Legend of Zelda: Spirit Tracks|zelda spirit tracks|spirit tracks"),
    ("layton1-ds", "ds", "layton", "El profesor Layton y la villa misteriosa|profesor layton villa misteriosa|professor layton curious village|professeur layton etrange village"),
    ("layton2-ds", "ds", "layton", "El profesor Layton y la caja de Pandora|profesor layton caja pandora|professor layton diabolical box|professeur layton boite pandore"),
    ("layton3-ds", "ds", "layton", "El profesor Layton y el futuro perdido|profesor layton futuro perdido|professor layton unwound future|professeur layton destin perdu"),
    ("layton4-ds", "ds", "layton", "El profesor Layton y la llamada del espectro|profesor layton llamada espectro|professor layton last specter|professeur layton appel spectre"),
    ("braintraining-ds", "ds", "brain training", "Brain Training del Dr. Kawashima|brain training dr kawashima|brain training"),
    ("morebrain-ds", "ds", "brain training", "Más Brain Training del Dr. Kawashima|mas brain training"),
    ("ffiii-ds", "ds", "final fantasy", "Final Fantasy III|final fantasy iii ds|final fantasy 3 ds"),
    ("ff4hol-ds", "ds", "final fantasy", "Final Fantasy: The 4 Heroes of Light|final fantasy 4 heroes light"),
    ("dq9-ds", "ds", "dragon quest", "Dragon Quest IX: Centinelas del firmamento|dragon quest ix|dragon quest 9"),
    ("chrono-ds", "ds", "chrono trigger", "Chrono Trigger|chrono trigger"),
    ("kirbyssu-ds", "ds", "kirby", "Kirby Super Star Ultra|kirby super star ultra"),
    ("inazuma1-ds", "ds", "inazuma eleven", "Inazuma Eleven|inazuma eleven ds"),
    # --- Game Boy Advance / Game Boy ---
    ("sma4-gba", "gba", "super mario", "Super Mario Advance 4: Super Mario Bros. 3|super mario advance 4"),
    ("sma2-gba", "gba", "super mario", "Super Mario Advance 2: Super Mario World|super mario advance 2"),
    ("mksc-gba", "gba", "mario kart", "Mario Kart: Super Circuit|mario kart super circuit"),
    ("zmc-gba", "gba", "zelda", "The Legend of Zelda: The Minish Cap|zelda minish cap|minish cap"),
    ("zlttp-gba", "gba", "zelda", "The Legend of Zelda: A Link to the Past|zelda link to past|link to the past"),
    ("mfusion-gba", "gba", "metroid", "Metroid Fusion|metroid fusion"),
    ("mzm-gba", "gba", "metroid", "Metroid: Zero Mission|metroid zero mission"),
    ("gsun-gba", "gba", "golden sun", "Golden Sun|golden sun"),
    ("dkc-gba", "gba", "donkey kong", "Donkey Kong Country (GBA)|donkey kong country gba"),
    ("dkc2-gba", "gba", "donkey kong", "Donkey Kong Country 2 (GBA)|donkey kong country 2"),
    ("mlss-gba", "gba", "mario luigi", "Mario & Luigi: Superstar Saga|mario luigi superstar saga"),
    ("sml-gb", "game boy", "super mario", "Super Mario Land|super mario land"),
    ("sml2-gb", "game boy", "super mario", "Super Mario Land 2: 6 Golden Coins|super mario land 2"),
    ("tetris-gb", "game boy", "tetris", "Tetris (Game Boy)|tetris game boy|tetris"),
    ("zla-gb", "game boy", "zelda", "The Legend of Zelda: Link's Awakening|zelda link s awakening|links awakening"),
    ("zladx-gbc", "game boy color", "zelda", "The Legend of Zelda: Link's Awakening DX|zelda link s awakening dx|links awakening dx"),
    ("zooa-gbc", "game boy color", "zelda", "The Legend of Zelda: Oracle of Ages|zelda oracle ages|oracle of ages"),
    ("zoos-gbc", "game boy color", "zelda", "The Legend of Zelda: Oracle of Seasons|zelda oracle seasons|oracle of seasons"),
    # --- Nintendo Switch ---
    ("mk8d-sw", "switch", "mario kart", "Mario Kart 8 Deluxe|mario kart 8 deluxe|mario kart 8"),
    ("smo-sw", "switch", "super mario", "Super Mario Odyssey|super mario odyssey"),
    ("sm3dw-sw", "switch", "super mario", "Super Mario 3D World + Bowser's Fury|super mario 3d world bowser s fury|super mario 3d world bowsers fury|super mario 3d world"),
    ("smbw-sw", "switch", "super mario", "Super Mario Bros. Wonder|super mario bros wonder"),
    ("nsmbud-sw", "switch", "super mario", "New Super Mario Bros. U Deluxe|new super mario bros u deluxe"),
    ("smp-sw", "switch", "mario party", "Super Mario Party|super mario party"),
    ("mpss-sw", "switch", "mario party", "Mario Party Superstars|mario party superstars"),
    ("smpj-sw", "switch", "mario party", "Super Mario Party Jamboree|super mario party jamboree"),
    ("botw-sw", "switch", "zelda", "The Legend of Zelda: Breath of the Wild|zelda breath wild|breath of the wild"),
    ("totk-sw", "switch", "zelda", "The Legend of Zelda: Tears of the Kingdom|zelda tears kingdom|tears of the kingdom"),
    ("zlasw-sw", "switch", "zelda", "The Legend of Zelda: Link's Awakening (Switch)|zelda link s awakening switch|links awakening switch"),
    ("zsshd-sw", "switch", "zelda", "The Legend of Zelda: Skyward Sword HD|zelda skyward sword hd|skyward sword hd"),
    ("zeow-sw", "switch", "zelda", "The Legend of Zelda: Echoes of Wisdom|zelda echoes wisdom|echoes of wisdom"),
    ("acnh-sw", "switch", "animal crossing", "Animal Crossing: New Horizons|animal crossing new horizons"),
    ("ssbu-sw", "switch", "smash bros", "Super Smash Bros. Ultimate|super smash bros ultimate|smash bros ultimate"),
    ("lm3-sw", "switch", "luigis mansion", "Luigi's Mansion 3|luigi s mansion 3|luigis mansion 3|luigi mansion 3"),
    ("splat2-sw", "switch", "splatoon", "Splatoon 2|splatoon 2"),
    ("splat3-sw", "switch", "splatoon", "Splatoon 3|splatoon 3"),
    ("kirbyfl-sw", "switch", "kirby", "Kirby y la tierra olvidada|kirby tierra olvidada|kirby forgotten land|kirby monde oublie"),
    ("kirbysa-sw", "switch", "kirby", "Kirby Star Allies|kirby star allies"),
    ("ringfit-sw", "switch", "ring fit", "Ring Fit Adventure|ring fit adventure"),
    ("swsports-sw", "switch", "switch sports", "Nintendo Switch Sports|nintendo switch sports|switch sports"),
    ("12switch-sw", "switch", "1 2 switch", "1-2-Switch|1 2 switch"),
    ("e12switch-sw", "switch", "1 2 switch", "Everybody 1-2-Switch!|everybody 1 2 switch"),
    ("mcraft-sw", "switch", "minecraft", "Minecraft (Nintendo Switch)|minecraft nintendo switch|minecraft switch"),
    ("ln1-sw", "switch", "little nightmares", "Little Nightmares: Complete Edition|little nightmares complete edition|little nightmares"),
    ("ln2-sw", "switch", "little nightmares", "Little Nightmares II|little nightmares ii|little nightmares 2"),
    ("mrkb-sw", "switch", "mario rabbids", "Mario + Rabbids Kingdom Battle|mario rabbids kingdom battle"),
    ("mrsoh-sw", "switch", "mario rabbids", "Mario + Rabbids Sparks of Hope|mario rabbids sparks hope"),
    ("dkctf-sw", "switch", "donkey kong", "Donkey Kong Country: Tropical Freeze|donkey kong country tropical freeze"),
    ("pikmin3-sw", "switch", "pikmin", "Pikmin 3 Deluxe|pikmin 3 deluxe"),
    ("pikmin4-sw", "switch", "pikmin", "Pikmin 4|pikmin 4"),
    ("mdread-sw", "switch", "metroid", "Metroid Dread|metroid dread"),
    ("fe3h-sw", "switch", "fire emblem", "Fire Emblem: Three Houses|fire emblem three houses"),
    ("crashnst-sw", "switch", "crash bandicoot", "Crash Bandicoot N. Sane Trilogy|crash bandicoot n sane trilogy|crash bandicoot nsane trilogy"),
    ("itt-sw", "switch", "it takes two", "It Takes Two|it takes two"),
    ("bba-sw", "switch", "big brain academy", "Big Brain Academy: Batalla de ingenios|big brain academy"),
    # --- Nintendo Switch 2 ---
    ("dkb-sw2", "switch 2", "donkey kong", "Donkey Kong Bananza|donkey kong bananza"),
    ("mkw-sw2", "switch 2", "mario kart", "Mario Kart World|mario kart world"),
    ("smpj-sw2", "switch 2", "mario party", "Super Mario Party Jamboree – Nintendo Switch 2 Edition|super mario party jamboree nintendo switch 2 edition|super mario party switch 2"),
    # --- PSP ---
    ("gtalcs-psp", "psp", "gta", "Grand Theft Auto: Liberty City Stories|grand theft auto liberty city stories|gta liberty city stories"),
    ("gtavcs-psp", "psp", "gta", "Grand Theft Auto: Vice City Stories|grand theft auto vice city stories|gta vice city stories"),
    ("gtactw-psp", "psp", "gta", "Grand Theft Auto: Chinatown Wars|grand theft auto chinatown wars|gta chinatown wars"),
    ("gowcoo-psp", "psp", "god of war", "God of War: Chains of Olympus|god of war chains olympus"),
    ("gowgos-psp", "psp", "god of war", "God of War: Ghost of Sparta|god of war ghost sparta"),
    ("mhfu-psp", "psp", "monster hunter", "Monster Hunter Freedom Unite|monster hunter freedom unite"),
    ("mhf2-psp", "psp", "monster hunter", "Monster Hunter Freedom 2|monster hunter freedom 2"),
    ("daxter-psp", "psp", "jak daxter", "Daxter|daxter"),
    ("gtpsp-psp", "psp", "gran turismo", "Gran Turismo (PSP)|gran turismo psp|gran turismo"),
    ("crisiscore-psp", "psp", "final fantasy", "Crisis Core: Final Fantasy VII|crisis core final fantasy vii|crisis core"),
    ("fftwotl-psp", "psp", "final fantasy", "Final Fantasy Tactics: The War of the Lions|final fantasy tactics war lions"),
    ("khbbs-psp", "psp", "kingdom hearts", "Kingdom Hearts: Birth by Sleep|kingdom hearts birth sleep"),
    ("mgspw-psp", "psp", "metal gear", "Metal Gear Solid: Peace Walker|metal gear solid peace walker|peace walker"),
    ("mgspo-psp", "psp", "metal gear", "Metal Gear Solid: Portable Ops|metal gear solid portable ops"),
    ("tekkendr-psp", "psp", "tekken", "Tekken: Dark Resurrection|tekken dark resurrection"),
    ("tekken6-psp", "psp", "tekken", "Tekken 6 (PSP)|tekken 6"),
    ("rcsm-psp", "psp", "ratchet", "Ratchet & Clank: El tamaño importa|ratchet clank tamano importa|ratchet clank size matters"),
    ("patapon-psp", "psp", "patapon", "Patapon|patapon"),
    ("locoroco-psp", "psp", "locoroco", "LocoRoco|locoroco|loco roco"),
    ("lbp-psp", "psp", "littlebigplanet", "LittleBigPlanet (PSP)|littlebigplanet psp|little big planet psp"),
    ("p3p-psp", "psp", "persona", "Persona 3 Portable|persona 3 portable"),
    ("sclbd-psp", "psp", "soulcalibur", "SoulCalibur: Broken Destiny|soulcalibur broken destiny|soul calibur broken destiny"),
    ("nfsmw-psp", "psp", "need for speed", "Need for Speed: Most Wanted 5-1-0|need for speed most wanted 5 1 0"),
    ("nfscotc-psp", "psp", "need for speed", "Need for Speed: Carbon – Own the City|need for speed carbon own city"),
    ("codrtv-psp", "psp", "call of duty", "Call of Duty: Roads to Victory|call of duty roads victory"),
    ("swfu-psp", "psp", "star wars", "Star Wars: El poder de la Fuerza (PSP)|star wars poder fuerza psp|star wars force unleashed psp"),
    ("dbzsb-psp", "psp", "dragon ball", "Dragon Ball Z: Shin Budokai|dragon ball z shin budokai"),
    ("pdiva-psp", "psp", "hatsune miku", "Hatsune Miku: Project DIVA|hatsune miku project diva"),
    ("pdivaext-psp", "psp", "hatsune miku", "Hatsune Miku: Project DIVA Extend|hatsune miku project diva extend"),
    ("pdiva2-psp", "psp", "hatsune miku", "Hatsune Miku: Project DIVA 2nd|hatsune miku project diva 2"),
    ("driver76-psp", "psp", "driver", "Driver 76|driver 76"),
    # --- PS Vita ---
    ("uncharted-vita", "ps vita", "uncharted", "Uncharted: El abismo de oro|uncharted abismo oro|uncharted golden abyss"),
    ("p4g-vita", "ps vita", "persona", "Persona 4 Golden|persona 4 golden"),
    ("gravity-vita", "ps vita", "gravity rush", "Gravity Rush|gravity rush"),
    ("tearaway-vita", "ps vita", "tearaway", "Tearaway|tearaway"),
    ("lbp-vita", "ps vita", "littlebigplanet", "LittleBigPlanet PS Vita|littlebigplanet ps vita|little big planet ps vita"),
    ("kzm-vita", "ps vita", "killzone", "Killzone: Mercenary|killzone mercenary"),
    ("mcraft-vita", "ps vita", "minecraft", "Minecraft: PlayStation Vita Edition|minecraft playstation vita edition|minecraft ps vita"),
    ("wipeout-vita", "ps vita", "wipeout", "WipEout 2048|wipeout 2048"),
    ("codbod-vita", "ps vita", "call of duty", "Call of Duty: Black Ops Declassified|call of duty black ops declassified"),
    ("acl-vita", "ps vita", "assassins creed", "Assassin's Creed III: Liberation|assassin s creed liberation|assassins creed liberation"),
    ("rayleg-vita", "ps vita", "rayman", "Rayman Legends (PS Vita)|rayman legends"),
    ("sasrt-vita", "ps vita", "sonic", "Sonic & All-Stars Racing Transformed|sonic all stars racing transformed|sonic sega all stars racing transformed"),
)

# Franquicias (sin título concreto no se identifica un juego). Ordenadas de más larga a más corta al compilar.
FRANCHISES = (
    "pokemon", "mario kart", "super mario", "mario party", "mario", "the legend of zelda", "legend of zelda", "zelda",
    "animal crossing", "super smash bros", "smash bros", "kirby", "professor layton", "profesor layton",
    "professeur layton", "layton", "fifa", "ea sports fc", "pes", "pro evolution soccer", "just dance", "lego",
    "los sims", "the sims", "sims", "nintendogs", "brain training", "inazuma eleven", "monster hunter",
    "final fantasy", "kingdom hearts", "call of duty", "need for speed", "gta", "grand theft auto", "god of war",
    "uncharted", "tekken", "naruto", "dragon ball", "sonic", "crash bandicoot", "spyro", "donkey kong", "yoshi",
    "wario", "metroid", "fire emblem", "xenoblade", "splatoon", "pikmin", "luigi s mansion", "luigis mansion",
    "mario luigi", "paper mario", "star wars", "harry potter", "invizimals", "yo kai watch", "tomodachi",
    "little nightmares", "hatsune miku", "persona", "resident evil", "metal gear", "assassin s creed",
    "assassins creed", "ratchet clank", "ratchet", "rayman", "littlebigplanet", "gran turismo", "dragon quest",
    "story of seasons", "harvest moon", "cooking mama", "disney", "cars", "toy story", "frozen", "barbie",
    "spider man", "marvel", "monopoly", "monopoli", "mario rabbids",
)
_FILLER = set("""juego juegos videojuego videojuegos game games jeu jeux gioco giochi spiel spiele cartucho cartuchos
umd umds original originales oficial pal esp espana espanol eur europe usa ntsc jp japones completo completa cib
precintado precintada nuevo nueva usado usada fisico fisica edicion edition version edizione para pour per for de del
la el los las le les the of y and con avec with sin sans en nintendo sony playstation portable consola console 3ds
2ds new ds dsi switch psp vita ps gba gbc gb game boy advance color lite xl oled caratula caja cajas manual
suelto solo estuche box loose cover """.split())
# Palabras que pueden aparecer o no entre las de un alias («Pokémon Edición Platino» = «Pokémon Platino»). «y» no:
# «Pokémon Y» es un juego.
_STOPS = {"edicion", "edition", "version", "edizione", "de", "del", "la", "el", "the", "of", "le", "les",
          "and", "et", "di", "der", "die", "das"}
_FINAL_SINGLE_OK = r"(?=\s*$|\s+(?:3ds|2ds|ds|nintendo|para|pour|per|for|de|juego|jeu|game|pal|esp|edicion|y|e|and|et|x|y|pokemon|\d)\b|\s*[.+])"


def _canon(text):
    """Texto comparable: norm, «&» y signos fuera, «'s» como palabra (Luigi's → luigi s)."""
    t = norm(text or "")
    t = re.sub(r"[’'`´]", " ", t)
    t = t.replace("&", " ").replace("+", " + ")
    t = re.sub(r"[^\w\s+.]", " ", t)
    t = re.sub(r"(?<=\w)\.(?=\w)", "", t)      # «bros.» y «dr.» siguen siendo palabra
    t = re.sub(r"\.", " . ", t)
    return re.sub(r"\s+", " ", t).strip()


def _alias_regex(alias):
    toks = [w for w in _canon(alias).replace(".", " ").replace("+", " ").split() if w not in _STOPS]
    if not toks:
        return None, ()
    sep = r"(?:\s+(?:" + "|".join(sorted(_STOPS, key=len, reverse=True)) + r"|\.|\+))*\s+"
    rx = r"\b" + sep.join(re.escape(w) for w in toks) + r"\b"
    if len(toks[-1]) <= 2 and not toks[-1].isdigit():   # «pokemon y», «pokemon or»: solo con un final claro
        rx += _FINAL_SINGLE_OK
    elif not toks[-1].isdigit():
        rx += r"(?!\s+\d+\b)"   # «mario kart 8» no es «mario kart»; «pokemon negra 2» no es «pokemon negra»
    return rx, tuple(toks)


class _Game:
    __slots__ = ("id", "platform", "franchise", "display", "aliases", "_res")

    def __init__(self, gid, plat, fr, aliases):
        names = [a.strip() for a in aliases.split("|") if a.strip()]
        self.id, self.platform, self.franchise, self.display = gid, plat, fr, names[0]
        self.aliases = tuple(names)
        self._res = None

    @property
    def res(self):
        """Expresiones de los alias, compiladas al primer uso: importar el motor (los cuatro servicios, la sombra
        del escáner) no paga ~1000 compilaciones que solo usan el inventario y las herramientas."""
        if self._res is None:
            out = []
            for a in self.aliases:
                rx, toks = _alias_regex(a)
                if rx:
                    out.append((re.compile(rx), len(toks), sum(len(w) for w in toks)))
            self._res = out
        return self._res


GAMES = tuple(_Game(*g) for g in _G)
GAME_BY_ID = {g.id: g for g in GAMES}
assert len(GAME_BY_ID) == len(GAMES), "ids de juego repetidos"
_FRANCHISE_RES = tuple((f, re.compile(r"\b" + re.escape(f) + r"\b"))
                       for f in sorted({_canon(x) for x in FRANCHISES}, key=len, reverse=True))

# Señales del nombre
_REPRO = re.compile(r"\b(repro|reproduccion|reproduction|riproduzione|replica|bootleg|fake|falso|falsificado|"
                    r"copia|copie|no original|non original|pirata|custom)\b")
_FLASHCART = re.compile(r"\b(r4i?|r4 3ds|flash ?carts?|flashcard|everdrive|ez ?flash|sky3ds|gateway 3ds)\b")
_EMPTY = re.compile(r"\b(caja vacia|cajas vacias|solo (?:la )?caja|solo caratula|(?<!sin )caratula|caja sin (?:juego|cartucho|"
                    r"disco)|sin cartucho|sin juego|sin disco|sin umd|empty (?:box|case)|boite vide|boitier vide|"
                    r"custodia vuota|scatola vuota|box only|case only)\b")
_DIGITAL = re.compile(r"\b(codigo|codigos|code|digital|descarga|descargable|dlc|eshop|psn|cuenta)\b")
_MULTI = re.compile(r"\b(\d{2,4} ?(?:en|in|em) ?1|multi ?juegos?|multi ?games?|multicart\w*|\d{3,4} (?:juegos|games))\b")
_SPECIAL = re.compile(r"\b(coleccionista|collector s?|collectors|limitada|limited|steelbook|special edition|"
                      r"edicion especial|premium|game of the year|goty|signature|day one|bundle|pack)\b")


def _strip_platform_words(t):
    t = re.sub(r"\b(para|pour|per|for)\s+(nintendo\s+)?(new\s+)?(3ds|2ds|ds|switch( 2)?|psp|ps vita|vita|gba|"
               r"game boy( advance| color)?)\b", " ", t)
    return t


def _match_games(t, platform=None):
    """Entradas cuyo alias aparece como frase en `t` (ya canónico). Prefiere el alias más largo; si dos entradas
    empatan, se devuelven todas (ambiguo)."""
    hits = []
    for g in GAMES:
        if platform and g.platform != platform:
            continue
        best = None
        for rx, n, ln in g.res:
            m = rx.search(t)
            if m and (best is None or (n, ln) > best[0]):
                best = ((n, ln), m.start(), m.end())
        if best:
            hits.append((best[0], best[1], best[2], g))
    if not hits:
        return []
    # Un alias contenido en otro más largo de otra entrada pierde («pokemon negra» dentro de «pokemon negra 2»)
    hits.sort(key=lambda h: (-h[0][0], -h[0][1]))
    keep = []
    for h in hits:
        if any(k[1] <= h[1] and h[2] <= k[2] and k[0] > h[0] for k in keep):
            continue
        keep.append(h)
    return keep


def identify(name, category="game", platform=None, also=()):
    """Identidad de un artículo a partir de su nombre. Nunca inventa: si el nombre solo da la franquicia, lo dice.

    Devuelve un dict: product (nombre canónico o el limpio), canonical_id, platform, franchise, franchise_only,
    generic (sin título), ambiguous_ids, edition (edición especial nombrada), empty_box, reproduction, flashcart,
    digital, multicart, aliases (para buscar el mismo juego en un texto o una ficha)."""
    raw = str(name or "")
    t = _canon(raw)
    out = {"product": re.sub(r"\s+", " ", raw).strip()[:120], "canonical_id": None, "platform": platform,
           "franchise": None, "franchise_only": False, "generic": False, "ambiguous_ids": [], "edition": None,
           "empty_box": bool(_EMPTY.search(t)), "reproduction": bool(_REPRO.search(t)),
           "flashcart": bool(_FLASHCART.search(t)), "digital": bool(_DIGITAL.search(t)),
           "multicart": bool(_MULTI.search(t)), "aliases": ()}
    m = _SPECIAL.search(t)
    if m:
        out["edition"] = m.group(1)
    if category not in ("game", None):
        return out
    named_plat = canonical_platform(raw)
    plat = named_plat or platform
    t2 = _strip_platform_words(t)
    # La plataforma del nombre manda; si no la hay, la dada y las que lee esa consola (`also`: la 3DS lee DS).
    # Sin ninguna plataforma no se identifica: «Tetris» puede ser de cualquier sistema.
    hits = []
    for p in ([plat] if named_plat else [plat] + [a for a in also if a != plat]) if plat else []:
        hits = _match_games(t2, p)
        if hits:
            break
    if len(hits) == 1 or (len(hits) > 1 and hits[0][0] > hits[1][0]):
        g = hits[0][3]
        out.update(product=g.display, canonical_id=g.id, platform=g.platform, franchise=g.franchise,
                   aliases=g.aliases)
        return out
    if len(hits) > 1:
        out["ambiguous_ids"] = [h[3].id for h in hits][:6]
        out["franchise"] = hits[0][3].franchise
    rest = [w for w in t2.replace(".", " ").replace("+", " ").split() if w not in _FILLER and not w.isdigit()]
    for f, rx in _FRANCHISE_RES:
        if rx.search(t2):
            out["franchise"] = out["franchise"] or f
            ftoks = set(f.split())
            others = [w for w in rest if w not in ftoks]
            nums = [w for w in t2.split() if w.isdigit() and w not in ("3", "2")]
            if not others and not nums and not out["ambiguous_ids"]:
                out["franchise_only"] = True
            break
    if not rest and not out["franchise"]:
        out["generic"] = True
    return out


def find_titles(text, platform=None):
    """Títulos canónicos nombrados en un texto libre (título o descripción), con su posición: [(id, inicio, fin)].
    Solo frases completas de un alias; una plataforma dada filtra los de otras."""
    t = _strip_platform_words(_canon(text))
    out = []
    for g in GAMES:
        if platform and g.platform != platform:
            continue
        for rx, _n, _l in g.res:
            m = rx.search(t)
            if m:
                out.append((g.id, m.start(), m.end()))
                break
    # quita los contenidos en otro más largo (pokemon negra ⊂ pokemon negra 2)
    out.sort(key=lambda x: (x[1], -(x[2] - x[1])))
    keep = []
    for h in out:
        if any(k[1] <= h[1] and h[2] <= k[2] and (k[2] - k[1]) > (h[2] - h[1]) for k in keep):
            continue
        keep.append(h)
    return keep


def franchise_of(name):
    t = _canon(name)
    for f, rx in _FRANCHISE_RES:
        if rx.search(t):
            return f
    return None


# ---------------------------------------------------------------------------------------------------------------
# Fichas CeX: grado, título y compatibilidad (las mismas tablas que el texto y la visión)
# ---------------------------------------------------------------------------------------------------------------
def cex_box_grade(box_name):
    """Grado de una ficha CeX: caja, manual, rebajada y extras de la ficha («+ Pokéwalker»)."""
    t = _canon(box_name)
    g = {"box": None, "manual": None, "rebajada": bool(re.search(r"\brebajad[ao]\b|\bgrad[oe]? b\b", t)),
         "extras": [], "without": []}
    if re.search(r"\bsin caja\b", t):
        g["box"] = False
    elif re.search(r"\bcaja\b", t):
        g["box"] = True
    if re.search(r"\bsin manual\b", t):
        g["manual"] = False
    elif re.search(r"\bmanual\b", t):
        g["manual"] = True
    for x in ("pokewalker", "adaptador wi fi", "wireless adapter", "funda", "juego", "dlc", "cargador"):
        if re.search(rf"\bsin {x}\b", t):
            g["without"].append(x)
        elif re.search(rf"\+ ?{x}\b|\bcon {x}\b", t):
            g["extras"].append(x)
    return g


def cex_box_core(box_name):
    """Nombre de la ficha sin el grado (lo que va tras la última coma si es grado) ni paréntesis de grado."""
    s = str(box_name or "")
    s = re.sub(r",\s*(sin caja|caja|rebajad[ao]|\+ ?manual.*|sin manual.*|con caja.*)\s*$", "", s, flags=re.I)
    s = re.sub(r"\((?:sin|con)[^)]*\)", " ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" ,")


def match_cex_box(canonical_id, box_name, box_platform):
    """¿Es esta ficha CeX el mismo juego canónico? Plataforma estricta y alias completo; nunca por franquicia."""
    g = GAME_BY_ID.get(canonical_id or "")
    if g is None or (box_platform and box_platform != g.platform):
        return False
    ident = identify(cex_box_core(box_name), "game", g.platform)
    return ident["canonical_id"] == g.id


def box_compatible(item_packaging, grade):
    """¿Encaja el grado de la ficha con lo que se sabe del artículo? (None = no consta: compatible, rango)."""
    pk = item_packaging or {}
    if grade.get("rebajada"):
        return False
    b = pk.get("box")
    if b is True and grade.get("box") is False:
        return False
    if b is False and grade.get("box") is True:
        return False
    m = pk.get("manual")
    if m is False and grade.get("manual") is True:
        return False
    for x in grade.get("extras") or ():
        if x not in [str(a).lower() for a in (pk.get("extras") or [])]:
            return False   # la ficha incluye algo (Pokéwalker) que el artículo no trae
    return True


# ---------------------------------------------------------------------------------------------------------------
# Accesorios y estado
# ---------------------------------------------------------------------------------------------------------------
ACCESSORIES = (
    # (canónico, patrón, plataforma o None, con valor de reventa propio)
    ("Pro Controller", r"\bpro controller\b|\bmando pro\b", "switch", True),
    ("Joy-Con", r"\bjoy ?cons?\b", "switch", True),
    ("Joy-Con 2", r"\bjoy ?cons? 2\b", "switch 2", True),
    ("DualSense", r"\bdual ?sense\b", "ps5", True),
    ("DualShock 4", r"\bdual ?shock ?4\b", "ps4", True),
    ("Pokéwalker", r"\bpoke ?walker\b", "ds", True),
    ("Wireless Adapter GBA", r"\bwireless adapter\b|\badaptador (inalambrico|wi ?fi)\b", "gba", True),
    ("Game Boy Camera", r"\bgame ?boy camera\b", "game boy", True),
    ("Game Boy Printer", r"\bgame ?boy printer\b", "game boy", True),
    ("Memory Stick", r"\bmemory stick\b", "psp", True),
    ("Tarjeta de memoria PS Vita", r"\b(tarjeta|memory card|carte memoire)\b.*\bvita\b|\bvita\b.*\b(tarjeta|memory card)\b",
     "ps vita", True),
    ("Amiibo", r"\bamiibos?\b", None, True),
    ("Go!Cam", r"\bgo ?cam\b", "psp", True),
    ("Ring-Con", r"\bring ?con\b", "switch", True),
    ("Volante", r"\bvolante\b|\bsteering wheel\b|\bwheel\b", None, False),
    ("Funda", r"\bfundas?\b|\bcase\b|\bestuche\b|\bhousse\b|\bcustodia\b|\bpochette\b|\bbolsa\b", None, False),
    ("Cargador", r"\bcargador\b|\bcharger\b|\bchargeur\b|\balimentador\b|\badaptador de corriente\b", None, False),
    ("Dock", r"\bdock\b|\bbase\b", None, False),
    ("Cable HDMI", r"\bhdmi\b", None, False),
    ("Protector de pantalla", r"\bprotector\b|\bcristal templado\b", None, False),
    ("Stylus", r"\bstylus\b|\blapiz\b|\bpuntero\b", None, False),
)
_ACC_RES = tuple((c, re.compile(rx), p, v) for c, rx, p, v in ACCESSORIES)
_THIRD_PARTY = re.compile(r"\b(compatible|generico|generica|generic|no oficial|non officiel|non ufficiale|"
                          r"third party|3rd party|clon|replica|nacon|powera|8bitdo|ipega|dobe|hori|subsonic|"
                          r"bigben|ardistel|mars gaming|nitro deck)\b")
_OFFICIAL = re.compile(r"\b(original|oficial|official|officiel|ufficiale|nintendo|sony)\b")


def accessory_info(name):
    """Accesorio canónico, si es oficial (True/False/None) y si tiene valor de reventa propio."""
    t = _canon(name)
    for c, rx, p, v in _ACC_RES:
        if rx.search(t):
            third = bool(_THIRD_PARTY.search(t))
            official = False if third else (True if _OFFICIAL.search(t) else None)
            return {"canonical": c, "platform": p, "value": v and not third, "official": official,
                    "third_party": third}
    return {"canonical": None, "platform": None, "value": False, "official": None,
            "third_party": bool(_THIRD_PARTY.search(t))}


DEFECT_CLAIMED, WORKING_CLAIMED, CONDITION_UNKNOWN, BROKEN_CONFIRMED = (
    "defect_claimed", "working_claimed", "unknown", "broken_confirmed")
_DEFECT = re.compile(r"\b(no funciona|no enciende|no carga|no lee|averiad[oa]s?|rot[oa]s?|para piezas|despiece|"
                     r"bloquead[oa]|brick|pantalla rota|tactil no|ne fonctionne pas|en panne|hs|pour pieces|"
                     r"non funziona|guasto|per ricambi|broken|not working|for parts)\b")
_WORKING = re.compile(r"\b(funciona (perfectamente|bien|correctamente)|100 ?% funcional|probad[oa]|testead[oa]|"
                      r"fonctionne parfaitement|funziona perfettamente|fully working|tested)\b")


def condition_state(text, buyer_checked=None):
    """Estado: `broken_confirmed` solo si lo comprobó el comprador; `defect_claimed` si el vendedor admite una avería
    (afirmación contra su interés, pero no comprobada); `working_claimed` si dice que funciona; si no, `unknown`.
    Estado desconocido NO es avería."""
    if buyer_checked is not None:
        return BROKEN_CONFIRMED if buyer_checked == "broken" else "working_confirmed"
    t = _canon(text)
    if _DEFECT.search(t) and not re.search(r"\bno (esta )?rot[oa]\b|\bsin (golpes|rayas|roturas)\b", t):
        return DEFECT_CLAIMED
    if _WORKING.search(t):
        return WORKING_CLAIMED
    return CONDITION_UNKNOWN
