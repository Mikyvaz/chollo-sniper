"""Reproducción determinista de los filtros y del clasificador (sin IA, sin red).

    tools/run_isolated.sh tools/replay_filters.py [dias]            alertas reales contra passes_filters (aislado)
    python3 -I tools/replay_filters.py shadow --logs DIR [opciones] clasificador 4B en sombra sobre los logs
    python3 -I tools/replay_filters.py funnel [--db RUTA] [--hours N] embudo por radar, plataforma, etapa y motivo

1. `deals` (por defecto, aislado): recorre `deals` de los últimos N días (14 por defecto) y cuenta cuántos dejan de
   pasar `passes_filters` con el código y la `config.json` actuales, y repite los casos de la auditoría.
2. `shadow` (4B): reconstruye desde los logs de texto de los escáneres (`data/logs/{wallapop,vinted}-sniper.log*`)
   cada anuncio que llegó a la Puerta 1, con su radar (la línea `[RADAR …]` que cierra su consulta), la decisión de
   la Puerta 1, el resultado final de la visión o la valoración y si era candidato a flash. Clasifica el título con
   `listing_classifier` y mide: llamadas de Puerta 1 evitables, desacuerdos con la IA, posibles oportunidades que se
   perderían (alertas o anuncios que la IA dio por válidos), flash suprimidas y coste neto de saltarse la Puerta 1.
   Solo títulos (los logs no guardan la descripción): en producción el clasificador ve también la descripción.
   No abre la BD ni importa core_engine: se puede lanzar en el host con `python3 -I`.
3. `funnel` (4B): lee `radar_evaluations` en solo lectura (`mode=ro`) y agrupa por radar, plataforma, etapa y
   `reason_code`, más la clasificación en sombra guardada en `outcome_json`. Sin llamadas de IA.
"""
import argparse
import collections
import glob
import json
import os
import random
import re
import sqlite3
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "app") if os.path.isdir(os.path.join(_ROOT, "app")) else _ROOT)

# Coste medio por llamada (USD, tarifas verificadas del 10/12/2026, ai_cost_log de los últimos 7 días):
# Puerta 1 0,5420 $ / 2.415 llamadas; visión 0,5196 $ / 498 llamadas.
P1_USD = 0.5420 / 2415
VISION_USD = 0.5196 / 498

# (radar, título, descripción, precio, esperado)
CASOS = [
    ("switch_std_lite", "Mario Kart 8 Deluxe Nintendo Switch", "Juego en perfecto estado", 28, "RECHAZAR (T1.2)"),
    ("switch_std_lite", "Luigi's mansion 3 Nintendo switch", "", 35, "RECHAZAR (T1.2)"),
    ("switch_std_lite", "Joycon Nintendo switch", "Funcionan bien", 41, "RECHAZAR (T1.2)"),
    ("switch_std_lite", "Nintendo Switch V2 completa", "Incluye joy-con, dock y cargador original. Funciona perfecta.", 60, "PASAR"),
    ("switch_std_lite", "Switch neón 32gb", "Sin golpes ni rayadas, con caja", 60, "PASAR"),
    ("new_3ds_family", "New 3DS XL azul", "Pantalla superior e inferior sin rayadas, funciona perfecta", 95, "PASAR"),
    ("new_3ds_family", "Nintendo 3DS XL", "Se vende sin caja, no cargador. Funciona.", 70, "PASAR"),
    ("apple_high_liquidity", "iPad 9 64GB wifi", "Sin bloqueo iCloud, desvinculado. Batería 90%", 120, "PASAR"),
    ("ps5_consoles_gta6", "PS5 Slim digital", "Con 2 mandos y 3 juegos ps5. No acepto bizum, solo envío por la app", 280, "PASAR"),
    ("ps5_consoles_gta6", "PS5 slim lector", "Regalo mando de ps4. Perfecta", 290, "PASAR"),
    ("switch_oled", "Nintendo Switch OLED", "Joy-con sin problemas con drift, como nueva", 95, "PASAR"),
    ("steam_deck_handhelds", "Steam Deck 512GB", "Funciona perfecto, luz azul de carga ok", 240, "PASAR"),
    ("ps5_consoles_gta6", "PS5 Slim lector", "Solo bizum", 280, "BLOQUEAR"),
    ("new_3ds_family", "New 3DS XL azul", "Pantalla superior rota", 95, "BLOQUEAR"),
    ("steam_deck_handhelds", "Steam Deck 512GB", "Luz azul parpadeando", 240, "BLOQUEAR"),
]


