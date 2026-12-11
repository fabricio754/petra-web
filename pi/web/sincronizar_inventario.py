#!/usr/bin/env python3
"""Trae el inventario diario de massi-db y lo vuelca en pi/web/conjuntos.json.

Uso (desde la raíz del repo):
    MASSI_DB_URL=postgres://... python3 pi/web/sincronizar_inventario.py
    python3 pi/web/sincronizar_inventario.py --desde volcado.json   # sin base: usa un volcado

Después corre `python3 pi/web/generar_paginas.py` para regenerar las páginas.

Reglas:
- Solo inmuebles activos de conjuntos activos. Se excluyen los marcados es_inmobiliaria.
- Del anunciante solo se trae su WhatsApp (propietario_telefono), para que el botón «Contacto»
  de la ficha le escriba directo. Ningún otro dato del propietario se publica.
- Los inmuebles de un conjunto se reemplazan por los de la base. Lo editorial del conjunto
  (texto, fotos, zonas comunes, videos, publicar) se conserva tal cual está en el JSON.
- Todo conjunto activo de la base se publica solo (nuevo o existente). Para esconder uno a mano,
  pon "ocultar": true en el JSON; la sincronización lo respeta.
- Coordenadas: si un conjunto no tiene lat/lng se buscan solas, en este orden y sin inventar:
  1) el enlace de Google Maps del conjunto (si trae @lat,lng o !3d…!4d…),
  2) Google (Geocoding por place_id del enlace), si existe el secreto GOOGLE_MAPS_KEY,
  3) OpenStreetMap, solo si hay un lugar con el mismo nombre del conjunto.
  Todo a menos de 35 km del centro de su ciudad. Si nada da un punto confiable, queda sin pin.
- Precios absurdos (arriendo > $50 M, venta < $20 M), 0 habitaciones o áreas < 15 m²
  se tratan como dato faltante («Consultar»).
- Código corto de cada inmueble: <abreviatura del conjunto>-<id en massi-db>, ej. TS2-119.
"""
import json
import os
import re
import sys
import unicodedata

ANTES = 0
RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATOS = os.path.join(RAIZ, "pi", "web", "conjuntos.json")

SQL_INMUEBLES = """
SELECT c.codigo AS conjunto_codigo, i.id, i.tipo, i.operacion, i.habitaciones, i.banos, i.m2, i.precio, i.propietario_telefono,
       i.creado_en::date::text AS creado
FROM inmuebles_visitante i JOIN conjuntos_visitante c ON c.id = i.conjunto_id
WHERE i.activo AND c.estado = 'activo' AND NOT COALESCE(i.es_inmobiliaria, false)
ORDER BY c.codigo, i.id
"""
SQL_CONJUNTOS = """
SELECT codigo, nombre, ciudad, barrio, direccion, ubicacion_maps, COALESCE(qr_instalado, false) AS qr_instalado
FROM conjuntos_visitante WHERE estado = 'activo' ORDER BY codigo
"""
SQL_MEDIA = """
SELECT c.codigo AS conjunto_codigo, m.tipo, m.url, m.nota
FROM petra_conjunto_media m JOIN conjuntos_visitante c ON c.id = m.conjunto_id
WHERE m.inmueble_id IS NULL AND m.tipo NOT IN ('inventario', 'otro') AND m.mime LIKE 'image/%'
ORDER BY c.codigo, m.id
"""

CIUDADES = {"bogota": "Bogotá", "zipaquira": "Zipaquirá", "medellin": "Medellín", "chia": "Chía"}
FOTO_MALA = re.compile(r"comprobante|pago|incentivo|nequi|daviplata|transferencia|\bqr\b|display|mostrador|cartelera|libro|recibo|factura|c[eé]dula|documento|pantallazo|captura|chat|whatsapp|\btemp\b|aviso|letrero|se vende|se arrienda", re.I)
TIPOS_FOTO = {"frente_conjunto": 0, "foto_conjunto": 1, "zonas_comunes": 2}
TIPOS_FOTO_ALT = {"frente_conjunto": "Fachada de {}", "zonas_comunes": "Zonas comunes de {}"}
TIPOS_OK = {"apartamento", "apartaestudio", "penthouse", "casa", "local", "habitacion", "parqueadero", "oficina", "lote"}


