#!/usr/bin/env python3
"""Genera las páginas públicas de inmuebles de soypetra.com desde pi/web/conjuntos.json.

Uso (desde la raíz del repo):
    python3 pi/web/generar_paginas.py

Qué genera:
    /conjuntos/                         índice de edificios conectados
    /conjuntos/<conjunto>-<ciudad>/     página de cada edificio
    /conjuntos/<conjunto>-<ciudad>/<inmueble>/   página de cada inmueble
    /barrios/<barrio>-<ciudad>/         página por barrio
    /ciudades/<ciudad>/                 página por ciudad
    /inmobiliaria/...                   redirecciones de las URL viejas (PR 6)
    index.html                          bloque «buscador + edificios» y <head> de la landing
    sitemap.xml, robots.txt
    img/conjuntos/<slug>/*.webp         fotos optimizadas (y og.jpg para WhatsApp)
    pi/web/FALTANTES.md                 lo que falta en los datos (precio, m², fotos...)

Nunca inventa datos: si falta precio, m² o habitaciones, la página dice «Consultar»
y el faltante queda en FALTANTES.md.
"""
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import sys
import unicodedata
import urllib.parse
import urllib.request

# fotos que NO son del edificio y nunca se publican (comprobantes, QR, carteleras, documentos...)
FOTO_MALA = re.compile(r"comprobante|pago|incentivo|nequi|daviplata|transferencia|\bqr\b|display|mostrador|cartelera|libro|recibo|factura|c[eé]dula|documento|pantallazo|captura|chat|whatsapp|\btemp\b|aviso|letrero|se vende|se arrienda", re.I)


def fotos_validas(c):
    return [f for f in c.get("fotos", []) if f.get("origen") and not FOTO_MALA.search(f.get("alt", "") + " " + f.get("tipo", ""))]


RAIZ = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATOS = os.path.join(RAIZ, "pi", "web", "conjuntos.json")
CACHE = os.path.join(RAIZ, "pi", "web", ".cache")
HOY = datetime.date.today().isoformat()

try:
    from PIL import Image, ImageOps
except ImportError:  # sin Pillow no se pueden crear las WebP
    Image = None

# ----------------------------------------------------------------- utilidades

def sin_tildes_web(t):
    return unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()


def slug(txt):
    txt = unicodedata.normalize("NFKD", str(txt)).encode("ascii", "ignore").decode()
    txt = re.sub(r"[^a-zA-Z0-9]+", "-", txt).strip("-").lower()
    return txt


def cap(txt):
    return txt[:1].upper() + txt[1:]


def e(txt):
    return html.escape(str(txt), quote=True)


_SIMB_RE = re.compile(r"#i-([a-z0-9_]+)")


def con_sprite(html):
    """Pone una sola vez cada ícono usado (los <use href="#i-..."> lo reutilizan)."""
    if "<body" not in html:
        return html
    usados = sorted({n for n in _SIMB_RE.findall(html) if n in ICONOS or n == "wa"})
    if not usados:
        return html
    simb = "".join(f'<symbol id="i-{n}" viewBox="0 0 24 24">{WA_PATH if n == "wa" else ICONOS[n]}</symbol>' for n in usados)
    k = html.index(">", html.index("<body")) + 1
    return html[:k] + f'<svg width="0" height="0" style="position:absolute;overflow:hidden" aria-hidden="true" focusable="false"><defs>{simb}</defs></svg>' + html[k:]


def escribir(ruta_rel, contenido):
    if ruta_rel.endswith(".html"):
        contenido = con_sprite(contenido)
    ruta = os.path.join(RAIZ, ruta_rel)
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(contenido)


def pesos(valor):
    return "$" + f"{int(valor):,}".replace(",", ".")


def jsonld(obj):
    return '<script type="application/ld+json">' + json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + "</script>"


LOCALIDADES_BOG = ["Usaquén", "Chapinero", "Santa Fe", "San Cristóbal", "Usme", "Tunjuelito", "Bosa", "Kennedy", "Fontibón", "Engativá", "Suba",
                  "Barrios Unidos", "Teusaquillo", "Los Mártires", "Antonio Nariño", "Puente Aranda", "La Candelaria", "Rafael Uribe Uribe", "Ciudad Bolívar", "Sumapaz"]
TIPOS = {
    "apartamento": ("Apartamento", "Apartamentos", "Apartment"),
    "apartaestudio": ("Apartaestudio", "Apartaestudios", "Apartment"),
    "penthouse": ("Penthouse", "Penthouses", "Apartment"),
    "casa": ("Casa", "Casas", "House"),
    "local": ("Local", "Locales", "Accommodation"),
    "oficina": ("Oficina", "Oficinas", "Accommodation"),
    "habitacion": ("Habitación", "Habitaciones", "Room"),
    "parqueadero": ("Parqueadero", "Parqueaderos", "Accommodation"),
    "lote": ("Lote", "Lotes", "Accommodation"),
}
FUENTES = {
    "qr": "en el QR del conjunto", "tiktok": "en TikTok", "ig": "en Instagram",
    "fb": "en Facebook", "yt": "en YouTube", "grupo": "en un grupo de Facebook",
    "marketplace": "en Marketplace", "fincaraiz": "en Fincaraíz", "google": "en Google",
}
ORIGEN_DEFECTO = "en soypetra.com"

# --------------------------------------------------------------------- datos

with open(DATOS, encoding="utf-8") as f:
    D = json.load(f)
S = D["sitio"]
DOM = S["dominio"].rstrip("/")
FALTA = []  # (conjunto, inmueble/campo, qué falta)


def url_abs(ruta):
    return DOM + ruta


def ops_texto(ops):
    ops = [o for o in ("venta", "arriendo") if o in ops]
    return " y ".join(ops) if ops else "venta y arriendo"


conjuntos = []
for c in D["conjuntos"]:
    nombre = c["nombre"]
    if not c.get("publicar"):
        faltan = [k for k in ("barrio", "direccion") if not c.get(k)]
        FALTA.append((nombre, "conjunto sin publicar", "falta " + ", ".join(faltan) if faltan else "marcado publicar=false"))
        continue
    c["corto"] = c.get("nombre_corto") or nombre
    c["slug"] = slug(f"{nombre} {c['ciudad']}")
    c["url"] = f"/conjuntos/{c['slug']}/"
    c["ciudad_slug"] = slug(c["ciudad"])
    c["barrio_slug"] = slug(f"{c['barrio']} {c['ciudad']}") if c.get("barrio") else ""
    # zona para filtrar: en Bogotá la localidad (dato o nombre dentro del barrio); en otras ciudades el barrio
    _zn = c.get("localidad") or ""
    if not _zn and c["ciudad_slug"] == "bogota":
        _bs = slug(c.get("barrio") or "")
        _zn = next((L for L in LOCALIDADES_BOG if slug(L) in _bs), "")
    _zn = _zn or c.get("barrio") or ""
    c["zona"], c["zona_slug"] = (_zn, slug(f"{_zn} {c['ciudad']}")) if _zn else ("", "")
    c["tipo_plural"] = {"casas": "Casas", "locales": "Locales"}.get(c.get("tipo_conjunto"), "Apartamentos")
    ops = sorted({i["operacion"] for i in c["inmuebles"]})
    c["ops"] = ops_texto(ops)
    if not c.get("barrio"):
        FALTA.append((nombre, "conjunto", "falta barrio"))
    if not c.get("localidad"):
        FALTA.append((nombre, "conjunto", "falta localidad"))
    if not c.get("mapa"):
        FALTA.append((nombre, "conjunto", "falta enlace de Google Maps"))
    if not fotos_validas(c):
        FALTA.append((nombre, "conjunto", "faltan fotos del conjunto (fachada, zonas comunes)"))
    if not c.get("videos"):
        FALTA.append((nombre, "conjunto", "faltan videos (YouTube)"))
    if not c.get("zonas_comunes"):
        FALTA.append((nombre, "conjunto", "faltan zonas comunes"))
    palabras = len(" ".join(c.get("texto", [])).split())
    if palabras < 250:
        FALTA.append((nombre, "conjunto", f"falta texto propio (~300 palabras; hoy {palabras})"))
    if not c["inmuebles"]:
        FALTA.append((nombre, "conjunto", "no hay inventario cargado"))
    if c.get("verificar"):
        FALTA.append((nombre, "conjunto", "verificar: " + c["verificar"]))

    for i in c["inmuebles"]:
        t1, tn, schema_t = TIPOS.get(i["tipo"], (i["tipo"].capitalize(), i["tipo"].capitalize() + "s", "Accommodation"))
        i["tipo_txt"], i["schema_tipo"] = t1, schema_t
        partes = []
        if i.get("bloque"):
            partes.append(f"bloque {i['bloque']}")
        if i.get("piso") is not None:
            partes.append(f"piso {i['piso']}")
        i["ubic"] = ", ".join(partes)
        i["codigo"] = str(i.get("codigo") or i["ref"])
        base = f"{t1.lower()}-en-{i['operacion']}"
        extra = []
        if i.get("habitaciones"):
            extra.append(f"{i['habitaciones']}-habitaciones")
        if i.get("m2"):
            extra.append(f"{i['m2']}-m2")
        if i.get("bloque"):
            extra.append(f"bloque-{i['bloque']}")
        if i.get("piso") is not None:
            extra.append(f"piso-{i['piso']}")
        # inmuebles de massi-db: URL estable con el código (no cambia si cambian m² o precio)
        i["slug"] = slug(f"{base}-{i['codigo']}") if i.get("id_db") else slug("-".join([base] + extra))
        for campo, txt in (("precio", "precio"), ("m2", "m²"), ("habitaciones", "habitaciones"), ("banos", "baños")):
            if not i.get(campo):
                FALTA.append((nombre, i["ref"], f"falta {txt}"))
        if i.get("verificar"):
            FALTA.append((nombre, i["ref"], "verificar: " + i["verificar"]))
    # slugs únicos dentro del conjunto
    vistos = {}
    for i in c["inmuebles"]:
        if i["slug"] in vistos:
            i["slug"] += "-" + slug(i["ref"])
        vistos[i["slug"]] = 1
        i["url"] = f"{c['url']}{i['slug']}/"
    conjuntos.append(c)

def completitud(i):
    return -sum(1 for k in ("precio", "m2", "habitaciones", "banos") if i.get(k))


for c in conjuntos:
    c["inmuebles"].sort(key=completitud)
todos_inm = sorted(((c, i) for c in conjuntos for i in c["inmuebles"]), key=lambda x: completitud(x[1]))

# --- historial de precios (pi/web/publicados.json): marca «Bajó de precio» durante DIAS_BAJO días
DIAS_BAJO = 30
try:
    with open(os.path.join(RAIZ, "pi", "web", "publicados.json"), encoding="utf-8") as fh:
        REG_PREV = json.load(fh)
except (OSError, ValueError):
    REG_PREV = {}
for _c, _i in todos_inm:
    _r, _p = REG_PREV.get(_i["url"]) or {}, _i.get("precio")
    if not _p:
        continue
    if _r.get("p") and _p < _r["p"]:  # bajó desde la última vez
        _i["precio_antes"], _i["bajo"] = _r["p"], HOY
    elif _r.get("pa") and _r.get("p") == _p and _r.get("fb"):  # sigue con el precio rebajado
        try:
            _dias = (datetime.date.fromisoformat(HOY) - datetime.date.fromisoformat(_r["fb"])).days
        except ValueError:
            _dias = DIAS_BAJO + 1
        if 0 <= _dias <= DIAS_BAJO and _r["pa"] > _p:
            _i["precio_antes"], _i["bajo"] = _r["pa"], _r["fb"]

# ------------------------------------------------------------------- fotos

def descargar(origen):
    os.makedirs(CACHE, exist_ok=True)
    nombre = hashlib.sha1(origen.encode()).hexdigest()[:16] + os.path.splitext(urllib.parse.urlparse(origen).path)[1]
    ruta = os.path.join(CACHE, nombre)
    if not os.path.exists(ruta):
        if origen.startswith("http"):
            print("  descargando", origen)
            with urllib.request.urlopen(origen, timeout=60) as r, open(ruta, "wb") as f:
                shutil.copyfileobj(r, f)
        else:
            shutil.copy(os.path.join(RAIZ, origen), ruta)
    return ruta


def procesar_fotos(c):
    """Crea <n>-600.webp, <n>-1200.webp y og.jpg (1200x630). Devuelve la lista de fotos listas."""
    salida = []
    c["fotos"] = fotos_validas(c)
    vistas = set()
    if Image is None:
        print("AVISO: falta Pillow (pip install pillow); no se generan fotos.")
        return salida
    carpeta = f"img/conjuntos/{c['slug']}"
    os.makedirs(os.path.join(RAIZ, carpeta), exist_ok=True)
    for n, foto in enumerate(c.get("fotos", []), 1):
        rutas = {w: f"{carpeta}/{n}-{w}.webp" for w in (600, 1200)}
        clave = os.path.join(RAIZ, carpeta, f".{n}.origen")
        hechas = all(os.path.exists(os.path.join(RAIZ, r)) for r in rutas.values()) and (n > 1 or os.path.exists(os.path.join(RAIZ, carpeta, "og.jpg")))
        if hechas and os.path.exists(clave) and open(clave).read() == foto["origen"]:
            src = None  # ya están: no se re-codifican (evita commits diarios sin cambios reales)
        else:
          try:
            src = descargar(foto["origen"])
          except Exception as ex:  # sin red: se reutilizan las WebP ya generadas
            print("  no se pudo descargar", foto["origen"], ex)
            src = None
        if src:
            with open(clave, "w") as f:
                f.write(foto["origen"])
            im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
            for w, rel in rutas.items():
                copia = im.copy()
                copia.thumbnail((w, w * 2))
                copia.save(os.path.join(RAIZ, rel), "WEBP", quality=78, method=6)
            if n == 1:
                og = ImageOps.fit(im, (1200, 630), Image.LANCZOS)
                og.save(os.path.join(RAIZ, carpeta, "og.jpg"), "JPEG", quality=80, optimize=True, progressive=True)
        al_dia = os.path.exists(clave) and open(clave).read() == foto["origen"]
        if not al_dia:  # la WebP guardada es de otra foto: no se publica (podría ser una foto retirada)
            for r in rutas.values():
                if os.path.exists(os.path.join(RAIZ, r)):
                    os.remove(os.path.join(RAIZ, r))
            if n == 1 and os.path.exists(os.path.join(RAIZ, carpeta, "og.jpg")):
                os.remove(os.path.join(RAIZ, carpeta, "og.jpg"))
        elif os.path.exists(os.path.join(RAIZ, rutas[1200])):
            with Image.open(os.path.join(RAIZ, rutas[600])) as im2:  # la misma foto subida dos veces se muestra una sola vez
                huella = hashlib.md5(im2.convert("L").resize((16, 16)).tobytes()).hexdigest()
            if huella in vistas:
                continue
            vistas.add(huella)
            with Image.open(os.path.join(RAIZ, rutas[1200])) as im2:
                ancho, alto = im2.size
            salida.append({"src": "/" + rutas[1200], "src_s": "/" + rutas[600], "alt": foto["alt"], "w": ancho, "h": alto})
    # borra lo que sobra de fotos anteriores (p. ej. una foto retirada no debe seguir publicada)
    n_ok = len(c["fotos"])
    for nombre in os.listdir(os.path.join(RAIZ, carpeta)):
        m = re.match(r"\.?(\d+)(?:-\d+\.webp|\.origen)$", nombre)
        if (m and int(m.group(1)) > n_ok) or (nombre == "og.jpg" and not n_ok):
            os.remove(os.path.join(RAIZ, carpeta, nombre))
    c["og"] = f"/{carpeta}/og.jpg" if salida and os.path.exists(os.path.join(RAIZ, carpeta, "og.jpg")) else "/" + S["og_imagen_defecto"]
    return salida


def webp_landing():
    """Crea versiones .webp de las fotos de la landing (img/*.jpg)."""
    if Image is None:
        return
    logo, logo_h = os.path.join(RAIZ, "img", "logo.png"), os.path.join(RAIZ, "img", "logo-h.webp")
    if not os.path.exists(logo_h) or os.path.getmtime(logo_h) < os.path.getmtime(logo):
        with Image.open(logo) as lg:  # logo del encabezado y el pie: liviano (el PNG grande queda para Google y las imágenes)
            lg = lg.convert("RGBA")
            lg.thumbnail((600, 600))
            lg.save(logo_h, "WEBP", quality=90, method=6)
    for nombre in os.listdir(os.path.join(RAIZ, "img")):
        if not nombre.lower().endswith(".jpg") or nombre.startswith("og"):
            continue
        src = os.path.join(RAIZ, "img", nombre)
        dst = os.path.splitext(src)[0] + ".webp"
        if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            im = Image.open(src)
            im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
            im.save(dst, "WEBP", quality=80, method=6)

# ------------------------------------------------------------------ plantilla

CSS = """
:where(svg.i){fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
/* listas (ciudad, barrio, conjuntos): tarjetas de conjunto */
body[data-pagina=ciudad] main.wrap,body[data-pagina=barrio] main.wrap,body[data-pagina=conjuntos] main.wrap{max-width:1400px}
.ed2-h{font-size:clamp(24px,2.4vw,34px);margin:0}
.ivs>h2.ed2-h{margin:0 0 14px}
.ed2-l{display:grid;gap:18px;grid-template-columns:repeat(auto-fill,minmax(min(100%,260px),1fr))}
@media (min-width:1200px){.ed2-l{grid-template-columns:repeat(4,minmax(0,1fr))}}
.ed2c{background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 8px 24px rgba(0,21,16,.10);display:flex;flex-direction:column;padding-bottom:14px;transition:transform .3s,box-shadow .3s}
.ed2c:hover{transform:translateY(-6px);box-shadow:0 20px 40px rgba(0,21,16,.18)}
.ed2-f{display:block;position:relative;height:170px;overflow:hidden;background:linear-gradient(135deg,var(--bosque2),#14523F)}
.ed2-f img{width:100%;height:100%;object-fit:cover;transition:transform .6s}
.ed2c:hover .ed2-f img{transform:scale(1.07)}
.ed2-f .ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--menta)}
.ed2-f .ph .ico{width:60px;height:60px;opacity:.6}
.ed2c .mas-of{position:absolute;top:0;left:0;display:inline-flex;align-items:center;gap:6px;background:var(--naranja);color:#fff;font-weight:700;font-size:15px;padding:7px 16px;border-radius:0 0 18px 0}
.ed2c .mas-of .ico{width:17px;height:17px;fill:#fff}
.ed2c h3{font-size:20px;margin:14px 14px 4px;line-height:1.2}
.ed2c h3 a{text-decoration:none}.ed2c:hover h3 a{color:#1E8F5F}
.ed2-l .ed2-l,.ed2c .ed2-l{display:flex;align-items:center;gap:6px;margin:0 14px;font-size:14.5px}
.ed2c .ed2-l .ico{width:18px;height:18px;color:#0F5C45}
.ed2-n{margin:14px 12px 0;display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center;background:#E6FBF2;border-radius:16px;padding:10px 12px;text-decoration:none;margin-top:auto}
.ed2c h3+.ed2-l+.ed2-n{margin-top:14px}
.ed2-n>.ico{width:30px;height:30px;color:#0F5C45}
.ed2-n b{display:block;font-size:18px;line-height:1.15}
.ed2-n small{font-size:13px;white-space:nowrap}
.ed2-n i{width:32px;height:32px;border-radius:50%;display:grid;place-items:center;background:var(--menta);color:var(--bosque);transition:transform .25s}
.ed2c:hover .ed2-n i{transform:translateX(3px)}
.ed2-n i .ico{width:18px;height:18px}

/* zonas comunes y ubicación */
.zc,.ub{border-top:0!important}
.zc .rec-h,.ub .rec-h{display:flex;align-items:center;gap:22px;margin:0 0 22px}
.zc .rec-ib,.ub .rec-ib{width:clamp(70px,7vw,110px);height:clamp(70px,7vw,110px);border-radius:24px;background:#E3FBF1;display:grid;place-items:center;flex:none}
.zc .rec-ib .ico,.ub .rec-ib .ico{width:62%;height:62%;color:#0F5C45}
.zc .rec-h>div,.ub .rec-h>div{border-left:4px solid #1E8F5F;padding-left:22px}
.zc .rec-h h2,.ub .rec-h h2{font-size:clamp(30px,3.4vw,52px);margin:0 0 6px;line-height:1;display:inline-block;position:relative;padding-right:52px;color:var(--bosque)}
.zc .rec-h h2 em{font-style:normal;color:#1E8F5F}
.zc .rayos,.ub .rayos{position:absolute;right:0;top:-16px;width:48px;height:48px;background:linear-gradient(var(--naranja),var(--naranja)) 24px 2px/8px 22px no-repeat,linear-gradient(var(--naranja),var(--naranja)) 2px 26px/22px 8px no-repeat;transform:rotate(25deg);border-radius:6px}
.zc .rec-h p,.ub .rec-h p{margin:0;font-size:clamp(16px,1.4vw,20px)}
.zc-l{list-style:none;margin:0 0 20px;padding:0;display:grid;gap:14px;grid-template-columns:repeat(auto-fill,minmax(110px,1fr))}
.zc-l li{display:flex;flex-direction:column;align-items:center;gap:8px;font-weight:700;font-size:15px;text-align:center}
.zc-l span{width:66px;height:62px;border-radius:16px;background:#E3FBF1;display:grid;place-items:center;transition:transform .3s cubic-bezier(.34,1.56,.64,1),background .2s}
.zc-l span .ico{width:34px;height:34px;color:#0F5C45}
.zc-l li:hover span{transform:translateY(-4px) scale(1.08);background:var(--menta)}
.zc-vacio{background:#EEFBF5;border:1.5px solid #CDEFDF;border-radius:22px;padding:18px 22px;display:flex;flex-wrap:wrap;align-items:center;gap:14px;justify-content:space-between}
.zc-vacio p{margin:0;font-size:16px}
.zc-car{position:relative}
.zc-tira{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(240px,calc((100% - 48px)/4));gap:16px;overflow-x:auto;scrollbar-width:none;scroll-snap-type:x mandatory}
.zc-tira::-webkit-scrollbar{display:none}
.zc-f{position:relative;margin:0;height:230px;border-radius:20px;overflow:hidden;scroll-snap-align:start}
.zc-f img{width:100%;height:100%;object-fit:cover;transition:transform .6s}
.zc-f:hover img{transform:scale(1.06)}
.zc-f figcaption{position:absolute;left:12px;bottom:12px;display:inline-flex;align-items:center;gap:8px;background:rgba(0,21,16,.85);color:#fff;font-weight:700;border-radius:999px;padding:7px 16px}
.zc-f figcaption .ico{width:20px;height:20px;color:var(--menta)}
.ub-g{display:grid;gap:22px}
@media (min-width:900px){.ub-g{grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);align-items:start}}
.ub-m{position:relative;height:clamp(320px,34vw,450px);border-radius:24px;overflow:hidden;border:6px solid #fff;box-shadow:0 10px 30px rgba(0,21,16,.12)}
#ubmapa{position:absolute;inset:0;background:#EEF3F0}
.ub-exp{position:absolute;z-index:500;top:14px;right:14px;width:46px;height:46px;border-radius:12px;background:#fff;display:grid;place-items:center;box-shadow:var(--shadow);color:var(--ink)}
.ub-exp .ico{width:24px;height:24px}
.ub-pin{background:none;border:0}
.ub-pt{position:absolute;left:4px;top:0;width:32px;height:32px;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:var(--naranja);border:4px solid #fff;box-shadow:0 6px 14px rgba(0,0,0,.3)}
.ub-lb{position:absolute;bottom:52px;left:50%;transform:translateX(-50%);white-space:nowrap;background:#0F5C45;color:#fff;font-weight:800;font-size:15px;border-radius:12px;padding:7px 14px;box-shadow:0 6px 14px rgba(0,0,0,.25)}
.ub-lb:after{content:"";position:absolute;left:50%;bottom:-7px;margin-left:-7px;border:7px solid transparent;border-bottom:0;border-top-color:#0F5C45}
.ub-c{display:flex;gap:18px;align-items:center;background:#E6FBF2;border-radius:22px;padding:12px}
.ub-c img,.ub-ph{width:130px;height:100px;border-radius:14px;object-fit:cover;flex:none;background:linear-gradient(135deg,var(--bosque2),#14523F);display:grid;place-items:center}
.ub-ph .ico{width:44px;height:44px;color:var(--menta)}
.ub-c b{display:block;font-size:clamp(20px,2vw,28px);color:var(--bosque);margin-bottom:6px}
.ub-c p{display:flex;gap:10px;margin:0;font-size:15.5px}
.ub-c p .ico{width:24px;height:24px;color:#0F5C45;flex:none}
.ub-d h3{color:#0F5C45;font-size:clamp(20px,1.8vw,26px);margin:18px 0 8px}
.ub-s{list-style:none;margin:0 0 18px;padding:0}
.ub-s li{display:grid;grid-template-columns:44px 1fr auto;gap:14px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line);font-size:16px}
.ub-s span{width:40px;height:38px;border-radius:10px;background:#E3FBF1;display:grid;place-items:center}
.ub-s span .ico{width:22px;height:22px;color:#0F5C45}
.ub-s b{font-weight:500}.ub-s i{font-style:normal;color:var(--muted)}
.ub-b{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.ub-b .btn{min-height:56px;border-radius:999px;font-size:16px;gap:8px}
.ub-b .btn .ico{width:22px;height:22px}
.ub-gm{background:#fff!important;border:2px solid #0F5C45!important;color:#0F5C45!important}
.ub-gm:hover{background:#0F5C45!important;color:#fff!important}
.ub-b .btn svg.ico{fill:none}

/* fotos y videos del conjunto */
.fv,.sb{border-top:0!important}
.fv .rec-h{display:flex;align-items:center;gap:22px;margin:0 0 22px}
.fv .rec-ib{width:clamp(70px,7vw,110px);height:clamp(70px,7vw,110px);border-radius:24px;background:#E3FBF1;display:grid;place-items:center;flex:none}
.fv .rec-ib .ico{width:62%;height:62%;color:#0F5C45}
.fv .rec-h>div{border-left:4px solid #1E8F5F;padding-left:22px}
.fv .rec-h h2{font-size:clamp(30px,3.4vw,52px);margin:0 0 6px;line-height:1;display:inline-block;position:relative;padding-right:52px}
.fv .rec-h h2 em{font-style:normal;color:#1E8F5F}
.fv .rec-h .rayos{position:absolute;right:0;top:-16px;width:48px;height:48px;background:linear-gradient(var(--naranja),var(--naranja)) 24px 2px/8px 22px no-repeat,linear-gradient(var(--naranja),var(--naranja)) 2px 26px/22px 8px no-repeat;transform:rotate(25deg);border-radius:6px}
.fv .rec-h p{margin:0;font-size:clamp(16px,1.4vw,20px)}
.fv-top{display:grid;gap:16px}
@media (min-width:800px){.fv-top{grid-template-columns:minmax(0,2.2fr) minmax(0,1fr);height:clamp(300px,32vw,470px)}.fv-top.solo{grid-template-columns:1fr}.fv-top .fv-main,.fv-lado{height:100%}}
.fv-main,.fv-side,.fv-th{position:relative;display:block;padding:0;border:6px solid #fff;border-radius:24px;overflow:hidden;cursor:zoom-in;background:#E3EEE8;box-shadow:0 10px 30px rgba(0,21,16,.12);font:inherit}
.fv-main{height:clamp(260px,32vw,460px);width:100%}
.fv-main img,.fv-side img,.fv-th img{width:100%;height:100%;object-fit:cover;transition:transform .6s cubic-bezier(.2,.8,.2,1)}
.fv-main:hover img,.fv-side:hover img,.fv-th:hover img{transform:scale(1.06)}
.fv-main.video{cursor:pointer}
.fv-tag{position:absolute;top:16px;left:16px;display:inline-flex;align-items:center;gap:8px;background:var(--naranja);color:#fff;font-weight:800;font-size:clamp(15px,1.3vw,19px);border-radius:999px;padding:8px 18px}
.fv-tag .ico{width:22px;height:22px}
.fv-play{position:absolute;left:50%;top:50%;width:84px;height:84px;margin:-42px 0 0 -42px;border-radius:50%;border:4px solid #fff;background:rgba(0,0,0,.25)}
.fv-play:after{content:"";position:absolute;left:32px;top:22px;border-left:28px solid #fff;border-top:18px solid transparent;border-bottom:18px solid transparent}
.fv-main:hover .fv-play{transform:scale(1.1);background:var(--naranja);transition:.25s}
.fv-lado{display:grid;gap:16px;grid-auto-rows:1fr}
@media (max-width:799px){.fv-lado{grid-template-columns:1fr 1fr;grid-template-rows:auto}}
.fv-side{height:100%;min-height:150px;width:100%}
.fv-lado{min-height:0}
.fv-exp{position:absolute;top:12px;right:12px;width:38px;height:38px;border-radius:10px;background:rgba(255,255,255,.92);display:grid;place-items:center;color:var(--ink);transition:transform .25s}
.fv-exp .ico{width:22px;height:22px}
.fv-main:hover .fv-exp,.fv-side:hover .fv-exp{transform:scale(1.12);background:#fff}
.fv-vacio{cursor:default;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;text-align:center;background:linear-gradient(135deg,#E6FBF2,#C9F7E4);padding:20px}
.fv-vacio>span .ico{width:80px;height:80px;color:#0F5C45;opacity:.6}
.fv-gh{display:flex;align-items:center;gap:14px;margin:30px 0 14px}
.fv-gi{width:60px;height:60px;border-radius:50%;background:#E3FBF1;display:grid;place-items:center}
.fv-gi .ico{width:32px;height:32px;color:#0F5C45}
.fv-gh h3{margin:0;font-size:clamp(22px,2.2vw,32px)}
.fv-todas{margin-left:auto;font:inherit;font-weight:800;font-size:18px;color:#0F5C45;background:none;border:0;text-decoration:underline;text-underline-offset:4px;display:inline-flex;align-items:center;gap:8px;cursor:pointer}
.fv-todas .ico{width:22px;height:22px;transition:transform .25s}.fv-todas:hover .ico{transform:translateX(5px)}
.fv-car{position:relative}
.fv-tira{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(200px,calc((100% - 64px)/5));gap:16px;overflow-x:auto;scroll-snap-type:x mandatory;scrollbar-width:none;padding:4px}
.fv-tira::-webkit-scrollbar{display:none}
.fv-th{height:150px;border-width:0;border-radius:16px;scroll-snap-align:start}
.fv-ar{position:absolute;top:50%;z-index:2;width:52px;height:52px;margin-top:-26px;border-radius:50%;border:0;background:#fff;box-shadow:0 6px 18px rgba(0,21,16,.2);display:grid;place-items:center;cursor:pointer;transition:transform .2s,background .2s}
.fv-ar .ico{width:26px;height:26px}
.fv-ar.izq{left:-14px}.fv-ar.izq .ico{transform:rotate(180deg)}
.fv-ar.der{right:-14px}
.fv-ar[hidden]{display:none}
.fv-ar:hover{transform:scale(1.1);background:var(--menta)}
.fv-box{position:fixed;inset:0;z-index:3000;background:rgba(0,21,16,.92);display:flex;align-items:center;justify-content:center;padding:20px}
.fv-box[hidden]{display:none}
.fv-box figure{margin:0;max-width:min(1100px,92vw);text-align:center}
.fv-box img{max-width:100%;max-height:80vh;border-radius:18px}
.fv-box figcaption{color:#E3F1EB;margin-top:10px}
.fv-x{position:absolute;top:18px;right:22px;width:48px;height:48px;border-radius:50%;border:2px solid #fff;background:var(--bosque);color:#fff;font-size:30px;line-height:40px;cursor:pointer}
.fv-x:hover{background:var(--naranja)}
.fv-nav{position:absolute;top:50%;width:56px;height:56px;margin-top:-28px;border-radius:50%;border:0;background:#fff;display:grid;place-items:center;cursor:pointer}
.fv-nav .ico{width:28px;height:28px}
.fv-nav.izq{left:20px}.fv-nav.izq .ico{transform:rotate(180deg)}.fv-nav.der{right:20px}
.sb{margin:24px 0}
.sb{display:grid;gap:20px;background:#EEFBF5;border:1.5px solid #CDEFDF;border-radius:26px;padding:24px 28px;align-items:center}
@media (min-width:900px){.sb{grid-template-columns:minmax(0,.9fr) minmax(0,1.3fr);align-items:start}.sb-h{position:sticky;top:90px}}
.sb-h{display:flex;align-items:center;gap:18px}
.sb-ic{width:84px;height:84px;border-radius:50%;background:#D9FBEC;display:grid;place-items:center;flex:none}
.sb-ic .ico{width:44px;height:44px;color:#0F5C45}
.sb-h h2{font-size:clamp(22px,2.2vw,32px);margin:0;line-height:1.2}
.sb-h h2 span{display:block}
.sb-bar{display:block;width:140px;height:5px;border-radius:9px;background:#2BD38A;margin-top:14px}
.sb-t p{margin:0 0 10px;font-size:16px;line-height:1.55}
.sb-t p:last-child{margin:0}

/* página de conjunto: encabezado e inventario */
.edh{display:grid;gap:20px;align-items:center;margin:10px 0 0}
@media (min-width:900px){.edh{grid-template-columns:minmax(0,1.4fr) minmax(0,1fr)}}
.edh-t{display:flex;gap:22px;align-items:center}
.edh-ib{width:clamp(70px,8vw,120px);height:clamp(70px,8vw,120px);border-radius:24px;background:#E3FBF1;display:grid;place-items:center;flex:none}
.edh-ib .ico{width:60%;height:60%;color:#0F5C45}
.edh-t>div{border-left:4px solid #1E8F5F;padding-left:22px}
body[data-pagina=edificio] main.wrap{max-width:1400px}
.edh h1{margin:0 0 8px;line-height:1.05}
.edh-pre{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:clamp(16px,1.6vw,24px);font-weight:500;color:var(--ink);margin-top:10px}
.edh-pill{background:#D9FBEC;color:#0F5C45;border-radius:999px;padding:6px 18px;font-weight:800}
.edh-n em{font-style:normal;color:#1E8F5F}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.edh-n{display:block;font-size:clamp(30px,3.3vw,56px);color:var(--ink);white-space:nowrap}
.edh .rayos{position:relative;display:inline-block;vertical-align:top;margin:-6px 0 0 10px;width:48px;height:48px;background:linear-gradient(var(--naranja),var(--naranja)) 24px 2px/8px 22px no-repeat,linear-gradient(var(--naranja),var(--naranja)) 2px 26px/22px 8px no-repeat;transform:rotate(25deg);border-radius:6px}
.edh-l{display:flex;align-items:center;gap:8px;margin:0 0 10px;font-size:clamp(15px,1.3vw,19px)}
.edh-l .ico{width:22px;height:22px;color:var(--naranja);flex:none}
.edh .btns{margin:6px 0 0}
.edh-f{position:relative;height:clamp(200px,22vw,300px);border-radius:180px 24px 24px 24px;overflow:hidden;background:linear-gradient(135deg,var(--bosque2),#14523F);box-shadow:-14px 0 0 var(--naranja),-26px 0 0 #0F5C45}
.edh-f img{width:100%;height:100%;object-fit:cover}
.edh-ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--menta)}
.edh-ph .ico{width:90px;height:90px;opacity:.5}
@media (max-width:899px){.edh-f{border-radius:24px;box-shadow:none}}
/* ajustes móvil */
@media (max-width:600px){
.edh{grid-template-columns:minmax(0,1fr)}
.edh-t{gap:12px;align-items:flex-start}.edh-t>div{min-width:0;padding-left:14px}.edh-ib{width:56px;height:56px;border-radius:16px}
.edh-n{white-space:normal;font-size:28px}.edh .rayos{display:none}
.cj-tabs{flex-wrap:nowrap}.cj-tabs>*{flex:1 1 0;justify-content:center;padding:10px 4px;gap:6px;font-size:15px}.cj-tabs .ico{width:20px;height:20px}
.links a{padding:8px 13px!important;font-size:15px}.links{-webkit-mask-image:linear-gradient(90deg,#000 82%,transparent);mask-image:linear-gradient(90deg,#000 82%,transparent)}
}
.ivs{border-top:0!important}
.ivh{display:flex;flex-wrap:wrap;align-items:center;gap:12px 18px;margin:0 0 20px}
.ivh h2{margin:0;font-size:clamp(26px,2.6vw,38px)}
.ivn{display:inline-flex;align-items:center;gap:10px;background:#D9FBEC;border-radius:999px;padding:12px 26px;font-weight:800;font-size:clamp(16px,1.4vw,20px)}
.ivf{display:flex;gap:10px;flex-wrap:wrap}
.ivf button{font:inherit;font-weight:700;font-size:16px;display:inline-flex;align-items:center;gap:8px;min-height:50px;padding:0 24px;border-radius:999px;border:1.5px solid var(--line);background:#fff;color:var(--ink);cursor:pointer;transition:background .2s,color .2s,transform .15s}
.ivf button svg,.ivf button .ico{width:22px;height:22px}
.ivf button:hover{transform:translateY(-2px);border-color:#1E8F5F}
.ivf button[aria-pressed=true]{background:#0F5C45;border-color:#0F5C45;color:#fff}
.ivc[hidden]{display:none}
.ivn .ico{width:28px;height:28px;color:#0F5C45}
.ivo{margin-left:auto;display:flex;align-items:center;gap:10px;font-size:15px}
.iv-ord{font:inherit;font-size:15px;font-weight:600;border:1.5px solid var(--line);border-radius:999px;padding:10px 42px 10px 18px;appearance:none;-webkit-appearance:none;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23001510' stroke-width='2.5' stroke-linecap='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E") right 14px center/16px no-repeat;cursor:pointer;transition:border-color .2s,box-shadow .2s}
.iv-ord:hover{border-color:#1E8F5F;box-shadow:0 4px 12px rgba(0,21,16,.08)}
.ivv{display:flex;gap:6px}
.ivv button{width:46px;height:46px;border-radius:12px;border:1.5px solid var(--line);background:#fff;color:var(--ink);display:grid;place-items:center;cursor:pointer;transition:background .2s,color .2s,transform .15s}
.ivv button svg{width:24px;height:24px}
.ivv button[aria-pressed=true]{background:#0F5C45;border-color:#0F5C45;color:#fff}
.ivv button:hover{transform:translateY(-2px)}
.ivl{display:grid;gap:22px;grid-template-columns:repeat(auto-fill,minmax(min(100%,280px),1fr))}
@media (min-width:1200px){.ivl:not(.lista){grid-template-columns:repeat(4,minmax(0,1fr))}}
.ivc-m{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 10px}
.ivc-m small{font-size:14px;font-weight:700;background:#D9FBEC;color:var(--bosque);border-radius:999px;padding:3px 12px}
.ivc-v{display:inline-flex;align-items:center;gap:5px;font-size:14px}
.ivc-v .ico{width:18px;height:18px}
.ivc .ofc-d{flex-wrap:nowrap;justify-content:space-between;gap:8px;font-size:15px}
.ivc{position:relative;background:#fff;border-radius:22px;overflow:hidden;box-shadow:0 10px 30px rgba(0,21,16,.10);display:flex;flex-direction:column;transition:transform .3s cubic-bezier(.2,.8,.2,1),box-shadow .3s}
.ivc:hover{transform:translateY(-6px);box-shadow:0 22px 46px rgba(0,21,16,.18)}
.ivc-f{display:block;position:relative;height:200px;background:linear-gradient(135deg,var(--menta2),#BFF5DF);overflow:hidden}
.ivc-f img{width:100%;height:100%;object-fit:cover;transition:transform .6s cubic-bezier(.2,.8,.2,1)}
.ivc:hover .ivc-f img{transform:scale(1.08)}
.ivc-f .ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--bosque)}
.ivc-f .ph .ico{width:70px;height:70px;opacity:.35;transition:transform .5s}
.ivc:hover .ivc-f .ph .ico{transform:scale(1.15) rotate(-6deg)}
.ivc-c{padding:16px 20px 20px;display:flex;flex-direction:column;flex:1}
.ivc h3{font-size:clamp(18px,1.5vw,22px);margin:0 0 6px;line-height:1.2}
.ivc h3 a{text-decoration:none;transition:color .2s}.ivc:hover h3 a{color:#1E8F5F}
.ivc h3 small{white-space:nowrap;font-size:13px;font-weight:700;background:var(--menta);color:var(--bosque);border-radius:999px;padding:2px 9px;vertical-align:middle}
.ivc-p{text-align:center;margin:4px 0 14px}
.ivc-p b{display:inline-block;background:#D9FBEC;border-radius:999px;padding:9px 24px;font-size:clamp(18px,1.6vw,22px);font-weight:800;transition:transform .3s cubic-bezier(.34,1.56,.64,1),background .2s}
.ivc:hover .ivc-p b{transform:scale(1.05);background:var(--menta)}
.ivc-b{margin-top:auto;display:grid;grid-template-columns:1fr 1.2fr;gap:8px}
.ivc-b .btn{min-height:50px;border-radius:999px;font-size:15px;line-height:1.1;padding:6px 10px;gap:6px}
.ivc-wa{font-size:13.5px!important;text-align:left}
.ivc-det{background:#fff!important;border:2px solid var(--bosque)!important;color:var(--bosque)!important;white-space:nowrap;justify-content:center}
.ivc-det .ico{width:20px;height:20px;transition:transform .3s}
.ivc-det:hover{background:var(--bosque)!important;color:#fff!important}.ivc-det:hover .ico{transform:translateX(4px)}
.ivc-wa svg{width:26px;height:26px;fill:#fff;flex:none}
.ivc-wa:hover{box-shadow:0 10px 22px rgba(232,124,72,.45);transform:translateY(-2px)}
.ivl.lista{grid-template-columns:1fr}
.ivl.lista .ivc{flex-direction:row}
.ivl.lista .ivc-p{text-align:left}
.ivl.lista .ivc-b{max-width:560px}
.ivl.lista .ivc-f{width:min(34%,320px);height:auto;min-height:200px;flex:none}
@media (max-width:640px){.ivl.lista .ivc{flex-direction:column}.ivl.lista .ivc-f{width:auto;height:200px}.ivo{margin-left:0}}
.ivc .ofc-b{position:absolute;top:14px;left:14px;display:inline-flex;align-items:center;gap:8px;font-weight:800;font-size:17px;border-radius:999px;padding:6px 16px;color:#fff;background:var(--naranja)}
.ofc-b.arriendo{background:#1E6B4E}
.ofc-b .ico{width:22px;height:22px}
.ivc .ofc-fav{position:absolute;top:12px;right:12px;width:46px;height:46px}
.ofc-fav .ico{width:24px;height:24px}
.ofc-d{display:flex;flex-wrap:wrap;gap:6px 16px;margin:0 0 14px;font-size:15px}
.ofc-d span{display:inline-flex;align-items:center;gap:6px}
.ofc-d .ico{width:20px;height:20px}
.ivc .ofc-b,.ivc .ofc-fav{z-index:2}

.ico{width:1.2em;height:1.2em;flex:none}
/* verificación PETRA */
.vp-mini{display:inline-flex;align-items:center;gap:5px;font-size:12.5px;font-weight:700;color:#0F5C45;background:#E6FBF2;border-radius:999px;padding:3px 10px;margin:0 0 6px;width:max-content}
.vp-mini.todo{background:var(--bosque);color:var(--menta)}
.vp-mini .ico{width:15px;height:15px}
.vp-panel{margin:16px 0;background:#fff;border:1px solid var(--line);border-radius:20px;padding:16px 18px;border-top:none}
.vp-panel h2{display:flex;align-items:center;gap:8px;font-size:20px;margin:0 0 10px}
.vp-panel h2 .ico{width:24px;height:24px;color:#0F5C45}
.vp-panel ul{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.vp-panel li{display:grid;grid-template-columns:28px 1fr 24px;gap:10px;align-items:center;font-size:14.5px}
.vp-panel li .ico{width:24px;height:24px}
.vp-panel li b{display:block;font-size:15.5px}
.vp-panel li i{font-style:normal;font-weight:800;text-align:center;border-radius:50%;width:24px;height:24px;line-height:24px}
.vp-panel li.ok .ico{color:#1E8F5F}.vp-panel li.ok i{background:#1E8F5F;color:#fff}
.vp-panel li.pend{color:var(--muted)}.vp-panel li.pend i{background:#EEF2F0}

:root{--bosque:#001510;--bosque2:#0A2A20;--menta:#9CFBD7;--menta2:#E3FDF3;--naranja:#E87C48;--naranja2:#D9692F;--blanco:#fff;--bg:#F3F8F5;--ink:#001510;--muted:#4A5E57;--card:#fff;--line:#DCE8E2;--wa:#25D366;--verde:var(--bosque);--coral:var(--naranja);--shadow:0 14px 34px rgba(0,21,16,.08),0 2px 6px rgba(0,21,16,.05);--r:22px}
*{box-sizing:border-box}
html{scroll-behavior:smooth;scroll-padding-top:76px}
body{margin:0;background:var(--bg);color:var(--ink);font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;font-size:17px;line-height:1.6;overflow-x:hidden}
img{max-width:100%;height:auto;display:block}
a{color:inherit}
:focus-visible{outline:3px solid var(--naranja);outline-offset:2px}
.wrap{max-width:1240px;margin:0 auto;padding:0 16px}
main.wrap{max-width:1080px}
.top{position:sticky;top:0;z-index:50;background:var(--bosque);color:#fff;box-shadow:0 1px 0 rgba(156,251,215,.12)}
.top .nav{display:flex;align-items:center;gap:14px 22px;min-height:64px;flex-wrap:wrap;padding-top:8px;padding-bottom:8px}
.brand{display:flex;align-items:center;gap:14px;text-decoration:none;color:#fff;flex:none}
.brand{flex-direction:column;align-items:flex-start;gap:4px}
.brand img{height:26px;width:auto}
.brand small{font-size:8.5px;letter-spacing:.32em;color:#CFE6DC;font-weight:600}
.links a.act{color:#fff;border-color:var(--menta)}
.top .wrap{max-width:1600px}
.top .nav{flex-wrap:nowrap}
@media (max-width:980px){.top .nav{flex-wrap:wrap}}
.top .btn.wa-top{flex:none;background:var(--naranja);border-color:var(--naranja);color:#fff;line-height:1.1;max-width:210px;text-align:left}
.top .btn.wa-top svg{width:30px;height:30px;fill:#fff}
.brand{padding-right:24px;border-right:1px solid rgba(255,255,255,.25)}
.links{gap:6px!important;align-items:center}
.links a{border:0!important;padding:9px 18px!important;border-radius:999px;color:#fff!important;font-weight:700;font-size:16px;transition:background .15s,color .15s}
.links a:hover:not(.act){background:var(--menta);color:var(--bosque)!important}
.links a.act{background:var(--naranja);color:#fff!important}
.top .nav{gap:14px 20px}
.top .btn.wa-top{margin-left:6px;padding-left:22px;position:relative}
@media (min-width:981px){.top .btn.wa-top:before{content:"";position:absolute;left:-14px;top:8px;bottom:8px;width:1px;background:rgba(255,255,255,.25)}}
@media (max-width:640px){.top .btn.wa-top{font-size:0;gap:0;width:44px;height:44px;min-height:44px;padding:0;margin-left:auto}.top .btn.wa-top svg{width:22px;height:22px}}
.zp .btn{font-size:15px;padding:12px 16px;margin-top:auto}
.lema{font-size:14px;color:#CFE6DC;padding-left:14px;border-left:1px solid rgba(255,255,255,.25);white-space:nowrap}
.links{display:flex;gap:4px 20px;font-size:15px;font-weight:600;overflow-x:auto;scrollbar-width:none;margin-left:auto}
.links::-webkit-scrollbar{display:none}
.links a{text-decoration:none;color:#DDEEE7;padding:8px 0;white-space:nowrap;border-bottom:2px solid transparent}
.links a:hover{color:var(--menta);border-color:var(--menta)}
.top .btn.wa{min-height:42px;padding:8px 16px;font-size:15px}
@media (max-width:980px){.lema{display:none}.links{order:3;width:100%;margin:0}.top .nav{gap:6px 14px}.top .btn.wa{margin-left:auto}}
.hmb,.campana,.menu-m{display:none}
/* encabezado interactivo (computador) */
@media (min-width:1080px) and (hover:hover){
.top>.wrap.nav{background:radial-gradient(420px circle at var(--mx,-500px) var(--my,50%),rgba(197,242,73,.16),transparent 60%),#0B3B2C;transition:box-shadow .3s,transform .3s}
.top>.wrap.nav:hover{box-shadow:0 16px 40px rgba(0,21,16,.32),inset 0 0 0 1.5px rgba(197,242,73,.35)}
.brand{transition:transform .35s cubic-bezier(.34,1.56,.64,1)}
.brand:hover{transform:translateY(-2px) scale(1.04)}
.brand small{transition:letter-spacing .35s,color .3s}
.brand:hover small{letter-spacing:.4em;color:#C5F249}
.links{position:relative}
.lk-pill{position:absolute;top:50%;left:0;height:42px;width:0;border-radius:999px;background:rgba(197,242,73,.2);transform:translateY(-50%);opacity:0;pointer-events:none;transition:left .35s cubic-bezier(.34,1.3,.64,1),width .35s cubic-bezier(.34,1.3,.64,1),opacity .25s;z-index:0}
.links.pv .lk-pill{opacity:1}
.links>a,.links>.dd{position:relative;z-index:1}
.links>a:hover:not(.act){background:transparent!important}
.top .links>a:not(.act):hover,.top .links .dd-a:not(.act):hover{color:#C5F249!important}
.links>a,.links .dd-a{transition:color .2s,transform .2s}
.links>a:active,.links .dd-a:active{transform:scale(.95)}
.hi{transition:background .25s,border-color .25s,color .25s,transform .3s cubic-bezier(.34,1.56,.64,1),box-shadow .25s}
.hi:hover{transform:translateY(-3px) scale(1.08);box-shadow:0 10px 22px rgba(197,242,73,.3)}
.hi[data-hi=bus]:hover svg{animation:hi-lupa .7s ease}
.hi[data-hi=fav]:hover svg{animation:hi-late .8s ease infinite;fill:#E5484D;stroke:#E5484D}
.hi-al:hover svg{animation:hi-campana .9s ease;transform-origin:50% 8%}
@keyframes hi-lupa{0%,100%{transform:rotate(0)}30%{transform:rotate(-18deg) scale(1.1)}60%{transform:rotate(12deg)}}
@keyframes hi-late{0%,100%{transform:scale(1)}20%{transform:scale(1.22)}40%{transform:scale(.95)}60%{transform:scale(1.12)}}
@keyframes hi-campana{0%,100%{transform:rotate(0)}15%{transform:rotate(22deg)}30%{transform:rotate(-18deg)}45%{transform:rotate(12deg)}60%{transform:rotate(-8deg)}75%{transform:rotate(4deg)}}
.hi-al i{animation:hi-punto 2s ease-out infinite}
@keyframes hi-punto{0%{box-shadow:0 0 0 0 rgba(238,106,60,.7)}70%{box-shadow:0 0 0 8px rgba(238,106,60,0)}100%{box-shadow:0 0 0 0 rgba(238,106,60,0)}}
.top .btn.wa-top{overflow:hidden;transition:transform .3s cubic-bezier(.34,1.56,.64,1),box-shadow .3s,background .3s}
.top .btn.wa-top:after{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:skewX(-20deg);transition:left .6s ease}
.top .btn.wa-top:hover{transform:translateY(-3px);box-shadow:0 14px 30px rgba(238,106,60,.45);background:#F2783F}
.top .btn.wa-top:hover:after{left:130%}
.top .btn.wa-top:hover svg{animation:hi-wa .6s ease}
@keyframes hi-wa{0%,100%{transform:rotate(0)}25%{transform:rotate(-14deg) scale(1.1)}50%{transform:rotate(10deg)}75%{transform:rotate(-5deg)}}
}
@media (prefers-reduced-motion:reduce){.lk-pill{transition:none}.hi svg,.hi-al i,.top .btn.wa-top svg{animation:none!important}}

/* encabezado v2 (computador): barra redondeada, menú de edificios conectados */
.hicons,.dd-b{display:none}
@media (min-width:1080px){
.top{background:transparent;box-shadow:none;padding:10px 14px 0;z-index:1500}
.top>.wrap.nav{position:relative;z-index:5;background:#0B3B2C;border-radius:999px;padding:8px 10px 8px 40px;box-shadow:0 12px 30px rgba(0,21,16,.25);max-width:1640px}
.links{overflow:visible;-webkit-mask-image:none;mask-image:none}
.links a.act,.links .dd-a.act{background:#C5F249;color:#0B3B2C!important}
.links a:hover:not(.act){background:rgba(197,242,73,.18);color:#fff!important}
.dd{position:relative;display:flex;align-items:center}
.dd-a{display:inline-flex;align-items:center;gap:6px}
.dd-ch{width:16px;height:16px;transition:transform .2s}
.dd:hover .dd-a,.dd.open .dd-a,.dd:focus-within .dd-a{background:#C5F249;color:#0B3B2C!important}
.dd:hover .dd-ch,.dd.open .dd-ch{transform:rotate(180deg)}
.dd-b{display:block;position:absolute;right:4px;top:50%;width:1px;height:1px;opacity:0;border:0;padding:0}
.dd-b:focus-visible{opacity:1;width:20px;height:20px;transform:translateY(-50%)}
.mm{position:absolute;left:50%;top:calc(100% + 18px);transform:translate(-36%,8px);width:min(1000px,calc(100vw - 80px));background:#fff;border-radius:30px;box-shadow:0 30px 60px rgba(0,21,16,.25);padding:30px;display:grid;grid-template-columns:minmax(0,370px) minmax(0,1fr);gap:24px;opacity:0;visibility:hidden;transition:opacity .2s,transform .2s,visibility .2s;z-index:60}
.mm:before{content:"";position:absolute;left:36%;top:-10px;width:22px;height:22px;background:#fff;transform:rotate(45deg);border-radius:4px}
.mm:after{content:"";position:absolute;left:0;right:0;top:-22px;height:22px}
.mm{pointer-events:none}
.dd:hover .mm,.dd:focus-within .mm,.dd.open .mm{pointer-events:auto;opacity:1;visibility:visible;transform:translate(-36%,0)}
.mm-l{list-style:none;margin:0;padding:0 24px 0 0;border-right:1.5px solid #E3E8E1}
.mm-l li+li{border-top:1.5px solid #EEF1EA}
.mm-l a{white-space:normal;display:flex!important;align-items:center;gap:20px;padding:18px 18px!important;border-radius:16px!important;color:#0B1A14!important;font-size:19px!important;font-weight:600!important;text-decoration:none;transition:background .2s}
.mm-l li.on a{background:linear-gradient(90deg,#E4F7CF,#F3FBEA)!important;color:#0B1A14!important}
.mm-l li.on+li{border-top-color:transparent}
.links .mm-l li a:hover,.links .mm-l li.on a,.links .mm-l li.on a:hover{color:#0B1A14!important}
.mm-r{position:relative;min-height:330px}
.links .mm-p{position:absolute!important;inset:0;opacity:0;visibility:hidden;transition:opacity .25s,visibility .25s}
.links .mm-p.on{opacity:1;visibility:inherit}
.mm-ft{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;transition:transform 4s ease}
.links .mm-p.on .mm-ft{transform:scale(1.06)}
.links .mm-p:has(.mm-ft):before{content:"";position:absolute;inset:0;z-index:1;background:linear-gradient(90deg,rgba(6,40,27,.93) 0%,rgba(8,50,33,.72) 50%,rgba(8,50,33,.08) 100%)}
.links .mm-p .mm-pt{z-index:2}
.mm-ic svg{width:34px;height:34px;color:#0B3B2C;display:block}
.mm-l a>span:nth-child(2){flex:1}
.mm-ch{width:20px;height:20px;color:#0B1A14;transition:transform .2s}
.mm-l a:hover .mm-ch{transform:translateX(4px)}
.links .mm-p{white-space:normal;position:relative;display:block;border-radius:26px!important;overflow:hidden;background:radial-gradient(120% 120% at 100% 0,#2F7D4E 0,#0E4A33 45%,#0A3324 100%);text-decoration:none;min-height:330px;padding:0!important}
.links .mm-p:hover{background:radial-gradient(120% 120% at 100% 0,#2F7D4E 0,#0E4A33 45%,#0A3324 100%)!important}
.mm-p img.mm-il{position:absolute;right:-30px;bottom:-6px;width:78%;height:auto;opacity:.95;-webkit-mask-image:linear-gradient(to right,transparent,#000 40%);mask-image:linear-gradient(to right,transparent,#000 40%)}
.mm-pt{position:relative;display:flex;flex-direction:column;gap:18px;padding:70px 34px 34px;max-width:420px}
.mm-pt b{color:#fff;font-size:32px;line-height:1.06;letter-spacing:-.025em;font-weight:900}
.mm-pt b em{font-style:normal;color:#C5F249}
.mm-pt>span{color:#E6F0EA;font-size:19px;line-height:1.35;font-weight:500;max-width:300px}
.mm-pt .mm-pb{display:inline-flex;align-items:center;gap:12px;align-self:flex-start;background:#C5F249;color:#0B3B2C;font-weight:800;font-size:19px;padding:14px 30px;border-radius:999px;transition:transform .2s}
.mm-pb svg{width:22px;height:22px}
.mm-p:hover .mm-pb{transform:translateY(-2px)}
.mm-ry{position:absolute;left:330px;top:44px;width:50px;height:44px}
.mm-ry:before,.mm-ry:after{content:"";position:absolute;width:6px;border-radius:4px;background:#C5F249}
.mm-ry:before{height:24px;left:16px;top:0;transform:rotate(30deg)}.mm-ry:after{height:24px;left:30px;top:18px;transform:rotate(75deg)}
.hicons{display:flex;align-items:center;gap:12px;margin-left:8px}
.hi{position:relative;display:grid;place-items:center;width:50px;height:50px;border-radius:50%;border:2px solid #2E7A4A;color:#fff;text-decoration:none;transition:background .2s,border-color .2s}
.hi:hover{background:#C5F249;border-color:#C5F249;color:#0B3B2C}
.hi svg{width:24px;height:24px}
.hi-al i{position:absolute;top:6px;right:6px;width:11px;height:11px;border-radius:50%;background:#EE6A3C;border:2px solid #0B3B2C}
.top .btn.wa-top{border-radius:999px;min-height:58px;padding:8px 22px}
.top .btn.wa-top:before{display:none}
}

@media (max-width:1079px){
.top .links,.top .btn.wa-top{display:none!important}
.top .nav{flex-wrap:nowrap!important;min-height:60px;gap:8px!important}
.top .brand{border-right:0;padding-right:0}
.campana{display:grid;place-items:center;position:relative;margin-left:auto;width:44px;height:44px;border-radius:50%;color:#fff;flex:none}
.campana svg{width:25px;height:25px}
.campana i{position:absolute;top:9px;right:10px;width:10px;height:10px;border-radius:50%;background:var(--naranja);border:2px solid var(--bosque)}
.hmb{display:flex;flex-direction:column;justify-content:center;gap:5px;width:44px;height:44px;border:0;background:none;padding:10px;cursor:pointer;margin-left:auto;flex:none}
.campana+.hmb{margin-left:0}
.hmb span{display:block;height:2.5px;border-radius:2px;background:#fff;transition:transform .2s,opacity .2s}
.hmb[aria-expanded=true] span:nth-child(1){transform:translateY(7.5px) rotate(45deg)}
.hmb[aria-expanded=true] span:nth-child(2){opacity:0}
.hmb[aria-expanded=true] span:nth-child(3){transform:translateY(-7.5px) rotate(-45deg)}
.menu-m:not([hidden]){display:flex;flex-direction:column;position:absolute;left:0;right:0;top:60px;background:var(--bosque);padding:4px 20px 20px;box-shadow:0 20px 30px rgba(0,21,16,.35);z-index:2000;animation:mm-in .2s ease-out}
.menu-m a{color:#fff;text-decoration:none;font-weight:700;font-size:17px;padding:14px 2px;border-bottom:1px solid rgba(255,255,255,.12)}
.menu-m a.menu-wa{align-self:stretch;margin-top:16px;justify-content:center;border:0;min-height:50px;border-radius:14px}
@keyframes mm-in{from{opacity:0;transform:translateY(-8px)}}
}
.tabbar{display:none}
@media (max-width:1079px){
.hmb,.menu-m,.campana{display:none!important}
.tabbar{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:2500;background:linear-gradient(180deg,#0B2A21,#06170F);border-radius:24px 24px 0 0;padding:8px 4px calc(6px + env(safe-area-inset-bottom) * .55);box-shadow:0 -10px 28px rgba(0,21,16,.28);border-top:1px solid rgba(156,251,215,.12)}
.tabbar a{flex:1 1 0;min-width:0;display:flex;flex-direction:column;align-items:center;justify-content:flex-start;gap:3px;padding:0 1px;color:#A9C4B9;text-decoration:none;font-size:10.5px;font-weight:600;line-height:1.15;text-align:center;letter-spacing:-.1px;-webkit-tap-highlight-color:transparent}
.tabbar a svg{width:22px;height:22px;flex:none;box-sizing:content-box;padding:5px 14px;border-radius:999px;transition:background .25s,color .25s}
.tabbar a span{display:block;min-height:24px;max-width:100%;overflow-wrap:normal;word-break:normal}
.tabbar a.act{color:#fff;font-weight:800}
.tabbar a.act svg{background:var(--menta);color:var(--bosque)}
.tabbar a:active svg{background:rgba(156,251,215,.18)}
body{padding-bottom:calc(80px + env(safe-area-inset-bottom) * .55)}
:root{--tb:calc(70px + env(safe-area-inset-bottom) * .55)}
.mapa-wrap .leaflet-control-attribution{font-size:9px!important;opacity:.75;padding:0 4px!important}
.leaflet-top.leaflet-right{margin-top:10px!important}
section[id]{scroll-margin-top:90px}
html:has(body.app:not(.v-sec)),body.app:not(.v-sec){overflow:hidden;height:100%;overscroll-behavior:none}
body.app:not(.v-sec){padding-bottom:0}
body.app main>section:not(#buscar),body.app:not(.v-sec) .pie,body.app .hh .franja2{display:none!important}
body.app.v-sec main>section.sver:not(#buscar){display:block!important}
body.app.v-sec #buscar,body.app.v-sec .bwrap{display:none!important}
body.app.vlista:not(.v-sec) .hh-box>.hh-der{height:calc(100svh - var(--hdr,150px) - var(--tb,78px));overflow-y:auto;box-sizing:border-box}
body.app .top .nav{min-height:52px;padding-top:4px;padding-bottom:4px}
body.app .bwrap{padding:8px 14px 8px;margin-top:0}
body.app .bwrap .btop-q input{padding:7px 0}
body.app .chips{margin-top:7px}
body.app .chip{height:34px;font-size:13.5px;padding:0 12px}
body.app.mapa-ac:not(.v-sec) .top>.nav{display:none!important}
body.app.mapa-ac:not(.v-sec) .top{background:#fff;box-shadow:0 2px 10px rgba(0,21,16,.08)}
body.app.mapa-ac:not(.v-sec) .bwrap{border-radius:0;padding-top:calc(10px + env(safe-area-inset-top))}
body.app .bwrap{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:8px}
body.app .bwrap .chips{display:contents}
body.app #chip-lista{display:none!important}
body.app #btop-f{grid-column:2;grid-row:1;height:44px;padding:0 16px;border:0;background:var(--bosque);color:#fff;box-shadow:0 6px 14px rgba(0,21,16,.22);gap:8px}
body.app #btop-f svg{color:var(--menta)}
body.app #btop-f[aria-expanded=true]{background:#0F5C45}
body.app #btop-f .chip-n{background:var(--naranja);color:#fff}
body.app #btop-f{width:44px;padding:0;justify-content:center;font-size:0;position:relative;border-radius:50%}
body.app #btop-f svg{width:21px;height:21px}
body.app #btop-f .chip-n{position:absolute;top:-3px;right:-3px;font-size:11px;min-width:18px;height:18px;border:2px solid #fff}
body.app #chip-area{grid-column:1/-1;grid-row:2;justify-self:start;max-width:100%}
}
@media (max-width:360px){.tabbar a{font-size:9.5px}.tabbar a svg{padding:5px 9px;width:20px;height:20px}}
@media (max-width:640px){
html,body{overflow-x:clip}
h1,h2,h3,h4,p,li,a,span,b{overflow-wrap:break-word}
.rec-h{gap:12px!important}
.rec-h>div{min-width:0;padding-left:14px!important}
.rec-h h2{font-size:clamp(24px,7.6vw,32px)!important;padding-right:0!important;max-width:100%}
.rec-h .rayos{display:none!important}
.rec-h .rec-ib{flex:none}
.ub-g>*,.k-ag>*{min-width:0}
.ub-b{grid-template-columns:minmax(0,1fr)!important}
.ivc-b{grid-template-columns:minmax(0,1fr) minmax(0,1.2fr)!important}
.ivc-b .btn{font-size:13.5px!important;padding:6px 8px!important}
.card.inm .fila{flex-wrap:wrap!important;white-space:normal!important}
.card.inm .fila .sep{display:none}
}
.miga{font-size:14px;color:var(--muted);margin:18px 0 0;padding:0;list-style:none;display:flex;flex-wrap:wrap;gap:4px}
.miga li+li:before{content:"›";margin-right:4px}
.miga a{text-decoration:none}
h1,h2,h3{letter-spacing:-.025em}
h1{font-size:clamp(30px,5.2vw,46px);line-height:1.08;margin:14px 0 10px;font-weight:800}
h2{font-size:clamp(24px,3.6vw,36px);margin:0 0 14px;line-height:1.12;font-weight:800}
.lead{color:var(--muted);font-size:18px;margin:0 0 18px}
main section{padding:30px 0;border-top:1px solid var(--line)}
.hero{padding:0 0 24px}
.btns{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:48px;padding:12px 22px;border-radius:999px;font:inherit;font-weight:700;text-decoration:none;background:var(--card);color:var(--ink);border:1px solid var(--line);cursor:pointer;transition:transform .15s ease,box-shadow .15s ease}
.btn:hover{transform:translateY(-1px);box-shadow:0 8px 20px rgba(0,21,16,.14)}
.btn.wa{background:var(--wa);border-color:var(--wa);color:#04210F}
.btn.nar{background:var(--naranja);border-color:var(--naranja);color:#fff}
.btn.menta{background:var(--menta);border-color:var(--menta);color:var(--bosque)}
.btn.osc{background:var(--bosque);border-color:var(--bosque);color:var(--menta)}
.btn.borde{background:transparent;border-color:var(--naranja);color:var(--naranja2)}
.btn svg{width:20px;height:20px;fill:currentColor;flex:none}
.datos{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:16px 0}
.dato{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:12px 14px}
.dato small{display:block;color:var(--muted);font-size:13px}
.dato b{font-size:19px}
.consultar{color:#B4541F}
.galeria{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.galeria figure{margin:0;background:var(--card);border-radius:18px;overflow:hidden;box-shadow:var(--shadow)}
.galeria img{width:100%;aspect-ratio:4/3;object-fit:cover}
.galeria figcaption{font-size:14px;color:var(--muted);padding:8px 12px}
.mapa{width:100%;aspect-ratio:16/10;border:0;border-radius:18px;background:var(--line)}
.video{position:relative;display:block;width:100%;aspect-ratio:16/9;border:0;border-radius:18px;overflow:hidden;background:#000;cursor:pointer;padding:0}
.video img{width:100%;height:100%;object-fit:cover;opacity:.85}
.video span{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#fff;font-weight:700;font-size:18px}
.texto p{margin:0 0 14px}
.inv{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,280px),1fr));gap:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:16px;box-shadow:var(--shadow);position:relative}
.card[hidden]{display:none}
.card h3{margin:0 0 4px;font-size:18px;line-height:1.25}
.card h3 a{text-decoration:none}
.card h3 a:hover{text-decoration:underline}
.card .meta{color:var(--muted);font-size:14px;margin:0 0 8px}
.card .fila{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:15px;margin:0 0 6px;align-items:center}
.card .fila span{display:inline-flex;align-items:center;gap:5px}
.card .fila svg{width:17px;height:17px;stroke:var(--muted);fill:none;stroke-width:1.8}
.card .btns{margin:12px 0 0}
.card .btn{min-height:42px;padding:9px 16px;font-size:15px}
.card .btn.wa{width:100%}
.chips{display:flex;flex-wrap:wrap;gap:6px;padding:0;margin:8px 0;list-style:none}
.chips li{background:var(--menta2);border-radius:999px;padding:3px 10px;font-size:14px}
.card .foto{display:block;margin:-16px -16px 12px;border-radius:var(--r) var(--r) 0 0;overflow:hidden;position:relative;aspect-ratio:4/3;background:linear-gradient(135deg,var(--menta2),#BFF5DF)}
.card .foto img{width:100%;height:100%;object-fit:cover}
.card .foto .ph{position:absolute;inset:0;display:flex;align-items:center;justify-content:center}
.card .foto .ph .ico{width:34%;height:auto;max-width:96px;color:var(--bosque);opacity:.35;stroke-width:1.2}
.card .foto.osc{background:linear-gradient(135deg,var(--bosque2),#14523F)}
.card .foto.osc .ph .ico{color:var(--menta);opacity:.55}
.card.conj .badge{text-transform:none}
.badge{position:absolute;top:10px;left:10px;font-size:13px;font-weight:700;padding:3px 11px;border-radius:999px;text-transform:capitalize;background:var(--menta);color:var(--bosque)}
.badge.venta{background:var(--naranja);color:#fff}
.card .precio{font-size:20px;font-weight:800;margin:0 0 2px}
.card.inm{padding:0;overflow:hidden;display:flex;flex-direction:column}
.card.inm .foto{margin:0;border-radius:0;aspect-ratio:auto;height:150px}
.card.inm .badge{top:12px;left:12px;font-size:15px;padding:5px 16px;text-transform:none}
.fav{position:absolute;top:10px;right:10px;width:40px;height:40px;border-radius:50%;border:0;background:#fff;display:grid;place-items:center;cursor:pointer;box-shadow:0 4px 12px rgba(0,21,16,.2);color:var(--ink)}
.fav .ico{width:22px;height:22px}
.fav[aria-pressed=true]{color:var(--naranja)}
.fav[aria-pressed=true] .ico{fill:var(--naranja)}
.card.inm .cb{padding:14px 18px 16px;display:flex;flex-direction:column;flex:1}
.card.inm .precio{font-size:22px;letter-spacing:-.02em}
.card.inm h3{font-size:16.5px;font-weight:600;margin:0 0 4px}
.card.inm .meta{display:flex;align-items:center;gap:6px;color:var(--ink);font-size:14.5px;margin:0 0 8px}
.card.inm .meta .ico{width:17px;height:17px;flex:none}
.card.inm .fila{flex-wrap:nowrap;white-space:nowrap;gap:8px 12px;font-size:14.5px;color:var(--ink);margin:0 0 12px}
.card.inm .fila .ico{width:18px;height:18px;stroke:var(--ink)}
.card.inm .fila .sep{width:1px;height:16px;background:var(--line)}
.card.inm .codigo{font-size:13px;background:var(--menta);color:var(--bosque);border-radius:999px;padding:2px 10px}
.card.inm .btns{margin:auto 0 0;display:flex;flex-wrap:wrap;gap:8px}
.card.inm .btns .btn{flex:1 1 auto}
.card.inm .btn{min-height:40px;padding:6px 10px;font-size:13.5px;width:auto;white-space:nowrap;gap:6px}
.card.inm .btn svg{width:18px;height:18px}
.card.inm .btn.det{background:#fff;border:1.5px solid var(--naranja);color:var(--naranja2)}
.card.inm .btn.det .ico{width:16px;height:16px;fill:none}
.card .codigo{display:inline-block;font-size:12px;font-weight:700;letter-spacing:.04em;background:var(--bosque);color:var(--menta);border-radius:6px;padding:1px 7px}
.lista{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,260px),1fr));gap:14px}
.nota{color:var(--muted);font-size:14px}
.pie{background:var(--bosque);color:#CFE6DC;padding:40px 0 30px;font-size:15px;border-top:1px solid rgba(156,251,215,.15)}
main.wrap{padding-bottom:48px}
.pie .wrap{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:24px}
.pie img{height:20px;width:auto;margin-bottom:12px}
.pie b{color:#fff;display:block;margin-bottom:8px}
.pie a{display:block;text-decoration:none;padding:3px 0}
.pie a:hover{color:var(--menta)}
.pie .legal{grid-column:1/-1;border-top:1px solid rgba(255,255,255,.12);padding-top:16px;font-size:13px;color:#8FB3A5}
.pie .legal p{margin:0 0 6px}.pie .legal a{display:inline;padding:0;color:#C9DDD4;text-decoration:underline;text-underline-offset:2px;overflow-wrap:anywhere}.pie .legal a[href^="https://wa.me"]{white-space:nowrap}
.lg-f{background:#FCE7A6;color:#5B3B00;padding:0 4px;border-radius:4px}
@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}.btn{transition:none}}

/* === ficha de inmueble (diseño Kit) === */
.inm2{padding-top:8px;width:min(1400px,calc(100vw - 64px));margin-left:calc(50% - min(700px,50vw - 32px))}
@media (max-width:860px){.inm2{width:auto;margin-left:0}}
.inm-k{display:flex;align-items:center;gap:18px;font-size:clamp(28px,3.4vw,46px);font-weight:800;color:var(--ink);margin:6px 0 24px;letter-spacing:-.01em}
.inm-ki{width:clamp(56px,5.4vw,80px);height:clamp(56px,5.4vw,80px);border-radius:18px;background:#E3FBF1;display:grid;place-items:center;flex:none;transition:transform .3s,background .3s}
.inm-ki .ico{width:58%;height:58%;color:#0F5C45;stroke-width:2.2}
.inm-k:hover .inm-ki{transform:rotate(-6deg) scale(1.06);background:var(--menta)}
.inm-top{display:grid;grid-template-columns:minmax(0,.95fr) minmax(0,1.25fr);gap:clamp(22px,3vw,46px);align-items:center}
.inm-f{border-radius:22px;overflow:hidden;aspect-ratio:4/3;background:linear-gradient(135deg,var(--bosque2),#14523F);box-shadow:0 12px 30px rgba(0,21,16,.12)}
.inm-f img{width:100%;height:100%;object-fit:cover;transition:transform .6s}
.inm-f:hover img{transform:scale(1.05)}
.inm-f .ph{display:grid;place-items:center;height:100%;color:var(--menta)}
.inm-f .ph .ico{width:90px;height:90px;opacity:.6}
.inm-d h1{font-size:clamp(30px,3.6vw,54px);line-height:1.08;margin:0 0 16px;letter-spacing:-.015em}
.inm-intro{font-size:clamp(17px,1.6vw,23px);margin:0 0 22px;color:#2a3a34}
.inm-c{display:flex;flex-wrap:wrap;gap:14px}
.ic{flex:1 1 auto;min-width:100px;background:#fff;border:1.5px solid #E2E8E5;border-radius:16px;padding:14px 18px;box-shadow:0 3px 10px rgba(0,21,16,.05);transition:transform .25s,border-color .25s,box-shadow .25s}
.ic:hover{transform:translateY(-4px);border-color:#1E8F5F;box-shadow:0 12px 24px rgba(0,21,16,.10)}
.ic small{display:block;font-size:15px;color:#4a5752;margin-bottom:6px}
.ic b,.ic span{font-size:clamp(17px,1.4vw,21px);color:var(--ink);font-weight:500;line-height:1.25}
.ic b{font-weight:600}
.ic .ic-p{display:block;font-size:clamp(24px,2.2vw,32px);font-weight:800}
.ic-pr span{display:block}
.ic .ic-op{color:#C4561F;font-weight:700}
.ic .consultar{color:#B4471A}
.inm-bx{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:clamp(18px,2.4vw,32px);margin:34px 0 26px}
.inm-vp,.inm-in{border-radius:20px;padding:24px 30px;margin:0;transition:transform .25s,box-shadow .25s}
.inm-vp{background:#E9F7F0}
.inm-in{background:#F2F4F5}
.inm-vp:hover,.inm-in:hover{transform:translateY(-4px);box-shadow:0 14px 28px rgba(0,21,16,.08)}
.inm-bx h2{display:flex;align-items:center;gap:16px;font-size:clamp(22px,2.2vw,32px);margin:0 0 14px}
.inm-ok{width:46px;height:46px;border-radius:50%;background:#1E8F5F;display:grid;place-items:center;flex:none;transition:transform .3s}
.inm-ok .ico{width:26px;height:26px;color:#fff;stroke-width:3}
.inm-vp:hover .inm-ok{transform:rotate(-12deg) scale(1.08)}
.inm-in h2 .ico{width:46px;height:46px;stroke-width:2.2;color:var(--ink);transition:transform .3s}
.inm-in:hover h2 .ico{transform:rotate(12deg) scale(1.08);color:#1E8F5F}
.inm-vp ul{list-style:none;margin:0;padding:0 0 0 22px;display:grid;gap:12px}
.inm-vp li{display:flex;align-items:center;gap:16px;font-size:clamp(16px,1.5vw,21px);transition:transform .2s}
.inm-vp li:hover{transform:translateX(5px)}
.inm-vp li .ico{width:28px;height:28px;color:#1E8F5F;flex:none;stroke-width:2}
.inm-vp li.ok span{font-weight:600}
.inm-in p{font-size:clamp(16px,1.5vw,21px);line-height:1.6;margin:0 0 0 62px}
.inm-in .chips{margin:12px 0 0 62px}
.inm-ct{display:flex;align-items:center;gap:20px;background:#DDF3E7;border-radius:18px;padding:16px 28px;text-decoration:none;color:var(--ink);font-size:clamp(16px,1.6vw,22px);transition:background .25s,transform .25s,box-shadow .25s}
.inm-ct b{font-weight:800;margin-right:4px}
.inm-ct>span:nth-child(2){flex:1}
.inm-ct-i{width:50px;height:50px;border-radius:50%;background:#25D366;display:grid;place-items:center;flex:none;transition:transform .3s}
.inm-ct-i svg{width:30px;height:30px;fill:#fff}
.inm-ct>.ico{width:26px;height:26px;color:var(--naranja);opacity:0;transform:translateX(-8px);transition:opacity .25s,transform .25s}
.inm-ct:hover{background:var(--menta);transform:translateY(-3px);box-shadow:0 12px 26px rgba(0,21,16,.12)}
.inm-ct:hover .inm-ct-i{transform:scale(1.1) rotate(-8deg)}
.inm-ct:hover>.ico{opacity:1;transform:none}
@media (max-width:860px){.inm-top,.inm-bx{grid-template-columns:1fr}.inm-in p,.inm-in .chips{margin-left:0}.inm-vp ul{padding-left:0}.inm-ct{padding:14px 16px;gap:14px}}
/* === el conjunto (ficha de inmueble) === */
.cj,.ots{width:min(1400px,calc(100vw - 64px));margin-left:calc(50% - min(700px,50vw - 32px));border-top:none!important}
.cj .inm-k{margin:0 0 18px}
.cj-tabs{display:flex;flex-wrap:wrap;border-bottom:2px solid #E6EBE8;margin:0 0 22px}
.cj-tabs>*{display:inline-flex;align-items:center;gap:12px;padding:12px 28px;font:inherit;font-size:clamp(17px,1.5vw,22px);font-weight:500;color:var(--ink);background:none;border:0;border-bottom:4px solid transparent;margin-bottom:-2px;cursor:pointer;text-decoration:none;position:relative;transition:color .2s,border-color .2s,background .2s}
.cj-tabs>*+*:before{content:"";position:absolute;left:0;top:22%;height:56%;border-left:1.5px solid #E1E6E3}
.cj-tabs .ico{width:30px;height:30px;stroke-width:1.8;transition:transform .25s}
.cj-tabs>*:hover{color:#1E8F5F;background:#F1FBF6}
.cj-tabs>*:hover .ico{transform:translateY(-3px) scale(1.1)}
.cj-tabs [aria-pressed=true]{color:#157A55;font-weight:700;border-bottom-color:#157A55}
.cg{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1.25fr);gap:10px}
.cg-m{position:relative;border-radius:18px;overflow:hidden;aspect-ratio:4/2.05;background:var(--bosque2)}
.cg-m img{width:100%;height:100%;object-fit:cover;transition:opacity .15s,transform .6s}
.cg-m:hover img{transform:scale(1.03)}
.cg-ar{position:absolute;top:50%;width:46px;height:46px;margin-top:-23px;border-radius:50%;border:0;background:#fff;box-shadow:0 4px 14px rgba(0,0,0,.2);display:grid;place-items:center;cursor:pointer;transition:transform .2s,background .2s}
.cg-ar .ico{width:24px;height:24px}
.cg-ar.izq{left:16px}.cg-ar.izq .ico{transform:rotate(90deg)}
.cg-ar.der{right:16px}.cg-ar.der .ico{transform:rotate(-90deg)}
.cg-ar:hover{transform:scale(1.12);background:var(--menta)}
.cg-n{position:absolute;right:14px;bottom:14px;display:inline-flex;align-items:center;gap:8px;background:rgba(0,21,16,.72);color:#fff;border-radius:10px;padding:6px 12px;font-size:18px;font-weight:600}
.cg-n .ico{width:22px;height:22px}
.cg.uno{grid-template-columns:1fr}.cg.uno .cg-m{aspect-ratio:16/7}
.cg-ts{display:grid;grid-template-columns:repeat(var(--c,3),minmax(0,1fr));grid-auto-rows:1fr;gap:10px}
.cg-t{position:relative;min-height:0;padding:0;border:0;border-radius:14px;overflow:hidden;cursor:pointer;background:var(--bosque2);outline:3px solid transparent;outline-offset:-3px;transition:outline-color .2s}
.cg-t img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block;transition:transform .4s}
.cg-t:hover img{transform:scale(1.08)}
.cg-t.on,.cg-t:hover{outline-color:var(--menta)}
.cg-vt span{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;background:rgba(0,21,16,.45);color:#fff;font-size:18px;font-weight:700}
.cg-vt .ico{width:52px;height:52px;transition:transform .3s}
.cg-vt:hover .ico{transform:scale(1.15)}
.cg-vs{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr));gap:14px}
.cg-vs .video{position:relative;padding:0;border:0;border-radius:16px;overflow:hidden;cursor:pointer;aspect-ratio:16/9}
.cg-vs .video img{width:100%;height:100%;object-fit:cover}
.cg-vs .video span{position:absolute;inset:auto 0 0;display:flex;align-items:center;gap:8px;padding:12px;background:linear-gradient(transparent,rgba(0,0,0,.7));color:#fff;font-weight:700}
.cg-vs .video .ico{width:30px;height:30px}
.cg-vs iframe{width:100%;aspect-ratio:16/9;border:0;border-radius:16px}
.cg-vacio{display:flex;flex-direction:column;align-items:center;gap:12px;text-align:center;background:#F2F4F5;border-radius:18px;padding:40px 20px}
.cg-vacio>span{width:72px;height:72px;border-radius:20px;background:#E3FBF1;display:grid;place-items:center}
.cg-vacio>span .ico{width:40px;height:40px;color:#0F5C45}
.cg-vacio p{margin:0;font-size:18px}
.ots h2{font-size:clamp(28px,3vw,42px);margin:0 0 22px}
.ot-l{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,400px),1fr));gap:22px}
@media (min-width:1200px){.ot-l{grid-template-columns:repeat(3,minmax(0,1fr))}}
.ot{position:relative;background:linear-gradient(180deg,#F3FBF7,#fff 45%);border-radius:20px;padding:16px;box-shadow:0 8px 24px rgba(0,21,16,.09);display:flex;flex-direction:column;gap:14px;transition:transform .25s,box-shadow .25s}
.ot:hover{transform:translateY(-5px);box-shadow:0 16px 34px rgba(0,21,16,.14)}
.ot-b{align-self:flex-start;background:var(--naranja);color:#fff;font-weight:700;font-size:17px;border-radius:999px;padding:4px 18px}
.ot-b.arriendo{background:#1E8F5F}
.ot .fav{position:absolute;top:14px;right:14px;width:42px;height:42px}
.ot-m{display:grid;grid-template-columns:clamp(120px,11vw,160px) minmax(0,1fr);gap:14px;align-items:center}
.ot-f{display:block;aspect-ratio:4/3.2;border-radius:12px;overflow:hidden;background:linear-gradient(135deg,var(--bosque2),#14523F)}
.ot-f img{width:100%;height:100%;object-fit:cover;transition:transform .5s}
.ot:hover .ot-f img{transform:scale(1.08)}
.ot-f .ph{display:grid;place-items:center;height:100%;color:var(--menta)}
.ot-f .ph .ico{width:44px;height:44px;opacity:.6}
.ot-p{margin:0;font-size:clamp(21px,1.8vw,27px);font-weight:800;color:var(--ink);line-height:1.1}
.ot-p small{font-size:15px;font-weight:600}
.ot-p .consultar{font-size:18px;color:#B4471A}
.ot h3{margin:4px 0 8px;font-size:17px;font-weight:500}
.ot h3 a{color:var(--ink);text-decoration:none}
.ot h3 a:hover{color:#1E8F5F}
.ot-c{display:inline-block;background:#D9FBEC;color:#0F5C45;font-weight:600;font-size:15px;border-radius:999px;padding:3px 12px}
.ot-d{display:flex;gap:22px;margin:10px 0 0;font-size:18px}
.ot-d span{display:inline-flex;align-items:center;gap:8px}
.ot-d .ico{width:24px;height:24px}
.ot-btn{display:grid;grid-template-columns:1fr 1.45fr;gap:10px}
.ot-v,.ot-w{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:46px;padding:0 10px;white-space:nowrap;border-radius:999px;font-weight:700;font-size:clamp(14px,1.05vw,16px);text-decoration:none;transition:background .2s,color .2s,transform .2s}
.ot-v{border:1.5px solid var(--naranja);color:#C4561F;background:#fff}
.ot-v .ico{width:18px;height:18px;transform:rotate(-90deg)}
.ot-v:hover{background:var(--naranja);color:#fff;transform:translateY(-2px)}
.ot-w{background:#1E9E4F;color:#fff}
.ot-w svg{width:20px;height:20px;fill:currentColor}
.ot-w:hover{background:#137A3A;transform:translateY(-2px)}
.ot-mas{text-align:center;margin:22px 0 0}
.ot-mas a{display:inline-flex;align-items:center;gap:8px;font-weight:700;color:#0F5C45}
.ot-mas .ico{width:20px;height:20px}
@media (max-width:860px){.cj,.ots{width:auto;margin-left:0}.cg{grid-template-columns:1fr}.cg-m{aspect-ratio:4/3}.cj-tabs{flex-wrap:nowrap;overflow-x:auto}.cj-tabs>*{padding:10px 16px;white-space:nowrap}}
/* clic en la tarjeta del edificio: su inventario en el mismo panel */
.ed3{cursor:pointer}
#der-t a{color:inherit;text-decoration:none}
#der-t a:hover{color:#1E8F5F}
.der-ficha{display:inline-flex;align-items:center;gap:6px;margin-top:4px;font-size:14px;font-weight:700;color:#C4561F;text-decoration:none}
.der-ficha[hidden]{display:none}
.der-ficha:hover{text-decoration:underline}
.der-ficha .ico{width:16px;height:16px}
/* barrio más cercano */
.cerca{margin:0;background:#E9F7F0;border-left:4px solid #1E8F5F;border-radius:10px;padding:10px 12px;font-size:14px;line-height:1.4}
.cerca[hidden]{display:none}
.cerca a{color:#0F5C45;font-weight:700}
/* rangos en el buscador del mapa */
.rgo{border:0;margin:0;padding:0;min-width:0}
.rgo legend{display:flex;align-items:center;gap:6px;font-size:14px;font-weight:600;padding:0;margin:0 0 6px}
.rgo legend .ico{width:17px;height:17px;color:#1E8F5F}
.rgo div{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:8px}
.rgo span{color:#6b7a74;font-weight:700}
.rgo input{font:inherit;font-size:15px;min-width:0;width:100%;min-height:46px;border:1px solid var(--line);border-radius:12px;padding:0 12px;background:#fff;color:var(--ink);transition:border-color .2s,box-shadow .2s}
.rgo input:hover{border-color:#1E8F5F}
.rgo input:focus{outline:none;border-color:#1E8F5F;box-shadow:0 0 0 3px rgba(156,251,215,.6)}
/* buscador sin habitaciones */
.sels2.uno{grid-template-columns:1fr!important}
/* rangos de m² y precio en tarjetas de conjunto */
.rg{display:flex;flex-direction:column;gap:3px;margin:4px 0 8px;font-size:13.5px;color:#2a3a34}
.rg span{display:flex;align-items:center;gap:6px;line-height:1.3}
.rg .ico{width:16px;height:16px;color:#1E8F5F;flex:none;transition:transform .2s}
.rg span:hover .ico{transform:scale(1.2)}
.rg em{font-style:normal;color:var(--naranja)}
.ed2-r{font-size:15px;margin:8px 14px 10px}.ed2-r .ico{width:18px;height:18px}
/* === interacciones generales (solo elementos que no tenían) === */
@keyframes pv-salto{0%,100%{transform:translateY(0)}40%{transform:translateY(-6px) scale(1.12)}70%{transform:translateY(1px)}}
@keyframes pv-giro{0%{transform:rotate(0)}30%{transform:rotate(-14deg) scale(1.1)}60%{transform:rotate(10deg)}100%{transform:rotate(0)}}
@keyframes pv-latir{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
.brand img{transition:transform .3s cubic-bezier(.34,1.56,.64,1),filter .3s}
.brand:hover img{transform:scale(1.05) rotate(-1.5deg);filter:drop-shadow(0 0 10px rgba(156,251,215,.45))}
.miga a{transition:color .2s}
.miga a:hover{color:#1E8F5F;text-decoration:underline;text-underline-offset:3px}
.hh-izq h1 span{display:inline-block;background:linear-gradient(90deg,var(--naranja),#F4A06F,var(--naranja));background-size:200% 100%;-webkit-background-clip:text;background-clip:text;transition:transform .3s}
.hh-izq h1:hover span{color:transparent;animation:pv-brillo 1.6s linear infinite;transform:translateX(4px)}
@keyframes pv-brillo{to{background-position:-200% 0}}
.franja2 li:not(.fb){border-radius:16px;transition:transform .25s,background .25s;padding-top:6px;padding-bottom:6px}
.franja2 li:not(.fb):hover{transform:translateY(-4px);background:#F2FDF8}
.franja2 li:not(.fb):hover>.ico{animation:pv-salto .6s ease;color:#1E8F5F}
.vp-l li{transition:transform .3s,background .25s,box-shadow .3s}
.vp-l li:hover{transform:translateY(-6px);background:#D2F8E7;box-shadow:0 14px 30px rgba(0,21,16,.12)}
.vp-l li:hover .ico{animation:pv-giro .7s ease}
.vp-sello{transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
.vp-sello:hover{transform:rotate(-3deg) scale(1.05)}
.vsel{position:absolute;z-index:3;display:grid;place-items:center;width:36px;height:36px;border-radius:12px;background:var(--bosque);border:2.5px solid var(--menta);color:var(--menta);box-shadow:0 4px 12px rgba(0,21,16,.25);pointer-events:auto;cursor:help;transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
.vsel .ico{width:20px;height:20px}
.vsel:hover{transform:rotate(-6deg) scale(1.12)}
.ed3 .mi-f{position:relative}.vsel-ed{top:6px;left:6px;width:30px;height:30px;border-radius:10px}.ed3 .mi-f .vsel-ed .ico{width:17px!important;height:17px!important;opacity:1!important;transform:none!important;color:var(--menta)!important}
.vsel-mi{top:6px;left:6px;width:30px;height:30px;border-radius:10px}.vsel-mi .ico{width:17px;height:17px}
.vp-panel li{border-radius:10px;padding:4px 6px;transition:background .2s,transform .2s}
.vp-panel li:hover{background:#F2FDF8;transform:translateX(4px)}
.k-pasos li,.cf-pasos>li{transition:transform .3s,box-shadow .3s}
.k-pasos li:hover,.cf-pasos>li:hover{transform:translateY(-6px);box-shadow:0 20px 40px rgba(0,21,16,.16)}
.k-pasos li .k-img img,.cf-v>img{transition:transform .6s}
.k-pasos li:hover .k-img img,.cf-pasos>li:hover .cf-v>img{transform:scale(1.07)}
.k-pasos li:hover .num,.cf-pasos>li:hover .num{animation:pv-giro .6s ease}
.k-pasos .k-cal svg{transition:transform .4s cubic-bezier(.34,1.56,.64,1)}
.k-pasos li:hover .k-cal svg{transform:scale(1.08) rotate(-3deg)}
.k-cf-i>img,.k-pp-i>img,.k-ag-i>img,.pp2-foto>img,.ag2-foto>img,.edh-f img{transition:transform .8s cubic-bezier(.2,.8,.2,1)}
.k-cf-i:hover>img,.k-pp-i:hover>img,.k-ag-i:hover>img,.pp2-foto:hover>img,.ag2-foto:hover>img,.edh-f:hover img{transform:scale(1.05)}
.k-card,.pp2-card,.ag2-card{transition:transform .3s,box-shadow .3s}
.k-card:hover,.pp2-card:hover,.ag2-card:hover{transform:translateY(-4px);box-shadow:0 18px 38px rgba(0,21,16,.14)}
.k-lst li,.pp2-card li,.ag2-card li{transition:transform .25s}
.k-lst li:hover,.pp2-card li:hover,.ag2-card li:hover{transform:translateX(6px)}
.k-lst .ic,.pp2-card .ic,.ag2-card .ic{transition:transform .35s cubic-bezier(.34,1.56,.64,1),background .2s}
.k-lst li:hover .ic,.pp2-card li:hover .ic,.ag2-card li:hover .ic{transform:scale(1.12) rotate(-6deg);background:var(--menta)}
.k-tarifas li,.pp2-tar li,.pp2-fin{transition:transform .3s,background .25s,box-shadow .3s}
.k-tarifas li:hover,.pp2-tar li:hover,.pp2-fin:hover{transform:translateY(-4px);background:#C9F7E4;box-shadow:0 10px 22px rgba(0,21,16,.1)}
.k-tarifas li:hover .ico,.pp2-tar li:hover .ico,.pp2-fin:hover .ico{animation:pv-salto .6s ease}
.k-fin .fi .ico{transition:transform .35s}.k-fin:hover .fi .ico{transform:rotate(-8deg) scale(1.12)}
.k-cifras li{transition:transform .3s}
.k-cifras li:hover{transform:translateY(-4px)}
.k-cifras li:hover .ico{animation:pv-salto .6s ease}
.k-cifras li:hover b{animation:pv-latir .6s ease}
.k-cap img{transition:transform .6s}.k-cap:hover img{transform:scale(1.06)}
.k-cap{transition:transform .3s,box-shadow .3s}.k-cap:hover{transform:translateY(-4px)}
.ag2-strip li,.ed2-strip li{transition:transform .25s}
.ag2-strip li:hover,.ed2-strip li:hover{transform:translateY(-3px)}
.ag2-strip li:hover .ico,.ed2-strip li:hover .ico{animation:pv-salto .6s ease}
.edh-ib,.fv .rec-ib,.zc .rec-ib,.ub .rec-ib{transition:transform .35s cubic-bezier(.34,1.56,.64,1),background .25s,box-shadow .25s}
.edh-t:hover .edh-ib,.fv .rec-h:hover .rec-ib,.zc .rec-h:hover .rec-ib,.ub .rec-h:hover .rec-ib{transform:rotate(-6deg) scale(1.06);background:var(--menta);box-shadow:0 14px 30px rgba(30,143,95,.25)}
.edh-t:hover .edh-ib .ico,.fv .rec-h:hover .rec-ib .ico,.zc .rec-h:hover .rec-ib .ico,.ub .rec-h:hover .rec-ib .ico{animation:pv-salto .7s ease}
.fv .rec-h:hover .rayos,.zc .rec-h:hover .rayos,.ub .rec-h:hover .rayos,.edh-t:hover .rayos{animation:pv-chispa .8s ease-in-out infinite alternate}
@keyframes pv-chispa{from{transform:rotate(25deg) scale(1)}to{transform:rotate(40deg) scale(1.25)}}
.edh-pill,.ivn{transition:transform .3s cubic-bezier(.34,1.56,.64,1),background .2s}
.edh-pill:hover,.ivn:hover{transform:scale(1.05);background:var(--menta)}
.ivn:hover .ico{animation:pv-salto .6s ease}
.sb{transition:box-shadow .3s,border-color .3s}
.sb:hover{border-color:#2BD38A;box-shadow:0 14px 34px rgba(0,21,16,.08)}
.sb-ic{transition:transform .35s cubic-bezier(.34,1.56,.64,1)}
.sb:hover .sb-ic{animation:pv-salto .7s ease}
.sb-bar{transition:width .5s ease}.sb:hover .sb-bar{width:200px}
.ub-c{transition:transform .3s,box-shadow .3s}
.ub-c:hover{transform:translateY(-4px);box-shadow:0 14px 30px rgba(0,21,16,.12)}
.ub-c img{transition:transform .5s}.ub-c:hover img{transform:scale(1.05)}
.ub-s li{border-radius:10px;transition:background .2s,transform .2s}
.ub-s li:hover{background:#F2FDF8;transform:translateX(4px)}
.ub-s li:hover span{background:var(--menta)}
.ub-exp{transition:transform .25s}.ub-exp:hover{transform:scale(1.1)}
.dato{transition:transform .25s,border-color .25s,box-shadow .25s}
.dato:hover{transform:translateY(-3px);border-color:#1E8F5F;box-shadow:0 10px 22px rgba(0,21,16,.1)}
.chips li{transition:transform .2s,background .2s}
.chips li:hover{transform:translateY(-2px);background:var(--menta)}
.galeria figure{transition:transform .3s,box-shadow .3s}
.galeria figure img{transition:transform .6s}
.galeria figure:hover{transform:translateY(-4px)}
.galeria figure:hover img{transform:scale(1.05)}
.mercado li{transition:transform .3s}.mercado li:hover{transform:translateY(-4px)}
.zc-vacio,.fv-vacio{transition:box-shadow .3s}
.zc-vacio:hover,.fv-vacio:hover{box-shadow:0 12px 28px rgba(0,21,16,.1)}
.pie img{transition:transform .3s}.pie img:hover{transform:scale(1.06)}
.phx{position:absolute!important;inset:0;display:flex!important;flex-direction:column;align-items:center;justify-content:center;gap:4px;height:auto!important;background:radial-gradient(circle at 30% 20%,#1A6B51,#0B3B2C 72%);color:#C5F249!important;container-type:size;text-align:center;overflow:hidden}
.phx:after{content:"";position:absolute;inset:8px;border:1.5px dashed rgba(197,242,73,.28);border-radius:10px;pointer-events:none}
*:has(>.phx){position:relative}
.phx .ico{width:30%!important;height:auto!important;max-width:64px!important;min-width:0!important;opacity:1!important;color:#C5F249!important;stroke-width:1.5}
.phx b{color:#fff;font-size:13px;font-weight:700;letter-spacing:.2px;line-height:1.1}
.phx small{color:#C5F249;font-size:10px;font-weight:800;letter-spacing:2.5px;opacity:.75}
@container (max-height:130px){.phx b{font-size:10px}.phx small{display:none}.phx:after{inset:4px}}
@container (max-height:80px){.phx b{display:none}}
.agv-w{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-top:18px}
.agv{display:inline-flex;align-items:center;justify-content:center;gap:10px;padding:14px 26px;border-radius:999px;background:var(--naranja,#E8794A);color:#fff;font-weight:800;font-size:16px;text-decoration:none;box-shadow:0 10px 24px rgba(232,121,74,.35);transition:transform .2s,box-shadow .2s}
.agv:hover{transform:translateY(-2px);box-shadow:0 14px 30px rgba(232,121,74,.45)}
.agv .ico{width:20px!important;height:20px!important;min-width:0!important;color:#fff}
.agv-w small{color:var(--muted);font-size:13px;max-width:240px}
.agv-bar{display:none}
@media (max-width:1079px){.agv-w small{max-width:none}
.agv-bar:not([hidden]){display:flex;position:fixed;left:10px;right:10px;bottom:calc(76px + env(safe-area-inset-bottom) * .55);z-index:2400;align-items:center;gap:10px;justify-content:space-between;background:#fff;border-radius:18px;padding:10px 10px 10px 16px;box-shadow:0 10px 30px rgba(0,21,16,.25);border:1px solid rgba(11,59,44,.08)}
.agv-bar div{display:flex;flex-direction:column;min-width:0}.agv-bar small{font-size:11px;color:#5B6B66;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.agv-bar b{font-size:15px;color:var(--bosque);white-space:nowrap}
.agv-bar .agv{padding:11px 16px;font-size:14px;flex:none}
body.agv-on #nv-s{bottom:156px}}
@media (min-width:1080px) and (max-width:1799px){.top .btn.wa-top{display:none}}
@media (min-width:1080px) and (max-width:1365px){.top .nav{gap:14px 12px}.brand{padding-right:14px}.links{gap:2px!important}.links a{padding:8px 11px!important;font-size:15px}.hicons{gap:8px;margin-left:0}.hicons .hi{width:44px;height:44px}}
@media (min-width:1080px) and (max-width:1199px){.links a{padding:8px 8px!important;font-size:14px}}
.nuevo{position:absolute;left:10px;bottom:10px;z-index:3;display:inline-flex;align-items:center;gap:5px;padding:5px 11px 5px 9px;border-radius:999px;background:#C5F249;color:#0B3B2C;font-size:12px;font-weight:800;letter-spacing:.3px;line-height:1;box-shadow:0 4px 12px rgba(0,21,16,.25);pointer-events:none}
.nuevo:before{content:"";width:7px;height:7px;border-radius:50%;background:#0B3B2C;animation:nuevo-p 1.6s ease-in-out infinite}
@keyframes nuevo-p{50%{transform:scale(.55);opacity:.5}}
*:has(>.nuevo){position:relative}
.mi-f .nuevo{left:6px;bottom:6px;padding:4px 8px 4px 7px;font-size:10.5px}
.nuevo.bajo{background:#E87C48;color:#fff}.nuevo.bajo:before{background:#fff}s.antes,s.ic-antes{color:#8A9690;font-weight:600;font-size:.8em;text-decoration-thickness:1.5px}s.ic-antes{display:block;margin-top:4px;font-size:14px}
.nuevo.nuevo-k{position:static;margin-left:12px;font-size:13px;vertical-align:middle;box-shadow:none}
.fpr{font:inherit;cursor:pointer}@media (max-width:1079px){.fpr{display:none!important}}
.ficha[hidden]{display:none}
@media print{html.fimp body>*:not(#ficha){display:none!important}html.fimp #ficha{display:block!important}html.fimp body{background:#fff!important;padding:0!important;margin:0!important}
@page{size:letter;margin:12mm}
#ficha{color:#0F2A22;font-family:Inter,Arial,sans-serif}.fi-h{display:flex;justify-content:space-between;align-items:center;border-bottom:3px solid #0B3B2C;padding-bottom:10px;margin-bottom:14px}.fi-h img{height:34px;width:auto}.fi-h span{font-weight:800;color:#0B3B2C;font-size:16px}
.fi-f img{width:100%;height:330px;object-fit:cover;border-radius:12px;display:block}.fi-op{display:inline-block;margin:16px 0 4px;padding:4px 12px;border-radius:99px;background:#0B3B2C;color:#fff!important;font-weight:800;font-size:13px;text-transform:uppercase;-webkit-print-color-adjust:exact;print-color-adjust:exact}
#ficha h2{font-size:26px;margin:6px 0;line-height:1.15}.fi-pr{font-size:34px;font-weight:800;margin:4px 0 12px;color:#0B3B2C}
.fi-d{list-style:none;display:flex;gap:10px;padding:0;margin:0 0 10px}.fi-d li{flex:1;border:1.5px solid #CFDCD5;border-radius:10px;padding:8px 10px}.fi-d small{display:block;color:#5B6B65;font-size:12px}.fi-d b{font-size:17px}
.fi-u{margin:6px 0 14px;font-size:15px}.fi-q{display:flex;gap:18px;align-items:center;border-top:2px dashed #CFDCD5;padding-top:14px}.fi-qr{width:130px;height:130px;flex:none}.fi-qr svg{width:100%;height:100%}.fi-q p{margin:0;display:flex;flex-direction:column;gap:4px;font-size:14px}.fi-q b{font-size:18px}}
.cmp,.fpr{display:inline-flex;align-items:center;gap:8px;padding:12px 20px;border-radius:999px;border:2px solid var(--bosque);color:var(--bosque);font-weight:800;font-size:15px;text-decoration:none;background:#fff;transition:background .2s,color .2s,transform .2s}
.cmp svg,.fpr svg{width:18px;height:18px}
.cmp:hover,.fpr:hover{background:var(--bosque);color:#C5F249;transform:translateY(-2px)}
@media (max-width:1079px){.agv-w .cmp{flex:1;justify-content:center}.agv-w .agv{flex:2}.agv-w small{flex-basis:100%}}
.bio-f2{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:-4px 0 14px}
.bio-f2 select{font:inherit;font-size:14px;font-weight:600;padding:10px 34px 10px 14px;border-radius:999px;border:1.5px solid #CFDCD5;background:#fff;color:#0F2A22;cursor:pointer}
.bf-ck{display:inline-flex;cursor:pointer}.bf-ck input{position:absolute;opacity:0;pointer-events:none}
.bf-ck span{display:inline-flex;align-items:center;gap:6px;padding:10px 16px;border-radius:999px;border:1.5px solid #CFDCD5;background:#fff;font-weight:700;font-size:14px;transition:background .2s,color .2s,border-color .2s}
.bf-ck span:before{content:"";width:14px;height:14px;border-radius:4px;border:2px solid currentColor;box-sizing:border-box}
.bf-ck input:checked+span{background:var(--bosque);border-color:var(--bosque);color:#C5F249}
.bf-ck input:checked+span:before{background:#C5F249;border-color:#C5F249;box-shadow:inset 0 0 0 2px var(--bosque)}
.bf-ck input:focus-visible+span{outline:3px solid var(--naranja);outline-offset:2px}
.bf-lim{font:inherit;font-size:14px;font-weight:700;padding:10px 6px;border:0;background:none;color:var(--naranja2);text-decoration:underline;cursor:pointer}
@media (max-width:640px){.bio-f2 select{flex:1 1 45%;min-width:0}.bf-ck{flex:1 1 40%}.bf-ck span{width:100%;justify-content:center}.bf-lim{flex-basis:100%;text-align:center}.bf-cerca{flex:1 1 100%;justify-content:center}}
.vrec{margin:26px auto;max-width:1200px;padding:0 0 4px}
.vrec-h{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}
.vrec h2{display:flex;align-items:center;gap:10px;margin:0;font-size:22px;color:var(--bosque)}.vrec h2 em{font-style:normal;color:#5E9E1F}
.vrec h2 .ico{width:26px!important;height:26px!important;min-width:0!important;color:var(--bosque)}
.vrec-b{font:inherit;font-size:13px;font-weight:700;border:0;background:none;color:#6B7C75;text-decoration:underline;cursor:pointer}
.vrec-l{display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;padding:4px 2px 10px;scrollbar-width:thin}
.vrc{flex:0 0 220px;scroll-snap-align:start;display:flex;flex-direction:column;background:#fff;border-radius:18px;overflow:hidden;text-decoration:none;color:#0F2A22;box-shadow:0 6px 18px rgba(0,21,16,.08);border:1px solid #E3ECE7;transition:transform .2s,box-shadow .2s}
.vrc:hover{transform:translateY(-3px);box-shadow:0 12px 26px rgba(0,21,16,.14)}
.vrc-f{position:relative;aspect-ratio:4/3;background:radial-gradient(circle at 30% 20%,#1A6B51,#0B3B2C 72%);display:grid;place-items:center}
.vrc-f img{width:100%;height:100%;object-fit:cover}.vrc-f i{color:#C5F249;font-style:normal;font-weight:800;font-size:13px}
.vrc-o{position:absolute;left:8px;top:8px;padding:3px 10px;border-radius:999px;font-size:11px;font-weight:800;background:var(--naranja);color:#fff}.vrc-o.arriendo{background:var(--menta);color:var(--bosque)}
.vrc-t{display:flex;flex-direction:column;gap:2px;padding:10px 12px 12px}.vrc-t b{font-size:16px}.vrc-t span{font-size:13px;color:#3C4A44;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.vrc-t small{font-size:11px;font-weight:700;color:#5E9E1F}
.rec .vrec{margin:22px 0 0}
@media (max-width:640px){.vrec{margin:18px 16px}.vrc{flex-basis:170px}.vrec h2{font-size:19px}}
#fvb{position:fixed;left:18px;bottom:18px;z-index:1460;display:inline-flex;align-items:center;gap:8px;padding:11px 16px 11px 14px;border:0;border-radius:999px;background:#0B3B2C;color:#fff;font:inherit;font-weight:800;font-size:14px;cursor:pointer;box-shadow:0 12px 28px rgba(0,21,16,.32);transition:transform .25s}
#fvb[hidden]{display:none}#fvb:hover{transform:translateY(-2px)}
#fvb svg{width:20px;height:20px;fill:#E8794A}
#fvb b{min-width:22px;height:22px;padding:0 6px;border-radius:999px;background:#C5F249;color:#0B3B2C;display:grid;place-items:center;font-size:12px;box-sizing:border-box}
#fvb.pop{animation:fvb-pop .5s cubic-bezier(.3,1.6,.5,1)}@keyframes fvb-pop{40%{transform:scale(1.15)}}
@media (max-width:1079px){#fvb{left:auto;right:12px;bottom:calc(84px + env(safe-area-inset-bottom) * .55);padding:10px 13px}#fvb span{display:none}body.agv-on #fvb{bottom:156px}}
#fvd,#fvr{border:0;padding:0;border-radius:24px;width:min(520px,calc(100% - 24px));max-height:calc(100dvh - 40px);box-shadow:0 30px 80px rgba(0,21,16,.45)}
#fvd::backdrop,#fvr::backdrop{background:rgba(0,21,16,.6);backdrop-filter:blur(3px)}
.fvd-c{position:relative;padding:26px 22px 20px;background:#F7F5EE;color:#0F2A22}
.fvd-x{position:absolute;top:12px;right:14px;width:38px;height:38px;border-radius:50%;border:0;background:#0B3B2C;color:#C5F249;font-size:24px;line-height:1;cursor:pointer}
#fvd h2,#fvr h2{margin:0 0 4px;font-size:22px;color:#0B3B2C}.fvd-s{margin:0 0 14px;color:#4A5E57;font-size:14px}
.fvd-l[hidden]{display:none!important}
.fvd-l{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.fvd-l li{display:flex;align-items:center;gap:8px;background:#fff;border-radius:14px;border:1px solid #E3ECE7}
.fvd-l a{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px;padding:10px 12px;text-decoration:none;color:inherit}
.fvd-l a b{font-size:15px}.fvd-l a span{font-size:13px;color:#3C4A44;text-transform:none}.fvd-l a small{font-size:11px;font-weight:800;color:#5E9E1F}
.fvd-l li>button{flex:none;width:34px;height:34px;margin-right:8px;border-radius:50%;border:0;background:#F1EEE4;color:#7A4A2F;font-size:20px;cursor:pointer}
.fvd-wa{margin-top:16px;width:100%;display:flex;align-items:center;justify-content:center;gap:10px;padding:14px;border:0;border-radius:999px;background:#25D366;color:#fff;font:inherit;font-weight:800;font-size:16px;cursor:pointer;box-shadow:0 10px 24px rgba(37,211,102,.35)}
.fvd-wa svg{width:22px;height:22px;fill:#fff}
.fvd-b{display:block;margin:10px auto 0;border:0;background:none;font:inherit;font-size:13px;font-weight:700;color:#6B7C75;text-decoration:underline;cursor:pointer}
.faq{background:#F7F5EE}
.faq-in{display:grid;grid-template-columns:minmax(0,.8fr) minmax(0,1.4fr);gap:48px;align-items:start}
.faq-h{position:sticky;top:110px}
.faq-pill{display:inline-flex;align-items:center;gap:8px;padding:7px 14px;border-radius:999px;background:#C5F249;color:#0B3B2C;font-weight:800;font-size:14px}
.faq-pill .ico{width:18px!important;height:18px!important;min-width:0!important}
.faq-h h2{margin:16px 0 10px;font-size:clamp(30px,3.2vw,46px);line-height:1.05;color:#0B3B2C}.faq-h h2 em{font-style:normal;color:#5E9E1F}
.faq-h p{color:#4A5E57;font-size:17px;margin:0 0 20px}
.faq-wa.btn{background:#25D366;border-color:#25D366;color:#fff}
.faq-l{display:flex;flex-direction:column;gap:10px}
.faq details{background:#fff;border-radius:18px;border:1px solid #E3ECE7;box-shadow:0 4px 14px rgba(0,21,16,.05);transition:box-shadow .2s}
.faq details[open]{box-shadow:0 12px 28px rgba(0,21,16,.1);border-color:#C5F249}
.faq summary{list-style:none;cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:16px;padding:18px 20px;font-weight:800;font-size:17px;color:#0B3B2C}
.faq summary::-webkit-details-marker{display:none}
.faq summary i{flex:none;position:relative;width:30px;height:30px;border-radius:50%;background:#EEF6DA;transition:background .2s,transform .3s}
.faq summary i:before,.faq summary i:after{content:"";position:absolute;left:50%;top:50%;width:12px;height:2.5px;border-radius:2px;background:#0B3B2C;transform:translate(-50%,-50%)}
.faq summary i:after{transform:translate(-50%,-50%) rotate(90deg);transition:transform .3s}
.faq details[open] summary i{background:#C5F249;transform:rotate(180deg)}.faq details[open] summary i:after{transform:translate(-50%,-50%) rotate(0)}
.faq summary:hover{color:#1E7A3C}
.faq details p{margin:0;padding:0 20px 18px;color:#3C4A44;font-size:16px;line-height:1.55}
@media (max-width:900px){.faq-in{grid-template-columns:1fr;gap:24px}.faq-h{position:static}.faq summary{font-size:16px;padding:16px}}
.fvd-ct{display:block;width:100%;margin-top:12px;padding:12px;border-radius:999px;border:2px solid #0B3B2C;background:#fff;color:#0B3B2C;font:inherit;font-weight:800;font-size:15px;cursor:pointer}
.fvd-ct:hover{background:#0B3B2C;color:#C5F249}
#fvd.cmp-on{width:min(960px,calc(100% - 24px))}
.fvd-tw{overflow-x:auto;border-radius:14px;border:1px solid #E3ECE7;background:#fff}
.fvd-tw table{border-collapse:collapse;width:100%;min-width:420px;font-size:14px}
.fvd-tw th,.fvd-tw td{padding:10px 12px;text-align:left;border-bottom:1px solid #EEF2EF;vertical-align:top}
.fvd-tw thead th{background:#0B3B2C;color:#fff;font-size:13px}.fvd-tw thead th a{color:#fff;font-weight:800;text-decoration:none}.fvd-tw thead th small{display:block;color:#C5F249;font-size:11px;margin-top:2px}
.fvd-tw tbody th{color:#4A5E57;font-weight:700;white-space:nowrap;background:#F7F5EE}
.fvd-tw td{font-weight:700;color:#0F2A22}.fvd-tw .cs{color:#B4471A;font-weight:600}
.fvd-tw .mej{background:#C5F249;border-radius:999px;padding:2px 8px}
.fvd-tw tbody th:first-child,.fvd-tw thead th:first-child{position:sticky;left:0}
.ret{max-width:760px;margin:48px auto 24px;text-align:center}.ret h1{font-size:clamp(28px,3.4vw,42px);margin:6px 0 14px}.ret p{font-size:17px;line-height:1.55;color:#3d4a45}.ret-k{display:inline-block;background:var(--menta);color:var(--bosque)!important;font-weight:700;font-size:14px!important;padding:6px 14px;border-radius:99px}.ret-b{margin:22px 0}.ret-l a{font-weight:600}
section.ret{border-top:none!important}.alb{display:flex;align-items:center;gap:16px;margin:22px 0 4px;padding:18px 22px;border-radius:20px;background:linear-gradient(135deg,#0B3B2C,#14523F);color:#fff}.alb-i{flex:none;display:grid;place-items:center;width:48px;height:48px;border-radius:50%;background:rgba(156,251,215,.15);color:var(--menta)}.alb-i .ico{width:24px;height:24px}.alb p{margin:0;flex:1;display:flex;flex-direction:column;gap:3px;font-size:15px;color:#cfe3da}.alb p b{color:#fff;font-size:17px}.alb-b{flex:none;display:inline-flex;align-items:center;gap:8px;padding:12px 22px;border:0;border-radius:999px;background:var(--menta);color:var(--bosque);font:inherit;font-weight:800;font-size:15px;cursor:pointer;transition:transform .2s}.alb-b:hover{transform:translateY(-2px)}.alb-b .ico{width:18px;height:18px}@media (max-width:640px){.alb{flex-wrap:wrap;padding:16px}.alb-i{display:none}.alb-b{width:100%;justify-content:center}}.e404 h2{font-size:22px;margin:30px 0 12px}.e404-c{justify-content:center}.e404-c a{text-decoration:none;font-weight:600}.e404-c small{opacity:.6;font-weight:500}.e404 .ret-b{display:flex;gap:12px;justify-content:center;flex-wrap:wrap}@media (max-width:700px){.ret{margin-top:8px}}
.sim{margin:28px 0;padding:0!important;border-top:none!important}.sim-in{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr) minmax(0,.9fr);gap:24px;align-items:start;background:#fff;border-radius:24px;padding:26px;box-shadow:0 8px 24px rgba(0,21,16,.08)}
.sim-k{display:inline-flex;align-items:center;gap:6px;margin:0 0 8px;padding:4px 12px;border-radius:999px;background:#C5F249;color:#0B3B2C;font-weight:800;font-size:13px}.sim-k .ico{width:16px;height:16px}
.sim-h h2{margin:0 0 8px;font-size:24px}.sim-h p{margin:0;color:#4A5E57;font-size:14.5px}
.sim-f{display:grid;grid-template-columns:1fr 1fr;gap:12px}.sim-f label{display:flex;flex-direction:column;gap:5px;font-weight:700;font-size:13px}.sim-f small{font-weight:500;color:#6B7C75;font-size:12px}
.sim-f input,.sim-f select{font:inherit;font-size:16px;padding:11px 12px;border-radius:12px;border:1.5px solid #CFDCD5;background:#fff;color:#0F2A22;width:100%;box-sizing:border-box}
.sim-f input:focus,.sim-f select:focus{outline:none;border-color:#0B3B2C;box-shadow:0 0 0 3px rgba(197,242,73,.6)}
.sim-r{background:#0B3B2C;color:#fff;border-radius:18px;padding:18px;min-height:120px}.sim-m{margin:0;color:#CFE3DA}
.sim-c small,.sim-r li small{display:block;color:#9CFBD7;font-size:12.5px}.sim-c b{display:block;font-size:30px;line-height:1.1;margin:2px 0 12px}
.sim-r ul{list-style:none;margin:0;padding:12px 0 0;border-top:1px solid rgba(255,255,255,.15);display:grid;gap:8px}.sim-r li b{font-size:16px}
@media (max-width:1079px){.sim-in{grid-template-columns:1fr;padding:20px}}@media (max-width:480px){.sim-f{grid-template-columns:1fr}}
.par-s{margin:-6px 0 16px;color:#4A5E57}
.hor-t{position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:3000;display:flex;align-items:flex-start;gap:12px;width:min(440px,calc(100vw - 24px));background:#fff;color:#0B3B2C;border-radius:16px;padding:14px 12px 14px 16px;box-shadow:0 14px 36px rgba(0,21,16,.28);border:1px solid rgba(11,59,44,.1);animation:horin .25s ease-out}
.hor-t svg{width:22px;height:22px;flex:none;fill:none;stroke:#B9531E;stroke-width:2.2;stroke-linecap:round;margin-top:1px}
.hor-t div{display:flex;flex-direction:column;gap:3px;min-width:0;flex:1}.hor-t b{font-size:15px}.hor-t span{font-size:14px;line-height:1.4;color:#3D4F49}
.hor-t button{flex:none;background:none;border:0;font-size:22px;line-height:1;color:#3D4F49;cursor:pointer;padding:0 4px;min-width:32px;min-height:32px}
@keyframes horin{from{opacity:0;transform:translate(-50%,-10px)}to{opacity:1;transform:translate(-50%,0)}}
.cmp-cj{margin-top:4px;padding:10px 18px;font-size:14px}.cmp-cj small{font-weight:700;font-size:12px;opacity:.75;border-left:1.5px solid currentColor;padding-left:8px}
.m2c{display:flex;align-items:center;gap:16px;margin:14px 0 4px;padding:14px 18px;border-radius:18px;background:#F2F7F4;border:1.5px solid #D5E5DC}
.m2c-v{display:flex;flex-direction:column;flex:none;padding-right:16px;border-right:1.5px solid #D5E5DC}.m2c-v small{font-size:12px;color:#4A5E57;font-weight:700}.m2c-v b{font-size:18px;color:#0B3B2C;white-space:nowrap}
.m2c p{margin:0;font-size:14px;line-height:1.45;color:#2F443D}.m2c p small{display:block;color:#5B6B66;font-size:12px;margin-top:2px}
.m2c-bajo{background:#EEF9F1;border-color:#BFE3CB}.m2c-bajo p>b{color:#157A55}
@media (max-width:560px){.m2c{flex-direction:column;align-items:flex-start;gap:8px}.m2c-v{border-right:0;padding-right:0}}
.bf-rp{display:inline-flex;align-items:center;gap:8px;margin:0 0 12px;padding:9px 16px;border-radius:999px;background:#EEF9F1;border:1.5px solid #BFE3CB;color:#0B3B2C;font-weight:700;font-size:14px;text-decoration:none}.bf-rp .ico{width:18px!important;height:18px!important;min-width:0!important}.bf-rp b{background:#0B3B2C;color:#C5F249;border-radius:99px;padding:1px 8px;font-size:12px}.bf-rp:hover{background:#DDF3E4}
.bf-asb{display:flex;align-items:center;gap:8px;flex-wrap:wrap;width:100%;margin:0 0 12px;padding:12px 16px;border-radius:16px;background:#0B3B2C;border:0;color:#E8F5D9;font:inherit;font-size:14px;font-weight:600;text-align:left;cursor:pointer}.bf-asb b{color:#C5F249}.bf-asb .ico{width:18px!important;height:18px!important;min-width:0!important;color:#C5F249}.bf-asb:hover{background:#114D3A}
#resultados-asb{scroll-margin-top:110px}
.fv-st{font-style:normal;font-size:12px;font-weight:800;border-radius:8px;padding:2px 8px;align-self:flex-start;margin:2px 0}.fv-st.bajo{background:#E3F6EA;color:#157A55}.fv-st.sube{background:#F1EEE4;color:#5B4A2F}.fv-st.no{background:#FBE9E0;color:#9A3F14}
.fvd-l li.fv-no a b{text-decoration:line-through;text-decoration-thickness:1.5px;color:#5B6B66}
#fvb.fv-al::after{content:"";position:absolute;top:6px;right:6px;width:11px;height:11px;border-radius:50%;background:#E8794A;border:2px solid #fff}
#appi{position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:2900;display:flex;align-items:center;gap:10px;width:min(460px,calc(100vw - 20px));box-sizing:border-box;background:#fff;color:#0B3B2C;border-radius:18px;padding:10px 8px 10px 10px;box-shadow:0 14px 36px rgba(0,21,16,.3);border:1px solid rgba(11,59,44,.1);animation:horin .25s ease-out}
#appi img{border-radius:11px;flex:none}#appi span{display:flex;flex-direction:column;min-width:0;flex:1}#appi b{font-size:14px}#appi small{font-size:12px;color:#4A5E57;line-height:1.3}
.appi-ok{flex:none;border:0;border-radius:999px;background:#0B3B2C;color:#C5F249;font:inherit;font-weight:800;font-size:14px;padding:10px 14px;cursor:pointer}
.appi-x{flex:none;border:0;background:none;font-size:22px;line-height:1;color:#4A5E57;cursor:pointer;min-width:32px;min-height:32px}
article[data-pz]:empty{min-height:340px;background:linear-gradient(90deg,#EEF3F0,#F6F9F7,#EEF3F0);border-radius:22px}.ivl.lista article[data-pz]:empty{min-height:150px}
#fvr h2{padding-right:46px}.fvd-sh{display:flex;align-items:center;justify-content:center;gap:8px}.fvd-sh svg{width:18px;height:18px}.fvr-g:disabled{opacity:.8;cursor:default}
.inm-ant{display:flex;align-items:center;gap:8px;margin:-4px 0 14px;font-size:14px;color:#3D4F49}.inm-ant .ico{width:18px!important;height:18px!important;min-width:0!important;color:#157A55;flex:none}.ant-b{color:#157A55}
.faq-cj{border-radius:28px;padding:clamp(22px,3vw,40px)!important;margin:28px 0}.faq-cj .faq-h h2{font-size:clamp(26px,2.6vw,38px)}
a.chip[data-asb]{text-decoration:none}a.chip[data-asb] svg{width:17px;height:17px;color:#4E9A1C}
.ret-p{margin:4px 0 14px;color:#4A5E57}.ret-p b{color:#0B3B2C}
.bio-ch{display:flex;align-items:center;justify-content:flex-start;gap:10px;flex-wrap:wrap;margin:4px 2px 12px}.bio-ch .bio-conteo{margin:0 auto 0 0}
.bf-sh{display:inline-flex;align-items:center;gap:7px;padding:8px 14px;border-radius:999px;border:1.5px solid #0B3B2C;background:#fff;color:#0B3B2C;font:inherit;font-weight:700;font-size:14px;cursor:pointer}.bf-sh[hidden]{display:none}.bf-cerca{display:inline-flex;align-items:center;gap:7px;padding:10px 14px;border-radius:999px;border:1.5px solid #CFDCD5;background:#fff;color:#0F2A22;font:inherit;font-size:14px;font-weight:600;cursor:pointer}.bf-cerca .ico{width:17px!important;height:17px!important;min-width:0!important}.bf-cerca[aria-pressed=true]{background:#0B3B2C;border-color:#0B3B2C;color:#C5F249}.bf-cerca:disabled{opacity:.7;cursor:wait}#resultados-asb{scroll-margin-top:110px}.bf-al .ico,.bf-al2 .ico{color:#E87C48}.bio-sin .bf-al2{margin:8px 8px 8px 0}.bf-sh .ico{width:16px!important;height:16px!important;min-width:0!important}.bf-sh:hover{background:#F2FAE0}
.inv-bio .card[data-km]{position:relative}.inv-bio .card[data-km]::after{content:attr(data-km);position:absolute;top:16px;left:50%;transform:translateX(-50%);z-index:3;padding:5px 11px;border-radius:999px;background:rgba(0,21,16,.82);color:#C5F249;font-size:12.5px;font-weight:800;white-space:nowrap;pointer-events:none;backdrop-filter:blur(4px)}
.bio-mapa{margin:0 0 18px}.bio-mapa[hidden]{display:none}.bm-m{height:380px;border-radius:18px;overflow:hidden;border:1px solid #CFDCD5;background:#EEF3EF}.bm-n{margin:8px 2px 0;font-size:14px;color:#3D5249}.bm-n:empty{display:none}.leaflet-marker-icon.bm-pin{display:flex;box-sizing:border-box;line-height:1;align-items:center;justify-content:center;border-radius:50%;background:#0B3B2C;border:3px solid #fff;box-shadow:0 3px 10px rgba(0,21,16,.35);color:#C5F249;font:800 14px Inter,sans-serif;cursor:pointer}.bm-pin:hover,.bm-pin:focus{background:#E87C48;color:#fff}.bf-mapa .ico{width:16px!important;height:16px!important}@media (max-width:640px){.bm-m{height:320px}}
#fvd.sin-fv .fvd-s,#fvd.sin-fv .fvd-l,#fvd.sin-fv .fvd-wa,#fvd.sin-fv .fvd-sh,#fvd.sin-fv .fvd-b,#fvd.sin-fv .fvd-ct:not(.fvd-cc){display:none}#fvd.cc-on .fvd-s:not(.fvd-ccv .fvd-s),#fvd.cc-on .fvd-wa,#fvd.cc-on .fvd-sh,#fvd.cc-on .fvd-b,#fvd.cc-on .fvd-ct:not(.fvd-cc),#fvd.cc-on .fvd-bq,#fvd.cc-on .fvd-nv{display:none}.fvd-ccv td small{display:block;font-size:12px;color:#3D5249;font-weight:500}.cc-zc{margin:0;padding-left:16px;font-size:13px;text-align:left}.cc-ir{font-weight:700;color:#0B3B2C;white-space:nowrap}.fvd-bq{margin-top:18px}.fvd-bq h3{font-size:17px;margin:0 0 8px}.fvd-bq h3[hidden]{display:none}.fvd-bl{list-style:none;margin:0;padding:0;display:grid;gap:8px}.fvd-bl li{display:flex;align-items:center;gap:8px;border:1px solid #CFDCD5;border-radius:14px;padding:10px 8px 10px 14px}.fvd-bl a{flex:1;min-width:0;text-decoration:none;color:inherit;display:grid;gap:2px}.fvd-bl a b{font-size:15px}.fvd-bl a span{font-size:14px;color:#1A5F7A;font-weight:600}.fvd-bl button{border:0;background:none;font-size:22px;line-height:1;cursor:pointer;color:#3D5249;width:36px;height:36px;border-radius:50%}.fvd-bl button:hover{background:#EEF3EF}.bf-gs[aria-pressed=true]{background:#F2FAE0}
.nov-b{margin:0 0 12px;padding:10px 14px;border-radius:14px;background:#F2FAE0;border:1px solid #C5F249;color:#0B3B2C;font-weight:700;font-size:15px}.ivc.nov-c{position:relative;box-shadow:0 0 0 2px #C5F249}.ivc.nov-c .ivc-f{position:relative;display:block}.nov-t{position:absolute;bottom:10px;left:10px;z-index:3;background:#0B3B2C;color:#C5F249;font:800 12px Inter,sans-serif;padding:5px 9px;border-radius:999px;pointer-events:none}.fvd-nv{margin-top:18px}.fvd-nv h3{font-size:17px;margin:0 0 8px}.fvd-nv h3[hidden]{display:none}.pp-nv{margin:4px 0 6px;font-size:13px;font-weight:700;color:#0B3B2C;background:#F2FAE0;border-radius:10px;padding:5px 9px;display:inline-block}
@media (max-width:1079px){.fpr.eim{display:inline-flex!important}}.eim-d{border:0;border-radius:26px;padding:0;max-width:min(440px,94vw);width:100%;background:#F7F4EE}.eim-d::backdrop{background:rgba(0,21,16,.6)}.eim-c{position:relative;padding:22px 20px 20px}.eim-c h2{margin:0 50px 6px 0;font-size:22px}.eim-s{margin:0 0 12px;font-size:14px;color:#3D5249}.eim-v{display:flex;align-items:center;justify-content:center;min-height:200px;background:#0B3B2C;border-radius:18px;overflow:hidden;color:#CFE3D9;font-size:14px}.eim-v img{display:block;width:100%;height:auto;max-height:62vh;object-fit:contain}.eim-b{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}.eim-b>*{flex:1 1 45%;display:inline-flex;align-items:center;justify-content:center;padding:12px 14px;border-radius:999px;font:inherit;font-weight:700;font-size:15px;text-decoration:none;cursor:pointer}.eim-b [hidden]{display:none}.eim-sh{background:#0B3B2C;color:#C5F249;border:0}.eim-dl{background:#fff;color:#0B3B2C;border:1.5px solid #0B3B2C}.eim-x{position:absolute;top:14px;right:14px}
#fvd.pl-on .fvd-s:not(.fvd-plan .fvd-s),#fvd.pl-on .fvd-wa:not(.pl-wa),#fvd.pl-on .fvd-sh,#fvd.pl-on .fvd-b,#fvd.pl-on .fvd-ct:not(.fvd-pv){display:none}.fvd-plan .pl-yo{display:inline-flex;margin:0 0 10px;padding:8px 14px;border-radius:999px;border:1.5px solid #CFDCD5;background:#fff;font:inherit;font-size:14px;font-weight:700;cursor:pointer}.fvd-plan .pl-yo[aria-pressed=true]{background:#0B3B2C;color:#C5F249;border-color:#0B3B2C}.pl-m{height:230px;border-radius:16px;overflow:hidden;margin:0 0 10px;background:#EEF3EF}.pl-l{list-style:none;margin:0;padding:0;display:grid;gap:8px}.pl-l li{display:flex;gap:10px;align-items:flex-start;background:#fff;border:1px solid #CFDCD5;border-radius:14px;padding:10px 12px}.pl-n{flex:none;width:30px;height:30px;border-radius:50%;background:#0B3B2C;color:#C5F249;display:flex;align-items:center;justify-content:center;font-weight:800}.pl-l a{color:inherit;text-decoration:none}.pl-l small{display:block;color:#1A5F7A;font-weight:700;font-size:13px}.pl-l span:not(.pl-n){display:block;font-size:13px;color:#3D5249;margin-top:2px}.pl-sin{font-size:13px;color:#3D5249}.pl-gm{display:block;text-align:center;margin:10px 0 4px;font-weight:700;color:#0B3B2C}
.ic-pr .ppr{display:flex;align-items:center;gap:6px;margin-top:8px;padding:7px 12px;border-radius:999px;background:#E9F8EE;color:#0B6B3A;font-size:13px;font-weight:700;text-decoration:none;width:max-content}
.ic-pr .ppr svg{width:16px;height:16px}
.ic-pr .ppr:hover{background:#D6F1DF}
.bf-lf{margin:10px 0 4px;padding:14px;border:1.5px solid #CFDCD5;border-radius:16px;background:#F8FAF9}.bf-lf[hidden],.bf-ls[hidden]{display:none}
.bf-lf label{display:block;font-weight:700;font-size:14px;margin-bottom:8px;color:#0F2A22}.bf-lf div{display:flex;gap:8px;flex-wrap:wrap}
.bf-lf input{flex:1 1 220px;min-width:0;padding:10px 12px;border:1.5px solid #CFDCD5;border-radius:12px;font:inherit;font-size:15px}
.bf-lf button{padding:10px 16px;border-radius:999px;border:1.5px solid #0B3B2C;background:#0B3B2C;color:#fff;font:inherit;font-weight:700;cursor:pointer}.bf-lf .bf-lx{background:#fff;color:#0B3B2C}
.bf-lf small{display:block;color:#4A5C55;font-size:12.5px}.bf-lm{margin:6px 0 2px;font-size:13.5px;color:#B4471A;min-height:1em}
.bf-ls{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin:8px 0;font-size:14px;color:#0F2A22}.bf-ls button{border:0;background:none;padding:0;color:#0B6B3A;font:inherit;font-weight:700;text-decoration:underline;cursor:pointer}
.fv-st.bq-n{background:#E4F7D0;color:#1F5A14}
.fv-box figure{overflow:hidden;width:min(1100px,92vw)}.fv-box img{width:100%;object-fit:contain;user-select:none;-webkit-user-select:none;will-change:transform}.fv-nav[hidden]{display:none}
@media (max-width:640px){.fv-nav{top:auto;bottom:28px;margin-top:0;width:48px;height:48px}.fv-nav.izq{left:calc(50% - 64px)}.fv-nav.der{right:calc(50% - 64px)}}
.fv-zh{display:block;color:#A9C4B9;font-size:12.5px;margin-top:4px}@media (hover:hover) and (pointer:fine){.fv-zh{font-size:0}.fv-zh::after{content:"Doble clic o rueda del mouse para ampliar";font-size:12.5px}}
.cg-m img,.inm-f img{cursor:zoom-in}
/* accesibilidad: contraste mínimo 4.5:1 en textos sobre naranja y verde */
.btn.nar,.badge.venta,.ofc-b:not(.arriendo),.mas-of,.ed2c .mas-of,.fv-tag,.ot-b:not(.arriendo),.pill.nar,.agv,.ot-v:hover,#ofertas .ofc-b.venta{background:#B9531E!important;border-color:#B9531E}
.ot-b.arriendo{background:#157A55!important}.ot-w{background:#178046!important}.mi .badge.arriendo{background:#157A55!important}
.card.inm .btn.det,.ot-v,.ic .ic-op,.rg em{color:#B9531E!important}
.cj-tabs>*:hover{color:#157A55}
.leaflet-control-attribution a{color:#1A5F7A!important;text-decoration:underline!important}
.leaflet-control-attribution{opacity:1!important}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
"""

ICONOS = {
    "cama": '<path d="M3 18V7M3 13h18v5M21 13a3 3 0 0 0-3-3h-7v3M7 11.5a1.5 1.5 0 1 0 0-.01"/>',
    "bano": '<path d="M4 12h16v3a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4zM6 12V6a2 2 0 0 1 4 0M7 19l-1 2M17 19l1 2"/>',
    "area": '<path d="M4 4h16v16H4zM4 9h5M15 4v5M9 20v-6h11"/>',
    "casa": '<path d="M3 11l9-7 9 7M5 10v10h14V10M10 20v-5h4v5"/>',
    "edificio": '<path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/>',
    "qr": '<path d="M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h-3zM20 14v.01M14 20h.01M17 20h4v-3"/>',
    "chat": '<path d="M3 21l1.7-5A8.5 8.5 0 1 1 8 19.3L3 21z"/><path d="M9 10h.01M12 10h.01M15 10h.01"/>',
    "calendario": '<path d="M4 6h16v14H4zM4 10h16M8 3v5M16 3v5M9 15l2 2 4-4"/>',
    "personas": '<circle cx="9" cy="8" r="3.2"/><path d="M3 20a6 6 0 0 1 12 0"/><circle cx="17" cy="9" r="2.6"/><path d="M16 14.2a5 5 0 0 1 5.5 5.8"/>',
    "pin": '<path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/>',
    "lupa": '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
    "llave": '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3M15 8l2 2"/>',
    "monedas": '<ellipse cx="9" cy="7" rx="6" ry="3"/><path d="M3 7v4c0 1.7 2.7 3 6 3s6-1.3 6-3V7M3 11v4c0 1.7 2.7 3 6 3 1 0 2-.1 2.8-.4"/><ellipse cx="17" cy="15" rx="4" ry="2"/><path d="M13 15v3c0 1.1 1.8 2 4 2s4-.9 4-2v-3"/>',
    "manos": '<path d="M2 12l4-4 4 2 4-4 4 2 4 4M6 8v6l4 4 2-2M18 10l-4 4-2-2"/>',
    "maletin": '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 13h18"/>',
    "objetivo": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    "campana": '<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0"/>',
    "camara": '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
    "imgvideo": '<rect x="3" y="4" width="13" height="11" rx="2"/><circle cx="7.5" cy="8" r="1.5"/><path d="M3 13l4-3 4 3"/><circle cx="16.5" cy="16" r="5"/><path d="M15.2 13.8l3.5 2.2-3.5 2.2z"/>',
    "expandir": '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
    "piscina": '<path d="M2 18c2 0 2-1.5 4-1.5S8 18 10 18s2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5M2 14c2 0 2-1.5 4-1.5S8 14 10 14s2-1.5 4-1.5 2 1.5 4 1.5 2-1.5 4-1.5M8 12V5a2 2 0 0 1 4 0M16 12V5a2 2 0 0 0-4 0M8 8h8"/>',
    "pesa": '<path d="M6 7v10M3 9v6M18 7v10M21 9v6M6 12h12"/>',
    "juegos": '<path d="M4 20V8l4-4 4 4v12M12 12l8 8M15 9h5v4"/>',
    "parrilla": '<path d="M5 9h14a7 7 0 0 1-14 0zM9 16l-2 5M15 16l2 5M9 5c0-1 1-1 1-2M12 5c0-1 1-1 1-2M15 5c0-1 1-1 1-2"/>',
    "carro": '<path d="M5 16V11l2-5h10l2 5v5zM5 16v2M19 16v2M3 11h18"/><circle cx="8" cy="13.5" r="1"/><circle cx="16" cy="13.5" r="1"/>',
    "hoja": '<path d="M5 19c0-8 6-14 15-14 0 9-6 15-14 15M5 19l7-7"/>',
    "flecha2": '<path d="M3 11l18-8-8 18-2-8z"/>',
    "externo": '<path d="M14 4h6v6M20 4l-9 9M18 14v6H4V6h6"/>',
    "carrito": '<path d="M3 4h2l2.5 11h11L21 7H6.5"/><circle cx="9" cy="19" r="1.5"/><circle cx="17" cy="19" r="1.5"/>',
    "cruz": '<path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z"/>',
    "bus": '<path d="M5 17V6a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v11zM5 11h14M7 20v-3M17 20v-3"/><circle cx="8" cy="14" r="1"/><circle cx="16" cy="14" r="1"/>',
    "arbol": '<path d="M12 21v-6M7 15h10l-5-12z"/>',
    "historial": '<path d="M3 12a9 9 0 1 0 3-6.7M3 4v5h5M12 7v5l3 2"/>',
    "insignia": '<circle cx="12" cy="9" r="6"/><path d="M9.5 9l1.8 1.8L14.8 7.3"/><path d="M8.5 14.2 7 21l5-2.6 5 2.6-1.5-6.8"/>',
    "lupareloj": '<circle cx="10.5" cy="10.5" r="7"/><path d="M21 21l-5.5-5.5M10.5 7v3.5l2.5 1.5"/>',
    "arena": '<path d="M6 3h12M6 21h12M7 3c0 5 10 5 10 9s-10 4-10 9M17 3c0 5-10 5-10 9s10 4 10 9"/>',
    "imagen": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.8"/><path d="M21 16l-5-5-6 6-3-3-4 4"/>',
    "persona": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "info": '<circle cx="12" cy="12" r="9.5"/><path d="M12 11v6M12 7.5v.5"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "play": '<circle cx="12" cy="12" r="9.5"/><path d="M10 8.5l5.5 3.5-5.5 3.5z"/>',
    "listado": '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1.3"/><circle cx="4.5" cy="12" r="1.3"/><circle cx="4.5" cy="18" r="1.3"/>',
    "reloj": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "birrete": '<path d="M2 9l10-5 10 5-10 5zM6 11v5c3 2 9 2 12 0v-5M22 9v6"/>',
    "corazon": '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/>',
    "flecha": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "chevron": '<path d="M6 9l6 6 6-6"/>',
    "derecha": '<path d="M9 6l6 6-6 6"/>',
    "grafica": '<path d="M4 20v-5h3v5zM10.5 20v-8h3v8zM17 20V9h3v11M4 11l6-5 4 3 6-6M16 3h4v4"/>',
    "megafono": '<path d="M3 10v4h3l8 5V5L6 10zM18 9a4 4 0 0 1 0 6M20.5 6.5a8 8 0 0 1 0 11"/>',
    "escudo": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/>',
    "etiqueta": '<path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1.5"/>',
    "mapa": '<path d="M9 4L3 6v14l6-2 6 2 6-2V4l-6 2zM9 4v14M15 6v14"/>',
    "capas": '<path d="M12 3l9 5-9 5-9-5zM3 13l9 5 9-5"/>',
    "estrella": '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>',
    "portatil": '<path d="M4 6h16v10H4zM2 19h20"/>',
    "tarjeta": '<path d="M3 6h18v12H3zM3 10h18M7 15h3"/>',
}


def vp_svg(nombre, clase):
    """Edificios de la sección Verificación en línea (para animar ventanas y árboles)."""
    with open(os.path.join(RAIZ, "img", nombre + ".svg"), encoding="utf-8") as fh:
        t = fh.read().strip()
    t = t.replace("<svg ", f'<svg class="{clase} vp-ed" aria-hidden="true" focusable="false" ', 1)
    t = t.replace('fill="#F4F1E8" opacity=".92"', 'class="vw" fill="#F4F1E8" opacity=".92"')
    return t.replace("<circle ", '<circle class="vt" ')


def icono(nombre, clase=""):
    assert nombre in ICONOS, nombre
    cl = f"ico i {clase}".strip()
    return f'<svg class="{cl}" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-{nombre}"/></svg>'


WA_PATH = '<path d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm5.3 14.1c-.2.6-1.3 1.2-1.8 1.2-.5.1-1 .2-3.3-.7-2.8-1.1-4.6-4-4.7-4.2-.1-.2-1.1-1.5-1.1-2.9s.7-2 1-2.3c.2-.3.5-.3.7-.3h.5c.2 0 .4 0 .6.5l.8 2c.1.2.1.4 0 .5l-.3.5-.4.4c-.1.1-.3.3-.1.6.2.3.8 1.3 1.6 2.1 1.1 1 2.1 1.3 2.4 1.4.3.1.5.1.6-.1l.9-1c.2-.3.4-.2.6-.1l1.9.9c.3.1.5.2.5.3.1.2.1.7-.1 1.2z"/>'
WA_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-wa"/></svg>'


def ga_head():
    """Etiqueta de Google. Acepta un ID de GA4 (G-...) o una etiqueta de Google nueva (GTM-... / GT-...)."""
    gid = S.get("ga4_id")
    base = "window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments)}"
    if not gid:
        return f"<script>{base}</script>"
    if gid.startswith("GTM-"):
        return (f'<script async src="https://www.googletagmanager.com/gtm.js?id={e(gid)}"></script>'
                f"<script>{base}gtag('js',new Date());</script>")
    return (f'<script async src="https://www.googletagmanager.com/gtag/js?id={e(gid)}"></script>'
            f"<script>{base}gtag('js',new Date());gtag('config','{e(gid)}');</script>")


def t70(*cands):
    """Primer título de la lista que cabe en 70 caracteres (lo que Google muestra); si ninguno cabe, el último."""
    for t in cands:
        if len(t) <= 70:
            return t
    return cands[-1]


def meta_head(titulo, desc, ruta, og_img, og_tipo="website", robots="index,follow"):
    canon = url_abs(ruta)
    img = url_abs(og_img if og_img.startswith("/") else "/" + og_img)
    v = S.get("google_site_verification")
    return "\n".join(x for x in [
        f"<title>{e(titulo)}</title>",
        f'<meta name="description" content="{e(desc)}">',
        f'<meta name="robots" content="{robots}">',
        f'<link rel="canonical" href="{canon}">',
        f'<meta name="google-site-verification" content="{e(v)}">' if v else "",
        f'<meta property="og:type" content="{og_tipo}">',
        '<meta property="og:locale" content="es_CO">',
        f'<meta property="og:site_name" content="{e(S["marca"])}">',
        f'<meta property="og:title" content="{e(titulo)}">',
        f'<meta property="og:description" content="{e(desc)}">',
        f'<meta property="og:url" content="{canon}">',
        f'<meta property="og:image" content="{img}">',
        '<meta name="twitter:card" content="summary_large_image">',
    ] if x)


# JS común: arma el mensaje de WhatsApp según ?fuente= y registra el clic en GA4.
def festivos_co():
    """Festivos de Colombia (Ley 51 de 1983) de este año y el siguiente, para el aviso de horario."""
    def pascua(y):
        a = y % 19; b, c = divmod(y, 100); d, e2 = divmod(b, 4); f = (b + 8) // 25; g = (b - f + 1) // 3
        h = (19 * a + b - d - g + 15) % 30; i, k = divmod(c, 4); l = (32 + 2 * e2 + 2 * i - h - k) % 7
        m = (a + 11 * h + 22 * l) // 451; mes = (h + l - 7 * m + 114) // 31; dia = (h + l - 7 * m + 114) % 31 + 1
        return datetime.date(y, mes, dia)
    def lunes(dd):
        return dd + datetime.timedelta(days=(7 - dd.weekday()) % 7)
    out = []
    hoy = datetime.date.today()
    for y in (hoy.year, hoy.year + 1):
        D = datetime.date
        fijos = [D(y, 1, 1), D(y, 5, 1), D(y, 7, 20), D(y, 8, 7), D(y, 12, 8), D(y, 12, 25)]
        mov = [lunes(D(y, mm, dd)) for mm, dd in ((1, 6), (3, 19), (6, 29), (8, 15), (10, 12), (11, 1), (11, 11))]
        p = pascua(y); td = datetime.timedelta
        sem = [p - td(days=3), p - td(days=2), p + td(days=43), p + td(days=64), p + td(days=71)]
        out += [x.isoformat() for x in fijos + mov + sem]
    return sorted(set(out))


FAV_JSON = json.dumps({i["codigo"]: int(i["precio"]) if i.get("precio") else 0 for _c, i in todos_inm}, ensure_ascii=False, separators=(",", ":"))
FAV_V = hashlib.md5(FAV_JSON.encode()).hexdigest()[:8]
escribir("datos/fav.json", FAV_JSON)
BQ_JSON = json.dumps([[i["operacion"], i["tipo"], c["ciudad_slug"], c["zona_slug"], c["slug"], int(i["precio"]) if i.get("precio") else 0, int(i.get("habitaciones") or 0), 1 if (i.get("fotos_ok") or c.get("fotos_ok")) else 0, 1 if i.get("bajo") else 0, i["codigo"]] for c, i in todos_inm], ensure_ascii=False, separators=(",", ":"))
BQ_V = hashlib.md5(BQ_JSON.encode()).hexdigest()[:8]
escribir("datos/busq.json", BQ_JSON)
NC_JSON = json.dumps({c["slug"]: [c["corto"], c["url"], [i["codigo"] for i in c["inmuebles"]], c.get("lat"), c.get("lng")] for c in conjuntos if c["inmuebles"]}, ensure_ascii=False, separators=(",", ":"))
NC_V = hashlib.md5(NC_JSON.encode()).hexdigest()[:8]
escribir("datos/novconj.json", NC_JSON)


def _cc_rg(L):
    pr = [int(i["precio"]) for i in L if i.get("precio")]
    return [min(pr), max(pr), len(pr)] if pr else None


CC_JSON = json.dumps({c["slug"]: [c["corto"], c["url"], c["ciudad"], c.get("barrio") or "",
                                  sum(1 for i in c["inmuebles"] if i["operacion"] == "arriendo"), sum(1 for i in c["inmuebles"] if i["operacion"] == "venta"),
                                  _cc_rg([i for i in c["inmuebles"] if i["operacion"] == "arriendo"]), _cc_rg([i for i in c["inmuebles"] if i["operacion"] == "venta"]),
                                  ([min(m), max(m)] if (m := [float(i["m2"]) for i in c["inmuebles"] if i.get("m2")]) else None),
                                  c.get("zonas_comunes") or []] for c in conjuntos}, ensure_ascii=False, separators=(",", ":"))
CC_V = hashlib.md5(CC_JSON.encode()).hexdigest()[:8]
escribir("datos/cmpconj.json", CC_JSON)
_ASB_C = sorted({(c["ciudad_slug"], c["ciudad"]) for c, _i in todos_inm}, key=lambda x: x[1])
_ASB_IX = {k: n for n, (k, _t) in enumerate(_ASB_C)}
_ASB_Z = sorted({(c["zona_slug"], c["zona"]) for c, _i in todos_inm if c["zona_slug"]}, key=lambda x: slug(x[1]))
_ASB_ZX = {k: n for n, (k, _t) in enumerate(_ASB_Z)}
ASB_JSON = json.dumps({"c": [list(x) for x in _ASB_C], "z": [list(x) for x in _ASB_Z],
                       "i": [[1 if i["operacion"] == "arriendo" else 0, _ASB_IX[c["ciudad_slug"]], int(i["precio"]) if i.get("precio") else 0,
                              _ASB_ZX.get(c["zona_slug"], -1)] for c, i in todos_inm]},
                      ensure_ascii=False, separators=(",", ":"))
ASB_V = hashlib.md5(ASB_JSON.encode()).hexdigest()[:8]
escribir("datos/asb.json", ASB_JSON)


JS = """<script>
(function(){
var F=%s,D=%s;
var f=(new URLSearchParams(location.search).get('fuente')||'').toLowerCase();
var o=F[f]||D,N='%s';
window.petraWA=function(r){(r||document).querySelectorAll('a[data-wa]').forEach(function(a){
  if(a.dataset.listo)return;a.dataset.listo=1;
  var m=a.getAttribute('data-wa').replace('{origen}',o);
  a.href='https://wa.me/'+(a.dataset.num||N)+'?text='+encodeURIComponent(m);
  a.addEventListener('click',function(){
    gtag('event','whatsapp_click',{conjunto:a.dataset.conjunto||'',inmueble:a.dataset.inmueble||'',operacion:a.dataset.op||'',tipo_pagina:document.body.dataset.pagina||'',fuente:f||'web',transport_type:'beacon'});
    if(a.dataset.ev)gtag('event',a.dataset.ev,{conjunto:a.dataset.conjunto||'',inmueble:a.dataset.inmueble||'',operacion:a.dataset.op||'',tipo_pagina:document.body.dataset.pagina||'',transport_type:'beacon'});
  });
})};petraWA();
(function(){var b=document.getElementById('hmb'),m=document.getElementById('menu-m');if(!b||!m)return;function t(o){m.hidden=!o;b.setAttribute('aria-expanded',o);b.setAttribute('aria-label',o?'Cerrar menú':'Abrir menú');if(o)m.style.top=b.closest('.nav').offsetHeight+'px'}
 b.addEventListener('click',function(){t(m.hidden)});m.addEventListener('click',function(e){if(e.target.closest('a'))t(false)});document.addEventListener('keydown',function(e){if(e.key=='Escape')t(false)})})();
(function(){var D=document.querySelector('.dd');if(D){var b=D.querySelector('.dd-b');function t(o){D.classList.toggle('open',o);b.setAttribute('aria-expanded',o)}b.addEventListener('click',function(){t(!D.classList.contains('open'))});document.addEventListener('click',function(e){if(!D.contains(e.target))t(false)});document.addEventListener('keydown',function(e){if(e.key=='Escape'){t(false);D.querySelectorAll('a').forEach(function(a){a.blur()})}});D.querySelectorAll('.mm a').forEach(function(a){a.addEventListener('click',function(){t(false)})});var LI=[].slice.call(D.querySelectorAll('.mm-l li')),PP=[].slice.call(D.querySelectorAll('.mm-p'));function sel(k){LI.forEach(function(l){l.classList.toggle('on',l.dataset.k==k)});PP.forEach(function(x){x.classList.toggle('on',x.dataset.k==k)})}LI.forEach(function(l){l.addEventListener('mouseenter',function(){sel(l.dataset.k)});l.addEventListener('focusin',function(){sel(l.dataset.k)})});D.addEventListener('mouseleave',function(){sel('todos')})}
 var fb=document.getElementById('hn-fav');document.querySelectorAll('.hi[data-hi]').forEach(function(a){a.addEventListener('click',function(e){var bi=document.getElementById('btop-in');if(a.dataset.hi=='bus'&&bi){e.preventDefault();scrollTo({top:0,behavior:'smooth'});bi.focus()}if(a.dataset.hi=='fav'&&fb){e.preventDefault();scrollTo({top:0,behavior:'smooth'});fb.click()}})});
 if(fb&&/[?&]fav=1/.test(location.search))setTimeout(function(){fb.click()},600)})();
(function(){var N=document.querySelector('.top>.wrap.nav'),L=document.querySelector('.top .links');if(!N||!L||!matchMedia('(min-width:1080px) and (hover:hover)').matches)return;
 N.addEventListener('pointermove',function(e){var r=N.getBoundingClientRect();N.style.setProperty('--mx',(e.clientX-r.left)+'px');N.style.setProperty('--my',(e.clientY-r.top)+'px')});
 N.addEventListener('pointerleave',function(){N.style.setProperty('--mx','-500px')});
 var P=document.createElement('span');P.className='lk-pill';P.setAttribute('aria-hidden','true');L.insertBefore(P,L.firstChild);
 function ir(a){var r=a.getBoundingClientRect(),q=L.getBoundingClientRect();P.style.left=(r.left-q.left)+'px';P.style.width=r.width+'px';L.classList.add('pv')}
 [].forEach.call(L.querySelectorAll(':scope>a,:scope>.dd>.dd-a'),function(a){a.addEventListener('mouseenter',function(){if(a.classList.contains('act'))L.classList.remove('pv');else ir(a)});a.addEventListener('focus',function(){ir(a)})});
 L.addEventListener('mouseleave',function(){L.classList.remove('pv')})})();
(function(){var T=document.getElementById('tabbar');if(!T)return;var A=[].slice.call(T.querySelectorAll('a')),pg=location.pathname;function act(k){A.forEach(function(a){a.classList.toggle('act',a.dataset.t==k)})}
 if(pg.indexOf('/conjuntos')==0||pg.indexOf('/barrios')==0||pg.indexOf('/ciudades')==0){act('conj');return}if(pg.indexOf('/inmobiliaria')==0){act('inm');return}if(pg!='/'&&pg!='/index.html'){act('');return}
 var B=document.body,ids=['como-funciona','propietarios','agentes','preguntas'],S=ids.map(function(i){return document.getElementById(i)}).filter(Boolean),mov=function(){return innerWidth<1080};B.classList.add('app');
 function vista(id){var el=ids.indexOf(id)>-1&&document.getElementById(id);S.forEach(function(s){s.classList.toggle('sver',s==el)});B.classList.toggle('v-sec',!!el);B.classList.remove('hdr-oc','mapa-ac');scrollTo(0,0);act(el?id:'mapa');if(!el&&window.petraM)setTimeout(function(){petraM.invalidateSize()},60)}
 function spy(){if(mov())return;var y=scrollY+innerHeight*.45,k='mapa';S.forEach(function(s){if(s.offsetTop<=y)k=s.id});act(k)}addEventListener('scroll',spy,{passive:true});
 var h0=location.hash.slice(1);if(mov()&&ids.indexOf(h0)>-1)vista(h0);else if(mov())act('mapa');else spy();
 A.concat([].slice.call(document.querySelectorAll('.pie a[href^="/#"]'))).forEach(function(a){var h=a.getAttribute('href');if(h.indexOf('/#')!=0)return;a.addEventListener('click',function(ev){var id=h.slice(2),el=document.getElementById(id);if(!el)return;ev.preventDefault();if(mov())vista(id);else if(id=='buscar')scrollTo({top:0,behavior:'smooth'});else scrollTo({top:el.getBoundingClientRect().top+scrollY-8,behavior:'smooth'});history.replaceState(null,'',id=='buscar'?'/':'#'+id)})})})();
window.petraVisto=function(sl){if(!sl)return;try{var V=JSON.parse(localStorage.getItem('petra_vistos')||'[]').filter(function(x){return x!=sl});V.unshift(sl);localStorage.setItem('petra_vistos',JSON.stringify(V.slice(0,12)))}catch(e){}};
(function(){var v=document.getElementById('visto');v&&petraVisto(v.dataset.conj);
 if(v&&v.dataset.inm)try{var o=JSON.parse(v.dataset.inm),L=JSON.parse(localStorage.getItem('petra_vistos_inm')||'[]').filter(function(x){return x&&x.c!=o.c});L.unshift(o);localStorage.setItem('petra_vistos_inm',JSON.stringify(L.slice(0,10)))}catch(e){}
 var R=document.querySelectorAll('.vrec');if(!R.length)return;var L=[];try{L=JSON.parse(localStorage.getItem('petra_vistos_inm')||'[]')}catch(e){}
 function E(t){return String(t==null?'':t).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
 R.forEach(function(r){var X=L.filter(function(x){return x&&x.u&&x.c!=r.dataset.excl});if(!X.length)return;
  r.querySelector('.vrec-l').innerHTML=X.map(function(x){return '<a class="vrc" href="'+E(x.u)+'"><span class="vrc-f">'+(x.f?'<img src="'+E(x.f)+'" alt="" loading="lazy">':'<i>Fotos pronto</i>')+'<b class="vrc-o '+E(x.o)+'">'+E(x.o=='venta'?'Venta':'Arriendo')+'</b></span><span class="vrc-t"><b>'+E(x.p||'Precio: consultar')+'</b><span>'+E(x.t)+'</span><small>'+E(x.c)+'</small></span></a>'}).join('');
  r.hidden=false;var b=r.querySelector('.vrec-b');b&&b.addEventListener('click',function(){try{localStorage.removeItem('petra_vistos_inm')}catch(e){}r.hidden=true})})})();
(function(){var L=[].slice.call(document.querySelectorAll('.links a')),pg=document.body.dataset.pagina,mapa={bio:'portafolio',inmueble:'portafolio',edificio:'edificios',conjuntos:'edificios',barrio:'edificios',ciudad:'edificios'};var ULT='';function act(k){L.forEach(function(a){a.classList.toggle('act',a.dataset.s==k)});if(k==ULT)return;ULT=k;var a=L.filter(function(x){return x.dataset.s==k})[0],n=a&&a.parentNode;if(n&&n.scrollWidth>n.clientWidth)n.scrollTo({left:Math.max(0,a.offsetLeft-n.offsetLeft-16),behavior:'smooth'})}
if(pg!='inicio'){act(mapa[pg]||'');return}var S=L.map(function(a){return document.getElementById(a.dataset.s)}).filter(Boolean);function spy(){var y=scrollY+120,k='buscar';S.forEach(function(s){if(s.offsetTop<=y)k=s.id});act(k)}addEventListener('scroll',spy,{passive:true});spy()})();
window.petraBQ=function(){try{return JSON.parse(localStorage.getItem('petra_busq')||'[]')}catch(e){return []}};
var FV=[];try{FV=JSON.parse(localStorage.getItem('petra_favs')||'[]')}catch(e){}
var FD={};try{FD=JSON.parse(localStorage.getItem('petra_favs_d')||'{}')}catch(e){}
function favDatos(b,k){var d=b.dataset;return {u:d.u||'',t:d.t||'',p:d.p||'',cj:d.cj||'',m2:d.m2||'',h:d.hab||'',b:d.ba||'',pr:d.pr||'',op:d.op||''}}
function favGuardar(){try{localStorage.setItem('petra_favs',JSON.stringify(FV));localStorage.setItem('petra_favs_d',JSON.stringify(FD))}catch(e){}window.petraFavPinta&&petraFavPinta()}
window.petraFavBind=function(r){(r||document).querySelectorAll('.fav[data-cod]:not([data-fb])').forEach(function(b){b.dataset.fb=1;var k=b.dataset.cod;b.setAttribute('aria-pressed',FV.indexOf(k)>-1);b.addEventListener('click',function(){var i=FV.indexOf(k);if(i>-1){FV.splice(i,1);delete FD[k]}else{FV.push(k);FD[k]=favDatos(b,k)}b.setAttribute('aria-pressed',i<0);favGuardar();if(i<0){var x=document.getElementById('fvb');if(x){x.classList.remove('pop');void x.offsetWidth;x.classList.add('pop')}}})})};petraFavBind();
(function(){var B=document.createElement('button');B.type='button';B.id='fvb';B.hidden=true;B.setAttribute('aria-haspopup','dialog');
 B.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.5s-8-4.9-8-10.6A4.6 4.6 0 0 1 12 7a4.6 4.6 0 0 1 8 2.9c0 5.7-8 10.6-8 10.6z"/></svg><span>Mis favoritos</span><b></b>';document.body.appendChild(B);
 var D=document.createElement('dialog');D.id='fvd';D.setAttribute('aria-labelledby','fvd-t');
 D.innerHTML='<div class="fvd-c"><button type="button" class="fvd-x" aria-label="Cerrar">×</button><h2 id="fvd-t">Mis inmuebles favoritos</h2><p class="fvd-s">Envíalos en un solo mensaje y te ayudamos a agendar las visitas.</p><ol class="fvd-l"></ol><div class="fvd-cmp" hidden></div><button type="button" class="fvd-ct" hidden>Comparar lado a lado</button><div class="fvd-plan" hidden></div><button type="button" class="fvd-ct fvd-pv" hidden>Planear visitas</button><div class="fvd-ccv" hidden></div><button type="button" class="fvd-ct fvd-cc" hidden>Comparar mis conjuntos favoritos</button><button type="button" class="fvd-wa"></button><button type="button" class="fvd-ct fvd-sh"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg>Compartir esta lista</button><button type="button" class="fvd-b">Borrar todos</button><div class="fvd-bq" hidden><h3>Mis búsquedas guardadas</h3><ol class="fvd-bl"></ol></div><div class="fvd-nv" hidden><h3>Novedades en tus conjuntos favoritos</h3><ol class="fvd-bl fvd-nl"></ol></div></div>';document.body.appendChild(D);
 var L=D.querySelector('.fvd-l'),ST={},STV=0;function $m(n){return '$'+(+n).toLocaleString('es-CO')}
 function estado(k){var d=FD[k]||{};if(!STV)return '';if(!(k in ST))return 'no';var c=+ST[k],a=+d.pr;if(c>0&&a>0&&c<a)return 'bajo';if(c>0&&a>0&&c>a)return 'sube';return ''}
 function cargarST(){if(!FV.length||STV)return;fetch('/datos/fav.json?v=__FAVV__').then(function(r){return r.json()}).then(function(j){ST=j;STV=1;petraFavPinta();var n=FV.filter(function(k){var e=estado(k);return e=='bajo'||e=='no'}).length;if(n)window.gtag&&gtag('event','favoritos_aviso',{n:n})}).catch(function(){})}
 function E(t){return String(t||'').replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
 var BQD=null,BQC=0;function cargarBQ(){if(BQC||!petraBQ().length)return;BQC=1;fetch('/datos/busq.json?v=__BQV__').then(function(r){return r.json()}).then(function(j){BQD=j;
  var BQ=petraBQ(),cm=0;BQ.forEach(function(b){if(!b.s){b.s=bqCods(b.u);cm=1}});if(cm)bqG(BQ);
  var nn=BQ.reduce(function(a,b){return a+bqNuevos(b).length},0);if(nn)window.gtag&&gtag('event','busqueda_nuevos',{n:nn});petraFavPinta()}).catch(function(){BQC=0})}
 function bqG(BQ){try{localStorage.setItem('petra_busq',JSON.stringify(BQ))}catch(e){}}
 function bqNuevos(b){if(!BQD||!b.s)return [];return bqCods(b.u).filter(function(k){return b.s.indexOf(k)<0})}
 function bqCuenta(u){return bqCods(u).length}
 function bqCods(u){var q=new URLSearchParams(u.split('?')[1]||''),op=q.get('op')||'',ci=q.get('ciudad')||'',zn=q.get('zona')||'',cj=q.get('conjunto')||'',tp=q.get('tipo')||'',mx=op?+q.get('max')||0:0,hb=+q.get('hab')||0,fo=q.get('foto')=='1',cp=q.get('conprecio')=='1',bj=q.get('baja')=='1',T=tp=='apartamento'?['apartamento','apartaestudio','penthouse']:[tp];if(zn)ci='';
  return BQD.filter(function(x){return (!op||x[0]==op)&&(!tp||T.indexOf(x[1])>-1)&&(!ci||x[2]==ci)&&(!zn||x[3]==zn)&&(!cj||x[4]==cj)&&(!mx||(x[5]&&x[5]<=mx))&&(!hb||x[6]>=hb)&&(!fo||x[7])&&(!cp||x[5])&&(!bj||x[8])}).map(function(x){return x[9]})}
 var BQX=D.querySelector('.fvd-bq'),BQL=D.querySelector('.fvd-bl'),NVX=D.querySelector('.fvd-nv'),NVL=D.querySelector('.fvd-nl'),NC=null,NCC=0,NB={};
 function fcg(){try{return JSON.parse(localStorage.getItem('petra_favs_conj')||'[]')}catch(e){return []}}
 function nbG(){try{localStorage.setItem('petra_favc_base',JSON.stringify(NB))}catch(e){}}
 function nov(sl){var x=NC&&NC[sl],b=NB[sl];if(!x||!b)return [];return x[2].filter(function(k){return b.indexOf(k)<0})}
 function novL(){if(!NC)return [];return fcg().filter(function(sl){return nov(sl).length})}
 window.petraNovN=function(sl){return fcg().indexOf(sl)>-1?nov(sl).length:0};
 function marcarPag(){var v=document.getElementById('visto'),sl=v&&!v.dataset.inm&&v.dataset.conj;if(!sl||fcg().indexOf(sl)<0||!NC||!NC[sl])return;var N=nov(sl),l=document.querySelector('.ivl');
  if(N.length&&l){var p=document.createElement('p');p.className='nov-b';p.textContent=(N.length==1?'1 inmueble nuevo':N.length+' inmuebles nuevos')+' desde tu última visita';l.parentNode.insertBefore(p,l);
   N.forEach(function(k){var f=l.querySelector('.fav[data-cod="'+k+'"]'),a=f&&f.closest('.ivc');if(a){a.classList.add('nov-c');var t=document.createElement('span');t.className='nov-t';t.textContent='Nuevo para ti';(a.querySelector('.ivc-f')||a).appendChild(t)}});window.gtag&&gtag('event','novedades_conjunto',{conjunto:sl,n:N.length})}
  NB[sl]=NC[sl][2].slice();nbG()}
 function cargarNC(){if(NCC||!fcg().length)return;NCC=1;fetch('/datos/novconj.json?v=__NCV__').then(function(r){return r.json()}).then(function(j){NC=j;try{NB=JSON.parse(localStorage.getItem('petra_favc_base')||'{}')}catch(e){NB={}}var F=fcg(),cm=0;
  F.forEach(function(sl){if(NC[sl]&&!NB[sl]){NB[sl]=NC[sl][2].slice();cm=1}});Object.keys(NB).forEach(function(sl){if(F.indexOf(sl)<0){delete NB[sl];cm=1}});if(cm)nbG();marcarPag();petraFavPinta()}).catch(function(){NCC=0})}
 window.petraNovCargar=function(){NCC=0;cargarNC()};
 BQL.addEventListener('click',function(ev){var a=ev.target.closest('a[data-bq]');if(a&&BQD){var BQ=petraBQ(),nn=0;BQ.forEach(function(b){if(b.u==a.dataset.bq){nn=bqNuevos(b).length;b.s=bqCods(b.u)}});bqG(BQ);window.gtag&&gtag('event','abrir_busqueda',{nuevos:nn})}
  var x=ev.target.closest('button[data-u]');if(!x)return;var u=x.dataset.u;try{localStorage.setItem('petra_busq',JSON.stringify(petraBQ().filter(function(b){return b.u!=u})))}catch(e){}petraFavPinta();window.petraBqSync&&petraBqSync()});
 window.petraFavPinta=function(){var BQ=petraBQ(),NV=novL(),NK=fcg().length;B.hidden=!(FV.length||BQ.length||NV.length||NK>1);B.querySelector('b').textContent=FV.length+BQ.length+NV.length||NK;D.classList.toggle('sin-fv',!FV.length);D.querySelector('#fvd-t').textContent=FV.length?'Mis inmuebles favoritos':BQ.length?'Mis búsquedas guardadas':NV.length?'Novedades en tus conjuntos favoritos':'Mis conjuntos favoritos';BQX.hidden=!BQ.length;BQX.querySelector('h3').hidden=!FV.length;
  NVX.hidden=!NV.length;NVX.querySelector('h3').hidden=!(FV.length||BQ.length);NVL.innerHTML=NV.map(function(sl){var n=nov(sl).length;return '<li><a href="'+E(NC[sl][1])+'#inventario"><b>'+E(NC[sl][0])+'</b><span>'+(n==1?'1 inmueble nuevo':n+' inmuebles nuevos')+' desde tu última visita</span></a></li>'}).join('');
  var bqn=0;BQL.innerHTML=BQ.map(function(b){var n=BQD?bqCuenta(b.u):-1,nv=bqNuevos(b).length;bqn+=nv;return '<li'+(nv?' class="bq-nv"':'')+'><a href="'+E(b.u)+'" data-bq="'+E(b.u)+'"><b>'+E(b.n)+'</b><span>'+(n<0?'Contando…':n?'Hoy '+(n==1?'hay 1 inmueble':'hay '+n+' inmuebles'):'Hoy no hay inmuebles con estos filtros')+'</span>'+(nv?'<em class="fv-st bq-n">'+(nv==1?'1 nuevo':nv+' nuevos')+' desde tu última visita</em>':'')+'</a><button type="button" data-u="'+E(b.u)+'" aria-label="Quitar esta búsqueda">×</button></li>'}).join('');if(BQ.length&&!BQD)cargarBQ();
  var nal=0;L.innerHTML=FV.map(function(k){var d=FD[k]||{},es=estado(k),c=ST[k],pt=d.p,av='';
   if(es=='bajo'){nal++;pt=$m(c)+(d.op=='arriendo'?' / mes':'');av='<em class="fv-st bajo">Bajó de precio: antes '+$m(d.pr)+'</em>'}
   else if(es=='sube'){pt=$m(c)+(d.op=='arriendo'?' / mes':'');av='<em class="fv-st sube">Cambió de precio: antes '+$m(d.pr)+'</em>'}
   else if(es=='no'){nal++;av='<em class="fv-st no">Ya no está disponible · toca para ver parecidos</em>'}
   return '<li'+(es=='no'?' class="fv-no"':'')+'><a href="'+E(d.u||'#')+'"><b>'+E(d.t||'Inmueble')+'</b><span>'+E([pt,d.cj].filter(Boolean).join(' · '))+'</span>'+av+'<small>'+E(k)+'</small></a><button type="button" data-k="'+E(k)+'" aria-label="Quitar '+E(k)+'">×</button></li>'}).join('');
  nal+=NV.length+bqn;B.classList.toggle('fv-al',nal>0);B.setAttribute('aria-label','Mis favoritos'+(nal?' ('+nal+' con novedades)':''));CT.hidden=FV.length<2;PV.hidden=!FV.length;if(KB){KB.hidden=NK<2;if(!enK)KB.textContent='Comparar mis conjuntos favoritos ('+NK+')'}if(enC)vistaC(true);if(enP)vistaP(true);if(enK&&NK<2)vistaK(false);D.querySelector('.fvd-wa').innerHTML=(window.WA_ICO||'')+'<span>Enviar '+(FV.length==1?'mi favorito':'mis '+FV.length+' favoritos')+' por WhatsApp</span>';if(!FV.length&&!BQ.length&&!NV.length&&NK<2&&D.open)D.close()};
 var CM=D.querySelector('.fvd-cmp'),CT=D.querySelector('.fvd-ct'),enC=false;
 function tabla(){var X=FV.map(function(k){var d=FD[k]||{};d.k=k;return d});var MN={},CN={};X.forEach(function(d){var q=+d.pr/(+d.m2||0);if(+d.pr>0&&isFinite(q)&&q>0){CN[d.op]=(CN[d.op]||0)+1;if(!MN[d.op]||q<MN[d.op])MN[d.op]=q}});
  function fila(et,f){return '<tr><th scope="row">'+et+'</th>'+X.map(function(d){return '<td>'+f(d)+'</td>'}).join('')+'</tr>'}
  function v(x,suf){return x?E(x)+(suf||''):'<span class="cs">Consultar</span>'}
  return '<div class="fvd-tw"><table><thead><tr><th></th>'+X.map(function(d){return '<th scope="col"><a href="'+E(d.u||'#')+'">'+E(d.t||'Inmueble')+'</a><small>'+E(d.k)+'</small></th>'}).join('')+'</tr></thead><tbody>'
   +fila('Conjunto',function(d){return E(d.cj||'')})+fila('Precio',function(d){return v(d.p)})+fila('Área',function(d){return v(d.m2,' m²')})
   +fila('Precio por m²',function(d){var q=+d.pr/(+d.m2||0);return (+d.pr>0&&isFinite(q)&&q>0)?'<span'+(CN[d.op]>1&&q==MN[d.op]?' class="mej" title="Menor precio por m² entre tus favoritos en '+E(d.op)+'"':'')+'>$'+Math.round(q).toLocaleString('es-CO')+'</span>':'<span class="cs">—</span>'})
   +fila('Habitaciones',function(d){return v(d.h)})+fila('Baños',function(d){return v(d.b)})+'</tbody></table></div>'}
 function vistaC(on){enC=on&&FV.length>1;CM.hidden=!enC;L.hidden=enC;if(enC)CM.innerHTML=tabla();CT.textContent=enC?'Volver a la lista':'Comparar lado a lado';D.classList.toggle('cmp-on',enC);if(enC)window.gtag&&gtag('event','favoritos_comparar',{n:FV.length})}
 CT.addEventListener('click',function(){if(enP)vistaP(false);if(enK)vistaK(false);vistaC(!enC)});
 var PV=D.querySelector('.fvd-pv'),PL=D.querySelector('.fvd-plan'),enP=false,YO=null,PM=null,PCAPA=null;
 function ncP(){return NC?Promise.resolve(NC):fetch('/datos/novconj.json?v=__NCV__').then(function(r){return r.json()}).then(function(j){NC=NC||j;return NC})}
 function kmP(a,b){var R=6371,r=Math.PI/180,dl=(b[0]-a[0])*r,dn=(b[1]-a[1])*r,x=Math.sin(dl/2)*Math.sin(dl/2)+Math.cos(a[0]*r)*Math.cos(b[0]*r)*Math.sin(dn/2)*Math.sin(dn/2);return 2*R*Math.asin(Math.sqrt(x))}
 function kmT(d){return d<1?Math.max(100,Math.round(d*10)*100)+' m':(d<10?d.toFixed(1).replace('.',','):Math.round(d))+' km'}
 function paradas(){var S={},sin=[];FV.forEach(function(k){var sl=null;Object.keys(NC).some(function(s){if(NC[s][2].indexOf(k)>-1){sl=s;return true}});var d=FD[k]||{};
   if(sl&&NC[sl][3]!=null){(S[sl]=S[sl]||{sl:sl,n:NC[sl][0],u:NC[sl][1],g:[NC[sl][3],NC[sl][4]],k:[]}).k.push(k)}else sin.push({k:k,t:d.t||'Inmueble',cj:d.cj||'',no:!sl})});
  return [Object.keys(S).map(function(s){return S[s]}),sin]}
 function ruta(P,ini){if(P.length<2&&!ini)return P;function nn(a0,R){var o=[],q=R.slice(),c=a0;while(q.length){var b=0;q.forEach(function(x,n){if(kmP(c,x.g)<kmP(c,q[b].g))b=n});c=q[b].g;o.push(q.splice(b,1)[0])}return o}
  if(ini)return nn(ini,P);var mej=null,mt=1e9;P.forEach(function(p0){var r=[p0].concat(nn(p0.g,P.filter(function(x){return x!==p0}))),t=0;for(var n=1;n<r.length;n++)t+=kmP(r[n-1].g,r[n].g);if(t<mt){mt=t;mej=r}});return mej}
 function pintaPlan(){PL.innerHTML='<p class="fvd-s">Cargando…</p>';ncP().then(function(){var X=paradas(),R=ruta(X[0],YO),sin=X[1],tot=0,prev=YO;
  var h='<p class="fvd-s">Este es un orden para visitar tus favoritos en una sola salida. Las distancias son en línea recta, entre conjuntos.</p>'
   +'<button type="button" class="pl-yo"'+(YO?' aria-pressed="true"':'')+'>'+(YO?'Saliendo desde tu ubicación ✓':'Empezar desde mi ubicación')+'</button>'
   +(R.length?'<div class="pl-m" role="region" aria-label="Mapa del recorrido"></div>':'')+'<ol class="pl-l">'
   +R.map(function(p,n){var d=prev?kmP(prev,p.g):0;tot+=d;prev=p.g;return '<li><span class="pl-n">'+(n+1)+'</span><div><a href="'+E(p.u)+'"><b>'+E(p.n)+'</b></a>'+(d?'<small>a '+kmT(d)+(n||!YO?' de la parada anterior':' de ti')+'</small>':'')
    +'<span>'+p.k.map(function(k){var d=FD[k]||{};return E((d.t||'Inmueble')+' · '+k)}).join('<br>')+'</span></div></li>'}).join('')+'</ol>'
   +(sin.length?'<p class="pl-sin">Sin ubicación en el mapa: '+sin.map(function(x){return E(x.t+' · '+x.k)+(x.no?' (ya no está disponible)':'')}).join(', ')+'</p>':'')
   +(R.length>1||(R.length&&YO)?'<a class="pl-gm" target="_blank" rel="noopener" href="https://www.google.com/maps/dir/'+(YO?YO.join(',')+'/':'')+R.map(function(p){return p.g.join(',')}).join('/')+'">Abrir el recorrido en Google Maps</a>':'')
   +'<button type="button" class="fvd-wa pl-wa">'+(window.WA_ICO||'')+'<span>Agendar estas visitas por WhatsApp</span></button>';
  PL.innerHTML=h;PL.dataset.r=JSON.stringify(R.map(function(p){return [p.n,p.k]}));PL.dataset.s=JSON.stringify(sin.filter(function(x){return !x.no}).map(function(x){return x.k}));
  if(R.length)mapaPlan(R)})}
 function mapaPlan(R){var el=PL.querySelector('.pl-m');function dib(){if(PM){PM.remove();PM=null}PM=window.L.map(el,{scrollWheelZoom:false,zoomControl:false,attributionControl:true});
   window.L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'&copy; Esri, OpenStreetMap'}).addTo(PM);
   var P=R.map(function(p){return p.g});if(YO){P.unshift(YO);window.L.circleMarker(YO,{radius:9,color:'#fff',weight:3,fillColor:'#1A73E8',fillOpacity:1}).addTo(PM)}
   R.forEach(function(p,n){window.L.marker(p.g,{icon:window.L.divIcon({className:'bm-pin',html:'<span>'+(n+1)+'</span>',iconSize:[34,34],iconAnchor:[17,17]}),title:p.n}).addTo(PM)});
   if(P.length>1)window.L.polyline(P,{color:'#E87C48',weight:4,dashArray:'8 8'}).addTo(PM);if(P.length==1)PM.setView(P[0],15);else PM.fitBounds(P,{padding:[28,28],maxZoom:15})}
  if(window.L&&window.L.map){dib();return}var k=document.createElement('link');k.rel='stylesheet';k.href='/vendor/leaflet-1.9.4/leaflet.css';document.head.appendChild(k);
  var sc=document.createElement('script');sc.src='/vendor/leaflet-1.9.4/leaflet.js';sc.onload=dib;sc.onerror=function(){el.hidden=true};document.head.appendChild(sc)}
 function vistaP(on){enP=on&&FV.length>0;if(enP&&enC)vistaC(false);PL.hidden=!enP;L.hidden=enP||enC;PV.textContent=enP?'Volver a la lista':'Planear visitas';D.classList.toggle('pl-on',enP);if(enP){pintaPlan();window.gtag&&gtag('event','favoritos_planear',{n:FV.length})}}
 PV.addEventListener('click',function(){if(enK)vistaK(false);vistaP(!enP)});
 var KB=D.querySelector('.fvd-cc'),KV=D.querySelector('.fvd-ccv'),enK=false,CCD=null;
 function ccP(){return CCD?Promise.resolve(CCD):fetch('/datos/cmpconj.json?v=__CCV__').then(function(r){return r.json()}).then(function(j){CCD=j;return j})}
 function pcorto(v){return v>=1e6?'$'+(Math.round(v/1e5)/10).toString().replace('.',',')+' M':'$'+Math.round(v/1000)+' mil'}
 function tablaK(){var F=fcg().filter(function(s){return CCD[s]}),X=F.map(function(s){var x=CCD[s];return {s:s,n:x[0],u:x[1],ci:x[2],ba:x[3],na:x[4],nv:x[5],pa:x[6],pv:x[7],m2:x[8],zc:x[9]}});
  function cons(){return '<span class="cs">Consultar</span>'}
  function rg(p,n,suf){if(!n)return '<span class="cs">—</span>';if(!p||!p[2])return cons()+'<small>'+n+' sin precio publicado</small>';return (p[0]==p[1]?pcorto(p[0]):pcorto(p[0])+' – '+pcorto(p[1]))+suf+'<small>'+p[2]+' de '+n+' con precio</small>'}
  function fila(et,f){return '<tr><th scope="row">'+et+'</th>'+X.map(function(d){return '<td>'+f(d)+'</td>'}).join('')+'</tr>'}
  return '<p class="fvd-s">Datos reales de hoy. Donde falta un dato dice «Consultar».</p><div class="fvd-tw"><table><thead><tr><th></th>'+X.map(function(d){return '<th scope="col"><a href="'+E(d.u)+'">'+E(d.n)+'</a></th>'}).join('')+'</tr></thead><tbody>'
   +fila('Ubicación',function(d){return E([d.ba,d.ci].filter(Boolean).join(', '))})
   +fila('Inmuebles hoy',function(d){return d.na+d.nv?'<b>'+(d.na+d.nv)+'</b><small>'+[d.na?d.na+' en arriendo':'',d.nv?d.nv+' en venta':''].filter(Boolean).join(' · ')+'</small>':'<span class="cs">Ninguno hoy</span>'})
   +fila('Arriendo',function(d){return rg(d.pa,d.na,' /mes')})
   +fila('Venta',function(d){return rg(d.pv,d.nv,'')})
   +fila('Área',function(d){return d.m2?(d.m2[0]==d.m2[1]?d.m2[0]:d.m2[0]+' – '+d.m2[1])+' m²':cons()})
   +(!X.some(function(d){return d.zc&&d.zc.length})?'':fila('Zonas comunes',function(d){return d.zc&&d.zc.length?'<ul class="cc-zc">'+d.zc.map(function(z){return '<li>'+E(z)+'</li>'}).join('')+'</ul>':cons()}))
   +fila('',function(d){return '<a class="cc-ir" href="'+E(d.u)+'#inventario">Ver inventario ›</a>'})+'</tbody></table></div>'}
 function vistaK(on){enK=on&&fcg().length>1;if(enK){if(enC)vistaC(false);if(enP)vistaP(false)}KV.hidden=!enK;L.hidden=enK;D.classList.toggle('cc-on',enK);KB.textContent=enK?'Volver':'Comparar mis conjuntos favoritos ('+fcg().length+')';
  if(enK){KV.innerHTML='<p class="fvd-s">Cargando…</p>';ccP().then(function(){KV.innerHTML=tablaK()}).catch(function(){KV.innerHTML='<p class="fvd-s">No pudimos cargar los datos.</p>'});window.gtag&&gtag('event','comparar_conjuntos',{n:fcg().length})}}
 KB.addEventListener('click',function(){vistaK(!enK)});
 PL.addEventListener('click',function(ev){var y=ev.target.closest('.pl-yo');if(y){if(YO){YO=null;pintaPlan();return}if(!navigator.geolocation){y.textContent='Tu navegador no comparte la ubicación';return}y.textContent='Buscando tu ubicación…';
   navigator.geolocation.getCurrentPosition(function(p){YO=[+p.coords.latitude.toFixed(5),+p.coords.longitude.toFixed(5)];pintaPlan()},function(){y.textContent='No pudimos ver tu ubicación'},{timeout:10000,maximumAge:600000});return}
  var w=ev.target.closest('.pl-wa');if(w){var R=JSON.parse(PL.dataset.r||'[]'),S=JSON.parse(PL.dataset.s||'[]'),m=['Hola PETRA, quiero visitar mis favoritos en una sola salida, en este orden:'];
   R.forEach(function(p,n){m.push((n+1)+'. '+p[0]+': '+p[1].map(function(k){return 'código '+k}).join(', '))});if(S.length)m.push('También: '+S.map(function(k){return 'código '+k}).join(', '));
   m.push('¿Me ayudan a agendar las visitas?');window.gtag&&gtag('event','favoritos_plan_enviar',{n:FV.length});window.open('https://wa.me/'+N+'?text='+encodeURIComponent(m.join('\\n')),'_blank','noopener');window.petraHorAviso&&petraHorAviso()}
  if(ev.target.closest('.pl-gm'))window.gtag&&gtag('event','favoritos_plan_mapa',{})});
 L.addEventListener('click',function(ev){var x=ev.target.closest('button[data-k]');if(!x)return;var k=x.dataset.k,i=FV.indexOf(k);if(i>-1)FV.splice(i,1);delete FD[k];favGuardar();document.querySelectorAll('.fav[data-cod="'+k+'"]').forEach(function(f){f.setAttribute('aria-pressed',false)})});
 B.addEventListener('click',function(){vistaC(false);petraFavPinta();D.showModal?D.showModal():D.setAttribute('open','');window.gtag&&gtag('event','favoritos_abrir',{n:FV.length})});
 D.querySelector('.fvd-x').addEventListener('click',function(){D.close()});D.addEventListener('click',function(ev){if(ev.target===D)D.close()});
 D.querySelector('.fvd-b').addEventListener('click',function(){FV.forEach(function(k){document.querySelectorAll('.fav[data-cod="'+k+'"]').forEach(function(f){f.setAttribute('aria-pressed',false)})});FV.length=0;FD={};favGuardar()});
 D.querySelector('.fvd-wa').addEventListener('click',function(){var m=['Hola PETRA, me interesan estos inmuebles que guardé '+o+':'];
  FV.forEach(function(k,n){var d=FD[k]||{};var es=estado(k);m.push((n+1)+'. '+[d.t,d.cj,(es=='bajo'||es=='sube')?$m(ST[k]):d.p].filter(Boolean).join(' · ')+' (código '+k+')'+(es=='no'?' [ya no aparece disponible]':'')+(d.u?' '+'https://soypetra.com'+d.u:''))});
  m.push('¿Me ayudan a agendar las visitas?');window.gtag&&gtag('event','favoritos_enviar',{n:FV.length});
  window.open('https://wa.me/'+N+'?text='+encodeURIComponent(m.join('\\n')),'_blank','noopener');window.petraHorAviso&&petraHorAviso()});
 function nk(k){return String(k||'').toUpperCase().replace(/[^A-Z0-9]/g,'')}
 D.querySelector('.fvd-sh').addEventListener('click',function(){var u='https://soypetra.com/?favs='+FV.map(encodeURIComponent).join(','),t='Mira los inmuebles que guardé en PETRA:';
  window.gtag&&gtag('event','favoritos_compartir',{n:FV.length,metodo:navigator.share?'nativo':'whatsapp'});
  if(navigator.share){navigator.share({title:'Mis favoritos en PETRA',text:t,url:u}).catch(function(){});return}
  window.open('https://wa.me/?text='+encodeURIComponent(t+' '+u),'_blank','noopener')});
 (function(){var q=new URLSearchParams(location.search).get('favs');if(!q)return;var K=q.split(',').map(function(x){return x.trim()}).filter(Boolean).slice(0,30);if(!K.length)return;
  try{var U=new URL(location.href);U.searchParams.delete('favs');history.replaceState(null,'',U.pathname+U.search+U.hash)}catch(e){}
  Promise.all([fetch('/datos/codigos.json').then(function(r){return r.json()}),fetch('/datos/fav.json?v=__FAVV__').then(function(r){return r.json()})]).then(function(R){var C=R[0],PR=R[1];
   var X=K.map(function(k){var c=C[nk(k)];return c?{k:c[1],u:c[0],t:c[2],p:PR[c[1]]}:{k:k,no:1}});
   var R2=document.createElement('dialog');R2.id='fvr';R2.setAttribute('aria-labelledby','fvr-t');
   R2.innerHTML='<div class="fvd-c"><button type="button" class="fvd-x" aria-label="Cerrar">×</button><h2 id="fvr-t">Te compartieron '+(X.length==1?'un inmueble':X.length+' inmuebles')+'</h2><p class="fvd-s">Ábrelos para ver fotos y detalles, o guárdalos en tus favoritos.</p><ol class="fvd-l">'
    +X.map(function(x){if(x.no)return '<li class="fv-no"><a href="/recien-publicados/"><b>Código '+E(x.k)+'</b><em class="fv-st no">Ya no está disponible · mira lo nuevo</em></a></li>';
     var op=/arriendo/i.test(x.t)?'arriendo':'venta';return '<li><a href="'+E(x.u)+'"><b>'+E(x.t)+'</b><span>'+(+x.p?$m(x.p)+(op=='arriendo'?' / mes':''):'Precio: consultar')+'</span><small>'+E(x.k)+'</small></a></li>'}).join('')
    +'</ol><button type="button" class="fvd-wa fvr-g">Guardar en mis favoritos</button></div>';
   document.body.appendChild(R2);R2.querySelector('.fvd-x').addEventListener('click',function(){R2.close()});R2.addEventListener('click',function(ev){if(ev.target===R2)R2.close()});
   var G=R2.querySelector('.fvr-g'),ok=X.filter(function(x){return !x.no});G.hidden=!ok.length;
   G.addEventListener('click',function(){ok.forEach(function(x){if(FV.indexOf(x.k)<0){FV.push(x.k);var op=/arriendo/i.test(x.t)?'arriendo':'venta',pt=x.t.split(' · ');FD[x.k]={u:x.u,t:pt[0]||x.t,p:+x.p?$m(x.p)+(op=='arriendo'?' / mes':''):'',cj:pt[1]||'',pr:+x.p?String(x.p):'',op:op}}document.querySelectorAll('.fav[data-cod="'+x.k+'"]').forEach(function(f){f.setAttribute('aria-pressed',true)})});
    favGuardar();G.textContent='Guardados ✓';G.disabled=true;window.gtag&&gtag('event','favoritos_compartidos_guardar',{n:ok.length});setTimeout(function(){R2.close()},900)});
   R2.showModal?R2.showModal():R2.setAttribute('open','');window.gtag&&gtag('event','favoritos_compartidos_abrir',{n:X.length})}).catch(function(){})})();
 petraFavPinta();if('requestIdleCallback' in window){requestIdleCallback(cargarST);requestIdleCallback(cargarNC)}else{setTimeout(cargarST,1500);setTimeout(cargarNC,1500)}})();
(function(){var FE=window.petraFest=window.PETRA_FEST||[];
 function bog(t){var q={};new Intl.DateTimeFormat('en-CA',{timeZone:'America/Bogota',year:'numeric',month:'2-digit',day:'2-digit',hour:'numeric',hourCycle:'h23',weekday:'short'}).formatToParts(t).forEach(function(x){q[x.type]=x.value});return {f:q.year+'-'+q.month+'-'+q.day,h:+q.hour,d:['Sun','Mon','Tue','Wed','Thu','Fri','Sat'].indexOf(q.weekday)}}
 function habil(b){return b.d>=1&&b.d<=5&&FE.indexOf(b.f)<0}
 window.petraHorario=function(){try{var a=bog(new Date());if(habil(a)&&a.h>=8&&a.h<17)return '';if(habil(a)&&a.h<8)return 'hoy';
  for(var k=1;k<15;k++){var b=bog(new Date(Date.now()+k*864e5));if(habil(b))return k==1?'mañana':'el '+['domingo','lunes','martes','miércoles','jueves','viernes','sábado'][b.d]}}catch(e){}return ''};
 var T=null,tm=0;function cerrar(){if(T){T.remove();T=null}}
 function avisa(){var c=petraHorario(),H=(window.PETRA_HOR||'');if(!c)return;cerrar();T=document.createElement('div');T.className='hor-t';T.setAttribute('role','status');
  T.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg><div><b>Estamos fuera de horario</b><span>Te respondemos '+c+' desde las 8&nbsp;a.&nbsp;m. Atendemos '+H+(H.slice(-1)=='.'?'':'.')+'</span></div><button type="button" aria-label="Cerrar aviso">×</button>';
  T.querySelector('button').addEventListener('click',cerrar);document.body.appendChild(T);clearTimeout(tm);tm=setTimeout(cerrar,12000);window.gtag&&gtag('event','wa_fuera_horario',{tipo_pagina:document.body.dataset.pagina||''})}
 window.petraHorAviso=avisa;
 document.addEventListener('visibilitychange',function(){if(T&&!document.hidden){clearTimeout(tm);tm=setTimeout(cerrar,10000)}});
 document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[href*="wa.me/"]');if(!a)return;var m=(a.getAttribute('href').match(/wa[.]me[/]([0-9]+)/)||[])[1];if(m==N)avisa()},true)})();
if('serviceWorker' in navigator&&(location.protocol=='https:'||location.hostname=='localhost'))addEventListener('load',function(){navigator.serviceWorker.register('/sw.js').catch(function(){})});
(function(){var ev=null;addEventListener('beforeinstallprompt',function(e){e.preventDefault();ev=e;var t=0;try{t=+localStorage.getItem('petra_app_no')||0}catch(x){}if(Date.now()-t<30*864e5||!matchMedia('(max-width:1079px)').matches)return;setTimeout(mostrar,20000)});
 function mostrar(){if(!ev||document.getElementById('appi'))return;var s=document.getElementById('sigue');if(s&&!s.hidden&&s.offsetParent){setTimeout(mostrar,15000);return}
  var d=document.createElement('div');d.id='appi';d.setAttribute('role','dialog');d.setAttribute('aria-label','Instalar PETRA');
  d.innerHTML='<img src="/img/app-192.png" alt="" width="42" height="42"><span><b>Instala PETRA en tu celular</b><small>Ábrela desde tu pantalla de inicio, sin buscarla.</small></span><button type="button" class="appi-ok">Instalar</button><button type="button" class="appi-x" aria-label="Ahora no">×</button>';
  document.body.appendChild(d);window.gtag&&gtag('event','app_ofrecer');
  d.querySelector('.appi-ok').addEventListener('click',function(){ev.prompt();ev.userChoice.then(function(r){window.gtag&&gtag('event','app_instalar',{resultado:r.outcome})});ev=null;d.remove()});
  d.querySelector('.appi-x').addEventListener('click',function(){try{localStorage.setItem('petra_app_no',Date.now())}catch(x){}d.remove()})}
 addEventListener('appinstalled',function(){window.gtag&&gtag('event','app_instalada')})})();
document.querySelectorAll('a[href^="tel:"]').forEach(function(a){
  a.addEventListener('click',function(){gtag('event','telefono_click',{conjunto:a.dataset.conjunto||'',tipo_pagina:document.body.dataset.pagina||''});});
});
document.querySelectorAll('button.video').forEach(function(b){
  b.addEventListener('click',function(){
    var i=document.createElement('iframe');
    i.src='https://www.youtube-nocookie.com/embed/'+b.dataset.id+'?autoplay=1&rel=0';
    i.title=b.getAttribute('aria-label');i.allow='autoplay; encrypted-media; picture-in-picture';i.allowFullscreen=true;i.className='video';
    b.replaceWith(i);
  });
});
})();
</script>""" % (json.dumps(FUENTES, ensure_ascii=False), json.dumps(ORIGEN_DEFECTO), S["whatsapp"])
JS = JS.replace("__FAVV__", FAV_V).replace("__BQV__", BQ_V).replace("__NCV__", NC_V).replace("__CCV__", CC_V)
JS = JS.replace("window.PETRA_FEST||[]", json.dumps(festivos_co())).replace("(window.PETRA_HOR||'')", json.dumps(re.sub(r"(\d+) ([ap])\. m\.", "\\1\u00a0\\2.\u00a0m.", S["horario"]), ensure_ascii=False))
JS = JS.replace("(window.WA_ICO||'')", json.dumps('<svg viewBox="0 0 24 24" aria-hidden="true">' + WA_PATH + '</svg>'))


def wa_href(msg, num=None):
    return f"https://wa.me/{num or S['whatsapp']}?text=" + urllib.parse.quote(msg.replace("{origen}", ORIGEN_DEFECTO))


def boton_wa(msg, texto, conjunto="", inmueble="", op="", clase="btn wa", num=None, ev=""):
    extra = (f' data-num="{e(num)}"' if num else "") + (f' data-ev="{e(ev)}"' if ev else "")
    return (f'<a class="{clase}" href="{wa_href(msg, num)}" target="_blank" rel="noopener" data-wa="{e(msg)}" '
            f'data-conjunto="{e(conjunto)}" data-inmueble="{e(inmueble)}" data-op="{e(op)}"{extra}>{WA_SVG}{e(texto)}</a>')


def boton_tel(conjunto=""):
    return f'<a class="btn" href="tel:+{S["whatsapp"]}" data-conjunto="{e(conjunto)}">Llamar al {e(S["telefono_visible"])}</a>'


def migas(items):
    li = []
    for n, (nombre, ruta) in enumerate(items):
        li.append(f'<li><a href="{ruta}">{e(nombre)}</a></li>' if ruta and n < len(items) - 1 else f'<li aria-current="page">{e(nombre)}</li>')
    ld = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": n + 1, "name": nombre, "item": url_abs(ruta)} for n, (nombre, ruta) in enumerate(items) if ruta]}
    return '<ol class="miga">' + "".join(li) + "</ol>", ld


NUM_PETRA = "573001278631"     # Asistente PETRA: buscar o publicar inmueble
NUM_AGENTES = "573181419767"   # Quiero ser Agente PETRA


BUSCA_TOP = ('<div class="bwrap"><form class="btop" role="search" id="btop"><label class="btop-q"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>'
             '<span class="sr">Buscar</span><input type="search" id="btop-in" placeholder="Busca zona, conjunto o código" autocomplete="off" enterkeyhint="search"></label></form>'
             '<div class="chips"><button type="button" class="chip" id="btop-f" aria-label="Filtros" aria-expanded="false" aria-controls="filtros-hoja"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg>Filtros<b class="chip-n" id="chip-n" hidden>0</b></button>'
             '<a class="chip" href="/inmobiliaria/#asistente" data-asb><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.8 4.7L18.5 9l-4.7 1.8L12 15.5l-1.8-4.7L5.5 9l4.7-1.3z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/></svg><span>Ayúdame a buscar</span></a>'
             '<button type="button" class="chip area" id="chip-area" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M3 6l6-2 6 2 6-2v14l-6 2-6-2-6 2z"/><path d="M9 4v14M15 6v14"/></svg><span id="chip-area-t">Área seleccionada</span><i aria-label="Quitar selección"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/></svg></i></button>'
             '<button type="button" class="chip" id="chip-lista" aria-pressed="false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M9 6h11M9 12h11M9 18h11M4 6h0M4 12h0M4 18h0"/></svg><span>Lista</span></button></div></div>')
HICONS = ('<div class="hicons"><a class="hi" href="/#buscar" data-hi="bus" aria-label="Buscar" title="Buscar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg></a><a class="hi" href="/?fav=1" data-hi="fav" aria-label="Mis favoritos" title="Mis favoritos"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/></svg></a><a class="hi hi-al" target="_blank" rel="noopener" aria-label="Avísame cuando haya inmuebles nuevos" title="Alertas" data-wa="Hola PETRA, vi {origen} y quiero que me avisen por WhatsApp cuando haya inmuebles nuevos." data-conjunto="" data-inmueble="" data-op="" data-num="'+NUM_PETRA+'" href="https://wa.me/'+NUM_PETRA+'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg><i></i></a></div>')
CAMPANA = ('<a class="campana" target="_blank" rel="noopener" aria-label="Avísame cuando haya inmuebles nuevos" title="Alertas" data-wa="Hola PETRA, vi {origen} y quiero que me avisen por WhatsApp cuando haya inmuebles nuevos." data-conjunto="" data-inmueble="" data-op="" data-num="' + NUM_PETRA + '" href="https://wa.me/' + NUM_PETRA + '">'
           '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg><i></i></a>')


_MM_CACHE = {}
def mm_promos():
    """Tarjetas del menú de Edificios conectados: una por opción, con foto real y conteo real."""
    if "h" in _MM_CACHE:
        return _MM_CACHE["h"]
    APTO = ("apartamento", "apartaestudio", "penthouse")
    grupos = [("apto", lambda i: i["tipo"] in APTO, "Apartamentos en conjuntos <em>conectados</em>", "apartamento", "apartamentos", "/inmobiliaria/?tipo=apartamento", "Ver apartamentos"),
              ("casa", lambda i: i["tipo"] == "casa", "Casas en conjuntos <em>conectados</em>", "casa", "casas", "/inmobiliaria/?tipo=casa", "Ver casas"),
              ("arr", lambda i: i["operacion"] == "arriendo", "Inmuebles en <em>arriendo</em>", "inmueble", "inmuebles", "/inmobiliaria/?op=arriendo", "Ver arriendos"),
              ("ven", lambda i: i["operacion"] == "venta", "Inmuebles en <em>venta</em>", "inmueble", "inmuebles", "/inmobiliaria/?op=venta", "Ver ventas")]
    FL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>'
    def tarjeta(k, href, fondo, titulo, texto, boton, on=False):
        return (f'<a class="mm-p{" on" if on else ""}" data-k="{k}" href="{href}">{fondo}<span class="mm-pt"><i class="mm-ry" aria-hidden="true"></i>'
                f'<b>{titulo}</b><span>{texto}</span><span class="mm-pb">{boton}{FL}</span></span></a>')
    html = [tarjeta("todos", "/conjuntos/", '<img class="mm-il" src="/img/vp_izq.svg" alt="" aria-hidden="true">',
                    "Explora nuestros conjuntos <em>conectados</em>", "Inmuebles verificados, con acompañamiento real.", "Ver conjuntos", True)]
    usados = set()
    for k, ok, titulo, sing, plur, href, boton in grupos:
        lst = [(c, i) for c, i in todos_inm if ok(i)]
        n = len(lst)
        cand = [(c, i) for c, i in lst if i.get("fotos_ok")] or [(c, i) for c, i in lst if foto_inm(c, i)]
        elegido = next(((c, i) for c, i in cand if c["slug"] not in usados), cand[0] if cand else None)
        if elegido:
            usados.add(elegido[0]["slug"])
            f = foto_inm(*elegido)
            fondo = f'<img class="mm-ft" src="{e(f["src"])}" alt="" aria-hidden="true" loading="lazy">'
        else:
            fondo = '<img class="mm-il" src="/img/vp_izq.svg" alt="" aria-hidden="true">'
        texto = (f"{n} {sing if n == 1 else plur} disponible{'' if n == 1 else 's'} hoy, verificados por PETRA." if n else "Pregúntanos por WhatsApp qué hay disponible.")
        html.append(tarjeta(k, href, fondo, titulo, texto, boton))
    _MM_CACHE["h"] = "".join(html)
    return _MM_CACHE["h"]


def encabezado(tipo=""):
    MM_PROMOS = mm_promos()
    return f"""<header class="top"><div class="wrap nav">
<a class="brand" href="/"><img src="/img/logo-h.webp" alt="PETRA Plataforma Inmobiliaria" width="126" height="22"><small>PLATAFORMA INMOBILIARIA</small></a>
<nav class="links" aria-label="Principal"><a href="/#buscar" data-s="buscar">Inicio</a><div class="dd"><a href="/conjuntos/" data-s="edificios" class="dd-a">Edificios conectados<svg class="dd-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></a><button type="button" class="dd-b" aria-expanded="false" aria-controls="mm" aria-label="Abrir menú de edificios conectados"></button><div class="mm" id="mm"><ul class="mm-l"><li data-k="todos" class="on"><a href="/conjuntos/"><span class="mm-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/></svg></span><span>Todos los conjuntos</span><svg class="mm-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a></li><li data-k="apto"><a href="/inmobiliaria/?tipo=apartamento"><span class="mm-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/></svg></span><span>Apartamentos</span><svg class="mm-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a></li><li data-k="casa"><a href="/inmobiliaria/?tipo=casa"><span class="mm-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 11l9-7 9 7M5 10v10h14V10M10 20v-6h4v6"/></svg></span><span>Casas</span><svg class="mm-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a></li><li data-k="arr"><a href="/inmobiliaria/?op=arriendo"><span class="mm-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.6 18.4v2.4a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.2a1 1 0 0 0 .7-.3l.8-.8a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r="1.2" fill="currentColor"/></svg></span><span>Arriendo</span><svg class="mm-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a></li><li data-k="ven"><a href="/inmobiliaria/?op=venta"><span class="mm-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1.4"/></svg></span><span>Venta</span><svg class="mm-ch" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a></li></ul><div class="mm-r">{MM_PROMOS}</div></div></div><a href="/#como-funciona" data-s="como-funciona">Cómo funciona</a><a href="/#propietarios" data-s="propietarios">Propietarios</a><a href="/#agentes" data-s="agentes">Agentes PETRA</a></nav>
{HICONS}{boton_wa("Hola, vi PETRA {origen}. Quiero información.", "Contáctanos por WhatsApp", clase="btn wa-top")}
{CAMPANA if tipo == "inicio" else ""}<button type="button" class="hmb" id="hmb" aria-label="Abrir menú" aria-expanded="false" aria-controls="menu-m"><span></span><span></span><span></span></button>
</div>
<nav class="menu-m" id="menu-m" aria-label="Menú" hidden><a href="/#buscar">Mapa</a><a href="/conjuntos/">Conjuntos</a><a href="/inmobiliaria/">Inmuebles disponibles hoy</a><a href="/inmobiliaria/#asistente" data-asb>Ayúdame a buscar</a><a href="/recien-publicados/">Recién publicados</a><a href="/#como-funciona">Cómo funciona</a><a href="/#propietarios">Propietarios</a><a href="/#agentes">Agentes PETRA</a>{boton_wa("Hola, vi PETRA {origen}. Quiero información.", "Escríbenos por WhatsApp", clase="btn wa menu-wa")}</nav>
{BUSCA_TOP if tipo == "inicio" else ""}</header>
<nav class="tabbar" id="tabbar" aria-label="Menú principal"><a href="/#buscar" data-t="mapa"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11l9-7 9 7M5 10v10h14V10M10 20v-5h4v5"/></svg><span>Mapa</span></a><a href="/conjuntos/" data-t="conj"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5"/><path d="M3 17.5l9 5 9-5"/></svg><span>Conjuntos</span></a><a href="/inmobiliaria/" data-t="inm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/></svg><span>Inmuebles hoy</span></a><a href="/#como-funciona" data-t="como-funciona"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6M12 17h0"/></svg><span>Cómo funciona</span></a><a href="/#propietarios" data-t="propietarios"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><circle cx="17" cy="9" r="2.6"/><path d="M15.5 14.2c3 .1 5.5 2.6 5.5 5.8"/></svg><span>Propietarios</span></a><a href="/#agentes" data-t="agentes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-8 8-8s8 3.6 8 8"/></svg><span>Agentes PETRA</span></a></nav>"""


# --- datos legales de la empresa (conjuntos.json → sitio.legal). Si falta el NIT o el correo, se marca «pendiente» y no se inventa.
LEG = S.get("legal", {})
LEG_FALTA = [k for k in ("nit", "correo") if not LEG.get(k)]
if LEG_FALTA:
    print("AVISO: faltan datos legales en conjuntos.json (sitio.legal): " + ", ".join(LEG_FALTA))


def leg(k, falta):
    v = LEG.get(k)
    return e(v) if v else f'<mark class="lg-f">{falta}</mark>'


def leg_correo():
    v = LEG.get("correo")
    return f'<a href="mailto:{e(v)}">{e(v)}</a>' if v else leg("correo", "correo pendiente")


def leg_fecha():
    a, m, d = (int(x) for x in LEG.get("vigencia", HOY).split("-"))
    return f"{d} de {['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'][m - 1]} de {a}"


def pie_legal():
    return (f'<div class="legal"><p>© {HOY[:4]} {leg("razon_social", "razón social pendiente")} · NIT {leg("nit", "NIT pendiente")} · Colombia</p>'
            f'<p>Correo: {leg_correo()} · WhatsApp: <a href="https://wa.me/{S["whatsapp"]}" target="_blank" rel="noopener">{e(S["telefono_visible"])}</a></p>'
            '<p><a href="/privacidad/">Política de privacidad</a> · <a href="/terminos/">Términos y condiciones</a></p></div>')


def pie():
    ciudades_pie = "".join(f'<a href="/ciudades/{s}/">Inmuebles en {e(n)}</a>' for s, n in sorted({(c['ciudad_slug'], c['ciudad']) for c in conjuntos}))
    return f"""<footer class="pie"><div class="wrap">
<div><img src="/img/logo-h.webp" alt="PETRA" width="115" height="20" loading="lazy"><p>Cada edificio, conectado. Toda la oferta inmobiliaria de tu conjunto en un solo canal: WhatsApp.</p></div>
<div><b>Inmuebles</b><a href="/#buscar">Buscar inmueble</a><a href="/inmobiliaria/">Disponibles hoy</a><a href="/recien-publicados/">Recién publicados</a><a href="/cuanto-cuesta/">Cuánto cuesta</a><a href="/conjuntos/">Edificios conectados</a>{ciudades_pie}</div>
<div><b>PETRA</b><a href="/#como-funciona">Cómo funciona</a><a href="/#propietarios">Propietarios</a><a href="/#agentes">Agentes PETRA</a><a href="/capacitacion/">Capacitación de Agentes</a><a href="/#preguntas">Preguntas frecuentes</a></div>
<div><b>Contacto</b><span>WhatsApp {e(S['telefono_visible'])}</span><br><span>{e(cap(S['horario']))}</span></div>
{pie_legal()}
</div></footer>"""


def vrec_html(excl=""):
    """Fila «Vistos recientemente»: la llena el navegador con lo que la persona abrió (se guarda solo en su equipo)."""
    return (f'<section class="vrec" hidden data-excl="{e(excl)}" aria-labelledby="vrec-t{e(excl)}"><div class="vrec-h"><h2 id="vrec-t{e(excl)}">{icono("historial")}Vistos <em>recientemente</em></h2>'
            '<button type="button" class="vrec-b">Borrar</button></div><div class="vrec-l" tabindex="0" role="region" aria-label="Inmuebles vistos recientemente"></div></section>')


def alerta_banner(lugar):
    """Franja «Avísame»: abre el formulario de alerta para ese conjunto o zona."""
    return (f'<div class="alb"><span class="alb-i">{icono("campana")}</span><p><b>¿No encuentras lo que buscas en {e(lugar)}?</b>'
            f'<span>Cuéntanos qué necesitas y te avisamos por WhatsApp apenas llegue algo.</span></p>'
            f'<button type="button" class="alb-b" data-alerta="{e(lugar)}">{icono("campana")}Avísame</button></div>')


def agenda_form():
    """«Agendar visita»: la persona elige día y franja y se arma el mensaje de WhatsApp. No guarda datos."""
    base = "\n".join(x for x in re.search(r"<style>(.*?)</style>", pub_form(), re.S).group(1).split("\n") if x.startswith((".pubf", "@media")))
    return f"""<dialog id="agf" aria-labelledby="agf-t"><form method="dialog" class="pubf-c" novalidate>
<button type="submit" value="x" class="pubf-x" aria-label="Cerrar" formnovalidate>×</button>
<p class="pubf-k">Agendar visita</p><h2 id="agf-t">¿Cuándo te gustaría ir?</h2>
<p class="pubf-s">Elige el día y la franja que prefieres. Te confirmamos por WhatsApp si se puede.</p>
<fieldset class="pubf-op agf-d"><legend>Día *</legend></fieldset>
<fieldset class="pubf-op"><legend>Franja</legend>
<label><input type="radio" name="fr" value="en la mañana"><span>Mañana</span></label>
<label><input type="radio" name="fr" value="en la tarde"><span>Tarde</span></label>
<label><input type="radio" name="fr" value="" checked><span>Cualquier hora</span></label></fieldset>
<div class="pubf-g"><label class="pubf-w">Tu nombre<input name="nombre" autocomplete="given-name" placeholder="Opcional"></label></div>
<p class="pubf-e" role="alert" hidden>Falta elegir el día.</p>
<button type="button" class="pubf-ok">{WA_SVG}<span>Enviar por WhatsApp</span></button>
<button type="button" class="agf-sin">Prefiero que me propongan horarios</button>
<p class="pubf-n">No guardamos estos datos: solo arman el mensaje que tú envías.</p>
</form></dialog>
<style>
#agf{{border:0;padding:0;border-radius:26px;width:min(520px,calc(100% - 24px));max-height:calc(100dvh - 24px);box-shadow:0 30px 80px rgba(0,21,16,.45);color:#0F2A22}}
#agf::backdrop{{background:rgba(0,21,16,.6);backdrop-filter:blur(3px)}}
#agf h2{{margin:0 0 6px;font-size:23px;line-height:1.15;color:#0B3B2C}}
{base}
.agf-d span{{text-align:center;min-width:64px}}.agf-d small{{display:block;font-size:11px;font-weight:600;opacity:.8}}
.agf-sin{{display:block;margin:10px auto 0;background:none;border:0;font:inherit;font-weight:700;font-size:14px;color:#0B3B2C;text-decoration:underline;cursor:pointer;padding:6px}}
@media (max-width:480px){{#agf h2{{font-size:20px}}#agf .pubf-s{{margin-bottom:12px}}.agf-d{{display:grid!important;grid-template-columns:repeat(4,1fr);gap:6px!important}}.agf-d span{{display:block;padding:7px 4px;min-width:0;font-size:13px;border-width:1.5px;border-radius:14px;white-space:nowrap}}#agf .pubf-op{{margin-bottom:10px}}#agf .pubf-op span{{padding:7px 12px}}}}
</style>
<script>(function(){{var d=document.getElementById('agf');if(!d||!d.showModal)return;var f=d.querySelector('form'),er=d.querySelector('.pubf-e'),A=null,DS=d.querySelector('.agf-d');
var fu=(new URLSearchParams(location.search).get('fuente')||'').toLowerCase();
function bog(t,o){{return new Intl.DateTimeFormat('es-CO',Object.assign({{timeZone:'America/Bogota'}},o)).format(t)}}
function dias(){{var h=+bog(new Date(),{{hour:'numeric',hourCycle:'h23'}}),k0=h<15?0:1,html='<legend>Día *</legend>';
 for(var k=k0;k<k0+7;k++){{var t=new Date(Date.now()+k*864e5),wd=bog(t,{{weekday:'long'}}),dm=bog(t,{{day:'numeric',month:'long'}}),et=k==0?'Hoy':k==1?'Mañana':wd.charAt(0).toUpperCase()+wd.slice(1,3);
  html+='<label><input type="radio" name="dia" value="'+(k==0?'hoy, ':k==1?'mañana, ':'el ')+wd+' '+dm+'"><span>'+et+'<small>'+((window.petraFest||[]).indexOf(new Intl.DateTimeFormat('en-CA',{{timeZone:'America/Bogota'}}).format(t))>-1?'Festivo':bog(t,{{day:'numeric',month:'short'}}).replace('.','').replace(' de ',' '))+'</small></span></label>'}}
 DS.innerHTML=html}}
function texto(){{try{{return new URL(A.href).searchParams.get('text')||''}}catch(e){{return ''}}}}
function num(){{var m=A.href.match(/wa[.]me[/]([0-9]+)/);return m?m[1]:'{S["whatsapp"]}'}}
function ir(msg,dia,fr){{window.gtag&&gtag('event','whatsapp_click',{{conjunto:A.dataset.conjunto||'',inmueble:A.dataset.inmueble||'',operacion:A.dataset.op||'',tipo_pagina:document.body.dataset.pagina||'',fuente:fu||'web',transport_type:'beacon'}});
 window.gtag&&gtag('event','agendar_visita',{{inmueble:A.dataset.inmueble||'',con_dia:dia?'si':'no',franja:fr||'cualquiera'}});
 window.open('https://wa.me/'+num()+'?text='+encodeURIComponent(msg),'_blank','noopener');d.close()}}
document.addEventListener('click',function(ev){{var a=ev.target.closest&&ev.target.closest('a.agv');if(!a)return;ev.preventDefault();ev.stopPropagation();A=a;dias();er.hidden=true;d.showModal();window.gtag&&gtag('event','agendar_abrir',{{inmueble:a.dataset.inmueble||''}})}},true);
d.addEventListener('click',function(ev){{if(ev.target===d)d.close()}});f.addEventListener('change',function(){{if(f.querySelector('input[name=dia]:checked'))er.hidden=true}});
d.querySelector('.pubf-ok').addEventListener('click',function(){{var di=f.querySelector('input[name=dia]:checked');er.hidden=!!di;if(!di)return;
 var fr=f.querySelector('input[name=fr]:checked').value,t=texto(),p='Me gustaría ir '+di.value+(fr?' '+fr:', a cualquier hora')+'. ¿Me confirman si se puede?';
 t=t.indexOf('¿Qué días y horas tienen disponibles?')>-1?t.replace('¿Qué días y horas tienen disponibles?',p):t+' '+p;
 var n=f.nombre.value.trim();if(n)t+=' Mi nombre es '+n+'.';ir(t,true,fr)}});
d.querySelector('.agf-sin').addEventListener('click',function(){{var t=texto(),n=f.nombre.value.trim();if(n)t+=' Mi nombre es '+n+'.';ir(t,false,'')}});
}})();</script>"""


def asb_form():
    """Asistente de búsqueda en 3 pasos (operación, ciudad, presupuesto) que abre /inmobiliaria con esos filtros."""
    base = "\n".join(x for x in re.search(r"<style>(.*?)</style>", pub_form(), re.S).group(1).split("\n") if x.startswith((".pubf", "@media")))
    css = base
    return ("""<dialog id="asb" aria-labelledby="asb-t"><form method="dialog" class="pubf-c" novalidate>
<button type="submit" value="x" class="pubf-x" aria-label="Cerrar" formnovalidate>×</button>
<p class="pubf-k">Asistente de búsqueda · <span class="asb-n">Paso 1 de 3</span></p>
<div class="asb-bar" aria-hidden="true"><i></i></div>
<h2 id="asb-t" tabindex="-1">¿Arriendo o compra?</h2>
<p class="pubf-s asb-s">Te mostramos solo lo que está disponible hoy.</p>
<div class="asb-o" role="group" aria-labelledby="asb-t"></div>
<p class="asb-nota" hidden></p>
<button type="button" class="asb-at" hidden>← Volver</button>
</form></dialog>
<style>
#asb{border:0;padding:0;border-radius:26px;width:min(500px,calc(100% - 24px));max-height:calc(100dvh - 24px);box-shadow:0 30px 80px rgba(0,21,16,.45);color:#0F2A22}
#asb::backdrop{background:rgba(0,21,16,.6);backdrop-filter:blur(3px)}
#asb h2{margin:0 0 6px;font-size:24px;line-height:1.15;color:#0B3B2C;padding-right:46px;outline:none}
"""
            + css +
            """
.asb-bar{height:6px;border-radius:9px;background:#E3EBDF;margin:2px 0 16px;overflow:hidden}.asb-bar i{display:block;height:100%;width:33.3%;background:#0B3B2C;border-radius:9px;transition:width .3s}
.asb-o{display:grid;gap:8px}
.asb-o button{display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;padding:14px 16px;border-radius:16px;border:2px solid #CFDCD5;background:#fff;font:inherit;font-weight:700;font-size:16px;color:#0B3B2C;cursor:pointer;text-align:left;transition:border-color .2s,background .2s}
.asb-o button:hover,.asb-o button:focus-visible{border-color:#0B3B2C;background:#F2FAE0;outline:none}
.asb-o button b{flex:none;font-size:13px;font-weight:800;padding:4px 10px;border-radius:999px;background:#C5F249;color:#0B3B2C;white-space:nowrap}
.asb-o .asb-t{border-style:dashed}
.asb-nota{margin:12px 0 0;font-size:13px;color:#4A5E57}
.asb-at{display:block;margin:12px auto 0;background:none;border:0;font:inherit;font-weight:700;font-size:14px;color:#0B3B2C;text-decoration:underline;cursor:pointer;padding:6px}.asb-at[hidden]{display:none}
@media (max-width:480px){#asb h2{font-size:21px}.asb-o button{padding:12px 14px;font-size:15px}}
</style>
<script>(function(){var d=document.getElementById('asb');if(!d||!d.showModal)return;
var O=d.querySelector('.asb-o'),T=d.querySelector('#asb-t'),S=d.querySelector('.asb-s'),N=d.querySelector('.asb-n'),B=d.querySelector('.asb-bar i'),NT=d.querySelector('.asb-nota'),AT=d.querySelector('.asb-at'),D=null,P=null,st={},paso=1;
var TOP={1:[1e6,15e5,2e6,3e6],0:[2e8,3e8,5e8,8e8]};
function traer(){return P||(P=fetch('/datos/asb.json?v=__V__').then(function(r){return r.json()}).then(function(j){D=j;return j}).catch(function(){P=null;return null}))}
function mil(v){return v>=1e8?'$'+Math.round(v/1e6)+' millones':'$'+String(v).replace(/[0-9](?=([0-9]{3})+$)/g,'$&.')}
function lista(){return D.i.filter(function(x){return x[0]==st.o&&(st.c<0||x[1]==st.c)&&(!(st.z>=0)||x[3]==st.z)})}
function bt(txt,n,fn,cl){var b=document.createElement('button');b.type='button';if(cl)b.className=cl;b.innerHTML='<span></span><b></b>';b.firstChild.textContent=txt;b.lastChild.textContent=n+(n==1?' inmueble':' inmuebles');b.addEventListener('click',fn);O.appendChild(b)}
function pinta(){O.innerHTML='';NT.hidden=true;AT.hidden=paso==1;N.textContent='Paso '+Math.floor(paso)+' de 3';B.style.width=(paso*33.34)+'%';
 if(paso==1){T.textContent='¿Arriendo o compra?';S.textContent='Te mostramos solo lo que está disponible hoy.';
  [[1,'Quiero arrendar'],[0,'Quiero comprar']].forEach(function(o){var n=D.i.filter(function(x){return x[0]==o[0]}).length;if(n)bt(o[1],n,function(){st.o=o[0];paso=2;pinta();ga('operacion',o[0]?'arriendo':'venta')})})}
 else if(paso==2){T.textContent='¿Dónde?';S.textContent=st.o?'Ciudades con inmuebles en arriendo hoy.':'Ciudades con inmuebles en venta hoy.';
  var k={};D.i.forEach(function(x){if(x[0]==st.o)k[x[1]]=(k[x[1]]||0)+1});
  Object.keys(k).sort(function(a,b){return k[b]-k[a]}).forEach(function(ci){bt(D.c[ci][1],k[ci],function(){st.c=+ci;st.z=-1;ga('ciudad',D.c[ci][0]);
   var zk={};D.i.forEach(function(x){if(x[0]==st.o&&x[1]==st.c&&x[3]>=0)zk[x[3]]=(zk[x[3]]||0)+1});st.p25=Object.keys(zk).length>1;if(st.p25){st.zk=zk;paso=2.5}else paso=3;pinta()})});
  var t=0;for(var z in k)t+=k[z];if(Object.keys(k).length>1)bt('Cualquier ciudad',t,function(){st.c=-1;st.z=-1;st.p25=0;paso=3;pinta();ga('ciudad','todas')},'asb-t')}
 else if(paso==2.5){T.textContent='¿En qué zona de '+D.c[st.c][1]+'?';S.textContent='Zonas con inmuebles '+(st.o?'en arriendo':'en venta')+' hoy.';
  var tc=D.i.filter(function(x){return x[0]==st.o&&x[1]==st.c}).length;bt('Toda '+D.c[st.c][1],tc,function(){st.z=-1;paso=3;pinta();ga('zona','toda')},'asb-t');
  Object.keys(st.zk).sort(function(a,b){return st.zk[b]-st.zk[a]}).forEach(function(zi){bt(D.z[zi][1],st.zk[zi],function(){st.z=+zi;paso=3;pinta();ga('zona',D.z[zi][0])})})}
 else{T.textContent='¿Cuál es tu presupuesto?';S.textContent=st.o?'Valor máximo del arriendo al mes.':'Valor máximo de compra.';
  var L=lista(),cp=L.filter(function(x){return x[2]}),vistos=-1;
  TOP[st.o].forEach(function(m){var n=cp.filter(function(x){return x[2]<=m}).length;if(n&&n>vistos){vistos=n;bt('Hasta '+mil(m),n,function(){ir(m)})}});
  bt('No tengo un tope',L.length,function(){ir(0)},'asb-t');
  var sp=L.length-cp.length;if(sp&&cp.length){NT.hidden=false;NT.textContent=sp+(sp==1?' inmueble tiene':' inmuebles tienen')+' precio por consultar: los ves si eliges «No tengo un tope».'}}
 T.focus()}
function ga(p,v){window.gtag&&gtag('event','asistente_paso',{paso:p,valor:String(v)})}
function ir(m){var q=new URLSearchParams();q.set('op',st.o?'arriendo':'venta');if(st.z>=0)q.set('zona',D.z[st.z][0]);else if(st.c>=0)q.set('ciudad',D.c[st.c][0]);if(m)q.set('max',m);
 window.gtag&&gtag('event','asistente_ver',{operacion:st.o?'arriendo':'venta',ciudad:st.c>=0?D.c[st.c][0]:'todas',zona:st.z>=0?D.z[st.z][0]:'',max:m||0,transport_type:'beacon'});
 location.href='/inmobiliaria/?'+q.toString()+'#resultados-asb'}
AT.addEventListener('click',function(){paso=paso==3&&st.p25?2.5:paso==2.5?2:paso-1;pinta()});
d.addEventListener('click',function(ev){if(ev.target===d)d.close()});
function abrir(){st={};paso=1;var m=document.getElementById('menu-m');if(m&&!m.hidden){var t=document.querySelector('[aria-controls="menu-m"]');t?t.click():m.hidden=true}
 O.innerHTML='<p class="asb-nota">Cargando…</p>';if(!d.open)d.showModal();window.gtag&&gtag('event','asistente_abrir',{tipo_pagina:document.body.dataset.pagina||''});
 traer().then(function(j){if(!j){O.innerHTML='<p class="asb-nota">No pudimos cargar los datos. Intenta de nuevo.</p>';return}pinta()})}
document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('[data-asb]');if(!a)return;ev.preventDefault();abrir()});
if(location.hash=='#asistente'){history.replaceState(null,'',location.pathname+location.search);abrir()}
document.querySelectorAll('[data-asb]').forEach(function(a){a.addEventListener('pointerenter',traer,{once:true});a.addEventListener('focus',traer,{once:true})});
})();</script>""").replace("__V__", ASB_V)


def alerta_form():
    """Formulario «Avísame»: arma el mensaje y lo abre en WhatsApp. No guarda datos."""
    base = "\n".join(x for x in re.search(r"<style>(.*?)</style>", pub_form(), re.S).group(1).split("\n") if x.startswith((".pubf", "@media")))
    return f"""<dialog id="alf" aria-labelledby="alf-t"><form method="dialog" class="pubf-c" novalidate>
<button type="submit" value="x" class="pubf-x" aria-label="Cerrar" formnovalidate>×</button>
<p class="pubf-k">Alerta por WhatsApp</p><h2 id="alf-t">Te avisamos cuando llegue algo en <span class="alf-l"></span></h2>
<p class="pubf-s">Elige lo que buscas. Los campos con * son obligatorios.</p>
<fieldset class="pubf-op"><legend>¿Qué buscas? *</legend>
<label><input type="radio" name="op" value="arriendo" required><span>Arriendo</span></label>
<label><input type="radio" name="op" value="compra"><span>Compra</span></label></fieldset>
<div class="pubf-g">
<label>Tipo de inmueble<select name="tipo"><option value="">Cualquiera</option><option>Apartamento</option><option>Casa</option><option>Apartaestudio</option><option>Local</option><option>Oficina</option></select></label>
<label>Habitaciones<select name="hab"><option value="">Cualquiera</option><option>1</option><option>2</option><option value="3 o más">3 o más</option></select></label>
<label>Presupuesto máximo<input name="precio" inputmode="numeric" autocomplete="off" placeholder="$ (opcional)"></label>
<label>Tu nombre<input name="nombre" autocomplete="given-name" placeholder="Opcional"></label>
</div>
<p class="pubf-e" role="alert" hidden>Falta elegir si buscas arriendo o compra.</p>
<button type="button" class="pubf-ok">{WA_SVG}<span>Activar alerta por WhatsApp</span></button>
<p class="pubf-n">No guardamos estos datos: solo arman el mensaje que tú envías.</p>
</form></dialog>
<style>
#alf{{border:0;padding:0;border-radius:26px;width:min(520px,calc(100% - 24px));max-height:calc(100dvh - 24px);box-shadow:0 30px 80px rgba(0,21,16,.45);color:#0F2A22}}
#alf::backdrop{{background:rgba(0,21,16,.6);backdrop-filter:blur(3px)}}
#alf h2{{margin:0 0 6px;font-size:23px;line-height:1.15;color:#0B3B2C}}
#alf .pubf-g label:nth-child(2){{grid-column:auto}}
{base}
@media (max-width:480px){{#alf h2{{font-size:20px}}}}
</style>
<script>(function(){{var d=document.getElementById('alf');if(!d||!d.showModal)return;var f=d.querySelector('form'),er=d.querySelector('.pubf-e'),lg='';
function num(v){{return (v||'').replace(/\\D/g,'')}}
var pr=f.precio;pr.addEventListener('input',function(){{var n=num(pr.value);pr.value=n?'$'+(+n).toLocaleString('es-CO'):''}});
document.addEventListener('click',function(ev){{var a=ev.target.closest&&ev.target.closest('[data-alerta]');if(!a)return;ev.preventDefault();lg=a.dataset.alerta;d.querySelector('.alf-l').textContent=lg;er.hidden=true;
 var D=a.dataset;if(D.alOp!==undefined){{f.querySelectorAll('input[name=op]').forEach(function(x){{x.checked=x.value==D.alOp}});f.tipo.value=D.alTipo||'';f.hab.value=D.alHab||'';pr.value=D.alMax?'$'+(+D.alMax).toLocaleString('es-CO'):''}}
 d.showModal();window.gtag&&gtag('event','alerta_abrir',{{lugar:lg,origen:D.alOrigen||''}})}});
d.addEventListener('click',function(ev){{if(ev.target===d)d.close()}});f.addEventListener('change',function(){{if(f.querySelector('input[name=op]:checked'))er.hidden=true}});
d.querySelector('.pubf-ok').addEventListener('click',function(){{
 var op=f.querySelector('input[name=op]:checked');er.hidden=!!op;if(!op)return;
 var L=['Hola PETRA, quiero que me avisen cuando haya un inmueble en '+(op.value=='compra'?'venta':'arriendo')+' en '+lg+'.'];
 if(f.tipo.value)L.push('• Tipo: '+f.tipo.value);if(f.hab.value)L.push('• Habitaciones: '+f.hab.value);
 if(num(f.precio.value))L.push('• Presupuesto máximo: '+f.precio.value);if(f.nombre.value.trim())L.push('• Mi nombre: '+f.nombre.value.trim());
 L.push('(Lo envío desde soypetra.com)');
 window.gtag&&gtag('event','alerta_enviar',{{lugar:lg,operacion:op.value}});
 window.open('https://wa.me/{S["whatsapp"]}?text='+encodeURIComponent(L.join('\\n')),'_blank','noopener');d.close()}});
}})();</script>"""


def pub_form():
    """Formulario «Publica tu inmueble»: arma el mensaje y lo abre en WhatsApp. No guarda datos."""
    nombres = sorted({c["nombre"] for c in conjuntos}, key=lambda x: slug(x))
    ops = "".join(f'<option value="{e(n)}">' for n in nombres)
    return f"""<dialog id="pubf" aria-labelledby="pubf-t"><form method="dialog" class="pubf-c" novalidate>
<button type="submit" value="x" class="pubf-x" aria-label="Cerrar" formnovalidate>×</button>
<p class="pubf-k">Propietarios</p><h2 id="pubf-t">Publica tu inmueble con PETRA</h2>
<p class="pubf-s">Llena lo que sepas y te escribimos por WhatsApp. Los campos con * son obligatorios.</p>
<fieldset class="pubf-op"><legend>¿Qué quieres hacer? *</legend>
<label><input type="radio" name="op" value="arrendar" required><span>Arrendar</span></label>
<label><input type="radio" name="op" value="vender"><span>Vender</span></label>
<label><input type="radio" name="op" value="que PETRA lo administre"><span>Que lo administren</span></label></fieldset>
<div class="pubf-g">
<label>Tipo de inmueble *<select name="tipo" required><option value="">Elige…</option><option>Apartamento</option><option>Casa</option><option>Apartaestudio</option><option>Local</option><option>Oficina</option><option>Parqueadero</option><option>Otro</option></select></label>
<label>Conjunto o edificio *<input name="conj" list="pubf-l" required autocomplete="off" placeholder="Escribe el nombre"><datalist id="pubf-l">{ops}</datalist></label>
<label>Precio que esperas<input name="precio" inputmode="numeric" autocomplete="off" placeholder="$ (opcional)"></label>
<label>Área en m²<input name="m2" inputmode="numeric" autocomplete="off" placeholder="Opcional"></label>
<label>Habitaciones<input name="hab" inputmode="numeric" autocomplete="off" placeholder="Opcional"></label>
<label>Baños<input name="banos" inputmode="numeric" autocomplete="off" placeholder="Opcional"></label>
<label class="pubf-w">Tu nombre<input name="nombre" autocomplete="given-name" placeholder="Opcional"></label>
</div>
<p class="pubf-e" role="alert" hidden>Falta elegir qué quieres hacer, el tipo y el conjunto.</p>
<button type="button" class="pubf-ok">{WA_SVG}<span>Enviar por WhatsApp</span></button>
<p class="pubf-n">No guardamos estos datos: solo arman el mensaje que tú envías.</p>
</form></dialog>
<style>
#pubf{{border:0;padding:0;border-radius:26px;width:min(560px,calc(100% - 24px));max-height:calc(100dvh - 24px);box-shadow:0 30px 80px rgba(0,21,16,.45);color:#0F2A22}}
#pubf::backdrop{{background:rgba(0,21,16,.6);backdrop-filter:blur(3px)}}
.pubf-c{{position:relative;padding:28px 26px 22px;background:#F7F5EE}}
.pubf-x{{position:absolute;top:12px;right:14px;width:38px;height:38px;border-radius:50%;border:0;background:#0B3B2C;color:#C5F249;font-size:24px;line-height:1;cursor:pointer}}
.pubf-k{{display:inline-block;margin:0 0 8px;padding:4px 12px;border-radius:999px;background:#C5F249;color:#0B3B2C;font-weight:800;font-size:12px}}
#pubf h2{{margin:0 0 6px;font-size:24px;line-height:1.15;color:#0B3B2C}}
.pubf-s{{margin:0 0 16px;color:#4A5E57;font-size:14px}}
.pubf-op{{border:0;margin:0 0 14px;padding:0;display:flex;flex-wrap:wrap;gap:8px}}
.pubf-op legend{{font-weight:800;font-size:14px;margin-bottom:8px;padding:0}}
.pubf-op label{{cursor:pointer}}.pubf-op input{{position:absolute;opacity:0;pointer-events:none}}
.pubf-op span{{display:inline-block;padding:9px 16px;border-radius:999px;border:2px solid #0B3B2C;font-weight:700;font-size:14px;transition:background .2s,color .2s}}
.pubf-op input:checked+span{{background:#0B3B2C;color:#C5F249}}.pubf-op input:focus-visible+span{{outline:3px solid #E87C48;outline-offset:2px}}
.pubf-g{{display:grid;grid-template-columns:1fr 1fr;gap:10px 12px}}
.pubf-g label{{display:flex;flex-direction:column;gap:5px;font-weight:700;font-size:13px}}
.pubf-g label:nth-child(2),.pubf-w{{grid-column:1/-1}}
.pubf-g input,.pubf-g select{{font:inherit;font-weight:500;font-size:15px;padding:11px 12px;border-radius:12px;border:1.5px solid #CFDCD5;background:#fff;color:#0F2A22;width:100%;box-sizing:border-box}}
.pubf-g input:focus,.pubf-g select:focus{{outline:none;border-color:#0B3B2C;box-shadow:0 0 0 3px rgba(197,242,73,.6)}}
.pubf-g .bad{{border-color:#D9692F;box-shadow:0 0 0 3px rgba(232,124,72,.25)}}
.pubf-e{{margin:12px 0 0;color:#B4471A;font-weight:700;font-size:14px}}
.pubf-ok{{margin-top:16px;width:100%;display:flex;align-items:center;justify-content:center;gap:10px;padding:15px;border:0;border-radius:999px;background:#25D366;color:#fff;font:inherit;font-weight:800;font-size:16px;cursor:pointer;box-shadow:0 10px 24px rgba(37,211,102,.35);transition:transform .2s}}
.pubf-ok:hover{{transform:translateY(-2px)}}.pubf-ok svg{{width:22px;height:22px;fill:#fff}}
.pubf-n{{margin:10px 0 0;text-align:center;font-size:12px;color:#6B7C75}}
@media (max-width:480px){{.pubf-c{{padding:24px 18px 18px}}#pubf h2{{font-size:21px}}}}
</style>
<script>(function(){{var d=document.getElementById('pubf');if(!d||!d.showModal)return;var f=d.querySelector('form'),er=d.querySelector('.pubf-e');
function num(v){{return (v||'').replace(/\\D/g,'')}}
var pr=f.precio;pr.addEventListener('input',function(){{var n=num(pr.value);pr.value=n?'$'+(+n).toLocaleString('es-CO'):''}});
document.querySelectorAll('[data-pubf]').forEach(function(a){{a.addEventListener('click',function(ev){{ev.preventDefault();ev.stopPropagation();er.hidden=true;d.showModal();window.gtag&&gtag('event','publicar_form_abrir',{{}})}},true)}});
d.addEventListener('click',function(ev){{if(ev.target===d)d.close()}});
d.querySelector('.pubf-ok').addEventListener('click',function(){{
 var op=f.querySelector('input[name=op]:checked'),ok=true;[f.tipo,f.conj].forEach(function(x){{var b=!x.value.trim();x.classList.toggle('bad',b);if(b)ok=false}});
 if(!op)ok=false;er.hidden=ok;if(!ok)return;
 var L=['Hola PETRA, quiero '+op.value+' mi inmueble.','• Tipo: '+f.tipo.value,'• Conjunto: '+f.conj.value.trim()];
 if(num(f.precio.value))L.push('• Precio que espero: '+f.precio.value);if(num(f.m2.value))L.push('• Área: '+num(f.m2.value)+' m²');
 if(num(f.hab.value))L.push('• Habitaciones: '+num(f.hab.value));if(num(f.banos.value))L.push('• Baños: '+num(f.banos.value));
 if(f.nombre.value.trim())L.push('• Mi nombre: '+f.nombre.value.trim());L.push('(Lo envío desde soypetra.com)');
 window.gtag&&gtag('event','publicar_form_enviar',{{operacion:op.value,tipo:f.tipo.value}});
 window.open('https://wa.me/{NUM_PETRA}?text='+encodeURIComponent(L.join('\\n')),'_blank','noopener');d.close()}});
}})();</script>"""


VOLVER_JS = """<style>.vbq{display:inline-flex;align-items:center;gap:8px;margin:10px 0 4px;padding:9px 16px 9px 12px;border-radius:999px;background:#0B3B2C;color:#E8F5D9;font-weight:700;font-size:14px;text-decoration:none;max-width:100%;box-shadow:0 6px 16px rgba(0,21,16,.18)}
.vbq span{white-space:nowrap;flex:none}.vbq b{color:#C5F249;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}@media (max-width:480px){.vbq{font-size:13px;padding:8px 14px 8px 10px}}.vbq svg{flex:none;width:18px;height:18px}.vbq:hover{background:#114D3A}</style>
<script>(function(){try{var B=JSON.parse(sessionStorage.getItem('petraBusq')||'null');if(!B||!B.u||Date.now()-B.t>72e5)return;
var m=document.querySelector('main .miga')||document.querySelector('main');if(!m)return;var a=document.createElement('a');a.className='vbq';a.href=B.u;
a.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg><span>Volver a tu búsqueda</span>';
if(B.n){var b=document.createElement('b');b.textContent='· '+B.n;a.appendChild(b)}
a.addEventListener('click',function(){window.gtag&&gtag('event','volver_busqueda',{})});
m.parentNode.insertBefore(a,m)}catch(e){}})();</script>"""

NAVIDAD = """<style>
#nv-c{position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:1400}
#nv-b{position:fixed;left:18px;bottom:18px;z-index:1450;width:48px;height:48px;border-radius:50%;border:0;background:#0B3B2C;color:#C5F249;display:none;place-items:center;cursor:pointer;box-shadow:0 10px 24px rgba(0,21,16,.3);transition:transform .3s cubic-bezier(.2,.8,.3,1.6),background .3s}
#nv-b svg{width:26px;height:26px}
#nv-b:hover{transform:rotate(30deg) scale(1.1);background:#12543F}
#nv-b[aria-pressed=false]{color:#8FA39A;background:#1C2B25}
@media (min-width:1080px){#nv-b.si{display:grid}}
#nv-s{position:fixed;left:76px;bottom:18px;z-index:1450;width:48px;height:48px;border-radius:50%;border:0;background:#0B3B2C;color:#C5F249;display:grid;place-items:center;cursor:pointer;box-shadow:0 10px 24px rgba(0,21,16,.3);transition:transform .3s cubic-bezier(.2,.8,.3,1.6),background .3s}
#nv-s svg{width:24px;height:24px}
#nv-s:hover{transform:scale(1.1);background:#12543F}
#nv-s[aria-pressed=false]{color:#8FA39A;background:#1C2B25}
#nv-s.suena svg .on{animation:nv-onda 1.2s ease-in-out infinite}
@keyframes nv-onda{50%{opacity:.25}}
@media (max-width:1079px){#nv-s{left:12px;bottom:84px;width:42px;height:42px}#nv-s svg{width:20px;height:20px}}
@media (min-width:1080px){#nv-b,#nv-s{left:auto;right:16px;width:42px;height:42px}#nv-b{bottom:16px}#nv-s{bottom:66px}#nv-b svg{width:22px;height:22px}#nv-s svg{width:20px;height:20px}}
</style>
<script>
(function(){
 var d=new Date(),m=d.getMonth(),dia=d.getDate();
 if(!((m==11&&dia>=1)||(m==0&&dia<=6)))return;
 if(matchMedia('(prefers-reduced-motion:reduce)').matches)return;
 var cv=document.createElement('canvas');cv.id='nv-c';cv.setAttribute('aria-hidden','true');document.body.appendChild(cv);
 var b=document.createElement('button');b.id='nv-b';b.type='button';b.className='si';b.title='Efecto de Navidad';b.setAttribute('aria-label','Encender o apagar el efecto de Navidad');
 b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v20M3.3 7l17.4 10M3.3 17L20.7 7M9 4l3 2 3-2M9 20l3-2 3 2M4.5 10.2l.9-3.5 3.4.7M19.5 13.8l-.9 3.5-3.4-.7M4.5 13.8l.9 3.5 3.4-.7M19.5 10.2l-.9-3.5-3.4.7"/></svg>';
 document.body.appendChild(b);
 var on=localStorage.getItem('petraNavidad')!=='0',x=cv.getContext('2d'),W=0,H=0,R=1,P=[],mx=-999,my=-999,raf=0,t0=0;
 var movil=!matchMedia('(min-width:1080px)').matches,N=movil?16:36;
 var TIPOS=['copo','copo','copo','copo','estrella','estrella','regalo','regalo','bola'];
 var COL={copo:['#9EC5E8','#B9D7F0','#C5F249'],estrella:['#F2C40F','#FFD84A'],regalo:['#E0262B','#1E9A2E','#EE6A3C','#0B3B2C'],bola:['#E0262B','#F2C40F','#1E9A2E','#7C3AED']};
 function nueva(p,arriba){var t=TIPOS[Math.random()*TIPOS.length|0],c=COL[t];p=p||{};p.t=t;p.c=c[Math.random()*c.length|0];p.z=((t=='copo'?9:15)+Math.random()*(t=='copo'?11:13))*(movil?.8:1);p.x=Math.random()*W;p.y=arriba?-30-Math.random()*H*.3:Math.random()*H;p.v=.35+Math.random()*.75;p.a=Math.random()*6.28;p.va=(Math.random()-.5)*.02;p.s=Math.random()*6.28;p.vs=.008+Math.random()*.012;p.dx=0;p.al=.55+Math.random()*.4;return p}
 function med(){R=Math.min(devicePixelRatio||1,2);W=innerWidth;H=innerHeight;cv.width=W*R;cv.height=H*R;x.setTransform(R,0,0,R,0,0)}
 function copo(z){x.lineWidth=Math.max(1.4,z/8);x.lineCap='round';for(var i=0;i<6;i++){x.rotate(1.047);x.beginPath();x.moveTo(0,0);x.lineTo(0,-z/2);x.moveTo(0,-z/3.2);x.lineTo(z/7,-z/2.4);x.moveTo(0,-z/3.2);x.lineTo(-z/7,-z/2.4);x.stroke()}}
 function estrella(z){x.beginPath();for(var i=0;i<10;i++){var r=i%2?z/4.4:z/2,a=i*.628-1.571;x.lineTo(Math.cos(a)*r,Math.sin(a)*r)}x.closePath();x.fill()}
 function regalo(z,c){var h=z/2;x.fillStyle=c;x.fillRect(-h,-h*.6,z,z*.8);x.fillRect(-h*1.1,-h*.85,z*1.1,z*.28);x.fillStyle=c=='#0B3B2C'||c=='#1E9A2E'?'#C5F249':'#FFD84A';x.fillRect(-z*.08,-h*.85,z*.16,z*1.05);x.beginPath();x.ellipse(-z*.16,-h*.95,z*.16,z*.09,-.5,0,6.28);x.ellipse(z*.16,-h*.95,z*.16,z*.09,.5,0,6.28);x.fill()}
 function bola(z,c){var r=z/2.3;x.fillStyle=c;x.beginPath();x.arc(0,0,r,0,6.28);x.fill();x.fillStyle='rgba(255,255,255,.55)';x.beginPath();x.arc(-r*.35,-r*.35,r*.28,0,6.28);x.fill();x.fillStyle='#C9A227';x.fillRect(-r*.3,-r*1.25,r*.6,r*.35)}
 function paso(t){raf=requestAnimationFrame(paso);var dt=Math.min(3,(t-(t0||t))/16.7);t0=t;x.clearRect(0,0,W,H);
  for(var i=0;i<P.length;i++){var p=P[i];p.s+=p.vs*dt;p.a+=p.va*dt;var ex=p.x-mx,ey=p.y-my,dd=ex*ex+ey*ey;if(dd<8100){var f=(1-Math.sqrt(dd)/90)*2.4;p.dx+=ex/(Math.sqrt(dd)+1)*f}p.dx*=.94;p.x+=(Math.sin(p.s)*.5+p.dx)*dt;p.y+=p.v*dt;if(p.y>H+30||p.x<-40||p.x>W+40)nueva(p,true);
   x.save();x.globalAlpha=p.al;x.translate(p.x,p.y);x.rotate(p.t=='copo'||p.t=='estrella'?p.a:Math.sin(p.s)*.35);x.fillStyle=p.c;x.strokeStyle=p.c;
   if(p.t=='copo')copo(p.z);else if(p.t=='estrella'){x.shadowColor=p.c;x.shadowBlur=8;estrella(p.z)}else if(p.t=='regalo')regalo(p.z,p.c);else bola(p.z,p.c);x.restore()}}
 function inicia(){if(raf)return;med();if(!P.length)for(var i=0;i<N;i++)P.push(nueva(null,false));cv.style.display='';t0=0;raf=requestAnimationFrame(paso)}
 function para(){cancelAnimationFrame(raf);raf=0;x.clearRect(0,0,W,H);cv.style.display='none'}
 function pinta(){b.setAttribute('aria-pressed',on);if(on&&!document.hidden)inicia();else para()}
 b.addEventListener('click',function(){on=!on;localStorage.setItem('petraNavidad',on?'1':'0');pinta()});
 addEventListener('resize',function(){if(raf)med()});
 addEventListener('mousemove',function(e){mx=e.clientX;my=e.clientY},{passive:true});
 document.addEventListener('mouseleave',function(){mx=my=-999});
 document.addEventListener('visibilitychange',pinta);
 pinta();
})();
</script>
<script>
(function(){
 var d=new Date(),m=d.getMonth(),dia=d.getDate();
 if(!((m==11&&dia>=1)||(m==0&&dia<=6)))return;
 var AC=window.AudioContext||window.webkitAudioContext;if(!AC)return;
 var VOL=.04,on=localStorage.getItem('petraSonido')==='1',ctx=null,mus=null,fx=null,vueltas=null,arrancado=false;
 var b=document.createElement('button');b.id='nv-s';b.type='button';b.title='Música navideña';b.setAttribute('aria-label','Encender o apagar la música navideña');
 b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9h4l5-4v14l-5-4H4z" fill="currentColor" stroke="none"/><path class="on" d="M16 9a4 4 0 0 1 0 6M18.5 6.5a7.5 7.5 0 0 1 0 11"/><path class="off" d="M16 9l5 6M21 9l-5 6"/></svg>';
 document.body.appendChild(b);
 function icono(){b.setAttribute('aria-pressed',on);b.querySelector('.on').style.display=on?'':'none';b.querySelector('.off').style.display=on?'none':'';b.classList.toggle('suena',on&&!!mus&&!!ctx&&ctx.state==='running')}
 // notas (melodías tradicionales de dominio público: Jingle Bells, We Wish You a Merry Christmas)
 var F={C4:261.6,D4:293.7,E4:329.6,F4:349.2,'F#4':370,G4:392,A4:440,B4:493.9,C5:523.3,D5:587.3,E5:659.3,F5:698.5,'F#5':740,G5:784,A5:880,B5:987.8,C6:1046.5,D6:1174.7,E6:1318.5,G6:1568,A6:1760};
 var JB='E5 1,E5 1,E5 2,E5 1,E5 1,E5 2,E5 1,G5 1,C5 1.5,D5 .5,E5 4,F5 1,F5 1,F5 1.5,F5 .5,F5 1,E5 1,E5 1,E5 .5,E5 .5,E5 1,D5 1,D5 1,E5 1,D5 2,G5 2,E5 1,E5 1,E5 2,E5 1,E5 1,E5 2,E5 1,G5 1,C5 1.5,D5 .5,E5 4,F5 1,F5 1,F5 1.5,F5 .5,F5 1,E5 1,E5 1,E5 .5,E5 .5,G5 1,G5 1,F5 1,D5 1,C5 4';
 var WW='D5 1,G5 1,G5 .5,A5 .5,G5 .5,F#5 .5,E5 1,E5 1,E5 1,A5 1,A5 .5,B5 .5,A5 .5,G5 .5,F#5 1,D5 1,D5 1,B5 1,B5 .5,C6 .5,B5 .5,A5 .5,G5 1,E5 1,D5 .5,D5 .5,E5 1,A5 1,F#5 1,G5 3';
 function sec(t){return t.split(',').map(function(x){x=x.split(' ');return [F[x[0]],+x[1]]})}
 var CANC=[[sec(JB),.42],[sec(WW),.5]],ci=0;
 function caja(dest,f,t,dur,vol){var o=ctx.createOscillator(),o2=ctx.createOscillator(),g=ctx.createGain();o.type='sine';o2.type='triangle';o.frequency.value=f;o2.frequency.value=f*2;var g2=ctx.createGain();g2.gain.value=.18;o2.connect(g2);g2.connect(g);o.connect(g);g.connect(dest);g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(vol,t+.008);g.gain.exponentialRampToValueAtTime(.0001,t+Math.max(.6,dur*1.8));o.start(t);o2.start(t);o.stop(t+Math.max(.7,dur*1.9));o2.stop(t+Math.max(.7,dur*1.9))}
 function cascabel(dest,t,vol){var n=ctx.sampleRate*.12,buf=ctx.createBuffer(1,n,ctx.sampleRate),c=buf.getChannelData(0);for(var i=0;i<n;i++)c[i]=(Math.random()*2-1)*Math.pow(1-i/n,3);var s=ctx.createBufferSource(),hp=ctx.createBiquadFilter(),g=ctx.createGain();hp.type='highpass';hp.frequency.value=6500;g.gain.value=vol;s.buffer=buf;s.connect(hp);hp.connect(g);g.connect(dest);s.start(t)}
 function tocar(){if(!on||!ctx||!mus)return;if(document.hidden||ctx.state!=='running'){vueltas=setTimeout(tocar,document.hidden?3000:400);return}var c=CANC[ci%CANC.length],bt=c[1],t=ctx.currentTime+.15,t0=t;ci++;
  c[0].forEach(function(n){caja(mus,n[0],t,n[1]*bt,.5);t+=n[1]*bt});
  if(ci%2==1){for(var x=t0;x<t;x+=bt)cascabel(mus,x,.12)}
  vueltas=setTimeout(tocar,(t-ctx.currentTime+4)*1000)}
 function asegura(){if(ctx)return;ctx=new AC();ctx.onstatechange=icono;fx=ctx.createGain();fx.gain.value=.09;fx.connect(ctx.destination)}
 function musica(){asegura();if(mus)mus.disconnect();mus=ctx.createGain();mus.gain.value=0;mus.connect(ctx.destination);if(ctx.state!=='running')ctx.resume();mus.gain.linearRampToValueAtTime(VOL,ctx.currentTime+1.5);clearTimeout(vueltas);arrancado=true;tocar()}
 function silencio(){clearTimeout(vueltas);if(mus){mus.disconnect();mus=null}}
 function campanita(){asegura();if(ctx.state!=='running'&&!document.hidden)ctx.resume();var t=ctx.currentTime,ns=[F.C6,F.E6,F.G6,F.A6,F.D6],a=ns[Math.random()*ns.length|0];caja(fx,a,t,.25,.6);caja(fx,a*1.5,t+.09,.3,.45);cascabel(fx,t,.25)}
 document.addEventListener('click',function(e){var el=e.target.closest&&e.target.closest('a,button,[role=button],[data-go],summary,label,select');if(el&&el.id!=='nv-s')campanita()},true);
 b.addEventListener('click',function(){on=!on;localStorage.setItem('petraSonido',on?'1':'0');if(on)musica();else silencio();icono()});
 document.addEventListener('visibilitychange',function(){if(!ctx)return;if(document.hidden)ctx.suspend();else ctx.resume()});
 icono();
 if(on){var ya=function(){['pointerdown','keydown'].forEach(function(ev){document.removeEventListener(ev,ya,true)});if(on&&!mus)musica()};['pointerdown','keydown'].forEach(function(ev){document.addEventListener(ev,ya,true)})}
})();
</script>"""


def documento(ruta, titulo, desc, main_html, ld=(), og_img=None, tipo_pagina="", og_tipo="website", head_extra="", css_extra=""):
    ld_html = "".join(jsonld(x) for x in ld)
    return f"""<!doctype html>
<html lang="es-CO">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{head_extra}
{meta_head(titulo, desc, ruta, og_img or S['og_imagen_defecto'], og_tipo)}
<meta name="theme-color" content="#001510">
<link rel="icon" type="image/png" href="/favicon.png">
<link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/img/apple-touch-icon.png"><meta name="apple-mobile-web-app-title" content="PETRA">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" media="print" data-m="all" onload="this.media=this.dataset.m"><noscript><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap"></noscript>
<style>{CSS}</style>{css_extra}
{ga_head()}
{ld_html}
</head>
<body data-pagina="{tipo_pagina}"{' class="app"' if tipo_pagina == "inicio" else ""}>
{encabezado(tipo_pagina)}
{main_html}
{pie()}
{JS}
{pub_form() if 'data-pubf' in main_html else ''}
{alerta_form() if 'data-alerta' in main_html else ''}
{agenda_form() if 'id="agv"' in main_html else ''}
{asb_form() if 'data-asb' in main_html else ''}
{pz_script() if 'data-pz=' in main_html else ''}
{VOLVER_JS if tipo_pagina == 'inmueble' else ''}
{NAVIDAD}
</body>
</html>
"""


def pagina(ruta, titulo, desc, cuerpo, ld=(), og_img=None, tipo_pagina="", og_tipo="website"):
    doc = documento(ruta, titulo, desc, f'<main class="wrap">\n{cuerpo}\n</main>', ld, og_img, tipo_pagina, og_tipo)
    assert doc.count("<h1") == 1, f"{ruta} debe tener un solo H1"
    escribir(ruta.lstrip("/") + "index.html", doc)
    PAGINAS.append((ruta, titulo, desc))


PAGINAS = []

# --------------------------------------------------------------- componentes

def titulo_inm(c, i):
    t = f"{i['tipo_txt']} en {i['operacion']} en {c['corto']}"
    t += f", {c['barrio']}" if c.get("barrio") else ""
    t += f", {c['ciudad']}"
    if i.get("habitaciones"):
        t += f" · {i['habitaciones']} hab"
    if i.get("m2"):
        t += f" · {i['m2']} m²"
    return t


# títulos únicos: si dos inmuebles quedan iguales, se agrega bloque/piso o la referencia
_cuenta = {}
for c, i in todos_inm:
    _cuenta[titulo_inm(c, i)] = _cuenta.get(titulo_inm(c, i), 0) + 1
for c, i in todos_inm:
    t = titulo_inm(c, i)
    if _cuenta[t] > 1:
        t += f" · {cap(i['ubic'])}" if i["ubic"] else f" · Código {i['codigo']}"
    i["titulo"] = t


def precio_txt(i):
    if i.get("precio"):
        return pesos(i["precio"]) + (" / mes" if i["operacion"] == "arriendo" else "")
    return None


def msg_inm(c, i):
    ub = f", {i['ubic']}" if i["ubic"] else ""
    return (f"Hola, vi {{origen}} el {i['tipo_txt'].lower()} en {i['operacion']} de "
            f"{c['corto']}{ub} (código {i['codigo']}). ¿Me das más información?")


ZOOM_JS = "<script>window.petraZoom=window.petraZoom||function(im,box,nav){var s=1,x=0,y=0,P={},d0=0,s0=1,b0=null,mv=0,ut=0,ux=0,uy=0;\n function ap(t){im.style.transition=t?'transform .2s':'none';im.style.transform='translate('+x+'px,'+y+'px) scale('+s+')';im.style.cursor=s>1?'grab':'zoom-in'}\n function lim(){var w=im.offsetWidth*(s-1)/2,h=im.offsetHeight*(s-1)/2;x=Math.max(-w,Math.min(w,x));y=Math.max(-h,Math.min(h,y))}\n function rel(cx,cy){var r=im.getBoundingClientRect();return [(cx-(r.left+r.width/2))/s,(cy-(r.top+r.height/2))/s]}\n function a(n,cx,cy){if(n<=1){s=1;x=0;y=0}else{var p=rel(cx,cy);x-=p[0]*(n-s);y-=p[1]*(n-s);s=n;lim()}ap(1)}\n im.addEventListener('pointerdown',function(e){e.preventDefault();im.setPointerCapture(e.pointerId);P[e.pointerId]=[e.clientX,e.clientY];mv=0;var k=Object.keys(P);\n  if(k.length==2){var A=P[k[0]],B=P[k[1]];d0=Math.hypot(A[0]-B[0],A[1]-B[1]);s0=s}b0=[e.clientX,e.clientY,x,y]});\n im.addEventListener('pointermove',function(e){if(!P[e.pointerId])return;P[e.pointerId]=[e.clientX,e.clientY];var k=Object.keys(P);\n  if(k.length==2&&d0){var A=P[k[0]],B=P[k[1]];s=Math.max(1,Math.min(4,s0*Math.hypot(A[0]-B[0],A[1]-B[1])/d0));if(s==1){x=0;y=0}lim();mv=1;ap()}\n  else if(k.length==1&&b0){var dx=e.clientX-b0[0],dy=e.clientY-b0[1];if(Math.abs(dx)+Math.abs(dy)>8)mv=1;if(s>1){x=b0[2]+dx;y=b0[3]+dy;lim();ap()}}});\n function up(e){if(!P[e.pointerId])return;delete P[e.pointerId];var k=Object.keys(P);\n  if(!k.length&&b0){var dx=e.clientX-b0[0],dy=e.clientY-b0[1];\n   if(s==1&&mv&&Math.abs(dx)>50&&Math.abs(dx)>Math.abs(dy)*1.3&&nav)nav(dx<0?1:-1);\n   else if(!mv){var t=Date.now();if(t-ut<320&&Math.hypot(e.clientX-ux,e.clientY-uy)<30){a(s>1?1:2.5,e.clientX,e.clientY);ut=0;window.gtag&&gtag('event','zoom_foto',{})}else{ut=t;ux=e.clientX;uy=e.clientY}}\n   b0=null}else if(k.length==1){b0=[P[k[0]][0],P[k[0]][1],x,y];d0=0}}\n im.addEventListener('pointerup',up);im.addEventListener('pointercancel',up);\n im.addEventListener('wheel',function(e){e.preventDefault();a(Math.max(1,Math.min(4,s*(e.deltaY<0?1.25:.8))),e.clientX,e.clientY)},{passive:false});\n im.style.touchAction='none';ap();return function(){s=1;x=0;y=0;P={};b0=null;ap()}};</script>"


def msg_precio(c, i):
    """Mensaje de WhatsApp para pedir el precio de un inmueble que no lo tiene publicado."""
    ub = f", {i['ubic']}" if i["ubic"] else ""
    q = "¿Cuál es el valor del arriendo?" if i["operacion"] == "arriendo" else "¿Cuál es el precio de venta?"
    return (f"Hola, vi {{origen}} el {i['tipo_txt'].lower()} en {i['operacion']} de "
            f"{c['corto']}{ub} (código {i['codigo']}). {q}")


def boton_wa_inm(c, i, clase="btn wa", num=None):
    """Botón de WhatsApp de una tarjeta: si el inmueble no tiene precio publicado, pide el precio en un toque."""
    if i.get("precio"):
        return boton_wa(msg_inm(c, i), "Consultar por WhatsApp", c["nombre"], i["codigo"], i["operacion"], clase=clase, num=num)
    return boton_wa(msg_precio(c, i), "Pedir precio por WhatsApp", c["nombre"], i["codigo"], i["operacion"], clase=clase, num=num, ev="pedir_precio")


def estado_img_html(c, i, url_c, txt_c):
    """Botón que arma en el navegador una imagen vertical (1080×1920) para estados de WhatsApp e Instagram, solo con datos reales."""
    f = foto_inm(c, i)
    lugar = " · ".join(x for x in [c["corto"], ", ".join(y for y in [c.get("barrio"), c["ciudad"]] if y)] if x)
    datos = " · ".join(x for x in [f'{i["m2"]:g} m²' if i.get("m2") else "", f'{i["habitaciones"]} hab.' if i.get("habitaciones") else "",
                                   f'{i["banos"]} baño{"s" if str(i["banos"]) != "1" else ""}' if i.get("banos") else ""] if x)
    return (f'<button type="button" class="fpr eim" data-f="{e(f["src"]) if f else ""}" data-t="{e(i["tipo_txt"])} en {e(i["operacion"])}" data-op="{e(i["operacion"])}" '
            f'data-l="{e(lugar)}" data-p="{e(precio_txt(i) or "")}" data-d="{e(datos)}" data-cod="{e(i["codigo"])}" data-u="{e(url_c)}" data-tx="{e(txt_c)}" aria-haspopup="dialog">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="6" y="2" width="12" height="20" rx="2.5"/><circle cx="12" cy="10" r="3"/><path d="M9 17h6"/></svg><span>Imagen para estados</span></button>'
            """<dialog class="eim-d" aria-labelledby="eim-t"><div class="eim-c"><button type="button" class="fvd-x eim-x" aria-label="Cerrar">×</button><h2 id="eim-t">Imagen para estados</h2>
<p class="eim-s">Lista para WhatsApp e Instagram. Tiene el código y un QR que lleva a este inmueble.</p><div class="eim-v"><span>Creando la imagen…</span></div>
<div class="eim-b"><button type="button" class="eim-sh" hidden>Compartir imagen</button><button type="button" class="eim-dl" hidden>Descargar imagen</button></div></div></dialog>
<script>(function(){var b=document.querySelector('.eim'),D=document.querySelector('.eim-d');if(!b||!D)return;var V=D.querySelector('.eim-v'),SH=D.querySelector('.eim-sh'),DL=D.querySelector('.eim-dl'),FILE=null,hecho=0;
function carga(src){return new Promise(function(ok){if(!src){ok(null);return}var im=new Image();im.onload=function(){ok(im)};im.onerror=function(){ok(null)};im.src=src})}
function qrlib(){return window.qrcode?Promise.resolve():new Promise(function(ok){var s=document.createElement('script');s.src='/vendor/qrcode-generator-1.4.4/qrcode.js';s.onload=ok;s.onerror=ok;document.head.appendChild(s)})}
function rr(x,a,y,w,h,r){x.beginPath();x.moveTo(a+r,y);x.arcTo(a+w,y,a+w,y+h,r);x.arcTo(a+w,y+h,a,y+h,r);x.arcTo(a,y+h,a,y,r);x.arcTo(a,y,a+w,y,r);x.closePath()}
function lineas(x,t,w){var P=t.split(' '),L=[],l='';P.forEach(function(p){var n=l?l+' '+p:p;if(x.measureText(n).width>w&&l){L.push(l);l=p}else l=n});if(l)L.push(l);return L}
function armar(){var d=b.dataset,F='Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif';
 return Promise.all([carga(d.f),carga('/img/logo-h.webp'),qrlib(),document.fonts?document.fonts.ready:0]).then(function(R){var foto=R[0],logo=R[1],W=1080,H=1920,cv=document.createElement('canvas');cv.width=W;cv.height=H;var x=cv.getContext('2d');
  x.fillStyle='#0B3B2C';x.fillRect(0,0,W,H);
  if(logo){var lw=330,lh=lw*logo.height/logo.width;x.drawImage(logo,(W-lw)/2,90,lw,lh)}
  var fy=210,fh=760;x.save();rr(x,60,fy,960,fh,44);x.clip();
  if(foto){var s=Math.max(960/foto.width,fh/foto.height),iw=foto.width*s,ih=foto.height*s;x.drawImage(foto,60+(960-iw)/2,fy+(fh-ih)/2,iw,ih)}else{x.fillStyle='#164B3A';x.fillRect(60,fy,960,fh);x.fillStyle='#9FC5B3';x.font='600 44px '+F;x.textAlign='center';x.fillText('Pide las fotos por WhatsApp',W/2,fy+fh/2)}
  x.restore();
  x.font='800 38px '+F;var op=d.op=='venta'?'EN VENTA':'EN ARRIENDO',ow=x.measureText(op).width+64;x.fillStyle='#E87C48';rr(x,96,fy+36,ow,72,36);x.fill();x.fillStyle='#fff';x.textAlign='left';x.textBaseline='middle';x.fillText(op,128,fy+73);
  x.textBaseline='alphabetic';var y=fy+fh+110;x.fillStyle='#fff';x.font='800 70px '+F;lineas(x,d.t.charAt(0).toUpperCase()+d.t.slice(1),960).slice(0,2).forEach(function(l){x.fillText(l,60,y);y+=82});
  x.font='500 40px '+F;x.fillStyle='#CFE3D9';lineas(x,d.l,960).slice(0,2).forEach(function(l){x.fillText(l,60,y);y+=52});
  y+=40;x.font='800 '+(d.p?'84':'64')+'px '+F;x.fillStyle='#C5F249';x.fillText(d.p||'Precio: consultar',60,y);y+=70;
  if(d.d){x.font='600 42px '+F;x.fillStyle='#fff';x.fillText(d.d,60,y)}
  var cy=1560,ch=300;x.fillStyle='#fff';rr(x,60,cy,960,ch,40);x.fill();
  if(window.qrcode){var q=qrcode(0,'M');q.addData(d.u);q.make();var n=q.getModuleCount(),qs=236,cs=qs/n,qx=92,qy=cy+32;x.fillStyle='#0B3B2C';for(var r=0;r<n;r++)for(var k=0;k<n;k++)if(q.isDark(r,k))x.fillRect(qx+k*cs,qy+r*cs,Math.ceil(cs),Math.ceil(cs))}
  var tx=window.qrcode?370:100;x.fillStyle='#0B3B2C';x.font='800 46px '+F;x.fillText('Código '+d.cod,tx,cy+100);x.font='500 34px '+F;x.fillStyle='#33453F';
  lineas(x,(window.qrcode?'Escanea el QR o busca el código en ':'Busca el código en ')+'soypetra.com',tx==370?620:880).forEach(function(l,k){x.fillText(l,tx,cy+160+k*44)});
  return new Promise(function(ok){cv.toBlob(function(bl){ok([cv,bl])},'image/png')})})}
function cerrar(){D.close?D.close():D.removeAttribute('open')}
D.querySelector('.eim-x').addEventListener('click',cerrar);D.addEventListener('click',function(ev){if(ev.target===D)cerrar()});
b.addEventListener('click',function(){D.showModal?D.showModal():D.setAttribute('open','');window.gtag&&gtag('event','imagen_estados',{inmueble:b.dataset.cod});if(hecho)return;hecho=1;
 armar().then(function(R){var bl=R[1];if(!bl){V.innerHTML='<span>No pudimos crear la imagen.</span>';hecho=0;return}var u=URL.createObjectURL(bl),nm='petra-'+b.dataset.cod+'.png';
  V.innerHTML='';var im=new Image();im.src=u;im.alt='Imagen del inmueble '+b.dataset.cod+' para estados';V.appendChild(im);DL.dataset.u=u;DL.dataset.n=nm;DL.hidden=false;
  try{FILE=new File([bl],nm,{type:'image/png'})}catch(e){FILE=null}SH.hidden=!(FILE&&navigator.canShare&&navigator.canShare({files:[FILE]}))}).catch(function(){V.innerHTML='<span>No pudimos crear la imagen.</span>';hecho=0})});
SH.addEventListener('click',function(){window.gtag&&gtag('event','imagen_estados_compartir',{inmueble:b.dataset.cod});navigator.share({files:[FILE],text:b.dataset.tx+' '+b.dataset.u}).catch(function(){})});
DL.addEventListener('click',function(){var a=document.createElement('a');a.href=DL.dataset.u;a.download=DL.dataset.n;document.body.appendChild(a);a.click();a.remove();window.gtag&&gtag('event','imagen_estados_descargar',{inmueble:b.dataset.cod})});
})();</script>""")


def ficha_html(c, i, url_c, num):
    """Ficha para imprimir (volante con QR). Oculta en pantalla; el botón la imprime."""
    f = foto_inm(c, i)
    n = re.sub(r"\D", "", num or S["whatsapp"])
    n = n[2:] if n.startswith("57") and len(n) == 12 else n
    tel = f"{n[:3]} {n[3:6]} {n[6:]}" if len(n) == 10 else n
    datos = [(t, v) for t, v in (("Área", f'{i["m2"]} m²' if i.get("m2") else ""), ("Habitaciones", i.get("habitaciones")),
                                  ("Baños", i.get("banos")), ("Código", i["codigo"])) if v]
    ubic = ", ".join(x for x in [c.get("direccion"), c.get("barrio"), c["ciudad"]] if x)
    pr = precio_txt(i) or "Precio: consultar"
    return (f'<button type="button" class="fpr" id="fpr" data-cod="{e(i["codigo"])}" aria-label="Imprimir ficha del inmueble">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9V3h12v6M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><path d="M6 14h12v7H6z"/></svg><span>Imprimir ficha</span></button>'
            f'<div id="ficha" class="ficha" hidden data-u="{e(url_c)}">'
            f'<div class="fi-h"><img src="/img/logo-dark.png" alt="PETRA" width="180" height="31"><span>soypetra.com</span></div>'
            + (f'<div class="fi-f"><img data-src="{f["src"]}" alt=""></div>' if f else "")
            + f'<p class="fi-op">En {e(i["operacion"])}</p><h2>{e(i["tipo_txt"])} en {e(i["operacion"])} en {e(c["nombre"])}</h2>'
            f'<p class="fi-pr">{e(pr)}</p>'
            f'<ul class="fi-d">{"".join(f"<li><small>{t}</small><b>{e(v)}</b></li>" for t, v in datos)}</ul>'
            + (f'<p class="fi-u">{e(ubic)}</p>' if ubic else "")
            + f'<div class="fi-q"><div class="fi-qr"></div><p><b>Escanea para ver las fotos y agendar tu visita</b><span>{e(url_c)}</span>'
            f'<span>WhatsApp {e(tel)}</span></p></div></div>'
            """<script>(function(){var b=document.getElementById('fpr'),F=document.getElementById('ficha');if(!b||!F)return;
function qr(){return window.qrcode?Promise.resolve():new Promise(function(ok,no){var s=document.createElement('script');s.src='/vendor/qrcode-generator-1.4.4/qrcode.js';s.onload=ok;s.onerror=no;document.head.appendChild(s)})}
function foto(){var im=F.querySelector('img[data-src]');if(!im)return Promise.resolve();return new Promise(function(ok){if(im.complete&&im.src){ok();return}im.onload=im.onerror=ok;im.src=im.dataset.src;im.removeAttribute('data-src')})}
b.addEventListener('click',function(){b.disabled=true;Promise.all([qr(),foto()]).then(function(){var q=F.querySelector('.fi-qr');if(!q.innerHTML){var c=qrcode(0,'M');c.addData(F.dataset.u);c.make();q.innerHTML=c.createSvgTag({cellSize:4,margin:0,scalable:true})}
 document.body.appendChild(F);document.documentElement.classList.add('fimp');window.gtag&&gtag('event','imprimir_ficha',{inmueble:b.dataset.cod});setTimeout(function(){window.print()},50)}).catch(function(){window.print()}).then(function(){b.disabled=false})});
addEventListener('afterprint',function(){document.documentElement.classList.remove('fimp')});
})();</script>""")


def simulador_html(i):
    """Calculadora de cuota del crédito (solo venta). La tasa la pone la persona: no se inventan tasas."""
    if i["operacion"] != "venta":
        return ""
    pv = f'{int(i["precio"]):,}'.replace(",", ".") if i.get("precio") else ""
    return f"""<section class="sim" aria-labelledby="sim-t"><div class="sim-in">
<div class="sim-h"><p class="sim-k">{icono('calculadora') if 'calculadora' in ICONOS else ''}Simulador de crédito</p><h2 id="sim-t">¿Cuánto pagarías al mes?</h2>
<p>Pon la tasa que te ofrece tu banco y calcula una cuota aproximada. Es solo una guía: no incluye seguros ni gastos y la aprobación depende del banco.</p></div>
<form class="sim-f" novalidate>
<label>Precio del inmueble<input name="precio" inputmode="numeric" autocomplete="off" value="{('$' + pv) if pv else ''}" placeholder="$"></label>
<label>Cuota inicial (%)<input name="ini" inputmode="decimal" autocomplete="off" value="30"><small>Valor de ejemplo: cámbialo.</small></label>
<label>Tasa efectiva anual (%)<input name="tasa" inputmode="decimal" autocomplete="off" placeholder="La de tu banco"></label>
<label>Plazo<select name="anos"><option value="5">5 años</option><option value="10">10 años</option><option value="15">15 años</option><option value="20" selected>20 años</option><option value="25">25 años</option><option value="30">30 años</option></select></label>
</form>
<div class="sim-r" aria-live="polite"><p class="sim-m">Escribe la tasa de tu banco para ver la cuota.</p></div>
</div></section>
<script>(function(){{var f=document.querySelector('.sim-f');if(!f)return;var R=document.querySelector('.sim-r'),ya=0;
function n(v){{return +((v||'').replace(/[^0-9]/g,''))||0}}function d(v){{return parseFloat((v||'').replace(',','.'))}}
function cop(x){{return '$'+Math.round(x).toLocaleString('es-CO')}}
f.precio.addEventListener('input',function(){{var v=n(f.precio.value);f.precio.value=v?'$'+v.toLocaleString('es-CO'):''}});
function calc(){{var P=n(f.precio.value),ini=d(f.ini.value),t=d(f.tasa.value),m=(+f.anos.value)*12;
 if(!P||!(t>0)||!(ini>=0&&ini<100)){{R.innerHTML='<p class="sim-m">'+(!P?'Escribe el precio del inmueble.':!(t>0)?'Escribe la tasa de tu banco para ver la cuota.':'La cuota inicial debe estar entre 0 y 99 %.')+'</p>';return}}
 var cr=P*(1-ini/100),i=Math.pow(1+t/100,1/12)-1,c=cr*i/(1-Math.pow(1+i,-m));
 R.innerHTML='<div class="sim-c"><small>Cuota mensual aproximada</small><b>'+cop(c)+'</b></div><ul><li><small>Cuota inicial</small><b>'+cop(P-cr)+'</b></li><li><small>Crédito</small><b>'+cop(cr)+'</b></li><li><small>Total pagado al banco</small><b>'+cop(c*m)+'</b></li></ul>';
 if(!ya){{ya=1;window.gtag&&gtag('event','simulador_credito',{{}})}}}}
f.addEventListener('input',calc);f.addEventListener('change',calc);f.addEventListener('submit',function(e){{e.preventDefault()}});calc()}})();</script>"""


def parecidos_html(c, i, n=6):
    """«También te puede interesar»: inmuebles de OTROS conjuntos de la misma ciudad, misma operación y tipo."""
    cand = []
    for c2 in conjuntos:
        if c2 is c or c2["ciudad_slug"] != c["ciudad_slug"]:
            continue
        for x in c2["inmuebles"]:
            if x["operacion"] != i["operacion"] or x["tipo"] != i["tipo"]:
                continue
            p = 0.0
            if i.get("habitaciones") and x.get("habitaciones"):
                p += abs(int(i["habitaciones"]) - int(x["habitaciones"]))
            elif i.get("habitaciones") or x.get("habitaciones"):
                p += 1
            if i.get("precio") and x.get("precio"):
                p += min(abs(x["precio"] - i["precio"]) / i["precio"], 1) * 3
            else:
                p += 2
            if c.get("barrio_slug") and c2.get("barrio_slug") == c.get("barrio_slug"):
                p -= 0.5
            if not foto_inm(c2, x):
                p += 1
            cand.append((p, completitud(x), c2["slug"], x["codigo"], c2, x))
    if not cand:
        return ""
    cand.sort(key=lambda t: t[:4])
    vistos, sel = {}, []
    for t in cand:  # máximo 2 por conjunto, para que haya variedad
        if vistos.get(t[2], 0) < 2:
            vistos[t[2]] = vistos.get(t[2], 0) + 1
            sel.append(t)
        if len(sel) == n:
            break
    return ('<section class="ots par" aria-labelledby="par-t"><h2 id="par-t">También te puede interesar en ' + e(c["ciudad"]) + '</h2>'
            '<p class="par-s">' + e(f'{(TIPOS.get(i["tipo"]) or (0, i["tipo_txt"] + "s"))[1]} en {i["operacion"]} en otros conjuntos con PETRA.') + '</p>'
            '<div class="ot-l">' + "".join(tarjeta_ot(c2, x) for *_, c2, x in sel) + '</div></section>')


def msg_visita(c, i):
    ub = f", {i['ubic']}" if i["ubic"] else ""
    return (f"Hola, vi {{origen}} el {i['tipo_txt'].lower()} en {i['operacion']} de "
            f"{c['corto']}{ub} (código {i['codigo']}). Quiero agendar una visita. ¿Qué días y horas tienen disponibles?")


def msg_conj(c, op=None):
    pregunta = f"¿Qué tienen en {op}?" if op else "¿Qué tienen disponible?"
    return f"Hola, vi {c['corto']} {{origen}}. {pregunta}"


def foto_inm(c, i):
    """Foto de la tarjeta: la del inmueble si existe; si no, la primera del conjunto."""
    return (i.get("fotos_ok") or c.get("fotos_ok") or [None])[0]


DIAS_NUEVO = 7


def dias_publicado(i):
    try:
        return (datetime.date.fromisoformat(HOY) - datetime.date.fromisoformat(str(i.get("publicado") or "")[:10])).days
    except ValueError:
        return None


def es_nuevo(i):
    d = dias_publicado(i)
    return d is not None and 0 <= d <= DIAS_NUEVO


def fav_datos(c, i):
    """Datos que guarda el corazón para la lista «Mis favoritos»."""
    return (f'data-t="{e(i["tipo_txt"] + " en " + i["operacion"])}" data-cj="{e(c["corto"])}" data-p="{e(precio_txt(i) or "")}" data-u="{e(i["url"])}" '
            f'data-m2="{i.get("m2") or ""}" data-hab="{i.get("habitaciones") or ""}" data-ba="{i.get("banos") or ""}" data-pr="{i.get("precio") or ""}" data-op="{i["operacion"]}"')


def sello_nuevo(i):
    if i.get("precio_antes"):
        return f'<span class="nuevo bajo" title="Antes {pesos(i["precio_antes"])}">Bajó de precio</span>'
    return '<span class="nuevo" title="Publicado en los últimos 7 días">Nuevo</span>' if es_nuevo(i) else ""


def orden_vitrina(lista):
    """Primero los inmuebles con foto y precio, luego con foto, luego con precio, luego el resto.
    Dentro de cada grupo, primero los nuevos (publicados en los últimos 7 días)."""
    def k(x):
        c, i = x
        f, p = bool(foto_inm(c, i)), bool(i.get("precio"))
        return (0 if f and p else 1 if f else 2 if p else 3, 0 if (es_nuevo(i) or i.get("precio_antes")) else 1, completitud(i))
    return sorted(lista, key=k)


def ph_foto(nombre, clase="ph"):
    """Cuadro de marca para inmuebles o conjuntos que aún no tienen foto."""
    return f'<span class="{clase} phx">{icono(nombre)}<b>Fotos pronto</b><small>PETRA</small></span>'


def tipo_icono(tipo):
    return "casa" if tipo in ("casa", "lote") else "edificio"


SELLOS = [("verificado", "escudo", "Inmueble verificado", "Una Agente PETRA revisó el inmueble y sus datos."),
          ("disponible", "calendario", "Disponibilidad confirmada", "Confirmamos con el propietario que sigue disponible."),
          ("fotos", "camara", "Fotografías reales", "Fotos tomadas en el inmueble, sin montajes."),
          ("agente", "personas", "Agente responsable", "Una Agente PETRA del conjunto te acompaña en la visita.")]


def verificacion(c, i):
    """Qué sellos cumple el inmueble. Solo con datos reales: nunca se marca un sello sin respaldo."""
    v = {}
    if i.get("verificado"):
        v["verificado"] = i["verificado"]
    if i.get("disponible_confirmado"):
        v["disponible"] = i["disponible_confirmado"]
    if i.get("fotos_ok"):
        v["fotos"] = True
    if i.get("agente") or c.get("agente_asignada"):
        v["agente"] = True
    return v


def conj_verificado(c):
    """Conjunto con sello PETRA: campo «verificado_petra» en el JSON; si no existe, conjuntos con Agente PETRA asignada."""
    return bool(c.get("verificado_petra", c.get("agente_asignada")))


def sello_esq(clase=""):
    return f'<span class="vsel {clase}" title="Verificado PETRA" aria-label="Verificado PETRA" role="img">{icono("escudo")}</span>'


def sello_mini(c, i):
    v = verificacion(c, i)
    if len(v) == 4:
        return f'<span class="vp-mini todo">{icono("escudo")}Verificado PETRA</span>'
    if v:
        return f'<span class="vp-mini">{icono("escudo")}{len(v)}/4 verificación PETRA</span>'
    return ""


def panel_verificacion(c, i):
    v = verificacion(c, i)
    filas = "".join(
        f'<li class="{"ok" if k in v else "pend"}">{icono(ic)}<span><b>{t}</b>{d if k in v else "En proceso de verificación."}</span><i>{"✓" if k in v else "…"}</i></li>'
        for k, ic, t, d in SELLOS)
    tit = "Verificado PETRA" if len(v) == 4 else f"Verificación PETRA · {len(v)} de 4"
    return f'<section class="vp-panel" aria-labelledby="vp-t"><h2 id="vp-t">{icono("escudo")}{tit}</h2><ul>{filas}</ul><p class="nota"><a href="/#verificacion">¿Qué es la Verificación PETRA?</a></p></section>'


def tarjeta_inm(c, i, con_conjunto=False):
    pr = precio_txt(i)
    hab = f"{i['habitaciones']} hab" if i.get("habitaciones") else "Hab: consultar"
    m2 = f"{i['m2']} m²" if i.get("m2") else "m²: consultar"
    lugar = " · ".join(x for x in [c["corto"] if con_conjunto else "", c.get("barrio") if con_conjunto else "", cap(i["ubic"]) if i["ubic"] else ""] if x)
    filtros = (f'data-op="{i["operacion"]}" data-tipo="{i["tipo"]}" data-ciudad="{c["ciudad_slug"]}" data-zona="{c["zona_slug"]}" data-conj="{c["slug"]}" data-baja="{1 if i.get("bajo") else ""}" data-pub="{e(i.get("publicado") or "")}" data-m2="{i.get("m2") or ""}" '
               f'data-hab="{i.get("habitaciones") or ""}" data-precio="{i.get("precio") or ""}" data-foto="{1 if foto_inm(c, i) else ""}" data-q="{e(slug(" ".join([c["nombre"], c.get("barrio") or "", c.get("localidad") or "", c["ciudad"], i["tipo_txt"], i["operacion"], i["codigo"]])).replace("-", " "))}"')
    f = foto_inm(c, i)
    dentro = (f'<img src="{f["src_s"]}" alt="" loading="lazy" decoding="async" width="600" height="450">' if f
              else f'{ph_foto(tipo_icono(i["tipo"]))}')
    precio = (e(pr) + (f' <s class="antes">{e(pesos(i["precio_antes"]))}</s>' if i.get("precio_antes") else '')) if pr else '<span class="consultar">Precio: consultar</span>'
    titulo = f"{i['tipo_txt']} en {i['operacion']}" + (f" · {i['m2']} m²" if i.get("m2") else "")
    return f"""<article class="card inm" {filtros}>
<a class="foto" href="{i['url']}" tabindex="-1" aria-hidden="true">{dentro}{sello_nuevo(i)}<span class="badge {i['operacion']}">{e(cap(i['operacion']))}</span></a>
<button type="button" class="fav" data-cod="{e(i['codigo'])}" {fav_datos(c, i)} aria-pressed="false" aria-label="Guardar {e(i['codigo'])} en favoritos">{icono('corazon')}</button>
<div class="cb">
{sello_mini(c, i)}<p class="precio">{precio}</p>
<h3><a href="{i['url']}">{e(titulo)}</a></h3>
{f'<p class="meta">{icono("pin")}{e(lugar)}</p>' if lugar else ''}
<div class="fila"><span class="codigo">{e(i['codigo'])}</span><span>{icono('cama')}{e(hab)}</span><span class="sep" aria-hidden="true"></span><span>{icono('area')}{e(m2)}</span></div>
<div class="btns">{boton_wa_inm(c, i)}<a class="btn det" href="{i['url']}">Ver detalle {icono('flecha')}</a></div>
</div>
</article>"""


def tarjeta_ot(c, i):
    f = foto_inm(c, i)
    img = (f'<img src="{f["src_s"]}" alt="" loading="lazy" decoding="async" width="600" height="450">' if f
           else f'{ph_foto(tipo_icono(i["tipo"]))}')
    pr = e(pesos(i["precio"])) + ('<small> / mes</small>' if i["operacion"] == "arriendo" else '') if i.get("precio") else '<span class="consultar">Precio: consultar</span>'
    det = "".join(x for x in [f'<span>{icono("cama")}{i["habitaciones"]}</span>' if i.get("habitaciones") else "",
                              f'<span>{icono("bano")}{i["banos"]}</span>' if i.get("banos") else ""])
    return f"""<article class="ot" data-op="{i['operacion']}">
<span class="ot-b {i['operacion']}">{e(cap(i['operacion']))}</span>
<button type="button" class="fav" data-cod="{e(i['codigo'])}" {fav_datos(c, i)} aria-pressed="false" aria-label="Guardar {e(i['codigo'])} en favoritos">{icono('corazon')}</button>
<div class="ot-m"><a class="ot-f" href="{i['url']}" tabindex="-1" aria-hidden="true">{img}{sello_nuevo(i)}</a>
<div class="ot-t"><p class="ot-p">{pr}</p><h3><a href="{i['url']}">{e(i['tipo_txt'])} en {e(i['operacion'])}{' · ' + str(i['m2']) + ' m²' if i.get('m2') else ''}</a></h3>
<span class="ot-c">{e(c['corto'])}</span>{('<p class="ot-d">' + det + '</p>') if det else ''}</div></div>
<div class="ot-btn"><a class="ot-v" href="{i['url']}">Ver detalles {icono('chevron')}</a>{boton_wa_inm(c, i, clase='ot-w')}</div>
</article>"""


PZ_N = 24        # tarjetas completas en el HTML; el resto se arma en el navegador
PZ_MIN = 40      # solo en listas con más tarjetas que esto
_PZ = {}


def pz_datos():
    """Contenido de cada tarjeta (sin la etiqueta raíz) por código, en datos/pz-inv.json y datos/pz-inm.json."""
    if not _PZ:
        for tipo, fn in (("inv", tarjeta_inv), ("inm", lambda c, i: tarjeta_inm(c, i, True))):
            d = {}
            for c, i in todos_inm:
                t = fn(c, i).strip()
                j = t.index(">") + 1
                d[i["codigo"]] = t[j:-len("</article>")]
            txt = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
            escribir(f"datos/pz-{tipo}.json", txt)
            _PZ[tipo] = hashlib.md5(txt.encode()).hexdigest()[:8]
    return _PZ


def lista_pz(pares, tipo):
    """Une las tarjetas de una lista larga: las primeras PZ_N completas y el resto como cáscara con data-pz."""
    fn = tarjeta_inv if tipo == "inv" else (lambda c, i: tarjeta_inm(c, i, True))
    pares = list(pares)
    if len(pares) <= PZ_MIN:
        return "".join(fn(c, i) for c, i in pares)
    pz_datos()
    out = []
    for k, (c, i) in enumerate(pares):
        t = fn(c, i).strip()
        if k < PZ_N:
            out.append(t)
            continue
        assert t.endswith("</article>")
        j = t.index(">")
        out.append(t[:j] + f' data-pz="{tipo}:{e(i["codigo"])}"></article>')
    return "".join(out)


def pz_script():
    v = json.dumps(pz_datos())
    return ("<script>(function(){var S=[].slice.call(document.querySelectorAll('[data-pz]')),V=" + v + ",J={},P=null;if(!S.length)return;"
            "function traer(){if(P)return P;var T={};S.forEach(function(s){T[s.dataset.pz.split(':')[0]]=1});"
            "return P=Promise.all(Object.keys(T).map(function(t){return fetch('/datos/pz-'+t+'.json?v='+V[t]).then(function(r){return r.json()}).then(function(j){J[t]=j})})).catch(function(){P=null})}"
            "function pon(s){var k=(s.dataset.pz||'').split(':');if(!k[0])return;var h=(J[k[0]]||{})[k.slice(1).join(':')];if(!h)return;if(!s.innerHTML)s.innerHTML=h;s.removeAttribute('data-pz');window.petraWA&&petraWA(s);window.petraFavBind&&petraFavBind(s)}"
            "if(!('IntersectionObserver' in window)){traer().then(function(){S.forEach(pon)});return}"
            "var io=new IntersectionObserver(function(E){var v=E.filter(function(x){return x.isIntersecting}).map(function(x){return x.target});if(!v.length)return;"
            "traer().then(function(){v.forEach(function(s){io.unobserve(s);pon(s)})})},{rootMargin:'1500px 0px'});"
            "S.forEach(function(s){io.observe(s)});"
            "addEventListener('beforeprint',function(){traer().then(function(){S.forEach(pon)})});"
            "(window.requestIdleCallback||function(f){setTimeout(f,1500)})(traer,{timeout:5000})})();</script>")


def tarjeta_inv(c, i):
    f = foto_inm(c, i)
    foto = (f'<img src="{f["src_s"]}" alt="{e(i["tipo_txt"])} en {e(i["operacion"])} en {e(c["corto"])}" loading="lazy" decoding="async" width="600" height="450">' if f
            else f'{ph_foto(tipo_icono(i["tipo"]))}')
    det = [(icono("area"), f'{i["m2"]} m²' if i.get("m2") else "m²: consultar"), (icono("cama"), f'{i["habitaciones"]} hab.' if i.get("habitaciones") else "Hab: consultar")]
    if i.get("banos"):
        det.append((icono("bano"), f'{i["banos"]} baños'))
    pr = precio_txt(i)
    precio = ("COP " + pr[1:]) if pr else "Precio: consultar"
    ico_op = icono("etiqueta") if i["operacion"] == "venta" else icono("llave")
    return (f'<article class="ivc" data-pub="{e(i.get("publicado") or "")}" data-precio="{i.get("precio") or 0}" data-m2="{i.get("m2") or 0}" data-op="{i["operacion"]}">'
            f'<a class="ivc-f" href="{i["url"]}" tabindex="-1" aria-hidden="true">{foto}{sello_nuevo(i)}</a>'
            f'<span class="ofc-b {i["operacion"]}">{ico_op}{e(cap(i["operacion"]))}</span>'
            f'<button type="button" class="fav ofc-fav" data-cod="{e(i["codigo"])}" {fav_datos(c, i)} aria-pressed="false" aria-label="Guardar {e(i["codigo"])}">{icono("corazon")}</button>'
            f'<div class="ivc-c"><h3><a href="{i["url"]}">{e(i["tipo_txt"])} en {e(i["operacion"])}</a></h3>'
            f'<p class="ivc-m"><small>{e(i["codigo"])}</small><span class="ivc-v">{icono("escudo")}{"Verificado PETRA" if len(verificacion(c, i)) == 4 else "Verificación PETRA"}</span></p><p class="ofc-d">{"".join(f"<span>{ic}{e(t)}</span>" for ic, t in det)}</p>'
            f'<p class="ivc-p"><b>{e(precio)}</b></p>'
            f'<div class="ivc-b"><a class="btn ivc-det" href="{i["url"]}">Ver detalle {icono("flecha")}</a>'
            f'{boton_wa_inm(c, i, clase="btn nar ivc-wa")}</div></div></article>')


def invz_html():
    """Tarjetas del inicio: el <article> (con sus datos para filtrar) va en el HTML y su
    contenido se arma después en el navegador, para que la página cargue más rápido."""
    cascaras, internos = [], []
    for c, i in orden_vitrina(todos_inm):
        t = tarjeta_mini(c, i)
        k = t.index(">") + 1
        assert t.endswith("</article>")
        cascaras.append(t[:k] + "</article>")
        internos.append(t[k:-len("</article>")])
    datos = json.dumps(internos, ensure_ascii=False, separators=(",", ":"))
    escribir("datos/invz.json", datos)
    return ("".join(cascaras), datos, hashlib.md5(datos.encode()).hexdigest()[:8])


def tarjeta_mini(c, i):
    f = foto_inm(c, i)
    foto = (f'<img src="{f["src_s"]}" alt="" loading="lazy" decoding="async" width="300" height="300">' if f else ph_foto(tipo_icono(i["tipo"])))
    det = []
    if i.get("habitaciones"):
        det.append(f"<span>{icono('cama')}{i['habitaciones']}</span>")
    if i.get("banos"):
        det.append(f"<span>{icono('bano')}{i['banos']}</span>")
    if i.get("m2"):
        det.append(f"<span>{icono('area')}{i['m2']} m²</span>")
    q = e(slug(" ".join([c["nombre"], c.get("barrio") or "", c.get("localidad") or "", c["ciudad"], c.get("direccion") or "", i["tipo_txt"], i["operacion"], i["codigo"]])).replace("-", " "))
    return (f'<article class="mi" data-zona="{c.get("barrio_slug") or c["ciudad_slug"]}" data-op="{i["operacion"]}" data-tipo="{i["tipo"]}" data-conj="{c["slug"]}" data-hab="{i.get("habitaciones") or ""}" data-banos="{i.get("banos") or ""}" data-m2="{i.get("m2") or ""}" data-precio="{i.get("precio") or ""}" data-q="{q}">'
            f'<a class="mi-f" href="{i["url"]}" tabindex="-1" aria-hidden="true">{foto}{sello_nuevo(i)}</a>'
            + (sello_esq("vsel-mi") if conj_verificado(c) or i.get("verificado") else "") +
            f'<div class="mi-b"><span class="badge {i["operacion"]}">{e(cap(i["operacion"]))}</span>'
            f'<button type="button" class="fav" data-cod="{e(i["codigo"])}" {fav_datos(c, i)} aria-pressed="false" aria-label="Guardar {e(i["codigo"])} en favoritos">{icono("corazon")}</button>'
            f'<h3><a href="{i["url"]}">{e(i["tipo_txt"])}<small>{e(i["codigo"])}</small></a></h3>'
            f'{"<p class=mi-d>" + "".join(det) + "</p>" if det else ""}'
            f'<p class="mi-p{"" if precio_txt(i) else " sin"}">{e(precio_txt(i)) if precio_txt(i) else "Precio: Consultar"}</p></div>'
            f'<div class="mi-ac"><a class="mi-ver" href="{i["url"]}">Ver detalle{icono("flecha")}</a>'
            f'{boton_wa(msg_inm(c, i), "Consultar", c["nombre"], i["codigo"], i["operacion"])}</div></article>')


def conteo_ops(c):
    a = sum(1 for i in c["inmuebles"] if i["operacion"] == "arriendo")
    v = sum(1 for i in c["inmuebles"] if i["operacion"] == "venta")
    return a, v


def tarjeta_conj(c):
    n = len(c["inmuebles"])
    a, v = conteo_ops(c)
    lugar = ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x)
    f = (c.get("fotos_ok") or [None])[0]
    dentro = (f'<img src="{f["src_s"]}" alt="{e(f["alt"])}" loading="lazy" decoding="async" width="600" height="450">' if f
              else f'{ph_foto("casa" if c.get("tipo_conjunto") == "casas" else "edificio")}')
    badge = f"{n} inmueble{'s' if n != 1 else ''}" if n else "Conectado"
    ops = " | ".join(x for x in [f"{a} en arriendo" if a else "", f"{v} en venta" if v else ""] if x) or "0 inmuebles"
    return f"""<article class="card conj" data-ciudad="{c['ciudad_slug']}" data-tipo="{slug(c['tipo_plural'])}">
<a class="foto{'' if f else ' osc'}" href="{c['url']}" tabindex="-1" aria-hidden="true">{dentro}<span class="badge{' venta' if n else ''}">{e(badge)}</span></a>
<h3><a href="{c['url']}">{e(c['nombre'])}</a></h3>
<p class="meta">{icono('pin')} {e(lugar)}</p>
<p class="fila"><span class="tipo">{icono('casa' if c.get('tipo_conjunto') == 'casas' else 'edificio')}{e(c['tipo_plural'])}</span><span>{e(ops)}</span></p>
<div class="btns">{boton_wa(msg_conj(c), 'Ver inmuebles por WhatsApp', c['nombre'], '', '')}</div>
</article>"""


def foto_html(f, eager=False):
    carga = 'fetchpriority="high"' if eager else 'loading="lazy"'
    return (f'<figure><img src="{f["src"]}" srcset="{f["src_s"]} 600w, {f["src"]} {f["w"]}w" sizes="(max-width:600px) 100vw, 500px" '
            f'alt="{e(f["alt"])}" width="{f["w"]}" height="{f["h"]}" {carga} decoding="async"><figcaption>{e(f["alt"])}</figcaption></figure>')


def direccion_ld(c):
    return {"@type": "PostalAddress", "streetAddress": c.get("direccion") or None, "addressLocality": c["ciudad"],
            "addressRegion": c.get("localidad") or None, "addressCountry": "CO"}


def limpiar(o):
    if isinstance(o, dict):
        return {k: limpiar(v) for k, v in o.items() if v not in (None, "", [], {})}
    if isinstance(o, list):
        return [limpiar(x) for x in o]
    return o

OG_FUENTES = os.path.join(RAIZ, "pi", "web", "fuentes")
OG_VERSION = 2
OG_HECHAS = set()


def og_inmueble(c, i):
    """Imagen para compartir (1200x630) con foto, precio y marca PETRA. Solo si el inmueble tiene foto."""
    f = foto_inm(c, i)
    if Image is None or not f:
        return c["og"]
    try:
        from PIL import ImageDraw, ImageFont
        fx = lambda n, t: ImageFont.truetype(os.path.join(OG_FUENTES, f"Inter-{n}.otf"), t)
        fx("ExtraBold", 10)
    except Exception:
        return c["og"]
    carpeta = os.path.join(RAIZ, "img", "og")
    os.makedirs(carpeta, exist_ok=True)
    cod = re.sub(r"[^A-Za-z0-9_-]", "", str(i["codigo"])) or "x"
    rel = f"img/og/{cod}.jpg"
    precio = precio_txt(i) or "Precio: consultar"
    datos = [x for x in (f'{f'{i["m2"]:g}'.replace('.', ',')} m²' if i.get("m2") else "", f'{i["habitaciones"]} hab.' if i.get("habitaciones") else "",
                         f'{i["banos"]} baños' if i.get("banos") else "") if x]
    lineas = [f"{i['tipo_txt']} en {i['operacion']}", f"{c['corto']} · {c['ciudad']}", " · ".join(datos)]
    huella = hashlib.md5(json.dumps([OG_VERSION, f["src"], precio, lineas, cod]).encode()).hexdigest()
    clave = os.path.join(carpeta, f".{cod}.origen")
    OG_HECHAS.add(cod)
    if os.path.exists(os.path.join(RAIZ, rel)) and os.path.exists(clave) and open(clave).read() == huella:
        return "/" + rel
    src = os.path.join(RAIZ, f["src"].lstrip("/"))
    if not os.path.exists(src):
        return c["og"]
    W, H, P = 1200, 630, 460
    lienzo = Image.new("RGB", (W, H), (10, 42, 32))
    with Image.open(src) as im:
        lienzo.paste(ImageOps.fit(im.convert("RGB"), (W - P, H), Image.LANCZOS), (0, 0))
    d = ImageDraw.Draw(lienzo)
    x0, ancho = W - P + 44, P - 88
    with Image.open(os.path.join(RAIZ, "img", "logo.png")) as lg:
        lg = lg.convert("RGBA")
        lg.thumbnail((190, 60))
        lienzo.paste(lg, (x0, 48), lg)

    def ajustar(txt, n, t, minimo):
        while t > minimo and d.textlength(txt, font=fx(n, t)) > ancho:
            t -= 2
        fuente = fx(n, t)
        while d.textlength(txt, font=fuente) > ancho and len(txt) > 4:
            txt = txt[:-2].rstrip() + "…"
        return txt, fuente

    y = 170
    op, fo = ajustar(("EN " + i["operacion"]).upper(), "ExtraBold", 22, 22)
    d.rounded_rectangle((x0, y, x0 + d.textlength(op, font=fo) + 32, y + 42), 21, fill=(156, 251, 215))
    d.text((x0 + 16, y + 21), op, font=fo, fill=(0, 21, 16), anchor="lm")
    y += 74
    txt, fu = ajustar(precio, "ExtraBold", 56, 30)
    d.text((x0, y), txt, font=fu, fill=(255, 255, 255), anchor="lt")
    y += fu.size + 30
    for n, linea in enumerate(lineas):
        if not linea:
            continue
        txt, fu = ajustar(linea, "Medium", 30 if n == 0 else 26, 18)
        d.text((x0, y), txt, font=fu, fill=(255, 255, 255) if n == 0 else (190, 214, 204), anchor="lt")
        y += fu.size + 16
    d.line((x0, H - 96, W - 44, H - 96), fill=(40, 84, 68), width=2)
    d.text((x0, H - 58), f"Código {i['codigo']}", font=fx("Medium", 22), fill=(190, 214, 204), anchor="lm")
    d.text((W - 44, H - 58), "soypetra.com", font=fx("ExtraBold", 22), fill=(156, 251, 215), anchor="rm")
    lienzo.save(os.path.join(RAIZ, rel), "JPEG", quality=68, optimize=True, progressive=True)
    with open(clave, "w") as fh:
        fh.write(huella)
    return "/" + rel


MESES_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def fecha_es(iso):
    try:
        d = datetime.date.fromisoformat(str(iso)[:10])
    except ValueError:
        return None, ""
    hoy = datetime.date.fromisoformat(HOY)
    return d, f"{d.day} de {MESES_ES[d.month - 1]}" + (f" de {d.year}" if d.year != hoy.year else "")


def antig_html(i):
    """«Publicado hace N días» (con la fecha real) y, si aplica, cuánto bajó el precio y cuándo."""
    d, txt = fecha_es(i.get("publicado"))
    if not d:
        return ""
    baja = ""
    if i.get("precio_antes") and i.get("precio") and i.get("bajo"):
        db, tb = fecha_es(i["bajo"])
        dif = int(i["precio_antes"]) - int(i["precio"])
        if db and dif > 0:
            baja = f' · <b class="ant-b">Bajó {e(pesos(dif))} el <time datetime="{db.isoformat()}">{e(tb)}</time></b>'
    return (f'<p class="inm-ant">{icono("calendario")}<span>Publicado <time class="ant-p" datetime="{d.isoformat()}" title="{e(txt)}">el {e(txt)}</time>{baja}</span></p>'
            "<script>(function(){var t=document.querySelector('.ant-p');if(!t)return;try{var h=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Bogota'}).format(new Date()),"
            "n=Math.round((Date.parse(h)-Date.parse(t.getAttribute('datetime')))/864e5);if(n<0||isNaN(n))return;"
            "t.textContent=n==0?'hoy':n==1?'ayer':n<30?'hace '+n+' días':n<60?'hace 1 mes':'hace '+Math.floor(n/30)+' meses'}catch(e){}})();</script>")


def m2_comparar(c, i):
    """Precio por m² frente al promedio de inmuebles parecidos publicados (mismo tipo y operación).
    Usa el conjunto, si no el barrio, si no la ciudad; solo con 3 o más comparables reales con precio y área."""
    if not (i.get("precio") and i.get("m2")):
        return ""
    L = [(c2, i2) for c2, i2 in todos_inm if i2 is not i and i2.get("precio") and i2.get("m2")
         and i2["operacion"] == i["operacion"] and i2["tipo"] == i["tipo"]]
    niveles = [(f"en {c['corto']}", lambda c2: c2 is c)]
    if c.get("barrio"):
        niveles.append((f"en el barrio {c['barrio']}", lambda c2: c2.get("barrio") == c.get("barrio") and c2["ciudad"] == c["ciudad"]))
    niveles.append((f"en {c['ciudad']}", lambda c2: c2["ciudad"] == c["ciudad"]))
    for lugar, f in niveles:
        o = [i2["precio"] / i2["m2"] for c2, i2 in L if f(c2)]
        if len(o) >= 3:
            break
    else:
        return ""
    prom = sum(o) / len(o)
    mio = i["precio"] / i["m2"]
    dif = round((mio - prom) / prom * 100)
    plural = TIPOS[i["tipo"]][1].lower() if i["tipo"] in TIPOS else "inmuebles"
    suf = " al mes" if i["operacion"] == "arriendo" else ""
    if abs(dif) <= 3:
        est, cls = "En el promedio", "igual"
    elif dif < 0:
        est, cls = f"{-dif} % por debajo del promedio", "bajo"
    else:
        est, cls = f"{dif} % por encima del promedio", "alto"
    return (f'<div class="m2c m2c-{cls}"><span class="m2c-v"><small>Precio por m²</small><b>{e(pesos(mio))}{suf}</b></span>'
            f'<p><b>{est}</b> de {e(plural)} en {e(i["operacion"])} {e(lugar)} ({e(pesos(prom))} por m²{suf}). '
            f'<small>Calculado con otros {len(o)} inmuebles publicados en PETRA.</small></p></div>')


def faq_conj(c):
    """Preguntas frecuentes del conjunto, respondidas solo con sus datos reales. Devuelve (html, ld)."""
    nom, I = c["nombre"], c["inmuebles"]
    Q = []
    na = [i for i in I if i["operacion"] == "arriendo"]
    nv = [i for i in I if i["operacion"] == "venta"]
    if I:
        partes = [x for x in [f"{len(na)} en arriendo" if na else "", f"{len(nv)} en venta" if nv else ""] if x]
        Q.append((f"¿Cuántos inmuebles hay disponibles en {nom}?",
                  f"Hoy hay {len(I)} inmueble{'s' if len(I) != 1 else ''} publicado{'s' if len(I) != 1 else ''} en PETRA: " + " y ".join(partes) + "."))
    else:
        Q.append((f"¿Hay inmuebles disponibles en {nom}?",
                  "Por ahora no hay inmuebles publicados. Activa una alerta por WhatsApp y te avisamos apenas llegue uno."))
    for L, op, suf in ((na, "arriendo", " al mes"), (nv, "venta", "")):
        pr = sorted(int(i["precio"]) for i in L if i.get("precio"))
        if not pr:
            continue
        q = f"¿Cuánto cuesta el arriendo en {nom}?" if op == "arriendo" else f"¿Cuánto cuesta comprar en {nom}?"
        if len(pr) == 1:
            a = f"Hay un inmueble en {op} publicado por {pesos(pr[0])}{suf}."
        elif pr[0] == pr[-1]:
            a = f"Los {len(pr)} inmuebles en {op} con precio publicado están en {pesos(pr[0])}{suf}."
        else:
            a = f"Los inmuebles en {op} con precio publicado van desde {pesos(pr[0])} hasta {pesos(pr[-1])}{suf} ({len(pr)} con precio)."
        sin = len(L) - len(pr)
        if sin:
            a += f" {sin} más tiene{'n' if sin != 1 else ''} precio por consultar."
        Q.append((q, a))
    m2 = sorted(int(i["m2"]) for i in I if i.get("m2"))
    if len(m2) >= 2 and m2[0] != m2[-1]:
        Q.append((f"¿De qué tamaño son los inmuebles en {nom}?", f"Los publicados van de {m2[0]} m² a {m2[-1]} m²."))
    lugar = ", ".join(x for x in [c.get("barrio"), c.get("localidad"), c["ciudad"]] if x)
    Q.append((f"¿Dónde queda {nom}?", (f"Queda en {c['direccion']}, {lugar}." if c.get("direccion") else f"Queda en {lugar}.")))
    if c.get("zonas_comunes"):
        z = c["zonas_comunes"]
        Q.append((f"¿Qué zonas comunes tiene {nom}?", (", ".join(z[:-1]) + " y " + z[-1] if len(z) > 1 else z[0]) + "."))
    Q.append((f"¿Cómo agendo una visita en {nom}?",
              "Entra al inmueble que te interesa y toca «Agendar visita»: eliges el día y la franja, y se abre WhatsApp con el código del inmueble para confirmarte." if I else
              "Escríbenos por WhatsApp y te contamos qué hay disponible y cuándo se puede visitar."))
    html_ = ('<section class="faq faq-cj" aria-labelledby="fqc-t"><div class="faq-in"><div class="faq-h">'
             f'<span class="faq-pill">{icono("info")}Lo que más nos preguntan</span><h2 id="fqc-t">Preguntas sobre <em>{e(c["corto"])}</em></h2></div>'
             '<div class="faq-l">' + "".join(f'<details{" open" if n == 0 else ""}><summary>{e(q)}<i aria-hidden="true"></i></summary><p>{e(a)}</p></details>' for n, (q, a) in enumerate(Q))
             + '</div></div></section>')
    ld = {"@context": "https://schema.org", "@type": "FAQPage",
          "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in Q]}
    return html_, ld


def compartir_cj(c, ruta):
    """Botón «Compartir» del conjunto: el mensaje lleva cuántos inmuebles hay hoy, por operación."""
    I = c.get("inmuebles") or []
    na = sum(1 for i in I if i.get("operacion") == "arriendo")
    nv = sum(1 for i in I if i.get("operacion") == "venta")
    partes = [x for x in [f"{na} en arriendo" if na else "", f"{nv} en venta" if nv else ""] if x]
    if partes:
        txt = f"Mira los inmuebles de {c['nombre']} ({c['ciudad']}): " + " y ".join(partes) + " en PETRA:"
    else:
        txt = f"Mira {c['nombre']} ({c['ciudad']}) en PETRA:"
    url = url_abs(ruta)
    n = len(I)
    sub = f'<small>{n} disponible{"s" if n != 1 else ""}</small>' if n else ""
    return (f'<a class="cmp cmp-cj" href="https://wa.me/?text={urllib.parse.quote(txt + " " + url)}" target="_blank" rel="noopener" '
            f'data-t="{e(txt)}" data-u="{e(url)}" data-cj="{e(c["nombre"])}" aria-label="Compartir {e(c["nombre"])}">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg>'
            f'<span>Compartir</span>{sub}</a>'
            '<script>(function(){var a=document.querySelector(".cmp-cj");a&&a.addEventListener("click",function(ev){'
            'window.gtag&&gtag("event","compartir",{conjunto:a.dataset.cj,metodo:navigator.share?"nativo":"whatsapp"});'
            'if(navigator.share){ev.preventDefault();navigator.share({title:document.title,text:a.dataset.t,url:a.dataset.u}).catch(function(){})}})})();</script>')


def og_limpiar():
    """Borra las imágenes de inmuebles que ya no se publican o ya no tienen foto."""
    carpeta = os.path.join(RAIZ, "img", "og")
    if not os.path.isdir(carpeta):
        return
    for nombre in os.listdir(carpeta):
        m = re.match(r"\.?([A-Za-z0-9_-]+)(?:\.jpg|\.origen)$", nombre)
        if m and m.group(1) not in OG_HECHAS:
            os.remove(os.path.join(carpeta, nombre))


# ------------------------------------------------------------------ páginas

webp_landing()
for c in conjuntos:
    c["fotos_ok"] = procesar_fotos(c)

AGENTE_LD = {"@type": "RealEstateAgent", "@id": DOM + "/#petra", "name": "PETRA Plataforma Inmobiliaria", "url": DOM + "/",
             "logo": DOM + "/img/logo.png", "telephone": "+" + S["whatsapp"], "areaServed": sorted({c["ciudad"] for c in conjuntos})}

# --- edificio
for c in conjuntos:
    ruta = c["url"]
    lugar = ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x)
    titulo = t70(f"{c['tipo_plural']} en {c['ops']} en {c['nombre']}, {lugar} | PETRA",
                 f"{c['tipo_plural']} en {c['ops']} en {c['nombre']}, {c['ciudad']} | PETRA",
                 f"{c['tipo_plural']} en {c['ops']} en {c['corto']}, {c['ciudad']} | PETRA",
                 f"{c['tipo_plural']} en {c['ops']} en {c['corto']} | PETRA")
    n = len(c["inmuebles"])
    desc = (f"{c['tipo_plural']} en {c['ops']} en el conjunto {c['nombre']}"
            + (f", barrio {c['barrio']}" if c.get("barrio") else "") + (f" ({c['localidad']})" if c.get("localidad") else "")
            + f", {c['ciudad']}. " + (f"{n} inmuebles con habitaciones y m². " if n else "Fotos, ubicación y oferta disponible. ")
            + "Escríbenos por WhatsApp y agenda tu visita.")
    items = [("Inicio", "/"), (c["ciudad"], f"/ciudades/{c['ciudad_slug']}/")]
    if c.get("barrio"):
        items.append((c["barrio"], f"/barrios/{c['barrio_slug']}/"))
    items.append((c["nombre"], ruta))
    mig, mig_ld = migas(items)
    botones = boton_wa(msg_conj(c), "Contáctanos", c["nombre"], "", "")
    fotos = c["fotos_ok"]
    galeria = ('<div class="galeria">' + "".join(foto_html(f, k == 0) for k, f in enumerate(fotos)) + "</div>") if fotos else \
        '<p class="nota">Aún no tenemos fotos publicadas de este conjunto. Pídelas por WhatsApp.</p>'
    videos = "".join(f'<button class="video" data-id="{e(v["youtube"])}" aria-label="Reproducir video: {e(v["titulo"])}">'
                     f'<img src="https://i.ytimg.com/vi_webp/{e(v["youtube"])}/hqdefault.webp" alt="{e(v["titulo"])}" loading="lazy" width="480" height="360">'
                     f'<span>▶ {e(v["titulo"])}</span></button>' for v in c.get("videos", []))
    # --- Fotos y videos (galería con visor)
    media = list(fotos)
    vistos_src = {f["src"] for f in media}
    for i_ in c["inmuebles"]:
        for f_ in (i_.get("fotos_ok") or []):
            if f_["src"] not in vistos_src:
                media.append(f_); vistos_src.add(f_["src"])
    vids = c.get("videos", [])
    exp = f'<span class="fv-exp">{icono("expandir")}</span>'
    if vids:
        v0 = vids[0]
        principal = (f'<button type="button" class="fv-main video" data-id="{e(v0["youtube"])}" aria-label="Reproducir video: {e(v0["titulo"])}">'
                     f'<img src="https://i.ytimg.com/vi_webp/{e(v0["youtube"])}/maxresdefault.webp" alt="{e(v0["titulo"])}" loading="lazy">'
                     f'<span class="fv-tag">{icono("camara")}Video del conjunto</span><span class="fv-play"></span></button>')
        lado = media[:2]
    elif media:
        principal = (f'<button type="button" class="fv-main" data-i="0" title="Ver foto en grande"><img src="{media[0]["src"]}" alt="{e(media[0]["alt"])}" loading="lazy">'
                     f'<span class="fv-tag">{icono("camara")}Fotos del conjunto</span>{exp}</button>')
        lado = media[1:3]
    else:
        principal = (f'<div class="fv-main fv-vacio"><span>{icono("imgvideo")}</span><p>Aún no tenemos fotos ni videos publicados de este conjunto.</p>'
                     f'{boton_wa("Hola, vi " + c["corto"] + " {origen}. ¿Me envían fotos y videos?", "Pídelas por WhatsApp", c["nombre"], "", "")}</div>')
        lado = []
    off = 0 if vids else 1
    lado_html = "".join(f'<button type="button" class="fv-side" data-i="{k + off}" aria-label="Ver foto en grande"><img src="{f["src_s"]}" alt="{e(f["alt"])}" loading="lazy">{exp}</button>' for k, f in enumerate(lado))
    gal = "".join(f'<button type="button" class="fv-th" data-i="{k}" aria-label="Ver foto {k + 1}"><img src="{f["src_s"]}" alt="{e(f["alt"])}" loading="lazy"></button>' for k, f in enumerate(media))
    fotos_json = e(json.dumps([{"s": f["src"], "a": f["alt"]} for f in media], ensure_ascii=False))
    seccion_fotos = f"""<section class="fv" id="fotos" aria-labelledby="fotos-t" data-fotos="{fotos_json}">
<div class="rec-h"><span class="rec-ib">{icono('imgvideo')}</span><div><h2 id="fotos-t">Fotos y <em>videos</em><i class="rayos" aria-hidden="true"></i></h2><p>Conoce en detalle el conjunto, sus espacios y lo que te espera.</p></div></div>
<div class="fv-top{' solo' if not lado else ''}">{principal}{('<div class="fv-lado">' + lado_html + '</div>') if lado else ''}</div>
{('<div class="fv-gh"><span class="fv-gi">' + icono('camara') + '</span><h3>Galería de fotos</h3><button type="button" class="fv-todas" data-i="0">Ver todas (' + str(len(media)) + ') ' + icono('flecha') + '</button></div><div class="fv-car"><button type="button" class="fv-ar izq" aria-label="Anterior">' + icono('flecha') + '</button><div class="fv-tira">' + gal + '</div><button type="button" class="fv-ar der" aria-label="Siguiente">' + icono('flecha') + '</button></div>') if media else ''}
<div class="fv-box" hidden role="dialog" aria-modal="true" aria-label="Fotos del conjunto"><button type="button" class="fv-x" aria-label="Cerrar">×</button><button type="button" class="fv-nav izq" aria-label="Anterior">{icono('flecha')}</button><figure><img alt="" draggable="false"><figcaption></figcaption><small class="fv-zh">Pellizca o toca dos veces para ampliar</small></figure><button type="button" class="fv-nav der" aria-label="Siguiente">{icono('flecha')}</button></div>
</section>{ZOOM_JS}
<section class="sb" aria-labelledby="sobre-t"><div class="sb-h"><span class="sb-ic">{icono('pin')}</span><div><h2 id="sobre-t">Sobre {e(c['nombre'])}: <span>transporte y lo que hay cerca</span></h2><i class="sb-bar"></i></div></div><div class="sb-t texto">{{TEXTO}}</div></section>
<script>(function(){{var S=document.querySelector('.fv');if(!S)return;var F=JSON.parse(S.dataset.fotos||'[]'),B=S.querySelector('.fv-box'),im=B.querySelector('img'),cap=B.querySelector('figcaption'),i=0;
var rz=petraZoom(im,B,function(d){{ver(i+d)}});
function ver(n){{if(!F.length)return;rz();i=(n+F.length)%F.length;im.src=F[i].s;im.alt=F[i].a;cap.textContent=(i+1)+' / '+F.length+' · '+F[i].a;B.hidden=false;document.body.style.overflow='hidden'}}
function cerrar(){{B.hidden=true;document.body.style.overflow=''}}
S.querySelectorAll('[data-i]').forEach(function(b){{b.addEventListener('click',function(){{ver(+b.dataset.i)}})}});
B.querySelector('.fv-x').onclick=cerrar;B.querySelector('.fv-nav.izq').onclick=function(){{ver(i-1)}};B.querySelector('.fv-nav.der').onclick=function(){{ver(i+1)}};
B.addEventListener('click',function(ev){{if(ev.target===B)cerrar()}});document.addEventListener('keydown',function(ev){{if(B.hidden)return;if(ev.key=='Escape')cerrar();if(ev.key=='ArrowRight')ver(i+1);if(ev.key=='ArrowLeft')ver(i-1)}});
var T=S.querySelector('.fv-tira');if(T){{if(T.scrollWidth<=T.clientWidth+4)S.querySelectorAll('.fv-ar').forEach(function(a){{a.hidden=true}});S.querySelector('.fv-ar.izq').onclick=function(){{T.scrollBy({{left:-T.clientWidth*.8,behavior:'smooth'}})}};S.querySelector('.fv-ar.der').onclick=function(){{T.scrollBy({{left:T.clientWidth*.8,behavior:'smooth'}})}}}}}})();</script>"""
    q = urllib.parse.quote(", ".join(x for x in [c.get("direccion"), c.get("barrio"), c["ciudad"], "Colombia"] if x))
    mapa = (f'<iframe class="mapa" title="Mapa de {e(c["nombre"])}" src="https://www.google.com/maps?q={q}&amp;output=embed" loading="lazy" referrerpolicy="no-referrer-when-downgrade"></iframe>'
            if c.get("direccion") else "")
    mapa_link = f'<p><a href="{e(c["mapa"])}" target="_blank" rel="noopener">Abrir en Google Maps</a></p>' if c.get("mapa") else ""
    # --- Zonas comunes (solo las confirmadas en conjuntos.json) y ubicación
    ZI = [("piscina", "piscina"), ("gimnas", "pesa"), ("salón|salon", "personas"), ("infantil|juegos", "juegos"), ("bbq|asador|parrilla", "parrilla"),
          ("porter", "escudo"), ("parqueadero|parking", "carro"), ("verde|jard|parque", "hoja")]
    def ico_zona(z):
        zl = sin_tildes_web(z)
        for pat, ic in ZI:
            if any(x in zl for x in pat.split("|")):
                return ic
        return "estrella"
    zl = c.get("zonas_comunes") or []
    zonas_html = ("<ul class=\"zc-l\">" + "".join(f'<li><span>{icono(ico_zona(z))}</span>{e(z)}</li>' for z in zl) + "</ul>") if zl else \
        f'<div class="zc-vacio"><p>Estamos confirmando las zonas comunes con la administración de {e(c["corto"])}.</p>{boton_wa("Hola, vi " + c["corto"] + " {origen}. ¿Qué zonas comunes tiene el conjunto?", "Pregúntanos por WhatsApp", c["nombre"], "", "")}</div>'
    fz = c.get("fotos_zonas") or []
    zonas_car = ('<div class="zc-car"><button type="button" class="fv-ar izq zc-ar" aria-label="Anterior">' + icono("flecha") + '</button><div class="zc-tira">'
                 + "".join(f'<figure class="zc-f"><img src="{e(z["src"])}" alt="{e(z["zona"])} en {e(c["corto"])}" loading="lazy"><figcaption>{icono(ico_zona(z["zona"]))}{e(z["zona"])}</figcaption></figure>' for z in fz)
                 + '</div><button type="button" class="fv-ar der zc-ar" aria-label="Siguiente">' + icono("flecha") + '</button></div>') if fz else ""
    SI = {"comercio": "carrito", "colegio": "birrete", "salud": "cruz", "transporte": "bus", "parque": "arbol"}
    sitios = c.get("sitios_cercanos") or []
    sitios_html = ("<ul class=\"ub-s\">" + "".join(f'<li><span>{icono(SI.get(x.get("tipo"), "pin"))}</span><b>{e(x["nombre"])}</b><i>{e(x.get("distancia", ""))}</i></li>' for x in sitios) + "</ul>") if sitios else \
        '<p class="nota">Estamos recopilando los sitios de interés cercanos. Mientras tanto, revisa el mapa o escríbenos por WhatsApp.</p>'
    f0 = (fotos or [None])[0]
    llegar = (f"https://www.google.com/maps/dir/?api=1&destination={c['lat']},{c['lng']}" if c.get("lat") else
              f"https://www.google.com/maps/dir/?api=1&destination={q}")
    ubic_mapa = (f'<div class="ub-m"><div id="ubmapa" data-lat="{c["lat"]}" data-lng="{c["lng"]}" data-n="{e(c["corto"])}"></div><a class="ub-exp" href="{e(c.get("mapa") or llegar)}" target="_blank" rel="noopener" aria-label="Abrir mapa grande">{icono("expandir")}</a></div>'
                 if c.get("lat") else (mapa or '<p class="nota">Ubicación por confirmar.</p>'))
    seccion_zu = f"""<section class="zc" id="zonas" aria-labelledby="zonas-t">
<div class="rec-h"><span class="rec-ib">{icono('piscina')}</span><div><h2 id="zonas-t">Zonas <em>comunes</em><i class="rayos" aria-hidden="true"></i></h2><p>Disfruta de espacios diseñados para tu bienestar y el de tu familia.</p></div></div>
{zonas_html}{zonas_car}
</section>
<section class="ub" id="ubicacion" aria-labelledby="ubic-t">
<div class="rec-h"><span class="rec-ib">{icono('pin')}</span><div><h2 id="ubic-t">Ubicación<i class="rayos" aria-hidden="true"></i></h2><p>Conoce la ubicación del conjunto y todo lo que tienes cerca.</p></div></div>
<div class="ub-g">{ubic_mapa}
<div class="ub-d">
<div class="ub-c">{('<img src="' + f0['src_s'] + '" alt="" loading="lazy">') if f0 else '<span class="ub-ph">' + icono('edificio') + '</span>'}<div><b>{e(c['nombre'])}</b><p>{icono('pin')}<span>{e(c.get('direccion') or 'Dirección por confirmar')}<br>{e(', '.join(x for x in [c.get('barrio'), c.get('localidad'), c['ciudad']] if x))}</span></p></div></div>
<h3>Sitios de interés cercanos</h3>{sitios_html}
<div class="ub-b"><a class="btn nar" href="{e(llegar)}" target="_blank" rel="noopener">{icono('flecha2')}Cómo llegar {icono('flecha')}</a>{('<a class="btn ub-gm" href="' + e(c['mapa']) + '" target="_blank" rel="noopener">' + icono('mapa') + 'Ver en Google Maps ' + icono('externo') + '</a>') if c.get('mapa') else ''}</div>
</div></div>
</section>
{('<link rel="stylesheet" href="/vendor/leaflet-1.9.4/leaflet.css" media="print" data-m="all" onload="this.media=this.dataset.m"><script defer src="/vendor/leaflet-1.9.4/leaflet.js" onload="petraUb()"></script>') if c.get('lat') else ''}
<script>function petraUb(){{var el=document.getElementById('ubmapa');if(!el||!window.L)return;var ll=[+el.dataset.lat,+el.dataset.lng],m=L.map(el,{{scrollWheelZoom:false,zoomControl:false,doubleClickZoom:false}}).setView(ll,16);m.on('dblclick',function(ev){{m.flyTo(ev.latlng,Math.min(m.getZoom()+2,18),{{duration:.6}})}});L.control.zoom({{position:'bottomright'}}).addTo(m);
L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{{z}}/{{y}}/{{x}}',{{maxZoom:19,attribution:'&copy; Esri, OpenStreetMap'}}).addTo(m);
L.marker(ll,{{icon:L.divIcon({{className:'ub-pin',html:'<span class="ub-lb">'+el.dataset.n+'</span><span class="ub-pt"></span>',iconSize:[40,40],iconAnchor:[20,40]}})}}).addTo(m)}}
(function(){{var T=document.querySelector('.zc-tira');if(!T)return;var A=document.querySelectorAll('.zc-ar');if(T.scrollWidth<=T.clientWidth+4)A.forEach(function(a){{a.hidden=true}});A[0].onclick=function(){{T.scrollBy({{left:-T.clientWidth*.8,behavior:'smooth'}})}};A[1].onclick=function(){{T.scrollBy({{left:T.clientWidth*.8,behavior:'smooth'}})}}}})();</script>"""
    zonas = ('<ul class="chips">' + "".join(f"<li>{e(z)}</li>" for z in c["zonas_comunes"]) + "</ul>") if c.get("zonas_comunes") else \
        '<p class="nota">Estamos confirmando las zonas comunes con la administración. Pregúntanos por WhatsApp.</p>'
    texto = "".join(f"<p>{e(p)}</p>" for p in c.get("texto", [])) or (
        f"<p>{e(c['nombre'])} es un conjunto de {e(c['tipo_conjunto'])} en {e(lugar)}"
        + (f", en la dirección {e(c['direccion'])}" if c.get("direccion") else "")
        + ". La administración trabaja con PETRA: escríbenos por WhatsApp y te contamos qué hay disponible en arriendo y en venta, con fotos y horario de visita.</p>")
    inv = ('<div class="ivl">' + "".join(tarjeta_inv(c, i) for i in c["inmuebles"]) + "</div>") if c["inmuebles"] else \
        f'<p>Todavía no hay inmuebles publicados en {e(c["nombre"])}. Escríbenos y te avisamos apenas haya uno en {e(c["ops"])}.</p>'
    otros = [x for x in conjuntos if x is not c and (x.get("barrio_slug") == c.get("barrio_slug") or x["ciudad_slug"] == c["ciudad_slug"])]
    faq_c_html, faq_c_ld = faq_conj(c)
    cuerpo = f"""{mig}
<div class="hero edh">
<div class="edh-t"><span class="edh-ib">{icono('casa')}</span>
<div><h1><span class="edh-n">Inventario <em>disponible</em><i class="rayos" aria-hidden="true"></i></span><span class="edh-pre">{e(c['tipo_plural'])} en {e(c['ops'])} en <b class="edh-pill">{e(c["nombre"])}</b></span></h1>
<p class="edh-l">{icono('pin')}{e(c.get('direccion') or '')}{' · ' if c.get('direccion') else ''}{e(', '.join(x for x in [c.get('barrio'), c.get('localidad'), c['ciudad']] if x))}</p>{compartir_cj(c, ruta)}</div></div>
<div class="edh-f">{('<img src="' + fotos[0]['src'] + '" alt="' + e(fotos[0]['alt']) + '" fetchpriority="high">') if fotos else '<span class="edh-ph">' + icono('edificio') + '</span>'}</div>
</div>
<section class="ivs" id="inventario" aria-labelledby="inv-t">
<h2 id="inv-t" class="sr">Inventario de {e(c['nombre'])}</h2>
<div class="ivh"><span class="ivn">{icono('edificio')}{n} inmueble{'s' if n != 1 else ''} disponible{'s' if n != 1 else ''}</span>
{('<div class="ivf" role="group" aria-label="Filtrar"><button type="button" data-o="" aria-pressed="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/></svg>Todos</button><button type="button" data-o="venta" aria-pressed="false">' + icono('etiqueta') + 'Venta</button><button type="button" data-o="arriendo" aria-pressed="false">' + icono('llave') + 'Arriendo</button></div>') if n > 1 else ''}
{('<label class="ivo">Ordenar por:<select class="iv-ord"><option value="pub">Más recientes</option><option value="pa">Menor precio</option><option value="pd">Mayor precio</option><option value="m2">Mayor área</option></select></label><div class="ivv" role="group" aria-label="Vista"><button type="button" data-v="g" aria-pressed="true" aria-label="Cuadrícula"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/></svg></button><button type="button" data-v="l" aria-pressed="false" aria-label="Lista"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/></svg></button></div>') if n > 1 else ''}</div>
{inv}
{alerta_banner(c['corto'])}</section>
<script>(function(){{var l=document.querySelector('.ivl'),o=document.querySelector('.iv-ord');if(!l||!o)return;
o.addEventListener('change',function(){{var c=[].slice.call(l.children),v=o.value;c.sort(function(a,b){{var A=a.dataset,B=b.dataset;if(v=='pa')return ((+A.precio||9e15)-(+B.precio||9e15));if(v=='pd')return (+B.precio)-(+A.precio);if(v=='m2')return (+B.m2)-(+A.m2);return (B.pub||'').localeCompare(A.pub||'')}});c.forEach(function(x){{l.appendChild(x)}})}});
document.querySelectorAll('.ivf button').forEach(function(b){{b.addEventListener('click',function(){{document.querySelectorAll('.ivf button').forEach(function(x){{x.setAttribute('aria-pressed',x===b)}});[].slice.call(l.children).forEach(function(c){{c.hidden=b.dataset.o&&c.dataset.op!=b.dataset.o}})}})}});
document.querySelectorAll('.ivv button').forEach(function(b){{b.addEventListener('click',function(){{document.querySelectorAll('.ivv button').forEach(function(x){{x.setAttribute('aria-pressed',x===b)}});l.classList.toggle('lista',b.dataset.v=='l')}})}})}})();</script>
{seccion_fotos.replace("{TEXTO}", texto)}
{seccion_zu}
{faq_c_html}
<section aria-labelledby="mas-t"><h2 id="mas-t">Otros conjuntos en {e(c['ciudad'])}</h2>
<p>{f'<a href="/barrios/{c["barrio_slug"]}/">Inmuebles en {e(c["barrio"])}</a> · ' if c.get('barrio') else ''}<a href="/ciudades/{c['ciudad_slug']}/">Inmuebles en {e(c['ciudad'])}</a> · <a href="/#buscar">Buscar en todos los edificios</a></p>
{('<div class="lista">' + ''.join(tarjeta_conj(x) for x in otros[:6]) + '</div>') if otros else ''}
</section>"""
    complejo = limpiar({
        "@context": "https://schema.org", "@type": "ApartmentComplex" if c.get("tipo_conjunto") != "casas" else "Residence",
        "@id": url_abs(ruta) + "#conjunto", "name": c["nombre"], "url": url_abs(ruta), "description": desc,
        "address": direccion_ld(c), "hasMap": c.get("mapa"),
        "containedInPlace": {"@type": "Place", "name": ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x)},
        "image": [url_abs(f["src"]) for f in fotos],
        "amenityFeature": [{"@type": "LocationFeatureSpecification", "name": z, "value": True} for z in c.get("zonas_comunes", [])],
        "numberOfAvailableAccommodationUnits": (n or None) if c.get("tipo_conjunto") != "casas" else None,
        "containsPlace": [{"@type": i["schema_tipo"], "name": i["titulo"], "url": url_abs(i["url"])} for i in c["inmuebles"]],
    })
    pagina(ruta, titulo, desc, cuerpo + f'<i id="visto" hidden data-conj="{c["slug"]}"></i>', [complejo, mig_ld, faq_c_ld], og_img=c["og"], tipo_pagina="edificio")

    # --- inmuebles
    for i in c["inmuebles"]:
        r = i["url"]
        pr = precio_txt(i)
        partes = [f"{i['tipo_txt']} en {i['operacion']} en {c['corto']}" + (f", barrio {c['barrio']}" if c.get("barrio") else "") + f", {c['ciudad']}."]
        if i["ubic"]:
            partes.append(cap(i["ubic"]) + ".")
        dets = ", ".join(x for x in [f"{i['habitaciones']} habitaciones" if i.get("habitaciones") else "",
                                      f"{i['banos']} baños" if i.get("banos") else "", f"{i['m2']} m²" if i.get("m2") else ""] if x)
        if dets:
            partes.append(dets[0].upper() + dets[1:] + ".")
        partes.append(f"Precio: {pr}." if pr else "Precio: consultar.")
        partes.append(f"Código {i['codigo']}.")
        partes.append("Escríbenos por WhatsApp y agenda tu visita.")
        d = " ".join(partes)
        it = items + [(i["tipo_txt"] + (" · " + i["ubic"] if i["ubic"] else ""), r)]
        it[-2] = (c["nombre"], ruta)
        mig, mig_ld = migas(it)

        def dato(etq, val):
            return f'<div class="dato"><small>{etq}</small><b>{val}</b></div>' if val else f'<div class="dato"><small>{etq}</small><b class="consultar">Consultar</b></div>'
        datos = "".join([
            dato("Precio", e(pr) if pr else ""), dato("Habitaciones", i.get("habitaciones")), dato("Baños", i.get("banos")),
            dato("Área", f"{i['m2']} m²" if i.get("m2") else ""),
            dato("Operación", i["operacion"].capitalize()),
            dato("Ubicación en el conjunto", e(cap(i["ubic"])) if i["ubic"] else ""),
        ])
        chips = "".join(f"<li>{e(x)}</li>" for x in i.get("caracteristicas", []))
        arr = i["operacion"] == "arriendo"
        sector = c.get("barrio") or c["corto"]
        region = "Bogotá D.C" if c["ciudad"] == "Bogotá" else f"{c['ciudad']}, Cundinamarca"
        fem = i["tipo_txt"].lower().endswith(("a", "ón"))
        intro = (f"{i['tipo_txt']}{' de ' + str(i['m2']) + ' m²' if i.get('m2') else ''} ubicad{'a' if fem else 'o'} en el sector {sector}, {region}."
                 + (f" {cap(i['ubic'])}." if i["ubic"] else ""))
        def ic(etq, val, cls=""):
            return f'<div class="ic{cls}"><small>{etq}</small>{val if val else "<b class=consultar>Consultar</b>"}</div>'
        cards = "".join([
            ic("Canon de arrendamiento" if arr else "Precio de venta", (f'<b class="ic-p">{e(pesos(i["precio"]))}</b>' + ('<span>mensuales</span>' if arr else '') + (f'<s class="ic-antes">Antes {e(pesos(i["precio_antes"]))}</s>' if i.get("precio_antes") else '')) if i.get("precio")
               else '<b class=consultar>Consultar</b>' + boton_wa(msg_precio(c, i), "Pedir precio", c["nombre"], i["codigo"], i["operacion"], clase="ppr", num=i.get("wa_anunciante"), ev="pedir_precio"), " ic-pr"),
            ic("Área", f"<b>{i['m2']} m²</b>" if i.get("m2") else ""),
            ic("Habitaciones", f"<b>{i['habitaciones']}</b>") if i.get("habitaciones") else "",
            ic("Baños", f"<b>{i['banos']}</b>") if i.get("banos") else "",
            ic("Dirección", f"<span>{e(c['direccion'])}, {e(c['ciudad'])}</span>" if c.get("direccion") else ""),
            ic("Código", f"<span>{e(i['codigo'])}</span>"),
            ic("Operación", f"<b class=ic-op>{e(cap(i['operacion']))}</b>"),
        ])
        v = verificacion(c, i)
        filas = [("ok" if "verificado" in v else "pend", "check" if "verificado" in v else "arena", "Inmueble verificado por PETRA" if "verificado" in v else "Inmueble en proceso de verificación")]
        if "disponible" in v:
            filas.append(("ok", "calendario", "Disponibilidad confirmada"))
        filas += [("ok" if "fotos" in v else "pend", "imagen", "Fotografías reales confirmadas" if "fotos" in v else "Fotografías reales pendientes de confirmación"),
                  ("ok" if "agente" in v else "pend", "persona", "Agente responsable asignado" if "agente" in v else "Agente responsable por asignar")]
        vp = "".join(f'<li class="{k}">{icono(n)}<span>{t}</span></li>' for k, n, t in filas)
        f1 = foto_inm(c, i)
        foto1 = (f'<img src="{f1["src"]}" alt="{e(i["tipo_txt"])} en {e(i["operacion"])} en {e(c["corto"])}" fetchpriority="high" width="960" height="720">' if f1
                 else f'{ph_foto(tipo_icono(i["tipo"]))}')
        msg = msg_inm(c, i)
        num_an = i.get("wa_anunciante")
        contacto = (f'<a class="inm-ct" href="{wa_href(msg, num_an)}" target="_blank" rel="noopener" data-wa="{e(msg)}"{(' data-num="' + e(num_an) + '"') if num_an else ''} data-conjunto="{e(c["nombre"])}" '
                    f'data-inmueble="{e(i["codigo"])}" data-op="{e(i["operacion"])}"><span class="inm-ct-i">{WA_SVG}</span>'
                    f'<span><b>Contacto:</b> Comunícate con nuestro equipo para conocer más detalles y agendar una visita.</span>{icono("flecha")}</a>')
        mv = msg_visita(c, i)
        datos_v = (f'href="{wa_href(mv, num_an)}" target="_blank" rel="noopener" data-wa="{e(mv)}"{(' data-num="' + e(num_an) + '"') if num_an else ''} '
                   f'data-conjunto="{e(c["nombre"])}" data-inmueble="{e(i["codigo"])}" data-op="{e(i["operacion"])}"')
        pv_txt = precio_txt(i)
        txt_c = f"Mira este {i['tipo_txt'].lower()} en {i['operacion']} en {c['corto']}" + (f" por {pv_txt}" if pv_txt else "") + " en PETRA:"
        url_c = url_abs(r)
        compartir = (f'<a class="cmp" href="https://wa.me/?text={urllib.parse.quote(txt_c + " " + url_c)}" target="_blank" rel="noopener" '
                     f'data-t="{e(txt_c)}" data-u="{e(url_c)}" data-cod="{e(i["codigo"])}" aria-label="Compartir este inmueble">'
                     '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg><span>Compartir</span></a>'
                     '<script>(function(){document.querySelectorAll(".cmp").forEach(function(a){a.addEventListener("click",function(ev){'
                     'window.gtag&&gtag("event","compartir",{inmueble:a.dataset.cod,metodo:navigator.share?"nativo":"whatsapp"});'
                     'if(navigator.share){ev.preventDefault();navigator.share({title:document.title,text:a.dataset.t,url:a.dataset.u}).catch(function(){})}})})})();</script>')
        agendar = (f'<div class="agv-w"><a class="agv" id="agv" {datos_v}>{icono("calendario")}<span>Agendar visita</span></a>{compartir}{ficha_html(c, i, url_c, num_an)}{estado_img_html(c, i, url_c, txt_c)}'
                   f'<small>Te respondemos por WhatsApp con los horarios disponibles.</small></div>'
                   f'<div class="agv-bar" id="agv-bar" hidden><div><small>{e(i["tipo_txt"])} · {e(i["codigo"])}</small>'
                   f'<b>{e(pv_txt) if pv_txt else "Precio: consultar"}</b></div>'
                   f'<a class="agv" {datos_v}>{icono("calendario")}<span>Agendar visita</span></a></div>'
                   '<script>(function(){var a=document.getElementById("agv"),b=document.getElementById("agv-bar");if(!a||!b||!window.IntersectionObserver)return;'
                   'new IntersectionObserver(function(x){var v=!x[0].isIntersecting;b.hidden=!v;document.body.classList.toggle("agv-on",v)}).observe(a)})();</script>')
        hermanos = [x for x in c["inmuebles"] if x is not i]
        vistas, gal = set(), []
        for f in (i.get("fotos_ok") or []) + (c.get("fotos_ok") or []):
            if f["src"] not in vistas:
                vistas.add(f["src"]); gal.append(f)
        vids = c.get("videos") or []
        if gal:
            pv = ('<button type="button" class="cg-ar izq" aria-label="Foto anterior">' + icono("chevron") + '</button><button type="button" class="cg-ar der" aria-label="Foto siguiente">' + icono("chevron") + '</button>') if len(gal) > 1 else ''
            mini = gal[1:7] if not vids else gal[1:6]
            th = "".join(f'<button type="button" class="cg-t" data-n="{n + 1}" aria-label="Ver foto {n + 2}"><img src="{f["src_s"]}" alt="" loading="lazy" decoding="async"></button>' for n, f in enumerate(mini))
            if vids:
                th += (f'<button type="button" class="cg-t cg-vt" data-tab="videos" aria-label="Ver video"><img src="https://i.ytimg.com/vi_webp/{e(vids[0]["youtube"])}/hqdefault.webp" alt="" loading="lazy">'
                       f'<span>{icono("play")}Ver video</span></button>')
            p_fotos = (f'<div class="cg{"" if len(gal) > 1 else " uno"}" data-g="{e(json.dumps([f["src"] for f in gal]))}"><div class="cg-m"><img src="{gal[0]["src"]}" alt="{e(gal[0]["alt"])}" loading="lazy" decoding="async">{pv}'
                       f'<span class="cg-n">{icono("imagen")}<b>1</b> / {len(gal)}</span></div>' + (f'<div class="cg-ts" style="--c:{min(3, th.count("cg-t"))}">{th}</div>' if th else '') + '</div>')
        else:
            p_fotos = (f'<div class="cg-vacio"><span>{icono("imagen")}</span><p>Aún no tenemos fotos publicadas de {e(c["corto"])}.</p>'
                       f'{boton_wa("Hola, vi " + c["corto"] + " {origen}. ¿Me envían fotos?", "Pídelas por WhatsApp", c["nombre"], i["codigo"], i["operacion"])}</div>')
        p_vids = ('<div class="cg-vs">' + "".join(f'<button class="video" data-id="{e(v["youtube"])}" aria-label="Reproducir video: {e(v["titulo"])}"><img src="https://i.ytimg.com/vi_webp/{e(v["youtube"])}/hqdefault.webp" alt="{e(v["titulo"])}" loading="lazy" width="480" height="360"><span>{icono("play")}{e(v["titulo"])}</span></button>' for v in vids) + '</div>') if vids else \
            (f'<div class="cg-vacio"><span>{icono("play")}</span><p>Aún no tenemos videos publicados de {e(c["corto"])}.</p>'
             f'{boton_wa("Hola, vi " + c["corto"] + " {origen}. ¿Me envían un video del conjunto?", "Pide un video por WhatsApp", c["nombre"], i["codigo"], i["operacion"])}</div>')
        conj_html = f"""<section class="cj" aria-labelledby="conj-t">
<h2 id="conj-t" class="inm-k"><span class="inm-ki">{icono('casa')}</span>El conjunto: {e(c['nombre'])}</h2>
<div class="cj-tabs" role="group" aria-label="Secciones"><button type="button" data-tab="fotos" aria-pressed="true">{icono('imagen')}Fotos</button><button type="button" data-tab="videos" aria-pressed="false">{icono('play')}Videos</button><a href="{'#otros' if hermanos else ruta + '#inventario'}">{icono('listado')}Inventario</a><a href="{ruta}#ubicacion">{icono('pin')}Mapa</a><a href="{ruta}#zonas">{icono('personas')}Zonas comunes</a></div>
<div class="cj-p" data-p="fotos">{p_fotos}</div><div class="cj-p" data-p="videos" hidden>{p_vids}</div>
</section>
{('<div class="fv-box inm-v" hidden role="dialog" aria-modal="true" aria-label="Fotos del inmueble"><button type="button" class="fv-x" aria-label="Cerrar">×</button><button type="button" class="fv-nav izq" aria-label="Anterior">' + icono('flecha') + '</button><figure><img alt="" draggable="false"><figcaption></figcaption><small class="fv-zh">Pellizca o toca dos veces para ampliar</small></figure><button type="button" class="fv-nav der" aria-label="Siguiente">' + icono('flecha') + '</button></div>' + ZOOM_JS) if gal else ''}
<script>(function(){{var S=document.querySelector('.cj');if(!S)return;
function tab(t){{S.querySelectorAll('.cj-tabs [data-tab]').forEach(function(b){{b.setAttribute('aria-pressed',b.dataset.tab==t)}});S.querySelectorAll('.cj-p').forEach(function(p){{p.hidden=p.dataset.p!=t}})}}
S.querySelectorAll('[data-tab]').forEach(function(b){{b.addEventListener('click',function(){{tab(b.dataset.tab)}})}});
var g=S.querySelector('.cg');if(!g)return;var L=JSON.parse(g.dataset.g),k=0,im=g.querySelector('.cg-m img'),n=g.querySelector('.cg-n b');
function ir(x){{k=(x+L.length)%L.length;im.style.opacity=0;setTimeout(function(){{im.src=L[k];im.style.opacity=1}},150);n.textContent=k+1;g.querySelectorAll('.cg-t[data-n]').forEach(function(t){{t.classList.toggle('on',+t.dataset.n==k)}})}}
g.querySelectorAll('.cg-ar').forEach(function(b){{b.addEventListener('click',function(){{ir(k+(b.classList.contains('der')?1:-1))}})}});
g.querySelectorAll('.cg-t[data-n]').forEach(function(t){{t.addEventListener('click',function(){{ir(+t.dataset.n)}})}});
var B=document.querySelector('.fv-box.inm-v');if(!B||!window.petraZoom)return;var vi=B.querySelector('img'),vc=B.querySelector('figcaption'),j=0;
var rz=petraZoom(vi,B,function(d){{ver(j+d)}});
function ver(x){{rz();j=(x+L.length)%L.length;vi.src=L[j];vc.textContent=(j+1)+' / '+L.length;B.hidden=false;document.body.style.overflow='hidden'}}
function cerrar(){{B.hidden=true;document.body.style.overflow=''}}
im.addEventListener('click',function(){{ver(k);window.gtag&&gtag('event','ver_foto_grande',{{}})}});
var f1=document.querySelector('.inm-f img');if(f1)f1.addEventListener('click',function(){{var x=L.indexOf(f1.getAttribute('src'));ver(x<0?0:x);window.gtag&&gtag('event','ver_foto_grande',{{}})}});
B.querySelector('.fv-x').onclick=cerrar;B.querySelector('.fv-nav.izq').onclick=function(){{ver(j-1)}};B.querySelector('.fv-nav.der').onclick=function(){{ver(j+1)}};
if(L.length<2)B.querySelectorAll('.fv-nav').forEach(function(b){{b.hidden=true}});
B.addEventListener('click',function(ev){{if(ev.target===B)cerrar()}});document.addEventListener('keydown',function(ev){{if(B.hidden)return;if(ev.key=='Escape')cerrar();if(ev.key=='ArrowRight')ver(j+1);if(ev.key=='ArrowLeft')ver(j-1)}})}})();</script>"""
        cuerpo = f"""{mig}
<div class="hero inm2">
<p class="inm-k"><span class="inm-ki">{icono('casa')}</span>Inmueble en {e(i['operacion'])}{(' <span class="nuevo nuevo-k">Nuevo · ' + ('publicado hoy' if dias_publicado(i) == 0 else 'publicado ayer' if dias_publicado(i) == 1 else f'publicado hace {dias_publicado(i)} días') + '</span>') if es_nuevo(i) else ''}</p>
<div class="inm-top">
<div class="inm-f">{foto1}</div>
<div class="inm-d">
<h1>{e(i['tipo_txt'])} en {e(i['operacion'])} en {e(sector)}, {e(c['ciudad'])}</h1>
<p class="inm-intro">{e(intro)}</p>
{antig_html(i)}<div class="inm-c">{cards}</div>
{m2_comparar(c, i)}
{agendar}
</div></div>
<div class="inm-bx">
<section class="inm-vp" aria-labelledby="vp-t"><h2 id="vp-t"><span class="inm-ok">{icono('check')}</span>Verificación PETRA</h2><ul>{vp}</ul></section>
<section class="inm-in" aria-labelledby="in-t"><h2 id="in-t">{icono('info')}Información del inmueble</h2>
<p>Inmueble disponible para {'arrendamiento' if arr else 'la venta'}. Consulta la información sobre habitaciones, baños, ubicación y condiciones {'del contrato' if arr else 'de la negociación'} directamente con el agente inmobiliario.</p>
{'<ul class="chips">' + chips + '</ul>' if chips else ''}</section>
</div>
{simulador_html(i)}
{contacto}
</div>
{conj_html}
{('<section class="ots" id="otros" aria-labelledby="otros-t"><h2 id="otros-t">Otros inmuebles en ' + e(c['nombre']) + '</h2><div class="ot-l">' + ''.join(tarjeta_ot(c, x) for x in hermanos[:6]) + '</div>' + (f'<p class="ot-mas"><a href="{ruta}#inventario">Ver los {len(hermanos) + 1} inmuebles de {e(c["corto"])} {icono("flecha")}</a></p>' if len(hermanos) > 6 else '') + '</section>') if hermanos else ''}
{parecidos_html(c, i)}
<section><p>{f'<a href="/barrios/{c["barrio_slug"]}/">Inmuebles en {e(c["barrio"])}</a> · ' if c.get('barrio') else ''}<a href="/ciudades/{c['ciudad_slug']}/">Inmuebles en {e(c['ciudad'])}</a> · <a href="/">Inicio</a></p></section>"""
        oferta = limpiar({"@type": "Offer", "businessFunction": "http://purl.org/goodrelations/v1#" + ("LeaseOut" if i["operacion"] == "arriendo" else "Sell"),
                          "priceCurrency": "COP", "price": i.get("precio"), "availability": "https://schema.org/InStock",
                          "url": url_abs(r), "offeredBy": {"@id": DOM + "/#petra"}})
        listing = limpiar({
            "@context": "https://schema.org", "@type": "RealEstateListing", "@id": url_abs(r) + "#aviso",
            "name": i["titulo"], "description": d, "url": url_abs(r), "datePosted": i.get("publicado") or HOY,
            "image": [url_abs(f["src"]) for f in c["fotos_ok"]],
            "offers": oferta,
            "mainEntity": {"@type": i["schema_tipo"], "name": i["titulo"], "numberOfRooms": i.get("habitaciones"),
                           "numberOfBedrooms": i.get("habitaciones"), "numberOfBathroomsTotal": i.get("banos"),
                           "floorSize": {"@type": "QuantitativeValue", "value": i["m2"], "unitCode": "MTK"} if i.get("m2") else None,
                           "address": direccion_ld(c), "containedInPlace": {"@id": url_abs(ruta) + "#conjunto"}},
        })
        f_v = foto_inm(c, i)
        d_inm = json.dumps({"u": r, "c": i["codigo"], "o": i["operacion"], "p": precio_txt(i) or "", "f": f_v["src_s"] if f_v else "",
                            "t": f'{i["tipo_txt"]} · {c["corto"]}'}, ensure_ascii=False)
        _b = f"{i['tipo_txt']} en {i['operacion']} en {c['corto']}"
        pagina(r, t70(f"{_b}, {c['ciudad']} · {i['codigo']} | PETRA", f"{_b} · {i['codigo']} | PETRA",
                      f"{i['tipo_txt']} en {i['operacion']} · {i['codigo']} | PETRA"), d, cuerpo + vrec_html(i["codigo"]) + f'<i id="visto" hidden data-conj="{c["slug"]}" data-inm="{e(d_inm)}"></i>', [listing, {"@context": "https://schema.org", **AGENTE_LD}, mig_ld],
               og_img=og_inmueble(c, i), tipo_pagina="inmueble")


og_limpiar()

# --- inmuebles retirados: el enlace viejo sigue funcionando y muestra alternativas
REG_PUB = os.path.join(RAIZ, "pi", "web", "publicados.json")
try:
    with open(REG_PUB, encoding="utf-8") as fh:
        registro = json.load(fh)
except (OSError, ValueError):
    registro = {}
publicadas = set()
for c in conjuntos:
    for i in c["inmuebles"]:
        publicadas.add(i["url"])
        registro[i["url"]] = limpiar({"cj": c["slug"], "c": i["codigo"], "t": i["titulo"], "op": i["operacion"], "tipo": i["tipo_txt"],
                                     "p": i.get("precio"), "pa": i.get("precio_antes"), "fb": i.get("bajo")})
with open(REG_PUB, "w", encoding="utf-8") as fh:
    json.dump(dict(sorted(registro.items())), fh, ensure_ascii=False, indent=1)
    fh.write("\n")
viejas = {"/" + v.strip("/") + "/" for v in D.get("redirecciones", {})}
por_slug = {c["slug"]: c for c in conjuntos}
RETIRADAS = set()
for url, x in sorted(registro.items()):
    if url in publicadas or url in viejas:
        continue
    c = por_slug.get(x["cj"])
    lugar = c["corto"] if c else "este conjunto"
    msg = (f"Hola, vi {{origen}} el {x['tipo'].lower()} en {x['op']} de {lugar} (código {x['c']}), "
           f"pero ya no está disponible. ¿Tienen algo parecido?")
    tipo_k = next((k for k, v in TIPOS.items() if v[0] == x["tipo"]), "")
    def _cerca(i):
        if x.get("p") and i.get("precio"):
            return min(abs(i["precio"] - x["p"]) / x["p"], 1)
        return 1.5
    if c and c["inmuebles"]:
        otros = sorted(c["inmuebles"], key=lambda i: (i["operacion"] != x["op"], i["tipo"] != tipo_k, _cerca(i), completitud(i)))
        alt = (f'<section class="ots" aria-labelledby="otros-t"><h2 id="otros-t">Disponibles en {e(c["nombre"])}</h2>'
               f'<div class="ot-l">{"".join(tarjeta_ot(c, i) for i in otros[:6])}</div>'
               + (f'<p class="ot-mas"><a href="{c["url"]}#inventario">Ver los {len(otros)} inmuebles de {e(c["corto"])} {icono("flecha")}</a></p>' if len(otros) > 6 else "")
               + "</section>")
    else:
        alt = ""
    if c and tipo_k:  # parecidos en otros conjuntos de la misma ciudad (mismo tipo y operación, precio cercano)
        alt += parecidos_html(c, {"operacion": x["op"], "tipo": tipo_k, "precio": x.get("p"), "habitaciones": None, "tipo_txt": x["tipo"]})
    ult = (f'<p class="ret-p">Último precio publicado: <b>{pesos(x["p"])}{" al mes" if x["op"] == "arriendo" else ""}</b></p>') if x.get("p") else ""
    enlaces = []
    if c:
        enlaces.append(f'<a href="{c["url"]}">Ver {e(c["corto"])}</a>')
        enlaces.append(f'<a href="/ciudades/{c["ciudad_slug"]}/">Inmuebles en {e(c["ciudad"])}</a>')
    enlaces += ['<a href="/inmobiliaria/">Todos los inmuebles</a>', '<a href="/">Inicio</a>']
    cuerpo = f"""<section class="ret">
<p class="ret-k">Código {e(x['c'])}</p>
<h1>Este inmueble ya no está disponible</h1>
<p>El {e(x['tipo'].lower())} en {e(x['op'])} de {e(lugar)} ya no está publicado. Puede que ya se haya {'arrendado' if x['op'] == 'arriendo' else 'vendido'}.
Escríbenos y te mostramos opciones parecidas.</p>
{ult}<p class="ret-b">{boton_wa(msg, "Buscar algo parecido por WhatsApp", c["corto"] if c else "", x["c"], x["op"])}</p>
<p class="ret-l">{" · ".join(enlaces)}</p>
</section>
{alt}"""
    doc = documento(url, x["t"] + " · No disponible | PETRA", f"Este inmueble ya no está disponible. Mira otros inmuebles en {lugar} con PETRA.",
                    f'<main class="wrap">\n{cuerpo}\n</main>', (), c["og"] if c else None, "retirado")
    doc = doc.replace('<meta name="robots" content="index,follow">', '<meta name="robots" content="noindex,follow">', 1)
    escribir(url.lstrip("/") + "index.html", doc)
    RETIRADAS.add(url.strip("/"))


# --- página de error 404 (la sirve el hosting cuando una ruta no existe)
cds = {}
for c in conjuntos:
    if c["inmuebles"]:
        cds.setdefault((c["ciudad_slug"], c["ciudad"]), 0)
        cds[(c["ciudad_slug"], c["ciudad"])] += len(c["inmuebles"])
chips404 = "".join(f'<li><a href="/ciudades/{s}/">{e(n)} <small>{k}</small></a></li>' for (s, n), k in sorted(cds.items(), key=lambda x: -x[1]))
cuerpo404 = f"""<section class="ret e404">
<p class="ret-k">Error 404</p>
<h1>No encontramos esta página</h1>
<p>Puede que el enlace esté mal escrito o que la página ya no exista. Desde aquí puedes seguir buscando tu inmueble.</p>
<p class="ret-b"><a class="btn" href="/inmobiliaria/">Ver inmuebles disponibles</a> {boton_wa("Hola, llegué a una página que no existe {origen}. ¿Me ayudan a encontrar un inmueble?", "Escríbenos por WhatsApp")}</p>
<h2>Busca por ciudad</h2>
<ul class="chips e404-c">{chips404}</ul>
<p class="ret-l"><a href="/">Inicio</a> · <a href="/conjuntos/">Edificios conectados</a> · <a href="/#como-funciona">Cómo funciona</a> · <a href="/#preguntas">Preguntas frecuentes</a></p>
</section>"""
doc404 = documento("/404.html", "Página no encontrada | PETRA", "La página que buscas no existe. Mira los inmuebles disponibles en PETRA.",
                   f'<main class="wrap">\n{cuerpo404}\n</main>', (), None, "error")
doc404 = doc404.replace('<meta name="robots" content="index,follow">', '<meta name="robots" content="noindex,follow">', 1)
doc404 = re.sub(r'<link rel="canonical" href="[^"]*">\n?', "", doc404, count=1)
escribir("404.html", doc404)

# --- app instalable: manifiesto, página sin conexión y service worker
cuerpo_off = f"""<section class="ret e404">
<p class="ret-k">Sin conexión</p>
<h1>No hay internet en este momento</h1>
<p>Revisa tu conexión y vuelve a intentarlo. Las páginas que ya abriste siguen disponibles.</p>
<p class="ret-b"><a class="btn" href="/" onclick="location.reload();return false">Reintentar</a> <a class="btn" href="/inmobiliaria/">Inmuebles disponibles</a></p>
</section>"""
doc_off = documento("/sin-conexion.html", "Sin conexión | PETRA", "No hay conexión a internet.", f'<main class="wrap">\n{cuerpo_off}\n</main>', (), None, "error")
doc_off = doc_off.replace('<meta name="robots" content="index,follow">', '<meta name="robots" content="noindex,nofollow">', 1)
doc_off = re.sub(r'<link rel="canonical" href="[^"]*">\n?', "", doc_off, count=1)
escribir("sin-conexion.html", doc_off)

# --- página interna de datos faltantes (no se indexa ni va al sitemap)
def _df():
    filas, tot = [], {"inm": 0, "precio": 0, "foto": 0, "m2": 0, "hab": 0}
    for c in conjuntos:
        I = c["inmuebles"]
        f = {"precio": [i["codigo"] for i in I if not i.get("precio")], "foto": [i["codigo"] for i in I if not foto_inm(c, i)],
             "m2": [i["codigo"] for i in I if not i.get("m2")], "hab": [i["codigo"] for i in I if not i.get("habitaciones") and i["tipo"] not in ("parqueadero", "local", "oficina", "lote")]}
        cj = [t for t, ok in (("foto de fachada", c.get("fotos_ok")), ("coordenadas", c.get("lat") and c.get("lng")), ("barrio", c.get("barrio")), ("dirección", c.get("direccion"))) if not ok]
        tot["inm"] += len(I)
        for k in f:
            tot[k] += len(f[k])
        peso = len(f["precio"]) * 3 + len(f["foto"]) * 2 + len(f["m2"]) + len(f["hab"]) + len(cj) * 4
        if peso:
            filas.append((peso, c, f, cj))
    filas.sort(key=lambda x: (-x[0], x[1]["nombre"]))
    ocultos = [(n, q) for n, cosa, q in FALTA if cosa == "conjunto sin publicar"]
    nom = {"precio": "precio", "foto": "foto", "m2": "m²", "hab": "habitaciones"}
    def bloque(peso, c, f, cj):
        I = len(c["inmuebles"])
        txt = [f"{c['nombre']} ({c['ciudad']}) — datos que faltan:"]
        if cj:
            txt.append("• Conjunto: " + ", ".join(cj))
        for k in ("precio", "foto", "m2", "hab"):
            if f[k]:
                txt.append(f"• Sin {nom[k]} ({len(f[k])}): " + ", ".join(f[k]))
        chips = "".join(f'<span class="df-c{" df-0" if not f[k] else ""}">Sin {nom[k]} <b>{len(f[k])}</b></span>' for k in ("precio", "foto", "m2", "hab") if I)
        cjh = (f'<p class="df-cj">Conjunto: falta {e(", ".join(cj))}</p>') if cj else ""
        det = "".join(f'<p><b>Sin {nom[k]}:</b> {e(", ".join(f[k]))}</p>' for k in ("precio", "foto", "m2", "hab") if f[k])
        return (f'<article class="df-f"><div class="df-h"><h2><a href="{c["url"]}">{e(c["nombre"])}</a></h2><small>{e(c["ciudad"])} · {I} inmueble{"s" if I != 1 else ""}</small></div>'
                f'{cjh}<div class="df-cs">{chips}</div>'
                + (f'<details><summary>Ver códigos</summary>{det}</details>' if det else "")
                + f'<button type="button" class="df-cp" data-t="{e(chr(10).join(txt))}">Copiar lista</button></article>')
    pct = lambda k: round(100 * tot[k] / tot["inm"]) if tot["inm"] else 0
    resumen = "".join(f'<li><b>{tot[k]}</b><span>sin {nom[k]} ({pct(k)} %)</span></li>' for k in ("precio", "foto", "m2", "hab"))
    cuerpo = f"""<section class="df">
<p class="ret-k">Uso interno · no aparece en Google</p>
<h1>Datos que faltan</h1>
<p>Actualizado el {fecha_es(HOY)[1]} con el inventario publicado ({tot["inm"]} inmuebles en {len(conjuntos)} conjuntos). Mientras falte un dato, la web muestra «Consultar». Arriba están los conjuntos donde más falta.</p>
<ul class="df-r">{resumen}</ul>
<div class="df-l">{"".join(bloque(*x) for x in filas)}</div>
{('<h2 class="df-t2">Conjuntos sin publicar</h2><ul class="df-o">' + "".join(f"<li><b>{e(n)}</b> — {e(q)}</li>" for n, q in ocultos) + "</ul>") if ocultos else ""}
</section>
<style>.df{{max-width:980px;margin:0 auto;padding:30px 0 50px}}.df h1{{margin:6px 0 8px}}
.df-r{{list-style:none;padding:0;margin:18px 0 24px;display:grid;grid-template-columns:repeat(4,1fr);gap:10px}}.df-r li{{background:#fff;border:1px solid var(--line);border-radius:16px;padding:14px}}.df-r b{{display:block;font-size:28px;color:#B4471A}}.df-r span{{font-size:13px;color:var(--muted)}}
.df-l{{display:grid;gap:12px}}.df-f{{background:#fff;border:1px solid var(--line);border-radius:18px;padding:16px 18px}}.df-h{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}}.df-h h2{{font-size:18px;margin:0}}.df-h a{{color:#0B3B2C}}.df-h small{{color:var(--muted)}}
.df-cj{{margin:8px 0 0;color:#B4471A;font-weight:700;font-size:14px}}.df-cs{{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}}.df-c{{font-size:13px;padding:4px 10px;border-radius:999px;background:#FDEBDD;color:#8A3410}}.df-c.df-0{{background:#E6F4EA;color:#1E6B3A}}
.df details{{font-size:13px;color:#33453F}}.df summary{{cursor:pointer;font-weight:700;color:#0B3B2C}}.df details p{{margin:6px 0;word-break:break-word}}
.df-cp{{margin-top:10px;padding:8px 14px;border-radius:999px;border:1.5px solid #0B3B2C;background:#fff;font:inherit;font-weight:700;font-size:13px;cursor:pointer}}.df-t2{{margin:34px 0 10px}}.df-o{{padding-left:18px}}
@media (max-width:640px){{.df-r{{grid-template-columns:1fr 1fr}}}}</style>
<script>document.addEventListener('click',function(ev){{var b=ev.target.closest&&ev.target.closest('.df-cp');if(!b)return;var t=b.dataset.t;
function ok(){{b.textContent='Copiado ✓';setTimeout(function(){{b.textContent='Copiar lista'}},2000)}}
if(navigator.clipboard)navigator.clipboard.writeText(t).then(ok,function(){{prompt('Copia la lista:',t)}});else prompt('Copia la lista:',t)}});</script>"""
    doc = documento("/datos-faltantes/", "Datos que faltan | PETRA", "Uso interno.", f'<main class="wrap">\n{cuerpo}\n</main>', (), None, "interno")
    doc = doc.replace('<meta name="robots" content="index,follow">', '<meta name="robots" content="noindex,nofollow">', 1)
    doc = re.sub(r'<link rel="canonical" href="[^"]*">\n?', "", doc, count=1)
    escribir("datos-faltantes/index.html", doc)
    return tot
DF_TOT = _df()
escribir("manifest.webmanifest", json.dumps({
    "name": "PETRA · Plataforma inmobiliaria", "short_name": "PETRA", "lang": "es-CO", "dir": "ltr",
    "description": "Apartamentos y casas en arriendo y venta en conjuntos conectados.",
    "start_url": "/", "scope": "/", "display": "standalone", "orientation": "portrait",
    "background_color": "#001510", "theme_color": "#001510",
    "icons": [{"src": "/img/app-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
              {"src": "/img/app-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
              {"src": "/img/app-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    "shortcuts": [{"name": "Inmuebles disponibles hoy", "url": "/inmobiliaria/"}, {"name": "Recién publicados", "url": "/recien-publicados/"}]
}, ensure_ascii=False, indent=1))
escribir("sw.js", """// PETRA: páginas con red primero (copia para usar sin conexión); imágenes y librerías desde la copia y se refrescan
var V='petra-v1',OFF='/sin-conexion.html';
self.addEventListener('install',function(e){e.waitUntil(caches.open(V).then(function(c){return c.addAll([OFF,'/img/logo-h.webp'])}).then(function(){return self.skipWaiting()}))});
self.addEventListener('activate',function(e){e.waitUntil(caches.keys().then(function(k){return Promise.all(k.filter(function(x){return x.indexOf(V)!=0}).map(function(x){return caches.delete(x)}))}).then(function(){return self.clients.claim()}))});
function recorta(c,max){c.keys().then(function(k){if(k.length>max)c.delete(k[0]).then(function(){recorta(c,max)})})}
self.addEventListener('fetch',function(e){var r=e.request,u=new URL(r.url);if(r.method!='GET'||u.origin!=location.origin)return;
 if(r.mode=='navigate'){e.respondWith(fetch(r).then(function(res){if(res.ok){var cp=res.clone();caches.open(V+'-p').then(function(c){c.put(r,cp);recorta(c,40)})}return res}).catch(function(){return caches.match(r).then(function(m){return m||caches.match(OFF)})}));return}
 if(/^[/](img|vendor)[/]/.test(u.pathname)){e.respondWith(caches.open(V+'-i').then(function(c){return c.match(r).then(function(m){var red=fetch(r).then(function(res){if(res.ok){c.put(r,res.clone());recorta(c,200)}return res}).catch(function(){return m});return m||red})}));}
});
""")



GRID_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/></svg>'
LIST_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/></svg>'
JS_INV = """<script>(function(){var l=document.querySelector('.ivl'),o=document.querySelector('.iv-ord');if(!l)return;
o&&o.addEventListener('change',function(){var c=[].slice.call(l.children),v=o.value;c.sort(function(a,b){var A=a.dataset,B=b.dataset;if(v=='pa')return ((+A.precio||9e15)-(+B.precio||9e15));if(v=='pd')return (+B.precio)-(+A.precio);if(v=='m2')return (+B.m2)-(+A.m2);return (B.pub||'').localeCompare(A.pub||'')});c.forEach(function(x){l.appendChild(x)})});
document.querySelectorAll('.ivf button').forEach(function(b){b.addEventListener('click',function(){document.querySelectorAll('.ivf button').forEach(function(x){x.setAttribute('aria-pressed',x===b)});[].slice.call(l.children).forEach(function(c){c.hidden=b.dataset.o&&c.dataset.op!=b.dataset.o})})});
document.querySelectorAll('.ivv button').forEach(function(b){b.addEventListener('click',function(){document.querySelectorAll('.ivv button').forEach(function(x){x.setAttribute('aria-pressed',x===b)});l.classList.toggle('lista',b.dataset.v=='l')})})})();</script>"""


def barra_inv(n, ops=True):
    tools = ""
    if n > 1:
        filtro = (f'<div class="ivf" role="group" aria-label="Filtrar"><button type="button" data-o="" aria-pressed="true">{GRID_SVG}Todos</button>'
                  f'<button type="button" data-o="venta" aria-pressed="false">{icono("etiqueta")}Venta</button><button type="button" data-o="arriendo" aria-pressed="false">{icono("llave")}Arriendo</button></div>') if ops else ""
        tools = (filtro + '<label class="ivo">Ordenar por:<select class="iv-ord"><option value="pub">Más recientes</option><option value="pa">Menor precio</option><option value="pd">Mayor precio</option><option value="m2">Mayor área</option></select></label>'
                 f'<div class="ivv" role="group" aria-label="Vista"><button type="button" data-v="g" aria-pressed="true" aria-label="Cuadrícula">{GRID_SVG}</button><button type="button" data-v="l" aria-pressed="false" aria-label="Lista">{LIST_SVG}</button></div>')
    return f'<div class="ivh"><span class="ivn">{icono("edificio")}{n} inmueble{"s" if n != 1 else ""} disponible{"s" if n != 1 else ""}</span>{tools}</div>'


def precio_corto(v):
    if v >= 1_000_000:
        t = f"{v / 1_000_000:.1f}".rstrip("0").rstrip(".").replace(".", ",")
        return f"${t} M"
    return f"${round(v / 1000)} mil"


def rangos_html(c, cls):
    """Rango de m² y de precio (venta y arriendo por separado) con los datos reales de los inmuebles."""
    I = c["inmuebles"]
    if not I:
        return ""
    def rg(vals, f):
        if not vals:
            return ""
        lo, hi = min(vals), max(vals)
        return f(lo) if lo == hi else f"{f(lo)} – {f(hi)}"
    m2 = rg([i["m2"] for i in I if i.get("m2")], lambda x: f"{x:g}")
    filas = [f'<span>{icono("area")}{(m2 + " m²") if m2 else "<em>m²: consultar</em>"}</span>']
    for op, ic, nom in (("venta", "etiqueta", "Venta"), ("arriendo", "llave", "Arriendo")):
        ops = [i for i in I if i["operacion"] == op]
        if ops:
            r = rg([i["precio"] for i in ops if i.get("precio")], precio_corto)
            filas.append(f'<span>{icono(ic)}{nom}: {r + (" /mes" if op == "arriendo" and r else "") if r else "<em>consultar</em>"}</span>')
    return f'<p class="{cls}">{"".join(filas)}</p>'


def tarjeta_ed2(c, top=False):
    n = len(c["inmuebles"]); a, v = conteo_ops(c)
    f = (c.get("fotos_ok") or [None])[0]
    foto = (f'<img src="{f["src_s"]}" alt="{e(f["alt"])}" loading="lazy" width="600" height="450">' if f
            else f'{ph_foto("casa" if c.get("tipo_conjunto") == "casas" else "edificio")}')
    lugar = ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x)
    det = " | ".join(x for x in [f"{a} Arriendo" if a else "", f"{v} Venta" if v else ""] if x)
    num = f"{n} inmueble{'s' if n != 1 else ''}" if n else "Conectado"
    mas = f'<span class="mas-of">{icono("estrella")}Más oferta</span>' if top and n else ""
    iv = c["url"] + ("#inventario" if n else "")
    return (f'<article class="ed2c"><a class="ed2-f" href="{iv}" tabindex="-1" aria-hidden="true">{foto}{mas}</a>'
            f'<h3><a href="{iv}">{e(c["nombre"])}</a></h3><p class="ed2-l">{icono("pin")}{e(lugar)}</p>'
            f'{rangos_html(c, "rg ed2-r")}<a class="ed2-n" href="{iv}">{icono("casa")}<span><b>{num}</b><small>{e(det if n else "0 inmuebles")}</small></span><i>{icono("derecha")}</i></a></article>')


def pagina_lista(ruta, h1, titulo, desc, conjs, migas_items, intro, tipo_pagina, extra="", zona=""):
    mig, mig_ld = migas(migas_items)
    conjs_o = sorted(conjs, key=lambda c: -len(c["inmuebles"]))
    inm = sorted([(c, i) for c in conjs for i in c["inmuebles"]], key=lambda x: completitud(x[1]))
    f0 = next((c["fotos_ok"][0] for c in conjs_o if c.get("fotos_ok")), None)
    pre, _, lugar_h = h1.rpartition(" en ")
    lugar_h = lugar_h or zona
    nconj = len(conjs)
    cuerpo = f"""{mig}
<div class="hero edh">
<div class="edh-t"><span class="edh-ib">{icono('edificio')}</span>
<div><h1><span class="edh-n">Edificios <em>conectados</em><i class="rayos" aria-hidden="true"></i></span><span class="edh-pre">{e(pre or h1)} en <b class="edh-pill">{e(lugar_h)}</b></span></h1>
<p class="edh-l">{icono('pin')}{e(intro)}</p></div></div>
<div class="edh-f">{('<img src="' + f0['src'] + '" alt="' + e(f0['alt']) + '" fetchpriority="high">') if f0 else '<span class="edh-ph">' + icono('edificio') + '</span>'}</div>
</div>
<section class="ivs" aria-labelledby="ed-t">
<div class="ivh"><h2 id="ed-t" class="ed2-h">Conjuntos en {e(lugar_h)}</h2><span class="ivn">{icono('edificio')}{nconj} conjunto{'s' if nconj != 1 else ''} conectado{'s' if nconj != 1 else ''}</span></div>
<div class="ed2-l">{''.join(tarjeta_ed2(c, k == 0) for k, c in enumerate(conjs_o))}</div>
</section>
{('<section class="ivs" aria-labelledby="in-t"><h2 id="in-t" class="ed2-h">Inventario disponible en ' + e(lugar_h) + '</h2>' + barra_inv(len(inm)) + '<div class="ivl">' + lista_pz(inm, "inv") + '</div></section>' + JS_INV) if inm else ''}
{alerta_banner(lugar_h)}
{extra}"""
    lista_ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": titulo, "url": url_abs(ruta), "description": desc,
                "mainEntity": {"@type": "ItemList", "itemListElement": [
                    {"@type": "ListItem", "position": n + 1, "url": url_abs(c["url"]), "name": c["nombre"]} for n, c in enumerate(conjs)]}}
    pagina(ruta, titulo, desc, cuerpo, [lista_ld, mig_ld], tipo_pagina=tipo_pagina)


# --- barrios
barrios = {}
for c in conjuntos:
    if c.get("barrio"):
        barrios.setdefault(c["barrio_slug"], []).append(c)
for bs, cs in barrios.items():
    c0 = cs[0]
    tipos = " y ".join(sorted({c["tipo_plural"].lower() for c in cs})).capitalize()
    ops = ops_texto({i["operacion"] for c in cs for i in c["inmuebles"]})
    n = sum(len(c["inmuebles"]) for c in cs)
    pagina_lista(f"/barrios/{bs}/", f"{tipos} en {ops} en {c0['barrio']}, {c0['ciudad']}",
                 t70(f"{tipos} en {ops} en el barrio {c0['barrio']}, {c0['ciudad']} | PETRA",
                     f"{tipos} en {ops} en el barrio {c0['barrio']}, {c0['ciudad']}",
                     f"Inmuebles en {ops} en el barrio {c0['barrio']}, {c0['ciudad']}",
                     f"Inmuebles en {ops} en {c0['barrio']}, {c0['ciudad']}"),
                 f"{tipos} en {ops} en el barrio {c0['barrio']}" + (f" ({c0['localidad']})" if c0.get("localidad") else "") + f", {c0['ciudad']}: "
                 + ", ".join(c["nombre"] for c in cs) + (f". {n} inmuebles publicados" if n else "") + ". Escríbenos por WhatsApp.",
                 cs, [("Inicio", "/"), (c0["ciudad"], f"/ciudades/{c0['ciudad_slug']}/"), (c0["barrio"], f"/barrios/{bs}/")],
                 f"Conjuntos conectados a PETRA en {c0['barrio']}" + (f", localidad de {c0['localidad']}" if c0.get("localidad") else "") + f", {c0['ciudad']}.",
                 "barrio", zona=c0["barrio"])

# --- páginas por ciudad + tipo + operación (p. ej. «Apartamentos en venta en Bogotá»), solo con 3 o más inmuebles
MIN_CTO = 3
CTO = {}
for c in conjuntos:
    for i in c["inmuebles"]:
        CTO.setdefault((c["ciudad_slug"], i["tipo"], i["operacion"]), []).append((c, i))
CTO = {k: v for k, v in CTO.items() if len(v) >= MIN_CTO}


def cto_ruta(cs, tipo, op):
    return f"/ciudades/{cs}/{slug((TIPOS.get(tipo) or (0, tipo + 's'))[1])}-en-{op}/"


def cto_chips(cs, actual=None):
    ks = sorted((k for k in CTO if k[0] == cs), key=lambda k: -len(CTO[k]))
    if not ks:
        return ""
    return ('<section aria-labelledby="cto-t"><h2 id="cto-t">Busca por tipo</h2><ul class="chips">'
            + "".join(f'<li><a href="{cto_ruta(*k)}"{" aria-current=\"page\"" if k == actual else ""}>{e((TIPOS.get(k[1]) or (0, k[1]))[1])} en {k[2]} <small>{len(CTO[k])}</small></a></li>' for k in ks)
            + "</ul></section>")


for (cs, tipo, op), items in CTO.items():
    c0 = items[0][0]
    ciudad, plural = c0["ciudad"], (TIPOS.get(tipo) or (0, tipo + "s"))[1]
    ruta = cto_ruta(cs, tipo, op)
    lista = orden_vitrina(items)
    nconj = len({c["slug"] for c, _ in items})
    precios = sorted(i["precio"] for _, i in items if i.get("precio"))
    rango = (f" Precios publicados desde {pesos(precios[0])} hasta {pesos(precios[-1])}" + (" al mes." if op == "arriendo" else ".")) if len(precios) >= 2 else ""
    f0 = next((foto_inm(c, i) for c, i in lista if foto_inm(c, i)), None)
    mig, mig_ld = migas([("Inicio", "/"), (ciudad, f"/ciudades/{cs}/"), (f"{plural} en {op}", ruta)])
    intro = f"{len(items)} {plural.lower()} en {op} en {nconj} conjunto{'s' if nconj != 1 else ''} conectado{'s' if nconj != 1 else ''} a PETRA.{rango}"
    cuerpo = f"""{mig}
<div class="hero edh">
<div class="edh-t"><span class="edh-ib">{icono('casa')}</span>
<div><h1><span class="edh-n">{e(plural)} <em>en {e(op)}</em><i class="rayos" aria-hidden="true"></i></span><span class="edh-pre">en <b class="edh-pill">{e(ciudad)}</b></span></h1>
<p class="edh-l">{icono('pin')}{e(intro)}</p></div></div>
<div class="edh-f">{('<img src="' + f0['src'] + '" alt="" fetchpriority="high">') if f0 else '<span class="edh-ph">' + icono('edificio') + '</span>'}</div>
</div>
<section class="ivs" aria-labelledby="cto-in"><h2 id="cto-in" class="sr">{e(plural)} en {e(op)} en {e(ciudad)}</h2>{barra_inv(len(items), ops=False)}<div class="ivl">{lista_pz(lista, "inv")}</div>
{alerta_banner(ciudad)}</section>{JS_INV}
{cto_chips(cs, (cs, tipo, op))}
<section><p><a href="/ciudades/{cs}/">Todos los inmuebles en {e(ciudad)}</a> · <a href="/inmobiliaria/">Todos los inmuebles</a> · <a href="/">Inicio</a></p></section>"""
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": f"{plural} en {op} en {ciudad}", "url": url_abs(ruta),
          "mainEntity": {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": n + 1, "url": url_abs(i["url"])} for n, (c, i) in enumerate(lista)]}}
    pagina(ruta, f"{plural} en {op} en {ciudad}: {len(items)} disponibles | PETRA",
           f"{plural} en {op} en {ciudad}: {len(items)} opciones en {nconj} conjuntos conectados, con fotos, precio y contacto por WhatsApp.{rango}",
           cuerpo, [ld, mig_ld], og_img=(f0["src"] if f0 else None), tipo_pagina="ciudad")


# --- recién publicados (últimos DIAS_NUEVO días) y bajas de precio
def _rp():
    nuevos = sorted([(c, i) for c, i in todos_inm if es_nuevo(i)], key=lambda x: (str(x[1].get("publicado") or ""), -completitud(x[1])), reverse=True)
    bajos = [(c, i) for c, i in todos_inm if i.get("precio_antes")]
    ruta = "/recien-publicados/"
    mig, mig_ld = migas([("Inicio", "/"), ("Recién publicados", ruta)])
    n = len(nuevos)
    na = sum(1 for _, i in nuevos if i["operacion"] == "arriendo")
    nv = n - na
    intro = (f"{n} inmueble{'s' if n != 1 else ''} publicado{'s' if n != 1 else ''} en los últimos {DIAS_NUEVO} días"
             + (f": {na} en arriendo y {nv} en venta." if n else ".") + " Se actualiza todos los días.")
    f0 = next((foto_inm(c, i) for c, i in nuevos if foto_inm(c, i)), None)
    sec_bajo = (f'<section class="ivs" aria-labelledby="rp-b"><h2 id="rp-b">Bajaron de precio</h2><div class="ivl">{"".join(tarjeta_inv(c, i) for c, i in bajos)}</div></section>') if bajos else ""
    lista = (f'{barra_inv(n)}<div class="ivl">{lista_pz(nuevos, "inv")}</div>' if nuevos else
             f'<p>Esta semana no hay inmuebles nuevos. Mira <a href="/inmobiliaria/">todos los inmuebles disponibles</a> o activa una alerta y te avisamos.</p>')
    cuerpo = f"""{mig}
<div class="hero edh">
<div class="edh-t"><span class="edh-ib">{icono('calendario')}</span>
<div><h1><span class="edh-n">Recién <em>publicados</em><i class="rayos" aria-hidden="true"></i></span><span class="edh-pre">Lo nuevo de la semana en <b class="edh-pill">PETRA</b></span></h1>
<p class="edh-l">{icono('casa')}{e(intro)}</p></div></div>
<div class="edh-f">{('<img src="' + f0['src'] + '" alt="" fetchpriority="high">') if f0 else '<span class="edh-ph">' + icono('edificio') + '</span>'}</div>
</div>
{sec_bajo}
<section class="ivs" aria-labelledby="rp-t"><h2 id="rp-t" class="sr">Inmuebles recién publicados</h2>{lista}
{alerta_banner("cualquier zona")}</section>{JS_INV}
<section><p><a href="/inmobiliaria/">Todos los inmuebles</a> · <a href="/conjuntos/">Edificios conectados</a> · <a href="/">Inicio</a></p></section>"""
    ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": "Inmuebles recién publicados en PETRA", "url": url_abs(ruta),
          "mainEntity": {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": k + 1, "url": url_abs(i["url"])} for k, (c, i) in enumerate(nuevos)]}}
    pagina(ruta, f"Recién publicados: {n} inmuebles nuevos esta semana | PETRA",
           f"Apartamentos y casas en arriendo y venta publicados en los últimos {DIAS_NUEVO} días en conjuntos conectados a PETRA. {n} nuevos esta semana.",
           cuerpo, [ld, mig_ld], og_img=(f0["src"] if f0 else None), tipo_pagina="ciudad")


_rp()

# --- cuánto cuesta arrendar o comprar por zona (solo con precios reales publicados)
def _cc():
    VIV = ("apartamento", "apartaestudio", "penthouse", "casa")
    MIN = 3
    ruta = "/cuanto-cuesta/"
    mig, mig_ld = migas([("Inicio", "/"), ("Cuánto cuesta", ruta)])
    ciud = {}
    for c in conjuntos:
        I = [i for i in c["inmuebles"] if i["tipo"] in VIV]
        if not I:
            continue
        d = ciud.setdefault(c["ciudad_slug"], {"n": c["ciudad"], "I": [], "z": {}})
        d["I"] += I
        if c["zona_slug"]:
            z = d["z"].setdefault(c["zona_slug"], {"n": c["zona"], "I": []})
            z["I"] += I
    con_rango = []
    def celda(I, op, q):
        nom = "Arriendo" if op == "arriendo" else "Venta"
        L = [i for i in I if i["operacion"] == op]
        if not L:
            return f'<div class="cc-c cc-0"><span class="cc-op">{nom}</span><span>Sin inmuebles publicados</span></div>'
        pr = sorted(int(i["precio"]) for i in L if i.get("precio"))
        suf = " /mes" if op == "arriendo" else ""
        enl = f'<a href="/inmobiliaria/?op={op}&amp;{q}">Ver los de {op} ›</a>'
        if len(pr) >= MIN:
            con_rango.append(1)
            med = pr[(len(pr) - 1) // 2]
            return (f'<div class="cc-c"><span class="cc-op">{nom}</span>'
                    f'<b>{precio_corto(pr[0])} – {precio_corto(pr[-1])}{suf}</b>'
                    f'<small>La mitad cuesta {precio_corto(med)}{suf} o menos · {len(pr)} de {len(L)} con precio</small>{enl}</div>')
        return (f'<div class="cc-c"><span class="cc-op">{nom}</span><b class="cc-cs">Consultar</b>'
                f'<small>{len(pr)} de {len(L)} con precio publicado</small>{enl}</div>')
    def fila(nombre, I, q, cls=""):
        return (f'<div class="cc-z{cls}"><h3>{e(nombre)} <small>{len(I)} inmueble{"s" if len(I) != 1 else ""}</small></h3>'
                f'{celda(I, "arriendo", q)}{celda(I, "venta", q)}</div>')
    bloques = []
    for cs, d in sorted(ciud.items(), key=lambda x: -len(x[1]["I"])):
        zs = sorted(d["z"].items(), key=lambda x: -len(x[1]["I"]))
        solo_una = len(zs) == 1 and len(zs[0][1]["I"]) == len(d["I"])
        h = fila(f"Toda {d['n']}" if zs and not solo_una else d["n"], d["I"], f"ciudad={cs}", " cc-t")
        if not solo_una:
            h += "".join(fila(z["n"], z["I"], f"zona={k}") for k, z in zs)
        bloques.append(f'<section class="cc-s" aria-labelledby="cc-{cs}"><h2 id="cc-{cs}">{e(d["n"])}</h2>{h}</section>')
    tot = sum(len(d["I"]) for d in ciud.values())
    npr = sum(1 for d in ciud.values() for i in d["I"] if i.get("precio"))
    cuerpo = f"""{mig}
<section class="cc">
<h1>¿Cuánto cuesta arrendar o comprar?</h1>
<p class="lead">Precios de los apartamentos y casas publicados hoy en PETRA, por ciudad y zona. Actualizado el {fecha_es(HOY)[1]}.</p>
<p class="cc-nota">Mostramos el rango solo donde hay al menos {MIN} inmuebles con precio publicado. Donde hay menos, dice «Consultar» y te damos el precio por WhatsApp. Hoy {npr} de {tot} tienen precio publicado. Son los precios de los inmuebles de PETRA, no de todo el mercado.</p>
{"".join(bloques)}
{alerta_banner("cualquier zona")}
<p><a href="/inmobiliaria/">Todos los inmuebles</a> · <a href="/recien-publicados/">Recién publicados</a> · <a href="/">Inicio</a></p>
</section>
<style>.cc{{max-width:980px;margin:0 auto;padding:10px 0 40px}}.cc h1{{margin:8px 0}}.cc-nota{{font-size:14px;color:#3D5249;background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 14px}}
.cc-s{{margin:26px 0}}.cc-s h2{{margin:0 0 10px}}.cc-z{{display:grid;grid-template-columns:1.1fr 1fr 1fr;gap:10px;align-items:stretch;background:#fff;border:1px solid var(--line);border-radius:18px;padding:12px;margin-bottom:10px}}.cc-z.cc-t{{border-color:#0B3B2C;border-width:1.5px}}
.cc-z h3{{margin:0;font-size:17px;align-self:center}}.cc-z h3 small{{display:block;font-size:13px;font-weight:500;color:#3D5249;margin-top:2px}}
.cc-c{{display:flex;flex-direction:column;gap:3px;background:#F4F8F5;border-radius:14px;padding:10px 12px}}.cc-op{{font-size:12px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;color:#1A5F7A}}.cc-c b{{font-size:17px;color:#0B3B2C}}.cc-c b.cc-cs{{color:#B4471A}}.cc-c small{{font-size:13px;color:#3D5249}}.cc-c a{{font-size:13px;font-weight:700;color:#0B3B2C;margin-top:2px}}.cc-0{{background:#F8FAF9}}.cc-0 span:last-child{{font-size:13px;color:#3D5249}}
@media (max-width:700px){{.cc-z{{grid-template-columns:1fr 1fr}}.cc-z h3{{grid-column:1/-1}}}}@media (max-width:520px){{.cc-z{{grid-template-columns:1fr}}}}</style>"""
    ld = {"@context": "https://schema.org", "@type": "WebPage", "name": "¿Cuánto cuesta arrendar o comprar? Precios por zona en PETRA", "url": url_abs(ruta),
          "dateModified": HOY, "description": "Rangos de precio de apartamentos y casas publicados en PETRA, por ciudad y zona."}
    pagina(ruta, "¿Cuánto cuesta arrendar o comprar? Precios por zona | PETRA",
           "Rangos de precio reales de los apartamentos y casas en arriendo y venta publicados hoy en PETRA, por ciudad y zona. Donde hay pocos datos dice «Consultar».",
           cuerpo, [ld, mig_ld], tipo_pagina="ciudad")
    return len(con_rango)


CC_N = _cc()


# --- ciudades
ciudades = {}
for c in conjuntos:
    ciudades.setdefault(c["ciudad_slug"], []).append(c)
for cs_slug, cs in ciudades.items():
    ciudad = cs[0]["ciudad"]
    bl = sorted({(c["barrio_slug"], c["barrio"]) for c in cs if c.get("barrio")}, key=lambda x: x[1])
    extra = ('<section aria-labelledby="ba-t"><h2 id="ba-t">Barrios</h2><ul class="chips">'
             + "".join(f'<li><a href="/barrios/{s}/">{e(b)}</a></li>' for s, b in bl) + "</ul></section>") if bl else ""
    extra = cto_chips(cs_slug) + extra
    n = sum(len(c["inmuebles"]) for c in cs)
    pagina_lista(f"/ciudades/{cs_slug}/", f"Apartamentos y casas en venta y arriendo en {ciudad}",
                 t70(f"Apartamentos y casas en venta y arriendo en {ciudad} | PETRA",
                     f"Apartamentos y casas en venta y arriendo en {ciudad}"),
                 f"Apartamentos y casas en venta y arriendo en {ciudad}, conjunto por conjunto: " + ", ".join(b for _, b in bl)
                 + (f". {n} inmuebles publicados" if n else "") + ". Escríbenos por WhatsApp y agenda tu visita.",
                 cs, [("Inicio", "/"), (ciudad, f"/ciudades/{cs_slug}/")],
                 f"{len(cs)} conjuntos conectados a PETRA en {ciudad}. Elige el conjunto o el barrio, o pregúntanos por WhatsApp.",
                 "ciudad", extra, zona=ciudad)

# --- índice de edificios
pagina_lista("/conjuntos/", "Edificios y conjuntos conectados a PETRA",
             "Edificios y conjuntos conectados: apartamentos y casas | PETRA",
             "Todos los edificios y conjuntos conectados a PETRA con su inventario de apartamentos y casas en venta y arriendo. "
             + ", ".join(c["nombre"] for c in conjuntos) + ".",
             conjuntos, [("Inicio", "/"), ("Edificios", "/conjuntos/")],
             "En cada conjunto hay un QR de PETRA. Aquí ves la misma oferta: elige el edificio y escríbenos por WhatsApp.", "conjuntos")

# --- /inmobiliaria/: página del link de la bio (IG, FB, TikTok, YouTube)
CSS_BIO = """
.bio-hero{background:var(--verde);color:#fff;margin:0 -16px;padding:28px 16px 22px;border-radius:0 0 26px 26px}
.bio-hero h1{color:#fff;margin:0 0 8px}
.bio-hero h1 span{color:var(--menta)}
.bio-hero .lead{color:#CFE3DB;margin:0}
.bio-filtros{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:18px 0 6px}
.bio-filtros button{font:inherit;font-size:15px;font-weight:700;min-height:42px;padding:8px 16px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.bio-filtros button[aria-pressed=true]{background:var(--verde);border-color:var(--verde);color:var(--menta)}
.bio-filtros select{font:inherit;font-size:15px;min-height:42px;padding:8px 12px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);max-width:100%}
.bio-conteo{color:var(--muted);font-size:14px;margin:4px 2px 12px}
.bio-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,280px),1fr));gap:14px}
.bio-grid .card[hidden]{display:none}
.bio-sin{margin:14px 0}
"""
def ops_texto_ciudades(cs):
    return cs[0] if len(cs) == 1 else ", ".join(cs[:-1]) + " y " + cs[-1]


inm_bio = orden_vitrina(todos_inm)
sin_inv = [c for c in conjuntos if not c["inmuebles"]]
opciones_conj = "".join(f'<option value="{c["slug"]}">{e(c["corto"])}</option>' for c in conjuntos if c["inmuebles"])
_zon = {}
for _c in conjuntos:
    if _c["inmuebles"]:
        _zon.setdefault((_c["ciudad"], _c["ciudad_slug"]), {})
        if _c["zona_slug"]:
            _zon[(_c["ciudad"], _c["ciudad_slug"])][_c["zona_slug"]] = _c["zona"]
ZONAS_BIO = {z: f"{n}, {cn}" if cs != "bogota" else n for (cn, cs), zs in _zon.items() for z, n in zs.items()}
opciones_zona = "".join(f'<optgroup label="{e(cn)}"><option value="c:{cs}">Toda {e(cn)}</option>'
                        + "".join(f'<option value="{z}">{e(n)}</option>' for z, n in sorted(zs.items(), key=lambda x: slug(x[1]))) + '</optgroup>'
                        for (cn, cs), zs in sorted(_zon.items(), key=lambda x: -sum(len(c["inmuebles"]) for c in conjuntos if c["ciudad_slug"] == x[0][1])))


def tarjeta_conj_bio(c):
    f = (c.get("fotos_ok") or [None])[0]
    foto = (f'<a class="foto" href="{c["url"]}" tabindex="-1" aria-hidden="true"><img src="{f["src_s"]}" alt="" loading="lazy" decoding="async" width="600" height="450" '
            f'style="width:100%;aspect-ratio:4/3;object-fit:cover"></a>') if f else ""
    lugar = ", ".join(x for x in [c.get("barrio"), c.get("localidad")] if x)
    return f"""<article class="card" data-conj="{c['slug']}">
{foto}<h3><a href="{c['url']}">{e(c['corto'])}</a></h3>
<p class="meta">{e(lugar)} · {e(c['tipo_plural'])}</p>
<p class="fila"><span>Pregúntanos qué hay disponible</span></p>
<div class="btns">{boton_wa(msg_conj(c), 'Contáctanos', c['nombre'], '', '')}</div>
</article>"""


cuerpo_bio = f"""<div class="bio-hero">
<h1>Inmuebles disponibles <span>hoy</span></h1>
<p class="lead">Apartamentos y casas en arriendo y venta en {e(ops_texto_ciudades(sorted({c["ciudad"] for c in conjuntos})))}. Toca «Contáctanos» y te respondemos por WhatsApp.</p>
</div>
{vrec_html()}
<div class="bio-filtros" role="group" aria-label="Filtrar">
<button type="button" data-op="" aria-pressed="true">Todos</button><button type="button" data-op="arriendo" aria-pressed="false">Arriendo</button><button type="button" data-op="venta" aria-pressed="false">Venta</button>
<select aria-label="Conjunto"><option value="">Todos los conjuntos</option>{opciones_conj}</select>
</div>
<div class="bio-f2" role="group" aria-label="Más filtros">
<select class="bf-tp" aria-label="Tipo de inmueble"><option value="">Tipo</option>{"".join(f'<option value="{k}">{TIPOS[k][1]}</option>' for k in TIPOS if any(_i["tipo"] == k for _c, _i in todos_inm))}</select>
<select class="bf-zn" aria-label="Ciudad o zona"><option value="">Ciudad o zona</option>{opciones_zona}</select>
<select class="bf-pr" aria-label="Precio máximo"><option value="">Precio</option>
<optgroup label="Arriendo (por mes)"><option value="arriendo:1000000">Arriendo hasta $1.000.000</option><option value="arriendo:1500000">Arriendo hasta $1.500.000</option><option value="arriendo:2000000">Arriendo hasta $2.000.000</option><option value="arriendo:3000000">Arriendo hasta $3.000.000</option></optgroup>
<optgroup label="Venta"><option value="venta:200000000">Venta hasta $200 millones</option><option value="venta:300000000">Venta hasta $300 millones</option><option value="venta:500000000">Venta hasta $500 millones</option><option value="venta:800000000">Venta hasta $800 millones</option></optgroup></select>
<select class="bf-hab" aria-label="Habitaciones"><option value="">Habitaciones</option><option value="1">1 o más</option><option value="2">2 o más</option><option value="3">3 o más</option><option value="4">4 o más</option></select>
<label class="bf-ck"><input type="checkbox" class="bf-foto"><span>Con foto</span></label>
<label class="bf-ck"><input type="checkbox" class="bf-precio"><span>Con precio</span></label>
{(f'<label class="bf-ck"><input type="checkbox" class="bf-baja"><span>Bajaron de precio ({sum(1 for _c, _i in todos_inm if _i.get("bajo"))})</span></label>') if any(_i.get("bajo") for _c, _i in todos_inm) else '<input type="checkbox" class="bf-baja" hidden>'}
<select class="bf-ord" aria-label="Ordenar por"><option value="">Ordenar: recomendados</option><option value="rec">Más recientes</option><option value="pa">Menor precio</option><option value="pd">Mayor precio</option><option value="m2">Mayor área</option></select>
<button type="button" class="bf-cerca" aria-pressed="false">{icono('objetivo')}<span>Más cerca de mí</span></button>
<button type="button" class="bf-cerca bf-lug" aria-pressed="false" aria-expanded="false">{icono('maletin')}<span>Cerca de mi trabajo</span></button>
<button type="button" class="bf-lim" hidden>Limpiar filtros</button>
</div>
<form class="bf-lf" hidden><label for="bf-lq">¿Dónde trabajas o estudias? Ordenamos los inmuebles por cercanía a ese lugar.</label>
<div><input id="bf-lq" name="q" autocomplete="street-address" placeholder="Ej.: Calle 26 # 68-35, Bogotá o Centro de Chía" required><button type="submit">Buscar</button><button type="button" class="bf-lx">Cancelar</button></div>
<p class="bf-lm" role="status"></p><small>El lugar se guarda solo en este celular o computador.</small></form>
<p class="bf-ls" hidden role="status"></p>
{(f'<a class="bf-rp" href="/recien-publicados/">{icono("calendario")}Ver solo los recién publicados <b>{sum(1 for _c, _i in todos_inm if es_nuevo(_i))}</b></a>') if any(es_nuevo(_i) for _c, _i in todos_inm) else ''}
<a class="bf-rp" href="/cuanto-cuesta/">{icono("etiqueta")}¿Cuánto cuesta en cada zona?</a>
<button type="button" class="bf-asb" data-asb>{icono('lupa')}¿No sabes por dónde empezar? <b>Te ayudamos en 3 pasos</b></button>
<div class="bio-ch"><p class="bio-conteo" id="resultados-asb" aria-live="polite"></p><button type="button" class="bf-sh" hidden><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg>Compartir esta búsqueda</button><button type="button" class="bf-sh bf-al" data-alerta="" data-al-origen="filtros" hidden>{icono('campana')}Avísame cuando llegue algo así</button><button type="button" class="bf-sh bf-mapa" aria-expanded="false" hidden><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2zM9 4v14M15 6v14"/></svg><span>Ver en mapa</span></button><button type="button" class="bf-sh bf-gs" aria-pressed="false" hidden><svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h12v18l-6-4.5L6 21z"/></svg><span>Guardar búsqueda</span></button></div>
<div class="bio-mapa" hidden><div class="bm-m" role="region" aria-label="Mapa de los conjuntos con inmuebles"></div><p class="bm-n"></p></div>
<h2 class="sr">Inmuebles disponibles</h2><div class="bio-grid inv-bio">{lista_pz(inm_bio, "inm")}</div>
<p class="bio-sin" hidden>No hay inmuebles con ese filtro ahora. <button type="button" class="bf-sh bf-al2" data-alerta="" data-al-origen="sin_resultados">{icono('campana')}Avísame cuando llegue algo así</button> {boton_wa("Hola, vi {origen} los inmuebles. ¿Qué tienen disponible?", 'Contáctanos', '', '', '')}</p>
{('<section aria-labelledby="mas-t"><h2 id="mas-t">Más conjuntos</h2><div class="bio-grid">' + ''.join(tarjeta_conj_bio(c) for c in sin_inv) + '</div></section>') if sin_inv else ''}
<style>{CSS_BIO}</style>
<script>
(function(){{
var CN={json.dumps({k: v for k, v in sorted({(c["ciudad_slug"], c["ciudad"]) for c in conjuntos})}, ensure_ascii=False)};
var q=new URLSearchParams(location.search),op=q.get('op')||'',cj=q.get('conjunto')||'',tp=q.get('tipo')||'',ci=q.get('ciudad')||'',zn=q.get('zona')||'',ZN={json.dumps(ZONAS_BIO, ensure_ascii=False)},TPG={{apartamento:['apartamento','apartaestudio','penthouse']}};
var bs=[].slice.call(document.querySelectorAll('.bio-filtros button')),sel=document.querySelector('.bio-filtros select');
var cards=[].slice.call(document.querySelectorAll('.inv-bio .card')),out=document.querySelector('.bio-conteo'),sin=document.querySelector('.bio-sin');
var F2=document.querySelector('.bio-f2'),fpr=F2.querySelector('.bf-pr'),fhb=F2.querySelector('.bf-hab'),ffo=F2.querySelector('.bf-foto'),fpe=F2.querySelector('.bf-precio'),lim=F2.querySelector('.bf-lim'),fzn=F2.querySelector('.bf-zn'),ftp=F2.querySelector('.bf-tp'),fbj=F2.querySelector('.bf-baja');
var mx=+(q.get('max')||0),hb=+(q.get('hab')||0);if(mx&&op)fpr.value=op+':'+mx;if(hb)fhb.value=String(Math.min(hb,4));if(q.get('foto')=='1')ffo.checked=true;if(q.get('conprecio')=='1')fpe.checked=true;if(q.get('baja')=='1'&&!fbj.hidden)fbj.checked=true;
var MUPD=null,GSS=null,CERCA=0,SH=document.querySelector('.bf-sh:not(.bf-al)'),AL=document.querySelector('.bf-al'),AL2=document.querySelector('.bf-al2'),K=0,TPN={json.dumps({k: v[1].lower() for k, v in TIPOS.items()}, ensure_ascii=False)};
function url(){{var u=new URLSearchParams(location.search),pv=fpr.value.split(':');[['op',op],['ciudad',ci],['zona',zn],['conjunto',cj],['tipo',tp],['max',pv[1]||''],['hab',fhb.value],['foto',ffo.checked?'1':''],['conprecio',fpe.checked?'1':''],['baja',fbj.checked?'1':''],['orden',(document.querySelector('.bf-ord')||{{}}).value||'']].forEach(function(x){{if(x[1])u.set(x[0],x[1]);else u.delete(x[0])}});u.delete('favs');var t=u.toString();return location.pathname+(t?'?'+t:'')}}
function desc(){{var pv=fpr.value.split(':'),t=(tp&&TPN[tp])||'inmuebles';t+=op?' en '+op:'';if(cj&&sel.selectedIndex>0)t+=' en '+sel.options[sel.selectedIndex].text;else if(zn&&ZN[zn])t+=' en '+ZN[zn];else if(ci&&CN[ci])t+=' en '+CN[ci];
 if(+pv[1])t+=' hasta $'+String(pv[1]).replace(/[0-9](?=([0-9]{{3}})+$)/g,'$&.');if(+fhb.value)t+=', '+fhb.value+' o más habitaciones';if(ffo.checked)t+=', con foto';if(fpe.checked)t+=', con precio';if(fbj.checked)t+=', que bajaron de precio';return t}}
function go(){{var k=0;bs.forEach(function(b){{b.setAttribute('aria-pressed',b.dataset.op==op)}});sel.value=cj;fzn.value=zn||(ci?'c:'+ci:'');ftp.value=tp;
var pv=fpr.value.split(':'),pmax=+pv[1]||0,hmin=+fhb.value||0;if(pmax&&op&&pv[0]!=op){{fpr.value='';pmax=0}}
cards.forEach(function(c){{var d=c.dataset,pr=+d.precio||0,h=+d.hab||0;var ok=(!op||d.op==op)&&(!cj||d.conj==cj)&&(!ci||d.ciudad==ci)&&(!zn||d.zona==zn)&&(!tp||(TPG[tp]||[tp]).indexOf(d.tipo)>-1)
 &&(!pmax||(pr&&pr<=pmax))&&(!hmin||h>=hmin)&&(!ffo.checked||d.foto)&&(!fbj.checked||d.baja)&&(!fpe.checked||pr);c.hidden=!ok;if(ok)k++}});
lim.hidden=!(pmax||hmin||ffo.checked||fpe.checked||fbj.checked||op||cj||ci||tp||zn);
out.textContent=k+(k==1?' inmueble':' inmuebles')+(zn&&ZN[zn]?' en '+ZN[zn]:ci&&CN[ci]?' en '+CN[ci]:'')+(CERCA?' · del más cercano al más lejano':'');sin.hidden=k>0;K=k;
SH.hidden=!(k&&!lim.hidden);try{{if(!lim.hidden&&k)sessionStorage.setItem('petraBusq',JSON.stringify({{u:url(),n:out.textContent.split(' · ')[0],t:Date.now()}}));else sessionStorage.removeItem('petraBusq')}}catch(e){{}}AL.hidden=lim.hidden||!k;var pv2=fpr.value.split(':'),lug=cj&&sel.selectedIndex>0?sel.options[sel.selectedIndex].text:zn&&ZN[zn]?ZN[zn]:ci&&CN[ci]?CN[ci]:'cualquier zona';
MUPD&&MUPD();GSS&&GSS();[AL,AL2].forEach(function(b){{b.dataset.alerta=lug;b.dataset.alOp=op=='venta'?'compra':op=='arriendo'?'arriendo':'';b.dataset.alTipo=tp?(tp=='habitacion'?'':tp.charAt(0).toUpperCase()+tp.slice(1)):'';b.dataset.alHab=+fhb.value>=3?'3 o más':(fhb.value||'');b.dataset.alMax=+pv2[1]||''}});try{{history.replaceState(history.state,'',url()+location.hash)}}catch(e){{}}}}
SH.addEventListener('click',function(){{var u='{DOM}'+url().replace(/([?&])(fuente|utm_[a-z]+|fbclid|gclid)=[^&]*/g,'$1').replace(/[?&]+$/,'').replace(/&&+/g,'&').replace('?&','?'),t='Mira '+(K==1?'este inmueble':'estos '+K+' '+desc().replace(/^inmuebles/,'inmuebles'))+' en PETRA: ';
 window.gtag&&gtag('event','compartir_busqueda',{{n:K,operacion:op||'todas',ciudad:ci||'',transport_type:'beacon'}});
 if(navigator.share)navigator.share({{title:'Inmuebles en PETRA',text:t,url:u}}).catch(function(){{}});else window.open('https://wa.me/?text='+encodeURIComponent(t+u),'_blank','noopener')}});
fpr.addEventListener('change',function(){{var v=fpr.value.split(':')[0];if(v)op=v;go();window.gtag&&gtag('event','filtro_inmuebles',{{filtro:'precio',valor:fpr.value}})}});
fhb.addEventListener('change',function(){{go();window.gtag&&gtag('event','filtro_inmuebles',{{filtro:'habitaciones',valor:fhb.value}})}});
[ffo,fpe,fbj].forEach(function(x){{x.addEventListener('change',go)}});
lim.addEventListener('click',function(){{op='';cj='';ci='';tp='';zn='';fpr.value='';fhb.value='';ffo.checked=fpe.checked=fbj.checked=false;go()}});
bs.forEach(function(b){{b.addEventListener('click',function(){{op=b.dataset.op;go()}})}});
sel.addEventListener('change',function(){{cj=sel.value;if(cj){{ci='';zn=''}}go()}});
ftp.addEventListener('change',function(){{tp=ftp.value;go();window.gtag&&gtag('event','filtro_inmuebles',{{filtro:'tipo',valor:tp}})}});
fzn.addEventListener('change',function(){{var v=fzn.value;if(v.indexOf('c:')==0){{ci=v.slice(2);zn=''}}else{{zn=v;ci=''}}cj='';go();window.gtag&&gtag('event','filtro_inmuebles',{{filtro:'zona',valor:v}})}});
if(!sel.querySelector('option[value="'+cj+'"]'))cj='';if(!CN[ci])ci='';if(!ZN[zn])zn='';if(tp&&!ftp.querySelector('option[value="'+tp+'"]'))tp='';if(zn)ci='';go();
var FC=F2.querySelector('.bf-cerca'),GR=document.querySelector('.inv-bio'),ORIG=cards.slice(),GEO={json.dumps({c["slug"]: [c["lat"], c["lng"]] for c in conjuntos if c.get("lat") and c.get("lng")})};
function km(a,b){{var R=6371,r=Math.PI/180,dl=(b[0]-a[0])*r,dn=(b[1]-a[1])*r,x=Math.sin(dl/2)*Math.sin(dl/2)+Math.cos(a[0]*r)*Math.cos(b[0]*r)*Math.sin(dn/2)*Math.sin(dn/2);return 2*R*Math.asin(Math.sqrt(x))}}
function poner(L){{L.forEach(function(c){{GR.appendChild(c)}})}}
var FO=F2.querySelector('.bf-ord');
function ordenar(v){{if(!v){{poner(ORIG);return}}var L=ORIG.map(function(c,n){{return [c,n]}});
 L.sort(function(A,B){{var a=A[0].dataset,b=B[0].dataset,r=0;
  if(v=='rec')r=(b.pub||'').localeCompare(a.pub||'');
  else if(v=='pa')r=(+a.precio||9e15)-(+b.precio||9e15);
  else if(v=='pd')r=(+b.precio||-1)-(+a.precio||-1);
  else if(v=='m2')r=(+b.m2||-1)-(+a.m2||-1);
  return r||A[1]-B[1]}});poner(L.map(function(x){{return x[0]}}))}}
function sinCerca(){{if(!CERCA)return;CERCA=0;lugOff();FC.setAttribute('aria-pressed','false');FC.lastChild.textContent='Más cerca de mí';ORIG.forEach(function(c){{c.removeAttribute('data-km')}})}}
FO.addEventListener('change',function(){{sinCerca();ordenar(FO.value);go();window.gtag&&gtag('event','orden_inmuebles',{{orden:FO.value||'recomendados'}})}});
var o0=q.get('orden');if(o0&&FO.querySelector('option[value="'+o0+'"]')){{FO.value=o0;ordenar(o0);go()}}
var BM=document.querySelector('.bf-mapa'),BX=document.querySelector('.bio-mapa'),BMM=BX.querySelector('.bm-m'),BMN=BX.querySelector('.bm-n'),NOM={json.dumps({c["slug"]: c["corto"] for c in conjuntos if c["inmuebles"]}, ensure_ascii=False)},MP=null,CAPA=null;
function grupos(){{var G={{}},s=0;cards.forEach(function(c){{if(c.hidden)return;var j=c.dataset.conj;if(GEO[j])G[j]=(G[j]||0)+1;else s++}});return [G,s]}}
function pintar(){{if(!MP)return;var g=grupos(),G=g[0],B=[];CAPA.clearLayers();Object.keys(G).forEach(function(j){{var n=G[j],ll=GEO[j];B.push(ll);
 var mk=L.marker(ll,{{icon:L.divIcon({{className:'bm-pin',html:'<span>'+n+'</span>',iconSize:[38,38],iconAnchor:[19,19]}}),title:NOM[j]||j,keyboard:true}}).addTo(CAPA);
 mk.bindTooltip((NOM[j]||j)+' · '+n+(n==1?' inmueble':' inmuebles'),{{direction:'top',offset:[0,-18]}});
 mk.on('click',function(){{cj=j;ci='';zn='';go();window.gtag&&gtag('event','mapa_inmuebles',{{conjunto:j,n:n}});(out.scrollIntoView&&out.scrollIntoView({{behavior:'smooth',block:'start'}}))}})}});
 if(B.length==1)MP.setView(B[0],15);else if(B.length)MP.fitBounds(B,{{padding:[30,30],maxZoom:15}});
 BMN.textContent=(B.length?'Toca un punto para ver sus inmuebles.':'')+(g[1]?' '+g[1]+(g[1]==1?' inmueble no aparece':' inmuebles no aparecen')+' porque su conjunto aún no tiene ubicación.':'')}}
MUPD=function(){{var g=grupos();BM.hidden=!Object.keys(g[0]).length;if(BM.hidden&&!BX.hidden)cerrar();pintar()}};
function cerrar(){{BX.hidden=true;BM.setAttribute('aria-expanded','false');BM.lastChild.textContent='Ver en mapa'}}
function crear(){{MP=L.map(BMM,{{scrollWheelZoom:false,zoomControl:false}});L.control.zoom({{position:'bottomright'}}).addTo(MP);
 L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{{z}}/{{y}}/{{x}}',{{maxZoom:19,attribution:'&copy; Esri, OpenStreetMap'}}).addTo(MP);CAPA=L.layerGroup().addTo(MP);pintar()}}
BM.addEventListener('click',function(){{if(!BX.hidden){{cerrar();return}}BX.hidden=false;BM.setAttribute('aria-expanded','true');BM.lastChild.textContent='Ocultar mapa';window.gtag&&gtag('event','ver_mapa_inmuebles',{{}});
 if(MP){{MP.invalidateSize();pintar();return}}if(window.L&&L.map){{crear();return}}
 var k=document.createElement('link');k.rel='stylesheet';k.href='/vendor/leaflet-1.9.4/leaflet.css';document.head.appendChild(k);
 var sc=document.createElement('script');sc.src='/vendor/leaflet-1.9.4/leaflet.js';sc.onload=crear;sc.onerror=function(){{BMN.textContent='No pudimos cargar el mapa. Intenta de nuevo.'}};document.head.appendChild(sc)}});
MUPD();
var GS=document.querySelector('.bf-gs');function petraBQl(){{try{{return JSON.parse(localStorage.getItem('petra_busq')||'[]')}}catch(e){{return []}}}}
function uLimpia(){{return url().replace(/([?&])(fuente|utm_[a-z]+|fbclid|gclid|favs)=[^&]*/g,'$1').replace(/[?&]+$/,'').replace(/&&+/g,'&').replace('?&','?')}}
GSS=function(){{var u=uLimpia(),on=petraBQl().some(function(b){{return b.u==u}});GS.hidden=lim.hidden;GS.setAttribute('aria-pressed',on);GS.lastChild.textContent=on?'Búsqueda guardada ✓':'Guardar búsqueda'}};window.petraBqSync=GSS;
GS.addEventListener('click',function(){{var u=uLimpia(),L=petraBQl(),i=-1;L.forEach(function(b,n){{if(b.u==u)i=n}});
 if(i>-1)L.splice(i,1);else{{var t=desc();L.unshift({{u:u,n:t.charAt(0).toUpperCase()+t.slice(1),k:K,t:Date.now()}});L=L.slice(0,10)}}
 try{{localStorage.setItem('petra_busq',JSON.stringify(L))}}catch(e){{}}GSS();window.petraFavPinta&&petraFavPinta();
 if(i<0){{var x=document.getElementById('fvb');if(x){{x.classList.remove('pop');void x.offsetWidth;x.classList.add('pop')}}}}
 window.gtag&&gtag('event',i<0?'guardar_busqueda':'quitar_busqueda',{{n:K}})}});GSS();
var FL=F2.querySelector('.bf-lug'),LF=document.querySelector('.bf-lf'),LS=document.querySelector('.bf-ls'),LQ=LF.querySelector('input'),LM=LF.querySelector('.bf-lm');
function lugG(){{try{{return JSON.parse(localStorage.getItem('petra_lugar')||'null')}}catch(e){{return null}}}}
function porDist(yo,suf){{poner(ORIG.map(function(c,n){{var g=GEO[c.dataset.conj],d=g?km(yo,g):1e9;if(g)c.setAttribute('data-km',dist(d)+suf);else c.removeAttribute('data-km');return [d,n,c]}}).sort(function(a,b){{return a[0]-b[0]||a[1]-b[1]}}).map(function(x){{return x[2]}}));go()}}
function lugOff(){{FL.setAttribute('aria-pressed','false');LS.hidden=true}}
function lugForm(on){{LF.hidden=!on;FL.setAttribute('aria-expanded',on);if(on){{var g=lugG();LQ.value=g?g.q:'';LM.textContent='';LQ.focus()}}}}
function lugOn(g){{CERCA=2;FO.value='';FC.setAttribute('aria-pressed','false');FC.lastChild.textContent='Más cerca de mí';FL.setAttribute('aria-pressed','true');lugForm(false);
 LS.innerHTML='';var s=document.createElement('span');s.textContent='Ordenado por cercanía a «'+g.n+'» (distancia en línea recta).';var b=document.createElement('button');b.type='button';b.textContent='Cambiar lugar';
 b.addEventListener('click',function(){{lugForm(true)}});LS.appendChild(s);LS.appendChild(b);LS.hidden=false;
 porDist([g.lat,g.lng],' de tu lugar');(out.scrollIntoView&&out.scrollIntoView({{behavior:'smooth',block:'start'}}))}}
FL.addEventListener('click',function(){{if(CERCA==2){{CERCA=0;lugOff();ORIG.forEach(function(c){{c.removeAttribute('data-km')}});poner(ORIG);go();return}}
 var g=lugG();if(g){{lugOn(g);window.gtag&&gtag('event','orden_lugar',{{guardado:1}})}}else lugForm(LF.hidden)}});
LF.querySelector('.bf-lx').addEventListener('click',function(){{lugForm(false)}});
LF.addEventListener('submit',function(ev){{ev.preventDefault();var q=LQ.value.trim();if(q.length<3){{LM.textContent='Escribe una dirección, un barrio o un lugar.';return}}
 LM.textContent='Buscando…';
 fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&countrycodes=co&accept-language=es&viewbox=-75.6,5.2,-73.8,4.4&q='+encodeURIComponent(q)).then(function(r){{return r.json()}}).then(function(a){{
  if(!a||!a[0]){{LM.textContent='No encontramos ese lugar. Prueba con la dirección o el barrio, y la ciudad.';return}}
  var n=(a[0].display_name||q).split(',').slice(0,2).join(',').trim(),g={{q:q,n:n,lat:+(+a[0].lat).toFixed(5),lng:+(+a[0].lon).toFixed(5)}};
  try{{localStorage.setItem('petra_lugar',JSON.stringify(g))}}catch(e){{}}lugOn(g);window.gtag&&gtag('event','orden_lugar',{{guardado:0}})}})
 .catch(function(){{LM.textContent='No pudimos buscar ahora. Intenta de nuevo.'}})}});
function dist(d){{return d<1?'a '+Math.max(100,Math.round(d*10)*100)+' m':'a '+(d<10?d.toFixed(1).replace('.',','):Math.round(d))+' km'}}
FC.addEventListener('click',function(){{if(CERCA==1){{CERCA=0;FC.setAttribute('aria-pressed','false');FC.lastChild.textContent='Más cerca de mí';ORIG.forEach(function(c){{c.removeAttribute('data-km')}});poner(ORIG);go();return}}
 if(!navigator.geolocation){{FC.lastChild.textContent='Tu navegador no comparte la ubicación';return}}
 FC.lastChild.textContent='Buscando tu ubicación…';FC.disabled=true;
 navigator.geolocation.getCurrentPosition(function(p){{var yo=[p.coords.latitude,p.coords.longitude];FC.disabled=false;CERCA=1;lugOff();FO.value='';FC.setAttribute('aria-pressed','true');FC.lastChild.textContent='Más cerca de mí ✓';
  poner(ORIG.map(function(c,n){{var g=GEO[c.dataset.conj],d=g?km(yo,g):1e9;if(g)c.setAttribute('data-km',dist(d));else c.removeAttribute('data-km');return [d,n,c]}}).sort(function(a,b){{return a[0]-b[0]||a[1]-b[1]}}).map(function(x){{return x[2]}}));go();
  window.gtag&&gtag('event','orden_cercania',{{}});(out.scrollIntoView&&out.scrollIntoView({{behavior:'smooth',block:'start'}}))}},
 function(){{FC.disabled=false;FC.lastChild.textContent='No pudimos ver tu ubicación';setTimeout(function(){{if(!CERCA)FC.lastChild.textContent='Más cerca de mí'}},3500)}},{{enableHighAccuracy:false,timeout:10000,maximumAge:600000}})}});
}})();
</script>"""
pagina("/inmobiliaria/",
       "Inmuebles disponibles hoy en arriendo y venta | PETRA",
       "Apartamentos y casas disponibles hoy en arriendo y venta en los conjuntos conectados a PETRA, con foto, precio y código. "
       "Toca «Contáctanos» y te respondemos por WhatsApp.",
       cuerpo_bio, [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "Inmuebles disponibles", "url": url_abs("/inmobiliaria/")}],
       tipo_pagina="bio")

# --- redirecciones de las URL del PR 6
for viejo, nuevo in D.get("redirecciones", {}).items():
    destino = "/" + nuevo.strip("/") + "/"
    escribir(viejo.strip("/") + "/index.html", f"""<!doctype html>
<html lang="es-CO"><head><meta charset="utf-8"><title>Redirigiendo…</title>
<meta name="robots" content="noindex,follow"><link rel="canonical" href="{url_abs(destino)}">
<meta http-equiv="refresh" content="0;url={destino}">
<script>location.replace('{destino}'+location.search+location.hash)</script>
</head><body><p><a href="{destino}">Ir a la nueva página</a></p></body></html>
""")

# --------------------------------------------------------------- landing

CSS_HH2 = """
:root{--lima:#D6F25C;--lima2:#EEF8D2;--pino:#0B3B2C}
.hh-izq h1 span{display:inline;color:var(--ink)!important;background:var(--lima2)!important;-webkit-background-clip:border-box!important;background-clip:border-box!important;border-radius:12px;padding:0 8px;-webkit-box-decoration-break:clone;box-decoration-break:clone;animation:none!important;transform:none!important}
.hh-izq h1:hover span{background:var(--lima)!important}
.hh-lead{color:#3D4A45}
.hh-nav{display:none}
.hh-st{display:none}
.fbtn{display:none}
.fbar,.fpanel{display:contents}
.ed3-h{display:flex;align-items:flex-start;gap:8px;justify-content:space-between}
.ed3-h h3{flex:1;min-width:0}
.pfav.ed3-fav{position:static;flex:none;width:34px;height:34px;box-shadow:none;background:transparent;color:var(--ink);margin:-4px -4px 0 0}
.pfav.ed3-fav svg{width:22px;height:22px}
.ed3-inv{background:var(--lima2)!important;color:var(--pino)!important;box-shadow:none!important;border-radius:14px!important;padding:5px 5px 5px 10px!important;min-height:40px;font-weight:700;gap:4px!important}
.ed3-inv:after{display:none}
.ed3-inv .ico{color:var(--pino)}
.ed3-inv .ed3-k{background:transparent!important;min-width:0!important;padding:0!important;height:auto!important;color:var(--pino)!important;font-size:inherit!important;display:inline!important}
.ed3-inv>span{white-space:nowrap;font-size:12.5px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;text-align:left}
.ed3-inv>span span,.ed3-inv .ed3-ks{padding:0!important;margin:0!important;background:none!important;display:inline!important}
.ed3-go{display:grid;place-items:center;width:30px;height:30px;border-radius:50%;background:var(--pino);margin-left:auto;flex:none;transition:transform .25s}
.ed3-go .ico{color:#fff!important;width:15px!important;height:15px!important}
.ed3:hover .ed3-inv,.ed3.hl .ed3-inv{background:var(--lima)!important}
.ed3:hover .ed3-go{transform:translateX(3px)}
.ver2{border-color:var(--pino)!important;color:var(--pino)!important;background:#fff!important}
.ver2:hover{background:var(--lima2)!important}
.pin:not(.sel):not(.favr):not(.visto):not(.favg) .pn{background:var(--pino)!important;border-color:#E3F7A6!important}
.pin.sel .pn{background:var(--lima);border-color:var(--pino)}
.pin.sel .pn svg{color:var(--pino)}
@media (min-width:1080px){
.hh-box{position:relative;grid-template-columns:330px minmax(0,1fr) 400px}
.hh-izq{position:static;padding:30px 26px;gap:18px}
.hh-izq h1{font-size:clamp(34px,2.7vw,44px);line-height:1.12;letter-spacing:-.02em}
.hh-lead{font-size:17px}
.hh-nav{display:flex;flex-direction:column;gap:10px;margin-top:6px}
.hn{display:flex;align-items:center;gap:14px;width:100%;min-height:54px;padding:0 18px;border-radius:14px;border:1px solid #E3E8E5;background:#fff;color:var(--ink);font:inherit;font-size:16.5px;font-weight:700;text-decoration:none;cursor:pointer;box-shadow:0 2px 8px rgba(0,21,16,.05);transition:background .2s,transform .2s,border-color .2s;text-align:left}
.hn .ico{width:22px;height:22px;flex:none;color:var(--pino)}
.hn span{flex:1}
.hn:hover{background:var(--lima2);border-color:#D5E8A6;transform:translateX(3px)}
.hn[aria-pressed=true]{background:var(--lima2);border-color:var(--pino)}
.hn-p{background:var(--pino);border-color:var(--pino);color:#fff}
.hn-p .ico{color:#fff}
.hn-p:hover{background:#12543F;border-color:#12543F}
.hn-n{min-width:24px;height:24px;border-radius:999px;background:var(--pino);color:#fff;font-size:12.5px;display:inline-grid;place-items:center;padding:0 7px}
.hn-n[hidden]{display:none}
.hh-izq .filtros{position:absolute;top:18px;left:348px;right:418px;z-index:700;gap:0;display:block}
.fbar{display:flex;align-items:center;gap:10px;background:#fff;border-radius:22px;padding:10px;box-shadow:0 12px 32px rgba(0,21,16,.18)}
.fbar.pulso{animation:hh-pulso .9s ease}
@keyframes hh-pulso{0%{box-shadow:0 0 0 0 rgba(214,242,92,.9)}100%{box-shadow:0 0 0 18px rgba(214,242,92,0),0 12px 32px rgba(0,21,16,.18)}}
.fbar .seg2{display:flex;gap:8px;background:transparent;padding:0;flex:none}
.fbar .seg2 button{min-height:52px;padding:0 20px;border-radius:14px;background:var(--lima2);font-size:16.5px}
.fbar .seg2 button[aria-pressed=true]{background:var(--pino);color:#fff}
.fbar .qbox{flex:1;min-width:120px;border:1.5px solid #CBD5D0;border-radius:14px;min-height:52px}
.fbar .qbox:focus-within{border-color:var(--pino)}
.fbtn{display:inline-flex;align-items:center;gap:8px;flex:none;min-height:52px;padding:0 18px;border:0;border-radius:14px;background:var(--lima2);color:var(--pino);font:inherit;font-size:16.5px;font-weight:700;cursor:pointer}
.fbtn svg{width:22px;height:22px}
.fbtn:hover,.fbtn[aria-expanded=true]{background:var(--lima)}
.fbn{min-width:22px;height:22px;border-radius:999px;background:var(--pino);color:#fff;font-size:12px;display:inline-grid;place-items:center;padding:0 6px}
.fbn[hidden]{display:none}
.fpanel{display:none;margin:10px 0 0 auto;width:min(440px,100%);background:#fff;border-radius:20px;padding:18px;box-shadow:0 16px 40px rgba(0,21,16,.22);flex-direction:column;gap:12px}
.filtros.fab .fpanel{display:flex}
.fpanel .ubic{justify-content:flex-start;padding:0}
.mapa-wrap .leaflet-bottom.leaflet-left{bottom:104px}
.mapa-wrap .leaflet-bottom.leaflet-right{bottom:0}
.hh-st{display:flex;align-items:center;gap:22px;position:absolute;left:24px;right:24px;bottom:22px;z-index:650;background:var(--pino);color:#fff;border-radius:20px;padding:14px 14px 14px 24px;box-shadow:0 14px 34px rgba(0,21,16,.3);max-width:820px;margin:0 auto}
.st-i{display:flex;align-items:center;gap:12px;font-size:15px;line-height:1.25}
.st-i .ico{width:28px;height:28px;color:#fff;flex:none}
.st-i b{font-size:17px}
.st-sep{width:1px;align-self:stretch;background:rgba(255,255,255,.25)}
.st-al{margin-left:auto;display:inline-flex;align-items:center;gap:10px;min-height:52px;padding:0 22px;border:0;border-radius:16px;background:var(--lima);color:var(--pino);font:inherit;font-size:16.5px;font-weight:800;cursor:pointer;white-space:nowrap;transition:transform .2s,box-shadow .2s}
.st-al .ico{width:22px;height:22px}
.st-al:hover{transform:translateY(-2px);box-shadow:0 8px 20px rgba(214,242,92,.45)}
.hh-der{padding:30px 16px 20px}
.eds .ed3-inv>.ico{display:none}
.hh-der h2{font-size:clamp(28px,2.2vw,34px);letter-spacing:-.02em}
.zc{color:#5B6762;font-size:16px;margin:4px 0 14px}
.eds .ed3{grid-template-columns:84px minmax(0,1fr);gap:12px;padding:10px;margin-bottom:12px;border:1px solid #E6EBE8;border-radius:18px;background:#fff;box-shadow:0 4px 14px rgba(0,21,16,.06);transition:box-shadow .2s,transform .2s}
.eds .ed3:hover,.eds .ed3.hl{box-shadow:0 10px 24px rgba(0,21,16,.12);transform:translateY(-2px)}
.eds .ed3 .mi-f{height:96px;border-radius:12px;overflow:hidden}
.eds .ed3 h3{font-size:17px}
.eds .ed3 .ed3-n,.eds .ed3 .ed3-r{display:none}
.eds .ed3 .ed3-l{margin:2px 0 10px;font-size:14px}
.eds .ed3-inv{width:100%}
}
@media (min-width:1080px) and (prefers-reduced-motion:no-preference){
.hh-izq h1 span{background:linear-gradient(var(--lima),var(--lima)) no-repeat 0 0/0% 100%,var(--lima2)!important;animation:hh-barre 1.1s .35s cubic-bezier(.6,0,.2,1) forwards!important}
.hh-izq h1 span+span{animation-delay:.6s!important}
@keyframes hh-barre{to{background-size:100% 100%,auto}}
.hh-lead{animation:hh-sube .6s .15s both}
.hn{animation:hh-entra .5s both}
.hh-nav .hn:nth-child(1){animation-delay:.25s}.hh-nav .hn:nth-child(2){animation-delay:.32s}.hh-nav .hn:nth-child(3){animation-delay:.39s}.hh-nav .hn:nth-child(4){animation-delay:.46s}.hh-nav .hn:nth-child(5){animation-delay:.53s}.hh-nav .hn:nth-child(6){animation-delay:.6s}
.hn .ico{transition:transform .25s}
.hn:hover .ico{transform:scale(1.15) rotate(-6deg)}
.hn-p .hn-fl{transition:transform .25s}.hn-p:hover .hn-fl{transform:translateX(5px) scale(1)}
.hn:active,.st-al:active,.fbtn:active,.fbar .seg2 button:active{transform:scale(.96)}
.fbar{animation:hh-baja .6s .2s both}
.filtros.fab .fpanel{animation:hh-baja .25s ease both}
.fbar .seg2 button{transition:background .25s,color .25s,transform .15s}
.fbar .seg2 button[aria-pressed=true] .ico{animation:hh-salto .45s ease}
.hh-st{animation:hh-sube .6s .35s both}
.st-i.bump b{animation:hh-bump .5s ease}
.st-al .ico{transform-origin:50% 10%;animation:hh-campana 5s 2s infinite}
.eds .ed3{animation:hh-sube .45s both}
.eds .ed3:nth-child(1){animation-delay:.2s}.eds .ed3:nth-child(2){animation-delay:.28s}.eds .ed3:nth-child(3){animation-delay:.36s}.eds .ed3:nth-child(4){animation-delay:.44s}.eds .ed3:nth-child(5){animation-delay:.52s}
.eds .ed3.entra{animation:hh-sube .4s both}
.eds .ed3 .mi-f img{transition:transform .5s ease}
.eds .ed3:hover .mi-f img,.eds .ed3.hl .mi-f img{transform:scale(1.08)}
.eds .ed3.hl{border-color:var(--pino)}
.pfav.ed3-fav:hover{color:#E0262B;transform:scale(1.2)}
.pfav.ed3-fav[aria-pressed=true]{color:#E0262B}.pfav.ed3-fav[aria-pressed=true] svg{fill:#E0262B}
.pin:hover .pn,.pin.hl .pn{transform:rotate(-45deg) scale(1.15);transition:transform .2s}
@keyframes hh-entra{from{opacity:0;transform:translateX(-16px)}to{opacity:1;transform:none}}
@keyframes hh-sube{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
@keyframes hh-baja{from{opacity:0;transform:translateY(-10px)}to{opacity:1;transform:none}}
@keyframes hh-bump{40%{transform:scale(1.3);color:var(--lima)}}
@keyframes hh-salto{40%{transform:translateY(-4px) scale(1.15)}}
@keyframes hh-campana{0%,88%,100%{transform:rotate(0)}90%{transform:rotate(16deg)}93%{transform:rotate(-14deg)}96%{transform:rotate(8deg)}}
}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.hh-nav .hn{position:relative;overflow:hidden;isolation:isolate;transition:background .25s,border-color .25s,color .25s,box-shadow .25s,transform .25s cubic-bezier(.2,.8,.3,1.4)}
.hh-nav .hn:before{content:"";position:absolute;inset:0;z-index:-1;background:radial-gradient(160px circle at var(--mx,50%) var(--my,50%),rgba(197,242,73,.55),transparent 70%);opacity:0;transition:opacity .25s}
.hh-nav .hn:after{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;z-index:-1;background:linear-gradient(100deg,transparent,rgba(255,255,255,.75),transparent);transform:skewX(-20deg);pointer-events:none}
.hh-nav .hn:hover{transform:translateX(6px);border-color:var(--pino);box-shadow:0 10px 24px rgba(0,21,16,.14),-4px 0 0 var(--lima)}
.hh-nav .hn:hover:before{opacity:1}
.hh-nav .hn:hover:after{animation:hn-brillo .8s ease}
.hh-nav .hn-p:hover{background:#12543F;box-shadow:0 12px 28px rgba(11,59,44,.35),-4px 0 0 var(--lima)}
.hh-nav .hn-p:before{background:radial-gradient(160px circle at var(--mx,50%) var(--my,50%),rgba(197,242,73,.3),transparent 70%)}
.hh-nav .hn-p:hover .hn-fl{animation:hn-flecha .8s ease infinite}
.hh-nav .hn:hover>.ico:first-child{transform:none}
#hn-buscar:hover>.ico:first-child{animation:hn-pin .7s ease}
#hn-eds:hover>.ico{animation:hn-sube .6s ease}
.hh-nav a.hn:hover>.ico{animation:hn-casa .6s ease}
#hn-alerta:hover>.ico{transform-origin:50% 10%;animation:hn-camp .8s ease}
#hn-fav:hover>.ico{animation:hn-late .8s ease infinite;color:#E0262B}
.hh-nav .hn span{transition:letter-spacing .25s}
.hh-nav .hn:hover span{letter-spacing:.01em}
.hn-n{transition:transform .25s}.hh-nav .hn:hover .hn-n{transform:scale(1.15);background:var(--lima);color:var(--ink)}
.rip{position:absolute;border-radius:50%;background:rgba(197,242,73,.6);transform:translate(-50%,-50%) scale(0);animation:hn-rip .6s ease-out forwards;pointer-events:none;z-index:2;width:220px;height:220px}
.hn-p .rip,.ver2.btn .rip{background:rgba(255,255,255,.35)}
.eds .ed3{transition:box-shadow .3s,transform .3s cubic-bezier(.2,.8,.3,1.4),border-color .3s}
.eds .ed3:hover{transform:translateY(-4px);border-color:#C5F249;box-shadow:0 16px 32px rgba(0,21,16,.14),0 0 0 3px rgba(197,242,73,.35)}
.eds .ed3 h3 a{background:linear-gradient(var(--lima),var(--lima)) no-repeat 0 100%/0 3px;transition:background-size .35s}
.eds .ed3:hover h3 a{background-size:100% 3px}
.eds .ed3:hover .ed3-l .ico{animation:hn-pin .7s ease}
.pfav.ed3-fav{transition:transform .2s,color .2s}
.pfav.ed3-fav:hover{animation:hn-late .8s ease infinite}
.pfav.ed3-fav.pop{animation:hn-pop .45s ease}
.eds .ed3-inv{position:relative;overflow:hidden;transition:background .25s,color .25s,box-shadow .25s,transform .2s}
.eds .ed3-inv:hover{background:var(--pino)!important;color:#fff!important;box-shadow:0 8px 18px rgba(11,59,44,.3)!important;transform:translateY(-1px)}
.eds .ed3-inv:hover .ed3-k,.eds .ed3-inv:hover .ed3-ks{color:#fff!important}
.eds .ed3-inv .ed3-go{transition:transform .25s,background .25s}
.eds .ed3-inv:hover .ed3-go{background:#C5F249;transform:translateX(3px) rotate(-45deg)}
.eds .ed3-inv:hover .ed3-go .ico{color:#0B3B2C!important}
.ver2.btn{position:relative;overflow:hidden;isolation:isolate;transition:color .3s,box-shadow .3s,transform .25s}
.ver2.btn:before{content:"";position:absolute;inset:0;z-index:-1;background:var(--pino);transform:scaleX(0);transform-origin:left;transition:transform .4s cubic-bezier(.6,0,.2,1)}
.ver2.btn:hover{color:#fff!important;background:#fff!important;transform:translateY(-2px);box-shadow:0 12px 26px rgba(11,59,44,.3)}
.ver2.btn:hover:before{transform:scaleX(1)}
.ver2.btn .ico{transition:transform .3s}
.ver2.btn:hover .ico{animation:hn-flecha .8s ease infinite;color:#C5F249}
.ver2.btn:active,.eds .ed3-inv:active{transform:scale(.97)}
.hh-izq h1{cursor:default}
.hh-izq h1 span{transition:transform .3s,box-shadow .3s}
.hh-izq h1:hover span{transform:rotate(-1.5deg) scale(1.03);box-shadow:0 6px 0 rgba(11,59,44,.12)}
.hh-lead{transition:color .3s}.hh-izq:hover .hh-lead{color:var(--ink)}
@keyframes hn-brillo{to{left:130%}}
@keyframes hn-flecha{50%{transform:translateX(6px)}}
@keyframes hn-pin{30%{transform:translateY(-6px)}55%{transform:translateY(0) scaleY(.85)}75%{transform:translateY(-2px)}}
@keyframes hn-sube{40%{transform:translateY(-4px) scaleY(1.12)}}
@keyframes hn-casa{30%{transform:rotate(-10deg) scale(1.15)}60%{transform:rotate(8deg) scale(1.15)}}
@keyframes hn-camp{15%{transform:rotate(18deg)}35%{transform:rotate(-16deg)}55%{transform:rotate(10deg)}75%{transform:rotate(-6deg)}}
@keyframes hn-late{15%{transform:scale(1.25)}30%{transform:scale(1)}45%{transform:scale(1.18)}60%{transform:scale(1)}}
@keyframes hn-pop{40%{transform:scale(1.5)}100%{transform:scale(1)}}
@keyframes hn-rip{to{transform:translate(-50%,-50%) scale(1);opacity:0}}
}
@media (min-width:1080px) and (max-width:1365px){
.hh-box{grid-template-columns:300px minmax(0,1fr) 340px}
.hh-izq .filtros{left:316px;right:356px}
.fbar .seg2 button{padding:0 12px}.fbar .seg2 .ico{display:none}.fbtn{padding:0 12px}
.hh-st{gap:14px;padding-left:16px}.st-i{font-size:13.5px}.st-al{padding:0 14px;font-size:15px}
}
"""


def lista_txt(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " y " + xs[-1]


def faq_datos():
    """Preguntas frecuentes: solo con datos que ya publica la página."""
    ciudades = sorted({c["ciudad"] for c in conjuntos})
    horario = S["horario"]
    return [
        ("¿Cómo encuentro un inmueble con PETRA?",
         "En cuatro pasos: escanea el código QR de tu edificio (en la portería o la cartelera) o búscalo en el mapa; recibe la oferta por WhatsApp; "
         "agenda tu visita; y conoce el inmueble con un Agente PETRA."),
        ("¿Cómo agendo una visita?",
         "En la página de cada inmueble toca «Agendar visita». Se abre WhatsApp con el código del inmueble ya escrito y te respondemos con los horarios disponibles. "
         f"Atendemos {horario.rstrip('.')}."),
        ("¿Qué significa «Verificación PETRA»?",
         "Son cuatro revisiones: que la información del inmueble esté verificada, que la disponibilidad esté confirmada, que las fotografías sean reales "
         "y que tenga un agente responsable asignado. En cada inmueble ves cuáles ya están completas."),
        ("¿Por qué algunos inmuebles dicen «Precio: consultar»?",
         "Porque el precio todavía no está publicado. Escríbenos por WhatsApp con el código del inmueble y te lo confirmamos."),
        ("¿Cuánto cobra PETRA a los propietarios?",
         "Arriendo: comisión de un (1) canon. Administración: 8 % mensual. Venta: 3 % del valor de venta."),
        ("¿Cómo publico mi inmueble?",
         "Toca «Publica tu inmueble», llena el formulario corto (qué quieres hacer, tipo y conjunto) y envíalo por WhatsApp. Publicarlo es gratis."),
        ("¿En qué ciudades está PETRA?",
         f"Hoy tenemos {len(conjuntos)} conjuntos conectados en {ops_texto_ciudades(ciudades)}."),
        ("¿Cómo me entero de inmuebles nuevos?",
         "Toca la campana o «Crear alerta en WhatsApp» y te avisamos cuando haya inmuebles nuevos en la zona que te interesa. "
         "En la página, los inmuebles publicados en los últimos 7 días llevan el sello «Nuevo»."),
        ("¿Qué es un Agente PETRA y cómo me uno?",
         "Es la persona que te acompaña a conocer el inmueble, normalmente alguien del mismo conjunto o de la zona. "
         "Si quieres serlo, toca «Quiero ser Agente PETRA»: tienes ingresos por tus visitas, horario flexible y capacitación."),
    ]


FAQ = faq_datos()
FAQ_LD = {"@context": "https://schema.org", "@type": "FAQPage",
          "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in FAQ]}
FAQ_HTML = (f'<section id="preguntas" class="faq" aria-labelledby="faq-t"><div class="wrap faq-in">'
            f'<div class="faq-h"><span class="faq-pill">{icono("info")}Resolvemos tus dudas</span><h2 id="faq-t">Preguntas <em>frecuentes</em></h2>'
            f'<p>¿No encuentras tu respuesta? Escríbenos y te ayudamos.</p>'
            f'{boton_wa("Hola PETRA, tengo una pregunta ({origen}).", "Pregúntanos por WhatsApp", clase="btn faq-wa")}</div>'
            '<div class="faq-l">' + "".join(f'<details{" open" if n == 0 else ""}><summary>{e(q)}<i aria-hidden="true"></i></summary><p>{e(a)}</p></details>' for n, (q, a) in enumerate(FAQ))
            + '</div></div></section>')


# --- búsqueda por código: índice liviano que la portada solo descarga si escriben algo con forma de código
codigos = {}
for c in conjuntos:
    for i in c["inmuebles"]:
        codigos[re.sub(r"[^A-Z0-9]", "", str(i["codigo"]).upper())] = [i["url"], str(i["codigo"]), f'{i["tipo_txt"]} en {i["operacion"]} · {c["corto"]}']
escribir("datos/codigos.json", json.dumps(dict(sorted(codigos.items())), ensure_ascii=False, separators=(",", ":")))
COD_HTML = """<a id="codsug" hidden href="/"><b></b><span></span><i aria-hidden="true">→</i></a>
<style>#codsug{position:fixed;left:16px;top:120px;z-index:2000;display:flex;align-items:center;gap:12px;max-width:calc(100% - 32px);padding:12px 18px;border-radius:999px;background:var(--bosque);color:#fff;text-decoration:none;box-shadow:0 14px 34px rgba(0,21,16,.35);animation:cs .25s ease-out}
#codsug[hidden]{display:none}#codsug b{background:var(--menta);color:var(--bosque);padding:4px 10px;border-radius:999px;font-size:14px;white-space:nowrap}#codsug span{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}#codsug i{font-style:normal;color:var(--menta);font-weight:800}
@keyframes cs{from{opacity:0;transform:translateY(-6px)}}</style>
<script>(function(){var S=document.getElementById('codsug'),Q=document.querySelector('.qbox input[name=q]'),F=Q&&Q.form,B=document.getElementById('btop-in'),D=null,P=null;if(!Q)return;document.body.appendChild(S);
var RX=/^[a-z][a-z0-9]{0,4}[\\s-]*[0-9]{2,6}$/i,skip=false;
function datos(){return P||(P=fetch('/datos/codigos.json').then(function(r){return r.json()}).then(function(j){D=j;return j}).catch(function(){P=null;return {}}))}
function k(v){return (v||'').toUpperCase().replace(/[^A-Z0-9]/g,'')}
function buscar(v){v=(v||'').trim();if(!RX.test(v))return Promise.resolve(null);return datos().then(function(j){return j[k(v)]||null})}
var X=null;function pos(){if(S.hidden||!X)return;var b=X.getBoundingClientRect();S.style.top=(b.bottom+10)+'px';var l=Math.max(16,Math.min(b.left,innerWidth-340));S.style.left=l+'px';S.style.maxWidth=(innerWidth-l-16)+'px';requestAnimationFrame(pos)}
function mostrar(v,x){buscar(v).then(function(r){if(!r){S.hidden=true;return}X=x.offsetWidth?x:[Q,B].filter(function(y){return y&&y.offsetWidth})[0]||x;S.href=r[0];S.querySelector('b').textContent=r[1];S.querySelector('span').textContent=r[2];S.hidden=false;pos()})}
[Q,B].forEach(function(x){x&&x.addEventListener('input',function(){mostrar(x.value,x)})});
S.addEventListener('click',function(){window.gtag&&gtag('event','buscar_codigo',{codigo:S.querySelector('b').textContent})});
function sub(ev){if(skip){skip=false;return}var fm=ev.target,x=fm===F?Q:B;if(!x||!RX.test((x.value||'').trim()))return;var v=x.value;
 if(D){var r=D[k(v)];if(!r)return;ev.preventDefault();ev.stopImmediatePropagation();window.gtag&&gtag('event','buscar_codigo',{codigo:r[1]});location.href=r[0];return}
 ev.preventDefault();ev.stopImmediatePropagation();buscar(v).then(function(r){if(r){window.gtag&&gtag('event','buscar_codigo',{codigo:r[1]});location.href=r[0]}else{skip=true;if(fm.requestSubmit)fm.requestSubmit();else fm.dispatchEvent(new Event('submit',{cancelable:true}))}})}
F&&F.addEventListener('submit',sub,true);var BT=document.getElementById('btop');BT&&BT.addEventListener('submit',sub,true);
})();</script>
"""


# --- «Sigue tu búsqueda»: guarda los filtros del inicio y ofrece retomarlos en la próxima visita
SIGUE_HTML = """<div id="sigue" hidden role="region" aria-label="Sigue tu búsqueda"><span class="sg-t"><b>Sigue tu búsqueda</b><span></span></span><button type="button" class="sg-ok">Retomar</button><button type="button" class="sg-x" aria-label="Descartar">×</button></div>
<style>#sigue{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:1500;display:flex;align-items:center;gap:12px;max-width:calc(100% - 24px);padding:10px 10px 10px 18px;border-radius:999px;background:var(--bosque);color:#fff;box-shadow:0 14px 34px rgba(0,21,16,.35);animation:sg .3s ease-out}
#sigue[hidden]{display:none}.sg-t{display:flex;flex-direction:column;min-width:0;line-height:1.25}.sg-t b{color:var(--menta);font-size:13px}.sg-t span{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sg-ok{flex:none;border:0;border-radius:999px;background:var(--menta);color:var(--bosque);font:inherit;font-weight:800;padding:10px 18px;cursor:pointer}.sg-x{flex:none;width:34px;height:34px;border:0;border-radius:50%;background:rgba(255,255,255,.12);color:#fff;font-size:20px;line-height:1;cursor:pointer}
body.app #sigue{bottom:96px}@keyframes sg{from{opacity:0;transform:translate(-50%,10px)}}</style>
<script>(function(){var f=document.querySelector('form.filtros'),S=document.getElementById('sigue');if(!f||!S)return;var K='petra_busqueda',D=30*864e5,quieto=0,tg;
var C=['q','tipo','pmin','pmax','m2min','m2max'];function segs(){return [].slice.call(f.querySelectorAll('[data-op][aria-pressed]'))}
function leer(){var o={};C.forEach(function(k){var x=f.elements[k];if(x&&x.value&&String(x.value).trim())o[k]=String(x.value).trim()});var b=segs().filter(function(b){return b.getAttribute('aria-pressed')=='true'})[0];if(b)o.op=b.dataset.op;return o}
function guardar(){if(quieto)return;var o=leer();try{if(Object.keys(o).length){o.t=Date.now();localStorage.setItem(K,JSON.stringify(o))}else localStorage.removeItem(K)}catch(e){}}
function luego(){clearTimeout(tg);tg=setTimeout(guardar,900)}
f.addEventListener('input',luego);f.addEventListener('change',luego);segs().forEach(function(b){b.addEventListener('click',luego)});
var g=null;try{g=JSON.parse(localStorage.getItem(K)||'null')}catch(e){}
if(!g||!g.t||Date.now()-g.t>D||location.search||location.hash)return;
var tx=f.elements.tipo,tt='';if(g.tipo&&tx&&tx.options){[].forEach.call(tx.options,function(o){if(o.value==g.tipo)tt=o.text})}
var P=[g.op?(g.op=='venta'?'Venta':'Arriendo'):'',g.q||'',tt,g.pmin?'desde '+g.pmin:'',g.pmax?'hasta '+g.pmax:'',g.m2min?'desde '+g.m2min+' m²':'',g.m2max?'hasta '+g.m2max+' m²':''].filter(Boolean);
if(!P.length)return;S.querySelector('.sg-t span').textContent=P.join(' · ');
setTimeout(function(){if(!Object.keys(leer()).length)S.hidden=false},1200);
S.querySelector('.sg-x').addEventListener('click',function(){S.hidden=true;try{localStorage.removeItem(K)}catch(e){}});
S.querySelector('.sg-ok').addEventListener('click',function(){S.hidden=true;quieto=1;
 C.forEach(function(k){var x=f.elements[k];if(x&&g[k]!=null)x.value=g[k]});
 if(g.op){var b=segs().filter(function(b){return b.dataset.op==g.op})[0];if(b&&b.getAttribute('aria-pressed')!='true')b.click()}
 f.dispatchEvent(new Event('input',{bubbles:true}));f.dispatchEvent(new Event('change',{bubbles:true}));
 var bt=document.getElementById('btop-in');if(bt&&g.q)bt.value=g.q;
 if(g.q){if(f.requestSubmit)f.requestSubmit();else f.dispatchEvent(new Event('submit',{cancelable:true}))}
 window.gtag&&gtag('event','retomar_busqueda',{});setTimeout(function(){quieto=0},1500)});
setTimeout(function(){S.hidden=true},20000);
})();</script>
"""


def landing():
    ciudades_l = sorted({c["ciudad"] for c in conjuntos})
    ciudades_txt = lista_txt(ciudades_l)
    n_conj, n_inm = len(conjuntos), len(todos_inm)
    titulo = "Apartamentos y casas en arriendo y venta por conjunto | PETRA"
    desc = (f"Encuentra apartamentos y casas en arriendo y venta por zona o conjunto en {ciudades_txt}: "
            + ", ".join(c["corto"] for c in conjuntos[:6]) + ". Inventario real, visitas por WhatsApp con una Agente PETRA.")
    web_ld = {"@context": "https://schema.org", "@type": "WebSite", "name": "PETRA Plataforma Inmobiliaria", "url": DOM + "/", "inLanguage": "es-CO"}
    agente = {"@context": "https://schema.org", **AGENTE_LD, "image": DOM + "/img/chat.jpg",
              "description": "Plataforma inmobiliaria que conecta cada edificio por WhatsApp: arriendo, venta y administración de inmuebles con Agentes PETRA.",
              "address": {"@type": "PostalAddress", "addressLocality": "Bogotá", "addressCountry": "CO"},
              "makesOffer": [{"@type": "Offer", "itemOffered": {"@type": "Service", "name": n}} for n in ("Arriendo de inmuebles", "Venta de inmuebles", "Administración de inmuebles")]}

    tipos = sorted({(i["tipo"], i["tipo_txt"]) for _, i in todos_inm})
    cdes = sorted({(c["ciudad_slug"], c["ciudad"]) for c in conjuntos})
    opts = lambda xs: "".join(f'<option value="{v}">{e(t)}</option>' for v, t in xs)
    con_coord = [c for c in conjuntos if c.get("lat") and c.get("lng")]

    # --- panel de conjuntos (selector) y mapa
    btn_conj = "".join(
        f'<li><button type="button" class="cj" data-conj="{c["slug"]}" aria-pressed="false">'
        f'<span class="cj-ico">{icono("casa" if c.get("tipo_conjunto") == "casas" else "edificio")}</span>'
        f'<span><b>{e(c["corto"])}</b><small>{e(", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x))}</small></span>'
        f'<em>{len(c["inmuebles"]) or "—"}</em></button></li>' for c in sorted(conjuntos, key=lambda c: -len(c["inmuebles"])))
    ciudad_top = max(cdes, key=lambda x: sum(1 for c in con_coord if c["ciudad_slug"] == x[0]))[0] if con_coord else ""
    puntos = [{"slug": c["slug"], "n": c["corto"], "nm": c["nombre"], "lat": c["lat"], "lng": c["lng"], "k": len(c["inmuebles"]), "u": c["url"],
               "b": ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x), "c": c["ciudad_slug"], "z": c.get("barrio") or c["corto"], "zs": c.get("barrio_slug") or c["ciudad_slug"],
               "f": (c.get("fotos_ok") or [{}])[0].get("src_s", ""), "w": msg_conj(c), "v": 1 if conj_verificado(c) else 0,
               "ar": conteo_ops(c)[0], "ve": conteo_ops(c)[1]} for c in con_coord]
    sel_def = max(con_coord, key=lambda c: len(c["inmuebles"]))["slug"] if con_coord else ""
    mapa = (f'<div id="mapa" class="mapa-home" role="region" aria-label="Mapa de conjuntos conectados" data-inicio="{ciudad_top}" data-sel="{sel_def}" '
            f'data-puntos="{e(json.dumps(puntos, ensure_ascii=False))}"><noscript>Activa JavaScript para ver el mapa.</noscript></div>'
            if con_coord else "")

    # --- demo del chat con datos reales del conjunto con más inventario
    cd = max(conjuntos, key=lambda c: len(c["inmuebles"]))
    a_cd, v_cd = conteo_ops(cd)
    tipo_cd = {}
    for i in cd["inmuebles"]:
        tipo_cd[i["tipo_txt"]] = tipo_cd.get(i["tipo_txt"], 0) + 1
    t_top = max(tipo_cd.items(), key=lambda x: x[1]) if tipo_cd else ("Inmuebles", 0)
    CIF = S.get("cifras_agentes", {})
    T = S.get("testimonio_agente") or {}
    if T.get("texto") and T.get("nombre"):
        foto_t = f'<img src="{e(T["foto"])}" alt="{e(T["nombre"])}" loading="lazy" width="300" height="360">' if T.get("foto") else f'<span class="tt-ph">{icono("personas")}</span>'
        tarjeta_testimonio = (f'<figure class="k-test"><blockquote><span class="q">“</span>{e(T["texto"])}</blockquote>{foto_t}'
                              f'<figcaption><b>{e(T["nombre"])}</b><small>{icono("pin")}{e(T.get("rol") or "Agente PETRA")}</small></figcaption></figure>')
    else:
        tarjeta_testimonio = (f'<a class="k-cap" href="/capacitacion/"><img src="/img/agente_lobby.webp" alt="Agente PETRA instalando el QR en la recepción de un edificio" loading="lazy" width="900" height="761">'
                              f'<span><b>Capacitación paso a paso</b>Mira cómo trabaja una Agente PETRA {icono("flecha")}</span></a>')
    def fila_ed(c):
        k = len(c["inmuebles"]); a, v = conteo_ops(c)
        f = (c.get("fotos_ok") or [None])[0]
        foto = f'<img src="{f["src_s"]}" alt="" loading="lazy" width="300" height="300">' if f else ph_foto("casa" if c.get("tipo_conjunto") == "casas" else "edificio")
        lugar = (c.get("barrio") or c.get("localidad") or c["ciudad"]) if c["ciudad_slug"] == "bogota" else c["ciudad"]
        det = " | ".join(x for x in [f"{a} Arriendo" if a else "", f"{v} Venta" if v else ""] if x)
        from collections import Counter as _Cn
        tipos_ed = ", ".join(TIPOS.get(t, (t.title(),))[0] for t, _ in _Cn(i.get("tipo") for i in c["inmuebles"] if i.get("tipo")).most_common())
        return (f'<article class="ed3" data-conj="{c["slug"]}" data-k="{k}" data-tipos="{e(tipos_ed)}" data-nom="{e(slug(" ".join([c["nombre"], c.get("barrio") or "", c.get("localidad") or "", c["ciudad"], c.get("direccion") or ""])).replace("-", " "))}">'
                f'<a class="mi-f" href="{c["url"]}{"#inventario" if k else ""}" tabindex="-1" aria-hidden="true">{foto}' + (sello_esq("vsel-ed") if conj_verificado(c) else "") + '</a><div class="mi-b">'
                f'<div class="ed3-h"><h3><a href="{c["url"]}{"#inventario" if k else ""}">{e(c["nombre"])}</a></h3>'
                f'<button type="button" class="pfav ed3-fav" data-s="{c["slug"]}" aria-pressed="false" aria-label="Guardar en favoritos" title="Favorito"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.5s-7.5-4.6-9.3-9.4C1.4 7.6 3.6 4 7.2 4c2 0 3.6 1.1 4.8 2.8C13.2 5.1 14.8 4 16.8 4c3.6 0 5.8 3.6 4.5 7.1-1.8 4.8-9.3 9.4-9.3 9.4z"/></svg></button></div>'
                f'<p class="ed3-l">{icono("pin")}{e(lugar)}</p>'
                + (f'<p class="ed3-n ed3-d">{icono("casa")}<span>{det}</span></p>' if k and det else f'<p class="ed3-n">{icono("casa")}<b>0 inmuebles</b></p>' if not k else "") + f'{rangos_html(c, "rg ed3-r")}'
                + (f'<button type="button" class="ed3-inv" aria-label="Ver inventario de {e(c["nombre"])}">{icono("edificio")}<span><b class="ed3-k">{k}</b><span class="ed3-ks"> {"inmueble disponible" if k == 1 else "inmuebles disponibles"}</span></span><i class="ed3-go">{icono("flecha", "ed3-fl")}</i></button>' if k else
                 boton_wa("Hola, vi " + c["corto"] + " {origen}. ¿Qué tienen disponible?", "Preguntar por WhatsApp", c["nombre"], "", "")) + '</div></article>')
    rec_data = {c["slug"]: {"n": c["nombre"], "l": ", ".join(x for x in [c.get("barrio") or c.get("localidad"), c["ciudad"]] if x), "u": c["url"],
                            "f": (c.get("fotos_ok") or [{}])[0].get("src", "")} for c in conjuntos}
    def oferta(c, i):
        f = foto_inm(c, i)
        foto = f'<img src="{f["src_s"]}" alt="{e(i["tipo_txt"])} en {e(i["operacion"])} en {e(c["corto"])}" loading="lazy">' if f else f'{ph_foto(tipo_icono(i["tipo"]), "of-ph")}'
        dep = {"bogota": "Cundinamarca", "zipaquira": "Cundinamarca", "chia": "Cundinamarca"}.get(c["ciudad_slug"], "")
        lugar = c.get("barrio") or c["corto"]
        titulo_of = f'{i["tipo_txt"]} en {lugar}' + (f' - {c["corto"]}' if c.get("barrio") and sin_tildes_web(c["corto"]) not in sin_tildes_web(lugar) else "")
        _cd = re.sub(r"\s*\((.+)\)\s*$", r", \1", c["ciudad"])
        ubic_of = _cd if _cd != c["ciudad"] else ", ".join(x for x in [c.get("barrio") or c.get("localidad"), c["ciudad"]] if x)
        det = [(icono("cama"), f'{i["habitaciones"]} hab.' if i.get("habitaciones") else "Hab: consultar"),
               (icono("bano"), (f'{i["banos"]} baño' + ("" if i["banos"] == 1 else "s")) if i.get("banos") else "Baños: consultar"),
               (icono("area"), f'{i["m2"]} m²' if i.get("m2") else "m²: consultar")]
        pr = precio_txt(i)
        ant = f'<s>COP {pesos(i["precio_anterior"])[1:]}</s>' if i.get("precio_anterior") else ""
        precio = ("COP " + pr[1:]) if pr else "Precio: consultar"
        ico_op = icono("etiqueta") if i["operacion"] == "venta" else icono("casa")
        return (f'<article class="ofc" data-op="{i["operacion"]}"><a class="ofc-f" href="{i["url"]}" tabindex="-1" aria-hidden="true">{foto}</a>'
                f'<span class="ofc-b {i["operacion"]}">{ico_op}{e(cap(i["operacion"]))}</span>'
                f'<button type="button" class="fav ofc-fav" data-cod="{e(i["codigo"])}" {fav_datos(c, i)} aria-pressed="false" aria-label="Guardar {e(i["codigo"])}">{icono("corazon")}</button>'
                f'<div class="ofc-c"><h3><a href="{i["url"]}">{e(titulo_of)}</a></h3>'
                f'<p class="ofc-l">{icono("pin")}{e(ubic_of)}</p>'
                f'<p class="ofc-d">{"".join(f"<span>{ic}{e(t)}</span>" for ic, t in det)}</p>'
                f'<p class="ofc-p">{ant}<b>{("<em>COP</em>" + e(precio[3:])) if precio.startswith("COP ") and i["operacion"] == "venta" else e(precio)}</b></p>'
                f'<a class="btn nar ofc-btn" href="{i["url"]}">Ver detalle {icono("flecha")}</a></div></article>')
    con_p = [(c, i) for c, i in todos_inm if i.get("precio")]
    con_p.sort(key=lambda x: (0 if foto_inm(*x) else 1, 0 if x[1].get("precio_anterior") else 1, completitud(x[1])))
    ven = [x for x in con_p if x[1]["operacion"] == "venta"]; arr = [x for x in con_p if x[1]["operacion"] == "arriendo"]
    sel_of, vistos_c = [], {}
    for par in [p for pair in zip(ven, arr) for p in pair] + ven + arr:
        if par in sel_of:
            continue
        if vistos_c.get(par[0]["slug"], 0) >= 2:
            continue
        sel_of.append(par); vistos_c[par[0]["slug"]] = vistos_c.get(par[0]["slug"], 0) + 1
        if len(sel_of) == 12:
            break
    ofertas_html = "".join(oferta(c, i) for c, i in sel_of)
    chat_data = {"np": NUM_PETRA, "ej": next((c.get("localidad") or c.get("barrio") for c in conjuntos if c.get("localidad") or c.get("barrio")), ""),
                 "c": [{"s": c["slug"], "n": c["nombre"], "co": c["corto"], "b": c.get("barrio") or "", "l": c.get("localidad") or "", "ci": c["ciudad"],
                        "lat": c.get("lat"), "lng": c.get("lng"), "k": len(c["inmuebles"])} for c in conjuntos],
                 "i": [{"s": c["slug"], "cn": c["nombre"], "t": i["tipo"], "tt": i["tipo_txt"], "o": i["operacion"], "h": i.get("habitaciones"),
                        "b": i.get("banos"), "m": i.get("m2"), "p": i.get("precio"), "u": i["url"], "f": (foto_inm(c, i) or {}).get("src_s", "")}
                       for c, i in todos_inm]}
    chat_json = json.dumps(chat_data, ensure_ascii=False).replace("</", "<\\/")
    zonas_al = sorted({((c.get("barrio_slug") or c["ciudad_slug"]), (c.get("barrio") or c["ciudad"])) for c in conjuntos}, key=lambda x: x[1])
    DEP = {"bogota": "Cundinamarca", "zipaquira": "Cundinamarca", "chia": "Cundinamarca"}
    FOTO_C = S.get("fotos_ciudades", {})
    def destino(cs, nombre):
        k = sum(len(c["inmuebles"]) for c in cs)
        f = FOTO_C.get(slug(nombre))
        fondo = f'<img src="{e(f)}" alt="{e(nombre)}" loading="lazy">' if f else f'<span class="dst-ph">{icono("edificio")}</span>'
        return (f'<a class="dst-c" href="/ciudades/{slug(nombre)}/">{fondo}<span class="dst-tx"><b>{e(nombre)} <i class="flag" aria-label="Colombia"></i></b>'
                f'<small>{icono("pin")}{e(DEP.get(slug(nombre), ""))}{", " if DEP.get(slug(nombre)) else ""}Colombia</small>'
                f'<em>{len(cs)} conjunto{"s" if len(cs) != 1 else ""} · {k} inmueble{"s" if k != 1 else ""}</em></span><span class="dst-a">{icono("flecha")}</span></a>')
    por_ciudad = {}
    for c in conjuntos:
        por_ciudad.setdefault(c["ciudad"], []).append(c)
    destinos = [destino(cs, n) for n, cs in sorted(por_ciudad.items(), key=lambda x: -sum(len(c["inmuebles"]) for c in x[1]))]
    plural = {v[0]: v[1] for v in TIPOS.values()}
    tel_filas = [("edificio", f"{plural.get(t_top[0], t_top[0])} ({t_top[1]})"), ("casa", f"Arriendos ({a_cd})"), ("llave", f"Ventas ({v_cd})")]
    tel_html = "".join(f'<li>{icono(ic)}<span>{e(t)}</span>{icono("derecha")}</li>' for ic, t in tel_filas)
    _hoy = datetime.date.today()
    cal_mes = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"][_hoy.month - 1]
    _pri = _hoy.replace(day=1); _vacias = _pri.weekday()
    _dias = ((_pri.replace(year=_pri.year + 1, month=1) if _pri.month == 12 else _pri.replace(month=_pri.month + 1)) - _pri).days
    _marca = min(_hoy.day + 2, _dias)
    cal_celdas = "<i></i>" * _vacias + "".join(f'<i class="ok">{icono("check")}</i>' if d == _marca else "<i></i>" for d in range(1, _dias + 1))

    cf_top = sorted([c for c in conjuntos if c["inmuebles"]], key=lambda c: -len(c["inmuebles"]))[:3]
    cf_zona = (cf_top[0].get("barrio") or cf_top[0]["corto"]) if cf_top else "Tu zona"
    def cf_fila(c):
        f = (c.get("fotos_ok") or [None])[0]
        foto = f'<img src="{f["src_s"]}" alt="" loading="lazy" width="120" height="90">' if f else ph_foto("edificio")
        k = len(c["inmuebles"])
        return f'<li><a href="{c["url"]}"><span class="cf-f">{foto}</span><span><b>{e(c["corto"])}</b><small>{k} inmueble{"s" if k != 1 else ""} disponible{"s" if k != 1 else ""}</small></span>{icono("derecha")}</a></li>'
    cf_conj = "".join(cf_fila(c) for c in cf_top)
    cand = [(c, i) for c, i in todos_inm if i.get("precio") and foto_inm(c, i)] or [(c, i) for c, i in todos_inm if i.get("precio")] or todos_inm[:1]
    if cand:
        c0, i0 = cand[0]; f0 = foto_inm(c0, i0)
        cf_inm = (f'<a class="cf-inm" href="{i0["url"]}"><span class="cf-if">' + (f'<img src="{f0["src_s"]}" alt="" loading="lazy" width="600" height="450">' if f0 else icono("edificio"))
                  + f'<span class="badge {i0["operacion"]}">{e(cap(i0["operacion"]))}</span><i class="cf-fav">{icono("corazon")}</i></span>'
                  + f'<b class="cf-pr">{e(precio_txt(i0) or "Precio: consultar")}</b><span class="cf-t">{e(i0["tipo_txt"])}{(" · " + str(i0["m2"]) + " m²") if i0.get("m2") else ""}</span>'
                  + f'<span class="cf-l">{icono("pin")}{e(", ".join(x for x in [c0.get("barrio"), c0["ciudad"]] if x))}</span>'
                  + f'<span class="cf-d"><span>{icono("cama")}{(str(i0["habitaciones"]) + " hab") if i0.get("habitaciones") else "Hab: consultar"}</span><i></i><span>{icono("area")}{(str(i0["m2"]) + " m²") if i0.get("m2") else "m²: consultar"}</span></span></a>')
    else:
        cf_inm = ""
    zonas_pf = sorted({((c.get('barrio_slug') or c['ciudad_slug']), (c.get('barrio') or c['ciudad'])) for c in conjuntos if c['inmuebles']}, key=lambda x: x[1])
    def fila_zona(c):
        k = len(c["inmuebles"])
        f = (c.get("fotos_ok") or [None])[0]
        foto = f'<img src="{f["src_s"]}" alt="" loading="lazy" width="96" height="72">' if f else ph_foto("casa" if c.get("tipo_conjunto") == "casas" else "edificio")
        zona = c.get("barrio_slug") or c["ciudad_slug"]
        return (f'<li><button type="button" class="zr" data-conj="{c["slug"]}" data-zona="{zona}" data-zn="{e(c.get("barrio") or c["ciudad"])}" '
                f'data-ciu="{e(c["ciudad"])}" data-nom="{e(slug(" ".join([c["nombre"], c.get("barrio") or "", c.get("localidad") or "", c["ciudad"], c.get("direccion") or ""])).replace("-", " "))}" data-k="{k}" aria-pressed="false">'
                f'<span class="zr-f">{foto}</span><span class="zr-t"><b>{e(c["corto"])}</b><small>{icono("casa")}<i>{(str(k) + " disponible" + ("s" if k != 1 else "")) if k else "0 disponibles"}</i></small></span>'
                f'<span class="zr-a">{icono("derecha")}</span></button></li>')
    filas_zona = "".join(fila_zona(c) for c in sorted(conjuntos, key=lambda c: -len(c["inmuebles"])))

    top_conj = max(conjuntos, key=lambda c: len(c["inmuebles"]))
    def tarjeta_edif(c):
        n = len(c["inmuebles"]); a, v = conteo_ops(c)
        f = (c.get("fotos_ok") or [None])[0]
        foto = (f'<img src="{f["src_s"]}" alt="{e(f["alt"])}" loading="lazy" width="600" height="450">' if f
                else f'{ph_foto("casa" if c.get("tipo_conjunto") == "casas" else "edificio")}')
        lugar = ", ".join(x for x in [c.get("barrio"), c["ciudad"]] if x)
        det = " | ".join(x for x in [f"{a} Arriendo" if a else "", f"{v} Venta" if v else ""] if x) if (a and v) else "Disponible"
        num = f"{n} inmueble{'s' if n != 1 else ''}" if n else "Conectado"
        mas = f'<span class="mas-of">{icono("estrella")}Más oferta</span>' if c is top_conj and n else ""
        return (f'<article class="ed" data-ciudad="{c["ciudad_slug"]}" data-tipo="{slug(c["tipo_plural"])}" data-ar="{1 if a else 0}" data-ve="{1 if v else 0}">'
                f'<a class="ed-f" href="{c["url"]}" tabindex="-1" aria-hidden="true">{foto}{mas}</a>'
                f'<h3><a href="{c["url"]}">{e(c["nombre"])}</a></h3><p class="ed-l">{icono("pin")}{e(lugar)}</p>'
                f'<a class="ed-n" href="{c["url"]}">{icono("casa")}<span><b>{num}</b><small>{e(det if n else "0 inmuebles")}</small></span><i>{icono("derecha")}</i></a></article>')
    edif_html = "".join(tarjeta_edif(c) for c in sorted(conjuntos, key=lambda c: -len(c["inmuebles"])))
    chips_ciu = "".join(f'<button type="button" class="ec" data-f="ciudad" data-v="{s_}" aria-pressed="false">{icono("pin")}{e(n_)}</button>' for s_, n_ in cdes)
    tipos_ed = sorted({c["tipo_plural"] for c in conjuntos})
    sel_tipo = '<label class="ec es"><span class="sr">Tipo</span><select data-f="tipo"><option value="">Todos los tipos</option>' + "".join(f'<option value="{slug(t)}">{e(t)}</option>' for t in tipos_ed) + f'</select>{icono("chevron")}</label>'

    paso = lambda n, ic, t, d: f'<li class="paso"><span class="num">{n}</span>{icono(ic, "grande")}<h3>{t}</h3><p>{d}</p></li>'
    beneficio = lambda ic, t, d: f'<li>{icono(ic)}<span><b>{t}</b>{d}</span></li>'

    INVZ = invz_html()
    main = f"""<main>
<section id="buscar" class="hh" aria-labelledby="h1">
<div class="wrap">
<div class="hh-box">
<div class="hh-izq">
<h1 id="h1">Encuentra tu próximo hogar por <span>zona o</span> <span>conjunto.</span></h1>
<p class="hh-lead">Explora nuestros edificios conectados, filtra por tus preferencias y encuentra el inmueble ideal.</p>
<nav class="hh-nav" aria-label="Accesos rápidos">
<button type="button" class="hn hn-p" id="hn-buscar">{icono('pin')}<span>Buscar en el mapa</span>{icono('derecha', 'hn-fl')}</button>
<button type="button" class="hn" id="hn-eds" aria-pressed="false">{icono('edificio')}<span>Edificios conectados</span></button>
<a class="hn" href="/inmobiliaria/">{icono('casa')}<span>Propiedades</span></a>
<button type="button" class="hn" data-asb>{icono('lupa')}<span>Ayúdame a buscar</span></button>
<button type="button" class="hn" id="hn-alerta">{icono('campana')}<span>Crear alerta</span></button>
<button type="button" class="hn" id="hn-fav" aria-pressed="false">{icono('corazon')}<span>Mis favoritos</span><b class="hn-n" id="hn-favn" hidden></b></button>
</nav>
<form class="filtros" role="search">
<div class="fbar">
<div class="seg2" role="group" aria-label="Operación"><button type="button" data-op="arriendo" aria-pressed="false">{icono('casa')}Arriendo</button><button type="button" data-op="venta" aria-pressed="false">{icono('etiqueta')}Venta</button></div>
<label class="qbox">{icono('lupa')}<span class="sr">Buscar</span><input name="q" type="search" placeholder="Zona, conjunto o código" autocomplete="off"></label>
<button type="button" class="fbtn" id="fbtn" aria-expanded="false" aria-controls="fpanel"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg>Filtros<b class="fbn" id="fbn" hidden></b></button>
</div>
<div class="fpanel" id="fpanel">
<div class="sels2 uno">
<label>Tipo de inmueble<select name="tipo"><option value="">Todos</option>{opts([(k, v[0]) for k, v in TIPOS.items() if k not in ("penthouse", "lote", "apartaestudio")])}</select></label>
</div>
<fieldset class="rgo"><legend>{icono('area')}Área (m²)</legend><div><input name="m2min" inputmode="numeric" placeholder="Mínimo" aria-label="Área mínima en m²" autocomplete="off"><span aria-hidden="true">–</span><input name="m2max" inputmode="numeric" placeholder="Máximo" aria-label="Área máxima en m²" autocomplete="off"></div></fieldset>
<fieldset class="rgo"><legend>{icono('monedas')}Precio</legend><div><input name="pmin" inputmode="numeric" placeholder="$ Mínimo" aria-label="Precio mínimo" autocomplete="off" data-pesos><span aria-hidden="true">–</span><input name="pmax" inputmode="numeric" placeholder="$ Máximo" aria-label="Precio máximo" autocomplete="off" data-pesos></div></fieldset>
<button type="submit" class="btn nar bmapa">{icono('lupa')}Buscar en el mapa</button>
<p class="cerca" id="cerca" hidden role="status"></p>
<button type="button" class="ubic" id="mi-ubicacion">{icono('objetivo')}<span>Usar mi ubicación</span></button>
</div>
</form>
</div>
<div class="mapa-wrap">
{mapa}
<div class="hh-st" id="hh-st"><span class="st-i">{icono('edificio')}<span><b id="st-k">{n_inm}</b> <span id="st-kl">inmuebles disponibles</span></span></span><i class="st-sep" aria-hidden="true"></i><span class="st-i">{icono('capas')}<span><b id="st-e">{n_conj}</b> <span id="st-el">edificios en la zona</span></span></span><button type="button" class="st-al" id="st-al" data-num="{NUM_PETRA}">{icono('campana')}Crear alerta en WhatsApp</button></div>
</div>
<div class="hh-der" id="resultados">
<button type="button" class="volver" id="volver" hidden>{icono('flecha')}Volver a edificios</button>
<div class="der-tt"><h2 id="der-t">Edificios de la zona</h2><button type="button" class="pfav dfav" id="der-fav" data-s="" aria-pressed="false" aria-label="Guardar en favoritos" title="Favorito" hidden><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.5s-7.5-4.6-9.3-9.4C1.4 7.6 3.6 4 7.2 4c2 0 3.6 1.1 4.8 2.8C13.2 5.1 14.8 4 16.8 4c3.6 0 5.8 3.6 4.5 7.1-1.8 4.8-9.3 9.4-9.3 9.4z"/></svg></button></div>
<a class="der-ficha" id="der-ficha" href="#" hidden>Ver ficha del edificio{icono('flecha')}</a>
<p class="zc" id="zc" aria-live="polite">{n_conj} conjuntos conectados</p>
<div class="alz" id="alz" data-num="{NUM_PETRA}" hidden><button type="button" class="alz-b" id="alz-b" aria-expanded="false" aria-controls="alz-f"><span class="alz-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg></span><span><b>Crear alerta</b><small id="alz-s">Te avisamos cuando llegue algo nuevo</small></span>{icono('flecha', 'alz-fl')}</button>
<form class="alz-f" id="alz-f" hidden novalidate><label>Tu nombre<input name="nombre" autocomplete="given-name" required maxlength="40" placeholder="Ej. Laura"></label><label>Tu WhatsApp<input name="tel" type="tel" inputmode="tel" autocomplete="tel" required placeholder="300 123 4567"></label>
<label class="alz-ok"><input type="checkbox" name="ok" required> Autorizo a PETRA a contactarme por WhatsApp sobre esta alerta.</label><p class="alz-err" id="alz-err" role="alert" hidden></p>
<button type="submit" class="alz-go">{WA_SVG}Activar alerta por WhatsApp</button></form><p class="alz-listo" id="alz-listo" hidden></p></div>
<div class="mis"><div class="eds">{''.join(fila_ed(c) for c in sorted(conjuntos, key=lambda c: -len(c["inmuebles"])))}</div>
<script type="application/json" id="al-precios">{e(json.dumps({i["codigo"]: i.get("precio") or 0 for _, i in todos_inm}))}</script>
<div class="inm-ocultos" id="invz" hidden data-v="{INVZ[2]}">{INVZ[0]}</div>
<script>(function(){{var hecho=0,P=null;function traer(){{var z=document.getElementById('invz');return P||(P=fetch('/datos/invz.json?v='+(z&&z.dataset.v||'')).then(function(r){{return r.json()}}).catch(function(){{P=null;return []}}))}}
var poco=0;window.petraInvLlenar=function(){{if(hecho){{poco=0;return}}hecho=1;var z=document.getElementById('invz');if(!z)return;var lento=poco;poco=0;traer().then(function(D){{if(!D.length){{hecho=0;return}}var A=z.children,i=0;
 (function lote(){{var fin=lento?Math.min(i+40,A.length,D.length):Math.min(A.length,D.length);for(;i<fin;i++)if(!A[i].innerHTML)A[i].innerHTML=D[i];if(i<Math.min(A.length,D.length)){{if(poco)setTimeout(lote,16);else{{lento=0;lote()}}return}}window.petraWA&&petraWA(z);window.petraFavBind&&petraFavBind(z)}})()}})}};
function ocio(){{traer();(window.requestIdleCallback||function(f){{setTimeout(f,200)}})(function(){{poco=1;petraInvLlenar()}},{{timeout:5000}})}}if(document.readyState=='complete')setTimeout(ocio,1500);else addEventListener('load',function(){{setTimeout(ocio,1500)}})}})();</script>
<p class="sin" hidden>No encontramos inmuebles con esos filtros. {boton_wa("Hola, vi {origen} y estoy buscando un inmueble. ¿Me ayudas?", 'Cuéntanos qué buscas', '', '', '')}</p>
<p class="sin-z" hidden>Aún no hay inmuebles publicados en esta zona. Escríbenos y te avisamos apenas haya uno. <a class="btn wa" id="wa-z" target="_blank" rel="noopener" data-wa="Hola, vi {{origen}} la zona. ¿Qué tienen disponible?" data-conjunto="" data-inmueble="" data-op="" href="#">{WA_SVG}Preguntar por WhatsApp</a></p></div>
<a class="btn ver2" href="/conjuntos/" id="ver-todos"><span>Ver todos los edificios</span>{icono('flecha')}</a>
</div>
</div>
<ul class="franja2">
<li data-go="como-funciona" tabindex="0">{icono('qr')}<span><b>Conéctate por edificio</b><span>Escanea el QR del conjunto y ve toda la oferta por WhatsApp.</span></span></li>
<li data-go="como-funciona" tabindex="0">{icono('calendario')}<span><b>Agenda tu visita</b><span>En el chat, fácil y rápido.</span></span></li>
<li data-go="agentes" tabindex="0">{icono('personas')}<span><b>Te acompaña una Agente PETRA</b><span>Mamás del conjunto o cerca que te muestran el inmueble.</span></span></li>
<li data-go="propietarios" tabindex="0">{icono('casa')}<span><b>También para propietarios</b><span>Arrienda, vende o administra tu inmueble con PETRA.</span></span></li>
<li class="fb">{boton_wa("Hola PETRA, quiero publicar mi inmueble gratis (los encontré {origen}).", "Publica tu inmueble gratis en PETRA", clase="btn nar", num=NUM_PETRA).replace('<a ', '<a data-pubf ', 1)}</li>
</ul>
</div>
</section>

<section id="recientes" class="rec" aria-labelledby="rec-t" hidden data-cj="{e(json.dumps(rec_data, ensure_ascii=False))}">
<div class="wrap">
<div class="rec-h"><span class="rec-ib">{icono('historial')}</span><div><h2 id="rec-t">Búsquedas <em>recientes</em><i class="rayos" aria-hidden="true"></i></h2><p>Retoma fácilmente los conjuntos e inmuebles que estuviste explorando.</p></div></div>
<div class="rec-cin"><div class="rec-l" tabindex="0" role="region" aria-label="Conjuntos vistos recientemente"></div></div>{vrec_html()}<div class="rec-nav"><button type="button" class="rec-fl izq" aria-label="Anteriores"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><path d="M15 5l-7 7 7 7"/></svg></button><div class="rec-pb" role="slider" tabindex="0" aria-label="Avance del carrusel" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><i></i></div><div class="rec-dots" role="tablist" aria-label="Páginas de búsquedas recientes"></div><button type="button" class="rec-fl der" aria-label="Siguientes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></button></div>
</div>
</section>

<section id="verificacion" class="vp2 vp3" aria-labelledby="vp-h">
{vp_svg('vp_izq', 'vp2-dz')}{vp_svg('vp_der', 'vp2-dd')}
<div class="wrap vp2-in">
<div class="vp2-t"><span class="vp2-pill">{icono('insignia')}Tu tranquilidad es nuestra prioridad</span>
<h2 id="vp-h">Inmuebles con el respaldo de <em>PETRA</em><i class="vp3-ry" aria-hidden="true"></i></h2><i class="vp2-bar" aria-hidden="true"></i>
<p>Gestionamos, verificamos y confirmamos la información para que arriendes o compres con confianza.</p></div>
<div class="vp3-c vp3-g"><div class="vp3-sello"><svg class="vp3-se" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"><path d="M24 4l5 3.6 6.1-.3 1.9 5.8 5 3.6-1.9 5.8 1.9 5.8-5 3.6-1.9 5.8-6.1-.3L24 44l-5-3.6-6.1.3-1.9-5.8-5-3.6 1.9-5.8-1.9-5.8 5-3.6 1.9-5.8 6.1.3z"/><path d="M16.5 24.5l5 5 10-10"/></svg><span><small>Gestionados</small><b>PETRA</b></span></div><i class="vp3-ry vp3-ry2" aria-hidden="true"></i>
<ul class="vp3-l">
<li><span class="ic">{icono('escudo')}</span><span><b>Inmueble verificado</b>Revisamos la información antes de publicarlo.</span></li>
<li><span class="ic">{icono('camara')}</span><span><b>Fotografías reales</b>Imágenes auténticas del inmueble, sin retoques.</span></li>
<li><span class="ic"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="7.5" r="4.5"/><path d="M4 21v-1.5A5.5 5.5 0 0 1 9.5 14h5a5.5 5.5 0 0 1 5.5 5.5V21z"/><path d="M12 14.5l-1.3 2 1.3 3.5 1.3-3.5z" fill="currentColor"/></svg></span><span><b>Agente responsable</b>Un Agente PETRA te acompaña en todo el proceso.</span></li>
</ul><i class="vp3-ola" aria-hidden="true"></i></div>
<div class="vp3-c vp3-v"><div class="vp3-sello"><svg class="vp3-se" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"><path d="M24 4l5 3.6 6.1-.3 1.9 5.8 5 3.6-1.9 5.8 1.9 5.8-5 3.6-1.9 5.8-6.1-.3L24 44l-5-3.6-6.1.3-1.9-5.8-5-3.6 1.9-5.8-1.9-5.8 5-3.6 1.9-5.8 6.1.3z"/><path d="M16.5 24.5l5 5 10-10"/></svg><span><small>Verificados</small><b>PETRA</b></span></div><i class="vp3-ry vp3-ry3" aria-hidden="true"></i>
<span class="vp3-cal"><svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="9" width="36" height="33" rx="6"/><path d="M6 19h36M16 5v8M32 5v8M17 30l5 5 9-10"/></svg></span>
<h3>Disponibilidad <em>confirmada</em></h3>
<p>Confirmamos con el propietario que el inmueble sigue disponible.</p><i class="vp3-ola" aria-hidden="true"></i></div>
</div>
<div class="wrap"><ul class="vp3-b">
<li><span class="ic">{icono('casa')}</span><span><b>Información confiable</b>Datos verificados.</span></li>
<li><span class="ic"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M13.5 2L5 13.5h6L9.5 22 19 9.5h-6z"/></svg></span><span><b>Proceso ágil</b>Sin complicaciones.</span></li>
<li><span class="ic">{icono('manos')}</span><span><b>Acompañamiento real</b>De principio a fin.</span></li>
<li><span class="ic">{icono('estrella')}</span><span><b>Más seguridad</b>En tu inversión o arriendo.</span></li>
</ul></div>
</section>

<section id="ofertas" class="of" aria-labelledby="of-t">
<div class="wrap">
<div class="rec-h"><span class="rec-ib"><svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="9" width="36" height="33" rx="7"/><path d="M6 19h36M16 5v8M32 5v8M18 30l4.5 4.5L31 26"/></svg></span><div><h2 id="of-t">Ofertas para este <em>fin de semana</em><i class="rayos" aria-hidden="true"></i></h2>
<p class="of-sub">Aprovecha propiedades destacadas en PETRA.</p></div>
<div class="of-fs" role="group" aria-label="Filtrar ofertas"><button type="button" class="of-f" data-op="venta" aria-pressed="false">{icono('casa')}Venta</button><button type="button" class="of-f" data-op="arriendo" aria-pressed="false"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.6 18.4v2.4a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.2a1 1 0 0 0 .7-.3l.8-.8a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r="1.2" fill="currentColor"/></svg>Arriendo</button></div></div>
<div class="of-cin"><button type="button" class="of-fl izq" aria-label="Ofertas anteriores"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg></button>
<div class="of-l">{ofertas_html}</div>
<button type="button" class="of-fl der" aria-label="Ofertas siguientes"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></button></div>
<div class="of-dots" role="tablist" aria-label="Páginas de ofertas"></div>
<div class="of-ban"><span class="of-ban-ic"><svg viewBox="0 0 24 24"><path d="M13.5 2L5 13.5h6L9.5 22 19 9.5h-6z" fill="currentColor"/></svg></span><b>¡Nuevas oportunidades cada semana!</b><span class="of-ban-t">Explora más inmuebles y encuentra el que se adapta a ti.</span><a class="of-ban-b" href="/inmobiliaria/">Ver todas las ofertas<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a></div>
</div>
</section>



<section id="como-funciona" class="k-sec cf2" aria-labelledby="cf-t">
<div class="wrap"><div class="cf2-g">
<div class="cf2-tx">
<i class="cf2-ry cf2-ry1" aria-hidden="true"></i>
<p class="cf2-pill">¿Cómo funciona PETRA?</p>
<h2 id="cf-t">Así de fácil encuentras tu <em>próximo hogar</em><i class="cf2-ry cf2-ry2" aria-hidden="true"></i></h2>
<p class="cf2-p">Encuentra, agenda y conoce tu próximo hogar de manera simple, rápida y con el acompañamiento de un Agente PETRA.</p>
<a class="cf2-btn" href="{wa_href("Hola PETRA, quiero descubrir inmuebles por WhatsApp", NUM_PETRA)}" target="_blank" rel="noopener" data-wa="Hola PETRA, vi {{origen}} y quiero descubrir inmuebles por WhatsApp" data-conjunto="" data-inmueble="" data-op="" data-num="{NUM_PETRA}"><span class="wa-i">{WA_SVG}</span><span>Descubre inmuebles<br>por WhatsApp</span><svg class="fl" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></a>
<i class="cf2-ry cf2-ry3" aria-hidden="true"></i>
</div>
<ol class="cf2-l">
<li><span class="cf2-n">01</span><span class="cf2-ic"><svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 16V10a4 4 0 0 1 4-4h6M32 6h6a4 4 0 0 1 4 4v6M42 32v6a4 4 0 0 1-4 4h-6M16 42h-6a4 4 0 0 1-4-4v-6M13 24h22"/></svg></span><h3>Escanea el QR de tu edificio</h3><p>En la portería o cartelera del conjunto.</p><div class="cf2-v cf2-foto"><img src="/img/qr.webp" alt="Aviso de PETRA con el código QR en la portería de un edificio" loading="lazy" width="1000" height="1087"></div></li>
<li><span class="cf2-n">02</span><span class="cf2-ic cf2-wa">{WA_SVG}</span><h3>Recibe la oferta por WhatsApp</h3><p>Opciones reales y verificadas.</p><i class="cf2-ry cf2-ry4" aria-hidden="true"></i><div class="cf2-v cf2-tel"><div class="cf2-tel-in"><div class="cf2-tel-h"><span class="av">{WA_SVG}</span><span><b>PETRA</b><small>Ofertas inmobiliarias <em>{icono('check')}</em></small></span></div><ul>{tel_html}</ul></div></div></li>
<li><span class="cf2-n">03</span><span class="cf2-ic"><svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="9" width="36" height="33" rx="6"/><path d="M6 19h36M16 5v8M32 5v8"/><g fill="currentColor" stroke="none"><rect x="12" y="24" width="6" height="5" rx="1"/><rect x="21" y="24" width="6" height="5" rx="1"/><rect x="30" y="24" width="6" height="5" rx="1"/><rect x="12" y="32" width="6" height="5" rx="1"/><rect x="21" y="32" width="6" height="5" rx="1"/><rect x="30" y="32" width="6" height="5" rx="1"/></g></svg></span><h3>Agenda tu visita</h3><p>Elige la fecha y hora que mejor te convenga.</p><div class="cf2-v cf2-cal"><div class="cf2-cal-in"><i class="an a1"></i><i class="an a2"></i><div class="cf2-cal-h">Selecciona una fecha</div><div class="cf2-cal-m"><span>‹</span><b>{cal_mes}</b><span>›</span></div><div class="cf2-cal-d"><span>L</span><span>M</span><span>M</span><span>J</span><span>V</span><span>S</span><span>D</span></div><div class="cf2-cal-g">{cal_celdas}</div></div></div></li>
<li><span class="cf2-n">04</span><span class="cf2-ic"><svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><circle cx="24" cy="15" r="9"/><path d="M7 43v-3a11 11 0 0 1 11-11h12a11 11 0 0 1 11 11v3z"/><path d="M24 30l-2.5 4 2.5 7 2.5-7z" fill="currentColor"/></svg></span><h3>Conoce el inmueble con un Agente PETRA</h3><p>Un miembro del equipo te acompaña en todo el proceso, de principio a fin.</p><div class="cf2-v cf2-foto cf2-ag"><img src="/img/agente_visita.webp" alt="Agente PETRA mostrando un apartamento" loading="lazy" width="900" height="885"></div></li>
</ol>
</div>
<p class="cf2-pie"><i></i>{icono('casa')}<span>De tu edificio a tu próximo hogar, <em>en 4 pasos.</em></span><i class="cf2-ry cf2-ry5" aria-hidden="true"></i><i></i></p>
</div>
</section>

<section id="propietarios" class="k-sec pp4" aria-labelledby="pp-t">
<div class="pp4-izq">
<div class="pp4-tx"><span class="pp4-ib">{icono('casa')}</span><i class="pp4-ry" aria-hidden="true"></i>
<h2 id="pp-t">¿Tienes un inmueble <em>en el conjunto?</em></h2>
<p>Arriéndalo, véndelo o déjanos la administración con PETRA. Conectamos tu inmueble con personas que realmente quieren vivir en tu edificio.</p>
<a class="pp4-btn" data-pubf href="{wa_href("Hola PETRA, quiero publicar mi inmueble", NUM_PETRA)}" target="_blank" rel="noopener" data-wa="Hola PETRA, quiero publicar mi inmueble" data-conjunto="" data-inmueble="" data-op="" data-num="{NUM_PETRA}">{icono('edificio')}<span>Publica tu inmueble<br>con PETRA</span><svg class="fl" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a></div>
<div class="pp4-foto"><img src="/img/agente_lobby.webp" alt="Agente PETRA en la portería de un edificio" loading="lazy" width="900" height="761"></div>
</div>
<div class="pp4-der">
<div class="pp4-card"><h3 class="pp4-pill">¿Por qué con PETRA?</h3>
<ul class="pp4-por">
<li><span class="ic">{icono('objetivo')}</span><span><b>Más interesados reales</b>En tu mismo edificio.</span></li>
<li><span class="ic">{WA_SVG}</span><span><b>Todo en un solo canal</b>Gestión por WhatsApp, sin apps adicionales.</span></li>
<li><span class="ic">{icono('personas')}</span><span><b>Acompañamiento personalizado</b>Te guiamos de principio a fin.</span></li>
<li><span class="ic">{icono('edificio')}</span><span><b>Conocemos el conjunto</b>Su administración, normas y comunidad.</span></li>
</ul></div>
<h3 class="pp4-pill pp4-pt">Nuestras tarifas</h3>
<ul class="pp4-tar">
<li><b><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.6 18.4v2.4a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.2a1 1 0 0 0 .7-.3l.8-.8a6.5 6.5 0 1 0-4-4z"/><circle cx="16.5" cy="7.5" r="1.2" fill="currentColor"/></svg>Arriendo</b><span>Comisión de un (1) canon.</span></li>
<li><b><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>Administración</b><span>8 % mensual.</span></li>
<li><b>{icono('etiqueta')}Venta</b><span>3 % del valor de venta.</span></li>
</ul>
<div class="pp4-fin"><span class="fi">{icono('tarjeta')}<span>Financiación<br>con aliados</span></span><a href="{wa_href("Hola PETRA, quiero conversar sobre mi inmueble", NUM_PETRA)}" target="_blank" rel="noopener" data-wa="Hola PETRA, quiero conversar sobre mi inmueble" data-conjunto="" data-inmueble="" data-op="" data-num="{NUM_PETRA}"><span class="wa-i">{WA_SVG}</span><span>Conversemos por WhatsApp<br>sobre tu inmueble</span><svg class="fl" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a></div>
</div>
</section>

<section id="agentes" class="k-sec ag4" aria-labelledby="ag-t">
<div class="wrap ag4-in">
<div class="ag4-f"><img src="/img/madre.webp" alt="Agente PETRA trabajando desde casa" loading="lazy" width="859" height="1279"><i class="ag4-ry" aria-hidden="true"></i></div>
<div class="ag4-tx">
<span class="ag4-pill">{icono('personas')}Programa de Agentes PETRA</span>
<h2 id="ag-t">Conviértete en <em>Agente PETRA</em></h2>
<p>Crece profesionalmente, genera ingresos reales y haz parte de una red que transforma la experiencia inmobiliaria.</p>
<ul class="ag4-l">
<li>{icono('monedas')}<span><b>Ingresos</b> reales por tus visitas.</span></li>
<li>{icono('calendario')}<span><b>Horario flexible,</b> ideal para tu ritmo.</span></li>
<li>{icono('manos')}<span><b>Capacitación</b> y acompañamiento continuo.</span></li>
<li>{icono('estrella')}<span><b>Haz parte</b> de una red de agentes con PETRA.</span></li>
</ul>
<a class="ag4-btn" href="{wa_href("Hola, quiero saber más sobre ser Agente PETRA", NUM_AGENTES)}" target="_blank" rel="noopener" data-wa="Hola, quiero saber más sobre ser Agente PETRA" data-conjunto="" data-inmueble="" data-op="" data-num="{NUM_AGENTES}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="4"/><path d="M2 21v-1a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v1M19 7v6M16 10h6"/></svg><span>Quiero ser Agente PETRA</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a>
</div>
</div>
</section>
{COD_HTML}
{SIGUE_HTML}
{FAQ_HTML}
</main>
<script>{JS_LANDING}</script>
{('<link rel="stylesheet" href="/vendor/leaflet-1.9.4/leaflet.css" media="print" data-m="all" onload="this.media=this.dataset.m"><script defer src="/vendor/leaflet-1.9.4/leaflet.js" onload="petraMapa()"></script>') if con_coord else ''}"""
    doc = documento("/", titulo, desc, main, [web_ld, agente, FAQ_LD], tipo_pagina="inicio", css_extra=f"<style>{CSS_HH2}</style><style>{CSS_LANDING}</style>",
                    head_extra='<meta name="facebook-domain-verification" content="h9w46ps079fdd50sn5f9nvfk4jfwzq">')
    assert doc.count("<h1") == 1, "la landing debe tener un solo H1"
    escribir("index.html", doc)
    PAGINAS.insert(0, ("/", titulo, desc))


CSS_LANDING = """

.ico{width:1.2em;height:1.2em;flex:none}
.ico.grande{width:38px;height:38px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.eyebrow{display:inline-flex;align-items:center;gap:6px;font-size:14px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--naranja2);margin:0 0 10px}
h2 span,h1 span{color:var(--naranja)}
.osc h2 span{color:var(--menta)}
main>section{padding:72px 0}
.sec-lead{font-size:19px;color:var(--muted);max-width:640px;margin:0 0 28px}
.ancho{width:100%}
/* inicio */
.hh{background:var(--bg);padding:16px 0 10px;color:var(--ink)}
.hh .wrap{max-width:1600px}
.hh-box{display:grid;grid-template-columns:minmax(0,1fr);background:#fff;border-radius:26px;overflow:hidden;box-shadow:0 14px 40px rgba(0,21,16,.12)}
@media (min-width:1080px){.hh-box{grid-template-columns:minmax(300px,360px) minmax(0,1fr) minmax(300px,360px);height:min(800px,calc(100vh - 90px));min-height:700px}}
@media (min-width:1080px){.hh-izq{overflow-y:auto;scrollbar-width:thin;gap:11px}.hh-izq .rgo input,.hh-izq .sels2 select{min-height:42px}}
.hh-izq{padding:24px;display:flex;flex-direction:column;gap:14px;min-height:0}
.hh-izq h1{font-size:clamp(30px,2.5vw,40px);line-height:1.08;margin:0}
.hh-izq h1 span{color:var(--naranja)}
.hh-lead{color:var(--ink);margin:0;font-size:16.5px;line-height:1.45}
.filtros{display:flex;flex-direction:column;gap:14px}
.qbox{display:flex;align-items:center;gap:10px;border:2px solid #0F5C45;border-radius:16px;padding:0 14px;min-height:54px}
.qbox .ico{width:22px;height:22px;flex:none}
.qbox input{flex:1;min-width:0;border:0;outline:0;font:inherit;font-size:16px;background:transparent;padding:12px 0;color:var(--ink)}
.seg2{display:grid;grid-template-columns:1fr 1fr;background:#F1F5F3;border-radius:16px;padding:4px;gap:4px}
.seg2 button{font:inherit;font-weight:700;font-size:16px;display:flex;align-items:center;justify-content:center;gap:8px;border:0;background:transparent;border-radius:12px;min-height:48px;cursor:pointer;color:var(--ink)}
.seg2 .ico{width:22px;height:22px}
.seg2 button[aria-pressed=true]{background:var(--bosque);color:#fff}
.sels2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.sels2 label{display:flex;flex-direction:column;gap:6px;font-size:14px;font-weight:600}
.sels2 select{font:inherit;font-size:15px;border:1px solid var(--line);border-radius:12px;min-height:46px;padding:0 12px;background:#fff;color:var(--ink);width:100%}
.hh-izq .btn.nar{min-height:56px;font-size:18px;border-radius:14px;width:100%}
.hh-izq .btn.nar .ico{width:22px;height:22px}
.ubic{font:inherit;font-weight:600;font-size:16px;display:flex;align-items:center;justify-content:center;gap:8px;border:0;background:transparent;color:var(--ink);cursor:pointer;min-height:40px}
.ubic .ico{width:22px;height:22px}
.mapa-wrap{position:relative;min-height:480px;background:#E8F0E4}
.mapa-home{position:absolute;inset:0;z-index:1;background:#E8F0E4}
.capas2{position:absolute;top:16px;left:16px;z-index:500;display:flex;gap:4px;background:#fff;border-radius:16px;padding:4px;box-shadow:var(--shadow)}
.capas2 button{font:inherit;font-weight:600;font-size:15px;display:flex;align-items:center;gap:8px;border:0;background:transparent;border-radius:12px;min-height:40px;padding:0 14px;cursor:pointer;color:var(--ink)}
.capas2 .ico{width:18px;height:18px}
.capas2 button[aria-pressed=true]{background:var(--bosque);color:#fff}
.leyenda2{position:absolute;top:16px;right:16px;z-index:500;background:#fff;border-radius:18px;padding:10px 14px;box-shadow:var(--shadow);list-style:none;margin:0;display:grid;gap:8px;font-size:13.5px;line-height:1.2}
.leyenda2 li{display:flex;align-items:center;gap:10px}
.leyenda2 i{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:#1E8F5F;color:#fff;flex:none}
.leyenda2 i.n{background:var(--naranja)}
.leyenda2 i .ico{width:16px;height:16px}
@media (max-width:640px){.leyenda2{display:none}}
.leaflet-bottom.leaflet-left .leaflet-control-zoom{margin:0 0 16px 16px;border:0;border-radius:14px;overflow:hidden;box-shadow:var(--shadow)}
.leaflet-control-zoom a{width:40px!important;height:40px!important;line-height:40px!important;font-size:22px!important}
.leaflet-control-scale{margin:0 16px 16px 0!important}
.leaflet-control-scale-line{background:#fff;border:0;border-bottom:2px solid var(--ink);border-radius:10px;padding:4px 10px;font:600 14px Inter,sans-serif;box-shadow:var(--shadow)}
.pin{background:none;border:0}
.pin .pn{position:absolute;left:0;top:0;width:44px;height:44px;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:#1E8F5F;border:3px solid #fff;box-shadow:0 6px 14px rgba(0,21,16,.35);display:grid;place-items:center}
.pin .pn svg{transform:rotate(45deg);width:22px;height:22px;color:#fff}
.pin.sel .pn{background:var(--naranja)}
.pin .pl{display:none;position:absolute;left:38px;top:-12px;background:#fff;border-radius:12px;padding:6px 12px 7px 14px;box-shadow:0 6px 16px rgba(0,21,16,.2);white-space:nowrap;pointer-events:none}
.pin .pl b{display:block;font-size:14.5px;color:var(--ink);line-height:1.15}
.pin .pl small{display:inline-block;margin-top:3px;font-weight:700;font-size:12.5px;border-radius:999px;padding:1px 9px;background:#FDE3D5;color:#D9692F}
.pin .pl small.ok{background:var(--menta);color:var(--bosque)}
.pin:hover .pl{display:block}
.pin.vacio{opacity:.35;filter:grayscale(1)}
.pin:hover,.pin.sel{z-index:1000!important}
.pin.favr .pn{background:#E0262B!important;border-color:#fff!important;animation:none!important}
.pin.favr .pn svg{color:#fff!important}
.pin.favr{z-index:900!important}
.pin.favg:not(.sel) .pn{background:#5CC99A!important;animation:none!important;border-color:#fff!important}
.pin.favg .pn svg{color:#fff!important}
.pin.visto:not(.sel):not(.favr) .pn{background:#5CC99A!important;animation:none}
.pin.visto:not(.sel):not(.favr):hover .pn{background:#3FB283!important}
.yo{width:18px;height:18px;border-radius:50%;background:#2E7CF6;border:3px solid #fff;box-shadow:0 0 0 6px rgba(46,124,246,.25)}
.pop .leaflet-popup-content-wrapper{border-radius:22px;padding:8px;overflow:hidden}
.pop .leaflet-popup-content{margin:0;width:290px!important;font:inherit;font-size:15px}
.pop .ph{height:150px;border-radius:16px;overflow:hidden;background:linear-gradient(135deg,var(--bosque2),#14523F);display:grid;place-items:center;color:var(--menta)}
.pop .ph img{width:100%;height:150px;object-fit:cover}
.pop .leaflet-popup-content{position:relative}
.pfav{position:absolute;top:10px;left:10px;z-index:3;width:40px;height:40px;border-radius:50%;border:0;background:#fff;display:grid;place-items:center;cursor:pointer;box-shadow:0 4px 12px rgba(0,21,16,.25);color:var(--ink);transition:transform .25s cubic-bezier(.34,1.56,.64,1)}
.pfav svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.9}
.pfav:hover{transform:scale(1.15);color:var(--naranja)}
.pfav[aria-pressed=true]{color:var(--naranja)}.pfav[aria-pressed=true] svg{fill:var(--naranja)}
.pfav.pop{animation:petra-latido .5s ease}
.der-tt{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.der-tt h2{min-width:0}
.pfav.dfav{position:static;flex:none;margin-top:2px;width:42px;height:42px;border:1.5px solid var(--line);box-shadow:0 4px 12px rgba(0,21,16,.1)}
.pfav.dfav[hidden]{display:none}
.pop .ph .ico{width:54px;height:54px;opacity:.6}
.pop .pc{padding:12px 8px 6px}
.pop h3{margin:0 0 6px;font-size:22px;line-height:1.15}
.pop h3 a{color:inherit;text-decoration:none}.pop h3 a:hover{color:#1E8F5F;text-decoration:underline}.pop a.ph{display:grid}
.pop p{margin:4px 0;color:var(--ink);font-size:14.5px;display:flex;gap:8px;align-items:center}
.pop p .ico{width:18px;height:18px;color:#0F5C45;flex:none}
.pop .bts{display:grid;grid-template-columns:1fr 1.1fr;gap:8px;margin-top:12px}
.pop .btn{min-height:46px;padding:6px 10px;font-size:13.5px;line-height:1.15;text-align:center;border-radius:12px}
.pop .btn.wa{color:#fff!important;background:#1E8F5F;border-color:#1E8F5F}
.pop .btn.wa svg{fill:#fff}
.pop .bts{grid-template-columns:1fr}.pop .btn.al{display:flex;align-items:center;justify-content:center;text-align:left;gap:10px;min-height:50px;padding:8px 16px}.pop .btn.al svg{fill:none;stroke:#fff;width:20px;height:20px;flex:none;animation:pop-bell 2.4s ease-in-out infinite;transform-origin:50% 10%}@keyframes pop-bell{0%,70%,100%{transform:rotate(0)}75%{transform:rotate(14deg)}85%{transform:rotate(-12deg)}93%{transform:rotate(6deg)}}@media (prefers-reduced-motion:reduce){.pop .btn.al svg{animation:none}}
.pop .ver{background:var(--menta2);border-color:var(--menta2);color:var(--bosque)}
/* popup v2 */
.leaflet-popup.pop .leaflet-popup-content-wrapper{border-radius:26px;padding:0;box-shadow:0 24px 60px rgba(0,21,16,.28),0 2px 6px rgba(0,21,16,.08)}
.leaflet-popup.pop .leaflet-popup-content{width:300px!important}
.leaflet-popup.pop .leaflet-popup-tip{box-shadow:none}
.leaflet-popup.pop a.leaflet-popup-close-button{top:12px!important;right:12px!important;width:36px!important;height:36px!important;border-radius:50%;background:rgba(0,21,16,.55)!important;backdrop-filter:blur(6px);color:#fff!important;font:400 22px/34px system-ui!important;text-align:center;z-index:4;transition:background .2s,transform .2s}
.leaflet-popup.pop a.leaflet-popup-close-button:hover{background:rgba(0,21,16,.85)!important;transform:rotate(90deg)}
.pop .ph{position:relative;height:168px;border-radius:26px 26px 0 0}
.pop .ph img{height:168px;transition:transform .6s cubic-bezier(.2,.8,.2,1)}.pop .ph:hover img{transform:scale(1.06)}
.pop .ph::after{content:"";position:absolute;inset:auto 0 0 0;height:60%;background:linear-gradient(transparent,rgba(0,21,16,.55));pointer-events:none}
.pop .pp-ph{position:absolute;inset:0;display:grid;place-items:center;background:radial-gradient(circle at 30% 20%,#1F7A5A 0,transparent 55%),radial-gradient(circle at 85% 90%,#0B3B2D 0,transparent 60%),linear-gradient(135deg,#0E4A38,#082E23)}
.pop .pp-ph::before{content:"";position:absolute;inset:0;background-image:radial-gradient(rgba(176,245,214,.16) 1.2px,transparent 1.3px);background-size:16px 16px}
.pop .pp-ph svg{position:relative;width:46px;height:46px;padding:20px;border-radius:24px;background:rgba(176,245,214,.12);border:1.5px solid rgba(176,245,214,.35);color:var(--menta);box-sizing:content-box}
.pop .pp-v{position:absolute;left:12px;bottom:12px;z-index:2;display:inline-flex;align-items:center;gap:6px;padding:5px 11px 5px 8px;border-radius:999px;background:var(--bosque);border:1.5px solid var(--menta);color:#fff;font-weight:700;font-size:12.5px}
.pop .pp-v svg{width:16px;height:16px;color:var(--menta)}
.pop .pfav{top:12px;left:12px;width:38px;height:38px}
.pop .pc{padding:14px 18px 18px}
.pop h3{font-size:21px;margin:0 0 4px;letter-spacing:-.01em}
.pop p.pp-l{margin:0 0 10px;color:var(--muted);font-size:14px}.pop p.pp-l .ico{width:16px;height:16px;color:var(--naranja)}
.pp-cs{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 14px}
.pp-c{display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;font-size:13px;font-weight:700;background:#E6FBF2;color:#0F5C45}
.pp-c svg{width:15px;height:15px}
.pp-c.ve{background:#FDE9DD;color:#C25A22}
.pp-c.q{background:#F1F3F2;color:var(--ink);font-weight:600}
.pop .bts{gap:8px;margin:0}
.pop .btn.ver{display:flex;align-items:center;justify-content:center;gap:10px;min-height:48px;border-radius:14px;background:var(--bosque);border-color:var(--bosque);color:#fff;font-size:15px;font-weight:700;transition:transform .2s,box-shadow .2s,background .2s}
.pop .btn.ver b{min-width:26px;height:26px;padding:0 7px;border-radius:999px;background:var(--menta);color:var(--bosque);display:grid;place-items:center;font-size:13px;box-sizing:border-box}
.pop .btn.ver svg{width:18px;height:18px;transition:transform .25s}
.pop .btn.ver:hover{background:#0F5C45;transform:translateY(-2px);box-shadow:0 10px 22px rgba(0,21,16,.25)}.pop .btn.ver:hover svg{transform:translateX(4px)}
.pop .btn.wa.al{justify-content:flex-start;gap:12px;min-height:54px;padding:8px 14px;border-radius:14px;background:#FFF4EC;border:1.5px solid #FBD5BF;color:var(--ink)!important;font-size:13.5px;font-weight:600;transition:background .2s,border-color .2s,transform .2s}
.pop .btn.wa.al:hover{background:#FFE9DA;border-color:var(--naranja);transform:translateY(-2px)}
.pop .btn.wa.al i{flex:none;width:36px;height:36px;border-radius:11px;background:var(--naranja);display:grid;place-items:center;box-shadow:0 4px 10px rgba(232,124,72,.35)}
.leaflet-popup.pop .btn.wa.al{padding:9px 14px 9px 10px!important;margin:0;box-sizing:border-box;width:100%;overflow:hidden}
.leaflet-popup.pop .btn.wa.al span{flex:1;min-width:0}
.pop .btn.wa.al i svg{width:18px;height:18px;stroke:#fff;fill:none}
.leaflet-container a.leaflet-popup-close-button{top:18px!important;right:18px!important;width:36px!important;height:36px!important;background:var(--bosque)!important;border:2px solid #fff;border-radius:50%;font:700 24px/31px Inter,sans-serif!important;color:#fff!important;text-align:center;box-shadow:0 4px 12px rgba(0,0,0,.35);z-index:5}
.leaflet-container a.leaflet-popup-close-button:hover{background:var(--naranja)!important;color:#fff!important}
.hh-der{padding:22px 18px 18px;display:flex;flex-direction:column;min-height:0}
.hh-der h2{font-size:clamp(24px,2vw,30px);margin:0}
.zc{color:var(--ink);margin:2px 0 8px;font-size:15px}
.mis{flex:1 1 auto;min-height:0;overflow:auto;scrollbar-width:thin;padding-right:4px}
.btop{display:none}
.hh-izq .fh-x,.hh-izq .fh-t{display:none}
.bwrap,.fr-sheet,.pin .pk{display:none}
.hh-izq .bmapa{position:absolute!important;width:1px!important;height:1px!important;min-height:0!important;padding:0!important;margin:-1px!important;overflow:hidden!important;clip:rect(0 0 0 0)!important;border:0!important}
@media (max-width:1079px){
.top{transition:transform .28s ease}
body.hdr-oc .top{transform:translateY(-100%)}
.bwrap{display:block;background:#fff;border-radius:22px 22px 0 0;margin-top:2px;padding:14px 16px 10px;color:var(--ink)}
.bwrap .btop{margin:0;background:#F1F3F2;box-shadow:none;padding:3px 16px;border-radius:999px}
.bwrap .btop-q input{padding:10px 0}
.chips{display:flex;flex-wrap:nowrap!important;gap:8px;margin-top:10px;overflow-x:auto;scrollbar-width:none}
.chips::-webkit-scrollbar{display:none}
.chip{flex:none;display:inline-flex;align-items:center;gap:7px;height:40px;padding:0 14px;border-radius:999px;border:1.5px solid #D5DDD9;background:#fff;color:var(--ink);font:inherit;font-size:14.5px;font-weight:700;cursor:pointer;white-space:nowrap}
.chip svg{width:18px;height:18px;flex:none}
.chip-n{min-width:20px;height:20px;border-radius:999px;background:var(--naranja);color:#fff;font-size:12px;display:inline-grid;place-items:center;padding:0 5px;box-sizing:border-box}
.chip[hidden],.chip-n[hidden]{display:none}
.chip.area{flex:0 1 auto;min-width:0;background:var(--bosque);border-color:var(--bosque);color:#fff;padding-right:8px}
.chip.area span{overflow:hidden;text-overflow:ellipsis}
.chip.area i{display:grid;place-items:center;width:24px;height:24px}
.chip.area i svg{width:20px;height:20px}
.chip[aria-pressed=true]{border-color:var(--bosque);background:#E6FBF2;color:var(--bosque)}
.hh{padding:0!important}
.hh>.wrap{padding:0!important;max-width:none}
.hh-box{border-radius:0!important;box-shadow:none!important}
.hh-box>.mapa-wrap{height:calc(100svh - var(--hdr,170px) - var(--tb,78px));min-height:300px}
body:not(.vlista) .hh-box>.hh-der{display:none}
body.vlista .hh-box>.mapa-wrap{display:none}
.hh-box>.hh-der{padding:16px}
.mapa-wrap .leaflet-control-scale{display:none}
.mapa-wrap .leaflet-control-zoom{display:none!important}
.leaflet-top.leaflet-right{margin-top:4px}
.leaflet-right .leaflet-control-zoom{border:0!important;border-radius:14px;overflow:hidden;box-shadow:0 6px 16px rgba(0,21,16,.22);margin:10px 12px 0 0}
.loc-b{display:grid;place-items:center;width:44px;height:44px;border-radius:50%;border:0;background:#fff;color:var(--bosque);box-shadow:0 6px 16px rgba(0,21,16,.22);cursor:pointer;margin:12px 10px 0 0!important}
.loc-b svg{width:22px;height:22px}
.loc-b.cargando svg{animation:loc-g 1s linear infinite;color:#2E7CF6}
@keyframes loc-g{to{transform:rotate(360deg)}}
.aviso-m{position:absolute;left:50%;top:14px;z-index:1100;transform:translate(-50%,-8px);max-width:calc(100% - 120px);background:var(--bosque);color:#fff;font-size:13.5px;font-weight:600;line-height:1.3;padding:9px 14px;border-radius:14px;box-shadow:0 8px 20px rgba(0,21,16,.3);opacity:0;pointer-events:none;transition:opacity .25s,transform .25s;text-align:center}
.aviso-m.on{opacity:1;transform:translate(-50%,0)}
.fr-sheet:not([hidden]){display:block;position:absolute;left:0;right:0;bottom:0;z-index:1000;background:rgba(255,255,255,.42)!important;-webkit-backdrop-filter:blur(6px) saturate(1.3);backdrop-filter:blur(6px) saturate(1.3);border-top:1px solid rgba(255,255,255,.6);border-radius:22px 22px 0 0;box-shadow:0 -10px 30px rgba(0,21,16,.25);padding:8px 0 calc(12px + env(safe-area-inset-bottom));animation:fh-sube .28s cubic-bezier(.2,.8,.2,1)}
.fs-hd{width:44px;height:5px;border-radius:3px;background:#D5DDD9;margin:0 auto 4px}
.fs-h{display:flex;align-items:center;justify-content:space-between;padding:2px 16px 8px}
.fs-n{font-weight:800;font-size:15px;color:var(--ink)}
.fs-x{width:34px;height:34px;border-radius:50%;border:0;background:#F1F3F2;color:var(--ink);font-size:22px;line-height:1;cursor:pointer;display:grid;place-items:center}
.fs-tr{display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;padding:2px 16px 4px;scroll-padding-left:16px;scrollbar-width:none;-webkit-overflow-scrolling:touch}
.fs-tr::-webkit-scrollbar{display:none}
.fs-c{flex:0 0 calc(100% - 36px);max-width:460px;scroll-snap-align:start;display:grid;grid-template-columns:40% minmax(0,1fr);gap:12px;padding:0;background:#fff;position:relative;box-sizing:border-box}
.fs-f{position:relative;display:block;border-radius:14px;overflow:hidden;height:100%;min-height:140px;background:linear-gradient(135deg,var(--bosque2),#14523F);color:var(--menta)}
.fs-f img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;display:block}
.fs-f .ico{position:absolute;inset:0;margin:auto;width:42px;height:42px;opacity:.6}
.fs-b{position:absolute;top:8px;left:8px;padding:3px 10px;border-radius:8px;font-size:13px;font-weight:700;background:#fff;color:var(--bosque)}
.fs-b.venta{background:#F26A21;color:#fff}
.fs-b.arriendo{background:#0F5C45;color:#fff}
.fs-fav{position:absolute;left:calc(40% - 42px);top:8px;width:34px;height:34px;border-radius:50%;border:0;background:#fff;display:grid;place-items:center;padding:0;cursor:pointer;box-shadow:0 3px 8px rgba(0,21,16,.2);color:var(--ink)}
.fs-fav svg,.fs-fav .ico{width:18px;height:18px}
.fs-fav[aria-pressed=true]{color:#E0262B}
.fs-fav[aria-pressed=true] svg,.fs-fav[aria-pressed=true] .ico{fill:#E0262B}
.fs-i{display:flex;flex-direction:column;min-width:0;gap:4px;padding:2px 0}
.fs-p{margin:0;font-weight:800;font-size:19px;color:var(--ink);line-height:1.15}
.fs-p.sin{font-size:15px;color:var(--muted)}
.fs-t{margin:0;font-size:14.5px;line-height:1.3;font-weight:400;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.fs-t a{text-decoration:none;color:#3A4440}
.fs-d{display:flex;flex-wrap:wrap;gap:4px 12px;margin:2px 0 0;font-size:13px;color:var(--ink)}
.fs-d span{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.fs-d svg{width:17px;height:17px;color:#3A4440}
.fs-ac{display:flex;gap:6px;margin-top:auto;padding-top:8px}
.fs-ac .fs-ct{flex:1;min-width:0;display:flex;align-items:center;justify-content:center;gap:7px;height:38px;padding:0 6px;border-radius:10px;background:#0F5C45;color:#fff;font-weight:700;font-size:13.5px;white-space:nowrap;overflow:hidden;text-decoration:none}
.fs-ac .fs-ct svg{width:18px;height:18px;flex:none;fill:none}
.fs-ac .fs-ic{flex:none;width:38px;height:38px;border-radius:10px;border:1.5px solid #D5DDD9;display:grid;place-items:center;color:#0F5C45;background:#fff;text-decoration:none;padding:0}
.fs-ac .fs-ic svg{width:20px;height:20px}
.fs-ac .fs-ic.wa svg{fill:#1E8F5F}
.fs-c{background:transparent!important}
.fr-sheet .fs-i{text-shadow:0 0 6px rgba(255,255,255,.9)}
.fr-sheet .fs-ac{text-shadow:none}
.fs-x{background:rgba(255,255,255,.6)!important;border-radius:50%}
.fs-en{margin:0;font-size:16px;line-height:1.2;font-weight:800;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.fs-en a{color:var(--ink);text-decoration:none}
.fs-el{margin:0;font-size:13px;color:#3A4440;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fs-ek{margin:2px 0 0;font-size:13px;color:var(--ink)}
.fs-ek b{font-weight:800;color:#0F5C45}
.fs-e{cursor:pointer}
.fs-e .fs-f .vsel{display:none}
.fs-i .fs-en{padding:0!important;margin:0!important;text-indent:0}
.fs-i .fs-en:before,.fs-i .fs-en:after{display:none!important}
.fs-e .fs-f>svg,.fs-e .fs-f>.ico{position:absolute;inset:0;margin:auto;width:42px;height:42px;opacity:.6;color:var(--menta)}
.fs-ac button.fs-ct{border:0;font:inherit;font-weight:700;font-size:13.5px;cursor:pointer}
.fs-n{font-weight:500!important}
.fr-sheet:not([hidden]){padding:4px 0 calc(8px + env(safe-area-inset-bottom))!important}
.fs-hd{margin:2px auto 2px!important;cursor:pointer}
.fs-h{padding:0 14px 6px!important;cursor:pointer}
.fs-n{font-size:14px!important}
.fs-x{width:30px!important;height:30px!important;font-size:22px!important}
.fs-tr{padding:0 14px 2px!important}
.fs-c{grid-template-columns:34% minmax(0,1fr)!important;gap:10px!important}
.fs-f{min-height:112px!important;max-height:124px;border-radius:12px!important}
.fs-fav{left:calc(34% - 38px)!important;width:30px!important;height:30px!important;top:6px!important}
.fs-b{font-size:11.5px!important;padding:2px 8px!important;top:6px!important;left:6px!important}
.fs-i{gap:2px!important;padding:0!important}
.fs-p{font-size:16.5px!important}
.fs-t,.fs-en{font-size:14px!important;-webkit-line-clamp:1!important}
.fs-el,.fs-ek{font-size:12.5px!important;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fs-d{font-size:12px!important;gap:2px 10px!important}
.fs-ac{padding-top:5px!important}
.fs-ac .fs-ct,.fs-ac .fs-ic{height:34px!important}
.fs-ac .fs-ic{width:34px!important}
.fr-sheet.min .fs-tr{display:none}
.fr-sheet.min .fs-hd{background:#9AA5A1}
.fs-n b{font-weight:800}
.fs-x{background:none!important;font-size:26px!important}
.fs-rn,.fs-rr{display:none}
.fr-sheet.min .fs-rn{display:block;font-weight:800;font-size:16px;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fr-sheet.min .fs-rr{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;font-size:13px;font-weight:600;line-height:1.35;color:#0F5C45;overflow:hidden;margin-top:2px}
.fr-sheet.min .fs-rc{display:block;font-size:12px;color:var(--muted);margin-top:2px}
.fr-sheet.min .fs-n{min-width:0;flex:1;padding-right:8px}
.fs-er{margin:0;font-size:13px;font-weight:600;color:#0F5C45;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fs-pr{margin:1px 0 0;display:flex;flex-wrap:wrap;gap:0 10px;font-size:12.5px;color:var(--ink)}
.fs-pr span{white-space:nowrap}
.fs-e .fs-ac .fs-ct{width:100%}
.fr-sheet:not([hidden]){left:10px;right:10px;bottom:14px;border-radius:22px;border:1px solid rgba(255,255,255,.7);padding:4px 0 12px!important;box-shadow:0 12px 32px rgba(0,21,16,.28)}
.fs-h{padding:2px 16px 8px!important}
.fs-n{font-size:14.5px!important;color:var(--ink)}
.fs-x{width:32px!important;height:32px!important;background:rgba(255,255,255,.75)!important;font-size:22px!important;box-shadow:0 2px 6px rgba(0,21,16,.12)}
.fs-tr{gap:10px!important;padding:0 12px 4px!important;scroll-padding-left:12px}
.fs-c{flex:0 0 calc(100% - 34px)!important;grid-template-columns:92px minmax(0,1fr)!important;gap:10px!important;padding:8px!important;background:#fff!important;border-radius:18px;box-shadow:0 4px 14px rgba(0,21,16,.12)}
.fs-f{min-height:0!important;height:96px!important;max-height:none;border-radius:13px!important}
.fs-fav{left:68px!important;top:70px!important;width:28px!important;height:28px!important}
.fs-b{top:6px!important;left:6px!important}
.fs-i{justify-content:flex-start;padding:2px 2px 0 0!important;text-shadow:none!important}
.fs-p{font-size:17px!important;letter-spacing:-.2px}
.fs-ac{margin-top:auto;padding-top:6px!important}
.fs-ac .fs-ct,.fs-ac .fs-ic{height:34px!important;border-radius:11px!important}
.fs-h{padding:0 14px 6px!important}
.fs-ac .fs-ct{font-size:13px!important;gap:5px!important;padding:0 8px!important;justify-content:center}
.fs-ac .fs-ct span{overflow:hidden;text-overflow:ellipsis}
.fs-ac .fs-vf{background:linear-gradient(135deg,#0F5C45,#0B3D2E)!important;box-shadow:0 6px 14px rgba(15,92,69,.35);font-size:14px!important;letter-spacing:.1px;gap:7px!important}
.fs-ac .fs-vf svg{display:block!important;width:17px!important;height:17px!important;color:var(--menta);transition:transform .2s}
.fs-ac .fs-vf:active svg{transform:translateX(3px)}
.fs-c:not(.fs-e) .fs-ac{display:grid!important;grid-template-columns:1fr 1fr;gap:8px!important}
.fs-c:not(.fs-e) .fs-ac>a{width:auto!important;height:42px!important;border-radius:12px!important;min-width:0}
.fs-c:not(.fs-e) .fs-ac .fs-ic.wa{display:flex;align-items:center;justify-content:center;gap:6px;background:#25D366!important;border:0!important;color:#fff!important;font-weight:700;font-size:14px;text-decoration:none;box-shadow:0 6px 14px rgba(37,211,102,.3)}
.fs-c:not(.fs-e) .fs-ac .fs-ic.wa svg{fill:#fff!important;width:19px;height:19px;flex:none}
@media (max-width:430px){.fs-c:not(.fs-e) .fs-ac .fs-ic.wa span{display:none}.fs-c:not(.fs-e) .fs-ac .fs-ic.wa svg{width:22px;height:22px}}
.fs-c:not(.fs-e) .fs-ac .fs-vf{padding:0 4px!important;font-size:13.5px!important}
@media (max-width:380px){.fs-c:not(.fs-e) .fs-ac{gap:6px!important}.fs-c:not(.fs-e) .fs-ac .fs-vf{font-size:12.5px!important;letter-spacing:-.2px}}
@media (max-width:380px){.fs-c{grid-template-columns:78px minmax(0,1fr)!important;gap:9px!important}.fs-f{height:88px!important}.fs-fav{left:56px!important;top:64px!important;width:26px!important;height:26px!important}.fs-ac{gap:5px!important}.fs-ac .fs-ct svg{display:none}.fs-ac .fs-ct{font-size:12.5px!important}.fs-p{font-size:15.5px!important}}
.fs-v{flex:1;padding:4px 0 6px;font-size:14.5px;line-height:1.4}
.fs-v p{margin:0 0 10px}
.fs-p{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;overflow-wrap:normal}
}
@media (max-width:389px){
.chip{padding:0 11px;gap:6px;font-size:14px}
.chips:has(#chip-area:not([hidden])) #chip-lista span{display:none}
.chips:has(#chip-area:not([hidden])) #chip-lista{padding:0 11px}
.chip.area{flex:1 1 auto}
.fs-c{grid-template-columns:40% minmax(0,1fr);gap:10px;flex-basis:calc(100% - 28px)}
.fs-fav{left:calc(40% - 40px)}
.fs-p{font-size:16px}
.fs-ac .fs-ct svg+span{display:none}
.fs-ac .fs-ic,.fs-ac .fs-ct{height:38px}
.fs-ac .fs-ic{width:38px}
}
@media (max-width:1079px){
.btop{display:flex;align-items:center;gap:6px;background:#fff;border-radius:999px;padding:6px 6px 6px 14px;margin:2px 16px 12px;box-shadow:0 6px 18px rgba(0,0,0,.18)}
.btop-q{flex:1;min-width:0;display:flex;align-items:center;gap:8px;color:var(--ink);margin:0}
.btop-q svg{width:21px;height:21px;flex:none}
.btop-q input{flex:1;min-width:0;border:0;outline:0;background:transparent;font:inherit;font-size:16px;color:var(--ink);padding:8px 0;-webkit-appearance:none;appearance:none}
.btop-q input::placeholder{color:#7A8580}
.btop-f{flex:none;width:54px;height:44px;border-radius:14px;border:0;background:var(--naranja);color:#fff;display:grid;place-items:center;cursor:pointer;transition:transform .15s,background .2s}
.btop-f:active{transform:scale(.95)}.btop-f svg{width:26px;height:26px}
body:not(.fhoja) .hh-box>.hh-izq{display:none}
body.fhoja{overflow:hidden}
body.fhoja .hh-box>.hh-izq{position:fixed;left:0;right:0;bottom:0;z-index:3001;max-height:86vh;overflow-y:auto;background:#fff;border-radius:26px 26px 0 0;box-shadow:0 -14px 40px rgba(0,21,16,.3);padding:18px 20px calc(20px + env(safe-area-inset-bottom));animation:fh-sube .28s cubic-bezier(.2,.8,.2,1);border-top:0}
body.fhoja .hh-izq h1,body.fhoja .hh-izq .hh-lead,body.fhoja .hh-izq .qbox{display:none}
body.fhoja .hh-izq .fh-t{display:block;font-weight:800;font-size:22px;margin:4px 0 2px}
body.fhoja .hh-izq .fh-x{display:grid;place-items:center;position:absolute;top:14px;right:14px;width:40px;height:40px;border-radius:50%;border:0;background:#EEF3F1;color:var(--ink);font-size:24px;line-height:1;cursor:pointer}
.fh-bk{display:none}
body.fhoja .fh-bk{display:block;position:fixed;inset:0;z-index:3000;background:rgba(0,21,16,.45);animation:fh-fade .2s}
@keyframes fh-sube{from{transform:translateY(100%)}to{transform:none}}@keyframes fh-fade{from{opacity:0}}
#resultados{scroll-margin-top:150px!important}
}
@media (max-width:1079px){.mis{max-height:560px}
.hh-box>.mapa-wrap{order:1}.hh-box>.hh-der{order:2}.hh-box>.hh-izq{order:3;border-top:1px solid var(--line)}
.mis:has(#invz:not([hidden])){max-height:none;overflow:visible}
#invz:not([hidden]){display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;margin:0 -18px;padding:4px 18px 16px;scroll-padding-left:18px;scrollbar-width:thin;scrollbar-color:#1E8F5F transparent;-webkit-overflow-scrolling:touch}
#invz .mi:not([hidden]){flex:0 0 min(78%,300px);scroll-snap-align:start;display:flex;flex-direction:column;margin:0;padding:10px;gap:6px}
#invz .mi .mi-f{height:180px;width:100%;flex:none}
#invz .mi .mi-b{padding-right:0;position:static}
#resultados{scroll-margin-top:96px}
#invz .mi .fav{top:18px;right:18px;width:38px;height:38px;background:#fff;border-radius:50%;box-shadow:0 4px 12px rgba(0,21,16,.2)}
#invz .mi .vsel-mi{top:16px;left:16px}
#invz .mi .mi-ac{margin-top:auto}
}
.mi{display:grid;grid-template-columns:96px minmax(0,1fr);gap:12px;padding:12px 0;border-bottom:1px solid var(--line)}
.mi[hidden],.ed3[hidden]{display:none}
.volver{font:inherit;font-weight:700;font-size:14px;display:inline-flex;align-items:center;gap:6px;border:0;background:none;color:#0F5C45;cursor:pointer;padding:0;margin:0 0 6px}
.volver .ico{width:16px;height:16px;transform:rotate(180deg)}
.volver[hidden],.sin-z[hidden],#invz[hidden],.eds[hidden]{display:none}
.sin-z{font-size:15px;line-height:1.4}
.sin-z .btn{margin-top:10px}
.ed3{display:grid;grid-template-columns:96px minmax(0,1fr);gap:12px;padding:12px 0;border-bottom:1px solid var(--line)}
.ed3 .mi-f{height:112px;background:linear-gradient(135deg,var(--bosque2),#14523F)}
.ed3 .mi-f .ico{color:var(--menta);opacity:.6}
.ed3 .mi-b{padding-right:0}
.ed3 h3{font-size:16px;margin:0 0 2px;line-height:1.2}
.ed3 h3 a{text-decoration:none}
.ed3-l{display:flex;align-items:center;gap:4px;margin:0 0 4px;font-size:13px;color:var(--muted)}
.ed3-l .ico{width:14px;height:14px;color:#0F5C45}
.ed3-n{display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin:0 0 8px;font-size:13px}
.ed3-n .ico{width:16px;height:16px;color:#0F5C45}
.ed3-n small{width:100%;padding-left:21px;color:var(--muted);font-size:12.5px}
.ed3-d span{color:var(--muted);font-size:13px}
.ed3 .btn.wa{min-height:32px;font-size:12px;padding:4px 10px;border-radius:10px;background:#DDF9EE;border-color:#DDF9EE;color:#0F5C45;white-space:nowrap;gap:5px}
.ed3 .btn.wa svg{width:16px;height:16px;fill:#1E8F5F}
.ed3-inv{position:relative;overflow:hidden;display:inline-flex;align-items:center;gap:8px;min-height:38px;padding:6px 8px 6px 14px;border:0;border-radius:12px;background:linear-gradient(135deg,#0F5C45,#1E8F5F);color:#fff;font:inherit;font-size:13.5px;font-weight:800;cursor:pointer;box-shadow:0 6px 16px rgba(15,92,69,.25);transition:transform .2s,box-shadow .2s,background .3s}
.ed3-inv .ico{width:17px;height:17px;flex:none}
.ed3-inv span{white-space:nowrap}.ed3-inv{max-width:100%;gap:6px}.eds{overflow-x:hidden}
.ed3-inv .ed3-k{min-width:24px;height:24px;padding:0 7px;border-radius:999px;background:var(--menta,#7FF0C2);color:#0A3A2B;font-size:12.5px;display:inline-grid;place-items:center;transition:transform .3s}
.ed3-inv .ed3-fl{width:15px;height:15px;transition:transform .25s}
.ed3-inv:after{content:"";position:absolute;inset:0;background:linear-gradient(110deg,transparent 30%,rgba(255,255,255,.35) 50%,transparent 70%);transform:translateX(-120%);transition:transform .6s}
.ed3:hover .ed3-inv,.ed3.hl .ed3-inv{background:linear-gradient(135deg,#F47A3A,#E8692A);box-shadow:0 8px 20px rgba(232,105,42,.35)}
.ed3:hover .ed3-inv:after{transform:translateX(120%)}
.ed3:hover .ed3-inv .ed3-k{transform:scale(1.12)}
.ed3:hover .ed3-inv .ed3-fl{transform:translateX(4px)}
.ed3-inv:active{transform:scale(.96)}
.ed3-inv:focus-visible{outline:3px solid #F47A3A;outline-offset:2px}
@media (prefers-reduced-motion:reduce){.ed3-inv,.ed3-inv:after,.ed3-inv .ed3-fl,.ed3-inv .ed3-k{transition:none}}
.mi-f{border-radius:12px;overflow:hidden;height:112px;background:linear-gradient(135deg,var(--menta2),#BFF5DF);display:grid;place-items:center}
.mi-f img{width:100%;height:100%;object-fit:cover}
.mi-f .ico{width:40px;height:40px;color:var(--bosque);opacity:.4}
.mi-b{position:relative;min-width:0;padding-right:34px}
.mi .badge{position:static;display:inline-block;font-size:12px;padding:1px 9px;text-transform:none}
.mi .badge.arriendo{background:#3FB87F;color:#fff}
.mi .fav{position:absolute;top:0;right:0;width:32px;height:32px;box-shadow:none}
.mi h3{font-size:16px;margin:4px 0 4px;line-height:1.2}
.mi h3 a{text-decoration:none}
.mi h3 small{display:block;font-size:16px}
.mi-d{display:flex;gap:12px;font-size:14px;margin:0 0 6px;flex-wrap:wrap;color:#33433d}
.mis .mi{grid-template-columns:104px minmax(0,1fr);gap:4px 12px;padding:10px;margin:0 0 10px;border:1px solid var(--line);border-radius:16px;background:#fff;box-shadow:0 2px 8px rgba(0,21,16,.05)}
.mis .mi .mi-f{height:104px}
.mis .mi .mi-b{padding-right:30px}
.mis .mi h3{font-size:15.5px;margin:6px 0 4px}
.mis .mi h3 small{display:inline;font-size:13px;font-weight:600;color:var(--muted);margin-left:6px}
.mi-p{margin:2px 0 0}
.mi-ac{grid-column:1/-1;display:grid;grid-template-columns:1fr auto;gap:8px;margin-top:8px}
.mi-ver{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:38px;border-radius:12px;background:#0F5C45;color:#fff;font-weight:800;font-size:14px;text-decoration:none;transition:background .2s,transform .2s}
.mi-ver .ico{width:16px;height:16px;transition:transform .2s}
.mi-ver:hover{background:#1E8F5F}.mi-ver:hover .ico{transform:translateX(3px)}
.mis .mi .mi-ac .btn.wa{margin:0;min-height:38px;font-size:13.5px;padding:4px 14px;border-radius:12px;background:#25D366;border-color:#25D366;color:#04210F}
.mis .mi .mi-ac .btn.wa svg{fill:#04210F}
.mis{overflow-x:hidden}
.alz{flex:none;margin:10px 0 12px;border-radius:16px;background:linear-gradient(135deg,#FFF4EC,#FFE7D6);border:1px solid #FBD3B7;overflow:hidden}
.alz[hidden]{display:none}
.alz-b{width:100%;display:flex;align-items:center;gap:10px;padding:10px 12px;border:0;background:none;font:inherit;text-align:left;cursor:pointer;color:var(--ink)}
.alz-b b{display:block;font-size:15px}.alz-b small{display:block;font-size:12.5px;color:#7a4a2a}
.alz-b>span:nth-child(2){flex:1;min-width:0}
.alz-ic{width:38px;height:38px;border-radius:12px;background:var(--naranja);color:#fff;display:grid;place-items:center;flex:none}
.alz-ic svg{width:21px;height:21px;animation:pop-bell 2.4s ease-in-out infinite;transform-origin:50% 10%}
.alz-fl{width:18px;height:18px;color:#C4561F;transition:transform .25s}
.alz-b[aria-expanded=true] .alz-fl{transform:rotate(90deg)}
.alz-f{display:grid;gap:8px;padding:0 12px 12px}
.alz-f[hidden]{display:none}
.alz-f label{display:grid;gap:3px;font-size:13px;font-weight:700;color:#5b3a22}
.alz-f input[name=nombre],.alz-f input[name=tel]{font:inherit;font-size:15px;padding:9px 12px;border:1.5px solid #F3C3A0;border-radius:10px;background:#fff;outline:0}
.alz-f input:focus{border-color:var(--naranja);box-shadow:0 0 0 3px rgba(232,105,42,.18)}
.alz-f .alz-ok{display:flex;gap:8px;align-items:flex-start;font-weight:500;font-size:12px;color:#5b3a22}
.alz-ok input{margin-top:2px;accent-color:var(--naranja)}
.alz-err{margin:0;font-size:13px;font-weight:700;color:#B3261E}
.alz-go{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:42px;border:0;border-radius:12px;background:#25D366;color:#04210F;font:inherit;font-weight:800;font-size:14.5px;cursor:pointer;transition:transform .2s,background .2s}
.alz-go svg{width:20px;height:20px;fill:#04210F}.alz-go:hover{background:#1FBE5B;transform:translateY(-1px)}
.alz-listo{margin:0;padding:0 12px 12px;font-size:14px;color:#0F5C45;font-weight:700}
@keyframes pop-bell{0%,70%,100%{transform:rotate(0)}75%{transform:rotate(14deg)}85%{transform:rotate(-12deg)}93%{transform:rotate(6deg)}}
@media (prefers-reduced-motion:reduce){.alz-ic svg{animation:none}}
.mi-p{margin:0 0 8px;font-size:16.5px;font-weight:800;color:var(--ink);letter-spacing:-.01em}.mi-p.sin{font-size:14px;font-weight:700;color:#C4561F}
.mi-d span{display:inline-flex;gap:4px;align-items:center}
.mi-d .ico{width:17px;height:17px}
.mi .btn.wa{white-space:nowrap;gap:5px;min-height:32px;font-size:12px;padding:4px 9px;border-radius:10px;background:#DDF9EE;border-color:#DDF9EE;color:#0F5C45;margin-right:-34px}
.mi .btn.wa svg{width:16px;height:16px;fill:#1E8F5F}
.ver2{margin-top:12px;border:2px solid var(--naranja);color:var(--naranja2);background:#fff;min-height:52px;font-size:17px;border-radius:16px}
.ver2[hidden]{display:none}
.ver2 .ico{width:20px;height:20px}
.franja2{list-style:none;margin:16px 0 0;padding:16px 22px;display:grid;gap:14px;grid-template-columns:1fr;background:#fff;border-radius:22px;box-shadow:var(--shadow)}
@media (min-width:1080px){.franja2{grid-template-columns:repeat(4,minmax(0,1fr)) auto;align-items:center}.franja2 li:not(:first-child):not(.fb){border-left:1px solid var(--line);padding-left:18px}}
.franja2 li{display:flex;gap:14px;align-items:center}
.franja2 li>.ico{width:50px;height:50px;color:#0F5C45;flex:none}
.franja2 b{display:block;font-size:19px;line-height:1.15}
.franja2 li span span{display:block;font-size:14px;color:var(--ink);margin-top:2px}
.franja2 .btn{min-height:72px;font-size:19px;border-radius:18px;padding:0 26px;width:100%}
.franja2 .btn svg{width:30px;height:30px;fill:#fff}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.franja2{position:relative}
.franja2 li[data-go]{position:relative;cursor:pointer;isolation:isolate;transition:transform .3s cubic-bezier(.2,.8,.3,1.4),opacity .3s,background .3s!important}
.franja2 li[data-go]:before{content:"";position:absolute;inset:-6px -8px;z-index:-1;border-radius:18px;background:radial-gradient(180px circle at var(--mx,50%) var(--my,50%),rgba(197,242,73,.45),transparent 70%),#F4FBEA;opacity:0;transition:opacity .3s}
.franja2:hover li[data-go]:not(:hover){opacity:.6}
.franja2 li[data-go]:hover{transform:translateY(-5px);background:transparent!important}
.franja2 li[data-go]:hover:before{opacity:1}
.franja2 li[data-go]>.ico{border-radius:14px;padding:6px;box-sizing:border-box;transition:background .3s,color .3s,transform .3s}
.franja2 li[data-go]:hover>.ico{background:#C5F249;color:#0B3B2C!important;transform:rotate(-6deg) scale(1.08)}
.franja2 li[data-go="como-funciona"]:first-child:hover>.ico{animation:f2-qr .9s ease}
.franja2 li:nth-child(2):hover>.ico{animation:f2-cal .7s ease}
.franja2 li[data-go="agentes"]:hover>.ico{animation:f2-sal .7s ease}
.franja2 li[data-go="propietarios"]:hover>.ico{animation:f2-casa .7s ease}
.franja2 li[data-go]:after{content:"→";position:absolute;right:2px;top:2px;font-weight:800;font-size:18px;color:#0B3B2C;opacity:0;transform:translate(-8px,0);transition:opacity .3s,transform .3s}
.franja2 li[data-go]:hover:after{opacity:1;transform:none}
.franja2 .fb .btn{position:relative;overflow:hidden;isolation:isolate;transition:transform .3s cubic-bezier(.2,.8,.3,1.4),box-shadow .3s,background .3s}
.franja2 .fb .btn:before{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;z-index:1;background:linear-gradient(100deg,transparent,rgba(255,255,255,.55),transparent);transform:skewX(-20deg);pointer-events:none;animation:f2-brillo 4s 1.5s infinite}
.franja2 .fb .btn:hover{transform:translateY(-4px) scale(1.02);box-shadow:0 16px 32px rgba(232,121,74,.45),0 0 0 6px rgba(232,121,74,.15)}
.franja2 .fb .btn:hover:before{animation:f2-brillo .8s ease}
.franja2 .fb .btn:hover svg{animation:f2-wa .7s ease}
.franja2 .fb .btn:active,.franja2 li[data-go]:active{transform:scale(.97)}
@keyframes f2-brillo{0%,100%{left:-60%}30%{left:130%}}
@keyframes f2-qr{25%{transform:scale(1.15) rotate(0)}50%{transform:scale(.95) rotate(-6deg)}75%{transform:scale(1.12) rotate(-6deg)}}
@keyframes f2-cal{30%{transform:rotateX(60deg) rotate(-6deg)}60%{transform:rotateX(0) rotate(-6deg) scale(1.12)}}
@keyframes f2-sal{30%{transform:translateY(-8px) rotate(-6deg)}55%{transform:translateY(0) scaleY(.9) rotate(-6deg)}}
@keyframes f2-casa{30%{transform:rotate(-14deg) scale(1.12)}60%{transform:rotate(6deg) scale(1.12)}}
@keyframes f2-wa{20%{transform:rotate(-15deg) scale(1.15)}40%{transform:rotate(12deg) scale(1.15)}60%{transform:rotate(-8deg)}}
}
.conteo{color:var(--muted);font-size:14px;margin:0 0 12px}
.zona{display:grid;gap:18px;grid-template-columns:repeat(auto-fill,minmax(min(100%,270px),1fr))}
@media (min-width:1150px){.zona{grid-template-columns:repeat(4,minmax(0,1fr))}}
.portafolio{background:var(--bg);padding:44px 0!important}
.portafolio .wrap{max-width:1600px}
.pf{background:#fff;border-radius:30px;padding:22px;box-shadow:0 24px 60px rgba(0,21,16,.18)}
.pf-h{display:flex;flex-wrap:wrap;align-items:center;gap:12px 20px;margin:0 0 18px}
.pf-h h2{display:flex;align-items:center;gap:12px;margin:0;font-size:clamp(28px,3vw,40px);padding-right:20px;border-right:1px solid var(--line)}
.pf-ic{width:46px;height:46px;color:#0F5C45;background:var(--menta);border-radius:12px;padding:6px}
.pf-h .conteo{margin:0;font-size:16px;color:var(--muted)}
.pf-f{display:flex;flex-wrap:wrap;gap:10px;margin-left:auto}
.pfs{position:relative;display:inline-flex;align-items:center;gap:8px;border:1px solid var(--line);border-radius:999px;padding:0 14px;min-height:46px;background:#fff;box-shadow:0 2px 8px rgba(0,21,16,.06)}
.pfs .ico{width:18px;height:18px;color:var(--ink);flex:none}
.pfs .ico:last-child{width:16px;height:16px;pointer-events:none}
.pfs select{appearance:none;-webkit-appearance:none;border:0;background:transparent;font:inherit;font-weight:700;font-size:15px;color:var(--ink);cursor:pointer;padding:10px 0;max-width:190px}
.det-mas{background:#fff;border:1.5px solid var(--naranja);color:var(--naranja2)}
@media (max-width:700px){.pf{padding:14px;border-radius:22px}.pf-h h2{border-right:0;padding-right:0}.pf-f{margin-left:0}}
.portafolio h2 span{color:var(--naranja)}
.zp{padding:18px;align-self:stretch;display:flex;flex-direction:column}
.zp-t{font-size:24px;margin:0 0 6px;line-height:1.15}
.zp-l{display:flex;align-items:center;gap:8px;margin:2px 0;font-size:15px;color:var(--ink)}
.zp-l .ico{width:18px;height:18px;color:var(--bosque)}
.zrs{list-style:none;padding:0;margin:12px 0;display:grid;align-content:start;gap:8px;overflow:auto;max-height:330px;scrollbar-width:thin}
@media (min-width:1080px){.zrs{max-height:none;flex:1 1 0;min-height:0}}
.zr{width:100%;display:grid;grid-template-columns:72px 1fr 30px;gap:10px;align-items:center;text-align:left;font:inherit;background:#fff;border:1.5px solid var(--line);border-radius:14px;padding:6px;cursor:pointer;color:var(--ink)}
.zr[hidden]{display:none}
.zr:hover{border-color:var(--menta)}
.zr[aria-pressed=true]{border-color:var(--naranja);background:#FFF5EF}
.zr-f{width:72px;height:54px;border-radius:10px;overflow:hidden;display:grid;place-items:center;background:linear-gradient(135deg,var(--bosque2),#14523F);color:var(--menta)}
.zr-f img{width:100%;height:100%;object-fit:cover}
.zr-f .ico{width:26px;height:26px}
.zr-t b{display:block;font-size:15px;line-height:1.2}
.zr-t small{display:flex;align-items:center;gap:4px;color:var(--muted);font-size:13px;margin-top:2px}
.zr-t small .ico{width:14px;height:14px}
.zr-t i{font-style:normal}
.zr-a{width:28px;height:28px;border-radius:50%;display:grid;place-items:center;background:var(--menta2);color:var(--bosque)}
.zr-a .ico{width:16px;height:16px}


.vermas{margin:12px 0 0}
.sin .btn{margin-top:10px}
.franja{list-style:none;margin:26px 0 0;color:var(--ink);padding:20px;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));background:var(--card);border-radius:24px;box-shadow:var(--shadow)}
.franja li,.lst li{display:flex;gap:12px;align-items:flex-start}
.franja .ico,.lst .ico{width:34px;height:34px;color:var(--bosque);flex:none}
.franja b,.lst b{display:block;line-height:1.25}
.franja span,.lst span{font-size:15px;color:var(--muted)}
.lst b{color:var(--ink)}
/* secciones del kit */
main>section.k-sec{padding:36px 0;background:var(--bg)}
main>section#edificios{padding-top:14px}
.k-big{width:58px;height:58px;color:var(--menta)}
.rayita{display:block;width:90px;height:6px;border-radius:9px;background:var(--naranja);margin-top:16px}
.pill{display:inline-block;margin:0 0 14px;padding:6px 18px;border-radius:999px;font-size:20px;line-height:1.2}
.pill.menta{background:var(--menta);color:var(--bosque)}
.pill.nar{background:var(--naranja);color:#fff}
.ic{width:46px;height:46px;border-radius:50%;display:grid;place-items:center;background:var(--menta2);color:#0F5C45;flex:none}
.ic .ico,.ic svg{width:24px;height:24px}
.ic svg{fill:currentColor}
.ic .ico{fill:none}
/* edificios */
.k-ed{background:var(--bosque);border-radius:30px;padding:22px;display:grid;gap:22px;color:#fff}
@media (min-width:1000px){.k-ed{grid-template-columns:300px minmax(0,1fr);align-items:stretch}.k-ed-i{display:flex;flex-direction:column;justify-content:center}}
.k-ed-i{padding:8px}
.k-ed-i h2{font-size:clamp(30px,3vw,40px);color:#fff;margin:8px 0 12px}
.k-ed-i p{color:#E3F1EB;font-size:18px;margin:0 0 20px}
.k-ed-p{background:#fff;border-radius:24px;padding:16px;color:var(--ink);min-width:0}
.ed-chips{display:flex;gap:8px;align-items:center;overflow-x:auto;scrollbar-width:none;padding:2px 2px 14px}
.ed-chips::-webkit-scrollbar{display:none}
.ec{flex:none;font:inherit;font-weight:700;font-size:14px;display:inline-flex;align-items:center;gap:6px;min-height:40px;padding:0 16px;border-radius:999px;border:1px solid var(--line);background:#fff;color:var(--ink);cursor:pointer;box-shadow:0 2px 6px rgba(0,21,16,.07)}
.ec .ico{width:16px;height:16px}
.ec[aria-pressed=true]{background:var(--menta);border-color:var(--menta);color:var(--bosque)}
.ec.todos{padding:0 22px}
.es{position:relative;padding:0 10px 0 14px}
.es select{appearance:none;-webkit-appearance:none;border:0;background:transparent;font:inherit;font-weight:700;font-size:14px;color:var(--ink);padding:0 22px 0 0;min-height:38px;cursor:pointer}
.es .ico{position:absolute;right:12px;pointer-events:none}
.ed-chips .sep{flex:none;width:1px;height:28px;background:var(--line)}
.ed-fila{display:grid;align-items:start;grid-auto-flow:column;grid-auto-columns:minmax(230px,calc((100% - 42px)/4));gap:14px;overflow-x:auto;scroll-snap-type:x mandatory;padding-bottom:6px;scrollbar-width:thin}
.ed{scroll-snap-align:start;background:#fff;border:1px solid var(--line);border-radius:18px;overflow:hidden;box-shadow:var(--shadow);display:flex;flex-direction:column}
.ed[hidden]{display:none}
.ed-f{display:block;position:relative;height:150px;overflow:hidden;background:linear-gradient(135deg,var(--bosque2),#14523F)}
.ed-f img{width:100%;height:100%;object-fit:cover}
.ed-f .ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--menta)}
.ed-f .ph .ico{width:56px;height:56px;opacity:.6}
.mas-of{position:absolute;top:0;left:0;display:inline-flex;align-items:center;gap:5px;background:var(--naranja);color:#fff;font-weight:700;font-size:14px;padding:5px 12px;border-radius:0 0 14px 0}
.mas-of .ico{width:15px;height:15px;fill:#fff}
.ed h3{font-size:18px;margin:12px 14px 2px;line-height:1.2}
.ed h3 a{text-decoration:none}
.ed-l{display:flex;align-items:center;gap:4px;margin:0 14px;font-size:13.5px;color:var(--muted)}
.ed-l .ico{width:15px;height:15px;color:#0F5C45}
.ed-n{margin:12px;display:grid;grid-template-columns:auto 1fr auto;gap:10px;align-items:center;background:var(--menta2);border-radius:14px;padding:9px 10px;text-decoration:none;margin-top:auto}
.ed h3+.ed-l+.ed-n{margin-top:12px}
.ed-n>.ico{width:26px;height:26px;color:var(--bosque)}
.ed-n b{display:block;font-size:16px;line-height:1.15}
.ed-n small{color:var(--muted);font-size:12.5px;white-space:nowrap}
.ed-n i{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:#2BD38A;color:#fff}
.ed-n i .ico{width:16px;height:16px}
/* cómo funciona (nuevo) */
#como-funciona .wrap,#edificios .wrap,#propietarios .wrap,#agentes .wrap{max-width:1600px}
/* cómo funciona v2: igual al mockup */
main>section.cf2{position:relative;overflow:hidden;background:radial-gradient(120% 90% at 70% 10%,#0E4A33 0%,#0A3B29 45%,#07301F 100%);padding:64px 0 40px;color:#fff;isolation:isolate}
.cf2:before{content:"";position:absolute;left:-150px;bottom:-190px;width:380px;height:270px;border-radius:50%;background:#B6F23A;transform:rotate(-18deg);z-index:-1}
.cf2 .wrap{max-width:1620px;padding:0 28px}
.cf2-g{display:grid;grid-template-columns:minmax(300px,380px) minmax(0,1fr);gap:28px;align-items:center}
.cf2-tx{position:relative;padding-top:20px}
.cf2-pill{display:inline-block;background:#C5F249;color:#0B3B2C;font-weight:800;font-size:clamp(17px,1.4vw,22px);padding:9px 24px;border-radius:999px;margin:0 0 22px}
.cf2 h2{color:#fff;font-size:clamp(40px,4vw,66px);line-height:1.02;letter-spacing:-.035em;margin:0 0 26px;position:relative}
.cf2 h2 em{font-style:normal;color:#C5F249}
.cf2-p{color:#E8F2EC;font-size:clamp(17px,1.3vw,21px);line-height:1.4;margin:0 0 30px}
.cf2-btn{display:inline-flex;align-items:center;gap:16px;background:#EE6A3C;color:#fff;text-decoration:none;font-weight:800;font-size:clamp(18px,1.4vw,22px);line-height:1.2;padding:16px 28px 16px 24px;border-radius:999px;box-shadow:0 14px 30px rgba(0,0,0,.25);transition:transform .2s,background .2s}
.cf2-btn:hover{transform:translateY(-3px);background:#DC5A2D}
.cf2-btn .wa-i{width:48px;height:48px;display:grid;place-items:center;flex:none}
.cf2-btn .wa-i svg{width:46px;height:46px;fill:#fff}
.cf2-btn>span:not(.wa-i){white-space:nowrap}
.cf2-btn .fl{width:26px;height:26px;flex:none;margin-left:6px}
.cf2-ry{position:absolute;pointer-events:none;width:34px;height:34px}
.cf2-ry:before,.cf2-ry:after{content:"";position:absolute;width:5px;border-radius:3px;background:#C5F249}
.cf2-ry:before{height:18px;left:8px;top:0;transform:rotate(-30deg)}
.cf2-ry:after{height:16px;left:0;top:16px;transform:rotate(-70deg)}
.cf2-ry1{left:-6px;top:-18px}
.cf2-ry2{position:relative;display:inline-block;margin-left:10px;width:40px;height:40px;vertical-align:middle}
.cf2-ry2:before,.cf2-ry2:after,.cf2-ry4:before,.cf2-ry4:after{background:#EE6A3C}
.cf2-ry3{right:-6px;bottom:118px;transform:rotate(80deg)}
.cf2-ry4{right:20px;top:46%;transform:rotate(100deg)}
.cf2-ry5{position:relative;display:inline-block;width:40px;height:30px;transform:rotate(100deg) translateX(-10px)}
.cf2-l{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:26px}
.cf2-l>li{position:relative;background:#F7F5EE;border-radius:30px;padding:56px 22px 16px;display:flex;flex-direction:column;color:#0F2A22;margin-top:28px;box-shadow:0 20px 40px rgba(0,0,0,.22);transition:transform .3s,box-shadow .3s}
.cf2-l>li:hover{transform:translateY(-6px);box-shadow:0 28px 50px rgba(0,0,0,.3)}
.cf2-l>li:not(:last-child):after{content:"";position:absolute;right:-40px;top:68px;width:56px;height:22px;border-top:3px dashed #9EE35A;border-radius:50% 50% 0 0;z-index:2}
.cf2-l>li:not(:last-child):before{content:"";position:absolute;right:-19px;top:60px;width:14px;height:14px;border-radius:50%;background:#9EE35A;z-index:3}
.cf2-n{position:absolute;left:26px;top:-26px;background:#C5F249;color:#0B3B2C;font-weight:900;font-size:clamp(26px,2.2vw,36px);line-height:1;padding:12px 20px;border-radius:22px;letter-spacing:-.02em}
.cf2-ic{display:block;width:86px;height:86px;margin:0 auto 14px;color:#0B4A34}
.cf2-ic svg{width:100%;height:100%}
.cf2-wa svg{fill:#0B4A34}
.cf2-l h3{text-align:center;font-size:clamp(20px,1.65vw,28px);line-height:1.12;letter-spacing:-.02em;margin:0 0 14px;color:#0B3B2C;min-height:2.24em;display:flex;align-items:center;justify-content:center}
.cf2-l li>p{font-size:clamp(15px,1.1vw,18px);line-height:1.35;color:#3C4A44;margin:0 0 18px;min-height:2.7em}
.cf2-v{margin-top:auto;border-radius:22px;overflow:hidden;height:clamp(220px,17vw,290px);position:relative}
.cf2-foto img{width:100%;height:100%;object-fit:cover;object-position:28% 30%;transition:transform .6s}
.cf2-ag img{object-position:42% 30%}
.cf2-l>li:hover .cf2-foto img{transform:scale(1.06)}
.cf2-tel{overflow:visible;display:flex;align-items:flex-end;justify-content:center}
.cf2-tel-in{width:92%;height:100%;background:#fff;border:9px solid #1C2320;border-bottom:0;border-radius:34px 34px 0 0;overflow:hidden;box-shadow:0 10px 26px rgba(0,0,0,.18);margin-bottom:-16px}
.cf2-tel-h{display:flex;align-items:center;gap:10px;background:#0E5E37;color:#fff;padding:16px 12px 10px}
.cf2-tel-h .av{width:38px;height:38px;border-radius:50%;background:#1EBE5D;display:grid;place-items:center;flex:none}
.cf2-tel-h .av svg{width:24px;height:24px;fill:#fff}
.cf2-tel-h b{display:block;font-size:20px;line-height:1}
.cf2-tel-h small{font-size:12px;white-space:nowrap;display:flex;align-items:center;gap:4px}
.cf2-tel-h em{width:15px;height:15px;border-radius:50%;background:#C5F249;display:grid;place-items:center}
.cf2-tel-h em .ico{width:11px;height:11px;color:#0B3B2C;stroke-width:3.4}
.cf2-tel ul{list-style:none;margin:0;padding:8px;display:grid;gap:6px;background:#F2F5F1}
.cf2-tel li{display:flex;align-items:center;gap:8px;background:#E9F5E4;border-radius:12px;padding:8px 10px;font-weight:700;font-size:14px;white-space:nowrap}
.cf2-tel li span{flex:1;overflow:hidden;text-overflow:ellipsis}.cf2-tel li .ico{width:20px;height:20px;flex:none}
.cf2-cal{display:flex;align-items:flex-end;justify-content:center;overflow:visible;height:auto;min-height:clamp(220px,17vw,290px);padding-top:6px}
.cf2-cal-in{position:relative;width:100%;background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 10px 26px rgba(0,0,0,.14);padding-bottom:12px}
.cf2-cal-in .an{position:absolute;top:-2px;width:10px;height:26px;border-radius:6px;background:#1C2320;z-index:2}
.cf2-cal-in .a1{left:18%}.cf2-cal-in .a2{right:18%}
.cf2-cal-h{background:#0E5E37;color:#fff;font-weight:800;font-size:16px;padding:22px 16px 12px}
.cf2-cal-m{display:flex;justify-content:space-between;align-items:center;padding:10px 18px 4px;font-size:16px}
.cf2-cal-m span{font-size:24px;line-height:1;color:#0F2A22}
.cf2-cal-d,.cf2-cal-g{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;padding:0 14px}
.cf2-cal-d span{text-align:center;font-weight:800;font-size:12px;padding:4px 0}
.cf2-cal-g i{height:18px;border-radius:4px;background:#EEF0EC;display:grid;place-items:center}
.cf2-cal-g i.ok{background:#EE6A3C}.cf2-cal-g i.ok .ico{width:14px;height:14px;color:#fff;stroke-width:3.4}
.cf2-pie{display:flex;align-items:center;justify-content:center;gap:16px;margin:42px 0 0;font-size:clamp(20px,1.9vw,32px);font-weight:800;letter-spacing:-.02em;color:#fff}
.cf2-pie em{font-style:normal;color:#C5F249}
.cf2-pie>i:not(.cf2-ry){flex:0 1 160px;height:2px;background:#9EE35A}
.cf2-pie>.ico{width:46px;height:46px;color:#C5F249;flex:none}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.cf2-l>li{transform:perspective(1000px) translateY(var(--ty,0)) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));transition:transform .25s ease-out,box-shadow .35s,outline-color .35s;outline:3px solid transparent;outline-offset:-3px}
.cf2-l>li:hover{--ty:-10px;transform:perspective(1000px) translateY(var(--ty)) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));outline-color:#C5F249;box-shadow:0 34px 60px rgba(0,0,0,.35),0 0 40px rgba(197,242,73,.25)}
.cf2-l:hover>li:not(:hover){opacity:.72;transition:opacity .3s,transform .25s}
.cf2-n{transition:transform .35s cubic-bezier(.2,.8,.3,1.6),background .3s}
.cf2-l>li:hover .cf2-n{transform:rotate(-8deg) scale(1.12);background:#D6FF5C}
.cf2-ic{transition:transform .35s cubic-bezier(.2,.8,.3,1.6)}
.cf2-l>li:nth-child(1) .cf2-ic{position:relative}
.cf2-l>li:nth-child(1) .cf2-ic:after{content:"";position:absolute;left:4%;right:4%;top:48%;height:4px;border-radius:4px;background:#8FD12E;box-shadow:0 0 12px #C5F249;opacity:0}
.cf2-l>li:nth-child(1):hover .cf2-ic:after{opacity:1;animation:cf-scan 1.1s ease-in-out infinite}
.cf2-l>li:nth-child(2):hover .cf2-ic{animation:cf-ring .8s ease}
.cf2-l>li:nth-child(3):hover .cf2-ic{animation:cf-flip .8s ease}
.cf2-l>li:nth-child(4):hover .cf2-ic{animation:cf-hola .8s ease}
.cf2-l>li:hover h3{color:#0E6B3F}
.cf2-foto{isolation:isolate}
.cf2-l>li:nth-child(1) .cf2-foto:after{content:"";position:absolute;left:0;right:0;top:0;height:30%;background:linear-gradient(transparent,rgba(197,242,73,.55) 85%,#C5F249);border-bottom:3px solid #C5F249;box-shadow:0 6px 18px rgba(197,242,73,.6);transform:translateY(-110%);pointer-events:none}
.cf2-l>li:nth-child(1):hover .cf2-foto:after{animation:cf-laser 1.6s ease-in-out infinite}
.cf2-tel-in{transition:transform .45s cubic-bezier(.2,.8,.3,1.4),box-shadow .4s}
.cf2-l>li:hover .cf2-tel-in{transform:translateY(-14px) rotate(-2deg);box-shadow:0 24px 40px rgba(0,0,0,.28)}
.cf2-l>li:hover .cf2-tel li{animation:cf-msg .5s both}
.cf2-l>li:hover .cf2-tel li:nth-child(2){animation-delay:.12s}.cf2-l>li:hover .cf2-tel li:nth-child(3){animation-delay:.24s}.cf2-l>li:hover .cf2-tel li:nth-child(4){animation-delay:.36s}
.cf2-tel li{transition:background .25s,transform .25s;cursor:default}
.cf2-tel li:hover{background:#C5F249;transform:translateX(4px)}
.cf2-cal-in{transition:transform .45s cubic-bezier(.2,.8,.3,1.4)}
.cf2-l>li:hover .cf2-cal-in{transform:translateY(-8px) rotate(1.5deg)}
.cf2-cal-g i{transition:background .25s,transform .25s}
.cf2-l>li:hover .cf2-cal-g i:not(.ok){animation:cf-dia .9s both;animation-delay:var(--d,0s)}
.cf2-cal-g i:not(.ok):hover{background:#C5F249!important;transform:scale(1.25)}
.cf2-l>li:hover .cf2-cal-g i.ok{animation:cf-late .9s ease infinite}
.cf2-l>li>.cf2-ry4{transition:transform .3s}.cf2-l>li:hover>.cf2-ry4{animation:cf-ry .6s ease 2}
.cf2-l>li:not(:last-child):hover:before{animation:cf-punto .8s ease infinite}
.cf2-l>li:not(:last-child):before{animation:cf-punto 2.4s ease infinite}
.cf2-l>li:nth-child(2):before{animation-delay:.8s}.cf2-l>li:nth-child(3):before{animation-delay:1.6s}
.cf2-pill{transition:transform .3s cubic-bezier(.2,.8,.3,1.6),background .3s}
.cf2-pill:hover{transform:rotate(-3deg) scale(1.05);background:#D6FF5C}
.cf2 h2 em{display:inline-block;background:linear-gradient(90deg,#C5F249,#F4FFB0,#C5F249) 0 0/200% 100%;-webkit-background-clip:text;background-clip:text;transition:transform .35s}
.cf2-tx:hover h2 em{color:transparent;animation:cf-brillo 1.4s linear infinite}
.cf2-tx:hover .cf2-ry{animation:cf-ry .6s ease 2}
.cf2-btn{position:relative;overflow:hidden;isolation:isolate;transition:transform .3s cubic-bezier(.2,.8,.3,1.4),box-shadow .3s,background .3s}
.cf2-btn:before{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;z-index:-1;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:skewX(-20deg);animation:cf-sh 4s 1s infinite}
.cf2-btn:hover{transform:translateY(-4px) scale(1.02);box-shadow:0 18px 36px rgba(238,106,60,.45),0 0 0 6px rgba(238,106,60,.18)}
.cf2-btn:hover .wa-i svg{animation:cf-ring .7s ease}
.cf2-btn:hover .fl{animation:cf-fl .8s ease infinite}
.cf2-pie>.ico{transition:transform .35s cubic-bezier(.2,.8,.3,1.6)}
.cf2-pie:hover>.ico{transform:translateY(-6px) scale(1.15) rotate(-6deg)}
.cf2-pie>i:not(.cf2-ry){transition:flex-basis .5s}
.cf2-pie:hover>i:not(.cf2-ry){flex-basis:220px}
@keyframes cf-scan{0%,100%{top:12%}50%{top:84%}}
@keyframes cf-laser{0%{transform:translateY(-110%)}60%,100%{transform:translateY(340%)}}
@keyframes cf-ring{15%{transform:rotate(-16deg) scale(1.1)}30%{transform:rotate(14deg) scale(1.1)}45%{transform:rotate(-10deg)}60%{transform:rotate(6deg)}}
@keyframes cf-flip{40%{transform:rotateY(180deg) scale(1.1)}100%{transform:rotateY(360deg)}}
@keyframes cf-hola{30%{transform:translateY(-10px) scale(1.08)}55%{transform:translateY(0) scaleY(.92)}75%{transform:translateY(-4px)}}
@keyframes cf-msg{from{opacity:0;transform:translateX(-14px)}to{opacity:1;transform:none}}
@keyframes cf-dia{40%{background:#C5F249}100%{background:#EEF0EC}}
@keyframes cf-late{50%{transform:scale(1.3)}}
@keyframes cf-ry{50%{transform:scale(1.4);opacity:.5}}
@keyframes cf-punto{0%,100%{box-shadow:0 0 0 0 rgba(158,227,90,.7)}60%{box-shadow:0 0 0 10px rgba(158,227,90,0)}}
@keyframes cf-brillo{to{background-position:-200% 0}}
@keyframes cf-sh{0%,100%{left:-60%}30%{left:130%}}
@keyframes cf-fl{50%{transform:translateX(6px)}}
}
@media (max-width:1300px){.cf2-g{grid-template-columns:1fr}.cf2-tx{max-width:760px}.cf2-l{grid-template-columns:repeat(2,minmax(0,1fr));gap:40px 26px}.cf2-l>li:nth-child(2):after,.cf2-l>li:nth-child(2):before{display:none}}
@media (max-width:700px){main>section.cf2{padding:40px 0 30px}.cf2 .wrap{padding:0 16px}.cf2-l{grid-template-columns:1fr}.cf2-l>li:after,.cf2-l>li:before{display:none}.cf2-pie>i:not(.cf2-ry){display:none}.cf2:before{width:260px;height:180px}}

.cf-h{display:flex;flex-wrap:wrap;align-items:center;gap:16px 34px;margin:0 0 24px}
.cf-logo{margin:0;padding:0 30px 8px 0;border-bottom:3px solid var(--menta);position:relative}
@media (min-width:900px){.cf-logo{border-right:2px solid var(--line);padding-right:34px}}
.cf-logo img{height:40px;width:auto}
.cf-logo small{display:block;font-size:10px;letter-spacing:.3em;color:#0F5C45;margin-top:6px;font-weight:600}
.cf-tt{flex:1;min-width:260px}
.cf-tt h2{display:flex;align-items:center;gap:14px;font-size:clamp(30px,3.6vw,52px);margin:0 0 8px;line-height:1.05}
.cf-tt h2 em{font-style:normal;color:var(--naranja)}
.cf-tt h2 .cf-tx{color:var(--ink)}
.cf-ib{width:64px;height:64px;border-radius:16px;background:var(--menta);display:grid;place-items:center;flex:none}
.cf-ib .ico{width:38px;height:38px;color:#0F5C45}
.cf-tt>p{margin:0;font-size:clamp(16px,1.4vw,20px)}
.cf-pasos{list-style:none;margin:0;padding:0;display:grid;gap:22px;grid-template-columns:repeat(auto-fit,minmax(min(100%,250px),1fr))}
@media (min-width:1100px){.cf-pasos{grid-template-columns:repeat(4,minmax(0,1fr))}}
.cf-pasos>li{position:relative;background:#fff;border-radius:24px;padding:16px;box-shadow:0 10px 30px rgba(0,21,16,.08);display:flex;flex-direction:column;min-width:0}
@media (min-width:1100px){.cf-pasos>li:not(:last-child):after{content:"";position:absolute;right:-26px;top:47%;width:42px;height:42px;border-radius:50%;background:var(--naranja) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='white' stroke-width='3' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M5 12h14M13 6l6 6-6 6'/%3E%3C/svg%3E") center/22px no-repeat;z-index:2;box-shadow:0 0 0 5px var(--bg)}}
.cf-pasos h3{display:flex;align-items:center;gap:12px;white-space:nowrap;font-size:clamp(18px,1.45vw,23px);margin:4px 0 14px;letter-spacing:-.02em}
.cf-pasos .num{width:44px;height:44px;font-size:22px}
.cf-v{border-radius:18px;overflow:hidden;height:250px;background:#F2F7F4;position:relative}
.cf-v>img{width:100%;height:100%;object-fit:cover}
.cf-pasos>li>p{display:flex;gap:14px;align-items:center;margin:16px 0 4px;font-size:16px;line-height:1.35}
.cf-pasos .ic{width:56px;height:56px}
.cf-pasos .ic .ico{width:30px;height:30px}
.cf-mapa{background:#EDF2EC;background-image:linear-gradient(115deg,transparent 47%,#fff 47%,#fff 49%,transparent 49%),linear-gradient(20deg,transparent 60%,#fff 60%,#fff 61.5%,transparent 61.5%),linear-gradient(160deg,transparent 30%,#F7E9B9 30%,#F7E9B9 32%,transparent 32%),radial-gradient(circle at 80% 30%,#D3EBD6 0 18%,transparent 18%),radial-gradient(circle at 15% 85%,#D3EBD6 0 14%,transparent 14%)}
.mp{position:absolute;width:40px;height:40px;margin:-20px 0 0 -20px;border-radius:50% 50% 50% 0;transform:rotate(-45deg);background:#1E8F5F;border:3px solid #fff;box-shadow:0 4px 10px rgba(0,0,0,.25)}
.mp.sel{width:56px;height:56px;margin:-28px 0 0 -28px;background:var(--naranja);display:grid;place-items:center}
.mp.sel .ico{transform:rotate(45deg);width:28px;height:28px;color:#fff}
.mp-l{position:absolute;left:50%;top:52%;transform:translateX(-50%);background:var(--naranja);color:#fff;font-weight:800;font-size:17px;line-height:1.15;text-align:center;border-radius:12px;padding:8px 14px;max-width:70%}
.cf-cj{list-style:none;margin:0;padding:10px 6px;display:grid;gap:8px;height:100%;align-content:center;background:#fff}
.cf-cj a{display:grid;grid-template-columns:72px minmax(0,1fr) 16px;gap:10px;align-items:center;background:#E6FBF2;border-radius:14px;padding:6px 10px 6px 6px;text-decoration:none}
.cf-f{height:58px;border-radius:10px;overflow:hidden;display:grid;place-items:center;background:linear-gradient(135deg,var(--bosque2),#14523F);color:var(--menta)}
.cf-f img{width:100%;height:100%;object-fit:cover}.cf-f .ico{width:28px;height:28px}
.cf-cj b{display:block;font-size:15px;line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.cf-cj small{white-space:nowrap;font-size:13px;color:var(--muted)}
.cf-cj a>.ico{width:18px;height:18px}
.cf-inm{display:flex;flex-direction:column;height:100%;background:#fff;padding:0 0 10px;text-decoration:none;color:var(--ink)}
.cf-if{position:relative;height:120px;border-radius:14px;overflow:hidden;display:grid;place-items:center;background:linear-gradient(135deg,var(--menta2),#BFF5DF);margin:0 0 8px}
.cf-if img{width:100%;height:100%;object-fit:cover}.cf-if>.ico{width:44px;height:44px;opacity:.4}
.cf-if .badge{font-size:15px;padding:4px 14px}
.cf-fav{position:absolute;top:8px;right:8px;width:36px;height:36px;border-radius:50%;background:#fff;display:grid;place-items:center}
.cf-fav .ico{width:20px;height:20px}
.cf-pr{font-size:22px;padding:0 12px;letter-spacing:-.02em}
.cf-t{padding:0 12px;font-size:16px}
.cf-l{display:flex;align-items:center;gap:6px;padding:0 12px;font-size:14px;color:var(--muted)}
.cf-l .ico{width:16px;height:16px;color:#0F5C45}
.cf-d{display:flex;align-items:center;gap:12px;padding:6px 12px 0;font-size:14px}
.cf-d span{display:inline-flex;align-items:center;gap:6px}.cf-d .ico{width:18px;height:18px}
.cf-d i{width:1px;height:18px;background:var(--line)}
.cf-bar{margin-top:26px;background:linear-gradient(90deg,var(--bosque),#0D3B2C);border-radius:26px;padding:18px 26px;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));align-items:center;color:#fff}
.cf-bar p{margin:0;display:flex;align-items:center;gap:14px;font-size:19px;line-height:1.25}
@media (min-width:1000px){.cf-bar{grid-template-columns:1.4fr 1fr 1fr 1fr}.cf-bar p+p{border-left:1px solid rgba(156,251,215,.3);padding-left:22px}}
.cf-bar .ico{width:48px;height:48px;color:var(--menta);flex:none}
.cf-bt{font-weight:800;font-size:clamp(22px,2.1vw,30px)!important;letter-spacing:-.02em}
.cf-bt .ico{width:60px;height:60px}
.cf-bt em{display:block;font-style:normal;color:var(--menta)}
/* cómo funciona */
.k-cf{background:linear-gradient(180deg,#DDF9EE,#EAFBF4);border-radius:30px;padding:16px;display:grid;gap:16px}
@media (min-width:1100px){.k-cf{grid-template-columns:300px minmax(0,1fr);align-items:stretch}}
.k-cf-i{position:relative;border-radius:24px;overflow:hidden;background:var(--bosque);min-height:420px;color:#fff}
.k-cf-i>img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:30% center;opacity:.55}
.k-cf-i:after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,21,16,.96) 35%,rgba(0,21,16,.55) 70%,rgba(0,21,16,.2))}
.k-cf-tx{position:relative;z-index:1;padding:26px 24px}
.k-cf-tx h2{color:#fff;font-size:clamp(30px,2.8vw,40px);margin:0 0 12px}
.k-cf-tx h2 span,.k-ag-tx h2 span,.k-pp-tx h2 span{color:var(--menta)}
.k-cf-tx p{color:#E3F1EB;font-size:17px;margin:0;max-width:260px}
.burbuja{position:absolute;z-index:1;left:18px;bottom:18px;right:18px;display:flex;align-items:center;gap:12px;background:#fff;color:var(--ink);border-radius:20px;padding:12px 16px;margin:0;box-shadow:var(--shadow);max-width:270px}
.burbuja b{font-size:15px;line-height:1.25}
a.burbuja{text-decoration:none;cursor:pointer;transition:transform .25s cubic-bezier(.34,1.56,.64,1),box-shadow .25s}
a.burbuja:hover{transform:translateY(-4px);box-shadow:0 14px 30px rgba(37,211,102,.35)}
a.burbuja:hover .wa-i{animation:petra-meneo .6s ease}
a.burbuja:hover b{color:#1E8F5F}
.wa-i{width:44px;height:44px;border-radius:50%;background:var(--wa);display:grid;place-items:center;flex:none}
.wa-i svg{width:26px;height:26px;fill:#fff}
.k-pasos{list-style:none;margin:0;padding:0;display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));counter-reset:p}
.k-pasos li{position:relative;min-width:0;background:#fff;border-radius:22px;padding:16px;box-shadow:var(--shadow);display:flex;flex-direction:column}
@media (min-width:1100px){.k-pasos{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media (min-width:1100px){.k-pasos li:not(:last-child):after{content:"›";position:absolute;right:-21px;top:50%;width:28px;height:28px;border-radius:50%;background:var(--naranja);color:#fff;font-weight:800;font-size:22px;line-height:25px;text-align:center;z-index:2}}
.k-pasos h3{display:flex;gap:10px;align-items:flex-start;font-size:16px;line-height:1.2;margin:0 0 12px;min-height:44px}
.num{flex:none;width:36px;height:36px;border-radius:50%;background:var(--naranja);color:#fff;font-weight:800;display:grid;place-items:center;font-size:18px}
.k-img{border-radius:14px;overflow:hidden;aspect-ratio:4/3;background:var(--menta2);display:grid;place-items:center}
.k-img img{width:100%;height:100%;object-fit:cover}
.k-pasos p{display:flex;gap:10px;align-items:flex-start;font-size:14.5px;margin:12px 0 0;line-height:1.35}
.k-pasos p .ico,.k-pasos p svg{width:26px;height:26px;flex:none;color:#0F5C45}
.k-pasos p svg{fill:#0F5C45}
.k-pasos p .ico{fill:none}
.k-tel{background:#fff;border:6px solid var(--bosque);border-bottom:0;border-radius:22px 22px 0 0;align-self:end;display:block;aspect-ratio:auto;height:100%;max-height:170px;margin:0 14px}
.k-tel-h{display:flex;gap:8px;align-items:center;background:#0F5C45;color:#fff;padding:8px 10px}
.k-tel-h .av{width:28px;height:28px;border-radius:50%;background:var(--wa);display:grid;place-items:center}
.k-tel-h .av svg{width:17px;height:17px;fill:#fff}
.k-tel-h b{display:block;font-size:14px;line-height:1.1}.k-tel-h small{font-size:11px;opacity:.85}
.k-tel ul{list-style:none;margin:0;padding:6px;display:grid;gap:5px}
.k-tel li{display:grid;grid-template-columns:20px 1fr 14px;align-items:center;gap:6px;background:var(--bg);border-radius:8px;padding:5px 8px;font-size:13px;font-weight:700}
.k-tel li .ico{width:18px;height:18px;color:#0F5C45}
.k-cal{background:#fff}
.k-cal svg{width:62%;height:auto}
/* propietarios */
.k-pp{background:linear-gradient(180deg,#DDF9EE,#EAFBF4);border-radius:30px;padding:16px;display:grid;gap:16px}
@media (min-width:1100px){.k-pp{grid-template-columns:1.15fr 1fr 1fr;align-items:stretch}}
.k-pp-i,.k-ag-i{position:relative;border-radius:24px;overflow:hidden;background:var(--bosque);min-height:400px;color:#fff;display:flex;align-items:flex-start}
.k-pp-i>img,.k-ag-i>img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:.85}
.k-pp-i:after,.k-ag-i:after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,rgba(0,21,16,.95) 25%,rgba(0,21,16,.55) 60%,rgba(0,21,16,.1))}
.k-pp-tx,.k-ag-tx{position:relative;z-index:1;padding:28px 26px;max-width:340px}
.k-pp-tx h2,.k-ag-tx h2{color:#fff;font-size:clamp(30px,3vw,42px);margin:0 0 14px;line-height:1.05}
.k-pp-tx p,.k-ag-tx p{color:#F0F7F4;font-size:17px;margin:0}
.k-card{background:#fff;border-radius:24px;padding:22px;box-shadow:var(--shadow);color:var(--ink)}
.k-lst{list-style:none;padding:0;margin:0;display:grid}
.k-lst li{display:flex;gap:14px;align-items:center;padding:12px 0;border-bottom:1px solid var(--line);font-size:16px;line-height:1.3}
.k-lst li:last-child{border-bottom:0}
.k-tar{display:flex;flex-direction:column}
.k-tar .pill{align-self:flex-start}
.k-tarifas{list-style:none;padding:0;margin:0 0 14px;display:grid;gap:10px}
.k-tarifas li{display:grid;grid-template-columns:46px 1fr;align-items:center;gap:14px;background:var(--menta2);border-radius:16px;padding:12px 14px}
.k-tarifas .ic{background:transparent;width:56px;height:46px;border-right:1px solid #BFE9D7;border-radius:0}
.k-tarifas .ic .ico{width:34px;height:34px}
.k-tarifas b{display:block;font-size:19px}
.k-tarifas .ic{display:grid!important;place-items:center;border:0!important;box-shadow:none!important;outline:0;background:transparent!important;width:46px!important;height:46px!important;min-width:0!important;padding:0!important;flex:none!important}.k-tarifas .ic::before,.k-tarifas .ic::after{display:none!important}
.k-fin{margin-top:auto;background:var(--bosque);border-radius:18px;padding:10px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.k-fin .fi{display:flex;gap:10px;align-items:center;color:#fff;padding:0 6px;flex:1 1 150px;font-size:14px}
.k-fin .fi .ico{width:34px;height:34px;color:var(--menta)}
.k-fin .fi b{display:block;font-size:16px}
.k-fin .btn{flex:1 1 200px;font-size:15px}
.k-fin .btn svg{fill:#fff}
.vp{background:var(--bg);padding:30px 0 20px!important}
.vp .wrap{max-width:1600px}
.vp-box{display:grid;gap:22px;background:#fff;border-radius:30px;padding:26px;box-shadow:0 10px 30px rgba(0,21,16,.08)}
@media (min-width:1000px){.vp-box{grid-template-columns:minmax(0,.9fr) minmax(0,1.6fr);align-items:center;padding:34px}}
.vp-sello{display:inline-flex;align-items:center;gap:12px;background:var(--bosque);color:var(--menta);border-radius:20px;padding:14px 20px;border:3px solid var(--menta)}
.vp-sello .ico{width:44px;height:44px}
.vp-sello b{font-size:18px;line-height:1.05;color:#fff}
.vp-i h2{font-size:clamp(32px,3.6vw,54px);margin:18px 0 10px;line-height:1.05}
.vp-i h2 em{font-style:normal;color:#1E8F5F}
.vp-i p{margin:0;font-size:clamp(16px,1.4vw,20px)}
.vp-l{list-style:none;margin:0;padding:0;display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}
.vp-l li{background:#E6FBF2;border-radius:20px;padding:18px;display:flex;flex-direction:column;gap:6px}
.vp-l .ico{width:42px;height:42px;color:#0F5C45;background:#fff;border-radius:12px;padding:8px;box-sizing:content-box;margin-bottom:6px}
.vp-l b{font-size:18px}
.vp-l span{font-size:15px;color:var(--muted)}
.vp-l li:only-child{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:20px;row-gap:4px;align-items:center;padding:26px 28px}.vp-l li:only-child .ico{grid-row:span 2;margin:0;width:48px;height:48px}.vp-l li:only-child b{font-size:22px;align-self:end}.vp-l li:only-child span{font-size:17px;align-self:start}
.vp2{padding:34px 0}
.vp2-g{display:grid;grid-template-columns:repeat(2,minmax(0,380px));justify-content:center;gap:clamp(12px,3vw,36px)}
.vp2-g img{display:block;width:100%;height:auto;border-radius:clamp(16px,2vw,28px);transition:transform .35s cubic-bezier(.34,1.56,.64,1),filter .3s}
@media (max-width:560px){.vp2-g{grid-template-columns:minmax(0,360px)}}
.vp2-g picture:hover img{transform:translateY(-6px) rotate(-1deg);filter:drop-shadow(0 18px 30px rgba(0,21,16,.18))}
/* verificación v2: igual al mockup (texto a la izquierda, sellos a la derecha, fondo crema con edificios) */
.vp2{position:relative;overflow:hidden;background:#FBF8F1;padding:70px 0 150px!important}
.vp2:after{content:"";position:absolute;left:-2%;right:-2%;bottom:-1px;height:110px;background:var(--bg);border-radius:60% 60% 0 0/100% 100% 0 0;pointer-events:none;z-index:1}
.vp2-dz{position:absolute;left:0;bottom:66px;width:min(29vw,450px);height:auto;opacity:.75;filter:saturate(.75);pointer-events:none;-webkit-mask-image:linear-gradient(to right,#000 55%,transparent 100%),linear-gradient(to top,#000 70%,transparent);-webkit-mask-composite:source-in;mask-image:linear-gradient(to right,#000 55%,transparent 100%),linear-gradient(to top,#000 70%,transparent);mask-composite:intersect}
.vp2-dd{position:absolute;right:0;bottom:60px;width:min(12vw,200px);height:auto;opacity:.8;filter:saturate(.75);pointer-events:none;-webkit-mask-image:linear-gradient(to left,#000 50%,transparent);mask-image:linear-gradient(to left,#000 50%,transparent)}
.vp2-in{position:relative;z-index:2;max-width:1360px;display:grid;grid-template-columns:minmax(0,370px) minmax(0,1fr);align-items:center;gap:clamp(24px,3.5vw,56px)}
.vp2-t{padding-bottom:150px}
.vp2-pill{display:inline-flex;align-items:center;gap:8px;background:#EEF8D2;color:#0B3B2C;font-weight:700;font-size:16px;border-radius:999px;padding:8px 16px 8px 12px}
.vp2-pill .ico{width:22px;height:22px;color:#0B3B2C}
.vp2-t h2{font-size:clamp(34px,3.3vw,52px);line-height:1.08;letter-spacing:-.02em;color:#0F2A22;margin:28px 0 18px;font-weight:800}
.vp2-bar{display:block;width:80px;height:6px;border-radius:6px;background:#1E8F5F;margin:0 0 22px}
.vp2-t p{font-size:clamp(18px,1.5vw,23px);line-height:1.35;color:#2B3833;margin:0}
.vp2 .vp2-g{grid-template-columns:repeat(2,minmax(0,420px));justify-content:start;gap:clamp(16px,2.2vw,34px)}
.vp2 .vp2-g img{border-radius:clamp(18px,2.2vw,32px);filter:drop-shadow(0 16px 30px rgba(20,40,20,.12))}
@media (max-width:1079px){.vp2{padding:40px 0 70px!important}.vp2-in{grid-template-columns:1fr}.vp2-t{padding-bottom:0;text-align:center}.vp2-bar{margin:0 auto 18px}.vp2 .vp2-g{justify-content:center}.vp2-dz{opacity:.5;width:60vw}.vp2-dd{display:none}.vp2:after{height:60px}}
@media (max-width:560px){.vp2 .vp2-g{grid-template-columns:minmax(0,360px)}.vp2-dz{display:none}}

/* agentes v4: igual al mockup 11 */
main>section.ag4{margin:clamp(40px,5vw,80px) 0;padding:60px 0 70px!important;background:#F8F6EE;position:relative;overflow:hidden;isolation:isolate}
.ag4:before{content:"";position:absolute;right:-110px;top:-120px;width:300px;height:260px;border-radius:50%;background:#0B3B2C;z-index:-1}
.ag4:after{content:"";position:absolute;right:-140px;bottom:-170px;width:420px;height:280px;border-radius:50%;background:#B6F23A;transform:rotate(-15deg);z-index:-1}
.ag4-in{max-width:1560px;display:grid;grid-template-columns:minmax(0,44fr) minmax(0,56fr);gap:clamp(24px,3vw,56px);align-items:center}
.ag4-f{position:relative;height:clamp(460px,46vw,700px)}
.ag4-f img{width:100%;height:100%;object-fit:cover;object-position:50% 25%;border-radius:46% 54% 42% 58%/30% 38% 62% 70%;box-shadow:-14px -10px 0 #B6F23A}
.ag4-ry{position:absolute;right:6%;top:12%;width:70px;height:60px}
.ag4-ry:before,.ag4-ry:after,.ag4-ry i{content:"";position:absolute;width:8px;border-radius:4px;background:#B6F23A}
.ag4-ry:before{height:34px;left:0;top:0;transform:rotate(-10deg)}.ag4-ry:after{height:34px;left:28px;top:6px;transform:rotate(35deg)}
.ag4-pill{display:inline-flex;align-items:center;gap:12px;background:#D9F59C;color:#0B3B2C;font-weight:800;font-size:clamp(16px,1.3vw,21px);padding:12px 26px;border-radius:999px}
.ag4-pill .ico{width:28px;height:28px}
.ag4 h2{font-size:clamp(42px,4.8vw,82px);line-height:1;letter-spacing:-.035em;color:#0B3B2C;margin:26px 0 22px}
.ag4 h2 em{font-style:normal;color:#1E9A2E;display:block}
.ag4-tx>p{font-size:clamp(18px,1.6vw,26px);line-height:1.35;color:#17221E;margin:0 0 34px;max-width:680px}
.ag4-l{list-style:none;margin:0 0 40px;padding:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:clamp(12px,1.4vw,22px)}
.ag4-l li{background:#EAF8D6;border-radius:24px;padding:22px 14px;text-align:center;display:flex;flex-direction:column;align-items:center;gap:12px;color:#0B1A14;font-size:clamp(15px,1.25vw,20px);line-height:1.25;transition:transform .25s,box-shadow .25s}
.ag4-l li:hover{transform:translateY(-5px);box-shadow:0 14px 30px rgba(20,40,20,.1)}
.ag4-l .ico{width:58px;height:58px;color:#0B3B2C;stroke-width:1.6}
.ag4-l b{display:block;font-weight:800}
.ag4-btn{display:inline-flex;align-items:center;gap:20px;background:#F26A1E;color:#fff;text-decoration:none;font-weight:800;font-size:clamp(20px,1.8vw,30px);padding:20px 44px;border-radius:999px;box-shadow:0 14px 30px rgba(242,106,30,.3);transition:transform .2s,background .2s;margin-left:clamp(0px,6vw,100px)}
.ag4-btn:hover{transform:translateY(-3px);background:#DC5A10}
.ag4-btn svg{width:40px;height:40px;flex:none}.ag4-btn svg:last-child{width:32px;height:32px}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.ag4:before,.ag4:after{transition:transform .6s ease-out}
.ag4:before{transform:translate(calc(var(--sx,0) * -18px),calc(var(--sy,0) * -14px))}
.ag4:after{transform:rotate(-15deg) translate(calc(var(--sx,0) * 22px),calc(var(--sy,0) * 16px))}
.ag4-f img{transition:transform .4s ease-out,box-shadow .4s ease-out;transform:translate(calc(var(--fx,0) * 10px),calc(var(--fy,0) * 8px));box-shadow:calc(-14px - var(--fx,0) * 16px) calc(-10px - var(--fy,0) * 14px) 0 #B6F23A}
.ag4-f:hover img{animation:ag-blob 4s ease-in-out infinite}
.ag4-f:hover .ag4-ry{animation:ag-ry .6s ease 2}
.ag4-pill{transition:transform .35s cubic-bezier(.2,.8,.3,1.6),background .3s}
.ag4-pill:hover{transform:rotate(-2deg) scale(1.05);background:#C5F249}
.ag4-pill:hover .ico{animation:ag-salta .7s ease}
.ag4 h2 em{background:linear-gradient(90deg,#1E9A2E,#7BD94A,#1E9A2E) 0 0/200% 100%;-webkit-background-clip:text;background-clip:text}
.ag4 h2:hover em{color:transparent;animation:ag-brillo 1.4s linear infinite}
.ag4-l li{transform:perspective(800px) translateY(var(--ty,0)) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));transition:transform .25s ease-out,background .3s,box-shadow .35s,opacity .3s!important;cursor:default}
.ag4-l:hover li:not(:hover){opacity:.6}
.ag4-l li:hover{--ty:-10px;transform:perspective(800px) translateY(var(--ty)) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));background:#C5F249;box-shadow:0 22px 40px rgba(20,40,20,.16)}
.ag4-l li:nth-child(1):hover .ico{animation:ag-salta .7s ease}
.ag4-l li:nth-child(2):hover .ico{animation:ag-flip .8s ease}
.ag4-l li:nth-child(3):hover .ico{animation:ag-mano .7s ease}
.ag4-l li:nth-child(4):hover .ico{animation:ag-gira .9s cubic-bezier(.2,.8,.3,1.3)}
.ag4-btn{position:relative;overflow:hidden;isolation:isolate;transition:transform .3s cubic-bezier(.2,.8,.3,1.4),box-shadow .3s,background .3s}
.ag4-btn:before{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;z-index:-1;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:skewX(-20deg);animation:ag-sh 4s 1s infinite}
.ag4-btn:hover{transform:translateY(-4px) scale(1.02);box-shadow:0 20px 40px rgba(242,106,30,.45),0 0 0 7px rgba(242,106,30,.18)}
.ag4-btn:hover svg:first-child{animation:ag-salta .7s ease}
.ag4-btn:hover svg:last-child{animation:ag-fl .8s ease infinite}
@keyframes ag-blob{0%,100%{border-radius:46% 54% 42% 58%/30% 38% 62% 70%}33%{border-radius:56% 44% 52% 48%/38% 30% 70% 62%}66%{border-radius:40% 60% 46% 54%/26% 44% 56% 74%}}
@keyframes ag-ry{50%{transform:scale(1.4) rotate(-8deg);opacity:.5}}
@keyframes ag-salta{30%{transform:translateY(-8px) scale(1.1)}55%{transform:translateY(0) scaleY(.9)}75%{transform:translateY(-3px)}}
@keyframes ag-brillo{to{background-position:-200% 0}}
@keyframes ag-flip{50%{transform:rotateY(180deg) scale(1.1)}100%{transform:rotateY(360deg)}}
@keyframes ag-mano{20%{transform:rotate(-12deg)}40%{transform:rotate(10deg)}60%{transform:rotate(-8deg)}80%{transform:rotate(5deg)}}
@keyframes ag-gira{to{transform:rotate(360deg) scale(1)}50%{transform:rotate(180deg) scale(1.2)}}
@keyframes ag-sh{0%,100%{left:-60%}30%{left:130%}}
@keyframes ag-fl{50%{transform:translateX(6px)}}
}
@media (max-width:1100px){.ag4-in{grid-template-columns:1fr}.ag4-f{height:460px;max-width:520px;margin:0 auto;width:100%}.ag4-l{grid-template-columns:repeat(2,1fr)}.ag4-btn{margin-left:0}}
@media (max-width:560px){main>section.ag4{padding:36px 0 50px!important}.ag4-f{height:380px}.ag4-btn{padding:16px 24px;gap:12px}.ag4-btn svg{width:30px;height:30px}}
/* propietarios v4: igual al mockup 9 */
main>section.pp4{margin-top:clamp(40px,5vw,80px);display:grid;grid-template-columns:minmax(0,51fr) minmax(0,49fr);padding:0!important;background:#F8F6EE;position:relative;overflow:hidden;isolation:isolate}
.pp4:after{content:"";position:absolute;right:-120px;bottom:-150px;width:260px;height:220px;border-radius:50%;background:#B6F23A;z-index:-1}
.pp4-izq{position:relative;background:linear-gradient(160deg,#0B3B2C,#0E4A33);border-radius:0 0 46% 0/0 0 30% 0;min-height:820px;overflow:hidden;isolation:isolate}
.pp4-izq:after{content:"";position:absolute;left:-80px;bottom:-120px;width:420px;height:200px;border-radius:50%;background:#B6F23A;z-index:3}
.pp4-foto{position:absolute;right:0;top:0;bottom:0;width:47%;z-index:0;border-radius:70% 0 0 0/36% 0 0 0;overflow:hidden;box-shadow:-26px 0 0 #B6F23A}
.pp4-foto img{width:100%;height:100%;object-fit:cover;object-position:80% 35%}
.pp4-tx{position:relative;z-index:2;padding:70px 0 120px clamp(24px,3vw,48px);max-width:min(470px,50%)}
.pp4-ib{display:inline-grid;place-items:center;width:116px;height:70px;border-radius:26px;background:#C5F249;color:#0B3B2C;margin-bottom:22px}
.pp4-ib .ico{width:44px;height:44px;stroke-width:2.2}
.pp4-ry{position:absolute;right:-30px;top:40px;width:70px;height:60px}
.pp4-ry:before,.pp4-ry:after{content:"";position:absolute;width:7px;border-radius:4px;background:#C5F249}
.pp4-ry:before{height:30px;left:28px;top:0;transform:rotate(25deg)}
.pp4-ry:after{height:30px;left:46px;top:26px;transform:rotate(70deg)}
.pp4 h2{color:#fff;font-size:clamp(36px,3.7vw,64px);line-height:1;letter-spacing:-.035em;margin:0 0 26px}
.pp4 h2 em{font-style:normal;color:#C5F249;font-size:.86em;display:inline-block}
.pp4-tx>p{color:#E6F0EA;font-size:clamp(18px,1.55vw,25px);line-height:1.3;margin:0 0 36px}
.pp4-btn{display:inline-flex;align-items:center;gap:18px;background:#EE6A3C;color:#fff;text-decoration:none;font-weight:800;font-size:clamp(19px,1.6vw,26px);line-height:1.15;padding:18px 30px 18px 28px;border-radius:999px;box-shadow:0 14px 30px rgba(0,0,0,.25);transition:transform .2s,background .2s}
.pp4-btn:hover{transform:translateY(-3px);background:#DC5A2D}
.pp4-btn>.ico{width:54px;height:54px;flex:none}
.pp4-btn span{white-space:nowrap}
.pp4-btn .fl,.pp4-fin .fl{width:26px;height:26px;flex:none;align-self:flex-end;margin-bottom:4px}
.pp4-der{padding:46px clamp(20px,2.6vw,40px) 56px clamp(16px,2vw,30px);display:flex;flex-direction:column;justify-content:center}
.pp4-card{background:#FDFCF7;border-radius:34px;padding:0 26px 14px;box-shadow:0 16px 40px rgba(20,40,20,.08)}
.pp4-pill{display:inline-block;background:#D3F28A;color:#0B3B2C;font-size:clamp(26px,2.3vw,38px);font-weight:900;letter-spacing:-.02em;padding:8px 30px;border-radius:999px;margin:0;transform:translateY(-12px)}
.pp4-pt{font-size:clamp(22px,1.9vw,30px);padding:6px 24px;align-self:flex-start;margin-top:32px;transform:none}
.pp4-por{list-style:none;margin:6px 0 0;padding:0;display:grid;grid-template-columns:1fr 1fr}
.pp4-por li{display:flex;gap:16px;align-items:center;padding:16px 14px}
.pp4-por li:nth-child(odd){border-right:1.5px solid #E4E8DC}
.pp4-por li:nth-child(-n+2){border-bottom:1.5px solid #E4E8DC}
.pp4 .ic{flex:none;width:86px;height:86px;min-width:0;padding:0;border:0;box-shadow:none;border-radius:24px;background:#E6F6D6;display:grid;place-items:center;color:#0B3B2C}
.pp4 .ic .ico,.pp4 .ic svg{width:50px;height:50px}
.pp4 .ic svg:not(.ico){fill:#0B3B2C}
.pp4-por b{display:block;font-size:clamp(19px,1.5vw,25px);line-height:1.08;color:#0B1A14;letter-spacing:-.01em;margin-bottom:6px}
.pp4-por li>span:last-child{font-size:clamp(15px,1.15vw,19px);line-height:1.25;color:#2A3530}
.pp4-tar{list-style:none;margin:14px 0 0;padding:0;display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.pp4-tar li{background:#FDFCF7;border:2px solid #D8EFD0;border-radius:26px;padding:20px 22px;font-size:clamp(16px,1.3vw,21px);line-height:1.25;color:#1F2A26}
.pp4-tar li:not(:first-child){text-align:center}
.pp4-tar b{display:flex;align-items:center;gap:10px;font-size:clamp(20px,1.75vw,28px);font-weight:900;color:#0B1A14;margin-bottom:12px;letter-spacing:-.01em}
.pp4-tar li:not(:first-child) b{justify-content:center}
.pp4-tar li:nth-child(2) b{font-size:clamp(17px,1.4vw,22px)}
.pp4-tar b .ico{width:36px;height:36px;flex:none}
.pp4-fin{margin-top:36px;background:#0B3B2C;border-radius:30px;padding:16px 16px 16px 36px;display:flex;align-items:center;gap:24px}
.pp4-fin .fi{display:flex;align-items:center;gap:22px;color:#fff;font-weight:800;font-size:clamp(17px,1.4vw,23px);line-height:1.15;padding-right:24px;border-right:2px solid rgba(255,255,255,.35)}
.pp4-fin .fi .ico{width:52px;height:52px}
.pp4-fin a{flex:1;display:flex;align-items:center;gap:14px;background:#EE6A3C;color:#fff;text-decoration:none;font-weight:800;font-size:clamp(14px,1.1vw,19px);white-space:nowrap;min-width:0;line-height:1.15;padding:14px 24px;border-radius:999px;transition:transform .2s,background .2s}
.pp4-fin a:hover{background:#DC5A2D;transform:translateY(-2px)}
.pp4-fin .wa-i svg{width:42px;height:42px;fill:#fff}
.pp4-fin a>span:not(.wa-i){flex:1}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.pp4-ib{transition:transform .4s cubic-bezier(.2,.8,.3,1.6),background .3s}
.pp4-tx:hover .pp4-ib{transform:rotate(-6deg) scale(1.08);background:#D6FF5C}
.pp4-tx:hover .pp4-ib .ico{animation:pp-salta .7s ease}
.pp4 h2 em{background:linear-gradient(90deg,#C5F249,#F4FFB0,#C5F249) 0 0/200% 100%;-webkit-background-clip:text;background-clip:text}
.pp4-tx:hover h2 em{color:transparent;animation:pp-brillo 1.4s linear infinite}
.pp4-tx:hover .pp4-ry{animation:pp-ry .6s ease 2}
.pp4-foto img{transition:transform .4s ease-out;transform:scale(1.06) translate(var(--px,0),var(--py,0))}
.pp4-izq:hover .pp4-foto{animation:pp-borde 1.6s ease-in-out infinite}
.pp4-izq:hover .pp4-foto img{transform:scale(1.12) translate(var(--px,0),var(--py,0))}
.pp4-izq:after{transition:transform .6s cubic-bezier(.2,.8,.3,1.3)}
.pp4-izq:hover:after{transform:translateY(-14px) scale(1.04)}
.pp4-btn{position:relative;overflow:hidden;isolation:isolate;transition:transform .3s cubic-bezier(.2,.8,.3,1.4),box-shadow .3s,background .3s}
.pp4-btn:before,.pp4-fin a:before{content:"";position:absolute;top:0;bottom:0;left:-60%;width:40%;z-index:-1;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:skewX(-20deg);animation:pp-sh 4s 1s infinite}
.pp4-btn:hover{transform:translateY(-4px) scale(1.02);box-shadow:0 18px 36px rgba(238,106,60,.45),0 0 0 6px rgba(238,106,60,.18)}
.pp4-btn:hover>.ico{animation:pp-sube .6s ease}
.pp4-btn:hover .fl,.pp4-fin a:hover .fl{animation:pp-fl .8s ease infinite}
.pp4-card{transition:box-shadow .35s}
.pp4-card:hover{box-shadow:0 24px 54px rgba(20,40,20,.14)}
.pp4-pill{transition:transform .35s cubic-bezier(.2,.8,.3,1.6),background .3s}
.pp4-pill:hover{background:#C5F249;transform:translateY(-12px) rotate(-2deg) scale(1.04)}
.pp4-pt:hover{transform:rotate(-2deg) scale(1.04)}
.pp4-por li{position:relative;border-radius:22px;transition:background .3s,transform .3s,opacity .3s;cursor:default}
.pp4-por:hover li:not(:hover){opacity:.55}
.pp4-por li:hover{background:#F1FADF;transform:translateY(-3px)}
.pp4 .ic{transition:background .3s,transform .4s cubic-bezier(.2,.8,.3,1.6)}
.pp4-por li:hover .ic{background:#C5F249;transform:rotate(-8deg) scale(1.08)}
.pp4-por li:nth-child(1):hover .ic>*{animation:pp-diana .9s ease}
.pp4-por li:nth-child(2):hover .ic>*{animation:pp-ring .8s ease}
.pp4-por li:nth-child(3):hover .ic>*{animation:pp-salta .7s ease}
.pp4-por li:nth-child(4):hover .ic>*{animation:pp-sube .7s ease}
.pp4-tar li{transform:perspective(800px) translateY(var(--ty,0)) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));transition:transform .25s ease-out,border-color .3s,box-shadow .35s,background .35s;cursor:default}
.pp4-tar li:hover{--ty:-8px;border-color:#9EE35A;background:linear-gradient(160deg,#FDFCF7,#EEF9D9);box-shadow:0 20px 36px rgba(20,40,20,.14)}
.pp4-tar b .ico{transition:transform .5s cubic-bezier(.2,.8,.3,1.4)}
.pp4-tar li:nth-child(1):hover b .ico{animation:pp-llave .8s ease}
.pp4-tar li:nth-child(2):hover b .ico{transform:rotate(180deg)}
.pp4-tar li:nth-child(3):hover b .ico{animation:pp-ring .8s ease}
.pp4-tar li>span{display:inline-block;transition:transform .35s cubic-bezier(.2,.8,.3,1.6)}
.pp4-tar li:hover>span{transform:scale(1.06)}
.pp4-fin{transition:transform .3s,box-shadow .35s}
.pp4-fin:hover{transform:translateY(-3px);box-shadow:0 18px 36px rgba(11,59,44,.3)}
.pp4-fin .fi .ico{transition:transform .6s}
.pp4-fin:hover .fi .ico{transform:rotateY(360deg)}
.pp4-fin a{position:relative;overflow:hidden;isolation:isolate}
.pp4-fin a:hover .wa-i svg{animation:pp-ring .7s ease}
@keyframes pp-salta{30%{transform:translateY(-8px) scale(1.1)}55%{transform:translateY(0) scaleY(.9)}75%{transform:translateY(-3px)}}
@keyframes pp-brillo{to{background-position:-200% 0}}
@keyframes pp-ry{50%{transform:scale(1.4);opacity:.5}}
@keyframes pp-sh{0%,100%{left:-60%}30%{left:130%}}
@keyframes pp-sube{40%{transform:translateY(-6px) scaleY(1.1)}}
@keyframes pp-fl{50%{transform:translateX(6px)}}
@keyframes pp-diana{25%{transform:scale(.8)}50%{transform:scale(1.2)}75%{transform:scale(.95)}}
@keyframes pp-ring{15%{transform:rotate(-16deg) scale(1.1)}30%{transform:rotate(14deg) scale(1.1)}45%{transform:rotate(-10deg)}60%{transform:rotate(6deg)}}
@keyframes pp-borde{50%{box-shadow:-26px 0 0 #D6FF5C,-26px 0 26px rgba(197,242,73,.6)}}
@keyframes pp-llave{30%{transform:rotate(-35deg)}60%{transform:rotate(15deg)}}
}
@media (max-width:1200px){main>section.pp4{grid-template-columns:1fr}.pp4-izq{min-height:640px;border-radius:0 0 40% 0/0 0 14% 0}.pp4-der{padding:40px 20px}}
@media (max-width:700px){.pp4-izq{min-height:0}.pp4-foto{position:relative;width:100%;height:340px}.pp4-foto{border-radius:0;box-shadow:none}.pp4-tx{max-width:none;padding:40px 20px 20px}.pp4-ry{left:auto;right:20px}.pp4-izq:before{display:none}.pp4-por{grid-template-columns:1fr}.pp4-por li{border-right:0!important;border-bottom:1.5px solid #E4E8DC}.pp4-tar{grid-template-columns:1fr}.pp4-fin{flex-direction:column;padding:20px;align-items:stretch}.pp4-fin .fi{border-right:0;padding:0}.pp4 .ic{width:64px;height:64px}.pp4 .ic .ico,.pp4 .ic svg{width:36px;height:36px}.pp4-btn span{white-space:normal}}

/* verificación v3: tarjetas en HTML igual al mockup 8 */
.vp3{isolation:isolate;padding:56px 0 46px!important;background:#FBF8F1}
.vp3:after{display:none}
.vp3:before{display:none}
.vp3 .vp2-in{max-width:1500px;grid-template-columns:minmax(0,420px) minmax(0,430px) minmax(0,430px);gap:clamp(20px,2.6vw,40px);align-items:start}
.vp3 .vp2-t{padding:0 0 60px}
.vp3 .vp2-t h2{font-size:clamp(38px,3.7vw,62px);color:#0B3B2C;line-height:1.04;letter-spacing:-.03em;margin:30px 0 20px}
.vp3 .vp2-t h2 em{font-style:normal;color:#1E9A2E;font-size:1.2em}
.vp3 .vp2-bar{background:linear-gradient(90deg,#0E6B3F,#8FD12E);width:90px}
.vp3-ry{position:relative;display:inline-block;width:46px;height:46px;margin-left:14px;vertical-align:middle}
.vp3-ry:before,.vp3-ry:after{content:"";position:absolute;width:7px;border-radius:4px;background:#EE7A2F}
.vp3-ry:before{height:22px;left:12px;top:0;transform:rotate(28deg)}
.vp3-ry:after{height:24px;left:22px;top:18px;transform:rotate(75deg)}
.vp3-c{position:relative;border-radius:34px;background:#FFFDF8;overflow:hidden;min-height:520px;margin-top:34px;box-shadow:0 22px 46px rgba(20,40,20,.14)}
.vp3-g{border:12px solid #0B3B2C;border-top-width:70px}
.vp3-v{border:7px solid #F2C40F;padding-top:70px;text-align:center}
.vp3-sello{position:absolute;left:50%;transform:translateX(-50%);top:-58px;display:flex;align-items:center;gap:16px;background:#0B3B2C;color:#fff;border-radius:999px;padding:12px 30px 12px 18px;border:5px solid #1E9A2E;box-shadow:0 8px 20px rgba(0,0,0,.2);white-space:nowrap;z-index:2}
.vp3-v .vp3-sello{top:-38px;border-color:#F2C40F}
.vp3-c{overflow:visible}
.vp3-se{width:56px;height:56px;color:#fff;flex:none}
.vp3-v .vp3-se{color:#F2C40F}
.vp3-sello small{display:block;font-size:clamp(17px,1.4vw,22px);font-weight:500;line-height:1}
.vp3-sello b{display:block;font-size:clamp(30px,2.6vw,42px);font-weight:900;line-height:1;letter-spacing:-.01em}
.vp3-ry2{position:absolute;right:30px;top:-74px;margin:0}.vp3-ry2:before,.vp3-ry2:after{background:#C5F249}
.vp3-ry3{position:absolute;right:20px;top:-60px;margin:0}.vp3-ry3:before,.vp3-ry3:after{background:#F2C40F}
.vp3-l{list-style:none;margin:0;padding:24px 26px 90px;display:grid;gap:0}
.vp3-l li{display:flex;gap:20px;align-items:center;padding:18px 0;border-bottom:1px solid #E6E9DF}
.vp3-l li:last-child{border-bottom:0}
.vp3-l .ic,.vp3-b .ic{padding:0;min-width:0;border:0;box-shadow:none;box-sizing:border-box;flex:none;width:80px;height:80px;border-radius:22px;background:#E9F6DE;display:grid;place-items:center;flex:none;color:#0B3B2C}
.vp3-l .ic .ico{width:44px;height:44px}
.vp3-l b{display:block;font-size:clamp(19px,1.45vw,24px);color:#0B1A14;font-weight:800;margin-bottom:4px}
.vp3-l li>span:last-child{font-size:clamp(15px,1.1vw,17px);line-height:1.3;color:#1F2A26}
.vp3-ola{position:absolute;left:0;right:0;bottom:0;height:80px;border-radius:0 0 22px 22px;background:linear-gradient(170deg,transparent 40%,#0B3B2C 41%);overflow:hidden}
.vp3-ola:before{content:"";position:absolute;right:-10%;bottom:30px;width:70%;height:60px;border-radius:50%;background:#8FD12E;transform:rotate(-10deg);z-index:-1}
.vp3-g .vp3-ola{border-radius:0 0 22px 22px;background:radial-gradient(120% 90% at 30% 120%,#0B3B2C 60%,transparent 61%),linear-gradient(170deg,transparent 45%,#8FD12E 46%)}
.vp3-v .vp3-ola{border-radius:0 0 27px 27px;background:radial-gradient(120% 90% at 30% 120%,#0B3B2C 60%,transparent 61%),linear-gradient(170deg,transparent 45%,#F2C40F 46%)}
.vp3-ola:before{display:none}
.vp3-cal{display:grid;place-items:center;width:110px;height:110px;margin:6px auto 18px;border-radius:28px;background:#E9F6DE;color:#0B1A14}
.vp3-cal svg{width:70px;height:70px}
.vp3-v h3{font-size:clamp(34px,3vw,48px);line-height:1.05;letter-spacing:-.02em;color:#0B1A14;margin:0 22px 22px;font-weight:900}
.vp3-v h3 em{font-style:normal;background:linear-gradient(transparent 55%,#C5F249 55%,#C5F249 92%,transparent 92%);padding:0 .1em}
.vp3-v p{font-size:clamp(17px,1.35vw,21px);line-height:1.3;color:#1F2A26;margin:0 36px 110px;text-align:left}
.vp3>.wrap:last-child{max-width:1540px;position:relative;z-index:2}
.vp3-b{position:relative;z-index:2;list-style:none;margin:40px auto 0;max-width:1500px;background:#FBFDF6;border-radius:44px;padding:20px 28px;display:grid;grid-template-columns:repeat(4,1fr);box-shadow:0 20px 44px rgba(20,40,20,.12)}
.vp3-b li{display:flex;align-items:center;gap:14px;padding:0 20px;min-width:0}
.vp3-b li+li{border-left:2px solid #CFEA9F}
.vp3-b .ic{width:62px;height:62px;border-radius:18px}.vp3-b .ic .ico{width:36px;height:36px}
.vp3-b b{display:block;font-size:clamp(16px,1.25vw,21px);color:#0B1A14;letter-spacing:-.01em;line-height:1.2;white-space:nowrap}
.vp3-b li>span:last-child{font-size:clamp(14px,1.05vw,17px);line-height:1.3;color:#1F2A26}
.vp3 .vp2-dz{bottom:110px}.vp3 .vp2-dd{bottom:100px;width:min(16vw,260px)}
.vp-ed{display:block;height:auto;overflow:visible}
.vp-ed .vw{transition:fill .35s,opacity .35s}
.vp-ed .vt{transform-box:fill-box;transform-origin:50% 100%}
@media (min-width:1080px) and (hover:hover) and (prefers-reduced-motion:no-preference){
.vp-ed{transition:transform .6s cubic-bezier(.2,.8,.3,1.3),filter .5s,opacity .5s;transform-origin:50% 100%}
.vp-ed.on{filter:saturate(1.1) drop-shadow(0 0 22px rgba(242,196,15,.35));opacity:1;transform:scaleY(1.04)}
.vp-ed.on .vw{fill:#FFD84A;opacity:1;transition-delay:var(--d,0s)}
.vp-ed .vw.cerca{fill:#FFF3B0!important;transition-delay:0s!important}
.vp-ed.on .vt{animation:vp-arbol 1.6s ease-in-out infinite;animation-delay:var(--d,0s)}
.vp3 .vp2-pill{transition:background .3s,transform .3s}
.vp3 .vp2-pill:hover{background:#C5F249;transform:translateY(-2px)}
.vp3 .vp2-pill:hover .ico{animation:vp-gira .7s ease}
.vp3 .vp2-t h2 em{display:inline-block;transition:transform .35s cubic-bezier(.2,.8,.3,1.6),color .35s}
.vp3 .vp2-t:hover h2 em{transform:scale(1.06) rotate(-2deg);color:#17B23A}
.vp3 .vp2-t:hover .vp3-ry{animation:vp-rayo .6s ease 2}
.vp3 .vp2-bar{transition:width .5s cubic-bezier(.2,.8,.3,1.3)}
.vp3 .vp2-t:hover .vp2-bar{width:180px}
.vp3-c{transition:transform .25s ease-out,box-shadow .35s;transform:perspective(900px) rotateX(var(--rx,0deg)) rotateY(var(--ry,0deg));will-change:transform}
.vp3-c:hover{box-shadow:0 34px 60px rgba(20,40,20,.22)}
.vp3-c:hover .vp3-sello{animation:vp-sello .6s cubic-bezier(.2,.8,.3,1.5)}
.vp3-c:hover .vp3-se{animation:vp-gira 1s ease}
.vp3-c:hover .vp3-ry{animation:vp-rayo .6s ease 2}
.vp3-l li{transition:transform .3s,background .3s;border-radius:18px}
.vp3-l li .ic,.vp3-b .ic{transition:background .3s,transform .35s cubic-bezier(.2,.8,.3,1.6),color .3s}
.vp3-l li:hover{transform:translateX(8px)}
.vp3-l li:hover .ic,.vp3-b li:hover .ic{background:#C5F249;transform:rotate(-8deg) scale(1.08)}
.vp3-l li:hover .ic .ico,.vp3-b li:hover .ic .ico{animation:vp-salto .6s ease}
.vp3-cal{transition:background .3s,transform .35s cubic-bezier(.2,.8,.3,1.6)}
.vp3-v:hover .vp3-cal{background:#F2C40F;transform:rotate(-6deg) scale(1.06)}
.vp3-cal path{stroke-dasharray:60;stroke-dashoffset:0}
.vp3-v:hover .vp3-cal path{animation:vp-traza .9s ease}
.vp3-v h3 em{background-repeat:no-repeat!important;background-size:100% 100%}
.vp3-v:hover h3 em{animation:vp-marca .7s ease}
.vp3-b li{transition:transform .3s,opacity .3s;cursor:default}
.vp3-b:hover li:not(:hover){opacity:.55}
.vp3-b li:hover{transform:translateY(-4px)}
@keyframes vp-arbol{0%,100%{transform:rotate(0)}30%{transform:rotate(-4deg)}70%{transform:rotate(4deg)}}
@keyframes vp-gira{to{transform:rotate(360deg)}}
@keyframes vp-rayo{50%{transform:scale(1.35) rotate(-8deg);opacity:.6}}
@keyframes vp-sello{40%{transform:translateX(-50%) translateY(-8px) scale(1.06)}100%{transform:translateX(-50%)}}
@keyframes vp-salto{40%{transform:translateY(-5px) scale(1.12)}}
@keyframes vp-traza{from{stroke-dashoffset:60}to{stroke-dashoffset:0}}
@keyframes vp-marca{from{background-size:0 100%}to{background-size:100% 100%}}
}
@media (max-width:1300px){.vp3 .vp2-in{grid-template-columns:repeat(2,minmax(0,430px));justify-content:center}.vp3 .vp2-t{grid-column:1/-1;padding:0;text-align:center;max-width:760px;margin:0 auto}.vp3 .vp2-bar{margin:0 auto 18px}.vp3-b{grid-template-columns:repeat(2,1fr);gap:18px 0;margin-top:40px}.vp3-b li:nth-child(3){border-left:0}}
@media (max-width:760px){.vp3 .vp2-in{grid-template-columns:minmax(0,430px)}.vp3-c{min-height:0;margin-top:70px}.vp3-b{grid-template-columns:1fr;border-radius:30px;padding:20px}.vp3-b li{border-left:0!important;padding:6px 0}.vp3-sello{padding:10px 22px 10px 14px}}

/* ofertas: encabezado como el mockup */
/* ofertas v2: igual al mockup (carrusel con flechas y puntos) */
#ofertas{background:#FBF8F1;padding:50px 0 44px!important;--og:24px}
#ofertas .wrap{max-width:1500px;padding:0 24px}
#ofertas .rec-h{align-items:center;margin-bottom:46px}
#ofertas .rec-h>div:not(.of-fs){flex:1;min-width:0;border-left:2px solid #0F2A22}
#ofertas .rec-ib{background:#EAF5E6;box-shadow:0 8px 22px rgba(11,59,44,.06);border-radius:24px;width:clamp(70px,6.5vw,104px);height:clamp(70px,6.5vw,104px)}
#ofertas .rec-ib .ico{color:#138A3A;width:66%;height:66%;stroke-width:2.4}
#ofertas .rec-h h2{color:#0F1A16}
#ofertas .rec-h h2 em{color:#1E9A2E}
#ofertas .of-sub{color:#4A5550;font-size:clamp(18px,1.9vw,28px);margin:6px 0 0}
#ofertas .of-fs{display:flex;gap:22px;flex:none;align-self:flex-end;margin-bottom:-10px;border:0!important;padding:0!important}
#ofertas .rec-h h2{font-size:clamp(28px,3.2vw,50px);overflow-wrap:normal;word-break:normal;hyphens:none}
#ofertas .of-f{min-height:58px;padding:0 34px;font-size:clamp(17px,1.3vw,20px);gap:14px;border-radius:999px;background:#fff;color:#0F2A22;border:2px solid #E3E6DC;box-shadow:none}
#ofertas .of-f .ico{width:24px;height:24px}
#ofertas .of-fs:not(.sel) .of-f[data-op=venta],#ofertas .of-f[aria-pressed=true]{background:#138A3A;border-color:#138A3A;color:#fff}
#ofertas .of-f:hover{transform:translateY(-2px)}
.of-cin{position:relative}
#ofertas .of-l{display:flex;gap:var(--og);overflow-x:auto;scroll-snap-type:x mandatory;scroll-behavior:smooth;scrollbar-width:none;padding:6px 20px 30px;margin:0 -20px -14px;scroll-padding:0 20px}
#ofertas .of-l::-webkit-scrollbar{display:none}
#ofertas .ofc{flex:0 0 calc((100% - 3*var(--og))/4);scroll-snap-align:start;border-radius:20px;background:#FFFDF9;border:1px solid #EFE9DD;box-shadow:0 14px 32px rgba(40,30,10,.08)}
#ofertas .ofc-f{height:clamp(170px,13vw,200px)}
#ofertas .ofc-b{top:14px;left:14px;font-size:16px;padding:6px 14px;gap:6px}
#ofertas .ofc-b.venta{background:#EE6A3C}
#ofertas .ofc-b.arriendo{background:#138A3A}
#ofertas .ofc-b .ico{width:19px;height:19px}
#ofertas .ofc-fav{width:44px;height:44px;background:#fff;border-radius:50%;box-shadow:0 4px 12px rgba(0,0,0,.12)}
#ofertas .ofc-c{padding:18px 22px 18px}
#ofertas .ofc h3{font-size:clamp(17px,1.3vw,20px);font-weight:800;line-height:1.2;margin:0 0 8px;color:#0F1A16}
#ofertas .ofc h3 a{color:inherit}
#ofertas .ofc-l{font-size:15.5px;color:#55605A;margin:0 0 14px}
#ofertas .ofc-l .ico{color:#EE6A3C}
#ofertas .ofc-d{justify-content:space-between;gap:6px 10px;font-size:15.5px;color:#1C2622;margin:0 0 16px}
#ofertas .ofc-d .ico{width:21px;height:21px;color:#1C2622}
#ofertas .ofc-p{margin:auto 0 14px}
#ofertas .ofc-p b{display:block;width:100%;text-align:center;background:#EEF6DA;color:#0F2A22;border-radius:14px;padding:12px 10px;font-size:clamp(17px,1.45vw,22px)}
#ofertas .ofc-btn{margin-top:0;min-height:52px;border-radius:14px;background:#EE6A3C;font-size:18px}
#ofertas .ofc-btn:hover{background:#DC5A2D}
.of-fl{position:absolute;top:calc(50% - 40px);z-index:3;width:58px;height:58px;border-radius:50%;border:0;background:#fff;color:#0B3B2C;display:grid;place-items:center;cursor:pointer;box-shadow:0 8px 22px rgba(40,30,10,.14);transition:transform .2s,background .2s,color .2s,opacity .2s}
.of-fl svg{width:24px;height:24px}
.of-fl.izq{left:-42px}.of-fl.der{right:-42px}
.of-fl:not(:disabled):hover{background:#138A3A;color:#fff;transform:scale(1.08)}
.of-fl:disabled{opacity:.45;cursor:default}
.of-fl[hidden],.of-dots[hidden]{display:none}
.of-dots{display:flex;justify-content:center;gap:14px;margin-top:22px}
.of-dots button{width:18px;height:18px;border-radius:50%;border:0;padding:0;background:#D7EDC3;cursor:pointer;transition:background .2s,transform .2s}
.of-dots button[aria-selected=true]{background:#0B3B2C}
.of-dots button:hover{transform:scale(1.2)}
@media (max-width:1560px){.of-fl.izq{left:-14px}.of-fl.der{right:-14px}}
/* ofertas v3: ajustes del mockup 6 */
#ofertas{position:relative;overflow:hidden;isolation:isolate}
#ofertas:before,#ofertas:after{content:"";position:absolute;z-index:-1;border-radius:50%;background:#B6F23A}
#ofertas:before{left:-150px;top:-170px;width:330px;height:300px;transform:rotate(-25deg)}
#ofertas:after{right:-170px;bottom:-190px;width:340px;height:300px;transform:rotate(-30deg)}
#ofertas .rec-ib{background:#D7F59A;box-shadow:none}
#ofertas .rec-ib svg{width:60%;height:60%;color:#0B3B2C}
#ofertas .rec-h h2{color:#0B3B2C}
#ofertas .rec-h h2 em{color:#0B3B2C;background:#C5F249;border-radius:.3em;padding:0 .22em;box-decoration-break:clone;-webkit-box-decoration-break:clone}
#ofertas .rec-h:hover h2 em .lt,#ofertas .rec-h h2 em .lt{color:#0B3B2C!important;background:none!important;-webkit-background-clip:border-box!important;background-clip:border-box!important}
#ofertas .rec-h h2 em .lp{background:none}
#ofertas .rayos{--naranja:#9EE35A}
#ofertas .of-sub{color:#4A5550}
#ofertas .of-fs{align-self:center;margin:0}
#ofertas .of-f{border:0;box-shadow:0 8px 20px rgba(11,59,44,.08);background:#F3F7E6;color:#0B3B2C}
#ofertas .of-fs:not(.sel) .of-f[data-op=venta],#ofertas .of-f[aria-pressed=true]{background:#0B3B2C;border-color:#0B3B2C;color:#fff}
#ofertas .ofc-p b{background:#EEF7D9;color:#0B3B2C;border-radius:999px}
#ofertas .ofc-p b em{font-style:normal;color:#1E9A2E}
#ofertas .ofc-btn{background:#E8601C;border-radius:999px}
#ofertas .ofc-btn:hover{background:#D24F10}
.of-ban{display:flex;align-items:center;gap:14px 26px;margin:30px auto 0;max-width:1340px;background:#F0F7DC;border-radius:999px;padding:12px 14px 12px 34px;box-shadow:0 10px 26px rgba(11,59,44,.06)}
.of-ban-ic{width:40px;height:40px;color:#8FD12E;flex:none;display:grid;place-items:center}.of-ban-ic svg{width:100%;height:100%;transform:rotate(12deg)}
.of-ban b{font-size:clamp(18px,1.7vw,27px);color:#0B3B2C;letter-spacing:-.02em;white-space:nowrap}
.of-ban-t{flex:1;color:#4A5550;font-size:clamp(15px,1.15vw,18px)}
.of-ban-b{display:inline-flex;align-items:center;gap:10px;background:#0B3B2C;color:#fff;text-decoration:none;font-weight:800;font-size:clamp(16px,1.25vw,19px);padding:15px 28px;border-radius:999px;white-space:nowrap;transition:transform .2s,background .2s}
.of-ban-b svg{width:22px;height:22px}.of-ban-b:hover{background:#138A3A;transform:translateY(-2px)}
@media (max-width:1000px){.of-ban{flex-wrap:wrap;border-radius:28px;padding:18px 20px;justify-content:center;text-align:center}.of-ban b{white-space:normal}.of-ban-t{flex-basis:100%}}

@media (max-width:1100px){#ofertas .ofc{flex-basis:calc((100% - 2*var(--og))/3)}}
@media (max-width:860px){#ofertas .rec-h{flex-wrap:wrap}#ofertas .of-fs{align-self:auto;margin:0;width:100%}#ofertas .ofc{flex-basis:calc((100% - var(--og))/2)}}
@media (max-width:560px){#ofertas{--og:14px}#ofertas .ofc{flex-basis:86%}.of-fl{display:none}#ofertas .of-f{padding:0 20px;min-height:48px}}
.sr-only{position:absolute!important;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
/* alertas */
.al{background:var(--bg);padding:30px 0 20px!important}
.al .wrap{max-width:1600px}
.al-box{display:grid;gap:22px;background:var(--bosque);border-radius:30px;padding:22px;color:#fff}
@media (min-width:1000px){.al-box{grid-template-columns:minmax(0,1fr) minmax(0,1.25fr);align-items:center;padding:34px}}
.al-ib{width:84px;height:84px;background:rgba(156,251,215,.15)}
.al-ib .ico{color:var(--menta)}
.al-i h2{color:#fff;font-size:clamp(32px,3.6vw,54px);margin:16px 0 10px;line-height:1.05}
.al-i h2 em{font-style:normal;color:var(--menta)}
.al-i>p{color:#E3F1EB;font-size:clamp(17px,1.4vw,21px);margin:0 0 18px}
.al-i>p b{color:#fff}
.al-pasos{list-style:none;padding:0;margin:0;display:grid;gap:10px}
.al-pasos li{display:flex;align-items:center;gap:12px;font-size:16px}
.al-pasos b{width:34px;height:34px;border-radius:50%;background:var(--naranja);display:grid;place-items:center;flex:none}
.al-f{background:#fff;color:var(--ink);border-radius:24px;padding:20px;display:flex;flex-direction:column;gap:14px}
.al-f .sels2{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
.al-pr{display:flex;flex-direction:column;gap:6px;font-size:14px;font-weight:600}
.al-pr-in{display:flex;align-items:center;gap:6px;border:2px solid #0F5C45;border-radius:14px;padding:0 14px;min-height:52px}
.al-pr-in span{font-weight:800;font-size:18px}
.al-pr-in input{flex:1;min-width:0;border:0;outline:0;font:inherit;font-size:18px;font-weight:700;background:transparent;color:var(--ink)}
.al-res{margin:0;background:#E6FBF2;border-radius:14px;padding:12px 14px;font-size:15px}
.al-btn{min-height:58px;font-size:19px;border-radius:16px}
.al-btn svg{width:26px;height:26px}
.al-nota{margin:0;font-size:13px;color:var(--muted)}
/* ofertas */
.of{background:var(--bg);padding:30px 0 20px!important}
.of .wrap{max-width:1600px}
.of-sub{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
.of-f{font:inherit;font-weight:800;font-size:clamp(16px,1.5vw,22px);display:inline-flex;align-items:center;gap:6px;border:0;border-radius:999px;padding:6px 18px;background:#D9FBEC;color:var(--bosque);cursor:pointer}
.of-f .ico{width:24px;height:24px}
.of-f[aria-pressed=true]{background:var(--bosque);color:var(--menta)}
.of-l{display:grid;gap:22px;grid-template-columns:repeat(auto-fill,minmax(min(100%,280px),1fr))}
@media (min-width:1150px){.of-l{grid-template-columns:repeat(4,minmax(0,1fr))}}
.ofc{position:relative;background:#fff;border-radius:22px;overflow:hidden;box-shadow:0 10px 30px rgba(0,21,16,.10);display:flex;flex-direction:column}
.ofc[hidden]{display:none}
.ofc-f{display:block;height:230px;background:linear-gradient(135deg,var(--menta2),#BFF5DF);position:relative}
.ofc-f img{width:100%;height:100%;object-fit:cover}
.of-ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--bosque)}
.of-ph .ico{width:70px;height:70px;opacity:.35}
.ofc-b{position:absolute;top:14px;left:14px;display:inline-flex;align-items:center;gap:8px;font-weight:800;font-size:17px;border-radius:999px;padding:6px 16px;color:#fff;background:var(--naranja)}
.ofc-b.arriendo{background:#1E6B4E}
.ofc-b .ico{width:22px;height:22px}
.ofc-fav{position:absolute;top:12px;right:12px;width:46px;height:46px}
.ofc-fav .ico{width:24px;height:24px}
.ofc-c{padding:16px 20px 20px;display:flex;flex-direction:column;flex:1}
.ofc h3{font-size:clamp(18px,1.4vw,21px);margin:0 0 6px;line-height:1.2}
.ofc h3 a{text-decoration:none}
.ofc-l{display:flex;align-items:center;gap:6px;margin:0 0 10px;font-size:15.5px}
.ofc-l .ico{width:20px;height:20px;color:var(--naranja)}
.ofc-d{display:flex;flex-wrap:wrap;gap:6px 16px;margin:0 0 14px;font-size:15px}
.ofc-d span{display:inline-flex;align-items:center;gap:6px}
.ofc-d .ico{width:20px;height:20px}
.ofc-p{display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:8px 12px;margin:0 0 14px}
.ofc-p s{color:#D62828;font-size:15px}
.ofc-p b{background:#D9FBEC;border-radius:999px;padding:8px 20px;font-size:clamp(17px,1.4vw,20px);font-weight:800}
.ofc-btn{margin-top:auto;min-height:50px;border-radius:999px;font-size:18px;gap:10px}
.ofc-btn .ico{width:22px;height:22px}
/* destinos */
.dst{background:var(--bg);padding:30px 0 20px!important}
.dst .wrap{max-width:1600px}
.dst .rec-ib .ico{width:56%;height:56%}
.dst-l{display:grid;gap:22px;grid-template-columns:1fr}
@media (min-width:800px){.dst-l{grid-template-columns:repeat(6,1fr)}.dst-c{grid-column:span 2}.dst-l.n2 .dst-c,.dst-l .dst-c:nth-child(-n+2){grid-column:span 3}.dst-l.n1 .dst-c{grid-column:span 6}}
.dst-c{position:relative;display:block;height:clamp(220px,17vw,250px);border-radius:24px;overflow:hidden;text-decoration:none;color:#fff;background:linear-gradient(135deg,#0F5C45,#2C8C66);box-shadow:0 10px 30px rgba(0,21,16,.12);transition:transform .2s,box-shadow .2s}
.dst-c:hover{transform:translateY(-3px);box-shadow:0 0 0 3px var(--naranja),0 16px 36px rgba(0,21,16,.2)}
.dst-c>img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.dst-c:after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,21,16,.55),rgba(0,21,16,0) 55%)}
.dst-ph{position:absolute;right:-20px;bottom:-30px;color:rgba(156,251,215,.18)}
.dst-ph .ico{width:220px;height:220px}
.dst-tx{position:absolute;z-index:1;left:30px;top:22px}
.dst-tx b{display:flex;align-items:center;gap:14px;font-size:clamp(30px,3vw,44px);line-height:1.05;text-shadow:0 2px 10px rgba(0,0,0,.35)}
.flag{display:inline-block;width:46px;height:30px;border-radius:3px;background:linear-gradient(#FCD116 0 50%,#003893 50% 75%,#CE1126 75%);box-shadow:0 2px 6px rgba(0,0,0,.3)}
.dst-tx small{display:flex;align-items:center;gap:6px;font-size:18px;margin-top:6px}
.dst-tx small .ico{width:20px;height:20px;color:var(--naranja);fill:var(--naranja);stroke:#fff}
.dst-tx em{display:inline-block;margin-top:10px;font-style:normal;font-weight:700;font-size:14px;background:rgba(255,255,255,.18);border-radius:999px;padding:4px 12px}
.dst-a{position:absolute;z-index:1;right:22px;bottom:22px;width:60px;height:60px;border-radius:50%;background:var(--naranja);display:grid;place-items:center}
.dst-a .ico{width:28px;height:28px;color:#fff}
/* micro-interacciones del buscador */
.hh-izq .qbox{transition:border-color .2s,box-shadow .25s,transform .2s}
.hh-izq .qbox:hover{border-color:#1E8F5F;box-shadow:0 6px 18px rgba(30,143,95,.15);transform:translateY(-1px)}
.hh-izq .qbox:focus-within{border-color:#1E8F5F;box-shadow:0 0 0 5px rgba(156,251,215,.55),0 8px 22px rgba(30,143,95,.18)}
.hh-izq .qbox .ico{transition:transform .35s cubic-bezier(.34,1.56,.64,1),color .2s}
.hh-izq .qbox:hover .ico,.hh-izq .qbox:focus-within .ico{transform:rotate(-14deg) scale(1.18);color:#1E8F5F}
.hh-izq .qbox input::placeholder{transition:transform .25s,opacity .25s}
.hh-izq .qbox:focus-within input::placeholder{transform:translateX(6px);opacity:.55}
.hh-izq .seg2 button{position:relative;overflow:hidden;transition:background .2s,color .2s,transform .15s,box-shadow .2s}
.hh-izq .seg2 button:hover:not([aria-pressed=true]){background:#fff;box-shadow:0 6px 16px rgba(0,21,16,.10);transform:translateY(-2px);color:#0F5C45}
.hh-izq .seg2 button:active{transform:scale(.97)}
.hh-izq .seg2 button .ico{transition:transform .4s cubic-bezier(.34,1.56,.64,1)}
.hh-izq .seg2 button[data-op=arriendo]:hover .ico{animation:petra-salto .6s ease}
.hh-izq .seg2 button[data-op=venta]:hover .ico{animation:petra-meneo .6s ease}
.hh-izq .seg2 button[aria-pressed=true]{box-shadow:0 8px 20px rgba(0,21,16,.25)}
.hh-izq .seg2 button[aria-pressed=true] .ico{color:var(--menta)}
.hh-izq .sels2 select{appearance:none;-webkit-appearance:none;cursor:pointer;padding-right:40px;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%230F5C45' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E") right 14px center/18px no-repeat;transition:border-color .2s,box-shadow .2s,transform .15s,background-color .2s}
.hh-izq .sels2 select:hover{border-color:#1E8F5F;background-color:#F2FDF8;transform:translateY(-2px);box-shadow:0 6px 16px rgba(0,21,16,.08)}
.hh-izq .sels2 select:focus{outline:0;border-color:#1E8F5F;box-shadow:0 0 0 4px rgba(156,251,215,.6)}
.hh-izq .sels2 label{transition:color .2s}
.hh-izq .sels2 label:hover{color:#1E8F5F}
.hh-izq .btn.nar{position:relative;overflow:hidden;transition:transform .2s,box-shadow .25s,background .2s}
.hh-izq .btn.nar:after{content:"";position:absolute;top:0;left:-60%;width:40%;height:100%;background:linear-gradient(100deg,transparent,rgba(255,255,255,.45),transparent);transform:skewX(-20deg);transition:left .6s ease}
.hh-izq .btn.nar:hover{transform:translateY(-3px);box-shadow:0 14px 30px rgba(232,124,72,.45);background:#EF8A57}
.hh-izq .btn.nar:hover:after{left:120%}
.hh-izq .btn.nar:active{transform:translateY(0) scale(.98)}
.hh-izq .btn.nar .ico{transition:transform .35s cubic-bezier(.34,1.56,.64,1)}
.hh-izq .btn.nar:hover .ico{transform:scale(1.25) rotate(-12deg)}
.hh-izq .ubic{position:relative;border-radius:999px;padding:6px 16px;transition:background .2s,color .2s}
.hh-izq .ubic:hover{background:#E6FBF2;color:#0F5C45}
.hh-izq .ubic .ico{border-radius:50%}
.hh-izq .ubic:hover .ico{animation:petra-ping 1.2s ease-out infinite;color:#1E8F5F}
.petra-onda{position:absolute;border-radius:50%;background:rgba(156,251,215,.55);transform:scale(0);animation:petra-onda .6s ease-out forwards;pointer-events:none}
@keyframes petra-salto{0%,100%{transform:translateY(0)}35%{transform:translateY(-6px) scale(1.15)}60%{transform:translateY(1px)}}
@keyframes petra-meneo{0%,100%{transform:rotate(0)}25%{transform:rotate(-18deg) scale(1.12)}50%{transform:rotate(14deg)}75%{transform:rotate(-8deg)}}
@keyframes petra-ping{0%{box-shadow:0 0 0 0 rgba(30,143,95,.55)}100%{box-shadow:0 0 0 12px rgba(30,143,95,0)}}
@keyframes petra-onda{to{transform:scale(2.6);opacity:0}}
@media (prefers-reduced-motion:reduce){.hh-izq *{animation:none!important;transition:none!important}}
/* interacción mapa + lista */
.pin .pn{transition:background .25s,box-shadow .25s,border-color .25s}
.pin:hover .pn,.pin.hl .pn{background:#0F5C45;border-color:var(--menta);animation:petra-halo 1.4s ease-out infinite}
.pin.sel:hover .pn,.pin.sel.hl .pn{background:var(--naranja);border-color:#fff}
.pin .pn svg{transition:color .25s}
.pin:hover .pn svg,.pin.hl .pn svg{color:var(--menta)}
@keyframes petra-halo{0%{box-shadow:0 0 0 0 rgba(156,251,215,.85),0 6px 14px rgba(0,21,16,.35)}100%{box-shadow:0 0 0 16px rgba(156,251,215,0),0 6px 14px rgba(0,21,16,.35)}}
.mi,.ed3{position:relative;border-radius:14px;transition:background .2s,transform .2s,box-shadow .2s;padding-left:6px;padding-right:6px;margin:0 -6px}
.mi:hover,.mi.hl,.ed3:hover,.ed3.hl{background:#F2FDF8;transform:translateX(3px);box-shadow:inset 4px 0 0 #1E8F5F}
.pin:focus,.pin:focus-visible{outline:none}
.mi .mi-f,.ed3 .mi-f{overflow:hidden}
.mi .mi-f img,.ed3 .mi-f img,.mi .mi-f .ico,.ed3 .mi-f .ico{transition:transform .4s ease}
.mi:hover .mi-f img,.ed3:hover .mi-f img{transform:scale(1.12)}
.mi:hover .mi-f .ico,.ed3:hover .mi-f .ico{transform:scale(1.2) rotate(-6deg)}
.mi h3 a,.ed3 h3 a{transition:color .2s}
.mi:hover h3 a,.ed3:hover h3 a{color:#1E8F5F}
.mi .btn.wa,.ed3 .btn.wa{transition:background .2s,color .2s,transform .2s}
.mi:hover .btn.wa,.ed3:hover .btn.wa{background:#25D366;border-color:#25D366;color:#04210F}
.mi:hover .btn.wa svg,.ed3:hover .btn.wa svg{fill:#04210F}
.mi .btn.wa:hover,.ed3 .btn.wa:hover{transform:scale(1.04)}
.mi .fav{transition:transform .25s cubic-bezier(.34,1.56,.64,1)}
.mi .fav:hover{transform:scale(1.2)}
.mi .fav:hover .ico{color:var(--naranja)}
@media (prefers-reduced-motion:reduce){.pin .pn,.mi,.ed3{transition:none;animation:none!important}}
/* interacciones: alertas, recientes, ofertas */
.al-ib{transition:transform .3s}
.al-box:hover .al-ib .ico{animation:petra-campana 1s ease}
@keyframes petra-campana{0%,100%{transform:rotate(0)}15%{transform:rotate(18deg)}30%{transform:rotate(-15deg)}45%{transform:rotate(10deg)}60%{transform:rotate(-6deg)}75%{transform:rotate(3deg)}}
.al-ib .ico{transform-origin:50% 10%}
.al-pasos li{transition:transform .25s,color .2s}
.al-pasos li:hover{transform:translateX(8px);color:var(--menta)}
.al-pasos li b{transition:transform .35s cubic-bezier(.34,1.56,.64,1),background .2s}
.al-pasos li:hover b{transform:scale(1.2) rotate(-10deg);background:var(--menta);color:var(--bosque)}
.al-f .seg2 button{transition:background .2s,color .2s,transform .15s,box-shadow .2s}
.al-f .seg2 button:hover:not([aria-pressed=true]){background:#fff;box-shadow:0 6px 16px rgba(0,21,16,.10);transform:translateY(-2px);color:#0F5C45}
.al-f .seg2 button[data-op=arriendo]:hover .ico{animation:petra-meneo .6s ease}
.al-f .seg2 button[data-op=venta]:hover .ico{animation:petra-meneo .6s ease}
.al-f .sels2 select{appearance:none;-webkit-appearance:none;cursor:pointer;padding-right:40px;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%230F5C45' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E") right 14px center/18px no-repeat;transition:border-color .2s,box-shadow .2s,transform .15s,background-color .2s}
.al-f .sels2 select:hover{border-color:#1E8F5F;background-color:#F2FDF8;transform:translateY(-2px);box-shadow:0 6px 16px rgba(0,21,16,.08)}
.al-f .sels2 select:focus{outline:0;border-color:#1E8F5F;box-shadow:0 0 0 4px rgba(156,251,215,.6)}
.al-f .sels2 label:hover{color:#1E8F5F}
.al-pr-in{transition:box-shadow .25s,transform .2s}
.al-pr-in:hover{transform:translateY(-1px);box-shadow:0 6px 18px rgba(30,143,95,.15)}
.al-pr-in:focus-within{box-shadow:0 0 0 5px rgba(156,251,215,.55)}
.al-res{transition:background .3s}
.al-res.pulso{animation:petra-pulso .6s ease}
@keyframes petra-pulso{0%{transform:scale(1)}40%{transform:scale(1.02);background:#C9F7E4}100%{transform:scale(1)}}
.al-btn,.ofc-btn,.rec-b{position:relative;overflow:hidden;transition:transform .2s,box-shadow .25s,filter .2s}
.al-btn:after,.ofc-btn:after{content:"";position:absolute;top:0;left:-60%;width:40%;height:100%;background:linear-gradient(100deg,transparent,rgba(255,255,255,.5),transparent);transform:skewX(-20deg);transition:left .6s ease}
.al-btn:hover,.ofc-btn:hover{transform:translateY(-3px)}
.al-btn:hover{box-shadow:0 14px 30px rgba(37,211,102,.45)}
.ofc-btn:hover{box-shadow:0 12px 26px rgba(232,124,72,.45);filter:brightness(1.06)}
.al-btn:hover:after,.ofc-btn:hover:after{left:120%}
.al-btn:hover svg{animation:petra-meneo .6s ease}
.ofc-btn .ico,.rc-a svg,.rec-b .ico:last-child{transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
.ofc-btn:hover .ico{transform:translateX(6px)}
.rc,.ofc{transition:transform .35s cubic-bezier(.2,.8,.2,1),box-shadow .35s;will-change:transform}
.rc:hover,.ofc:hover{box-shadow:0 22px 50px rgba(0,21,16,.20)}
.rc-f img,.ofc-f img,.rc-ph svg,.of-ph .ico{transition:transform .6s cubic-bezier(.2,.8,.2,1)}
.rc:hover .rc-f img,.ofc:hover .ofc-f img{transform:scale(1.08)}
.rc:hover .rc-ph svg,.ofc:hover .of-ph .ico{transform:scale(1.15) rotate(-6deg)}
.rc-v,.ofc-b{transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
.rc:hover .rc-v{transform:translateY(-2px) scale(1.05)}
.ofc:hover .ofc-b{transform:rotate(-4deg) scale(1.08)}
.rc-fav,.ofc-fav{transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
.rc-fav:hover,.ofc-fav:hover{transform:scale(1.18)}
.rc-fav:hover svg,.ofc-fav:hover .ico{color:var(--naranja)}
.fav.pop{animation:petra-latido .5s ease}
@keyframes petra-latido{0%{transform:scale(1)}30%{transform:scale(1.4)}60%{transform:scale(.9)}100%{transform:scale(1)}}
.rc-a{transition:transform .3s,background .2s,box-shadow .2s}
.rc:hover .rc-a{transform:scale(1.12);box-shadow:0 8px 18px rgba(232,124,72,.45)}
.rc:hover .rc-a svg{transform:translateX(4px)}
.rc-i{transition:color .2s}.rc:hover .rc-i{color:#1E8F5F}
.rc:hover .rc-t b,.ofc:hover h3 a{color:#1E8F5F}
.rc-t b,.ofc h3 a{transition:color .2s}
.rec-b:hover{transform:translateY(-3px);background:var(--bosque)!important;color:#fff!important;box-shadow:0 12px 26px rgba(0,21,16,.25)}
.rec-b:hover .ico:first-child{animation:petra-rebobinar .8s ease}
.rec-b:hover .ico:last-child{transform:translateX(6px)}
@keyframes petra-rebobinar{to{transform:rotate(-360deg)}}
.ofc-p b{transition:transform .3s cubic-bezier(.34,1.56,.64,1),background .2s}
.ofc:hover .ofc-p b{transform:scale(1.06);background:var(--menta)}
.of-f{transition:transform .25s cubic-bezier(.34,1.56,.64,1),background .2s,color .2s,box-shadow .2s}
.of-f:hover{transform:translateY(-3px) scale(1.05);box-shadow:0 8px 18px rgba(0,21,16,.15)}
.of-f[data-op=venta]:hover .ico{animation:petra-salto .6s ease}
.of-f[data-op=arriendo]:hover .ico{animation:petra-meneo .6s ease}
.ofc[hidden]{display:none}
.ofc.entra{animation:petra-entra .45s cubic-bezier(.2,.8,.2,1) both}
@keyframes petra-entra{from{opacity:0;transform:translateY(16px) scale(.97)}}
.revela{opacity:0;transform:translateY(28px);transition:opacity .7s ease,transform .7s cubic-bezier(.2,.8,.2,1)}
.revela.ver{opacity:1;transform:none}
@media (prefers-reduced-motion:reduce){.al-box *,.rec *,.of *{animation:none!important;transition:none!important}.revela{opacity:1;transform:none}.rc,.ofc{transform:none!important}}
/* encabezados vivos (lupa + letras) */
.rec-h{cursor:default}
.rec-ib{transition:transform .35s cubic-bezier(.34,1.56,.64,1),background .25s,box-shadow .25s}
.rec-h:hover .rec-ib{transform:rotate(-6deg) scale(1.06);background:var(--menta);box-shadow:0 14px 30px rgba(30,143,95,.25)}
.rec-h:hover .rec-ib .ico{animation:petra-lupa 1.6s ease-in-out infinite}
@keyframes petra-lupa{0%,100%{transform:translate(0,0) rotate(0)}25%{transform:translate(-6%,-6%) rotate(-12deg)}50%{transform:translate(6%,-3%) rotate(8deg)}75%{transform:translate(3%,6%) rotate(-4deg)}}
.rec-h h2 .lp{display:inline-block;white-space:nowrap;color:inherit}
.rec-h h2 em .lp{background:inherit}
.rec-h h2 .lt{display:inline-block;color:inherit;transition:transform .3s,color .3s}
.rec-h:hover .lt{animation:petra-ola .7s cubic-bezier(.34,1.56,.64,1) both;animation-delay:calc(var(--i)*28ms)}
@keyframes petra-ola{0%{transform:translateY(0)}40%{transform:translateY(-10px) rotate(-3deg)}70%{transform:translateY(2px)}100%{transform:translateY(0)}}
.rec-h h2 em{background:linear-gradient(90deg,#1E8F5F,#2BD38A,var(--naranja),#1E8F5F);background-size:300% 100%;-webkit-background-clip:text;background-clip:text}
.rec-h:hover h2 em .lt{color:transparent;background:inherit;-webkit-background-clip:text;background-clip:text}
.rec-h:hover h2 em{color:transparent;animation:petra-brillo 2.2s linear infinite}
@keyframes petra-brillo{to{background-position:-300% 0}}
.rec-h .rayos{transition:transform .4s}
.rec-h:hover .rayos{animation:petra-chispa .8s ease-in-out infinite alternate}
@keyframes petra-chispa{from{transform:rotate(25deg) scale(1)}to{transform:rotate(40deg) scale(1.25)}}
.rec-h p{transition:transform .3s,color .3s}
.rec-h:hover p{transform:translateX(6px);color:#0F5C45}
.rec-h>div{transition:border-color .3s}
.rec-h:hover>div{border-color:var(--naranja)}
@media (prefers-reduced-motion:reduce){.rec-h *{animation:none!important;transition:none!important}}
/* búsquedas recientes */
.rec{background:var(--bg);padding:30px 0 10px!important}
.rec[hidden]{display:none}
.rec .wrap{max-width:1600px}
.rec-h{display:flex;align-items:center;gap:26px;margin:0 0 24px}
.rec-ib{width:clamp(80px,8vw,130px);height:clamp(80px,8vw,130px);border-radius:26px;background:#E3FBF1;display:grid;place-items:center;flex:none}
.rec-ib .ico{width:62%;height:62%;color:#0F5C45;stroke-width:2.2}
.rec-h>div{border-left:4px solid #1E8F5F;padding-left:26px}
.rec-h h2{font-size:clamp(34px,4.2vw,64px);margin:0 0 6px;line-height:1;position:relative;display:inline-block;padding-right:60px}
.rec-h h2 em{font-style:normal;color:#1E8F5F}
.rec-h .rayos{right:0;top:-24px}
.rec-h p{margin:0;font-size:clamp(17px,1.6vw,24px)}
.rec-cin{position:relative}
.rec-l{display:flex;gap:22px;overflow-x:auto;scroll-snap-type:x mandatory;scroll-behavior:smooth;padding:6px 4px 22px;margin:0 -4px;scrollbar-width:thin;scrollbar-color:#1E8F5F transparent;-webkit-overflow-scrolling:touch}
.rec-l::-webkit-scrollbar{height:8px}.rec-l::-webkit-scrollbar-thumb{background:#1E8F5F;border-radius:8px}
.rec-l>.rc{flex:0 0 calc((100% - 2*var(--rg,22px))/3);scroll-snap-align:start}
@media (max-width:999px){.rec-l>.rc{flex-basis:calc((100% - var(--rg,22px))/2)}}
@media (max-width:640px){.rec-l>.rc{flex-basis:85%}}
@media (max-width:640px){#recientes .rec-h{gap:14px}#recientes .rec-ib{width:60px;height:60px;border-radius:18px}#recientes .rec-h>div{padding-left:14px}#recientes .rec-h h2{font-size:24px;padding-right:0;white-space:nowrap}#recientes .rec-h .rayos{display:none}#recientes .rec-h p{font-size:15px}
#recientes .rc-b{gap:10px;padding:14px}#recientes .rc-i{padding-right:10px}#recientes .rc-i svg{width:32px;height:32px}#recientes .rc-t small{font-size:14px}#recientes .rc-t small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block}#recientes .rc-t small svg{vertical-align:-3px;margin-right:4px}#recientes .rc-a{width:42px;height:42px}#recientes .rc-v{font-size:13px;padding:5px 11px}}
.rc{position:relative;background:#fff;border-radius:24px;overflow:hidden;box-shadow:0 10px 30px rgba(0,21,16,.10)}
.rc-f{display:block;position:relative;height:clamp(180px,15vw,240px);background:linear-gradient(135deg,var(--bosque2),#14523F)}
.rc-f img{width:100%;height:100%;object-fit:cover}
.rc-ph{position:absolute;inset:0;display:grid;place-items:center;color:var(--menta)}
.rc-ph svg{width:70px;height:70px;opacity:.6}
.rc-v{position:absolute;top:14px;left:14px;display:inline-flex;align-items:center;gap:8px;background:#D9FBEC;color:var(--bosque);font-weight:700;font-size:15px;border-radius:999px;padding:6px 14px}
.rc-v svg{width:20px;height:20px}
.rc-fav{position:absolute;top:12px;right:12px;width:44px;height:44px}
.rc-fav svg{width:24px;height:24px}
.rc-fav[aria-pressed=true] svg{fill:var(--naranja);stroke:var(--naranja)}
.rc-b{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:16px;align-items:center;padding:16px 18px;text-decoration:none;color:var(--ink)}
.rc-i{padding-right:16px;border-right:2px solid #1E8F5F;color:#0F5C45}
.rc-i svg{width:44px;height:44px}
.rc-t b{display:block;font-size:clamp(18px,1.5vw,22px);line-height:1.15;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rc-t small{display:flex;align-items:center;gap:6px;font-size:16px;margin-top:4px}
.rc-t small svg{width:18px;height:18px;color:var(--naranja);flex:none}
.rc-a{width:50px;height:50px;border-radius:50%;background:var(--naranja);color:#fff;display:grid;place-items:center}
.rc-a svg{width:24px;height:24px}
.rc-al{display:flex;align-items:center;justify-content:center;gap:10px;margin:0 16px 16px;min-height:50px;padding:8px 16px;border-radius:14px;background:#1E8F5F;color:#fff!important;font-weight:700;font-size:15px;line-height:1.2;text-decoration:none;transition:background .2s,transform .2s,box-shadow .2s}
.rc-al:hover{background:var(--bosque);transform:translateY(-2px);box-shadow:0 10px 22px rgba(30,143,95,.3)}
.rc-al svg{width:21px;height:21px;flex:none;animation:pop-bell 2.4s ease-in-out infinite;transform-origin:50% 10%}
@media (prefers-reduced-motion:reduce){.rc-al svg{animation:none}}
@media (max-width:640px){.rc-al{margin:0 12px 12px;font-size:13.5px;text-align:left}}
/* recientes v2 */
#recientes .rec-l{scrollbar-width:none;padding:10px 6px 26px;margin:0 -6px;cursor:grab;outline:none}
#recientes .rec-l::-webkit-scrollbar{display:none}
#recientes .rec-l.arr{cursor:grabbing;user-select:none}
#recientes .rec-l.arr .rc{pointer-events:none}
#recientes .rc{display:flex;flex-direction:column;border:1px solid #E4EEE9;box-shadow:0 12px 32px rgba(0,21,16,.08);transition:transform .4s cubic-bezier(.2,.8,.2,1),box-shadow .4s,border-color .3s}
#recientes .rc.act{transform:translateY(-6px);box-shadow:0 26px 54px rgba(0,21,16,.18);border-color:#CFE6DA}
#recientes .rc-f{height:clamp(190px,15.5vw,250px);overflow:hidden;border-radius:24px 24px 0 0}
#recientes .rc-v{background:#E6FAD9;color:#0B3B2C;font-size:14px;padding:7px 14px;gap:7px;box-shadow:0 4px 12px rgba(0,21,16,.12)}
#recientes .rc-v svg{width:17px;height:17px;color:#1E8F5F}
#recientes .rc-fav{top:14px;right:14px;width:46px;height:46px;border-radius:50%;background:#fff;border:0;display:grid;place-items:center;color:var(--bosque);box-shadow:0 6px 16px rgba(0,21,16,.18);cursor:pointer;z-index:2}
#recientes .rc-fav svg{width:22px;height:22px}
#recientes .rc-fav.pop{animation:rc-pop .45s cubic-bezier(.34,1.56,.64,1)}
@keyframes rc-pop{0%{transform:scale(1)}40%{transform:scale(1.35)}100%{transform:scale(1)}}
#recientes .rc-b{display:flex;align-items:center;gap:16px;padding:20px 22px 16px;color:var(--ink)}
#recientes .rc-i{display:grid;place-items:center;width:54px;height:54px;flex:none;border:0;padding:0;border-radius:16px;background:#EAF8F0;color:#0F5C45;transition:background .3s,color .3s}
#recientes .rc-i svg{width:32px;height:32px}
#recientes .rc-t{min-width:0;flex:1}
#recientes .rc-t b{font-size:clamp(18px,1.45vw,22px);font-weight:800;color:var(--ink)}
#recientes .rc-t small{display:flex;align-items:center;gap:6px;font-size:15px;color:var(--muted);margin-top:6px;min-width:0}
#recientes .rc-t small span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#recientes .rc-t small svg{width:17px;height:17px;color:var(--naranja);flex:none;margin:0}
#recientes .rc-ver{display:flex;align-items:center;justify-content:center;gap:10px;margin:4px 22px 12px;min-height:54px;border-radius:14px;background:var(--naranja);color:#fff!important;font-weight:800;font-size:16.5px;text-decoration:none;transition:background .3s,transform .2s,box-shadow .3s}
#recientes .rc-ver svg{width:20px;height:20px;transition:transform .3s cubic-bezier(.34,1.56,.64,1)}
#recientes .rc-ver:hover svg{transform:translateX(5px)}
#recientes .rc-ver:active,#recientes .rc-al:active,#recientes .rec-fl:active{transform:scale(.97)}
#recientes .rc.act .rc-ver{background:#0B3B2C;box-shadow:0 10px 22px rgba(11,59,44,.3)}
#recientes .rc.act .rc-i{background:#0B3B2C;color:#D6F25C}
#recientes .rc-al{margin:0 22px 22px;min-height:50px;background:#F3FBF6;color:#0F5C45!important;border:1.5px solid #BFE3CF;font-size:15px}
#recientes .rc-al svg{color:#1E8F5F}
#recientes .rc-al:hover{background:#E3F6EB;border-color:#1E8F5F;transform:translateY(-2px);box-shadow:0 8px 18px rgba(30,143,95,.15)}
.rec-nav{display:flex;align-items:center;justify-content:center;gap:36px;margin:8px auto 0;max-width:660px;position:relative;z-index:1}
.rec-nav[hidden]{display:none}
.rec-fl{flex:none;width:52px;height:52px;border-radius:50%;border:1.5px solid #DCE8E2;background:#fff;color:var(--bosque);display:grid;place-items:center;cursor:pointer;box-shadow:0 6px 16px rgba(0,21,16,.08);transition:transform .2s,background .2s,color .2s,opacity .2s,border-color .2s}
.rec-fl svg{width:22px;height:22px}
.rec-fl:not(:disabled):hover{background:#0B3B2C;border-color:#0B3B2C;color:#fff;transform:scale(1.08)}
.rec-fl:disabled{opacity:.4;cursor:default;box-shadow:none}
.rec-pb{flex:1;height:8px;border-radius:99px;background:#DDEBE4;position:relative;cursor:pointer;touch-action:none;outline:none}
.rec-pb::before{content:"";position:absolute;inset:-10px 0}
.rec-pb i{position:absolute;top:0;bottom:0;left:0;width:var(--w,33%);border-radius:99px;background:#0B3B2C;transform:translateX(var(--x,0));transition:transform .25s,width .25s}
.rec-pb.arr i{transition:none}
.rec-pb:hover i,.rec-pb:focus-visible i{background:#1E8F5F}
.rec-pb:focus-visible,.rec-l:focus-visible{box-shadow:0 0 0 3px rgba(30,143,95,.35)}
/* recientes v3: igual al mockup (fondo crema, ícono sin cuadro, activo verde, chevrones, mancha verde) */
#recientes{--rg:34px;background:#FBF8F1;position:relative;overflow:hidden;padding:44px 0 46px!important}
#recientes .wrap{max-width:1532px;padding:0 24px;position:relative;z-index:1}
#recientes .rec-h{margin-bottom:40px}
#recientes .rec-ib{background:#EAF5E6;border-radius:28px;box-shadow:0 8px 24px rgba(11,59,44,.06)}
#recientes .rec-ib .ico{color:#0B3B2C;stroke-width:2.1}
#recientes .rec-h h2{color:#0B3B2C}
#recientes .rec-h h2 em{color:#0E6B3F}
#recientes .rec-h>div{border-left-color:#0E6B3F}
#recientes .rec-h p{color:#4A5550}
#recientes .rc{background:#FFFDF9;border-color:#EFE9DD;box-shadow:0 14px 34px rgba(40,30,10,.08)}
#recientes .rc.act{transform:none;box-shadow:0 18px 42px rgba(40,30,10,.13);border-color:#E6DFD0}
#recientes .rc-i,#recientes .rc.act .rc-i{width:auto;height:auto;background:transparent;color:#0B3B2C;border-radius:0}
#recientes .rc-i svg{width:42px;height:42px;stroke-width:1.7}
#recientes .rc-b{gap:22px;padding:22px 22px 18px}
#recientes .rc-t b{font-size:clamp(18px,1.36vw,24px);color:#0B3B2C;letter-spacing:-.01em}
#recientes .rc-b{flex:1}
#recientes .rec-l{gap:var(--rg);padding:14px 20px 52px;margin:0 -20px -26px;scroll-padding:0 20px}
#recientes .rc-t b{white-space:normal;overflow:visible;text-overflow:clip;line-height:1.12;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
#recientes .rc-ver{background:#EE6A3C;border-radius:16px}
#recientes .rc-ver:hover{background:#DC5A2D}
#recientes .rc.act .rc-ver{background:#0E5E37;box-shadow:none}
#recientes .rc.act .rc-ver:hover{background:#0B4D2D}
#recientes .rc-al{background:#F4FAEE;border-color:#C9E3B8;color:#0B3B2C!important;border-radius:16px}
#recientes .rc-al svg{color:#0B3B2C}
#recientes .rc-v{background:#EEF8D9}
#recientes .rc-fav{color:#1A1A1A}
#recientes .rc-fav[aria-pressed=true]{color:#E5484D}
#recientes .rc-fav[aria-pressed=true] svg{fill:none;stroke:#E5484D}
#recientes .rec-fl{width:58px;height:58px;border:0;background:#fff;color:#0B3B2C;box-shadow:0 8px 22px rgba(40,30,10,.12)}
#recientes .rec-fl svg{width:24px;height:24px;stroke-width:2.6}
#recientes .rec-fl:disabled{opacity:.55;box-shadow:0 6px 16px rgba(40,30,10,.08)}
#recientes .rec-fl:not(:disabled):hover{background:#0E5E37;color:#fff}
#recientes .rec-pb{height:10px;background:#E8EBDD}
#recientes .rec-pb i{background:#0E5E37}
#recientes+section,#recientes~.rec-m{border-top:0}

/* recientes v4: mockup 7 (puntos, botones redondos, esquinas lima) */
#recientes{isolation:isolate}
#recientes:before,#recientes:after{content:"";position:absolute;z-index:0;border-radius:50%;background:#B6F23A;pointer-events:none}
#recientes:before{left:-170px;top:-170px;width:330px;height:300px;transform:rotate(-25deg)}
#recientes:after{right:-170px;bottom:-200px;width:340px;height:300px;transform:rotate(-30deg)}
#recientes{background:radial-gradient(ellipse 300px 110px at 40px 100%,#CDF28A 99%,transparent 100%),#FBF8F1}
#recientes .rec-h{position:relative}
#recientes .rec-ib{background:#DFF5BE;box-shadow:none}
#recientes .rec-h h2 em{color:#1E8A2E}
#recientes .rec-h>div{border-left-color:#0B3B2C}
#recientes .rec-pb{display:none}
#recientes .rec-nav{max-width:500px;justify-content:space-between}
.rec-dots{display:flex;gap:14px;justify-content:center;flex:1}
.rec-dots button{width:18px;height:18px;border-radius:50%;border:0;padding:0;background:#D7EDC3;cursor:pointer;transition:background .2s,transform .2s}
.rec-dots button[aria-selected=true]{background:#0B3B2C}
.rec-dots button:hover{transform:scale(1.2)}
#recientes .rc-ver,#recientes .rc.act .rc-ver{background:#F26A2E;border-radius:999px;box-shadow:none;font-size:clamp(17px,1.3vw,20px)}
#recientes .rc-ver:hover,#recientes .rc.act .rc-ver:hover{background:#DC5A20}
#recientes .rc-al{background:#F1F9E3;border:0;border-radius:999px;font-size:clamp(15px,1.15vw,17px)}
#recientes .rc-al:hover{background:#E4F4CC;border:0}
#recientes .rc-v{background:#EEF8D9;color:#0B3B2C;font-weight:700}
#recientes .rc-v svg{color:#0B3B2C}
@media (max-width:999px){#recientes{--rg:22px}}
@media (max-width:640px){#recientes{--rg:14px;padding:30px 0 34px!important}#recientes .wrap{padding:0 16px}#recientes .rc-i svg{width:32px;height:32px}#recientes .rc-b{gap:12px}#recientes .rec-fl{width:46px;height:46px}#recientes .rec-nav{gap:16px}}
@media (prefers-reduced-motion:no-preference){
 #recientes .rc{opacity:0;translate:0 26px}
 #recientes.ve .rc{opacity:1;translate:0 0;transition:transform .4s cubic-bezier(.2,.8,.2,1),box-shadow .4s,border-color .3s,opacity .6s,translate .7s cubic-bezier(.2,.8,.2,1)}
 #recientes.ve .rc:nth-child(2){transition-delay:0s,0s,0s,.1s,.1s}
 #recientes.ve .rc:nth-child(3){transition-delay:0s,0s,0s,.2s,.2s}
 #recientes.ve .rc:nth-child(n+4){transition-delay:0s,0s,0s,.3s,.3s}
 #recientes .rec-pb i{transition:transform .25s,width .25s}
}
@media (prefers-reduced-motion:reduce){#recientes .rc.act{transform:none}#recientes .rc-fav.pop{animation:none}}
@media (max-width:640px){
 #recientes .rc-b{padding:16px 16px 12px;gap:12px}#recientes .rc-i{width:46px;height:46px;border-radius:14px}#recientes .rc-i svg{width:26px;height:26px}
 #recientes .rc-t small{font-size:14px}#recientes .rc-ver{margin:2px 16px 10px;min-height:50px;font-size:15.5px}#recientes .rc-al{margin:0 16px 16px;font-size:14px;text-align:center}
 #recientes .rc.act{transform:none}.rec-nav{gap:14px}.rec-fl{width:44px;height:44px}
}
.rec-m{text-align:center;margin:26px 0 0}
.rec-b{min-height:66px;padding:0 34px;border:2.5px solid var(--bosque);color:var(--bosque);background:#fff;font-size:clamp(18px,1.6vw,24px);gap:14px}
.rec-b .ico{width:30px;height:30px;fill:none!important}
.rec .rayos,.of .rayos,.dst .rayos{position:absolute;width:60px;height:60px;background:linear-gradient(var(--naranja),var(--naranja)) 30px 4px/9px 26px no-repeat,linear-gradient(var(--naranja),var(--naranja)) 4px 32px/26px 9px no-repeat;transform:rotate(25deg);border-radius:6px}.rec-b .ico:last-child{color:var(--naranja)}
.rec-b[hidden]{display:none}
/* agentes */
.k-ag{background:var(--bosque);border-radius:30px;padding:16px;display:grid;gap:16px}
@media (min-width:1100px){.k-ag{grid-template-columns:1.2fr 1fr 1fr;align-items:stretch}}
.k-ag-i{min-height:420px}
.k-ag-i>img{object-position:right center}
.k-ag-d{display:grid;gap:14px;align-content:start}
.k-cap{display:block;position:relative;border-radius:22px;overflow:hidden;background:#fff;text-decoration:none;color:var(--ink);box-shadow:var(--shadow)}
.k-cap img{width:100%;height:190px;object-fit:cover}
.k-cap span{display:block;padding:14px 16px;font-size:15px;color:var(--muted)}
.k-cap b{display:block;color:var(--ink);font-size:18px}
.k-cap .ico{width:16px;height:16px;vertical-align:-3px}
.k-quiero{min-height:96px;font-size:clamp(20px,1.8vw,28px);line-height:1.1;border-radius:24px;justify-content:space-between;gap:16px;padding:0 26px;text-align:left;border:6px solid var(--bosque);box-shadow:0 0 0 2px rgba(255,255,255,.06)}
.k-quiero .ico{width:40px;height:40px;flex:none}
.k-quiero .ico:first-child{width:56px;height:56px;padding-right:16px;border-right:1px solid rgba(255,255,255,.5);box-sizing:content-box}
.k-quiero span{flex:1}
.k-test{position:relative;margin:0;background:#fff;border-radius:22px;padding:18px 150px 18px 20px;min-height:220px;color:var(--ink);box-shadow:var(--shadow)}
.k-test blockquote{margin:0;font-style:italic;font-size:17px;line-height:1.35}
.k-test .q{display:block;font-size:56px;line-height:.6;color:var(--naranja);font-style:normal;font-weight:800;margin-bottom:6px}
.k-test>img,.k-test .tt-ph{position:absolute;right:12px;top:12px;bottom:12px;width:130px;height:auto;object-fit:cover;border-radius:16px;background:var(--menta2);display:grid;place-items:center}
.k-test figcaption{display:inline-block;margin-top:12px;background:#E6FBF2;border-radius:14px;padding:6px 12px}
.k-test figcaption b{display:block}
.k-test figcaption small{display:flex;align-items:center;gap:4px;font-size:13px}
.k-test figcaption .ico{width:14px;height:14px}
.k-quiero svg{width:34px!important;height:34px!important;fill:#fff}
.k-cifras{grid-column:1/-1;list-style:none;margin:0;padding:14px 10px;display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));color:#fff}
.k-cifras li{display:flex;align-items:center;gap:12px;justify-content:center}
.k-cifras li+li{border-left:1px solid rgba(156,251,215,.25)}
@media (max-width:700px){.k-cifras li+li{border-left:0}.k-cifras li{justify-content:flex-start}}
.k-cifras .ico{width:44px;height:44px;color:var(--menta)}
.k-cifras b{font-size:clamp(34px,3.4vw,48px);color:var(--menta);line-height:1}
.k-cifras span{font-size:15px;line-height:1.25;color:#E3F1EB}
.k-cifras b.t{display:block;font-size:22px;color:#fff}
@media (max-width:640px){main>section{padding:44px 0}.hh-panel{border-radius:22px;padding:18px}.k-ed,.k-cf,.k-pp,.k-ag{border-radius:22px;padding:12px}}
"""

JS_CHAT = r"""<script>(function(){var X=document.getElementById('cx');if(!X)return;
var D=JSON.parse(document.getElementById('cx-data').textContent),M=document.getElementById('cx-msgs'),F=document.getElementById('cx-in'),T=document.getElementById('cx-txt'),SB=F.querySelector('.cx-send');
var I={pin:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-7-6.2-7-11.5A7 7 0 0 1 19 9.5C19 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.6"/></svg>',
 cama:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18V7M3 13h18v5M21 13a3 3 0 0 0-3-3h-7v3M7 11.5a1.5 1.5 0 1 0 0-.01"/></svg>',
 bano:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h16v3a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4zM6 12V6a2 2 0 0 1 4 0M7 19l-1 2M17 19l1 2"/></svg>',
 area:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="3.5" width="17" height="17" rx="1.5"/><path d="M3.5 10h7V3.5M14 20.5V14h6.5"/></svg>',
 plata:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="9" cy="6" rx="6" ry="2.5"/><path d="M3 6v4c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5V6M3 10v4c0 1.4 2.7 2.5 6 2.5M3 14v4c0 1.4 2.7 2.5 6 2.5"/><ellipse cx="16" cy="15" rx="5" ry="2.2"/><path d="M11 15v3.5c0 1.2 2.2 2.2 5 2.2s5-1 5-2.2V15"/></svg>',
 per:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="3.5" width="17" height="17" rx="4"/><circle cx="12" cy="10" r="3"/><path d="M7 18a5 5 0 0 1 10 0"/></svg>',
 casa:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 11l9-7 9 7M5 9.5V20h14V9.5M10 20v-5h4v5"/></svg>',
 fl:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
 ok:'<svg viewBox="0 0 18 12" fill="none" stroke="#53BDEB" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M1 6.5l3 3L10 3M7 9.5l1 0L15 2.5"/></svg>',
 wa:'<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm5.3 14.1c-.2.6-1.3 1.2-1.8 1.2-.5.1-1 .2-3.3-.7-2.8-1.1-4.6-4-4.7-4.2-.1-.2-1.1-1.5-1.1-2.9s.7-2 1-2.3c.2-.3.5-.3.7-.3h.5c.2 0 .4 0 .6.5l.8 2c.1.2.1.4 0 .5l-.3.5-.4.4c-.1.1-.3.3-.1.6.2.3.8 1.3 1.6 2.1 1.1 1 2.1 1.3 2.4 1.4.3.1.5.1.6-.1l.9-1c.2-.3.4-.2.6-.1l1.9.9c.3.1.5.2.5.3.1.2.1.7-.1 1.2z"/></svg>',
 mic:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
 env:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3.4 20.4l17.4-7.5a1 1 0 0 0 0-1.8L3.4 3.6a1 1 0 0 0-1.4 1.1L3.6 11 13 12l-9.4 1-1.6 6.3a1 1 0 0 0 1.4 1.1z"/></svg>'};
var TIP={apartamento:'Apartamento',apartaestudio:'Apartaestudio',penthouse:'Penthouse',casa:'Casa',local:'Local',oficina:'Oficina',parqueadero:'Parqueadero',lote:'Lote',habitacion:'Habitación'};
var SINHAB={local:1,oficina:1,parqueadero:1,lote:1};
function nz(s){return String(s||'').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g,'').replace(/[^a-z0-9$.,:\n ]/g,' ')}
function es(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function has(t,w){return new RegExp('(^|[^a-z])'+w+'([^a-z]|$)').test(t)}
function pesos(v){return '$'+Math.round(v).toLocaleString('es-CO')}
function hora(){var d=new Date(),h=d.getHours(),m=d.getMinutes();return (h%12||12)+':'+(m<10?'0':'')+m+(h<12?' a. m.':' p. m.')}
// zonas: conjuntos, barrios, localidades y ciudades
var Z=[];D.c.forEach(function(c){[[c.n,'c'],[c.co,'c'],[c.b,'b'],[c.l,'b'],[c.ci,'ci']].forEach(function(p){var t=nz(p[0]).replace(/[^a-z0-9 ]/g,' ').replace(/ +/g,' ').trim();if(!t||t.length<4)return;
 var z=Z.filter(function(x){return x.t==t})[0];if(!z){z={t:t,n:p[0],k:p[1],s:[]};Z.push(z)}if(z.s.indexOf(c.s)<0)z.s.push(c.s)})});
Z.sort(function(a,b){return b.t.length-a.t.length});
var st,paso,PASOS=['op','zona','m2','max','tel','nombre'];
function reset(){st={op:'',tipo:'',zona:null,m2min:0,m2max:0,max:0,tel:'',nombre:'',ok:{}};paso='op'}
function abajo(){M.scrollTop=M.scrollHeight}
function burbuja(html,yo,cls){var d=document.createElement('div');d.className='cx-m'+(yo?' cx-yo':'')+(cls?' '+cls:'');d.innerHTML=html+'<time>'+hora()+(yo?' '+I.ok:'')+'</time>';M.appendChild(d);abajo();return d}
function escribiendo(ms,fn){var d=document.createElement('div');d.className='cx-m cx-tp';d.innerHTML='<i></i><i></i><i></i>';M.appendChild(d);abajo();setTimeout(function(){d.remove();fn();abajo()},ms)}
function chips(arr){var d=document.createElement('div');d.className='cx-ch';arr.forEach(function(t){var b=document.createElement('button');b.type='button';b.textContent=t;b.addEventListener('click',function(){d.remove();usuario(t)});d.appendChild(b)});M.appendChild(d);abajo()}
function quitarChips(){[].slice.call(M.querySelectorAll('.cx-ch')).forEach(function(x){x.remove()})}
function waBtn(msg,txt,ev){var a=document.createElement('a');a.className='cx-wa';a.target='_blank';a.rel='noopener';a.setAttribute('data-wa',msg);a.setAttribute('data-num',D.np);a.setAttribute('data-conjunto',st.zona&&st.zona.s.length==1?st.zona.n:'');a.setAttribute('data-op',st.op||'');
 a.href='https://wa.me/'+D.np+'?text='+encodeURIComponent(msg.replace('{origen}','en soypetra.com'));a.innerHTML=I.wa+'<span>'+txt+'</span>';
 if(ev)a.addEventListener('click',function(){try{gtag('event',ev,{op:st.op,zona:st.zona?st.zona.n:'',m2min:st.m2min,m2max:st.m2max,max:st.max})}catch(e){}});
 var w=document.createElement('div');w.className='cx-ch';w.appendChild(a);M.appendChild(w);window.petraWA&&petraWA(w);abajo()}
function dinero(txt,forzar){var t=nz(txt),best=0;if(!forzar&&!/\$|presupuesto|precio|hasta|maximo|max |millon|mill|palo|mil |mil$|cop|canon|pagar|valor/.test(t))return 0;
 var re=/(\$ ?)?([0-9][0-9.,]*) *(millones|millon|mill|mll|palos|palo|m|mil|k)?(?![a-z])/g,m;
 while((m=re.exec(t))){var s=m[2].replace(/[.,]$/,''),u=m[3]||'',v;
  if(/^3[0-9]{9}$/.test(s)&&!m[1])continue;
  if(/^(millones|millon|mill|mll|palos|palo|m)$/.test(u))v=parseFloat(s.replace(/\./g,'').replace(',','.'))*1e6;
  else if(u=='mil'||u=='k')v=parseFloat(s.replace(/\./g,'').replace(',','.'))*1e3;
  else v=+s.replace(/[.,]/g,'');
  if(v>=100000&&v<5e10&&v>best)best=v}
 return best}
function leer(txt){var t=nz(txt),o={};
 if(/arriend|arrend|alquil|rentar|renta /.test(t))o.op='arriendo';else if(/venta|compr|vend/.test(t))o.op='venta';
 var tk=['apartaestudio','aparta estudio','penthouse','apartamento','apto','casa','local','oficina','parqueadero','garaje','lote'],tv=['apartaestudio','apartaestudio','penthouse','apartamento','apartamento','casa','local','oficina','parqueadero','parqueadero','lote'];
 for(var i=0;i<tk.length;i++){if(has(t,tk[i]+'s?')){o.tipo=tv[i];break}}
 var d=dinero(txt,false);if(d)o.max=d;
 for(var j=0;j<Z.length;j++){if(has(t.replace(/[^a-z0-9 \n]/g,' ').replace(/ +/g,' '),Z[j].t)){o.zona={s:Z[j].s,n:Z[j].n};break}}
 return o}
function leerM2(txt){var t=nz(txt).replace(/m2|m²|mts2?|metros?|cuadrados?/g,' '),n=(t.match(/[0-9]+/g)||[]).map(Number).filter(function(v){return v>=10&&v<=5000});if(!n.length)return null;
 var mn=/min|desde|mas de|al menos|mayor/.test(t),mx=/max|hasta|menos de|menor/.test(t);
 if(n.length>=2)return [Math.min(n[0],n[1]),Math.max(n[0],n[1])];
 if(mx&&!mn)return [0,n[0]];return [n[0],0]}
function leerTel(txt){var d=String(txt).replace(/[^0-9]/g,'');if(d.length==12&&d.indexOf('57')==0)d=d.slice(2);return /^3[0-9]{9}$/.test(d)?d:''}
function leerNombre(txt){var s=String(txt).replace(/^\s*(hola[,!. ]*)?(me llamo|mi nombre es|soy|nombre:?)\s*/i,'').replace(/[^A-Za-zÁÉÍÓÚÑÜáéíóúñü ]/g,' ').trim().split(/\s+/).filter(Boolean).slice(0,2);
 return s.map(function(w){return w.charAt(0).toUpperCase()+w.slice(1).toLowerCase()}).join(' ')}
function noImporta(t){return /no importa|cualquier|da igual|indiferente|ninguna|todas|todos|sin preferencia|omitir|prefiero no|no tengo|^no$/.test(t)}
// ---------- búsqueda
function tipoTxt(){return st.tipo?TIP[st.tipo].toLowerCase():'inmueble'}
function m2Txt(){return st.m2min&&st.m2max?'de '+st.m2min+' a '+st.m2max+' m²':st.m2min?'desde '+st.m2min+' m²':st.m2max?'hasta '+st.m2max+' m²':''}
function resumen(){return [tipoTxt(),'en '+st.op,st.zona?(st.zona.n.indexOf('cerca')==0?'':'en ')+st.zona.n:'',m2Txt(),st.max?'por máximo '+pesos(st.max)+(st.op=='arriendo'?' al mes':''):''].filter(Boolean).join(' ')}
function datos(){return (st.nombre?' Me llamo '+st.nombre+'.':'')+(st.tel?' Mi WhatsApp: '+st.tel+'.':'')}
function filtrar(sinZona){var R=D.i.filter(function(x){return x.o==st.op&&x.t!='habitacion'&&(!st.tipo||x.t==st.tipo)&&(sinZona||!st.zona||st.zona.s.indexOf(x.s)>-1)&&(!st.m2min||!x.m||x.m>=st.m2min)&&(!st.m2max||!x.m||x.m<=st.m2max)&&(!st.max||!x.p||x.p<=st.max)});
 R.forEach(function(x){x.sc=(x.p?2:0)+(x.m?2:0)+(x.f?1:0)+(x.h?1:0)});R.sort(function(a,b){return b.sc-a.sc});return R}
function tarjeta(x){var d=[x.h?'<span>'+I.cama+x.h+' hab.</span>':'',x.b?'<span>'+I.bano+x.b+(x.b==1?' baño':' baños')+'</span>':'',x.m?'<span>'+I.area+x.m+' m²</span>':''].join('');
 return '<article class="cx-c"><a class="cx-f" href="'+x.u+'">'+(x.f?'<img src="'+x.f+'" alt="" loading="lazy">':'<span class="cx-ph">'+I.casa+'</span>')+'<span class="cx-b '+x.o+'">'+(x.o=='venta'?'Venta':'Arriendo')+'</span></a>'+
 '<h4><a href="'+x.u+'">'+es(x.tt)+' – '+es(x.cn)+'</a></h4>'+(d?'<p class="cx-d">'+d+'</p>':'')+
 '<p class="cx-p">'+(x.p?'COP '+Math.round(x.p).toLocaleString('es-CO')+(x.o=='arriendo'?' / mes':''):'Precio: consultar')+'</p><a class="cx-v" href="'+x.u+'">Ver detalle '+I.fl+'</a></article>'}
function mostrar(){paso='resultados';var R=filtrar(false),otros=false;if(!R.length&&st.zona){R=filtrar(true);otros=true}
 try{gtag('event','chat_busqueda',{op:st.op,zona:st.zona?st.zona.n:'',m2min:st.m2min,m2max:st.m2max,max:st.max,whatsapp:st.tel?1:0,resultados:otros?0:R.length})}catch(e){}
 escribiendo(900,function(){burbuja('¡Gracias'+(st.nombre?', '+es(st.nombre):'')+'! 🙌<br>Voy a buscar las mejores opciones que se ajusten a tu necesidad. En un momento te comparto las propiedades disponibles. 🏠');
  escribiendo(1300,function(){
   if(!R.length){burbuja('Hoy no tengo un '+es(resumen())+' disponible. 😕<br>Activa una alerta y te escribimos por WhatsApp apenas aparezca uno.')}
   else{burbuja(otros?(st.zona.n.indexOf('cerca')==0?'C'+es(st.zona.n.slice(1)):'En '+es(st.zona.n))+' no tengo eso disponible hoy, pero mira estas opciones '+(st.op=='venta'?'en venta':'en arriendo')+' en otros conjuntos:':'Encontré <b>'+R.length+(R.length==1?' inmueble':' inmuebles')+'</b> para ti: '+es(resumen())+'.');
    var c=document.createElement('div');c.className='cx-car';c.innerHTML=R.slice(0,8).map(tarjeta).join('')+(R.length>8?'<a class="cx-mas" href="#buscar">Ver los '+R.length+' en el mapa '+I.fl+'</a>':'');M.appendChild(c);abajo()}
   setTimeout(function(){burbuja('¿Quieres que te avise por WhatsApp cuando llegue algo nuevo que coincida? 🔔');
    waBtn('Hola PETRA, quiero activar una alerta: avísenme cuando aparezca un '+resumen()+'.'+datos(),'Activar alerta por WhatsApp','alerta_creada');
    chips(['Nueva búsqueda','Hablar con un asesor'])},500)})})}
function geobuscar(q,fn){var u='https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&countrycodes=co&accept-language=es&viewbox=-74.35,5.15,-73.85,4.45&bounded=1&q='+encodeURIComponent(q);
 fetch(u).then(function(r){return r.json()}).then(function(a){if(!a||!a[0])return fn(null);var la=+a[0].lat,lo=+a[0].lon,P=D.c.filter(function(c){return c.lat&&c.k}).map(function(c){var r=Math.PI/180,x=Math.sin((c.lat-la)*r/2),y=Math.sin((c.lng-lo)*r/2);return {s:c.s,d:12742*Math.asin(Math.sqrt(x*x+Math.cos(la*r)*Math.cos(c.lat*r)*y*y))}}).sort(function(a,b){return a.d-b.d});
  var cerca=P.filter(function(p){return p.d<=4});if(!cerca.length)cerca=P.slice(0,1);fn(cerca.length?{s:cerca.map(function(p){return p.s}),n:'cerca de '+(a[0].name||q),d:P[0].d}:null)}).catch(function(){fn(null)})}
// ---------- flujo: una pregunta a la vez
function preguntar(p,pre){paso=p;escribiendo(700,function(){
 if(pre)burbuja(pre);
 if(p=='op'){burbuja('¿Qué estás buscando? 👇');chips(['Busco Arriendo','Busco Comprar','Quiero publicar mi inmueble'])}
 else if(p=='zona'){burbuja(I.pin+' ¿En qué zona o conjunto te interesa?<small class="cx-ej">Ej. '+es(D.c[0]?D.c[0].n:'')+(D.ej?', '+es(D.ej):'')+'</small>','','cx-pq');chips(['Cualquier zona'])}
 else if(p=='m2'){burbuja(I.area+' Metros cuadrados: ¿mínimo y/o máximo?<small class="cx-ej">Ej. «60 a 90», «mínimo 60» o «máximo 80»</small>','','cx-pq');chips(['No importa'])}
 else if(p=='max'){burbuja(I.plata+(st.op=='venta'?' ¿Cuál es tu presupuesto?':' ¿Cuál es tu presupuesto mensual?')+'<small class="cx-ej">Ej. '+(st.op=='venta'?'«250 millones»':'«$1.500.000»')+'</small>','','cx-pq');chips(['No importa'])}
 else if(p=='tel'){burbuja(I.wa+' ¿Cuál es tu número de WhatsApp?<small class="cx-ej">Para avisarte de nuevas opciones. Ej. 300 123 4567</small>','','cx-pq');chips(['Prefiero no darlo'])}
 else if(p=='nombre'){burbuja(I.per+' ¿Cuál es tu nombre?','','cx-pq')}})}
function siguiente(pre){quitarChips();for(var i=0;i<PASOS.length;i++){if(!st.ok[PASOS[i]])return preguntar(PASOS[i],pre)}mostrar()}
function publicar(){escribiendo(800,function(){burbuja('¡Qué bien! 🙌 Publicar con PETRA no tiene costo inicial. Escríbenos por WhatsApp y te ayudamos a publicarlo en tu conjunto.');waBtn('Hola PETRA, quiero publicar mi inmueble.','Publicar mi inmueble por WhatsApp','publicar_click')})}
function usuario(txt){txt=String(txt).trim();if(!txt)return;quitarChips();burbuja(es(txt).replace(/\n/g,'<br>'),true);var t=nz(txt);
 if(/nueva busqueda|reiniciar|empezar de nuevo|otra busqueda/.test(t)){reset();return siguiente('¡Listo! Empecemos de nuevo. 🏠')}
 if(/publicar|mi inmueble|vender mi|arrendar mi|soy propietari/.test(t))return publicar();
 if(/asesor|humano|una persona|hablar con|agente/.test(t)){escribiendo(700,function(){burbuja('Claro, te paso con nuestro equipo por WhatsApp. 😊');waBtn('Hola PETRA, quiero hablar con un asesor. Busco un '+(st.op?resumen():'inmueble')+'.'+datos(),'Hablar con un asesor','asesor_click')});return}
 if(paso=='resultados'){escribiendo(500,function(){burbuja('¿Quieres hacer otra búsqueda o hablar con un asesor? 😊');chips(['Nueva búsqueda','Hablar con un asesor'])});return}
 if(paso=='op'){var o=leer(txt);if(!o.op)return siguiente('Para ayudarte necesito saber si buscas en <b>arriendo</b> o para <b>comprar</b>.');
  st.op=o.op;st.ok.op=1;if(o.tipo)st.tipo=o.tipo;if(o.zona){st.zona=o.zona;st.ok.zona=1}if(o.max){st.max=o.max;st.ok.max=1}
  return siguiente('¡Perfecto! Te ayudo a encontrar '+(st.op=='venta'?'tu inmueble para comprar':'tu arriendo')+'. 🙌')}
 if(paso=='zona'){st.ok.zona=1;if(noImporta(t)){st.zona=null;return siguiente()}
  var z=leer(txt).zona;if(z){st.zona=z;return siguiente()}
  escribiendo(700,function(){burbuja('Déjame ubicar «'+es(txt)+'» en el mapa… 📍');geobuscar(txt,function(g){if(g){st.zona=g;siguiente('Encontré conjuntos '+es(g.n)+'. 👌')}else{st.zona=null;siguiente('No ubiqué «'+es(txt)+'», así que buscaré en todas las zonas.')}})});return}
 if(paso=='m2'){if(noImporta(t)){st.ok.m2=1;return siguiente()}var r=leerM2(txt);if(!r)return siguiente('No entendí los metros. 🤔 Escríbelos con números, por ejemplo «60 a 90».');
  st.m2min=r[0];st.m2max=r[1];st.ok.m2=1;return siguiente()}
 if(paso=='max'){if(noImporta(t)){st.ok.max=1;return siguiente()}var v=dinero(txt,true);if(!v)return siguiente('No entendí el valor. 🤔 Escríbelo con números, por ejemplo '+(st.op=='venta'?'«250 millones»':'«1.500.000»')+'.');
  st.max=v;st.ok.max=1;return siguiente()}
 if(paso=='tel'){if(noImporta(t)){st.ok.tel=1;return siguiente()}var n=leerTel(txt);if(!n)return siguiente('Ese número no parece un celular colombiano. 🤔 Escríbelo con 10 dígitos, por ejemplo 300 123 4567.');
  st.tel=n;st.ok.tel=1;return siguiente()}
 if(paso=='nombre'){var nm=leerNombre(txt);if(!nm)return siguiente('¿Me repites tu nombre, por favor?');st.nombre=nm;st.ok.nombre=1;return siguiente()}}
F.addEventListener('submit',function(ev){ev.preventDefault();var v=T.value;T.value='';SB.innerHTML=I.mic;usuario(v)});
T.addEventListener('input',function(){SB.innerHTML=T.value.trim()?I.env:I.mic});
SB.addEventListener('click',function(ev){if(!T.value.trim()){ev.preventDefault();T.focus()}});
var EB=X.querySelector('.cx-emo'),EP=X.querySelector('.cx-emos');EB.addEventListener('click',function(){EP.hidden=!EP.hidden});
EP.addEventListener('click',function(ev){var b=ev.target.closest('button');if(!b)return;T.value+=b.textContent;EP.hidden=true;T.focus();SB.innerHTML=I.env});
X.querySelector('.cx-menu').addEventListener('click',function(){M.innerHTML='';reset();inicio()});
function inicio(){burbuja('¡Hola! 👋 Soy el Asistente Virtual de PETRA.<br>Te ayudo a encontrar tu inmueble ideal. 🏠');chips(['Busco Arriendo','Busco Comprar','Quiero publicar mi inmueble'])}
reset();inicio()})();
</script>"""

JS_LANDING = """
(function(){
var eds=[].slice.call(document.querySelectorAll('.ed3')),f=document.querySelector('.filtros'),mis=[].slice.call(document.querySelectorAll('.mi')),zc=document.getElementById('zc'),sin=document.querySelector('.mis .sin'),ver=document.getElementById('ver-todos'),op='',mp=document.getElementById('mapa'),cj='';
var segs=[].slice.call(document.querySelectorAll('.hh .seg2 button')),N={};if(mp)JSON.parse(mp.dataset.puntos).forEach(function(x){N[x.slug]=x.n});
function n(s){return (s||'').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g,'').replace(/[^a-z0-9]+/g,' ').trim()}
var zsel='',zname='',invz=document.getElementById('invz'),edsw=document.querySelector('.eds'),dt=document.getElementById('der-t'),vb=document.getElementById('volver'),sinz=document.querySelector('.sin-z');
function nm(x){return +String(x.value).replace(/[^0-9]/g,'')||0}
f.querySelectorAll('[data-pesos]').forEach(function(x){x.addEventListener('input',function(){var v=nm(x);x.value=v?'$ '+v.toLocaleString('es-CO'):''})});
function hhCuenta(el,to){var de=+el.textContent||0;if(de==to)return;var b=el.closest('.st-i');if(b){b.classList.remove('bump');void b.offsetWidth;b.classList.add('bump')}if(matchMedia('(prefers-reduced-motion: reduce)').matches){el.textContent=to;return}var t0=performance.now(),d=600;cancelAnimationFrame(el._r);(function paso(t){var x=Math.min(1,(t-t0)/d),y=1-Math.pow(1-x,3);el.textContent=Math.round(de+(to-de)*y);if(x<1)el._r=requestAnimationFrame(paso)})(t0)}
var sf=false;function go(){var FV=sf&&window.petraFavC?petraFavC():[],q=window.petraQIgn?'':n(f.q.value),ti=f.tipo.value,h=0,k=0,a1=nm(f.m2min),a2=nm(f.m2max),p1=nm(f.pmin),p2=nm(f.pmax),activo=!!(q||op||ti||h||a1||a2||p1||p2),cm={},conjs={},kz=0,V=q?null:window.petraVis,nv=V?Object.keys(V).length:99,auto=false;
 mis.forEach(function(c){var d=c.dataset,base=(!op||d.op==op)&&(!ti||d.tipo==ti)&&(!h||(+d.hab||0)>=h)&&(!(a1||a2)||(+d.m2&&(!a1||+d.m2>=a1)&&(!a2||+d.m2<=a2)))&&(!(p1||p2)||(+d.precio&&(!p1||+d.precio>=p1)&&(!p2||+d.precio<=p2)))&&(!q||q.split(' ').every(function(w){return d.q.indexOf(w)>-1}));if(base)cm[d.conj]=(cm[d.conj]||0)+1;var ok=base&&(!cj||d.conj==cj)&&(cj||!V||V[d.conj]);if(ok){k++;conjs[d.conj]=1}var okz=base&&(zsel?d.zona==zsel:cj?d.conj==cj:(auto&&!!V[d.conj]));if(okz)kz++;c.hidden=!okz});
 window.petraEstado={cm:cm,q:q,ci:'',activo:activo,cj:cj};window.petraPintar&&petraPintar();
 segs.forEach(function(b){b.setAttribute('aria-pressed',b.dataset.op==op)});
 var nc=Object.keys(conjs).length;zc.textContent=k+(k==1?' inmueble':' inmuebles')+' en '+(cj?N[cj]:nc+(nc==1?' conjunto':' conjuntos'));
 var ne=0,ksf=0;eds.forEach(function(r){var d=r.dataset,kk=activo?(cm[d.conj]||0):+d.k,nom=q&&q.split(' ').every(function(w){return d.nom.indexOf(w)>-1}),v=(!cj||d.conj==cj)&&(cj||sf||!V||V[d.conj])&&(!activo||kk>0||nom)&&(!sf||FV.indexOf(d.conj)>-1);r.hidden=!v;if(v){ne++;ksf+=kk}
  var nb=r.querySelector('.ed3-n b');if(nb)nb.textContent=kk+(kk==1?' inmueble':' inmuebles');var kb=r.querySelector('.ed3-k');if(kb)kb.textContent=kk;var ks=r.querySelector('.ed3-ks');if(ks)ks.textContent=kk==1?' inmueble disponible':' inmuebles disponibles'});
 zc.textContent=sf?(ne?ne+(ne==1?' edificio guardado':' edificios guardados'):'Aún no tienes favoritos: toca el corazón de un edificio'):(ne?ne+(ne==1?' conjunto conectado':' conjuntos conectados'):'No hay edificios con esos filtros');
 sin.hidden=ne>0||sf;ver.hidden=false;ver.querySelector('span').textContent='Ver todos los edificios';
 var inv=!!(zsel||cj||auto);if(inv)petraInvLlenar();invz.hidden=!inv;edsw.hidden=inv;vb.hidden=!(zsel||cj);sinz.hidden=!inv||kz>0;
 if(inv){if(cj&&UR[cj]){dt.innerHTML='<a href="'+UR[cj]+'">'+(NN[cj]||N[cj]).replace(/[<>&"]/g,'')+'</a>';df.href=UR[cj];df.hidden=false;var dv=document.getElementById('der-fav');if(dv){var fv=window.petraFavC&&petraFavC().indexOf(cj)>-1;dv.dataset.s=cj;dv.setAttribute('aria-pressed',!!fv);dv.setAttribute('aria-label',(fv?'Quitar de':'Guardar en')+' favoritos');dv.hidden=false}}else{var dv2=document.getElementById('der-fav');if(dv2)dv2.hidden=true;dt.textContent=zsel?'Inventario en '+zname:'Inmuebles en la zona';df.hidden=true}zc.textContent=kz+(kz==1?' inmueble disponible':' inmuebles disponibles')+(auto?' en '+nv+(nv==1?' edificio':' edificios'):'');sin.hidden=true;ver.hidden=!kz;ver.querySelector('span').textContent=kz==1?'Ver el inmueble':'Ver los '+kz+' inmuebles';window.petraAlz&&petraAlz(cj?(NN[cj]||N[cj]):(zsel?zname:'esta zona'),op)}else{dt.textContent=sf?'Mis favoritos':'Edificios de la zona';df.hidden=true;window.petraAlz&&petraAlz('')}
 var sk=inv?kz:(sf?ksf:k),se=inv?(cj?1:(auto?nv:ne)):ne,e1=document.getElementById('st-k');if(e1){hhCuenta(e1,sk);document.getElementById('st-kl').textContent=sk==1?'inmueble disponible':'inmuebles disponibles';hhCuenta(document.getElementById('st-e'),se);document.getElementById('st-el').textContent=(se==1?'edificio':'edificios')+(sf?' guardados':' en la zona')}
 var nf=0;[ti,a1||a2,p1||p2].forEach(function(x){if(x)nf++});var fb=document.getElementById('fbn');if(fb){fb.textContent=nf;fb.hidden=!nf}
 window.petraMov&&petraMov({cj:cj,zsel:zsel,nom:cj?(NN[cj]||N[cj]):zname,op:op,ti:ti,a:a1||a2,p:p1||p2})}
window.petraInventario=function(zs,zn,sl){zsel=zs;zname=zn;cj=sl||'';var w=document.getElementById('wa-z');w.setAttribute('data-wa','Hola, vi {origen} la zona '+zn+'. ¿Qué tienen disponible?');w.removeAttribute('data-listo');window.petraWA&&petraWA(sinz);go();document.querySelector('.mis').scrollTop=0;invz.scrollLeft=0;
 if(window.innerWidth<1080&&document.body.classList.contains('vlista'))document.getElementById('resultados').scrollIntoView({behavior:'smooth',block:'start'})};
vb.addEventListener('click',function(){zsel='';cj='';go();window.petraM&&petraM.closePopup()});
var UR={},NN={},df=document.getElementById('der-ficha');eds.forEach(function(r){var a=r.querySelector('h3 a');UR[r.dataset.conj]=a.getAttribute('href').split('#')[0];NN[r.dataset.conj]=a.textContent;
 r.addEventListener('click',function(ev){if(ev.target.closest('.btn.wa')||ev.target.closest('.pfav')||ev.ctrlKey||ev.metaKey||ev.shiftKey)return;ev.preventDefault();petraElegir(r.dataset.conj);
  var m=window.petraMk&&petraMk[r.dataset.conj];if(m&&window.petraM)petraM.flyTo(m.getLatLng(),Math.max(petraM.getZoom(),14),{duration:.7})})});
window.petraVolver=function(){if(cj||zsel){zsel='';cj='';go()}};
segs.forEach(function(b){b.addEventListener('click',function(){op=op==b.dataset.op?'':b.dataset.op;go()})});
window.petraGo=go;function sinBz(){if(window.petraM&&window.petraBz){petraM.removeLayer(petraBz);petraBz=null}var c=document.getElementById('cerca');if(c)c.hidden=true}function hayPin(){return !!(window.petraP&&window.petraMk)&&petraP.some(function(x){var m=petraMk[x.slug];return m&&!m._v})}
f.addEventListener('submit',function(ev){ev.preventDefault();cj='';var qq=n(f.q.value);if(qq&&window.petraBarrio&&!eds.some(function(r){return qq.split(' ').every(function(w){return r.dataset.nom.indexOf(w)>-1})})){petraBarrio(f.q.value);return}window.petraQIgn=false;go();if(qq&&window.petraBarrio&&!hayPin()){petraBarrio(f.q.value,1)}else{sinBz();window.petraEncuadrar&&petraEncuadrar()}if(window.innerWidth<1080){var w=document.querySelector('.mapa-wrap');w&&w.scrollIntoView({behavior:'smooth',block:'start'})}});
var tB;f.q.addEventListener('input',function(){clearTimeout(tB);var v=n(f.q.value);if(v.length<3)return;tB=setTimeout(function(){if(n(f.q.value)!=v||!window.petraBarrio)return;if(!eds.some(function(r){return !r.hidden}))petraBarrio(f.q.value);else if(!hayPin())petraBarrio(f.q.value,1);else{sinBz();window.petraEncuadrar&&petraEncuadrar()}},900)});
f.addEventListener('input',function(){cj='';window.petraQIgn=false;var c=document.getElementById('cerca');if(c)c.hidden=true;go()});f.addEventListener('change',function(){cj='';go()});
document.getElementById('mi-ubicacion').addEventListener('click',function(){var b=this,sp=b.querySelector('span'),lb=document.querySelector('.loc-b');function msg(t){if(sp)sp.textContent=t;window.petraAviso&&petraAviso(t)}
 if(f.q.value||window.petraQIgn){clearTimeout(tB);f.q.value='';var bt=document.getElementById('btop-in');if(bt)bt.value='';cj='';window.petraQIgn=false;sinBz();go()}
 if(!navigator.geolocation||!window.isSecureContext&&location.hostname!='localhost'){msg('Tu navegador no permite ubicarte');return}if(lb)lb.classList.add('cargando');if(document.body.classList.contains('fhoja')){document.body.classList.remove('fhoja');var fb=document.getElementById('btop-f');fb&&fb.setAttribute('aria-expanded','false')}
 navigator.geolocation.getCurrentPosition(function(p){if(lb)lb.classList.remove('cargando');if(sp)sp.textContent='Usar mi ubicación';window.petraYo&&petraYo(p.coords.latitude,p.coords.longitude)},function(e){if(lb)lb.classList.remove('cargando');msg(e&&e.code==1?'Activa el permiso de ubicación para soypetra.com en tu navegador':'No pudimos ubicarte, intenta de nuevo')},{enableHighAccuracy:true,timeout:12000,maximumAge:60000})});
window.petraElegir=function(s){cj=s;zsel='';var w=document.getElementById('wa-z');w.setAttribute('data-wa','Hola, vi {origen} el conjunto '+N[s]+'. ¿Qué tienen disponible?');w.removeAttribute('data-listo');window.petraWA&&petraWA(sinz);go();document.querySelector('.mis').scrollTop=0;window.petraVisto&&petraVisto(s);pintarRec();if(window.innerWidth<1080&&document.body.classList.contains('vlista'))document.getElementById('resultados').scrollIntoView({behavior:'smooth',block:'start'})};
window.petraGo=go;go();
ver.addEventListener('click',function(){if(invz.hidden){ver.href='/conjuntos/';return}var q=[];if(cj)q.push('conjunto='+cj);if(op)q.push('op='+op);ver.href='/inmobiliaria/'+(q.length?'?'+q.join('&'):'')});
// portada: accesos, filtros desplegables, favoritos y alerta por WhatsApp
(function(){var fbt=document.getElementById('fbtn'),fp=document.getElementById('fpanel'),hf=document.getElementById('hn-fav'),he=document.getElementById('hn-eds');
 function abrir(on){f.classList.toggle('fab',on);fbt.setAttribute('aria-expanded',on)}
 fbt.addEventListener('click',function(){abrir(!f.classList.contains('fab'))});
 document.addEventListener('pointerdown',function(ev){if(f.classList.contains('fab')&&!f.contains(ev.target))abrir(false)},true);
 document.addEventListener('keydown',function(ev){if(ev.key=='Escape')abrir(false)});
 (function(){if(!matchMedia('(hover:hover)').matches||matchMedia('(prefers-reduced-motion:reduce)').matches)return;document.querySelectorAll('.hh-nav .hn').forEach(function(b){b.addEventListener('mousemove',function(ev){var r=b.getBoundingClientRect();b.style.setProperty('--mx',(ev.clientX-r.left)+'px');b.style.setProperty('--my',(ev.clientY-r.top)+'px')})});document.addEventListener('pointerdown',function(ev){var b=ev.target.closest&&ev.target.closest('.hh-nav .hn,.eds .ed3-inv,#ver-todos');if(b){var r=b.getBoundingClientRect(),o=document.createElement('span');o.className='rip';o.style.left=(ev.clientX-r.left)+'px';o.style.top=(ev.clientY-r.top)+'px';b.appendChild(o);setTimeout(function(){o.remove()},650)}var h=ev.target.closest&&ev.target.closest('.ed3-fav');if(h){h.classList.remove('pop');void h.offsetWidth;h.classList.add('pop');setTimeout(function(){h.classList.remove('pop')},460)}})})();
 document.querySelectorAll('.franja2 li[data-go]').forEach(function(l){function ir(){var t=document.getElementById(l.dataset.go);if(t)t.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth'})}l.addEventListener('click',ir);l.addEventListener('keydown',function(ev){if(ev.key=='Enter'||ev.key==' '){ev.preventDefault();ir()}});l.addEventListener('mousemove',function(ev){var r=l.getBoundingClientRect();l.style.setProperty('--mx',(ev.clientX-r.left)+'px');l.style.setProperty('--my',(ev.clientY-r.top)+'px')})});
 (function(){var sec=document.getElementById('verificacion');if(!sec||!matchMedia('(min-width:1080px) and (hover:hover)').matches||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
 var eds=[].slice.call(sec.querySelectorAll('.vp-ed')),W=[],raf=0,mx=0,my=0;
 eds.forEach(function(sv){sv.querySelectorAll('.vw,.vt').forEach(function(w){w.style.setProperty('--d',(Math.random()*.6).toFixed(2)+'s')})});
 function medir(){W=[];eds.forEach(function(sv){sv.querySelectorAll('.vw').forEach(function(w){var r=w.getBoundingClientRect();W.push([w,r.left+r.width/2,r.top+r.height/2])})})}
 function paso(){raf=0;eds.forEach(function(sv){var r=sv.getBoundingClientRect(),dentro=mx>r.left&&mx<r.right&&my>r.top+r.height*.25&&my<r.bottom;if(dentro&&!sv.classList.contains('on')){sv.classList.add('on');medir()}else if(!dentro)sv.classList.remove('on')});
  W.forEach(function(x){var dx=x[1]-mx,dy=x[2]-my;x[0].classList.toggle('cerca',dx*dx+dy*dy<3600)})}
 sec.addEventListener('mousemove',function(ev){mx=ev.clientX;my=ev.clientY;if(!raf)raf=requestAnimationFrame(paso)});
 sec.addEventListener('mouseleave',function(){mx=my=-9999;paso()});window.addEventListener('scroll',function(){W=[];eds.forEach(function(sv){sv.classList.remove('on')})},{passive:true});
 sec.querySelectorAll('.vp3-c').forEach(function(c){c.addEventListener('mousemove',function(ev){var r=c.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;c.style.setProperty('--ry',(x*10).toFixed(2)+'deg');c.style.setProperty('--rx',(-y*8).toFixed(2)+'deg')});c.addEventListener('mouseleave',function(){c.style.setProperty('--ry','0deg');c.style.setProperty('--rx','0deg')})})})();
 (function(){var sec=document.getElementById('como-funciona');if(!sec||!matchMedia('(min-width:1080px) and (hover:hover)').matches||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
 sec.querySelectorAll('.cf2-cal-g i').forEach(function(c,i){c.style.setProperty('--d',(i*.018).toFixed(3)+'s')});
 sec.querySelectorAll('.cf2-l>li').forEach(function(c){c.addEventListener('mousemove',function(ev){var r=c.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;c.style.setProperty('--ry',(x*12).toFixed(2)+'deg');c.style.setProperty('--rx',(-y*8).toFixed(2)+'deg')});c.addEventListener('mouseleave',function(){c.style.setProperty('--ry','0deg');c.style.setProperty('--rx','0deg')})})})();
 (function(){var sec=document.getElementById('propietarios');if(!sec||!matchMedia('(min-width:1080px) and (hover:hover)').matches||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
 var iz=sec.querySelector('.pp4-izq'),im=sec.querySelector('.pp4-foto img');if(iz&&im){iz.addEventListener('mousemove',function(ev){var r=iz.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;im.style.setProperty('--px',(-x*18).toFixed(1)+'px');im.style.setProperty('--py',(-y*14).toFixed(1)+'px')});iz.addEventListener('mouseleave',function(){im.style.setProperty('--px','0px');im.style.setProperty('--py','0px')})}
 sec.querySelectorAll('.pp4-tar li').forEach(function(c){c.addEventListener('mousemove',function(ev){var r=c.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;c.style.setProperty('--ry',(x*14).toFixed(2)+'deg');c.style.setProperty('--rx',(-y*12).toFixed(2)+'deg')});c.addEventListener('mouseleave',function(){c.style.setProperty('--ry','0deg');c.style.setProperty('--rx','0deg')})})})();
 (function(){var sec=document.getElementById('agentes');if(!sec||!matchMedia('(min-width:1080px) and (hover:hover)').matches||matchMedia('(prefers-reduced-motion:reduce)').matches)return;
 var f=sec.querySelector('.ag4-f');sec.addEventListener('mousemove',function(ev){var r=sec.getBoundingClientRect();sec.style.setProperty('--sx',((ev.clientX-r.left)/r.width-.5).toFixed(3));sec.style.setProperty('--sy',((ev.clientY-r.top)/r.height-.5).toFixed(3));if(f){var q=f.getBoundingClientRect();f.style.setProperty('--fx',Math.max(-1,Math.min(1,((ev.clientX-q.left)/q.width-.5)*2)).toFixed(3));f.style.setProperty('--fy',Math.max(-1,Math.min(1,((ev.clientY-q.top)/q.height-.5)*2)).toFixed(3))}});
 sec.addEventListener('mouseleave',function(){['--sx','--sy'].forEach(function(k){sec.style.setProperty(k,0)});if(f){f.style.setProperty('--fx',0);f.style.setProperty('--fy',0)}});
 sec.querySelectorAll('.ag4-l li').forEach(function(c){c.addEventListener('mousemove',function(ev){var r=c.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;c.style.setProperty('--ry',(x*16).toFixed(2)+'deg');c.style.setProperty('--rx',(-y*12).toFixed(2)+'deg')});c.addEventListener('mouseleave',function(){c.style.setProperty('--ry','0deg');c.style.setProperty('--rx','0deg')})})})();
 function favMarcar(){var F=window.petraFavC?petraFavC():[];document.querySelectorAll('.ed3-fav').forEach(function(b){var on=F.indexOf(b.dataset.s)>-1;b.setAttribute('aria-pressed',on);b.setAttribute('aria-label',(on?'Quitar de':'Guardar en')+' favoritos')});var c=document.getElementById('hn-favn');if(c){c.textContent=F.length;c.hidden=!F.length}}
 document.addEventListener('click',function(ev){if(ev.target.closest&&ev.target.closest('.pfav'))setTimeout(function(){favMarcar();if(sf)go()},0)},true);
 window.addEventListener('load',favMarcar);setTimeout(favMarcar,0);
 function lista(){var m=document.querySelector('.mis');if(m)m.scrollTop=0}
 function modo(fav){sf=fav;hf.setAttribute('aria-pressed',fav);he.setAttribute('aria-pressed',false);zsel='';cj='';window.petraM&&petraM.closePopup();go();lista()}
 hf.addEventListener('click',function(){modo(!sf)});
 he.addEventListener('click',function(){sf=false;hf.setAttribute('aria-pressed',false);zsel='';cj='';op='';f.reset();window.petraQIgn=false;window.petraM&&petraM.closePopup();go();window.petraEncuadrar&&petraEncuadrar();lista();he.setAttribute('aria-pressed',true);setTimeout(function(){he.setAttribute('aria-pressed',false)},900)});
 document.getElementById('hn-buscar').addEventListener('click',function(){f.q.focus();var b=document.querySelector('.fbar');if(b){b.classList.remove('pulso');void b.offsetWidth;b.classList.add('pulso')}});
 function alerta(){var z=cj?(NN[cj]||N[cj]):(zsel?zname:(f.q.value||'').trim()),num=document.getElementById('st-al').dataset.num,
  t='Hola PETRA, quiero crear una alerta: avísenme por WhatsApp cuando llegue un inmueble nuevo'+(op?' en '+op:'')+(f.tipo.value?' ('+f.tipo.options[f.tipo.selectedIndex].text.toLowerCase()+')':'')+(z?' en '+z:'')+'.';
  window.gtag&&gtag('event','alerta_whatsapp',{zona:z||'',op:op||''});window.open('https://wa.me/'+num+'?text='+encodeURIComponent(t),'_blank','noopener')}
 document.getElementById('st-al').addEventListener('click',alerta);document.getElementById('hn-alerta').addEventListener('click',alerta);
 var quieto=matchMedia('(prefers-reduced-motion: reduce)').matches,mis=document.querySelector('.mis');
 // al pasar por un pin, la tarjeta del edificio se resalta y aparece en la lista
 window.addEventListener('load',function(){var o=window.petraHL;if(!o)return;window.petraHL=function(sl,on,solo){o(sl,on,solo);if(!on||solo||innerWidth<1080||!mis)return;var c=mis.querySelector('.eds .ed3[data-conj="'+sl+'"]');if(!c||c.hidden)return;var r=c.getBoundingClientRect(),m=mis.getBoundingClientRect();if(r.top<m.top||r.bottom>m.bottom)mis.scrollTo({top:mis.scrollTop+r.top-m.top-12,behavior:quieto?'auto':'smooth'})}});
 // el buscador sugiere zonas reales mientras está vacío
 var zonas=[];eds.forEach(function(r){var l=r.querySelector('.ed3-l');if(l){var z=l.textContent.trim().replace(/ *\(.*\)$/,'');if(z&&zonas.indexOf(z)<0)zonas.push(z)}});
 if(!quieto&&zonas.length&&innerWidth>=1080){var iz=0,ic=0,borra=false,base='Zona, conjunto o código';(function tipea(){var q=f.q;if(document.activeElement==q||q.value){q.placeholder=base;return setTimeout(tipea,1500)}var z=zonas[iz%zonas.length];
  if(!borra){ic++;q.placeholder='Busca en '+z.slice(0,ic);if(ic>=z.length){borra=true;return setTimeout(tipea,1600)}}else{ic--;q.placeholder='Busca en '+z.slice(0,ic);if(ic<=0){borra=false;iz++;q.placeholder=base;return setTimeout(tipea,1800)}}setTimeout(tipea,borra?35:85)})()}
 // las tarjetas que vuelven a aparecer entran con una animación corta
 if(!quieto&&window.MutationObserver){var vis={};eds.forEach(function(r){vis[r.dataset.conj]=!r.hidden});new MutationObserver(function(ms){var n=0;ms.forEach(function(m){var r=m.target;if(!r.classList.contains('ed3'))return;var v=!r.hidden;if(v&&!vis[r.dataset.conj]&&n<10){r.style.animationDelay=(n++*40)+'ms';r.classList.remove('entra');void r.offsetWidth;r.classList.add('entra')}vis[r.dataset.conj]=v})}).observe(document.querySelector('.eds'),{attributes:true,subtree:true,attributeFilter:['hidden']})}
})();
// onda al hacer clic en los controles del buscador
document.querySelectorAll('.hh-izq .seg2 button,.hh-izq .btn.nar').forEach(function(el){el.addEventListener('click',function(ev){if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;var r=el.getBoundingClientRect(),d=Math.max(r.width,r.height),o=document.createElement('span');o.className='petra-onda';o.style.width=o.style.height=d+'px';o.style.left=(ev.clientX-r.left-d/2)+'px';o.style.top=(ev.clientY-r.top-d/2)+'px';el.appendChild(o);setTimeout(function(){o.remove()},650)})});
// resaltar pin al pasar por un inmueble o edificio, y viceversa
function petraHL(sl,on,solopin){var m=window.petraMk&&petraMk[sl];if(m&&m.getElement())m.getElement().classList.toggle('hl',on);if(solopin)return;document.querySelectorAll('.mi[data-conj="'+sl+'"],.ed3[data-conj="'+sl+'"]').forEach(function(e){e.classList.toggle('hl',on)})}
window.petraHL=petraHL;
document.querySelectorAll('.mi,.ed3').forEach(function(e){e.addEventListener('mouseenter',function(){petraHL(e.dataset.conj,true,1)});e.addEventListener('mouseleave',function(){petraHL(e.dataset.conj,false,1)})});
// interacciones: inclinación 3D, revelado al bajar, latido de favoritos
(function(){var red=matchMedia('(prefers-reduced-motion: reduce)').matches,fino=matchMedia('(hover:hover) and (pointer:fine)').matches;
 function tilt(el){if(red||!fino)return;el.addEventListener('mousemove',function(ev){var r=el.getBoundingClientRect(),x=(ev.clientX-r.left)/r.width-.5,y=(ev.clientY-r.top)/r.height-.5;el.style.transform='perspective(900px) rotateX('+(-y*6)+'deg) rotateY('+(x*8)+'deg) translateY(-6px)'});
  el.addEventListener('mouseleave',function(){el.style.transform=''})}
 document.querySelectorAll('.ofc').forEach(tilt);
 new MutationObserver(function(){document.querySelectorAll('.rc:not([data-t])').forEach(function(e){e.dataset.t=1;tilt(e)})}).observe(document.querySelector('.rec-l')||document.body,{childList:true});
 document.querySelectorAll('.rc').forEach(function(e){e.dataset.t=1;tilt(e)});
 document.addEventListener('click',function(ev){var f=ev.target.closest&&ev.target.closest('.fav');if(!f)return;f.classList.remove('pop');void f.offsetWidth;f.classList.add('pop')});
 if(!red&&'IntersectionObserver' in window){var io=new IntersectionObserver(function(es){es.forEach(function(en){if(en.isIntersecting){en.target.classList.add('ver');io.unobserve(en.target)}})},{threshold:.12});
  document.querySelectorAll('#alertas .al-box,#recientes .rec-h,#recientes .rec-l,#ofertas .rec-h,.of-l .ofc').forEach(function(e,i){e.classList.add('revela');if(e.classList.contains('ofc'))e.style.transitionDelay=(i%4)*90+'ms';io.observe(e)})}
 var res=document.querySelector('.al-res');if(res){var ult=res.textContent;new MutationObserver(function(){if(res.textContent!=ult){ult=res.textContent;res.classList.remove('pulso');void res.offsetWidth;res.classList.add('pulso')}}).observe(res,{childList:true,subtree:true})}
 document.querySelectorAll('.of-f').forEach(function(b){b.addEventListener('click',function(){setTimeout(function(){document.querySelectorAll('.ofc:not([hidden])').forEach(function(c,i){c.classList.remove('entra');void c.offsetWidth;c.style.animationDelay=i*70+'ms';c.classList.add('entra')})},0)})});
})();
// separar letras de los títulos para la ola
document.querySelectorAll('.rec-h h2').forEach(function(h){var i=0;h.setAttribute('aria-label',h.textContent.trim());
 (function rec(n){[].slice.call(n.childNodes).forEach(function(c){if(c.nodeType==3){var fr=document.createDocumentFragment();c.textContent.split(/( +)/).forEach(function(w){if(!w)return;if(/^ +$/.test(w)){fr.appendChild(document.createTextNode(w));return}var pw=document.createElement('span');pw.className='lp';pw.setAttribute('aria-hidden','true');w.split('').forEach(function(ch){var sp=document.createElement('span');sp.className='lt';sp.style.setProperty('--i',i++);sp.textContent=ch;pw.appendChild(sp)});fr.appendChild(pw)});c.replaceWith(fr)}else if(c.nodeType==1&&!c.classList.contains('rayos'))rec(c)})})(h)});
// alerta del inventario (nombre + WhatsApp)
(function(){var A=document.getElementById('alz');if(!A)return;var B=document.getElementById('alz-b'),F=document.getElementById('alz-f'),S=document.getElementById('alz-s'),E=document.getElementById('alz-err'),OK=document.getElementById('alz-listo'),dest='',dop='';
 try{var g=JSON.parse(localStorage.getItem('petra_alerta')||'{}');if(g.n)F.nombre.value=g.n;if(g.t)F.tel.value=g.t}catch(e){}
 window.petraAlz=function(d,o){if(!d){A.hidden=true;return}if(d!==dest){F.hidden=true;B.setAttribute('aria-expanded','false');OK.hidden=true;E.hidden=true}dest=d;dop=o||'';A.hidden=false;S.textContent='Te avisamos cuando llegue algo nuevo'+(dop?' en '+dop:'')+' a '+d};
 F.addEventListener('input',function(){E.hidden=true});
 B.addEventListener('click',function(){var ab=F.hidden;F.hidden=!ab;OK.hidden=true;B.setAttribute('aria-expanded',ab?'true':'false');if(ab)F.nombre.focus()});
 F.addEventListener('submit',function(ev){ev.preventDefault();var n=F.nombre.value.trim().replace(/ +/g,' '),d=F.tel.value.replace(/[^0-9]/g,'');if(d.length==12&&d.indexOf('57')==0)d=d.slice(2);
  var err=!n?'Escribe tu nombre.':!/^3[0-9]{9}$/.test(d)?'Escribe un celular de 10 dígitos (ej. 300 123 4567).':!F.ok.checked?'Marca la autorización para poder avisarte.':'';
  if(err){E.textContent=err;E.hidden=false;return}E.hidden=true;try{localStorage.setItem('petra_alerta',JSON.stringify({n:n,t:d}))}catch(e){}
  var m='Hola PETRA, soy '+n+' (WhatsApp '+d+'). Quiero activar una alerta: avísenme cuando llegue un inmueble nuevo'+(dop?' en '+dop:'')+' en '+dest+'. Autorizo que me contacten por WhatsApp.';
  window.open('https://wa.me/'+A.dataset.num+'?text='+encodeURIComponent(m),'_blank','noopener');
  try{gtag('event','alerta_creada',{conjunto:dest,operacion:dop})}catch(e){}
  F.hidden=true;B.setAttribute('aria-expanded','false');OK.textContent='¡Listo, '+n.split(' ')[0]+'! Envía el mensaje en WhatsApp y quedará activa tu alerta. 🔔';OK.hidden=false});
})();
// buscador superior (celular) + hoja de filtros
(function(){var T=document.getElementById('btop-in'),B=document.getElementById('btop-f'),H=document.querySelector('.hh-izq'),F=H&&H.querySelector('.filtros');if(!T||!F)return;var Q=F.q;H.id='filtros-hoja';
 T.addEventListener('input',function(){Q.value=T.value;Q.dispatchEvent(new Event('input',{bubbles:true}))});
 Q.addEventListener('input',function(){if(T.value!=Q.value)T.value=Q.value});
 document.getElementById('btop').addEventListener('submit',function(ev){ev.preventDefault();T.blur();Q.value=T.value;if(F.requestSubmit)F.requestSubmit();else F.dispatchEvent(new Event('submit',{cancelable:true}))});
 var bk=document.createElement('div');bk.className='fh-bk';document.body.appendChild(bk);
 var t=document.createElement('p');t.className='fh-t';t.textContent='Filtros';var x=document.createElement('button');x.type='button';x.className='fh-x';x.setAttribute('aria-label','Cerrar filtros');x.textContent='×';H.insertBefore(x,H.firstChild);H.insertBefore(t,H.firstChild);
 function abrir(o){document.body.classList.toggle('fhoja',o);B.setAttribute('aria-expanded',o)}
 B.addEventListener('click',function(){abrir(!document.body.classList.contains('fhoja'))});bk.addEventListener('click',function(){abrir(false)});x.addEventListener('click',function(){abrir(false)});
 F.addEventListener('submit',function(){abrir(false)});document.addEventListener('keydown',function(e){if(e.key=='Escape')abrir(false)});
})();
// celular: chips, modo lista y carrusel inferior estilo portal
(function(){var W=document.querySelector('.mapa-wrap'),A=document.getElementById('chip-area'),AT=document.getElementById('chip-area-t'),CN=document.getElementById('chip-n'),LI=document.getElementById('chip-lista'),vb=document.getElementById('volver'),TP=document.querySelector('.top');if(!W||!A)return;
 function hd(){document.documentElement.style.setProperty('--hdr',TP.offsetHeight+'px')}hd();addEventListener('resize',hd);if(window.ResizeObserver)new ResizeObserver(hd).observe(TP);
 var tMapa=0,eng=0;function ocu(){if(document.body.classList.contains('mapa-ac'))return;document.body.classList.add('mapa-ac');setTimeout(function(){window.petraM&&petraM.invalidateSize({pan:false})},30)}
 function eg(){if(eng||!window.petraM)return;eng=1;petraM.on('dragstart',ocu);petraM.on('zoomstart',function(){if(Date.now()<tMapa)ocu()});petraM.on('zoomend dragend',function(){if(Date.now()<tMapa)cerrado=false})}
 ['touchstart','wheel','mousedown','pointerdown'].forEach(function(t){W.addEventListener(t,function(){tMapa=Date.now()+1500;eg()},{passive:true,capture:true})});W.addEventListener('touchmove',function(){tMapa=Date.now()+1500},{passive:true});
 var yA=scrollY;addEventListener('scroll',function(){var y=scrollY,m=document.getElementById('menu-m');if(innerWidth>=1080||document.body.classList.contains('fhoja')||(m&&!m.hidden)){document.body.classList.remove('hdr-oc');yA=y;return}
  var lim=W.offsetTop+W.offsetHeight*.8;if(y<lim||Date.now()<tMapa)document.body.classList.remove('hdr-oc');else if(y>yA+8)document.body.classList.add('hdr-oc');else if(y<yA-8)document.body.classList.remove('hdr-oc');if(Math.abs(y-yA)>8)yA=y},{passive:true});
 var sh=document.createElement('div');sh.className='fr-sheet';sh.hidden=true;sh.innerHTML='<div class="fs-hd"></div><div class="fs-h"><b class="fs-n" aria-live="polite"></b><button type="button" class="fs-x" aria-label="Cerrar">×</button></div><div class="fs-tr"></div>';W.appendChild(sh);
 var tr=sh.querySelector('.fs-tr'),nn=sh.querySelector('.fs-n'),tot=0,firma='',ult='',uni=' inmueble',unis=' inmuebles';
 var y0=null;function plegar(o){sh.classList.toggle('min',o)}
 sh.querySelector('.fs-hd').addEventListener('click',function(){plegar(!sh.classList.contains('min'))});
 sh.querySelector('.fs-h').addEventListener('click',function(ev){if(!ev.target.closest('.fs-x'))plegar(!sh.classList.contains('min'))});
 sh.addEventListener('touchstart',function(ev){if(!ev.target.closest('.fs-tr'))y0=ev.touches[0].clientY},{passive:true});
 sh.addEventListener('touchend',function(ev){if(y0==null)return;var d=ev.changedTouches[0].clientY-y0;y0=null;if(d>25)plegar(true);else if(d<-25)plegar(false)},{passive:true});
 var cerrado=false;sh.querySelector('.fs-x').addEventListener('click',function(){cerrado=true;sh.hidden=true;if(!sh.classList.contains('ed'))vb.click()});A.addEventListener('click',function(){vb.click()});
 function cuenta(){if(!tot)return;var c=tr.firstElementChild,w=(c?c.offsetWidth:1)+12,i=Math.min(tot,Math.round(tr.scrollLeft/w)+1),ci=tr.children[i-1],nm=ci&&ci.dataset.nm;nn.innerHTML=(nm?'<span class="fs-rn">'+petraE(nm)+'</span>'+(ci.dataset.res?'<span class="fs-rr">'+petraE(ci.dataset.res)+'</span>':''):'')+'<span class="fs-rc">'+i+' de <b>'+tot+'</b>'+(tot==1?uni:unis)+'</span>'}
 tr.addEventListener('scroll',cuenta,{passive:true});
 var TEL='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z"/></svg>';
 var IH='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18v-7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v7M3 15h18M3 18v2M21 18v2M6 9V6h12v3"/></svg>',IB='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h16v3a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4zM6 12V5a2 2 0 0 1 4 0M7 19l-1 2M17 19l1 2"/></svg>',IA='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="1.5"/><path d="M9 15l6-6M12 9h3v3"/></svg>',IM='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/></svg>';
 function tarjeta(m,nom){var a=m.querySelector('h3 a'),img=m.querySelector('.mi-f img'),fv=m.querySelector('.fav'),bd=m.querySelector('.badge'),p=m.querySelector('.mi-p'),d=m.querySelector('.mi-d'),w=m.querySelector('.mi-ac a[data-wa]'),hr=a.getAttribute('href'),cod=fv?fv.dataset.cod:'',num=w?(w.dataset.num||((w.getAttribute('href')||'').match(/wa\\.me\\/(\\d+)/)||[])[1]||''):'';
  var c=document.createElement('article');c.className='fs-c';
  var D=m.dataset,dt='';if(D.hab)dt+='<span>'+IH+D.hab+' Hab.</span>';if(D.banos)dt+='<span>'+IB+D.banos+(D.banos=='1'?' Baño':' Baños')+'</span>';if(D.m2)dt+='<span>'+IA+D.m2+' m²</span>';
  c.innerHTML='<a class="fs-f" href="'+hr+'" tabindex="-1" aria-hidden="true">'+(img?'<img src="'+img.getAttribute('src')+'" alt="" loading="lazy">':m.querySelector('.mi-f').innerHTML)+(bd?'<span class="fs-b '+D.op+'">'+petraE(bd.textContent)+'</span>':'')+'</a>'+
   (fv?'<button type="button" class="fs-fav" data-cod="'+petraE(cod)+'" aria-pressed="'+fv.getAttribute('aria-pressed')+'" aria-label="'+petraE(fv.getAttribute('aria-label'))+'">'+fv.innerHTML+'</button>':'')+
   '<div class="fs-i"><p class="fs-p'+(p&&p.classList.contains('sin')?' sin':'')+'">'+(p?petraE(p.textContent):'')+'</p><h3 class="fs-t"><a href="'+hr+'">'+petraE(a.firstChild.textContent+(nom?' en '+nom:''))+'</a></h3>'+(dt?'<p class="fs-d">'+dt+'</p>':'')+'<div class="fs-ac"></div></div>';
  var ac=c.querySelector('.fs-ac'),k1=document.createElement('a');k1.className='fs-ct fs-vf';k1.href=hr;k1.innerHTML='<span>Ver ficha</span>';ac.appendChild(k1);
  if(w){var k2=w.cloneNode(true);k2.className='fs-ic wa';k2.removeAttribute('data-listo');k2.setAttribute('aria-label','WhatsApp');[].slice.call(k2.childNodes).forEach(function(n){if(n.nodeType==3)n.remove()});k2.insertAdjacentHTML('beforeend','<span>WhatsApp</span>');ac.appendChild(k2)}
  return c}
 function edif(){var es=[].slice.call(document.querySelectorAll('.eds .ed3')).filter(function(r){return !r.hidden}),fi='E|'+es.map(function(r){var kb=r.querySelector('.ed3-k');return r.dataset.conj+(kb?kb.textContent:'')}).join(',');
  uni=' edificio';unis=' edificios';sh.classList.add('ed');if(cerrado){sh.hidden=true;firma='';return}if(!es.length){sh.hidden=true;firma='';return}sh.hidden=false;if(fi==firma)return;firma=fi;tot=es.length;tr.innerHTML='';
  es.forEach(function(r){var a=r.querySelector('h3 a'),l=r.querySelector('.ed3-l'),d=r.querySelector('.ed3-d span'),kb=r.querySelector('.ed3-k'),k=kb?+kb.textContent:0,f=r.querySelector('.mi-f'),w=r.querySelector('a[data-wa]'),c=document.createElement('article');c.className='fs-c fs-e';c.dataset.conj=r.dataset.conj;
   var rs=[].slice.call(r.querySelectorAll('.ed3-r span')).map(function(x){return x.textContent.trim()}),m2=rs.filter(function(x){return /m²/.test(x)})[0]||'',pr=rs.filter(function(x){return /[$]/.test(x)}).map(function(x){return x.replace(/^(Venta|Arriendo): /,function(_,o){return o+' '})}),tp=(r.dataset.tipos||'').split(', ').filter(Boolean).slice(0,2).join(' · '),res=[tp,m2].filter(Boolean).join(' · ');
   c.dataset.nm=a.textContent;c.dataset.res=[res,pr.join(' · ')].filter(Boolean).join(' · ')||(k?'':'0 inmuebles');
   c.innerHTML='<a class="fs-f" href="'+a.getAttribute('href')+'" tabindex="-1" aria-hidden="true">'+f.innerHTML+'</a><div class="fs-i"><h3 class="fs-en"><a href="'+a.getAttribute('href')+'">'+petraE(a.textContent)+'</a></h3>'+(res?'<p class="fs-er">'+petraE(res)+'</p>':(l?'<p class="fs-el">'+petraE(l.textContent)+'</p>':''))+(pr.length?'<p class="fs-pr">'+pr.map(function(x){return '<span>'+petraE(x)+'</span>'}).join('')+'</p>':'<p class="fs-ek">'+(k?'<b>'+k+'</b>'+(k==1?' inmueble':' inmuebles'):'<b>0</b> inmuebles')+'</p>')+'<div class="fs-ac"></div></div>';
   var ac=c.querySelector('.fs-ac');if(k){var b=document.createElement('button');b.type='button';b.className='fs-ct fs-vi';b.innerHTML='<span>Ver '+k+(k==1?' inmueble':' inmuebles')+'</span>';b.addEventListener('click',function(){r.click()});ac.appendChild(b)}
   if(!k){var ve=document.createElement('a');ve.className='fs-ct fs-vf';ve.href=a.getAttribute('href');ve.innerHTML='<span>Ver edificio</span>';ac.appendChild(ve)}
   c.addEventListener('click',function(ev){if(ev.target.closest('a,button'))return;r.click()});tr.appendChild(c)});
  window.petraWA&&petraWA(tr);tr.scrollLeft=0;cuenta()}
 tr.addEventListener('click',function(ev){var b=ev.target.closest('.fs-fav');if(!b)return;ev.preventDefault();var o=document.querySelector('#invz .fav[data-cod="'+(window.CSS&&CSS.escape?CSS.escape(b.dataset.cod):b.dataset.cod)+'"]');if(!o)return;o.click();b.setAttribute('aria-pressed',o.getAttribute('aria-pressed'));b.setAttribute('aria-label',o.getAttribute('aria-label'))});
 LI.addEventListener('click',function(){var o=!document.body.classList.contains('vlista');document.body.classList.toggle('vlista',o);LI.setAttribute('aria-pressed',o);LI.querySelector('span').textContent=o?'Mapa':'Lista';if(!o&&window.petraM)setTimeout(function(){petraM.invalidateSize()},60);scrollTo(0,0)});
 window.petraMov=function(st){var on=!!(st.cj||st.zsel);A.hidden=!on;if(on)AT.textContent=st.nom||'Área seleccionada';
  var n=(st.op?1:0)+(st.ti?1:0)+(st.a?1:0)+(st.p?1:0);CN.textContent=n;CN.hidden=!n;
  if(!on){ult='';var zz=window.petraZoom||0,nv=document.querySelectorAll('.eds .ed3:not([hidden])').length;if(zz>=12||(zz>=10&&nv&&nv<=4))edif();else{cerrado=false;sh.hidden=true;firma=''}return}cerrado=false;
  petraInvLlenar();var ms=[].slice.call(document.querySelectorAll('#invz .mi')).filter(function(m){return !m.hidden}),fi=(st.cj||st.zsel)+'|'+ms.map(function(m){var f=m.querySelector('.fav');return f?f.dataset.cod:''}).join(',');
  sh.hidden=false;if(fi!=firma)sh.classList.remove('min');sh.classList.remove('ed');uni=' inmueble';unis=' inmuebles';if(fi==firma)return;firma=fi;tot=ms.length;tr.innerHTML='';
  if(!tot){nn.textContent='0 inmuebles disponibles';var e=document.createElement('div');e.className='fs-v';e.innerHTML='<p>Aún no hay inmuebles publicados aquí. Escríbenos y te avisamos apenas haya uno.</p>';var wz=document.getElementById('wa-z').cloneNode(true);wz.removeAttribute('id');wz.removeAttribute('data-listo');e.appendChild(wz);tr.appendChild(e)}
  else{ms.forEach(function(m){tr.appendChild(tarjeta(m,st.nom))});tr.scrollLeft=0;cuenta()}
  window.petraWA&&petraWA(tr);
  var k=st.cj||st.zsel;if(k!=ult){ult=k;var mk=st.cj&&window.petraMk&&petraMk[st.cj];if(mk&&window.petraM&&innerWidth<1080){setTimeout(function(){var pt=petraM.latLngToContainerPoint(mk.getLatLng()),H=petraM.getSize().y,sv=sh.offsetHeight,obj=Math.max(70,(H-sv)/2+10);if(pt.y>H-sv-50||pt.y<60)petraM.panBy([0,pt.y-obj],{duration:.4})},60)}}};
})();
// búsquedas recientes
var RS=document.getElementById('recientes'),RD=RS?JSON.parse(RS.dataset.cj):{},RT=false;
function petraE(t){return String(t).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function pintarRec(){if(!RS)return;var V=[];try{V=JSON.parse(localStorage.getItem('petra_vistos')||'[]')}catch(e){}V=V.filter(function(x){return RD[x]});
 if(!V.length){RS.hidden=true;return}RS.hidden=false;var FV=[];try{FV=JSON.parse(localStorage.getItem('petra_favs_conj')||'[]')}catch(e){}
 var ed='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/></svg>',
     hist='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7M3 4v5h5M12 7v5l3 2"/></svg>',
     cor='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10z"/></svg>',
     pin='<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a7 7 0 0 0-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 0 0-7-7zm0 9.5A2.5 2.5 0 1 1 12 6.5a2.5 2.5 0 0 1 0 5z"/></svg>';
 RS.querySelector('.rec-l').innerHTML=V.slice(0,12).map(function(sl){var x=RD[sl];
  return '<article class="rc"><a class="rc-f" href="'+x.u+'">'+(x.f?'<img src="'+x.f+'" alt="" loading="lazy">':'<span class="rc-ph">'+ed+'</span>')+'<span class="rc-v">'+hist+'Visto recientemente</span></a>'+
  '<button type="button" class="fav rc-fav" data-s="'+sl+'" aria-pressed="'+(FV.indexOf(sl)>-1)+'" aria-label="Guardar '+petraE(x.n)+'">'+cor+'</button>'+
  '<div class="rc-b"><span class="rc-i">'+ed+'</span><span class="rc-t"><b title="'+petraE(x.n)+'">'+petraE(x.n)+'</b><small>'+pin+'<span>'+petraE(x.l)+'</span></small></span></div>'+
  '<a class="rc-ver" href="'+x.u+'"><span>Ver conjunto</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a>'+
  '<a class="rc-al" target="_blank" rel="noopener" data-wa="'+petraE('Hola PETRA, vi '+x.n+' {origen}. Quiero que me avisen por WhatsApp cuando haya algo nuevo en este conjunto.')+'" data-conjunto="'+petraE(x.n)+'" data-inmueble="" data-op=""><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg><span>Avísame si hay novedades</span></a></article>'}).join('');
 window.petraWA&&petraWA(RS);
 RS.querySelectorAll('.rc-fav').forEach(function(b){b.addEventListener('click',function(){var i=FV.indexOf(b.dataset.s);i>-1?FV.splice(i,1):FV.push(b.dataset.s);b.setAttribute('aria-pressed',i<0);b.classList.remove('pop');void b.offsetWidth;b.classList.add('pop');try{localStorage.setItem('petra_favs_conj',JSON.stringify(FV))}catch(e){}window.petraFavMarca&&petraFavMarca(b.dataset.s,false)})});
 RL.scrollLeft=0;recFl()}
var RL=RS&&RS.querySelector('.rec-l');
function recGap(){return parseFloat(getComputedStyle(RL).columnGap)||22}
function recCards(){return [].slice.call(RL.querySelectorAll('.rc'))}
function recFl(){if(!RL)return;var a=RS.querySelector('.rec-fl.izq'),b=RS.querySelector('.rec-fl.der'),pb=RS.querySelector('.rec-pb'),mx=RL.scrollWidth-RL.clientWidth,cs=recCards(),
  vis=cs.length?Math.max(1,Math.round(RL.clientWidth/(cs[0].getBoundingClientRect().width+recGap()))):1,fr=Math.min(1,vis/Math.max(1,cs.length)),pr=mx>4?RL.scrollLeft/mx:0;
 a.disabled=RL.scrollLeft<8;b.disabled=RL.scrollLeft>mx-8;RS.querySelector('.rec-nav').hidden=mx<=4;
 var DT=RS.querySelector('.rec-dots'),np=Math.max(1,Math.ceil(cs.length/vis)),pw=cs.length?(cs[0].getBoundingClientRect().width+recGap())*vis:1,pa=RL.scrollLeft>mx-8&&mx>4?np-1:Math.min(np-1,Math.round(RL.scrollLeft/pw));
 if(DT){if(DT.children.length!=np){DT.innerHTML='';for(var k=0;k<np;k++){var d=document.createElement('button');d.type='button';d.setAttribute('role','tab');d.setAttribute('aria-label','Página '+(k+1));(function(k){d.addEventListener('click',function(){RL.scrollTo({left:Math.min(mx,k*pw),behavior:'smooth'})})})(k);DT.appendChild(d)}}[].forEach.call(DT.children,function(d,k){d.setAttribute('aria-selected',k==pa)})}
 pb.style.setProperty('--w',(fr*100)+'%');pb.style.setProperty('--x',(pr*(1-fr)*100/fr)+'%');pb.setAttribute('aria-valuenow',Math.round(pr*100));
 if(!RS.classList.contains('hov')){var r=RL.getBoundingClientRect(),c=r.left+r.width/2,best=null,bd=1e9;
  if(vis>=3&&cs.length>=3){cs.forEach(function(x){var q=x.getBoundingClientRect(),d=Math.abs(q.left+q.width/2-c);if(d<bd){bd=d;best=x}})}
  else{cs.forEach(function(x){var q=x.getBoundingClientRect(),d=Math.abs(q.left-r.left);if(d<bd){bd=d;best=x}})}
  cs.forEach(function(x){x.classList.toggle('act',x===best)})}}
function recPaso(d){var c=RL.querySelector('.rc'),w=c?c.getBoundingClientRect().width+recGap():RL.clientWidth;RL.scrollBy({left:d*w,behavior:'smooth'})}
if(RS){var rqf=0;RL.addEventListener('scroll',function(){if(!rqf)rqf=requestAnimationFrame(function(){rqf=0;recFl()})},{passive:true});window.addEventListener('resize',recFl);
 RS.querySelectorAll('.rec-fl').forEach(function(b){b.addEventListener('click',function(){recPaso(b.classList.contains('izq')?-1:1)})});
 RL.addEventListener('keydown',function(ev){if(ev.key=='ArrowRight'){ev.preventDefault();recPaso(1)}else if(ev.key=='ArrowLeft'){ev.preventDefault();recPaso(-1)}});
 var pb=RS.querySelector('.rec-pb');function pbIr(ev){var r=pb.getBoundingClientRect(),f=Math.min(1,Math.max(0,(ev.clientX-r.left)/r.width));RL.scrollTo({left:f*(RL.scrollWidth-RL.clientWidth),behavior:'smooth'})}
 pb.addEventListener('pointerdown',function(ev){pbIr(ev);pb.setPointerCapture(ev.pointerId);pb.classList.add('arr')});
 pb.addEventListener('pointermove',function(ev){if(pb.classList.contains('arr')){var r=pb.getBoundingClientRect();RL.style.scrollBehavior='auto';RL.scrollLeft=Math.min(1,Math.max(0,(ev.clientX-r.left)/r.width))*(RL.scrollWidth-RL.clientWidth)}});
 pb.addEventListener('pointerup',function(){pb.classList.remove('arr');RL.style.scrollBehavior=''});
 pb.addEventListener('keydown',function(ev){if(ev.key=='ArrowRight'){ev.preventDefault();recPaso(1)}else if(ev.key=='ArrowLeft'){ev.preventDefault();recPaso(-1)}});
 // arrastrar con mouse
 var dx=null,dl=0,mov=false;RL.addEventListener('pointerdown',function(ev){if(ev.pointerType!='mouse'||ev.button)return;dx=ev.clientX;dl=RL.scrollLeft;mov=false});
 window.addEventListener('pointermove',function(ev){if(dx===null)return;var d=ev.clientX-dx;if(!mov&&Math.abs(d)>6){mov=true;RL.classList.add('arr');RL.style.scrollBehavior='auto';RL.style.scrollSnapType='none'}if(mov)RL.scrollLeft=dl-d});
 window.addEventListener('pointerup',function(){if(dx===null)return;dx=null;if(mov){RL.classList.remove('arr');RL.style.scrollBehavior='';RL.style.scrollSnapType='';var c=RL.querySelector('.rc'),w=c?c.getBoundingClientRect().width+recGap():1;RL.scrollTo({left:Math.round(RL.scrollLeft/w)*w,behavior:'smooth'})}});
 RL.addEventListener('click',function(ev){if(mov){ev.preventDefault();ev.stopPropagation();mov=false}},true);
 RL.addEventListener('dragstart',function(ev){ev.preventDefault()});
 // tarjeta activa al pasar el mouse
 RL.addEventListener('pointerover',function(ev){var c=ev.target.closest&&ev.target.closest('.rc');if(!c||ev.pointerType!='mouse')return;RS.classList.add('hov');recCards().forEach(function(x){x.classList.toggle('act',x===c)})});
 RL.addEventListener('pointerleave',function(){RS.classList.remove('hov');recFl()});
 // entrada escalonada
 if('IntersectionObserver' in window){var rio=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){RS.classList.add('ve');rio.disconnect()}})},{threshold:.15});rio.observe(RS)}else RS.classList.add('ve');
 pintarRec()}
// ofertas
var ofb=[].slice.call(document.querySelectorAll('.of-f')),ofc=[].slice.call(document.querySelectorAll('.ofc')),oop='';
var OL=document.querySelector('.of-l'),OD=document.querySelector('.of-dots'),OFS=document.querySelector('.of-fs');
function ofGap(){return parseFloat(getComputedStyle(OL).columnGap)||0}
function ofPags(){var v=ofc.filter(function(c){return !c.hidden});if(!v.length)return 1;var w=v[0].getBoundingClientRect().width+ofGap(),pp=Math.max(1,Math.round((OL.clientWidth+ofGap())/w));return Math.max(1,Math.ceil(v.length/pp))}
function ofPag(){var mx=OL.scrollWidth-OL.clientWidth;return mx<=4?0:Math.round(OL.scrollLeft/(OL.clientWidth+ofGap()))}
function ofIr(n){OL.scrollTo({left:n*(OL.clientWidth+ofGap()),behavior:'smooth'})}
function ofNav(){if(!OL)return;var n=ofPags(),a=Math.min(ofPag(),n-1),mx=OL.scrollWidth-OL.clientWidth;
 if(OD.children.length!=n){OD.innerHTML='';for(var k=0;k<n;k++){var d=document.createElement('button');d.type='button';d.setAttribute('role','tab');d.setAttribute('aria-label','Página '+(k+1)+' de ofertas');(function(k){d.addEventListener('click',function(){ofIr(k)})})(k);OD.appendChild(d)}}
 [].forEach.call(OD.children,function(d,k){d.setAttribute('aria-selected',k==(OL.scrollLeft>=mx-8&&mx>4?n-1:a))});
 OD.hidden=n<2;document.querySelectorAll('.of-fl').forEach(function(b){b.hidden=n<2});
 var iz=document.querySelector('.of-fl.izq'),de=document.querySelector('.of-fl.der');if(iz){iz.disabled=OL.scrollLeft<8;de.disabled=OL.scrollLeft>mx-8}}
if(OL){var oqf=0;OL.addEventListener('scroll',function(){if(!oqf)oqf=requestAnimationFrame(function(){oqf=0;ofNav()})},{passive:true});window.addEventListener('resize',ofNav);
 document.querySelectorAll('.of-fl').forEach(function(b){b.addEventListener('click',function(){var mx=OL.scrollWidth-OL.clientWidth;OL.scrollTo({left:Math.max(0,Math.min(mx,OL.scrollLeft+(b.classList.contains('izq')?-1:1)*(OL.clientWidth+ofGap()))),behavior:'smooth'})})});
 OL.addEventListener('keydown',function(ev){if(ev.key=='ArrowRight'||ev.key=='ArrowLeft'){ev.preventDefault();document.querySelector('.of-fl.'+(ev.key=='ArrowRight'?'der':'izq')).click()}});ofNav()}
ofb.forEach(function(b){b.addEventListener('click',function(){oop=oop==b.dataset.op?'':b.dataset.op;ofb.forEach(function(x){x.setAttribute('aria-pressed',x.dataset.op==oop)});if(OFS)OFS.classList.toggle('sel',!!oop);ofc.forEach(function(c){c.hidden=oop&&c.dataset.op!=oop});if(OL){OL.scrollLeft=0;ofNav()}})});
// edificios
var ef={ciudad:'',tipo:'',ar:0,ve:0},eb=[].slice.call(document.querySelectorAll('.ed-chips button')),es=document.querySelector('.ed-chips select'),ec=[].slice.call(document.querySelectorAll('.ed-fila .ed'));
function edir(){var todo=!ef.ciudad&&!ef.tipo&&!ef.ar&&!ef.ve;
 eb.forEach(function(b){var t=b.dataset.f;b.setAttribute('aria-pressed',t=='todos'?todo:t=='ciudad'?b.dataset.v==ef.ciudad:!!ef[t])});
 ec.forEach(function(c){var d=c.dataset;c.hidden=(ef.ciudad&&d.ciudad!=ef.ciudad)||(ef.tipo&&d.tipo!=ef.tipo)||(ef.ar&&d.ar!='1')||(ef.ve&&d.ve!='1')})}
eb.forEach(function(b){b.addEventListener('click',function(){var t=b.dataset.f;if(t=='todos'){ef={ciudad:'',tipo:'',ar:0,ve:0};es.value=''}else if(t=='ciudad')ef.ciudad=ef.ciudad==b.dataset.v?'':b.dataset.v;else ef[t]=ef[t]?0:1;edir()})});
es&&es.addEventListener('change',function(){ef.tipo=es.value;edir()});
})();
var petraM,petraMk={},petraP=[],petraBz;
function petraKm(a,b,c,d){var R=6371,r=Math.PI/180,x=Math.sin((c-a)*r/2),y=Math.sin((d-b)*r/2);return 2*R*Math.asin(Math.sqrt(x*x+Math.cos(a*r)*Math.cos(c*r)*y*y))}
window.petraBarrio=function(txt,lista){var nota=document.getElementById('cerca'),cache={};try{cache=JSON.parse(sessionStorage.getItem('petra_geo')||'{}')}catch(e){}
 function msg(h){nota.innerHTML=h;nota.hidden=false}var tx=txt.replace(/[<>&"]/g,'');
 msg('Buscando «'+tx+'» en el mapa…');
 function listo(g){if(!g){msg('No encontramos «'+tx+'». Prueba con otro barrio, zona o conjunto.');return}
  if(!lista){window.petraQIgn=true}
  if(petraM){petraBz&&petraM.removeLayer(petraBz);petraBz=L.circleMarker([g.lat,g.lng],{radius:9,color:'#E87C48',weight:3,fillColor:'#E87C48',fillOpacity:.35}).addTo(petraM).bindTooltip(g.n,{permanent:false});
   var mv=window.innerWidth<1080,op={maxZoom:15,duration:.8,paddingTopLeft:mv?[20,80]:[40,40],paddingBottomRight:mv?[20,200]:[40,40]};
   if(g.b&&Math.abs(g.b[1]-g.b[0])>.004)petraM.flyToBounds(L.latLngBounds([[g.b[0],g.b[2]],[g.b[1],g.b[3]]]),op);else petraM.flyTo([g.lat,g.lng],15,{duration:.8})}
  if(!lista&&window.petraGo)petraGo();
  var P=petraP.filter(function(x){return x.k>0});if(!P.length)P=petraP;var best=null,dm=1e9;P.forEach(function(x){var d=petraKm(g.lat,g.lng,x.lat,x.lng);if(d<dm){dm=d;best=x}});
  var n0=g.n.replace(/[<>&"]/g,'');
  if(!best||lista){msg('Mostrando <b>'+n0+'</b> en el mapa.');return}
  var dd=dm<1?Math.round(dm*1000)+' m':dm.toFixed(1).replace('.',',')+' km';
  msg(dm<=3?'Mostrando <b>'+n0+'</b>. Conjunto con inmuebles más cercano: <a href="'+best.u+'">'+best.nm.replace(/[<>&"]/g,'')+'</a> · a '+dd:'Mostrando <b>'+n0+'</b>. Aún no hay inmuebles aquí; el conjunto más cercano es <a href="'+best.u+'">'+best.nm.replace(/[<>&"]/g,'')+'</a> · a '+dd);
  if(typeof gtag=='function')gtag('event','busqueda_barrio',{termino:txt,conjunto:best.nm,distancia_km:+dm.toFixed(1)})}
 var k='v2|'+txt.toLowerCase().trim();if(cache[k]!==undefined){listo(cache[k]);return}
 var u='https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&countrycodes=co&accept-language=es&viewbox=-74.35,5.15,-73.85,4.45&bounded=1&q='+encodeURIComponent(txt);
 fetch(u).then(function(r){return r.json()}).then(function(a){var g=a&&a[0]?{lat:+a[0].lat,lng:+a[0].lon,n:(a[0].name||txt),b:a[0].boundingbox?a[0].boundingbox.map(Number):null}:null;cache[k]=g;try{sessionStorage.setItem('petra_geo',JSON.stringify(cache))}catch(e){}listo(g)})
 .catch(function(){msg('No pudimos buscar esa zona ahora. Intenta de nuevo o escríbenos por WhatsApp.')})};
function petraEsc(t){return String(t).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
var petraMovil=window.matchMedia('(max-width:1079px)').matches;
function petraIcono(x,k,clase){var et=k?'<small>'+k+(k==1?' inmueble':' inmuebles')+'</small>':'<small class="ok">Disponible</small>',s=(clase||'').indexOf(' sel')>-1,sz=[44,44],an=[22,62];
 return L.divIcon({className:'pin'+(clase||'')+(k?' cnt':'')+petraFC(x.slug),html:'<span class="pn"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2"/></svg><i class="pk">'+(k||'')+'</i></span><span class="pl"><b>'+petraEsc(x.n)+'</b>'+et+'</span>',iconSize:sz,iconAnchor:an,popupAnchor:[0,-60]})}
function petraFavC(){try{return JSON.parse(localStorage.getItem('petra_favs_conj')||'[]')}catch(e){return[]}}
function petraFavV(){try{return JSON.parse(localStorage.getItem('petra_favs_vistos')||'[]')}catch(e){return[]}}
var petraVM=[];try{petraVM=JSON.parse(sessionStorage.getItem('petra_mapa_vistos')||'[]')}catch(e){}
function petraFC(sl){var f=petraFavC().indexOf(sl)>-1;if(f&&petraFavV().indexOf(sl)<0)return ' favr';return (f?' favg':'')+(petraVM.indexOf(sl)>-1?' visto':'')}
function petraFavMarca(sl,visto){var V=petraFavV().filter(function(z){return z!=sl});if(visto)V.push(sl);try{localStorage.setItem('petra_favs_vistos',JSON.stringify(V))}catch(e){}
 var m=window.petraMk&&petraMk[sl],x=m&&petraP.filter(function(p){return p.slug==sl})[0];if(!x)return;var E=window.petraEstado||{};m.setIcon(petraIcono(x,m._k==null?x.k:m._k,(m._v?' vacio':'')+(E.cj==sl?' sel':'')))}
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('.pfav');if(!b)return;ev.preventDefault();ev.stopPropagation();var F=petraFavC(),i=F.indexOf(b.dataset.s);i>-1?F.splice(i,1):F.push(b.dataset.s);b.setAttribute('aria-pressed',i<0);b.setAttribute('aria-label',(i<0?'Quitar de':'Guardar en')+' favoritos');b.classList.remove('pop');void b.offsetWidth;b.classList.add('pop');try{localStorage.setItem('petra_favs_conj',JSON.stringify(F))}catch(e){}petraFavMarca(b.dataset.s,false);window.petraNovCargar&&petraNovCargar();if(i<0&&window.gtag)gtag('event','favorito_conjunto',{conjunto:b.dataset.s})},true);
function petraPop(x,k){var fv=petraFavC().indexOf(x.slug)>-1,foto=x.f?'<img src="'+x.f+'" alt="" loading="lazy">':'<span class="pp-ph"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v16M14 9h5a1 1 0 0 1 1 1v11M3 21h18M8 8h2M8 12h2M8 16h2M17 13h0M17 17h0"/></svg></span>';
 var iv=x.u+(k?'#inventario':''),pins='';
 if(k&&k!=x.k)pins='<span class="pp-c">'+k+(k==1?' inmueble':' inmuebles')+' con tus filtros</span>';
 else if(k){if(x.ar)pins+='<span class="pp-c ar"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3"/></svg>'+x.ar+' Arriendo</span>';if(x.ve)pins+='<span class="pp-c ve"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12V4a1 1 0 0 1 1-1h8l9 9-9 9z"/><circle cx="7.5" cy="7.5" r="1.3"/></svg>'+x.ve+' Venta</span>'}
 else pins='<span class="pp-c q">0 inmuebles disponibles</span>';
 return '<button type="button" class="pfav" data-s="'+x.slug+'" aria-pressed="'+fv+'" aria-label="'+(fv?'Quitar de':'Guardar en')+' favoritos" title="Favorito"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20.5s-7.5-4.6-9.3-9.4C1.4 7.6 3.6 4 7.2 4c2 0 3.6 1.1 4.8 2.8C13.2 5.1 14.8 4 16.8 4c3.6 0 5.8 3.6 4.5 7.1-1.8 4.8-9.3 9.4-9.3 9.4z"/></svg></button>'+
 '<a class="ph" href="'+iv+'" aria-hidden="true" tabindex="-1">'+foto+(x.v?'<span class="pp-v"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z"/><path d="M8.5 12l2.5 2.5 4.5-5"/></svg>Verificado PETRA</span>':'')+'</a>'+
 '<div class="pc"><h3><a href="'+iv+'">'+petraEsc(x.nm)+'</a></h3><p class="pp-l"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11z"/><circle cx="12" cy="10" r="2.5"/></svg>'+petraEsc(x.b)+'</p>'+(fv&&window.petraNovN&&petraNovN(x.slug)?'<p class="pp-nv">'+petraNovN(x.slug)+(petraNovN(x.slug)==1?' inmueble nuevo':' inmuebles nuevos')+' desde tu última visita</p>':'')+'<div class="pp-cs">'+pins+'</div>'+
 '<div class="bts"><button type="button" class="btn ver" data-s="'+x.slug+'"><span>Ver inventario</span>'+(k?'<b>'+k+'</b>':'')+'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></button><a class="btn wa al" target="_blank" rel="noopener" data-wa="'+petraEsc('Hola PETRA, vi '+x.nm+' {origen}. Quiero que me avisen por WhatsApp cuando haya algo nuevo en este conjunto.')+'" data-conjunto="'+petraEsc(x.nm)+'" data-inmueble="" data-op=""><i><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg></i><span>¿Quieres que te avisemos cuando haya algo nuevo?</span></a></div></div>'}
function petraPintar(){if(!petraM)return;var E=window.petraEstado||{cm:{},activo:false};if(E.cj&&petraVM.indexOf(E.cj)<0){petraVM.push(E.cj);try{sessionStorage.setItem('petra_mapa_vistos',JSON.stringify(petraVM))}catch(e){}}
 petraP.forEach(function(x){var k=E.activo?(E.cm[x.slug]||0):x.k,nombre=E.q&&(x.n+' '+x.b).toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g,'').indexOf(E.q)>-1;
  var vacio=E.activo&&!k&&!nombre&&!(E.ci&&E.ci==x.c&&!E.q),m=petraMk[x.slug];m._k=k;m._v=vacio;m.setIcon(petraIcono(x,k,(vacio?' vacio':'')+(E.cj==x.slug?' sel':'')));m.setPopupContent(petraPop(x,k))})}
function petraEncuadrar(){if(!petraM)return;var b=petraP.filter(function(x){return !petraMk[x.slug]._v}).map(function(x){return[x.lat,x.lng]});if(!b.length)b=petraP.map(function(x){return[x.lat,x.lng]});
 b.length>1?petraM.flyToBounds(b,{padding:[70,70],maxZoom:15,duration:.8}):petraM.flyTo(b[0],15,{duration:.8})}
function petraAbrir(s){var m=petraMk[s];if(m)m.openPopup()}
function petraYo(lat,lng){if(!petraM)return;petraM.closePopup();window.petraVolver&&petraVolver();var yo=L.latLng(lat,lng);if(window.petraYoMk)petraYoMk.setLatLng(yo);else window.petraYoMk=L.marker(yo,{icon:L.divIcon({className:'',html:'<div class="yo"></div>',iconSize:[18,18]}),title:'Tu ubicación',zIndexOffset:-100}).addTo(petraM);
 var d=Object.keys(petraMk||{}).map(function(k){var ll=petraMk[k].getLatLng(),r=document.querySelector('.eds .ed3[data-conj="'+k+'"] .ed3-k');return {k:k,ll:ll,m:yo.distanceTo(ll),n:r?+r.textContent||0:0}}).sort(function(a,b){return a.m-b.m});
 if(!d.length||d[0].m>40000){petraM.flyTo(yo,13,{duration:.8});window.petraAviso&&petraAviso('Aún no hay edificios PETRA cerca de ti');return}
 var cerca=d.filter(function(x){return x.m<=Math.max(3000,d[0].m*1.6)}).slice(0,4),bb=L.latLngBounds([yo]);cerca.forEach(function(x){bb.extend(x.ll)});
 var con=d.filter(function(x){return x.n>0&&x.m<=40000})[0];if(con){cerca=[con];bb=L.latLngBounds([yo,con.ll])}petraM.flyToBounds(bb.pad(.25),{maxZoom:15,duration:.8,paddingTopLeft:[20,petraMovil?70:20],paddingBottomRight:[60,petraMovil?210:20]});var x0=con||d[0],km=x0.m<1000?Math.round(x0.m)+' m':(x0.m/1000).toFixed(1).replace('.',',')+' km';if(con){window.petraAviso&&petraAviso(con.n+(con.n==1?' inmueble disponible':' inmuebles disponibles')+' a '+km+' de ti')}else window.petraAviso&&petraAviso('Edificio PETRA más cercano a '+km)}
window.petraAviso=function(t){var w=document.querySelector('.mapa-wrap');if(!w)return;var a=w.querySelector('.aviso-m');if(!a){a=document.createElement('div');a.className='aviso-m';a.setAttribute('role','status');w.appendChild(a)}a.textContent=t;a.classList.add('on');clearTimeout(a._t);a._t=setTimeout(function(){a.classList.remove('on')},3800)};
function petraMapa(){var el=document.getElementById('mapa');if(!el||!window.L)return;petraP=JSON.parse(el.dataset.puntos);
 petraM=L.map(el,{scrollWheelZoom:false,zoomControl:false,doubleClickZoom:false});petraM.on('click',function(){window.petraVolver&&petraVolver()});petraM.on('dblclick',function(ev){petraM.flyTo(ev.latlng,Math.min(petraM.getZoom()+2,petraM.getMaxZoom()||18),{duration:.6})});if(petraMovil){var LC=L.control({position:'topright'});LC.onAdd=function(){var b=L.DomUtil.create('button','loc-b');b.type='button';b.setAttribute('aria-label','Usar mi ubicación');b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.5" fill="currentColor"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg>';L.DomEvent.disableClickPropagation(b);b.addEventListener('click',function(){document.getElementById('mi-ubicacion').click()});return b};LC.addTo(petraM)}
 L.control.zoom({position:petraMovil?'topright':'bottomleft'}).addTo(petraM);L.control.scale({position:'bottomright',imperial:false}).addTo(petraM);
 var calles=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'&copy; Esri, OpenStreetMap'}),
     sat=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'Imágenes &copy; Esri'});
 calles.addTo(petraM);
 document.querySelectorAll('.capas2 button').forEach(function(b){b.addEventListener('click',function(){var s=b.dataset.capa=='sat';petraM.removeLayer(s?calles:sat);(s?sat:calles).addTo(petraM);
  document.querySelectorAll('.capas2 button').forEach(function(x){x.setAttribute('aria-pressed',x===b)})})});
 petraP.forEach(function(x){var m=L.marker([x.lat,x.lng],{icon:petraIcono(x,x.k),title:x.n,riseOnHover:true}).addTo(petraM);var movil=window.matchMedia('(max-width:1079px)').matches;if(!movil)m.bindPopup(petraPop(x,x.k),{className:'pop',maxWidth:306,minWidth:306,autoPanPadding:[30,30]});m.on('click',function(){var f=petraFavC().indexOf(x.slug)>-1;if(f)petraFavMarca(x.slug,true);window.petraElegir&&petraElegir(x.slug);if(f)petraFavMarca(x.slug,true);});m.on('mouseover',function(){window.petraHL&&petraHL(x.slug,true)});m.on('mouseout',function(){window.petraHL&&petraHL(x.slug,false)});petraMk[x.slug]=m});
 el.addEventListener('click',function(ev){var v=ev.target.closest&&ev.target.closest('.ver');if(!v)return;var x=petraP.filter(function(p){return p.slug==v.dataset.s})[0];petraInventario(x.zs,x.z,x.slug);petraM.closePopup()});
 petraM.on('popupopen',function(e){window.petraWA&&petraWA(e.popup.getElement())});
 el.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[data-wa]');if(a&&!a.dataset.listo&&window.petraWA)petraWA(a.parentNode)},true);
 el.addEventListener('mouseover',function(ev){var a=ev.target.closest&&ev.target.closest('a[data-wa]');if(a&&!a.dataset.listo&&window.petraWA)petraWA(a.parentNode)});
 var ini=petraP.filter(function(x){return x.c==el.dataset.inicio}),b=(ini.length?ini:petraP).map(function(x){return[x.lat,x.lng]});
 b.length>1?petraM.fitBounds(b,{padding:[90,90]}):petraM.setView(b[0],14);petraPintar();
 function vis(){var bd=petraM.getBounds(),V={};petraP.forEach(function(x){if(bd.contains([x.lat,x.lng]))V[x.slug]=1});window.petraVis=V;window.petraZoom=petraM.getZoom();window.petraGo&&petraGo()}
 petraM.on('moveend',vis);vis();}
"""


landing()

# --- páginas de anuncio de Petra Inmobiliaria: /inmueble/<id>/ (datos en pi/web/landings.json). Página propia, liviana, sin el menú ni el pie de PETRA.
LANDINGS = json.load(open(os.path.join(RAIZ, "pi", "web", "landings.json"), encoding="utf-8"))
LP_CSS = """*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#10231c;background:#f5f8f6}
a{color:#0b6b3a}.lp-h{background:#062019;color:#fff;padding:12px 18px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.lp-h b{font-size:18px;letter-spacing:.02em}.lp-h a{color:#c5f249;font-weight:700;text-decoration:none;font-size:15px;white-space:nowrap}
.lp-w{max-width:880px;margin:0 auto;padding:0 16px}.lp-t{margin:18px 0 4px;font-size:clamp(24px,5.4vw,34px);line-height:1.2}.lp-l{margin:0 0 14px;color:#3f5650}
.lp-g{position:relative;margin:0 -16px}.lp-s{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;scrollbar-width:none;background:#0b1512}.lp-s::-webkit-scrollbar{display:none}
.lp-s figure{position:relative;flex:0 0 100%;margin:0;scroll-snap-align:center;aspect-ratio:4/3;display:flex;align-items:center;justify-content:center}
.lp-s img{width:100%;height:100%;object-fit:contain;display:block}.lp-s figcaption{position:absolute;left:12px;top:12px;background:rgba(0,0,0,.72);color:#fff;font-size:13px;font-weight:700;padding:5px 10px;border-radius:8px}.lp-n{position:absolute;right:12px;bottom:12px;background:rgba(0,0,0,.65);color:#fff;font-size:13px;font-weight:700;padding:4px 10px;border-radius:99px}
.lp-a{position:absolute;top:50%;width:44px;height:44px;margin-top:-22px;border-radius:50%;border:0;background:rgba(255,255,255,.92);font-size:22px;cursor:pointer;display:none}
.lp-a.i{left:10px}.lp-a.d{right:10px}@media (hover:hover) and (pointer:fine){.lp-a{display:block}}
.lp-c{font-size:13px;color:#3f5650;margin:6px 0 0}.lp-b{background:#fff;border:1px solid #dce6e1;border-radius:16px;padding:16px 18px;margin:16px 0}
.lp-b h2{font-size:19px;margin:0 0 8px}.lp-b ul{margin:0;padding-left:20px}.lp-b li{margin:3px 0}.lp-b p{margin:0}
.lp-k{display:grid;grid-template-columns:1fr 1fr;gap:6px 14px;padding:0;list-style:none!important}.lp-k li{display:flex;gap:8px;align-items:baseline}.lp-k li::before{content:"✓";color:#0b6b3a;font-weight:800}
@media (max-width:520px){.lp-k{grid-template-columns:1fr}}
.lp-ct p{margin:4px 0}#fotos,#video,#datos,#edificio,#ubicacion,#visita{scroll-margin-top:12px}.lp-mp{margin-top:10px;aspect-ratio:4/3;border-radius:12px;overflow:hidden;background:#e8eeeb}.lp-mp iframe{width:100%;height:100%;border:0;display:block}.lp-yt{max-width:360px;margin:0 auto;aspect-ratio:9/16;border-radius:12px;overflow:hidden;background:#0b1512}.lp-yt iframe{width:100%;height:100%;border:0;display:block}.lp-wa2{margin:12px 0 4px;max-width:none}.lp-f{text-align:center;font-size:13px;color:#3f5650;padding:18px 16px 120px}.lp-f a{color:#3f5650}
.lp-x{position:fixed;left:0;right:0;bottom:0;z-index:10;padding:10px 12px calc(10px + env(safe-area-inset-bottom));background:rgba(245,248,246,.96);border-top:1px solid #dce6e1;display:flex;gap:10px;justify-content:center}
.lp-wa{flex:1;max-width:520px;display:flex;align-items:center;justify-content:center;gap:10px;min-height:56px;border-radius:14px;background:#1fa855;color:#fff;font-weight:800;font-size:18px;text-decoration:none;box-shadow:0 6px 18px rgba(31,168,85,.35)}
.lp-wa svg{width:26px;height:26px;fill:#fff}.lp-tel{display:flex;align-items:center;justify-content:center;width:56px;min-height:56px;border-radius:14px;border:2px solid #0b6b3a;color:#0b6b3a;text-decoration:none;font-size:13px;font-weight:800}
.lp-tel svg{width:24px;height:24px}"""
LP_WA = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm0 18.2a8.2 8.2 0 0 1-4.2-1.2l-.3-.2-3 .8.8-2.9-.2-.3A8.2 8.2 0 1 1 12 20.2zm4.5-6.1c-.2-.1-1.5-.7-1.7-.8s-.4-.1-.6.1-.7.8-.8 1-.3.2-.5.1a6.7 6.7 0 0 1-3.3-2.9c-.3-.4.2-.4.7-1.3.1-.2 0-.3 0-.4l-.8-1.8c-.2-.5-.4-.4-.6-.4h-.5a1 1 0 0 0-.7.3 3 3 0 0 0-.9 2.2 5.2 5.2 0 0 0 1.1 2.7 11.9 11.9 0 0 0 4.6 4c1.7.7 2.4.8 3.2.7a2.8 2.8 0 0 0 1.8-1.3 2.3 2.3 0 0 0 .2-1.3c-.1-.1-.3-.2-.5-.3z"/></svg>'


def lp_doc(ruta, titulo, desc, main, marca, tel_vis, num, wa_url, priv, robots="index,follow", ld=None, og=None, extra_js=""):
    gid = S.get("ga4_id")
    tag = (f'<script async src="https://www.googletagmanager.com/gtag/js?id={e(gid)}"></script>'
           f"<script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments)}}gtag('js',new Date());gtag('config','{e(gid)}');</script>") if gid else ""
    return f"""<!doctype html>
<html lang="es-CO"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(titulo)}</title><meta name="description" content="{e(desc)}"><meta name="robots" content="{robots}"><link rel="canonical" href="{url_abs(ruta)}">
<meta property="og:type" content="website"><meta property="og:title" content="{e(titulo)}"><meta property="og:description" content="{e(desc)}"><meta property="og:url" content="{url_abs(ruta)}">{f'<meta property="og:image" content="{url_abs(og)}">' if og else ''}
<meta name="theme-color" content="#062019"><link rel="icon" type="image/png" href="/favicon.png">{tag}
<style>{LP_CSS}</style>{jsonld(ld) if ld else ''}</head>
<body>
<header class="lp-h"><b>{e(marca)}</b><a href="tel:+{num}" data-ev="llamada_click">Llamar {e(tel_vis)}</a></header>
{main}
<footer class="lp-f"><p><b>{e(marca)}</b> · WhatsApp y teléfono: <a href="{wa_url}" data-ev="whatsapp_click">{e(tel_vis)}</a></p>
<p><a href="{priv}">Política de privacidad</a></p><p>© {HOY[:4]} {e(marca)} · Colombia</p></footer>
<div class="lp-x"><a class="lp-wa" href="{wa_url}" target="_blank" rel="noopener" data-ev="whatsapp_click">{LP_WA}Escríbenos por WhatsApp</a><a class="lp-tel" href="tel:+{num}" data-ev="llamada_click" aria-label="Llamar al {e(tel_vis)}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z"/></svg></a></div>
<script>document.addEventListener('click',function(ev){{var a=ev.target.closest&&ev.target.closest('a[data-ev]');if(!a||!window.gtag)return;
gtag('event',a.dataset.ev,{{inmueble:document.body.dataset.inm||'',tipo_pagina:'anuncio',transport_type:'beacon'}});{extra_js}}});</script>
</body></html>"""


for _lid, _d in LANDINGS.items():
    if _lid.startswith("_"):
        continue
    _dir = os.path.join(RAIZ, "img", "inmueble", _lid)
    _fs = []
    for _n, _f in enumerate(_d["fotos"], 1):
        _p = os.path.join(_dir, f"{_f['id']}-1280.webp")
        if os.path.exists(_p):
            from PIL import Image as _Im
            _w, _h = _Im.open(_p).size
            _fs.append((f"/img/inmueble/{_lid}/{_f['id']}-1280.webp", f"/img/inmueble/{_lid}/{_f['id']}-640.webp", _w, _h, _f["alt"], _f.get("nota", "")))
    if not _fs:
        print(f"AVISO: {_lid} sin fotos; corre pi/web/bajar_fotos_landing.py")
        continue
    _ruta = f"/inmueble/{_lid}/"
    _wa = f"https://wa.me/{_d['whatsapp']}?text=" + urllib.parse.quote(_d["wa_texto"], safe="")
    _gal = "".join(f'<figure><img src="{a}" srcset="{b} 640w, {a} {w}w" sizes="(max-width:880px) 100vw, 880px" width="{w}" height="{h}" alt="{e(t)}"'
                   + (' fetchpriority="high"' if k == 0 else ' loading="lazy" decoding="async"') + '>' + (f'<figcaption>{e(nt)}</figcaption>' if nt else '') + '</figure>' for k, (a, b, w, h, t, nt) in enumerate(_fs))
    _main = f"""<main class="lp-w">
<h1 class="lp-t">{e(_d['titulo'])}</h1><p class="lp-l">{e(_d['lugar'])}</p>
<div class="lp-g" id="fotos"><div class="lp-s" tabindex="0" aria-label="Fotos">{_gal}</div><span class="lp-n">1 / {len(_fs)}</span><button type="button" class="lp-a i" aria-label="Foto anterior">‹</button><button type="button" class="lp-a d" aria-label="Foto siguiente">›</button></div>
<p class="lp-c">Desliza para ver las {len(_fs)} fotos.</p>{f'<section class="lp-b lp-v" id="video"><h2>Video</h2><div class="lp-yt"><iframe src="https://www.youtube-nocookie.com/embed/{e(_d["video_youtube"])}?rel=0" title="Video de la {e(_d["tipo"].lower())}" loading="lazy" allow="accelerometer; encrypted-media; gyroscope; picture-in-picture; fullscreen" allowfullscreen></iframe></div></section>' if _d.get("video_youtube") else ''}
<section class="lp-b" id="datos"><h2>Datos clave</h2><ul class="lp-k">{''.join(f'<li>{e(x)}</li>' for x in _d['datos'])}</ul></section>
<section class="lp-b"><h2>La oficina</h2><p>{e(_d['oficina'])}</p></section>
<section class="lp-b" id="edificio"><h2>El edificio</h2><ul>{''.join(f'<li>{e(x)}</li>' for x in _d['edificio'])}</ul></section>
{(lambda u: f'<section class="lp-b" id="ubicacion"><h2>Ubicación</h2><p><b>{e(u["titulo"])}</b><br>{e(u["direccion"])} · {e(u["zona"])}</p><div class="lp-mp"><iframe src="https://www.google.com/maps?q={u["lat"]},{u["lng"]}&amp;z=16&amp;hl=es&amp;output=embed" title="Mapa de {e(u["titulo"])}" loading="lazy" referrerpolicy="no-referrer-when-downgrade"></iframe></div><p class="lp-c"><a href="https://www.google.com/maps/search/?api=1&amp;query={u["lat"]},{u["lng"]}" target="_blank" rel="noopener" data-ev="como_llegar">Abrir en Google Maps</a></p></section>')(_d["ubicacion"]) if _d.get("ubicacion") else ''}<section class="lp-b lp-ct" id="visita"><h2>Agenda tu visita</h2><p>Escríbenos por WhatsApp o llámanos al <a href="tel:+{_d['whatsapp']}" data-ev="llamada_click">{e(_d['telefono_visible'])}</a>.</p><p><a class="lp-wa lp-wa2" href="{_wa}" target="_blank" rel="noopener" data-ev="whatsapp_click">{LP_WA}Agendar visita por WhatsApp</a></p><p><b>{e(_d['marca'])}</b></p></section>
</main>
<script>(function(){{var s=document.querySelector('.lp-s'),n=document.querySelector('.lp-n'),t={len(_fs)};function i(){{return Math.round(s.scrollLeft/s.clientWidth)}}
s.addEventListener('scroll',function(){{n.textContent=(i()+1)+' / '+t}},{{passive:true}});
document.querySelectorAll('.lp-a').forEach(function(b){{b.addEventListener('click',function(){{s.scrollTo({{left:(i()+(b.classList.contains('d')?1:-1))*s.clientWidth,behavior:'smooth'}})}})}})}})();</script>"""
    _ld = {"@context": "https://schema.org", "@type": "RealEstateListing", "name": _d["titulo"], "url": url_abs(_ruta), "description": _d["oficina"],
           "image": [url_abs(x[0]) for x in _fs[:6]],
           "offers": {"@type": "Offer", "price": _d["precio"], "priceCurrency": "COP", "availability": "https://schema.org/InStock"},
           "provider": {"@type": "RealEstateAgent", "name": _d["marca"], "telephone": "+" + _d["whatsapp"]}}
    _conv = (f"if(a.dataset.ev=='whatsapp_click')gtag('event','conversion',{{send_to:'{e(_d['ads_conversion'])}'}});") if _d.get("ads_conversion") else ""
    _html = lp_doc(_ruta, _d["titulo"] + " | " + _d["marca"], _d["descripcion_meta"], _main, _d["marca"], _d["telefono_visible"], _d["whatsapp"], _wa,
                   _d.get("privacidad", "/inmobiliaria/privacidad/"), robots="noindex,follow", ld=_ld, og=_fs[0][0], extra_js=_conv)
    _html = _html.replace("<body>", f'<body data-inm="{e(_lid)}">', 1)
    escribir(_ruta.lstrip("/") + "index.html", _html)


# --- política de privacidad de Petra Inmobiliaria (la enlazan los formularios de anuncios). El texto legal no cambia aquí sin aprobación.
PRIV_FECHA = 'Petra Inmobiliaria · Última actualización: 11 de diciembre de 2026'
PRIV_TXT = '<h2>1. Quién trata tus datos</h2>\n<p>Petra Inmobiliaria es responsable de los datos que nos entregas cuando te interesas por un inmueble (por ejemplo, en un formulario de un anuncio o por WhatsApp). Contacto: WhatsApp {TEL}.</p>\n\n<h2>2. Qué datos recogemos</h2>\n<p>Tu nombre, tu número de celular y las respuestas que nos des sobre el inmueble que te interesa (por ejemplo, cuándo quieres visitarlo).</p>\n\n<h2>3. Para qué los usamos</h2>\n<p>Solo para contactarte sobre el inmueble por el que preguntaste, coordinar visitas y enviarte información de inmuebles parecidos si nos lo pides. No vendemos ni regalamos tus datos.</p>\n\n<h2>4. Con quién los compartimos</h2>\n<p>Únicamente con la asesora de Petra Inmobiliaria que atiende ese inmueble. Los datos pueden pasar por las plataformas que usamos para recibirlos (por ejemplo, TikTok, Meta o WhatsApp), según sus propias políticas.</p>\n\n<h2>5. Cuánto tiempo los guardamos</h2>\n<p>Mientras dure tu interés en el inmueble y hasta 12 meses después, salvo que pidas borrarlos antes.</p>\n\n<h2>6. Tus derechos</h2>\n<p>De acuerdo con la Ley 1581 de 2012 y sus decretos, puedes conocer, actualizar, corregir o pedir que borremos tus datos, y revocar tu autorización en cualquier momento. Escríbenos al WhatsApp {TEL} y respondemos en un máximo de 15 días hábiles.</p>\n\n<h2>7. Autorización</h2>\n<p>Al enviar tus datos en un formulario o escribirnos, autorizas a Petra Inmobiliaria a tratarlos según esta política.</p>'
_pr_desc = "Cómo Petra Inmobiliaria trata los datos que entregas al interesarte por un inmueble: para qué los usamos, cuánto tiempo los guardamos y cómo pedir que los borremos."
escribir("inmobiliaria/privacidad/index.html", lp_doc(
    "/inmobiliaria/privacidad/", "Política de privacidad · Petra Inmobiliaria", _pr_desc,
    '<main class="lp-w"><article class="priv"><h1>Política de tratamiento de datos personales</h1><p class="priv-f">' + e(PRIV_FECHA) + '</p>'
    + PRIV_TXT.replace("{TEL}", e(S["telefono_visible"])) + '</article></main>'
    + '<style>.priv{max-width:760px;margin:0 auto 40px;line-height:1.6}.priv h1{font-size:clamp(26px,4vw,34px);margin:18px 0 4px}.priv h2{font-size:19px;margin:28px 0 6px}.priv-f{color:#4A5C55;font-size:14px}</style>',
    "Petra Inmobiliaria", S["telefono_visible"], S["whatsapp"], f"https://wa.me/{S['whatsapp']}", "/inmobiliaria/privacidad/"))
PAGINAS.append(("/inmobiliaria/privacidad/", "Política de privacidad · Petra Inmobiliaria", _pr_desc))


# --- /privacidad/ y /terminos/ (Soy Petra SAS). Texto base; conviene que lo revise un abogado.
LEG_CSS = ('<style>.lgp{max-width:760px;margin:0 auto 48px;line-height:1.65}.lgp h1{font-size:clamp(26px,4vw,34px);line-height:1.2;margin:8px 0 6px}'
           '.lgp h2{font-size:19px;margin:30px 0 6px}.lgp ul{padding-left:22px}.lgp li{margin:4px 0}.lgp-f{color:#4A5C55;font-size:14px}'
           '.lgp a{overflow-wrap:anywhere}</style>')
_rs, _nit, _dom = leg("razon_social", "razón social pendiente"), leg("nit", "NIT pendiente"), leg("domicilio", "Colombia")
_wa = f'<a href="https://wa.me/{S["whatsapp"]}" target="_blank" rel="noopener">{e(S["telefono_visible"])}</a>'
PRIV2 = f"""<article class="lgp"><h1>Política de tratamiento de datos personales</h1>
<p class="lgp-f">{_rs} · NIT {_nit} · Vigente desde el {leg_fecha()}</p>
<p>Esta política explica cómo {_rs} trata los datos personales de quienes usan soypetra.com o nos escriben, de acuerdo con la Ley 1581 de 2012 y el Decreto 1377 de 2013 (compilado en el Decreto 1074 de 2015).</p>
<h2>1. Responsable del tratamiento</h2>
<ul><li><b>Razón social:</b> {_rs}</li><li><b>NIT:</b> {_nit}</li><li><b>Domicilio:</b> {(e(LEG["direccion"]) + ", ") if LEG.get("direccion") else ""}{_dom}</li><li><b>Correo para consultas y reclamos:</b> {leg_correo()}</li><li><b>WhatsApp:</b> {_wa}</li></ul>
<h2>2. Qué datos recogemos</h2>
<p>Nombre, número de teléfono y correo electrónico, además de lo que nos cuentes sobre el inmueble que buscas (por ejemplo, zona, presupuesto o cuándo quieres visitarlo). Nos llegan por:</p>
<ul><li>Los formularios y botones de WhatsApp de soypetra.com.</li><li>Los formularios de anuncios en redes sociales, como TikTok y Meta (Facebook e Instagram).</li><li>Los mensajes que nos envías por WhatsApp.</li></ul>
<p>No pedimos datos sensibles ni datos de menores de edad.</p>
<h2>3. Para qué los usamos</h2>
<ul><li>Responder a quien nos pidió información.</li><li>Contactarte por WhatsApp o por teléfono sobre el inmueble o la zona que te interesa.</li><li>Agendar visitas a los inmuebles.</li><li>Hacer seguimiento a tu solicitud hasta que encuentres lo que buscas o nos pidas no contactarte más.</li></ul>
<h2>4. Con quién los compartimos</h2>
<p>No vendemos ni compartimos tus datos con terceros. Solo los usan los proveedores necesarios para operar el servicio, como la plataforma de mensajería y el alojamiento del sitio, que los tratan por cuenta nuestra y únicamente para esas finalidades.</p>
<h2>5. Cuánto tiempo los guardamos</h2>
<p>Mientras sigas interesado en un inmueble y durante el tiempo necesario para cumplir las finalidades anteriores, o hasta que pidas que los borremos, salvo que la ley nos obligue a conservarlos.</p>
<h2>6. Tus derechos</h2>
<p>Como titular de los datos puedes:</p>
<ul><li>Conocer los datos que tenemos sobre ti.</li><li>Actualizarlos y rectificarlos.</li><li>Pedir prueba de la autorización que nos diste.</li><li>Saber para qué los hemos usado.</li><li>Pedir que los suprimamos y revocar tu autorización, cuando no exista un deber legal de conservarlos.</li><li>Presentar quejas ante la Superintendencia de Industria y Comercio, después de haber hecho la consulta o el reclamo ante nosotros.</li></ul>
<h2>7. Cómo ejercer tus derechos</h2>
<p>Escríbenos a {leg_correo()} con tu nombre, tu número de teléfono y lo que pides. Plazos de la ley:</p>
<ul><li><b>Consultas:</b> respondemos en máximo 10 días hábiles. Si no es posible, te avisamos el motivo y respondemos en máximo 5 días hábiles más.</li>
<li><b>Reclamos</b> (corregir, actualizar, suprimir o revocar): respondemos en máximo 15 días hábiles. Si no es posible, te avisamos el motivo y respondemos en máximo 8 días hábiles más.</li></ul>
<h2>8. Autorización</h2>
<p>Al enviarnos tus datos por un formulario, un anuncio o WhatsApp, nos autorizas a tratarlos según esta política.</p>
<h2>9. Vigencia y cambios</h2>
<p>Esta política rige desde el {leg_fecha()}. Si la cambiamos, publicaremos la nueva versión en esta página con su fecha.</p>
</article>"""
TERM = f"""<article class="lgp"><h1>Términos y condiciones de uso</h1>
<p class="lgp-f">{_rs} · NIT {_nit} · Vigentes desde el {leg_fecha()}</p>
<p>Estos términos regulan el uso de soypetra.com (el «sitio»), operado por {_rs}. Al usar el sitio aceptas estos términos.</p>
<h2>1. Qué es el sitio</h2>
<p>Un canal para conocer inmuebles en arriendo y venta en conjuntos residenciales conectados a PETRA y comunicarte con nosotros por WhatsApp. El sitio no es una oferta comercial vinculante.</p>
<h2>2. Información de los inmuebles</h2>
<p>Publicamos la información que nos entregan propietarios y administraciones. Precios, áreas y disponibilidad pueden cambiar sin aviso y deben confirmarse con nosotros antes de cualquier negocio. Cuando un dato no está confirmado, lo mostramos como «Consultar».</p>
<h2>3. Uso permitido</h2>
<p>Puedes usar el sitio para buscar inmuebles y contactarnos. No está permitido copiar el contenido de forma masiva, usarlo con fines ilícitos ni intentar afectar el funcionamiento del sitio.</p>
<h2>4. Propiedad intelectual</h2>
<p>La marca PETRA, los textos, el diseño y las fotos del sitio pertenecen a {_rs} o a sus autores, y no pueden usarse sin autorización.</p>
<h2>5. Enlaces a otros servicios</h2>
<p>El sitio enlaza a servicios de terceros, como WhatsApp, Google Maps, YouTube y redes sociales. Su uso se rige por las condiciones de cada uno.</p>
<h2>6. Datos personales</h2>
<p>El tratamiento de tus datos se rige por nuestra <a href="/privacidad/">Política de tratamiento de datos personales</a>.</p>
<h2>7. Responsabilidad</h2>
<p>Hacemos lo posible para que la información sea correcta y el sitio esté disponible, pero no garantizamos que siempre lo esté. Las decisiones de arriendo o compra se toman con la información confirmada directamente con nosotros.</p>
<h2>8. Cambios y ley aplicable</h2>
<p>Podemos actualizar estos términos y publicaremos la nueva versión en esta página. Se rigen por las leyes de la República de Colombia.</p>
<h2>9. Contacto</h2>
<p>Correo: {leg_correo()} · WhatsApp: {_wa}</p>
</article>"""
for _r, _t, _d, _h, _x in (("/privacidad/", "Política de tratamiento de datos personales | PETRA",
                            "Cómo Soy Petra SAS trata tus datos personales según la Ley 1581 de 2012: qué datos recogemos, para qué, tus derechos y cómo ejercerlos.", "Privacidad", PRIV2),
                           ("/terminos/", "Términos y condiciones de uso | PETRA",
                            "Términos y condiciones de uso de soypetra.com: información de los inmuebles, uso permitido, propiedad intelectual y contacto.", "Términos", TERM)):
    _m, _mld = migas([("Inicio", "/"), (_h, _r)])
    pagina(_r, _t, _d, _m + _x + LEG_CSS, [_mld], tipo_pagina="legal")


# ------------------------------------------------- sitemap, robots, faltantes

titulos = [t for _, t, _ in PAGINAS]
descs = [d for _, _, d in PAGINAS]
dup_t = {t for t in titulos if titulos.count(t) > 1}
dup_d = {d for d in descs if descs.count(d) > 1}
if dup_t or dup_d:
    sys.exit(f"Títulos o descripciones repetidos: {dup_t | dup_d}")

prioridad = lambda r: "1.0" if r == "/" else "0.9" if r.count("/") == 3 and r.startswith("/conjuntos/") else "0.8"
FOTOS_SM = {}
for c in conjuntos:
    FOTOS_SM[c["url"]] = [f["src"] for f in c.get("fotos_ok") or []]
    for i in c["inmuebles"]:
        FOTOS_SM[i["url"]] = [f["src"] for f in i.get("fotos_ok") or []] or FOTOS_SM[c["url"]][:1]
img_sm = lambda r: "".join(f"<image:image><image:loc>{e(url_abs(x))}</image:loc></image:image>" for x in dict.fromkeys(FOTOS_SM.get(r, [])))
escribir("sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
         + "".join(f"  <url><loc>{url_abs(r)}</loc><lastmod>{HOY}</lastmod><priority>{prioridad(r)}</priority>{img_sm(r)}</url>\n" for r, _, _ in PAGINAS)
         + "</urlset>\n")
escribir("robots.txt", f"User-agent: *\nAllow: /\nDisallow: /pi/\n\nSitemap: {DOM}/sitemap.xml\n")

lineas = ["# Datos que faltan", "", f"Generado el {HOY} por `pi/web/generar_paginas.py`. Mientras falten, la web muestra «Consultar».", ""]
actual = None
for conj, cosa, que in FALTA:
    if conj != actual:
        lineas += ["", f"## {conj}"]
        actual = conj
    lineas.append(f"- {cosa}: {que}")
escribir("pi/web/FALTANTES.md", "\n".join(lineas) + "\n")

# borra páginas de inmuebles, conjuntos, barrios y ciudades que ya no existen (vendidos, arrendados, retirados)
generadas = {r.strip("/") for r, _, _ in PAGINAS} | RETIRADAS
borradas = 0
for carpeta in ("conjuntos", "barrios", "ciudades"):
    for dirpath, _, archivos in sorted(os.walk(os.path.join(RAIZ, carpeta)), reverse=True):
        rel = os.path.relpath(dirpath, RAIZ).replace(os.sep, "/")
        if "index.html" in archivos and rel not in generadas:
            os.remove(os.path.join(dirpath, "index.html"))
            borradas += 1
        if not os.listdir(dirpath):
            os.rmdir(dirpath)
if borradas:
    print(f"Páginas retiradas: {borradas}")

print(f"Listo: {len(PAGINAS)} páginas, {len(todos_inm)} inmuebles, {len(conjuntos)} conjuntos publicados.")
print(f"Faltantes: {len(FALTA)} (ver pi/web/FALTANTES.md)")