# ==================== 1. ALERTAS CONTRA passes_filters (aislado) ====================

def replay_deals(dias):
    assert os.environ.get("SNIPER_ISOLATED") == "1", "Ejecuta con tools/run_isolated.sh"
    import core_engine as ce
    cfg = ce.load_config()
    targets = {t["id"]: t for t in cfg.get("targets", cfg.get("searches", []))}
    gb = cfg.get("global_blacklist", [])

    conn = sqlite3.connect(ce.DB_PATH)
    rows = conn.execute(
        "SELECT radar_id, title, description, price, platform FROM deals "
        "WHERE created_at >= datetime('now', ?)", (f"-{dias} days",)
    ).fetchall()
    conn.close()

    total = evaluadas = fallan = 0
    por_radar = {}
    ejemplos = []
    for radar, title, desc, price, platform in rows:
        total += 1
        t = targets.get(radar)
        if t is None:
            continue
        evaluadas += 1
        why = {}
        if not ce.passes_filters(title or "", desc or "", float(price or 0), t, gb, why=why):
            fallan += 1
            por_radar[radar] = por_radar.get(radar, 0) + 1
            if len(ejemplos) < 15:
                ejemplos.append((radar, platform, price, (title or "")[:70], why.get("code"), why.get("detail")))

    pasan = evaluadas - fallan
    pct = 100.0 * pasan / evaluadas if evaluadas else 100.0
    print(f"Replay de deals (últimos {dias} días): {total} alertas, {evaluadas} con radar vigente")
    print(f"  siguen pasando: {pasan}  |  dejan de pasar: {fallan}  |  {pct:.1f} % pasan")
    for r, n in sorted(por_radar.items(), key=lambda kv: -kv[1]):
        print(f"    {r}: {n}")
    for e in ejemplos:
        print(f"    - {e}")

    print("\nCasos de la auditoría (veredicto nuevo)")
    for radar, title, desc, price, esperado in CASOS:
        why = {}
        ok = ce.passes_filters(title, desc, price, targets[radar], gb, why=why)
        print(f"  [{radar}] {title!r} {price}€ -> passes={ok} {why.get('code', '')} | esperado={esperado}")


# ==================== 2. CLASIFICADOR EN SOMBRA SOBRE LOS LOGS ====================

_RX_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \[\w+\] \[PRINT\] (.*)$")
_RX_RADAR = re.compile(r"^\[RADAR (WALLAPOP|VINTED)\] (.*) \('(.*)'\): \d+ items")
_RX_P1 = re.compile(r"^\[(WALLAPOP|VINTED) DESCARTADO TEXTO PUERTA 1\] (.*) \((\d+)€\) -> (.*)$")
_RX_EVAL = re.compile(r"^\[EVALUANDO (WALLAPOP|VINTED) IA \+ \d+ FOTOS\](?: \[REBAJA -(\d+)€\])? (.*) \((\d+)€ \| Casa")
_RX_FLASH = re.compile(r"^\[⚡ FLASH (WALLAPOP|VINTED) <80ms\] (.*) \((\d+)€\) ->")
_RX_VISION = re.compile(r"^\[(WALLAPOP|VINTED) DESCARTADO IA\] (.*) \((\d+)€\) -> (.*)$")
_RX_VALUATION = re.compile(r"^\[(WALLAPOP|VINTED) DESCARTADO - (\d+)/10\] (.*) \((\d+)€ \| Casa: \d+€\) -> (.*)$")
_RX_ALERT = re.compile(r"^\[🔥 CHOLLO (WALLAPOP|VINTED) \((\d+)/10\) [^\]]*\] (.*) \(\d+€ (?:puesto en casa|en casa)\)")


