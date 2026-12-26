"""
Migración idempotente: crea core.barrios_datos en PostgreSQL (Neon)
y carga los datos iniciales desde entorno.json, precios_barrios.json y scraping.json.

No depende de config.py ni GEMINI_KEY; solo requiere psycopg2 y DATABASE_URL
(por variable de entorno o dentro de .env).

Uso:
    py -3 migrar_barrios_datos.py
"""
import json
import os
import psycopg2

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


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


def _deduplicar_propiedades_scraping(scraped_data):
    if not isinstance(scraped_data, dict):
        return scraped_data
    data_block = scraped_data.get("data")
    if not isinstance(data_block, dict):
        return scraped_data
    props = data_block.get("properties")
    if not isinstance(props, list):
        return scraped_data

    vistos = set()
    unicas = []
    for p in props:
        if not isinstance(p, dict):
            continue
        clave = (p.get("url") or "").strip().lower()
        if not clave:
            clave = f"{str(p.get('title', '')).strip().lower()}|{str(p.get('address', '')).strip().lower()}|{p.get('price')}"
        if clave in vistos:
            continue
        vistos.add(clave)
        unicas.append(p)

    data_block["properties"] = unicas
    data_block["sample_size"] = len(unicas)
    return scraped_data


def _upsert(cur, barrio, tipo_dato, clave, payload):
    cur.execute(
        """
        INSERT INTO core.barrios_datos (barrio, tipo_dato, clave, payload, updated_at)
        VALUES (%s, %s, %s, %s::jsonb, NOW())
        ON CONFLICT (barrio, tipo_dato, clave) DO UPDATE SET
            payload = EXCLUDED.payload,
            updated_at = NOW()
        """,
        (
            str(barrio).strip().lower(),
            str(tipo_dato).strip().lower(),
            str(clave).strip().lower(),
            json.dumps(payload, ensure_ascii=False),
        ),
    )


def migrar():
    url = _obtener_database_url()
    if not url:
        print("❌ DATABASE_URL no encontrada (ni en variables de entorno ni en .env).")
        return

    connect_params = {"dsn": url, "connect_timeout": 15}
    if "sslmode=" not in url.lower():
        connect_params["sslmode"] = "require"

    conn = psycopg2.connect(**connect_params)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE SCHEMA IF NOT EXISTS core;
            CREATE TABLE IF NOT EXISTS core.barrios_datos (
                id SERIAL PRIMARY KEY,
                barrio VARCHAR(100) NOT NULL,
                tipo_dato VARCHAR(30) NOT NULL,
                clave VARCHAR(120) NOT NULL,
                payload JSONB NOT NULL,
                updated_at TIMESTAMP DEFAULT NOW(),
                UNIQUE (barrio, tipo_dato, clave)
            );
            CREATE INDEX IF NOT EXISTS idx_barrios_datos_tipo ON core.barrios_datos (tipo_dato);
            """
        )
        conn.commit()
        print("✅ Tabla core.barrios_datos verificada.")

        # 1. entorno.json
        entorno_path = os.path.join(BASE_DIR, "entorno.json")
        if os.path.exists(entorno_path):
            with open(entorno_path, "r", encoding="utf-8") as f:
                entorno = json.load(f)
            count_entorno = 0
            for barrio_key, data in entorno.items():
                if isinstance(data, dict):
                    _upsert(cur, barrio_key, "entorno", "general", data)
                    count_entorno += 1
            conn.commit()
            print(f"✅ entorno.json migrado: {count_entorno} barrios.")
        else:
            print("⚠️ entorno.json no encontrado, se omite.")

        # 2. precios_barrios.json
        precios_path = os.path.join(BASE_DIR, "precios_barrios.json")
        if os.path.exists(precios_path):
            with open(precios_path, "r", encoding="utf-8") as f:
                precios = json.load(f)
            count_precios = 0
            for key, item in precios.items():
                if not isinstance(item, dict):
                    continue
                zona = (item.get("zona") or key.split("_")[0]).strip().lower()
                operacion = (item.get("operacion") or "venta").strip().lower()
                tipo = (item.get("tipo") or "departamento").strip().lower()
                _upsert(cur, zona, "precios", f"{operacion}_{tipo}", item)
                count_precios += 1
            conn.commit()
            print(f"✅ precios_barrios.json migrado: {count_precios} registros.")
        else:
            print("⚠️ precios_barrios.json no encontrado, se omite.")

        # 3. scraping.json (deduplicado)
        scraping_path = os.path.join(BASE_DIR, "scraping.json")
        if os.path.exists(scraping_path):
            with open(scraping_path, "r", encoding="utf-8") as f:
                scraped = json.load(f)
            if isinstance(scraped, dict):
                scraped = _deduplicar_propiedades_scraping(scraped)
                zona = (scraped.get("zone") or scraped.get("data", {}).get("zone") or "general").strip().lower()
                operacion = (scraped.get("operation") or scraped.get("data", {}).get("operation_type") or "venta").strip().lower()
                tipo = (scraped.get("property_type") or scraped.get("data", {}).get("property_type") or "departamento").strip().lower()
                clave = f"{operacion}_{tipo}"
                _upsert(cur, zona, "scraping", clave, scraped)
                conn.commit()
                n_props = scraped.get("data", {}).get("sample_size", 0)
                print(f"✅ scraping.json migrado: {zona} ({clave}) con {n_props} propiedades únicas.")
        else:
            print("⚠️ scraping.json no encontrado, se omite.")

        cur.close()
    finally:
        conn.close()


if __name__ == "__main__":
    migrar()
