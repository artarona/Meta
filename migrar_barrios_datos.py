"""
Migración idempotente: crea core.barrios_datos en PostgreSQL (Neon)
y carga los datos iniciales desde entorno.json, precios_barrios.json y scraping.json.

Uso:
    python migrar_barrios_datos.py
"""
import json
import os
from database import (
    get_db_connection,
    asegurar_tabla_barrios_datos,
    upsert_barrio_dato,
    deduplicar_propiedades_scraping,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def migrar():
    conn = get_db_connection()
    if not conn:
        print("❌ No se pudo conectar a PostgreSQL. Revisá DATABASE_URL.")
        return

    try:
        if not asegurar_tabla_barrios_datos(conn=conn):
            print("❌ No se pudo crear/verificar core.barrios_datos.")
            return
        print("✅ Tabla core.barrios_datos verificada.")

        # 1. entorno.json -> tipo_dato='entorno', clave='general'
        entorno_path = os.path.join(BASE_DIR, "entorno.json")
        if os.path.exists(entorno_path):
            with open(entorno_path, "r", encoding="utf-8") as f:
                entorno = json.load(f)
            count_entorno = 0
            for barrio_key, data in entorno.items():
                if isinstance(data, dict):
                    if upsert_barrio_dato(barrio_key, "entorno", "general", data, conn=conn):
                        count_entorno += 1
            print(f"✅ entorno.json migrado: {count_entorno} barrios.")
        else:
            print("⚠️ entorno.json no encontrado, se omite.")

        # 2. precios_barrios.json -> tipo_dato='precios', clave='{operacion}_{tipo}'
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
                clave = f"{operacion}_{tipo}"
                if upsert_barrio_dato(zona, "precios", clave, item, conn=conn):
                    count_precios += 1
            print(f"✅ precios_barrios.json migrado: {count_precios} registros.")
        else:
            print("⚠️ precios_barrios.json no encontrado, se omite.")

        # 3. scraping.json -> tipo_dato='scraping', clave='{operacion}_{tipo}' (deduplicado)
        scraping_path = os.path.join(BASE_DIR, "scraping.json")
        if os.path.exists(scraping_path):
            with open(scraping_path, "r", encoding="utf-8") as f:
                scraped = json.load(f)
            if isinstance(scraped, dict):
                scraped = deduplicar_propiedades_scraping(scraped)
                zona = (scraped.get("zone") or scraped.get("data", {}).get("zone") or "general").strip().lower()
                operacion = (scraped.get("operation") or scraped.get("data", {}).get("operation_type") or "venta").strip().lower()
                tipo = (scraped.get("property_type") or scraped.get("data", {}).get("property_type") or "departamento").strip().lower()
                clave = f"{operacion}_{tipo}"
                if upsert_barrio_dato(zona, "scraping", clave, scraped, conn=conn):
                    n_props = scraped.get("data", {}).get("sample_size", 0)
                    print(f"✅ scraping.json migrado: {zona} ({clave}) con {n_props} propiedades únicas.")
        else:
            print("⚠️ scraping.json no encontrado, se omite.")

    finally:
        conn.close()


if __name__ == "__main__":
    migrar()
