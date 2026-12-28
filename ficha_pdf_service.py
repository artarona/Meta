"""
Generador de Fichas PDF en memoria para Dante Propiedades.
Usa los colores institucionales del CRM (#232deb, #1a23b9, #10b981, #1e293b),
logo llave.png, datos de entorno/precios desde core.barrios_datos y ubicación en mapa.
"""
import math
import os
import re
import tempfile
from datetime import datetime
from io import BytesIO
from urllib.parse import quote_plus

import requests
from fpdf import FPDF
from fpdf.enums import XPos, YPos

try:
    from PIL import Image, ImageDraw
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Paleta institucional de admin.html (:root)
COLOR_PRIMARY = (35, 45, 235)      # #232deb
COLOR_PRIMARY_DARK = (26, 35, 185) # #1a23b9
COLOR_SUCCESS = (16, 185, 129)     # #10b981
COLOR_TEXT_MAIN = (30, 41, 59)     # #1e293b
COLOR_TEXT_MUTED = (100, 116, 139) # #64748b
COLOR_BG = (248, 250, 252)         # #f8fafc
COLOR_BORDER = (226, 232, 240)     # #e2e8f0
COLOR_WHITE = (255, 255, 255)


def _clean_latin1(text):
    """Limpia texto conservando tildes y eñes para fuentes estándar Helvetica (latin-1)."""
    if text is None:
        return ""
    s = str(text)
    replacements = {
        "²": "2", "•": "-", "·": "-", "–": "-", "—": "-",
        "’": "'", "‘": "'", "“": '"', "”": '"', "…": "...",
        "\u00a0": " ", "→": "->", "←": "<-",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    return s.encode("latin-1", "ignore").decode("latin-1")


def _buscar_logo(base_dir):
    for rel in ("llave.png", os.path.join("imgs", "llave.png")):
        path = os.path.join(base_dir, rel)
        if os.path.exists(path):
            return path
    return None


def _resolver_ruta_foto(foto, base_dir, tmp_files=None):
    if not foto:
        return None
    s = str(foto).strip()
    if s.startswith("http://") or s.startswith("https://"):
        try:
            r = requests.get(s, headers={"User-Agent": "DantePropiedadesCRM/1.0"}, timeout=6)
            if r.status_code == 200 and len(r.content) > 1000:
                ext = ".png" if r.content[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
                tmp.write(r.content)
                tmp.close()
                if tmp_files is not None:
                    tmp_files.append(tmp.name)
                return tmp.name
        except Exception:
            return None
        return None
    limpio = s.lstrip("/\\").replace("/", os.sep)
    basename = os.path.basename(limpio)
    candidatos = [
        os.path.join(base_dir, limpio),
        os.path.join(base_dir, "imgs", basename),
        os.path.join(base_dir, basename),
        s,
    ]
    for path in candidatos:
        if path and os.path.isfile(path):
            return path
    return None


def _buscar_fotos_por_id(prop_id, base_dir):
    """Fallback: busca imágenes locales en imgs/ o raíz cuyo nombre comience con '<prop_id>-' o '<prop_id>_'."""
    if not prop_id:
        return []
    prefijos = (f"{prop_id.lower()}-", f"{prop_id.lower()}_")
    exts = (".jpg", ".jpeg", ".png", ".webp")
    encontradas = []
    for folder in (os.path.join(base_dir, "imgs"), base_dir):
        if not os.path.isdir(folder):
            continue
        try:
            for name in sorted(os.listdir(folder)):
                nl = name.lower()
                if nl.startswith(prefijos) and nl.endswith(exts):
                    full = os.path.join(folder, name)
                    if os.path.isfile(full) and full not in encontradas:
                        encontradas.append(full)
        except Exception:
            continue
    return encontradas


def _normalizar_direccion_ar(texto):
    """Limpia abreviaturas comunes argentinas para mejorar la geocodificación en Nominatim."""
    if not texto:
        return ""
    s = str(texto).strip()
    s = re.sub(r"\bAvda\.?\b", "Avenida", s, flags=re.IGNORECASE)
    s = re.sub(r"\bAv\.?\b", "Avenida", s, flags=re.IGNORECASE)
    s = re.sub(r"\bal\s+(\d+)", r"\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\bPiso\s+\d+.*$", "", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip(" ,-")


def _comprimir_imagen_temp(ruta, max_px=1000, quality=76, es_png=False):
    """Redimensiona y comprime una imagen a archivo temporal para evitar PDFs de 20 MB."""
    if not HAS_PIL or not ruta or not os.path.isfile(ruta):
        return ruta, False
    try:
        with Image.open(ruta) as img:
            if es_png and img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                w, h = img.size
                if max(w, h) > max_px:
                    img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
                img.save(tmp.name, format="PNG", optimize=True)
                tmp.close()
                return tmp.name, True

            img = img.convert("RGB")
            w, h = img.size
            if max(w, h) > max_px:
                img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
            img.save(tmp.name, format="JPEG", quality=quality, optimize=True)
            tmp.close()
            return tmp.name, True
    except Exception:
        return ruta, False


def _obtener_coordenadas(propiedad):
    """Obtiene (lat, lon) desde la propiedad o geocodificando con Nominatim (varios intentos)."""
    lat = propiedad.get("latitud") or propiedad.get("lat")
    lon = propiedad.get("longitud") or propiedad.get("lng") or propiedad.get("lon")
    if lat is not None and lon is not None:
        try:
            return float(lat), float(lon)
        except (ValueError, TypeError):
            pass

    dir_completa = _normalizar_direccion_ar(propiedad.get("direccion_completa") or "")
    direccion = _normalizar_direccion_ar(propiedad.get("direccion") or "")
    barrio = (propiedad.get("barrio") or "").strip()

    consultas = []
    if dir_completa:
        consultas.append(dir_completa)
    if direccion:
        consultas.append(", ".join([p for p in [direccion, "CABA", "Argentina"] if p]))
        if barrio:
            consultas.append(", ".join([p for p in [direccion, barrio, "Buenos Aires", "Argentina"] if p]))
    if barrio:
        consultas.append(f"{barrio}, Ciudad Autonoma de Buenos Aires, Argentina")

    seen = set()
    for q in consultas:
        q_key = q.lower().strip()
        if not q_key or q_key in seen:
            continue
        seen.add(q_key)
        # 1. Nominatim (OSM)
        try:
            resp = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": q, "format": "json", "limit": 1},
                headers={"User-Agent": "DantePropiedadesCRM/1.0 (https://dantepropiedades.com.ar)"},
                timeout=7,
            )
            if resp.status_code == 200:
                items = resp.json()
                if items:
                    lat, lon = float(items[0]["lat"]), float(items[0]["lon"])
                    print(f"✅ Geocode Nominatim OK para '{q}': ({lat}, {lon})")
                    return lat, lon
            else:
                print(f"⚠️ Geocode Nominatim HTTP {resp.status_code} para '{q}'")
        except Exception as e:
            print(f"⚠️ Geocode Nominatim error para '{q}': {e}")
        # 2. Fallback: Photon (no suele bloquear IPs de datacenter como Render)
        try:
            resp = requests.get(
                "https://photon.komoot.io/api/",
                params={"q": q, "limit": 1},
                headers={"User-Agent": "DantePropiedadesCRM/1.0"},
                timeout=7,
            )
            if resp.status_code == 200:
                features = (resp.json() or {}).get("features") or []
                if features:
                    coords = (features[0].get("geometry") or {}).get("coordinates") or []
                    if len(coords) == 2:
                        lat, lon = float(coords[1]), float(coords[0])
                        print(f"✅ Geocode Photon OK para '{q}': ({lat}, {lon})")
                        return lat, lon
            else:
                print(f"⚠️ Geocode Photon HTTP {resp.status_code} para '{q}'")
        except Exception as e:
            print(f"⚠️ Geocode Photon error para '{q}': {e}")
    print(f"⚠️ No se pudo geocodificar la propiedad: {consultas}")
    return None, None


def _construir_mapa_tiles_osm(lat, lon, zoom=16, width=720, height=300):
    """Construye un mapa estático PNG uniendo tiles gratuitos (Esri / CartoDB / OSM) con marcador."""
    if not HAS_PIL:
        print("⚠️ Pillow (PIL) no está instalado; no se puede armar mapa estático.")
        return None
    if lat is None or lon is None:
        return None
    try:
        n = 2.0 ** zoom
        lat_rad = math.radians(lat)
        x_float = (lon + 180.0) / 360.0 * n
        y_float = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n

        tile_size = 256
        center_px_x = x_float * tile_size
        center_px_y = y_float * tile_size

        left = int(center_px_x - width / 2)
        top = int(center_px_y - height / 2)

        tx_min = left // tile_size
        ty_min = top // tile_size
        tx_max = (left + width) // tile_size
        ty_max = (top + height) // tile_size

        canvas = Image.new("RGB", (width, height), (235, 240, 245))
        tiles_ok = 0

        tile_providers = [
            ("esri", f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{zoom}/{{ty}}/{{tx}}"),
            ("carto", f"https://basemaps.cartocdn.com/rastertiles/voyager/{zoom}/{{tx}}/{{ty}}.png"),
            ("osm", f"https://tile.openstreetmap.org/{zoom}/{{tx}}/{{ty}}.png"),
        ]

        last_err = None
        for tx in range(tx_min, tx_max + 1):
            for ty in range(ty_min, ty_max + 1):
                for prov_name, tpl in tile_providers:
                    tile_url = tpl.format(tx=tx, ty=ty)
                    try:
                        r = requests.get(
                            tile_url,
                            headers={"User-Agent": "DantePropiedadesCRM/1.0 (https://dantepropiedades.com.ar)"},
                            timeout=7,
                        )
                        ctype = (r.headers.get("Content-Type") or "").lower()
                        if r.status_code == 200 and len(r.content) > 500 and ("image" in ctype or r.content[:4] == b"\x89PNG" or r.content[:2] == b"\xff\xd8"):
                            with Image.open(BytesIO(r.content)) as tile_img:
                                canvas.paste(tile_img.convert("RGB"), (tx * tile_size - left, ty * tile_size - top))
                                tiles_ok += 1
                            break
                        else:
                            last_err = f"{prov_name} HTTP {r.status_code} ({ctype})"
                    except Exception as te:
                        last_err = f"{prov_name} error: {te}"
                        continue

        if tiles_ok == 0:
            print(f"⚠️ No se pudo descargar ningún tile de mapa para ({lat}, {lon}). Último error: {last_err}")
            return None

        print(f"✅ Mapa estático generado OK con {tiles_ok} tiles para ({lat}, {lon})")
        # Dibujar pin/marcador central
        draw = ImageDraw.Draw(canvas)
        cx, cy = width // 2, height // 2
        draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), fill=(35, 45, 235), outline=(255, 255, 255), width=3)
        draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=(255, 255, 255))

        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
        canvas.save(tmp.name, format="PNG", optimize=True)
        tmp.close()
        return tmp.name
    except Exception as e:
        print(f"⚠️ Error construyendo mapa estático: {e}")
        return None