def parse_logs(paths, name_to_id):
    """Anuncios que llegaron a la Puerta 1 (rechazados o enviados a visión), con su radar y resultado final."""
    out = []
    for path in sorted(paths):
        buf, flash, by_title = [], set(), {}
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _RX_TS.match(line.rstrip("\n"))
                if not m:
                    continue
                ts, msg = m.groups()
                r = _RX_RADAR.match(msg)
                if r:
                    name = r.group(2)
                    rid = name_to_id.get(name) or next((i for nm, i in name_to_id.items() if name.endswith(nm)), None)
                    for rec in buf:
                        rec["radar_id"] = rid
                        out.append(rec)
                    buf, flash, by_title = [], set(), {}
                    continue
                f = _RX_FLASH.match(msg)
                if f:
                    flash.add((f.group(2), int(f.group(3))))
                    continue
                p = _RX_P1.match(msg)
                if p:
                    plat, title, price, reason = p.groups()
                    buf.append(dict(ts=ts, platform=plat, title=title, price=int(price), p1="reject", p1_reason=reason,
                                    final="p1_reject", flash=(title, int(price)) in flash))
                    continue
                e = _RX_EVAL.match(msg)
                if e:
                    plat, drop, title, price = e.groups()
                    rec = dict(ts=ts, platform=plat, title=title, price=int(price), p1="pass", p1_reason="",
                               final="unknown", price_drop=bool(drop), flash=(title, int(price)) in flash)
                    buf.append(rec)
                    by_title[title] = rec
                    continue
                v = _RX_VISION.match(msg)
                if v and v.group(2) in by_title:
                    by_title[v.group(2)].update(final="vision_reject", final_reason=v.group(4))
                    continue
                v = _RX_VALUATION.match(msg)
                if v and v.group(3) in by_title:
                    by_title[v.group(3)].update(final="valuation_reject", final_reason=v.group(5), score=int(v.group(2)))
                    continue
                a = _RX_ALERT.match(msg)
                if a and a.group(3) in by_title:
                    by_title[a.group(3)].update(final="alert", score=int(a.group(2)))
    return out


def _pct(a, b):
    return f"{100.0 * a / b:.1f} %" if b else "—"


