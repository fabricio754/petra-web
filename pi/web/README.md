# Páginas de inmuebles (SEO)

Fuente única: `pi/web/conjuntos.json`. Todo lo demás se genera.

## Agregar o actualizar un conjunto

1. Edita `pi/web/conjuntos.json` (copia un conjunto existente). Campos clave: `nombre`, `ciudad`, `barrio`, `localidad`, `direccion`, `mapa`, `zonas_comunes`, `fotos` (`origen` = URL o ruta + `alt`), `videos` (`youtube` = ID + `titulo`), `texto` (~300 palabras, en párrafos) e `inmuebles`.
2. Pon `"publicar": true`.
3. Corre `python3 pi/web/generar_paginas.py` (necesita Pillow: `pip install pillow`).
4. Revisa `pi/web/FALTANTES.md`, haz commit y merge a `main` (Render publica solo).

Inmueble: `ref`, `codigo` (código corto que va en la tarjeta y en el mensaje de WhatsApp; si falta se usa `ref`), `tipo` (apartamento, apartaestudio, penthouse, casa, local), `operacion` (venta / arriendo), y si se conocen `precio` (COP), `m2`, `habitaciones`, `banos`, `bloque`, `piso`, `caracteristicas`. Lo que falte se muestra como «Consultar»: nunca se inventa.

## Medición

- `sitio.ga4_id`: ID de Google Analytics 4 (`G-…`). Cada clic a WhatsApp envía el evento `whatsapp_click` con `conjunto`, `inmueble`, `operacion`, `tipo_pagina` y `fuente`. Los clics a teléfono envían `telefono_click`.
- `sitio.google_site_verification`: código de la metaetiqueta de Search Console (o verifica por DNS y déjalo vacío).
- `?fuente=qr|tiktok|ig|fb|yt|grupo|marketplace|fincaraiz|google` cambia el mensaje de WhatsApp («vi … en TikTok»).

## Link de la bio

`/inmobiliaria/` es la página para el link de la bio de IG, FB, TikTok y YouTube: todos los inmuebles con foto, precio, código y un solo botón «Contáctanos». Usa `?fuente=ig|fb|tiktok|yt` para medir cada red; `?op=arriendo|venta` y `?conjunto=<slug>` abren la página ya filtrada.

## Inventario diario (massi-db)

`.github/workflows/inventario-diario.yml` corre cada día a las 5:50 a. m. (Bogotá): `sincronizar_inventario.py` trae de massi-db los inmuebles activos, reemplaza los `inmuebles` de cada conjunto en `conjuntos.json` y `generar_paginas.py` regenera todo. Si cambió el inventario, publica directo en `main` (Render despliega solo); las páginas de inmuebles que ya no están activos se borran.

- Necesita el secreto `MASSI_DB_URL` (External Database URL de massi-db en Render) en GitHub → Settings → Secrets → Actions.
- Lo editorial del conjunto (texto, fotos, zonas comunes, videos, `publicar`) se edita a mano en `conjuntos.json` y la sincronización lo respeta.
- Un conjunto nuevo en la base entra con `publicar` = QR instalado. Para mostrar uno sin QR (ej. Mitika), pon `"publicar": true`.
- No se publican inmuebles marcados `es_inmobiliaria` ni datos del propietario.
- Freno de seguridad: si la base trae menos de la mitad de los inmuebles que hay en la web, no toca nada.
- Para correrlo a mano: GitHub → Actions → «Inventario diario» → Run workflow.