def leer_base(url):
    import psycopg  # pip install "psycopg[binary]"
    with psycopg.connect(url, connect_timeout=30) as con, con.cursor() as cur:
        out = {}
        for clave, sql in (("inmuebles", SQL_INMUEBLES), ("conjuntos", SQL_CONJUNTOS), ("media", SQL_MEDIA)):
            cur.execute(sql)
            cols = [d.name for d in cur.description]
            out[clave] = [dict(zip(cols, fila)) for fila in cur.fetchall()]
        return out


def sin_tildes(t):
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower().strip()


def ciudad(t):
    return CIUDADES.get(sin_tildes(t), (t or "").strip())


def abreviatura(nombre, usadas):
    palabras = [p for p in re.split(r"[^A-Za-z0-9ÁÉÍÓÚÑáéíóúñ]+", nombre) if p and p.lower() not in ("de", "del", "la", "el", "los", "las", "y", "conjunto", "parque", "residencial")]
    if len(palabras) == 1:
        base = sin_tildes(palabras[0])[:3].upper()
    else:
        base = "".join(sin_tildes(p) if any(ch.isdigit() for ch in p) else sin_tildes(p)[0] for p in palabras[:3]).upper()
    base = base or "PI"
    abrev, n = base, 2
    while abrev in usadas:
        abrev, n = f"{base}{n}", n + 1
    return abrev


def limpio(v, minimo=None, maximo=None):
    if v in (None, "", 0):
        return None
    v = int(v)
    if (minimo is not None and v < minimo) or (maximo is not None and v > maximo):
        return None
    return v


def tel_wa(t):
    """Número de WhatsApp en formato internacional (57 + 10 dígitos para Colombia) o None."""
    d = re.sub(r"\D", "", str(t or ""))
    if len(d) == 10 and d.startswith("3"):
        d = "57" + d
    return d if 11 <= len(d) <= 15 else None


def inmueble(fila, abrev):
    tipo = sin_tildes(fila["tipo"]) or "apartamento"
    op = sin_tildes(fila["operacion"])
    if op not in ("venta", "arriendo") or tipo not in TIPOS_OK:
        return None
    precio = limpio(fila.get("precio"), *( (100_000, 50_000_000) if op == "arriendo" else (20_000_000, 20_000_000_000) ))
    sin_alcobas = tipo in ("parqueadero", "local", "lote", "oficina")
    i = {
        "ref": f"{abrev}-{fila['id']}",
        "codigo": f"{abrev}-{fila['id']}",
        "id_db": fila["id"],
        "tipo": tipo,
        "operacion": op,
        "precio": precio,
        "m2": limpio(fila.get("m2"), 8 if tipo == "parqueadero" else 15, 5000),
        "habitaciones": None if sin_alcobas else limpio(fila.get("habitaciones"), 1, 12),
        "banos": None if tipo == "parqueadero" else limpio(fila.get("banos"), 1, 10),
        "publicado": fila.get("creado"),
        "wa_anunciante": tel_wa(fila.get("propietario_telefono")),
        # Verificación PETRA: solo si la base lo trae (fecha de la revisión)
        "verificado": fila.get("verificado_en"),
        "disponible_confirmado": fila.get("disponibilidad_confirmada_en"),
    }
    return {k: v for k, v in i.items() if v is not None}


CENTROS = {"bogota": (4.6533, -74.0836), "zipaquira": (5.0221, -74.0048), "medellin": (6.2442, -75.5812),
           "chia": (4.8617, -74.0325), "soacha": (4.5794, -74.2168), "madrid (cundinamarca)": (4.7325, -74.2642),
           "madrid": (4.7325, -74.2642), "cali": (3.4516, -76.532), "cartagena": (10.391, -75.4794),
           "barranquilla": (10.9685, -74.7813), "pereira": (4.8133, -75.6961), "manizales": (5.0703, -75.5138)}
UA = "soypetra-web-sync/1.0 (+https://soypetra.com)"


def _get(url, timeout=20):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "es"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read(400000).decode("utf-8", "ignore")


