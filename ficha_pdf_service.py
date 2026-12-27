"""
Generador de Fichas PDF en memoria para Dante Propiedades.
Usa los colores institucionales del CRM (#232deb, #1a23b9, #10b981, #1e293b),
logo llave.png, datos de entorno/precios desde core.barrios_datos y ubicación en mapa.
"""
import os
import tempfile
from datetime import datetime
from urllib.parse import quote_plus

import requests
from fpdf import FPDF
from fpdf.enums import XPos, YPos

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


def _resolver_ruta_foto(foto, base_dir):
    if not foto:
        return None
    s = str(foto).strip()
    if s.startswith("http://") or s.startswith("https://"):
        return None
    limpio = s.lstrip("/\\").replace("/", os.sep)
    candidatos = [
        os.path.join(base_dir, limpio),
        os.path.join(base_dir, "imgs", os.path.basename(limpio)),
        s,
    ]
    for path in candidatos:
        if path and os.path.isfile(path):
            return path
    return None


def _obtener_coordenadas(propiedad):
    """Obtiene (lat, lon) desde la propiedad o geocodificando con Nominatim (OSM)."""
    lat = propiedad.get("latitud") or propiedad.get("lat")
    lon = propiedad.get("longitud") or propiedad.get("lng") or propiedad.get("lon")
    if lat is not None and lon is not None:
        try:
            return float(lat), float(lon)
        except (ValueError, TypeError):
            pass

    direccion = (propiedad.get("direccion") or "").strip()
    barrio = (propiedad.get("barrio") or "").strip()
    query_parts = [p for p in [direccion, barrio, "Buenos Aires", "Argentina"] if p]
    if len(query_parts) <= 2:
        return None, None

    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": ", ".join(query_parts), "format": "json", "limit": 1},
            headers={"User-Agent": "DantePropiedadesCRM/1.0"},
            timeout=5,
        )
        if resp.status_code == 200:
            items = resp.json()
            if items:
                return float(items[0]["lat"]), float(items[0]["lon"])
    except Exception:
        pass
    return None, None


def _descargar_mapa_estatico(lat, lon):
    """Intenta descargar un mapa estático PNG (Google -> Geoapify -> OSM). Devuelve ruta temporal o None."""
    if lat is None or lon is None:
        return None

    urls = []
    gmaps_key = os.environ.get("GOOGLE_MAPS_API_KEY") or os.environ.get("GMAPS_API_KEY")
    if gmaps_key:
        urls.append(
            f"https://maps.googleapis.com/maps/api/staticmap"
            f"?center={lat},{lon}&zoom=15&size=720x320&scale=2"
            f"&markers=color:red|{lat},{lon}&key={gmaps_key.strip()}"
        )

    geoapify_key = os.environ.get("GEOAPIFY_API_KEY")
    if geoapify_key:
        urls.append(
            f"https://maps.geoapify.com/v1/staticmap"
            f"?style=osm-carto&width=720&height=320&center=lonlat:{lon},{lat}&zoom=15"
            f"&marker=lonlat:{lon},{lat};color:%23232deb;size:medium&apiKey={geoapify_key.strip()}"
        )

    urls.append(
        f"https://staticmap.openstreetmap.de/staticmap.php"
        f"?center={lat},{lon}&zoom=15&size=720x320&markers={lat},{lon},red-pushpin"
    )

    for url in urls:
        try:
            resp = requests.get(url, headers={"User-Agent": "DantePropiedadesCRM/1.0"}, timeout=7)
            if resp.status_code == 200 and resp.content[:8] == b"\x89PNG\r\n\x1a\n":
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
                tmp.write(resp.content)
                tmp.close()
                return tmp.name
        except Exception:
            continue
    return None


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
        self.logo_path = _buscar_logo(base_dir)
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

        # Foto principal
        fotos_raw = propiedad.get("fotos") or []
        fotos_locales = []
        for f in fotos_raw:
            ruta = _resolver_ruta_foto(f, base_dir)
            if ruta and ruta not in fotos_locales:
                fotos_locales.append(ruta)

        if fotos_locales:
            try:
                y_img = pdf.get_y()
                pdf.image(fotos_locales[0], x=12, y=y_img, w=186, h=88)
                pdf.set_y(y_img + 92)
            except Exception:
                pass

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
                    pdf.image(ruta, x=x, y=y, w=img_w, h=img_h)
                except Exception:
                    pass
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
                if key_cat in cat_dict and isinstance(cat_dict[key_cat], dict):
                    texto_cat = cat_dict[key_cat].get("descripcion") or ""
                    punt_cat = cat_dict[key_cat].get("puntuacion")
                    if punt_cat is not None:
                        label = f"{label} ({punt_cat}/100)"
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