def _descargar_mapa_estatico(lat, lon):
    """Genera mapa estático PNG con tiles gratuitos (CartoDB Voyager / OpenStreetMap), sin API key."""
    if lat is None or lon is None:
        return None
    return _construir_mapa_tiles_osm(lat, lon)


def _google_maps_url(propiedad, lat=None, lon=None):
    if lat is not None and lon is not None:
        return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    parts = [p for p in [propiedad.get("direccion"), propiedad.get("barrio"), "Buenos Aires, Argentina"] if p]
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(', '.join(parts))}"


class DanteFichaPDF(FPDF):
    def __init__(self, base_dir, prop_id=""):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.base_dir = base_dir
        self.prop_id = _clean_latin1(prop_id)
        logo_orig = _buscar_logo(base_dir)
        self.logo_tmp_created = False
        self.logo_path = logo_orig
        if logo_orig:
            logo_opt, created = _comprimir_imagen_temp(logo_orig, max_px=260, es_png=True)
            self.logo_path = logo_opt
            self.logo_tmp_created = created
        self.set_auto_page_break(auto=True, margin=18)

    def header(self):
        # Barra superior institucional
        self.set_fill_color(*COLOR_PRIMARY)
        self.rect(0, 0, 210, 20, style="F")
        self.set_fill_color(*COLOR_PRIMARY_DARK)
        self.rect(0, 20, 210, 1.5, style="F")

        if self.logo_path:
            try:
                self.image(self.logo_path, x=10, y=3.5, h=13)
                self.set_xy(26, 5)
            except Exception:
                self.set_xy(12, 5)
        else:
            self.set_xy(12, 5)

        self.set_font("helvetica", "B", 13)
        self.set_text_color(*COLOR_WHITE)
        self.cell(120, 6, "DANTE PROPIEDADES", new_x=XPos.RIGHT, new_y=YPos.TOP, align="L")

        self.set_font("helvetica", "", 9)
        self.set_text_color(220, 226, 255)
        ref_txt = f"Ficha #{self.prop_id}" if self.prop_id else "Ficha de Propiedad"
        self.cell(0, 6, ref_txt, new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="R")

        self.set_x(26 if self.logo_path else 12)
        self.set_font("helvetica", "", 8)
        self.cell(0, 5, "dantepropiedades.com.ar", new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="L")
        self.set_y(27)

    def footer(self):
        self.set_y(-13)
        self.set_draw_color(*COLOR_BORDER)
        self.line(12, self.get_y() - 1, 198, self.get_y() - 1)
        self.set_font("helvetica", "I", 8)
        self.set_text_color(*COLOR_TEXT_MUTED)
        fecha = datetime.now().strftime("%d/%m/%Y")
        self.cell(
            0, 7,
            _clean_latin1(f"Dante Propiedades Inmobiliaria  |  dantepropiedades.com.ar  |  Generado el {fecha}  |  Página {self.page_no()}"),
            align="C"
        )


