"""Baja las fotos de las páginas de anuncio (pi/web/landings.json) y las deja en img/inmueble/<id>/ en webp (1280 y 640 px).
Uso: python3 pi/web/bajar_fotos_landing.py [P37127 ...]"""
import io, json, os, sys, urllib.request
from PIL import Image, ImageOps

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
L = json.load(open(os.path.join(RAIZ, "pi", "web", "landings.json"), encoding="utf-8"))
for lid, d in L.items():
    if lid.startswith("_") or (sys.argv[1:] and lid not in sys.argv[1:]):
        continue
    carpeta = os.path.join(RAIZ, "img", "inmueble", lid)
    os.makedirs(carpeta, exist_ok=True)
    for n, f in enumerate(d["fotos"], 1):
        if all(os.path.exists(os.path.join(carpeta, f"{f['id']}-{w}.webp")) for w in (1280, 640)):
            continue
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(urllib.request.urlopen(f["url"], timeout=120).read()))).convert("RGB")
        for w in (1280, 640):
            x = im.copy()
            x.thumbnail((w, w * 2))
            x.save(os.path.join(carpeta, f"{f['id']}-{w}.webp"), "WEBP", quality=78, method=6)
        print(lid, n, im.size)
