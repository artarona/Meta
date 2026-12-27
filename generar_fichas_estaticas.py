"""
Generador de fichas PDF estáticas en fichas/FICHA_<ID>.pdf.
Reutiliza ficha_pdf_service.py y toma entorno/precios desde core.barrios_datos
en PostgreSQL (Neon) si está disponible, con fallback automático a entorno.json
y precios_barrios.json.

No depende de config.py ni de GEMINI_KEY.

Uso:
    py -3 generar_fichas_estaticas.py
    py -3 generar_fichas_estaticas.py --prop UF002
    py -3 generar_fichas_estaticas.py --sin-mapa
    py -3 generar_fichas_estaticas.py --actualizar-json
"""
import argparse
import json
import os
import sys

from ficha_pdf_service import generar_ficha_pdf_bytes

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROPIEDADES_PATH = os.path.join(BASE_DIR, "propiedades.json")
ENTORNO_PATH = os.path.join(BASE_DIR, "entorno.json")
PRECIOS_PATH = os.path.join(BASE_DIR, "precios_barrios.json")
FICHAS_DIR = os.path.join(BASE_DIR, "fichas")


def _obtener_database_url():
    url = os.environ.get("DATABASE_URL")
    if not url:
        env_path = os.path.join(BASE_DIR, ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("DATABASE_URL="):
                        url = s.split("=", 1)[1].strip().strip('"').strip("'")
                        break
    if not url:
        return None
    if url.upper().startswith("DATABASE_URL"):
        url = url[len("DATABASE_URL"):].lstrip().lstrip("=").lstrip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url


def _cargar_barrios_desde_db():
    """Devuelve (entorno_dict, precios_dict) desde core.barrios_datos o (None, None)."""
    url = _obtener_database_url()
    if not url:
        return None, None
    try:
        import psycopg2
        connect_params = {"dsn": url, "connect_timeout": 10}
        if "sslmode=" not in url.lower():
            connect_params["sslmode"] = "require"
        conn = psycopg2.connect(**connect_params)
        cur = conn.cursor()
        cur.execute("SELECT barrio, tipo_dato, clave, payload FROM core.barrios_datos WHERE tipo_dato IN ('entorno', 'precios')")
        entorno = {}
        precios = {}
        for barrio, tipo_dato, clave, payload in cur.fetchall():
            if not isinstance(payload, dict):
                continue
            if tipo_dato == "entorno":
                entorno[barrio] = payload
            elif tipo_dato == "precios":
                precios[f"{barrio}_{clave}"] = payload
        cur.close()
        conn.close()
        print(f"✅ Datos de barrios cargados desde Neon: {len(entorno)} entornos, {len(precios)} precios.")
        return entorno, precios
    except Exception as e:
        print(f"⚠️ No se pudo leer Neon ({e}); se usarán los JSON locales.")
        return None, None


def _cargar_barrios_locales():
    entorno, precios = {}, {}
    if os.path.exists(ENTORNO_PATH):
        with open(ENTORNO_PATH, "r", encoding="utf-8") as f:
            entorno = json.load(f)
    if os.path.exists(PRECIOS_PATH):
        with open(PRECIOS_PATH, "r", encoding="utf-8") as f:
            precios = json.load(f)
    print(f"📁 Datos locales cargados: {len(entorno)} entornos, {len(precios)} precios.")
    return entorno, precios


def main():
    parser = argparse.ArgumentParser(description="Genera fichas PDF estáticas en fichas/")
    parser.add_argument("--prop", help="ID de una sola propiedad (ej: UF002)")
    parser.add_argument("--sin-mapa", action="store_true", help="Omitir geocodificación/mapa estático")
    parser.add_argument("--sin-entorno", action="store_true", help="Omitir página de entorno barrial")
    parser.add_argument("--actualizar-json", action="store_true", help="Vincular ruta en 'documentos' de propiedades.json")
    args = parser.parse_args()

    if not os.path.exists(PROPIEDADES_PATH):
        print(f"❌ No se encontró {PROPIEDADES_PATH}")
        sys.exit(1)

    os.makedirs(FICHAS_DIR, exist_ok=True)

    with open(PROPIEDADES_PATH, "r", encoding="utf-8") as f:
        propiedades = json.load(f)

    entorno_map, precios_map = _cargar_barrios_desde_db()
    if entorno_map is None:
        entorno_map, precios_map = _cargar_barrios_locales()

    generadas = 0
    actualizado_json = False

    for prop in propiedades:
        prop_id = str(prop.get("id_temporal") or prop.get("id") or "").strip()
        if not prop_id:
            continue
        if args.prop and prop_id.lower() != args.prop.strip().lower():
            continue

        barrio_norm = (prop.get("barrio") or "").strip().lower()
        operacion_norm = (prop.get("operacion") or "venta").strip().lower()
        tipo_norm = (prop.get("tipo") or "departamento").strip().lower()

        datos_entorno = entorno_map.get(barrio_norm) if barrio_norm else None
        datos_precios = precios_map.get(f"{barrio_norm}_{operacion_norm}_{tipo_norm}") if barrio_norm else None

        pdf_bytes = generar_ficha_pdf_bytes(
            prop,
            base_dir=BASE_DIR,
            datos_entorno=datos_entorno,
            datos_precios=datos_precios,
            incluir_entorno=not args.sin_entorno,
            incluir_mapa=not args.sin_mapa,
        )
        out_name = f"FICHA_{prop_id}.pdf"
        out_path = os.path.join(FICHAS_DIR, out_name)
        with open(out_path, "wb") as f_out:
            f_out.write(pdf_bytes)

        rel_path = f"fichas/{out_name}"
        if args.actualizar_json:
            docs = prop.get("documentos")
            if not isinstance(docs, list):
                docs = []
            if rel_path not in docs:
                docs.append(rel_path)
                prop["documentos"] = docs
                actualizado_json = True

        generadas += 1
        print(f"📄 Generada: {rel_path} ({round(len(pdf_bytes) / 1024, 1)} KB)")

    if args.actualizar_json and actualizado_json:
        with open(PROPIEDADES_PATH, "w", encoding="utf-8") as f:
            json.dump(propiedades, f, ensure_ascii=False, indent=2)
        print("✅ propiedades.json actualizado con las rutas de fichas.")

    print(f"\n🏁 Listo: {generadas} ficha(s) estática(s) generada(s) en fichas/")


if __name__ == "__main__":
    main()