def _formatear_categoria_dict(data):
    """Convierte un dict de categoría de entorno en texto legible (sin llaves ni listas vacías)."""
    partes = []
    desc = str(data.get("descripcion") or "").strip()
    if desc:
        partes.append(desc)

    etiquetas = {
        "colectivos": "Colectivos",
        "estaciones": "Subte / Estaciones",
        "comisaria": "Comisaría",
        "restaurantes_destacados": "Restaurantes destacados",
        "zonas_gastronomicas": "Zonas gastronómicas",
        "supermercados": "Supermercados",
        "centros_comerciales": "Centros comerciales",
        "parques": "Parques y plazas",
        "escuelas": "Escuelas",
        "universidades": "Universidades",
        "hospitales": "Hospitales",
        "centros_salud": "Centros de salud",
        "bancos": "Bancos",
        "cajeros_automaticos": "Cajeros automáticos",
        "sucursales_bancarias": "Sucursales bancarias",
        "otros_servicios": "Otros servicios",
        "bares": "Bares",
        "cultura": "Cultura",
        "nivel_ruido": "Nivel de ruido",
        "fuente": "Fuente principal",
    }

    for k, v in data.items():
        if k in ("descripcion", "puntuacion"):
            continue
        if v is None or v == "" or v == []:
            continue
        etiqueta = etiquetas.get(k, k.replace("_", " ").capitalize())
        if isinstance(v, list):
            items = [str(x).strip() for x in v if str(x).strip()]
            if items:
                partes.append(f"{etiqueta}: {', '.join(items)}")
        elif isinstance(v, dict):
            continue
        else:
            partes.append(f"{etiqueta}: {str(v).strip()}")

    return "\n".join(partes)