def shadow(args):
    import listing_classifier as lc
    with open(args.config, encoding="utf-8") as fh:
        cfg = json.load(fh)
    targets = {t["id"]: t for t in cfg.get("targets", [])}
    name_to_id = {t["name"]: t["id"] for t in cfg.get("targets", [])}
    paths = [p for pat in ("wallapop-sniper.log*", "vinted-sniper.log*") for p in glob.glob(os.path.join(args.logs, pat))]
    rows = [r for r in parse_logs(paths, name_to_id)
            if r.get("radar_id") in targets and args.since <= r["ts"] < args.until]
    if args.dedupe:  # el mismo anuncio puede aparecer en varias rotaciones o repetirse por caché
        seen, uniq = set(), []
        for r in rows:
            k = (r["platform"], r["radar_id"], r["title"], r["price"])
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        rows = uniq

    t0 = time.perf_counter()
    for r in rows:
        c = lc.classify(r["title"], "", targets[r["radar_id"]])
        r["clf"] = c.as_dict()
        r["flash_ok"], r["flash_why"] = lc.flash_verdict(c)
    elapsed = time.perf_counter() - t0

    n = len(rows)
    by = collections.Counter((r["clf"]["action"], r["p1"]) for r in rows)
    print(f"Clasificador {lc.RULES_VERSION} en sombra sobre {n} anuncios que llegaron a la Puerta 1 "
          f"({args.since} → {args.until}, hora de los logs) · {1e6 * elapsed / max(1, n):.0f} µs por anuncio")
    print("\nAcción del clasificador × decisión de la Puerta 1 (pass = enviado a visión)")
    for a in lc.ACTIONS:
        print(f"  {a:8s} reject={by[(a, 'reject')]:5d}  pass={by[(a, 'pass')]:5d}")

    rej = [r for r in rows if r["clf"]["action"] == "reject"]
    rej_agree = sum(r["p1"] == "reject" for r in rej)
    rej_vis = sum(r["p1"] == "pass" and r["final"] == "vision_reject" for r in rej)
    lost = [r for r in rej if r["final"] in ("alert", "valuation_reject")]
    unk = [r for r in rej if r["p1"] == "pass" and r["final"] == "unknown"]
    print(f"\nRechazos del clasificador: {len(rej)} ({_pct(len(rej), n)} de las llamadas de Puerta 1)")
    print(f"  la Puerta 1 también rechaza: {rej_agree} ({_pct(rej_agree, len(rej))})")
    print(f"  la Puerta 1 deja pasar y la visión rechaza: {rej_vis}")
    print(f"  la IA lo dio por producto válido (alerta o rechazo solo por valoración): {len(lost)}")
    print(f"  pasaron la Puerta 1 sin resultado final en el log: {len(unk)}")
    for r in lost[:20]:
        print(f"    ! [{r['radar_id']}] {r['title'][:70]} ({r['price']}€) -> {r['final']} {r.get('score', '')} "
              f"| clasif: {r['clf']['reason']} {r['clf']['evidence'][:1]}")

    adv = [r for r in rows if r["clf"]["action"] == "advance"]
    adv_rej = sum(r["p1"] == "reject" for r in adv)
    net = len(adv) * P1_USD - adv_rej * VISION_USD
    print(f"\nCandidatos claros (advance): {len(adv)}; la Puerta 1 rechaza {adv_rej} ({_pct(adv_rej, len(adv))}).")
    print(f"  Saltarse la Puerta 1 ahorraría {len(adv) * P1_USD:.4f} $ y costaría {adv_rej * VISION_USD:.4f} $ en "
          f"visión extra: neto {net:+.4f} $ (umbral de equilibrio: rechazo < {100 * P1_USD / VISION_USD:.0f} %)")

    print("\nPor radar y plataforma (llamadas de Puerta 1 en el periodo → evitables con enforce_reject)")
    grp = collections.defaultdict(lambda: [0, 0, 0, 0])
    for r in rows:
        g = grp[(r["radar_id"], r["platform"])]
        g[0] += 1
        g[1] += r["clf"]["action"] == "reject"
        g[2] += r["clf"]["action"] == "reject" and r["p1"] == "pass" and r["final"] == "vision_reject"
        g[3] += r["clf"]["action"] == "reject" and r["final"] in ("alert", "valuation_reject")
    tot_p1 = tot_vis = 0
    for (rid, plat), (calls, avoid, vis, lostn) in sorted(grp.items(), key=lambda kv: -kv[1][0]):
        save = avoid * P1_USD + vis * VISION_USD
        tot_p1 += avoid
        tot_vis += vis
        print(f"  {rid:22s} {plat:8s} {calls:5d} → {avoid:5d} ({_pct(avoid, calls):>7s}) · visión evitada {vis:3d} · "
              f"{save:.4f} $ · posibles pérdidas {lostn}")
    print(f"  TOTAL: {tot_p1} de {n} llamadas de Puerta 1 ({_pct(tot_p1, n)}) y {tot_vis} visiones · "
          f"{tot_p1 * P1_USD + tot_vis * VISION_USD:.4f} $ en el periodo")

    fl = [r for r in rows if r["flash"]]
    fl_sup = [r for r in fl if not r["flash_ok"]]
    fl_sup_bad = [r for r in fl_sup if r["final"] in ("alert", "valuation_reject")]
    fl_keep_noise = [r for r in fl if r["flash_ok"] and r["final"] in ("p1_reject", "vision_reject")]
    print(f"\nFlash (candidatos en el log; con flash_mode=off no se envían): {len(fl)}")
    print(f"  la política propuesta suprimiría {len(fl_sup)} ({_pct(len(fl_sup), len(fl))}); de ellas, la IA dio por "
          f"válido el producto en {len(fl_sup_bad)}")
    print(f"  seguirían saliendo {len(fl) - len(fl_sup)}, de las que la IA rechazó después {len(fl_keep_noise)}")
    why = collections.Counter(r["flash_why"] for r in fl_sup)
    print("  motivos de supresión: " + ", ".join(f"{k} {v}" for k, v in why.most_common()))

    print("\nDesacuerdos por motivo (clasificador rechaza, la Puerta 1 deja pasar)")
    dis = collections.Counter((r["clf"]["reason"], r["final"]) for r in rej if r["p1"] == "pass")
    for (reason, final), v in dis.most_common():
        print(f"  {reason:20s} {final:18s} {v}")

    if args.examples:
        random.seed(7)
        for label, pool in (("rechaza / Puerta 1 pasa", [r for r in rej if r["p1"] == "pass"]),
                            ("advance / Puerta 1 rechaza", [r for r in adv if r["p1"] == "reject"])):
            print(f"\nEjemplos: {label}")
            for r in random.sample(pool, min(len(pool), args.examples)):
                print(f"  [{r['radar_id'][:14]}] {r['title'][:72]} ({r['price']}€) -> {r['final']} | "
                      f"{r['clf']['reason']} {r['clf']['evidence'][:1]} | {(r.get('final_reason') or r['p1_reason'])[:60]}")

    if args.sample:
        write_review_sample(rows, args.sample, args.sample_size)