def _km(a, b):
    import math
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def coordenadas(c):
    """Devuelve (lat, lng, fuente) o None. Nunca inventa: si no hay un punto confiable, None."""
    import time
    centro = CENTROS.get(sin_tildes(c.get("ciudad")))
    def ok(lat, lng):
        return -5 < lat < 14 and -82 < lng < -66 and (not centro or _km(centro, (lat, lng)) <= 35)
    mapa = (c.get("mapa") or "").strip()
    if mapa.startswith("http"):
        try:
            final, html = _get(mapa)
            for texto in (final, mapa):
                m = re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", texto) or re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", texto)
                if m and ok(float(m.group(1)), float(m.group(2))):
                    return float(m.group(1)), float(m.group(2)), "google-maps"
        except Exception as ex:
            print(f"  mapa sin coordenadas ({c['nombre']}): {ex}")
    import urllib.parse
    pid = re.search(r"query_place_id=([A-Za-z0-9_-]+)", mapa)
    clave = os.environ.get("GOOGLE_MAPS_KEY")
    if pid and clave:
        try:
            _, txt = _get("https://maps.googleapis.com/maps/api/geocode/json?place_id=" + pid.group(1) + "&key=" + clave)
            res = json.loads(txt).get("results") or []
            if res:
                g = res[0]["geometry"]["location"]
                if ok(g["lat"], g["lng"]):
                    return g["lat"], g["lng"], "google-place"
        except Exception as ex:
            print(f"  google place falló ({c['nombre']}): {ex}")
    # OpenStreetMap: solo si encuentra un lugar con el MISMO nombre del conjunto (no por dirección:
    # las direcciones colombianas en OSM caen en sitios equivocados).
    ciudad_t = re.sub(r"\s*\(.*\)", "", c.get("ciudad") or "")
    vacias = {"conjunto", "residencial", "de", "del", "la", "el", "los", "las", "y", "ph", "p.h.", "apartamentos", "agrupacion", "club", "etapa"}
    claves = [w for w in re.findall(r"[a-z0-9]+", sin_tildes(c["nombre"])) if w not in vacias]
    try:
        time.sleep(1.1)  # política de uso de Nominatim: 1 consulta por segundo
        _, txt = _get("https://nominatim.openstreetmap.org/search?format=json&limit=3&countrycodes=co&q=" + urllib.parse.quote(f"{c['nombre']}, {ciudad_t}, Colombia"))
        for r in json.loads(txt):
            nom = sin_tildes(r.get("name") or "")
            if claves and all(w in nom for w in claves) and r.get("class") not in ("highway", "boundary", "place"):
                lat, lng = float(r["lat"]), float(r["lon"])
                if ok(lat, lng):
                    return lat, lng, "openstreetmap-nombre"
    except Exception as ex:
        print(f"  nominatim falló ({c['nombre']}): {ex}")
    return None