def _seccion_titulo(pdf, texto):
    pdf.ln(3)
    pdf.set_fill_color(*COLOR_BG)
    pdf.set_draw_color(*COLOR_PRIMARY)
    y = pdf.get_y()
    pdf.rect(12, y, 2, 7.5, style="F")
    pdf.set_fill_color(*COLOR_PRIMARY)
    pdf.rect(12, y, 1.8, 7.5, style="F")
    pdf.set_x(16)
    pdf.set_font("helvetica", "B", 12)
    pdf.set_text_color(*COLOR_PRIMARY_DARK)
    pdf.cell(0, 7.5, _clean_latin1(texto), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


def generar_ficha_pdf_bytes(propiedad, base_dir=None, datos_entorno=None, datos_precios=None, incluir_entorno=True, incluir_mapa=True):
    """Genera la ficha PDF completa en memoria y devuelve bytes."""
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(__file__))

    prop_id = propiedad.get("id_temporal") or propiedad.get("id") or ""
    pdf = DanteFichaPDF(base_dir=base_dir, prop_id=prop_id)
    tmp_files = []
    if getattr(pdf, "logo_tmp_created", False) and pdf.logo_path:
        tmp_files.append(pdf.logo_path)

    try:
        # ============ PÁGINA 1: RESUMEN + FOTO PRINCIPAL + CARACTERÍSTICAS ============
        pdf.add_page()

        operacion = _clean_latin1((propiedad.get("operacion") or "propiedad").upper())
        badge_color = COLOR_PRIMARY if operacion == "VENTA" else COLOR_SUCCESS
        pdf.set_fill_color(*badge_color)
        pdf.set_text_color(*COLOR_WHITE)
        pdf.set_font("helvetica", "B", 9)
        pdf.set_x(12)
        pdf.cell(28, 6, f"  {operacion}", fill=True, align="C")

        tipo_txt = _clean_latin1((propiedad.get("tipo") or "").capitalize())
        if tipo_txt:
            pdf.set_x(43)
            pdf.set_fill_color(*COLOR_BG)
            pdf.set_text_color(*COLOR_TEXT_MAIN)
            pdf.cell(34, 6, tipo_txt, border=1, fill=True, align="C")
        pdf.ln(9)

        # Título
        pdf.set_x(12)
        pdf.set_font("helvetica", "B", 18)
        pdf.set_text_color(*COLOR_TEXT_MAIN)
        pdf.multi_cell(186, 8, _clean_latin1(propiedad.get("titulo") or "Propiedad sin título"))

        # Precio + Precio/m² (siempre visible en AR$ o USD) + Expensas
        moneda = _clean_latin1(propiedad.get("moneda_precio") or propiedad.get("moneda") or "USD")
        try:
            precio_val = float(propiedad.get("precio") or 0)
            precio_str = f"{moneda} {int(precio_val):,}".replace(",", ".") if precio_val > 0 else "Consultar precio"
        except (ValueError, TypeError):
            precio_val = 0
            precio_str = "Consultar precio"

        m2_raw = propiedad.get("metros_cuadrados") or propiedad.get("m2")
        try:
            m2_val = float(m2_raw) if m2_raw else 0
        except (ValueError, TypeError):
            m2_val = 0

        pdf.ln(1)
        pdf.set_x(12)
        pdf.set_font("helvetica", "B", 17)
        pdf.set_text_color(*COLOR_SUCCESS)
        pdf.cell(0, 8, precio_str, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        if precio_val > 0 and m2_val > 0:
            precio_m2_str = f"{moneda} {int(round(precio_val / m2_val)):,} / m2".replace(",", ".")
            pdf.set_x(12)
            pdf.set_font("helvetica", "", 10)
            pdf.set_text_color(*COLOR_PRIMARY_DARK)
            pdf.cell(0, 5, _clean_latin1(f"Valor por m2: {precio_m2_str}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        # Ubicación + link rápido a Google Maps
        barrio = (propiedad.get("barrio") or "").strip()
        direccion = (propiedad.get("direccion") or "").strip()
        ubic_str = " - ".join([p for p in [direccion, barrio] if p]) or "Consultar ubicación"
        ubic_completa = f"{ubic_str}, CABA, Argentina" if ("caba" not in ubic_str.lower() and "argentina" not in ubic_str.lower()) else ubic_str
        maps_link_p1 = _google_maps_url(propiedad)
        pdf.set_x(12)
        pdf.set_font("helvetica", "", 10.5)
        pdf.set_text_color(*COLOR_TEXT_MUTED)
        pdf.cell(140, 6, _clean_latin1(ubic_completa), new_x=XPos.RIGHT, new_y=YPos.TOP)
        pdf.set_font("helvetica", "B", 9)
        pdf.set_text_color(*COLOR_PRIMARY)
        pdf.cell(46, 6, _clean_latin1("Ver en el Mapa ->"), link=maps_link_p1, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)

        # Foto principal (con fallback por prefijo '<prop_id>-' en imgs/ y raíz)
        fotos_raw = propiedad.get("fotos") or []
        fotos_locales = []
        for f in fotos_raw:
            ruta = _resolver_ruta_foto(f, base_dir, tmp_files=tmp_files)
            if ruta and ruta not in fotos_locales:
                fotos_locales.append(ruta)
        if not fotos_locales:
            fotos_locales = _buscar_fotos_por_id(prop_id, base_dir)

        if fotos_locales:
            try:
                y_img = pdf.get_y()
                foto_opt, created = _comprimir_imagen_temp(fotos_locales[0], max_px=1200, quality=78)
                if created:
                    tmp_files.append(foto_opt)
                pdf.image(foto_opt, x=12, y=y_img, w=186, h=88)
                pdf.set_y(y_img + 92)
            except Exception as img_err:
                print(f"⚠️ Error embebiendo foto principal {fotos_locales[0]}: {img_err}")
        else:
            print(f"⚠️ No se encontraron fotos locales para {prop_id} (base_dir={base_dir}, raw={len(fotos_raw)})")

        # Grilla de características
        _seccion_titulo(pdf, "Características principales")

        m2_raw = propiedad.get("metros_cuadrados") or propiedad.get("m2")
        try:
            m2_val = float(m2_raw) if m2_raw else 0
        except (ValueError, TypeError):
            m2_val = 0
        m2_str = f"{m2_raw} m2" if m2_raw not in (None, "", "N/A") else "Consultar"

        moneda_exp = _clean_latin1(propiedad.get("moneda_expensas") or "ARS")
        try:
            exp_val = float(propiedad.get("expensas") or 0)
            exp_str = f"{moneda_exp} {int(exp_val):,}".replace(",", ".") if exp_val > 0 else "Sin expensas"
        except (ValueError, TypeError):
            exp_str = "Consultar"

        caracteristicas = [
            ("Superficie", m2_str),
            ("Ambientes", str(propiedad.get("ambientes") or "N/D")),
            ("Antigüedad", str(propiedad.get("antiguedad") or "N/D")),
            ("Expensas", exp_str),
            ("Estado", str(propiedad.get("estado") or "N/D").capitalize()),
            ("Cochera / Balcón", f"{propiedad.get('cochera', 'N/D')} / {propiedad.get('balcon', 'N/D')}"),
        ]

        x_start = 12
        col_w = 60
        gap = 3
        for idx, (lbl, val) in enumerate(caracteristicas):
            col = idx % 3
            if col == 0 and idx > 0:
                pdf.ln(17)
            x = x_start + col * (col_w + gap)
            y = pdf.get_y()
            pdf.set_fill_color(*COLOR_BG)
            pdf.set_draw_color(*COLOR_BORDER)
            pdf.rect(x, y, col_w, 14, style="DF")
            pdf.set_xy(x + 3, y + 2)
            pdf.set_font("helvetica", "", 8)
            pdf.set_text_color(*COLOR_TEXT_MUTED)
            pdf.cell(col_w - 6, 4, _clean_latin1(lbl))
            pdf.set_xy(x + 3, y + 7)
            pdf.set_font("helvetica", "B", 10)
            pdf.set_text_color(*COLOR_TEXT_MAIN)
            pdf.cell(col_w - 6, 5, _clean_latin1(val))
        pdf.ln(19)

        # Comparativa de mercado m² (desde core.barrios_datos -> precios)
        if isinstance(datos_precios, dict) and datos_precios:
            avg_usado = datos_precios.get("precio_usado_m2")
            avg_nuevo = datos_precios.get("precio_nuevo_m2")
            if avg_usado or avg_nuevo:
                y_box = pdf.get_y()
                pdf.set_fill_color(239, 246, 255)
                pdf.set_draw_color(*COLOR_PRIMARY)
                pdf.rect(12, y_box, 186, 16, style="DF")
                pdf.set_xy(16, y_box + 2.5)
                pdf.set_font("helvetica", "B", 9)
                pdf.set_text_color(*COLOR_PRIMARY_DARK)
                pdf.cell(0, 4.5, _clean_latin1(f"Referencia de mercado en {barrio or 'la zona'} (USD/m2):"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                partes = []
                if avg_usado:
                    partes.append(f"Usado: USD {int(round(float(avg_usado))):,}/m2".replace(",", "."))
                if avg_nuevo:
                    partes.append(f"A estrenar: USD {int(round(float(avg_nuevo))):,}/m2".replace(",", "."))
                if precio_val > 0 and m2_val > 0 and moneda.upper() == "USD":
                    prop_m2 = int(round(precio_val / m2_val))
                    partes.append(f"Esta propiedad: USD {prop_m2:,}/m2".replace(",", "."))
                pdf.set_xy(16, y_box + 8.5)
                pdf.set_font("helvetica", "", 9)
                pdf.set_text_color(*COLOR_TEXT_MAIN)
                pdf.cell(0, 4.5, _clean_latin1("   |   ".join(partes)))
                pdf.set_y(y_box + 20)

        # ============ PÁGINA 2: DESCRIPCIÓN + FOTOS + MAPA ============
        pdf.add_page()
        _seccion_titulo(pdf, "Descripción de la propiedad")
        pdf.set_x(12)
        pdf.set_font("helvetica", "", 10)
        pdf.set_text_color(*COLOR_TEXT_MAIN)
        descripcion = propiedad.get("descripcion") or "Consultanos para más información sobre esta propiedad."
        pdf.multi_cell(186, 5.5, _clean_latin1(descripcion))

        # Galería adicional (hasta 4 fotos)
        extras = fotos_locales[1:5]
        if extras:
            _seccion_titulo(pdf, "Galería de fotos")
            x_base = 12
            y_base = pdf.get_y()
            img_w, img_h = 90, 52
            for i, ruta in enumerate(extras):
                col = i % 2
                row = i // 2
                x = x_base + col * (img_w + 6)
                y = y_base + row * (img_h + 4)
                try:
                    foto_opt, created = _comprimir_imagen_temp(ruta, max_px=900, quality=74)
                    if created:
                        tmp_files.append(foto_opt)
                    pdf.image(foto_opt, x=x, y=y, w=img_w, h=img_h)
                except Exception as img_err:
                    print(f"⚠️ Error embebiendo foto galería {ruta}: {img_err}")
            filas = (len(extras) + 1) // 2
            pdf.set_y(y_base + filas * (img_h + 4) + 2)

        # Ubicación y mapa
        if incluir_mapa:
            _seccion_titulo(pdf, "Ubicación en el mapa")
            lat, lon = _obtener_coordenadas(propiedad)
            maps_link = _google_maps_url(propiedad, lat, lon)
            mapa_tmp = _descargar_mapa_estatico(lat, lon)
            if mapa_tmp:
                tmp_files.append(mapa_tmp)
                try:
                    y_map = pdf.get_y()
                    pdf.image(mapa_tmp, x=12, y=y_map, w=186, h=76)
                    pdf.set_y(y_map + 78)
                except Exception:
                    pass
            else:
                y_map = pdf.get_y()
                pdf.set_fill_color(*COLOR_BG)
                pdf.set_draw_color(*COLOR_BORDER)
                pdf.rect(12, y_map, 186, 18, style="DF")
                pdf.set_xy(16, y_map + 4)
                pdf.set_font("helvetica", "B", 10)
                pdf.set_text_color(*COLOR_TEXT_MAIN)
                pdf.cell(0, 5, _clean_latin1(f"Dirección: {ubic_str}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                pdf.set_x(16)
                pdf.set_font("helvetica", "", 9)
                pdf.set_text_color(*COLOR_TEXT_MUTED)
                pdf.cell(0, 5, _clean_latin1("Abrí la ubicación exacta interactiva haciendo clic en el enlace de abajo."))
                pdf.set_y(y_map + 21)

            pdf.set_x(12)
            pdf.set_font("helvetica", "B", 9)
            pdf.set_text_color(*COLOR_PRIMARY)
            pdf.cell(0, 6, _clean_latin1("Abrir ubicación exacta en Google Maps ->"), link=maps_link, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        # ============ PÁGINA 3: ENTORNO DEL BARRIO ============
        if incluir_entorno and isinstance(datos_entorno, dict) and datos_entorno:
            pdf.add_page()
            nombre_b = datos_entorno.get("nombre") or barrio or "el barrio"
            _seccion_titulo(pdf, f"Entorno y calidad de vida: {nombre_b}")

            puntuacion = datos_entorno.get("puntuacion_general")
            if puntuacion is not None:
                pdf.set_x(12)
                pdf.set_fill_color(*COLOR_PRIMARY)
                pdf.set_text_color(*COLOR_WHITE)
                pdf.set_font("helvetica", "B", 10)
                pdf.cell(52, 7, _clean_latin1(f"  Puntuación zonal: {puntuacion}/100"), fill=True)
                pdf.ln(10)

            resumen = datos_entorno.get("descripcion_general") or datos_entorno.get("resumen_general")
            if resumen:
                pdf.set_x(12)
                pdf.set_font("helvetica", "", 10)
                pdf.set_text_color(*COLOR_TEXT_MAIN)
                pdf.multi_cell(186, 5.5, _clean_latin1(resumen))
                pdf.ln(3)

            # Soportar tanto formato plano de entorno.json como { categorias: { ... } }
            cat_dict = datos_entorno.get("categorias") if isinstance(datos_entorno.get("categorias"), dict) else {}
            secciones_entorno = [
                ("Transporte", "transporte", "transporte"),
                ("Seguridad", "seguridad", "seguridad"),
                ("Gastronomía", "gastronomia", "gastronomia"),
                ("Comercio", "comercio", "comercio"),
                ("Espacios verdes", "espacios_verdes", "espacios_verdes"),
                ("Educación", "educacion", "educacion"),
                ("Salud", "salud", "salud"),
                ("Servicios financieros", "servicios_financieros", "finanzas"),
                ("Vida de barrio", "vida_barrio", "vida_barrio"),
                ("Contaminación / ruido", "contaminacion", "contaminacion"),
            ]

            for label, key_plano, key_cat in secciones_entorno:
                texto_cat = ""
                cat_obj = None
                if key_cat in cat_dict and isinstance(cat_dict[key_cat], dict):
                    cat_obj = cat_dict[key_cat]
                elif key_plano in datos_entorno and isinstance(datos_entorno.get(key_plano), dict):
                    cat_obj = datos_entorno.get(key_plano)

                if cat_obj is not None:
                    punt_cat = cat_obj.get("puntuacion")
                    if punt_cat is not None:
                        label = f"{label} ({punt_cat}/100)"
                    texto_cat = _formatear_categoria_dict(cat_obj)
                elif key_plano in datos_entorno:
                    val = datos_entorno.get(key_plano)
                    if isinstance(val, list):
                        texto_cat = " | ".join(str(x) for x in val if x)
                    else:
                        texto_cat = str(val or "")

                if not texto_cat.strip():
                    continue

                if pdf.get_y() > 255:
                    pdf.add_page()
                pdf.set_x(12)
                pdf.set_font("helvetica", "B", 10)
                pdf.set_text_color(*COLOR_PRIMARY_DARK)
                pdf.cell(0, 5.5, _clean_latin1(label), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                pdf.set_x(12)
                pdf.set_font("helvetica", "", 9)
                pdf.set_text_color(*COLOR_TEXT_MAIN)
                pdf.multi_cell(186, 4.8, _clean_latin1(texto_cat))
                pdf.ln(1.8)

            conclusion = datos_entorno.get("conclusion")
            if conclusion:
                pdf.ln(2)
                if pdf.get_y() > 250:
                    pdf.add_page()
                y_c = pdf.get_y()
                pdf.set_fill_color(240, 253, 244)
                pdf.set_draw_color(*COLOR_SUCCESS)
                pdf.set_xy(16, y_c + 3)
                pdf.set_font("helvetica", "B", 9)
                pdf.set_text_color(22, 101, 52)
                pdf.cell(0, 5, "Conclusión Dante Propiedades:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                pdf.set_x(16)
                pdf.set_font("helvetica", "", 9)
                pdf.set_text_color(*COLOR_TEXT_MAIN)
                pdf.multi_cell(178, 4.8, _clean_latin1(conclusion))
                y_end = pdf.get_y() + 3
                pdf.rect(12, y_c, 186, max(16, y_end - y_c), style="D")

        raw_out = pdf.output()
        if isinstance(raw_out, str):
            return raw_out.encode("latin-1")
        return bytes(raw_out)
    finally:
        for path in tmp_files:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