def write_review_sample(rows, path, size):
    """Muestra estratificada para revisión humana: aceptados, descartados, ambiguos y lotes, más todos los
    desacuerdos con riesgo. Sin etiquetas inventadas: `human_label` queda vacío. Títulos sin datos de contacto."""
    from text_rules import anonymize_listing_text
    random.seed(11)
    strata = collections.OrderedDict()
    strata["posible_perdida"] = [r for r in rows if r["clf"]["action"] == "reject" and r["final"] in ("alert", "valuation_reject")]
    strata["rechazo_vs_p1_pasa"] = [r for r in rows if r["clf"]["action"] == "reject" and r["p1"] == "pass"]
    strata["rechazo_acuerdo"] = [r for r in rows if r["clf"]["action"] == "reject" and r["p1"] == "reject"]
    strata["lote"] = [r for r in rows if r["clf"]["kind"] in ("lot", "games_lot")]
    strata["ambiguo"] = [r for r in rows if r["clf"]["action"] == "ask_ai" and r["clf"]["kind"] != "lot"]
    strata["candidato_claro"] = [r for r in rows if r["clf"]["action"] == "advance"]
    strata["aceptado_ia"] = [r for r in rows if r["final"] in ("alert", "valuation_reject")]
    per = max(1, size // len(strata))
    picked, seen = [], set()
    for name, pool in strata.items():
        take = pool if name == "posible_perdida" else random.sample(pool, min(len(pool), per))
        for r in take:
            k = (r["platform"], r["radar_id"], r["title"], r["price"])
            if k in seen:
                continue
            seen.add(k)
            picked.append({"stratum": name, "ts": r["ts"], "platform": r["platform"], "radar_id": r["radar_id"],
                           "title_anon": anonymize_listing_text(r["title"]), "price": r["price"],
                           "classifier": r["clf"], "p1": r["p1"], "final": r["final"],
                           "ai_reason": (r.get("final_reason") or r["p1_reason"])[:160],
                           "human_label": None, "human_notes": ""})
    with open(path, "w", encoding="utf-8") as fh:
        for p in picked:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")
    print(f"\nMuestra de revisión: {len(picked)} anuncios en {path} "
          "(" + ", ".join("%s %d" % (k, len(v) if k == "posible_perdida" else min(len(v), per))
                         for k, v in strata.items()) + ")")


# ==================== 3. EMBUDO (solo lectura) ====================

def funnel(args):
    db = args.db or os.getenv("DB_PATH") or "./data/sniper.db"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    since = time.time() - args.hours * 3600.0
    cols = {r[1] for r in conn.execute("PRAGMA table_info(radar_evaluations)")}
    code = "COALESCE(reason_code, stage)" if "reason_code" in cols else "stage"
    rows = conn.execute(
        f"SELECT radar_id, platform, status, COALESCE(stage, '-'), {code}, COUNT(*) FROM radar_evaluations "
        "WHERE updated_at >= ? GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 2, 6 DESC", (since,)).fetchall()
    print(f"Embudo de las últimas {args.hours:g} h ({db}): radar · plataforma · estado · etapa · motivo")
    for rid, plat, st, stage, rc, n in rows:
        print(f"  {rid:22s} {plat:8s} {st:9s} {stage:20s} {rc or '-':24s} {n}")
    tot = collections.Counter()
    for rid, plat, st, stage, rc, n in rows:
        tot[(stage, rc)] += n
    print("\nTotal por etapa y motivo")
    for (stage, rc), n in tot.most_common():
        print(f"  {stage:20s} {rc or '-':24s} {n}")
    try:
        sh = conn.execute(
            "SELECT json_extract(outcome_json, '$.clf.action'), stage, COUNT(*) FROM radar_evaluations "
            "WHERE updated_at >= ? AND json_extract(outcome_json, '$.clf.action') IS NOT NULL "
            "GROUP BY 1, 2 ORDER BY 3 DESC", (since,)).fetchall()
    except sqlite3.OperationalError:
        sh = []
    if sh:
        print("\nClasificador en sombra (acción) × etapa real de salida")
        for action, stage, n in sh:
            print(f"  {action:8s} {stage or '-':20s} {n}")
        fl = conn.execute(
            "SELECT json_extract(outcome_json, '$.flash.sent'), json_extract(outcome_json, '$.flash.proposed_ok'), "
            "COUNT(*) FROM radar_evaluations WHERE updated_at >= ? AND json_extract(outcome_json, '$.flash') "
            "IS NOT NULL GROUP BY 1, 2", (since,)).fetchall()
        for sent, ok, n in fl:
            print(f"  flash candidata · enviada={sent} · política propuesta={'sale' if ok else 'suprime'}: {n}")
    conn.close()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].isdigit():
        return replay_deals(int(argv[0]) if argv else 14)
    ap = argparse.ArgumentParser(prog="replay_filters.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shadow", help="clasificador 4B en sombra sobre los logs de los escáneres")
    s.add_argument("--logs", required=True, help="directorio con wallapop-sniper.log* y vinted-sniper.log*")
    s.add_argument("--config", default=os.path.join(_ROOT, "config.json"))
    s.add_argument("--since", default="0000")
    s.add_argument("--until", default="9999")
    s.add_argument("--dedupe", action="store_true", help="un anuncio por radar, título y precio")
    s.add_argument("--examples", type=int, default=0)
    s.add_argument("--sample", default=None, help="JSONL de salida con la muestra de revisión humana")
    s.add_argument("--sample-size", type=int, default=210)
    f = sub.add_parser("funnel", help="embudo por radar, plataforma, etapa y motivo (solo lectura)")
    f.add_argument("--db", default=None)
    f.add_argument("--hours", type=float, default=24.0)
    args = ap.parse_args(argv)
    return shadow(args) if args.cmd == "shadow" else funnel(args)


if __name__ == "__main__":
    main()