def sincronizar(dump):
    with open(DATOS, encoding="utf-8") as f:
        D = json.load(f)
    global ANTES
    ANTES = sum(len(c.get("inmuebles", [])) for c in D["conjuntos"] if c.get("publicar"))
    por_codigo = {c["codigo"]: c for c in D["conjuntos"] if c.get("codigo")}
    usadas = {c.get("abreviatura") for c in D["conjuntos"] if c.get("abreviatura")}
    inm_por_conj = {}
    for fila in dump["inmuebles"]:
        inm_por_conj.setdefault(fila["conjunto_codigo"], []).append(fila)
    media_por_conj = {}
    for m in dump.get("media", []):
        media_por_conj.setdefault(m["conjunto_codigo"], []).append(m)

    nuevos, cambios = [], 0
    for base in dump["conjuntos"]:
        cod = base["codigo"]
        filas = inm_por_conj.get(cod, [])
        c = por_codigo.get(cod)
        if c is None:
            c = {"codigo": cod, "publicar": True, "nombre": base["nombre"].strip(),
                 "tipo_conjunto": "apartamentos" if not filas else "casas" if all(sin_tildes(f["tipo"]) == "casa" for f in filas) else
                 "locales" if all(sin_tildes(f["tipo"]) == "local" for f in filas) else "apartamentos",
                 "zonas_comunes": [], "fotos": [], "videos": [], "texto": [], "inmuebles": [], "origen": "massi-db"}
            D["conjuntos"].append(c)
            por_codigo[cod] = c
            nuevos.append(c["nombre"])
        if not c.get("abreviatura"):
            c["abreviatura"] = abreviatura(c["nombre"], usadas)
            usadas.add(c["abreviatura"])
        # completa (sin pisar) los datos editoriales del conjunto
        for campo, valor in (("ciudad", ciudad(base.get("ciudad"))), ("barrio", (base.get("barrio") or "").strip()),
                             ("direccion", (base.get("direccion") or "").strip()), ("mapa", (base.get("ubicacion_maps") or "").strip())):
            if valor and not c.get(campo):
                c[campo] = valor
        # enlace «Compartir» de Google Maps (maps.app.goo.gl / goo.gl / con @lat,lng) cargado en la base:
        # reemplaza al enlace anterior y manda sobre ubicaciones de OSM (es el punto exacto que dio el agente)
        mapa_db = (base.get("ubicacion_maps") or "").strip()
        fuente = c.get("geo_fuente") or ""
        sin_punto_bueno = not c.get("lat") or fuente.startswith("openstreetmap")
        if mapa_db and mapa_db != c.get("mapa") and sin_punto_bueno and re.search(r"goo\.gl/|@-?\d+\.\d+,|!3d-?\d", mapa_db):
            c["mapa"] = mapa_db
            for k in ("lat", "lng", "geo_fuente"):
                c.pop(k, None)
        # fotos del edificio: solo fachada, entrada y zonas comunes; nunca comprobantes, QR ni documentos
        fotos = [f for f in c.get("fotos", []) if not FOTO_MALA.search(f.get("alt", ""))]
        vistas = {f["origen"] for f in fotos}
        for m in sorted(media_por_conj.get(cod, []), key=lambda m: TIPOS_FOTO.get(m.get("tipo"), 9)):
            if len(fotos) >= 4:
                break
            if m.get("tipo") in TIPOS_FOTO and m["url"] not in vistas and not FOTO_MALA.search(m.get("nota") or ""):
                fotos.append({"origen": m["url"], "alt": TIPOS_FOTO_ALT.get(m["tipo"], "Foto de {}").format(c["nombre"])})
                vistas.add(m["url"])
        c["fotos"] = fotos
        # solo donde PETRA está de verdad: edificios con inventario activo o con QR instalado
        c["publicar"] = not c.get("ocultar") and bool(c.get("ciudad")) and (bool(filas) or bool(base.get("qr_instalado")))
        if not c["publicar"]:
            continue
        if c.get("geo_fuente") == "openstreetmap":  # ubicaciones por dirección: poco confiables, se rehacen
            for k in ("lat", "lng", "geo_fuente"):
                c.pop(k, None)
        if not (c.get("lat") and c.get("lng")) and "--sin-geo" not in sys.argv:
            r = coordenadas(c)
            if r:
                c["lat"], c["lng"], c["geo_fuente"] = round(r[0], 7), round(r[1], 7), r[2]
                print(f"  ubicado: {c['nombre']} ({r[2]})")
            else:
                print(f"  sin ubicación confiable: {c['nombre']}")
        nuevos_inm = [x for x in (inmueble(f, c["abreviatura"]) for f in filas) if x]
        if nuevos_inm != c.get("inmuebles"):
            cambios += 1
        c["inmuebles"] = nuevos_inm

    # conjuntos del JSON que ya no tienen inventario activo en la base
    activos = {b["codigo"] for b in dump["conjuntos"]}
    for c in D["conjuntos"]:
        if c.get("codigo") in activos and c["codigo"] not in inm_por_conj and c.get("inmuebles"):
            c["inmuebles"] = []
            cambios += 1

    total = sum(len(c["inmuebles"]) for c in D["conjuntos"] if c.get("publicar"))
    if total < ANTES * 0.5 and "--forzar" not in sys.argv:
        sys.exit(f"Freno de seguridad: la base trae {total} inmuebles publicables y la web tiene {ANTES}. "
                 "No se toca nada. Si la baja es real, corre con --forzar.")
    with open(DATOS, "w", encoding="utf-8") as f:
        json.dump(D, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"Sincronizado: {total} inmuebles publicados; {cambios} conjuntos con cambios; nuevos: {', '.join(nuevos) or 'ninguno'}")


if __name__ == "__main__":
    if "--desde" in sys.argv:
        with open(sys.argv[sys.argv.index("--desde") + 1], encoding="utf-8") as f:
            volcado = json.load(f)
    else:
        url = os.environ.get("MASSI_DB_URL")
        if not url:
            sys.exit("Falta MASSI_DB_URL (o usa --desde volcado.json)")
        volcado = leer_base(url)
    sincronizar(volcado)
