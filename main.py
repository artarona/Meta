import sys, os
sys.path.append(os.path.abspath(os.path.dirname(__file__)))
from utils import *
from database import *
from whatsapp_api import *
from tasaciones import *
from citas import *
from menu_handlers import *
from logic.barrio_data import GASTRONOMY_DATA, FINANCIAL_DATA  # Importar datos de barrios
# key = request.args.get('key')
    # if not _is_admin_authorized():
    #     return jsonify({"error": "Unauthorized"}), 403

from database import upsert_persona, crear_conversacion, guardar_mensaje, vincular_persona_a_conversacion_y_leads
from flask import Flask, request, jsonify, send_from_directory, send_file
# === IMPORTACIONES PARA BARRIOS E IA ===
import sqlite3
from pathlib import Path
from logic.gemini_client import call_gemini_with_rotation

# ============================================
# IMPORTAR LOGGING (CRUCIAL)
# ============================================
import logging
import hmac
import requests
logger = logging.getLogger(__name__)

# ============================================
# INICIALIZACIÓN DEL SCRAPER
# ============================================

# Importar el scraping manager
try:
    from logic.market_scraper import ScrapingManager
    SCRAPER_AVAILABLE = True
except Exception as e:
    SCRAPER_AVAILABLE = False
    print(f"[WARN] Error cargando ScrapingManager: {e}")
    logger.error(f"Error cargando ScrapingManager: {e}")

# Inicializar scraping manager
scraping_manager = None
if SCRAPER_AVAILABLE:
    try:
        scraping_manager = ScrapingManager()
        print("[OK] Scraping Manager inicializado correctamente")
        logger.info("Scraping Manager inicializado correctamente")
    except Exception as e:
        print(f"[ERROR] Error inicializando Scraping Manager: {e}")
        logger.error(f"Error inicializando Scraping Manager: {e}")
        scraping_manager = None

# ============================================
# FUNCIÓN DE INICIALIZACIÓN DE DATOS
# ============================================

def init_scraping_data():
    """Inicializa el módule de scraping al arrancar el servidor"""
    if SCRAPER_AVAILABLE:
        try:
            if os.path.exists('scraping.json'):
                with open('scraping.json', 'r', encoding='utf-8') as f:
                    data = json.load(f)
                timestamp = data.get('scraping_timestamp', 'desconocida')
                sample = data.get('data', {}).get('sample_size', 0)
                print(f"[DATA] Datos de scraping previos cargados: {sample} propiedades ({timestamp})")
                logger.info(f"Datos de scraping previos cargados: {sample} propiedades")
            else:
                print("📊 No hay datos de scraping previos. Ejecuta /api/market/run-scrape para obtenerlos.")
                logger.info("No hay datos de scraping previos")
        except Exception as e:
            logger.exception("⚠️ Error cargando scraping.json")

# Llamar al iniciar
init_scraping_data()
import hmac
import requests
import os
import json
import re
from datetime import datetime, timedelta
from collections import deque
import threading
import pandas as pd
from io import BytesIO
from googleapiclient.discovery import build
from google.oauth2 import service_account
# from pdf_generator import generar_pdf_propiedad


# ========== CONFIGURACIÓN GOOGLE CALENDAR ==========
SCOPES = ['https://www.googleapis.com/auth/calendar']
SERVICE_ACCOUNT_FILE = 'google_calendar_key.json'


try:
    import psycopg2
except ImportError:
    print("❌ ERROR: No se encontró 'psycopg2'. Asegúrate de que 'psycopg2-binary' esté en requirements.txt")
    # En algunos entornos locales podría ser necesario instalarlo manualmente
    # o usar un fallback si fuera crítico, pero en Render debe venir de requirements.txt
    psycopg2 = None

from functools import lru_cache
import time




app = Flask(__name__)


# ========== CACHE TOKEN WHATSAPP ==========
whatsapp_token_cache = {"valid": False, "expires_at": 0}
whatsapp_token_lock = threading.Lock()


# Los valores de configuración se importan desde 'config.py'
# VERIFY_TOKEN, ACCESS_TOKEN, PHONE_NUMBER_ID, ADMIN_NUMBER, etc.
BASE_URL = os.environ.get("BASE_URL", "https://meta-rjpb.onrender.com")
BASE_URL_AI = os.environ.get("BASE_URL_AI", "http://localhost:8001")
LEADS_FILE = "leads.json"
# ADMIN_ACCESS_KEY = "dante2026"
ADMIN_ACCESS_KEY = os.getenv('ADMIN_KEY', 'dante_admin_2024')


def _get_request_admin_key():
    """Obtiene la clave de admin desde header X-Admin-Key, Authorization Bearer o query ?key=."""
    header_key = request.headers.get('X-Admin-Key')
    if header_key:
        return header_key.strip()
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        return auth_header[7:].strip()
    return request.args.get('key', '').strip()


def _is_admin_authorized():
    """Valida la clave de admin en tiempo constante."""
    provided = _get_request_admin_key()
    if not provided or not ADMIN_ACCESS_KEY:
        return False
    return hmac.compare_digest(provided, ADMIN_ACCESS_KEY)


@app.before_request
def proteger_rutas_debug():
    """Protege automáticamente endpoints de debug, test y reparación con ADMIN_ACCESS_KEY."""
    if request.method == 'OPTIONS':
        return None
    path = request.path or ''
    rutas_protegidas = ('/debug', '/test', '/fix-db-direct', '/check-code', '/token-status')
    if any(path == p or path.startswith(p + '/') or path.startswith(p + '-') for p in rutas_protegidas):
        if not _is_admin_authorized():
            return jsonify({"error": "Unauthorized"}), 403
    return None
CITAS_FILE = "citas.json"
HORARIOS_FILE = "dias-horarios-visitas.json"
FICHAS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fichas")
os.makedirs(FICHAS_DIR, exist_ok=True)


# ========== CONFIGURACIÓN DE CITAS ==========
CITAS_DISPONIBLES = [
    "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
    "14:00", "14:30", "15:00", "15:30", "16:00", "16:30",
    "17:00", "17:30", "18:00", "18:30"
]

# ========== FUNCIONES UTILITARIAS ==========

# ========== ENDPOINT PARA FICHAS PDF ==========
@app.route('/api/propiedades/<string:prop_id>/ficha-pdf', methods=['GET'])
def api_propiedad_ficha_pdf(prop_id):
    """Genera al vuelo la ficha PDF institucional de una propiedad (con entorno desde core.barrios_datos y mapa)."""
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    try:
        from database import obtener_barrios_datos
        from ficha_pdf_service import generar_ficha_pdf_bytes

        propiedades = cargar_propiedades_cached()
        prop_id_clean = prop_id.strip().lower()
        propiedad = next(
            (p for p in propiedades if str(p.get('id_temporal') or p.get('id') or '').strip().lower() == prop_id_clean),
            None
        )
        if not propiedad:
            return jsonify({"error": f"Propiedad '{prop_id}' no encontrada"}), 404

        incluir_entorno = request.args.get('entorno', '1') != '0'
        incluir_mapa = request.args.get('mapa', '1') != '0'
        forzar_descarga = request.args.get('download', '0') == '1'
        regenerar = request.args.get('regenerar', '0') == '1'

        # Si ya existe la ficha estática en fichas/ y no se pidió regenerar, servirla al instante
        base_dir = os.path.dirname(os.path.abspath(__file__))
        prop_id_real = str(propiedad.get('id_temporal') or prop_id).strip()
        ficha_estatica = os.path.join(FICHAS_DIR, f"FICHA_{prop_id_real}.pdf")
        if os.path.isfile(ficha_estatica) and not regenerar and incluir_entorno and incluir_mapa:
            return send_file(
                ficha_estatica,
                mimetype='application/pdf',
                as_attachment=forzar_descarga,
                download_name=f"FICHA_{prop_id_real}.pdf"
            )

        barrio_norm = (propiedad.get('barrio') or '').strip().lower()
        operacion_norm = (propiedad.get('operacion') or 'venta').strip().lower()
        tipo_norm = (propiedad.get('tipo') or 'departamento').strip().lower()

        datos_entorno = None
        datos_precios = None

        if barrio_norm:
            if incluir_entorno:
                rows_ent = obtener_barrios_datos('entorno', barrio=barrio_norm, clave='general')
                if rows_ent and isinstance(rows_ent[0][2], dict):
                    datos_entorno = rows_ent[0][2]
                else:
                    entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
                    if os.path.exists(entorno_path):
                        with open(entorno_path, 'r', encoding='utf-8') as f:
                            ent_json = json.load(f)
                        datos_entorno = ent_json.get(barrio_norm)

            clave_precio = f"{operacion_norm}_{tipo_norm}"
            rows_pre = obtener_barrios_datos('precios', barrio=barrio_norm, clave=clave_precio)
            if rows_pre and isinstance(rows_pre[0][2], dict):
                datos_precios = rows_pre[0][2]

        base_dir = os.path.dirname(os.path.abspath(__file__))
        pdf_bytes = generar_ficha_pdf_bytes(
            propiedad,
            base_dir=base_dir,
            datos_entorno=datos_entorno,
            datos_precios=datos_precios,
            incluir_entorno=incluir_entorno,
            incluir_mapa=incluir_mapa,
        )

        # Persistir la versión regenerada en fichas/ (efectivo en el servidor actual hasta el próximo redeploy)
        if regenerar and incluir_entorno and incluir_mapa:
            try:
                os.makedirs(FICHAS_DIR, exist_ok=True)
                with open(ficha_estatica, 'wb') as f_out:
                    f_out.write(pdf_bytes)
                log(f"✅ Ficha estática actualizada en disco: {ficha_estatica}")
            except Exception as write_err:
                log(f"⚠️ No se pudo sobrescribir {ficha_estatica}: {write_err}", "WARNING")

        resp = send_file(
            BytesIO(pdf_bytes),
            mimetype='application/pdf',
            as_attachment=forzar_descarga,
            download_name=f"FICHA_{prop_id_real}.pdf"
        )
        resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        return resp
    except Exception as e:
        log(f"❌ Error generando ficha PDF para {prop_id}: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route('/fichas/<prop_id>')
def serve_ficha_pdf(prop_id):
    """Sirve la ficha técnica en PDF de una propiedad (debe estar pre-generada)"""
    try:
        # Limpiar el ID por si viene con .pdf o espacios
        prop_id = prop_id.replace('.pdf', '').strip()
        log(f"📂 Solicitud de ficha para: '{prop_id}' (DIR: {FICHAS_DIR})")
        
        # Intentar varias combinaciones de nombres
        posibles_rutas = [
            os.path.join(FICHAS_DIR, f"{prop_id}.pdf"),
            os.path.join(FICHAS_DIR, f"FICHA_{prop_id}.pdf"),
            os.path.join(FICHAS_DIR, f"{prop_id.upper()}.pdf"),
            os.path.join(FICHAS_DIR, f"FICHA_{prop_id.upper()}.pdf")
        ]
        
        filepath = None
        for ruta in posibles_rutas:
            log(f"🔍 Buscando ficha en: {ruta}")
            if os.path.exists(ruta):
                filepath = ruta
                break
        
        # Verificar si existe el archivo
        if not filepath:
            log(f"❌ FICHA NO ENCONTRADA tras agotar opciones para: {prop_id}", "ERROR")
            # Listar qué archivos hay para depurar
            try:
                archivos = os.listdir(FICHAS_DIR)
                log(f"📁 Archivos disponibles en {FICHAS_DIR}: {archivos[:10]}...")
            except: pass
            
            return f"La ficha técnica para {prop_id} no está disponible actualmente. Un asesor puede enviártela manualmente.", 404
        
        return send_file(filepath, mimetype='application/pdf')
    except Exception as e:
        log(f"❌ Error sirviendo PDF {prop_id}: {e}", "ERROR")
        return "Error al acceder al documento", 500

# ========== SERVIDOR DE IMÁGENES PARA CATÁLOGO ==========
@app.route('/imgs/<path:filename>')
def serve_image(filename):
    """Sirve imágenes de la carpeta imgs/ para que Meta las pueda descargar"""
    return send_from_directory('imgs', filename)

# ========== DATA FEED PARA CATÁLOGO DE META ==========
@app.route('/api/catalog/feed')
def catalog_feed():
    """Genera un archivo CSV compatible con Meta Commerce Manager (Home Listings)"""
    try:
        import csv
        from io import StringIO
        
        propiedades = cargar_propiedades_cached()
        
        output = StringIO()
        writer = csv.writer(output)
        
        # Encabezados oficiales de Meta para Inmuebles (Home Listings)
        headers = [
            'home_listing_id', 'name', 'availability', 'address', 'neighborhood',
            'city', 'region', 'country', 'price', 'image_link', 'link',
            'description', 'property_type', 'num_rooms', 'area_size', 'area_unit'
        ]
        writer.writerow(headers)
        
        for p in propiedades:
            # Mapeo de campos
            pid = p.get('id_temporal', '')
            name = p.get('titulo', 'Sin Titulo')
            
            # Disponibilidad
            op = p.get('operacion', '').lower()
            availability = 'for_sale' if op == 'venta' else 'for_rent' if op == 'alquiler' else 'for_sale'
            
            # Precio (Formato: 100000.00 USD)
            precio = p.get('precio', 0)
            moneda = p.get('moneda_precio', 'USD')
            price_str = f"{precio:.2f} {moneda}"
            
            # Imagen (Usar la primera foto si existe)
            fotos = p.get('fotos', [])
            image_link = ""
            if fotos:
                # Fotos suelen venir como "imgs/nombre.jpg"
                foto_name = os.path.basename(fotos[0])
                image_link = f"{BASE_URL}/imgs/{foto_name}"
            
            # Link a la ficha (usamos el PDF como destino)
            link = f"{BASE_URL}/fichas/{pid}"
            
            # Ubicación
            direccion = p.get('direccion_completa', p.get('direccion', 'Capital Federal, Argentina'))
            barrio = p.get('barrio', 'Buenos Aires')
            
            # Tipo de propiedad (Mapeo a valores Meta)
            tipo_orig = p.get('tipo', '').lower()
            if 'departam' in tipo_orig: p_type = 'apartment'
            elif 'casa' in tipo_orig: p_type = 'house'
            elif 'ph' in tipo_orig: p_type = 'house' # O 'apartment'
            elif 'terreno' in tipo_orig: p_type = 'land'
            else: p_type = 'other'
            
            writer.writerow([
                pid,
                name,
                availability,
                direccion,
                barrio,
                'Buenos Aires', 'CABA', 'AR', # Valores por defecto para la zona
                price_str,
                image_link,
                link,
                p.get('descripcion', '')[:1000], # Limitar descripción
                p_type,
                p.get('ambientes', 1),
                p.get('metros_cuadrados', 0),
                'sq m'
            ])
            
        csv_data = output.getvalue()
        return csv_data, 200, {'Content-Type': 'text/csv; charset=utf-8', 'Content-Disposition': 'attachment; filename=catalog_feed.csv'}
        
    except Exception as e:
        log(f"❌ Error generando Feed de Catálogo: {e}", "ERROR")
        return "Error interno", 500


# ========== GESTIÓN DE ESTADO DE USUARIOS ==========
# Nota: estados_usuarios ahora se gestiona centralizadamente en database.py

processed_message_ids = deque(maxlen=1000)

# Limpiar el deque cada vez que arranca el worker
def limpiar_deque_al_iniciar():
    processed_message_ids.clear()
    log("🧹 Deque de mensajes procesados limpiado al iniciar worker")

limpiar_deque_al_iniciar()

# ========== CONEXIÓN A POSTGRESQL (Render) ==========



    
    
    
    
# ========== FUNCIONES MEJORADAS CON CACHÉ ==========



            
            
# ========== GESTIÓN DE LEADS MEJORADA ==========

        # NO fallar completamente, solo loguear error

# ========== CARGAR PROPIEDADES CON VALIDACIÓN ==========
PROPIEDADES_FILE = "propiedades.json"


# ========== LOGGING MEJORADO ==========

# ========== FUNCIONES PARA PROPIEDADES OPTIMIZADAS ==========




# ========== BOT OPTIMIZADO ==========
def get_bot_response(text, user_id):
    """Responde con un mensaje simple, manteniendo estado de usuario - VERSIÓN OPTIMIZADA"""
    try:
        start_time = time.time()
        text_lower = text.lower().strip()
        
        estado_usuario = obtener_estado_usuario(user_id)
        
        # Guardar mensaje en el historial para análisis de IA
        if not isinstance(estado_usuario.get('data'), dict):
            estado_usuario['data'] = {}
            
        historial = estado_usuario['data'].get('mensajes_recientes')
        if not isinstance(historial, list):
            historial = []
            
        if not historial or historial[-1].get('text') != text:
            historial.append({'role': 'user', 'text': text, 'timestamp': datetime.now().isoformat()})
            estado_usuario['data']['mensajes_recientes'] = historial[-10:]
            actualizar_estado_usuario(user_id, estado_usuario)
            
        log(f"👤 Usuario {user_id}: {estado_usuario['paso']}")
        paso = estado_usuario.get('paso', 'menu_principal')
        
        # ========== 1. COMANDOS UNIVERSALES (SIEMPRE PRIORITARIOS) ==========
        if text_lower in ["m", "menu", "principal", "inicio"]:
            estado_usuario.update({
                'paso': 'menu_principal',
                'operacion_seleccionada': None,
                'propiedades_filtradas': [],
                'ultimo_indice_preguntado': None,
                'timestamp': datetime.now().isoformat()
            })
            actualizar_estado_usuario(user_id, estado_usuario)
            return "WELCOME_FLOW_TRIGGER"
        
        if text_lower in ["s", "salir", "exit"]:
            estado_usuario.update({
                'paso': 'menu_principal',
                'operacion_seleccionada': None,
                'propiedades_filtradas': []
            })
            actualizar_estado_usuario(user_id, estado_usuario)
            return "¡Gracias por confiar en Dante Propiedades! 🏠🗝️"

        if text_lower in ["hola", "hi", "hello", "volver", "atras"]:
            estado_usuario.update({
                'paso': 'menu_principal',
                'operacion_seleccionada': None,
                'propiedades_filtradas': [],
                'ultimo_indice_preguntado': None,
                'timestamp': datetime.now().isoformat()
            })
            actualizar_estado_usuario(user_id, estado_usuario)
            return "WELCOME_FLOW_TRIGGER"
        
        # ========== 2. ACCIONES ESPECIALES (MÁS COMUNES) ==========
        if text_lower == "flow_response_trigger":
            return manejar_flow_response(estado_usuario, user_id)
            
        if text_lower in ["i", "interesa", "me interesa"]:
            return manejar_interes_propiedad(estado_usuario, user_id)
            
        if text_lower == "f":
            return manejar_fotos_propiedad(estado_usuario, user_id)
            
        if text_lower == "p":
            return manejar_pdf_propiedad(estado_usuario, user_id)
                
        if text_lower in ["l", "listado"]:
            return manejar_listado_completo(estado_usuario, user_id)
            
        # ========== 3. MANEJO DE OPCIONES NUMÉRICAS (MENÚ PRINCIPAL) ==========
        # Esto resuelve el error de "opcion_7"
        if paso == 'menu_principal' and text_lower.isdigit():
            opcion = int(text_lower)
            # Opción 7: Todos los Inmuebles
            if opcion == 7:
                return procesar_opcion_todas(estado_usuario, user_id)
        
        # ========== 4. ROUTING POR ESTADO ==========
        # Submenús
        if paso == 'submenu_consultar':
            return manejar_submenu_consultar(text_lower, estado_usuario, user_id)
        elif paso == 'submenu_visita':
            return manejar_submenu_visita(text_lower, estado_usuario, user_id)
        elif paso == 'submenu_asesor':
            return manejar_submenu_asesor(text_lower, estado_usuario, user_id)
        elif paso == 'submenu_faqs':
            return manejar_submenu_faqs(text_lower, estado_usuario, user_id)
        
        # Filtros
        elif paso == 'filtro_tipo':
            return manejar_filtro_tipo(text_lower, estado_usuario, user_id)
        elif paso == 'filtro_ambientes':
            return manejar_filtro_ambientes(text_lower, estado_usuario, user_id)
        
        # Propiedades
        elif paso == 'listado_propiedades':
            return manejar_listado_propiedades(text_lower, estado_usuario, user_id)
        elif paso == 'detalle_propiedad':
            return manejar_detalle_propiedad(text_lower, estado_usuario, user_id)
        
        # Leads y citas
        elif paso == 'esperando_nombre_lead':
            return manejar_nombre_lead(text, estado_usuario, user_id)
        elif paso == 'ofrecer_cita':
            return manejar_ofrecer_cita(text_lower, estado_usuario, user_id)
        elif paso == 'solicitar_fecha_cita':
            return manejar_solicitar_fecha_cita(text_lower, estado_usuario, user_id)
        elif paso == 'seleccionar_hora_cita':
            return manejar_seleccionar_hora_cita(text, estado_usuario, user_id)
        elif paso == 'confirmar_cita':
            return manejar_confirmar_cita(text_lower, estado_usuario, user_id)
        elif paso == 'esperando_email_cita':
            return manejar_email_cita(text, estado_usuario, user_id)
        elif paso == 'esperando_feedback':
            return manejar_respuesta_feedback(text, estado_usuario, user_id)
        elif paso == 'esperando_confirmacion_recordatorio':
            return manejar_confirmacion_recordatorio(text, estado_usuario, user_id)
        
        # Modificar citas
        elif paso == 'seleccionar_cita_modificar':
            return manejar_seleccion_cita_modificar(text_lower, user_id)
        elif paso == 'opciones_modificar_cita':
            return manejar_opciones_modificar_cita(text_lower, estado_usuario, user_id)
        elif paso == 'solicitar_fecha_actualizacion_cita':
            return manejar_solicitar_fecha_actualizacion_cita(text_lower, estado_usuario, user_id)
        elif paso == 'seleccionar_hora_actualizacion_cita':
            return manejar_seleccionar_hora_actualizacion_cita(text, estado_usuario, user_id)
        elif paso == 'confirmar_actualizacion_cita':
            return manejar_confirmar_actualizacion_cita(text_lower, estado_usuario, user_id)
        
        # Tasación
        elif paso == 'tasacion_operacion':
            return manejar_tasacion_operacion(text_lower, estado_usuario, user_id)
        elif paso == 'tasacion_barrio_seleccion':
            return manejar_tasacion_barrio_seleccion(text, estado_usuario, user_id)        
        elif paso == 'tasacion_barrio':
            return manejar_tasacion_barrio(text, estado_usuario, user_id)
        elif paso == 'tasacion_tipo':
            return manejar_tasacion_tipo(text_lower, estado_usuario, user_id)
        elif paso == 'tasacion_m2':
            return manejar_tasacion_m2(text, estado_usuario, user_id)
        elif paso == 'tasacion_ambientes':
            return manejar_tasacion_ambientes(text, estado_usuario, user_id)
        elif paso == 'tasacion_estado':
            return manejar_tasacion_estado(text_lower, estado_usuario, user_id)
        elif paso == 'tasacion_esperando_contacto':
            return manejar_tasacion_contacto(text_lower, estado_usuario, user_id)
        
        # Vista de fotos
        elif paso == 'vista_fotos':
            return "Para ver fotos, envía 'F' cuando estés en el detalle de una propiedad."
        
        # ========== 5. BUSCADOR POR TEXTO ==========
        if text_lower.startswith("buscar ") or (len(text_lower) > 3 and paso == 'menu_principal' and not text_lower.isdigit()):
            fecha_detectada = analizar_fecha(text_lower)
            if fecha_detectada and len(text_lower.split()) <= 3:
                return """⚠️ *Sesión expirada o contexto perdido*
                
Parece que querías agendar una fecha, pero no tengo seleccionada ninguna propiedad en este momento.

Por favor:
1. Envía 'M' para ver el menú
2. Busca la propiedad nuevamente
3. Selecciona 'Agendar Cita'"""

            termino = text_lower.replace("buscar ", "").strip()
            return manejar_busqueda_keywords(termino, estado_usuario, user_id)
        
        # ========== 6. MENÚ PRINCIPAL ==========
        if paso == 'menu_principal':
            return manejar_menu_principal(text_lower, estado_usuario, user_id)
        
        # Fallback para números cuando el paso se perdió
        if text_lower.isdigit() and estado_usuario.get('ultima_accion') == 'mostrar_listado':
            propiedades = estado_usuario.get('propiedades_filtradas', [])
            if propiedades and 1 <= int(text_lower) <= len(propiedades):
                log(f"🐞 DEBUG fallback a manejar_listado_propiedades: paso={paso}, text={text_lower}")
                return manejar_listado_propiedades(text_lower, estado_usuario, user_id)
        
        # ========== 7. RESPUESTA POR DEFECTO ==========
        return """No pude identificar esa opción. Por favor elegí una opción válida del menú.

Ⓜ️ *Volver al menú principal (Envía 'M')*
❌ *Salir del chat (Envía 'S')*"""

    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        log(f"🔥 ERROR EN get_bot_response: {e}\n{error_trace}")
        return "❌ *Lo siento, ocurrió un error interno.*\n\nPor favor, intenta de nuevo enviando 'M' o contacta al administrador."


# ========== FUNCIONES AUXILIARES PARA OPTIMIZACIÓN ==========

def manejar_interes_propiedad(estado_usuario, user_id):
    """Maneja el interés en una propiedad"""
    indice = estado_usuario.get('ultimo_indice_preguntado')
    propiedades = estado_usuario.get('propiedades_filtradas', [])
    
    if indice and 1 <= indice <= len(propiedades):
        propiedad = propiedades[indice - 1]
        log(f"🎯 ACCIÓN: Me interesa (Prop ID: {propiedad.get('id_temporal')})")
        
        # Si es WhatsApp, intentamos usar Meta Flow
        if estado_usuario.get('platform') == 'whatsapp':
             from whatsapp_api import send_whatsapp_contact_flow
             send_whatsapp_contact_flow(user_id, body_text=f"✅ ¡Genial! Me interesa la propiedad: *{propiedad.get('titulo')}*.\n\nPara brindarte una mejor atención, por favor completa tus datos en el siguiente formulario:")
             return None # El flow es asíncrono, no retornamos texto ahora
             
        estado_usuario['paso'] = 'esperando_nombre_lead'
        actualizar_estado_usuario(user_id, estado_usuario)
        
        try:
            registrar_lead(user_id, propiedad.get('id_temporal'), 'click_me_interesa', f"Interés expresado en Propiedad: {propiedad.get('titulo')}")
            notificar_agente(f"👀 *INTERÉS INICIAL*\n📞 Tel: +{user_id}\n🏠 Propiedad: {propiedad.get('titulo')}\n_(Esperando que el usuario ingrese su nombre...)_")
        except Exception as e:
            log(f"⚠️ Error registrando lead inicial: {e}")
            
        return f"✅ ¡Genial! Me interesa la propiedad: *{propiedad.get('titulo')}*.\n\nPor favor, decime tu *Nombre y Apellido* para que un asesor te contacte."
    else:
        return "⚠️ Por favor, primero selecciona una propiedad del listado."




def manejar_listado_completo(estado_usuario, user_id):
    """Maneja la solicitud del listado completo"""
    propiedades = estado_usuario.get('propiedades_filtradas', [])
    if propiedades:
        estado_usuario['paso'] = 'listado_propiedades'
        actualizar_estado_usuario(user_id, estado_usuario)
        from utils import generar_listado_propiedades
        return generar_listado_propiedades(propiedades)
    else:
        return "⚠️ No hay propiedades en el listado. Envía 'MENU' para volver al inicio."





# ========== FUNCIONES DE WHATSAPP API MEJORADAS ==========
# def check_token_validity():
#     """Verifica si el token de acceso es válido"""
#     try:
#         url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}"
#         headers = {"Authorization": f"Bearer {ACCESS_TOKEN}"}
#         response = requests.get(url, headers=headers, timeout=10)
        
#         if response.status_code == 200:
#             data = response.json()
#             log(f"✅ Token válido: {data.get('verified_name', 'N/A')}")
#             return True, data
#         else:
#             error_data = response.json() if response.content else {}
#             log(f"❌ Token inválido: Status {response.status_code}")
#             return False, error_data
            
#     except Exception as e:
#         log(f"🔥 Error verificando token: {e}")
#         return False, {"error": str(e)}


def check_token_validity():
    """Verifica si el token de acceso es válido"""
    try:
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}?fields=verified_name"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }

        response = requests.get(url, headers=headers, timeout=10)

        if response.status_code == 200:
            data = response.json()
            log(f"✅ Token válido. Verified name: {data.get('verified_name', 'N/A')}")
            return True, data

        else:
            error_data = response.json() if response.content else {}
            log(f"❌ Token inválido o sin permisos. Status {response.status_code}")
            log(f"Detalles: {error_data}")
            return False, error_data

    except Exception as e:
        log(f"🔥 Error verificando token: {e}")
        return False, {"error": str(e)}
    
    
    


def notificar_agente(mensaje):
    """Envía una notificación al número de Dante (ADMIN_NUMBER)"""
    log(f"📢 Preparando notificación para el agente ({ADMIN_NUMBER}): {mensaje[:50]}...")
    resultado = send_whatsapp_message(ADMIN_NUMBER, f"🔔 *ALERTA DANTE-INSIGHTS*\n{mensaje}")
    if resultado.get("status") == "success":
        log(f"✅ Notificación enviada al agente: {resultado.get('message_id')}")
    else:
        log(f"❌ Error notificando al agente: {resultado.get('error_message')}", "ERROR")
    return resultado






# ========== RUTAS PRINCIPALES ==========
@app.route('/favicon.ico')
def favicon():
    return '', 204

@app.route("/")
def home():
    """Página principal"""
    propiedades = cargar_propiedades_cached()
    ventas = len([p for p in propiedades if p.get('operacion') == 'venta'])
    alquileres = len([p for p in propiedades if p.get('operacion') == 'alquiler'])
    
    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>🏠 WhatsApp Bot - Dante Propiedades</title>
        <style>
            body {{ font-family: Arial, sans-serif; max-width: 800px; margin: 0 auto; padding: 20px; }}
            .status {{ padding: 10px; border-radius: 5px; margin: 10px 0; }}
            .success {{ background-color: #d4edda; color: #155724; border: 1px solid #c3e6cb; }}
            .error {{ background-color: #f8d7da; color: #721c24; border: 1px solid #f5c6cb; }}
            .test-btn {{ background-color: #007bff; color: white; padding: 10px 20px; border: none; border-radius: 5px; cursor: pointer; margin: 5px; }}
            .test-btn:hover {{ background-color: #0056b3; }}
            .info-box {{ background-color: #e7f3ff; padding: 15px; border-radius: 5px; margin: 15px 0; }}
            .prop-stats {{ display: flex; justify-content: space-around; margin: 20px 0; }}
            .stat-box {{ background-color: #f8f9fa; padding: 15px; border-radius: 8px; text-align: center; flex: 1; margin: 0 10px; }}
        </style>
    </head>
    <body>
        <h1>🏠 WhatsApp Bot - Dante Propiedades</h1>
        
        <div class="info-box">
            <h3>🤖 Información del Bot Inmobiliario</h3>
            <p><strong>📞 Número Sandbox:</strong> +1 555 149 2382</p>
            <p><strong>📊 Propiedades cargadas:</strong> {len(propiedades)} propiedades disponibles</p>
            <p><strong>🚀 Instrucciones:</strong> Envía "Hola" al número de WhatsApp para comenzar</p>
        </div>
        
        <div class="prop-stats">
            <div class="stat-box">
                <h3>💰 VENTA</h3>
                <p style="font-size: 24px; font-weight: bold; color: #28a745;">{ventas}</p>
                <p>propiedades</p>
            </div>
            <div class="stat-box">
                <h3>🔑 ALQUILER</h3>
                <p style="font-size: 24px; font-weight: bold; color: #17a2b8;">{alquileres}</p>
                <p>propiedades</p>
            </div>
            <div class="stat-box">
                <h3>📋 TOTAL</h3>
                <p style="font-size: 24px; font-weight: bold; color: #6f42c1;">{len(propiedades)}</p>
                <p>propiedades</p>
            </div>
        </div>
        
        <h2>🔧 Pruebas del Sistema</h2>
        <button class="test-btn" onclick="testSend()">Probar envío manual</button>
        <button class="test-btn" onclick="testMenu()">Probar flujo de propiedades</button>
        <div id="testResult" style="margin-top: 10px;"></div>
        
        <h2>🔑 Estado del Token</h2>
        <div id="tokenStatus" class="status">Verificando token...</div>
        <p><a href="/token-help" target="_blank">📖 Instrucciones para renovar token</a></p>
        
        <h2>📊 Sistema y Propiedades</h2>
        <p>
            <a href="/health">Ver estado del sistema</a> | 
            <a href="/webhook" target="_blank">Verificar webhook</a> | 
            <a href="/propiedades-info">Ver propiedades cargadas</a>
        </p>
        
        <script>
            function checkToken() {{
                fetch('/token-status')
                    .then(r => r.json())
                    .then(data => {{
                        const tokenDiv = document.getElementById('tokenStatus');
                        if (data.valid) {{
                            tokenDiv.className = 'status success';
                            tokenDiv.innerHTML = '<strong>✅ TOKEN VÁLIDO:</strong> Conectado a Meta API<br>' +
                                                 '<strong>Nombre:</strong> ' + (data.name || 'N/A') + '<br>' +
                                                 '<strong>Número:</strong> ' + (data.number || 'N/A');
                        }} else {{
                            tokenDiv.className = 'status error';
                            tokenDiv.innerHTML = '<strong>❌ TOKEN INVÁLIDO:</strong> ' + (data.error || 'Error desconocido') +
                                                 '<br><strong>⚠️ El bot NO puede enviar mensajes</strong>';
                        }}
                    }});
            }}
            
            function testSend() {{
                const btn = event.target;
                const resultDiv = document.getElementById('testResult');
                
                btn.disabled = true;
                btn.textContent = 'Enviando...';
                resultDiv.innerHTML = '<div class="status">Enviando prueba...</div>';
                
                fetch('/test')
                    .then(r => r.json())
                    .then(data => {{
                        if (data.result.status === 'success') {{
                            resultDiv.innerHTML = '<div class="status success">✅ Prueba enviada exitosamente</div>';
                        }} else {{
                            resultDiv.innerHTML = '<div class="status error">❌ Error en prueba: ' + (data.result.error_message || data.result.error || 'Error desconocido') + '</div>';
                        }}
                        btn.disabled = false;
                        btn.textContent = 'Probar envío manual';
                        checkToken();
                    }})
                    .catch(error => {{
                        resultDiv.innerHTML = '<div class="status error">❌ Error de conexión: ' + error + '</div>';
                        btn.disabled = false;
                        btn.textContent = 'Probar envío manual';
                    }});
            }}
            
            function testMenu() {{
                const resultDiv = document.getElementById('testResult');
                resultDiv.innerHTML = '<div class="status">Probando flujo de propiedades...</div>';
                
                fetch('/test-propiedades')
                    .then(r => r.json())
                    .then(data => {{
                        let html = '<h3>✅ Prueba de propiedades completada:</h3>';
                        html += '<div class="status success">';
                        html += '<strong>Propiedades cargadas:</strong> ' + data.total_propiedades + '<br>';
                        html += '<strong>En venta:</strong> ' + data.venta_count + '<br>';
                        html += '<strong>En alquiler:</strong> ' + data.alquiler_count + '<br>';
                        html += '<strong>Archivo:</strong> ' + data.archivo;
                        html += '</div>';
                        resultDiv.innerHTML = html;
                    }})
                    .catch(error => {{
                        resultDiv.innerHTML = '<div class="status error">❌ Error: ' + error + '</div>';
                    }});
            }}
            
            checkToken();
        </script>
    </body>
    </html>
    """
    return html, 200



@app.route("/debug/postgresql", methods=["GET"])
def debug_pg():
    """Depurar conexión a PostgreSQL"""
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"conexion": "fallida", "error": "No se pudo conectar"}), 500
            
        cursor = conn.cursor()
        
        # 2. Ver tablas
        cursor.execute("""
            SELECT table_name 
            FROM information_schema.tables 
            WHERE table_schema = 'public'
            ORDER BY table_name
        """)
        
        tablas = [t[0] for t in cursor.fetchall()]
        
        # 3. Ver estructura de leads si existe
        estructura_leads = []
        if 'leads' in tablas:
            cursor.execute("""
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns 
                WHERE table_name = 'leads'
                ORDER BY ordinal_position
            """)
            estructura_leads = cursor.fetchall()
        
        # 4. Contar registros
        total_leads = 0
        if 'leads' in tablas:
            cursor.execute("SELECT COUNT(*) FROM crm.leads")
            total_leads = cursor.fetchone()[0]
        
        # 5. Probar inserción de prueba
        test_insert = False
        test_id = None
        try:
            cursor.execute("""
                INSERT INTO crm.leads (telefono, nombre, accion, detalles)
                VALUES ('test_5491151511579', 'TEST DEBUG', 'debug_test', 'Prueba desde /debug/postgresql')
                RETURNING id
            """)
            test_id = cursor.fetchone()[0]
            conn.commit()
            test_insert = True
        except Exception as e:
            conn.rollback()
            test_error = str(e)
        
        cursor.close()
        conn.close()
        
        return jsonify({
            "conexion": "exitosa",
            "tablas": tablas,
            "estructura_leads": estructura_leads,
            "total_leads": total_leads,
            "test_insert": test_insert,
            "test_id": test_id if test_insert else None,
            "test_error": test_error if not test_insert else None,
            "timestamp": datetime.now().isoformat()
        })
        
    except Exception as e:
        return jsonify({
            "conexion": "fallida",
            "error": str(e),
            "timestamp": datetime.now().isoformat()
        }), 500
        
@app.route("/debug/save-test", methods=["GET"])
def debug_save_test():
    """Probar guardado manual en PostgreSQL"""
    try:
        result = guardar_en_postgresql(
            telefono="5491151511579",
            nombre="TEST MANUAL",
            accion="test_manual",
            detalles="Prueba manual desde /debug/save-test"
        )
        
        if result:
            return jsonify({
                "status": "success",
                "message": "Lead guardado manualmente en PostgreSQL",
                "lead_id": result,
                "timestamp": datetime.now().isoformat()
            })
        else:
            return jsonify({
                "status": "error",
                "message": "No se pudo guardar en PostgreSQL",
                "timestamp": datetime.now().isoformat()
            }), 500

    except Exception as e:
        return jsonify({
            "status": "error",
            "message": str(e),
            "timestamp": datetime.now().isoformat()
        }), 500


# ========== HELPERS PARA REGISTRAR CONSULTAS IG/FB EN EL CRM ==========

def _extraer_texto_respuesta(resp):
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return resp.get('body') or resp.get('text') or str(resp)
    if isinstance(resp, list):
        partes = []
        for r in resp:
            if isinstance(r, dict):
                partes.append(r.get('body') or r.get('text') or '')
            else:
                partes.append(str(r))
        return " ".join(p for p in partes if p)
    return str(resp)


def _registrar_consulta_chat_crm(persona_id, mensaje, respuesta, canal, conn=None):
    """Registra IG/FB en dante.consultas_chat para que el CRM las muestre."""
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            log(f"⚠️ Sin DB para registrar consulta {canal}", "WARNING")
            return
        cursor = conn.cursor()
        respuesta_txt = _extraer_texto_respuesta(respuesta)
        cursor.execute("""
            INSERT INTO dante.consultas_chat
                (persona_id, mensaje, respuesta_ia, canal,
                 search_performed, results_count, created_at)
            VALUES (%s, %s, %s, %s, FALSE, 0, NOW())
            RETURNING id
        """, (
            persona_id,
            (mensaje or '')[:4000],
            respuesta_txt[:4000],
            canal
        ))
        new_id = cursor.fetchone()[0]
        conn.commit()
        cursor.close()
        log(f"✅ Consulta {canal} guardada en dante.consultas_chat (id={new_id})")
    except Exception as e:
        log(f"⚠️ Error registrando consulta {canal}: {e}", "WARNING")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if owns_conn and conn:
            conn.close()


@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    """Webhook para recibir mensajes de WhatsApp y Facebook Messenger"""
    global processed_message_ids
    log(f"🔔 WEBHOOK RECIBIDO - Método: {request.method}")
    
    if request.method == "GET":
        mode = request.args.get("hub.mode")
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")
        
        log("🔍 Solicitud GET al webhook")
        log(f"   Mode: {mode}, Token: {token}")
        
        if mode and token:
            if mode == "subscribe" and token == VERIFY_TOKEN:
                log("✅ Webhook verificado exitosamente")
                return challenge, 200
            else:
                log("❌ Verificación fallida - Token incorrecto")
                return "Verification failed", 403
        
        return "Webhook endpoint", 200
    
    elif request.method == "POST":
        # === LOG DE DIAGNÓSTICO ===
        print("=" * 60)
        print(f"🔔 WEBHOOK POST RECIBIDO - {datetime.now()}")
        print(f"📋 HEADERS: {dict(request.headers)}")
        
        # Obtener el body crudo
        raw_body = request.get_data(as_text=True)
        print(f"📦 RAW BODY (primeros 500 chars): {raw_body[:500]}")
        print("=" * 60)
        
        log("📨 Nuevo webhook POST recibido")
        log(f"📦 Body completo (primeros 500): {raw_body[:500]}")
        
        try:
            data = request.get_json()
            
            if not data:
                log("❌ Datos JSON vacíos")
                print("❌ ERROR: Datos JSON vacíos")
                return jsonify({"status": "no_data"}), 200
            
            print(f"✅ JSON parseado exitosamente")
            log(f"📊 Estructura JSON: {json.dumps(data, indent=2)[:1000]}")
            
            obj_type = data.get("object")
            platform = "whatsapp"
            
            if obj_type == "page":
                platform = "messenger"
            elif obj_type == "instagram":
                platform = "instagram"
            elif obj_type == "whatsapp_business_account":
                platform = "whatsapp"
            else:
                log(f"❌ Objeto no reconocido: {obj_type}")
                return jsonify({"status": "unsupported_object"}), 200
            

            log(f"📱 Plataforma detectada: {platform}")
            
            # ============================================================
            # FUNCIÓN INTERNA: procesar_mensaje_unificado
            # ============================================================
            def procesar_mensaje_unificado(from_id, message_text, platform, message_id=None):
                """Lógica centralizada para procesar un mensaje de cualquier plataforma"""
                if not from_id or not message_text:
                    return False
                
                # ✅ PASO 1: Guardar el platform en el estado del usuario
                from database import (
                    db_session,
                    obtener_estado_usuario, 
                    actualizar_estado_usuario,
                    upsert_persona,
                    crear_conversacion,
                    guardar_mensaje,
                    vincular_persona_a_conversacion_y_leads,
                )

                # Reutilizar una sola conexión DB para todo el procesamiento de entrada
                with db_session() as req_conn:
                    conversacion_id = crear_conversacion(from_id, persona_id=None, plataforma=platform, conn=req_conn)
                    if conversacion_id and message_text:
                        guardar_mensaje(conversacion_id, 'in', message_text, 'texto', conn=req_conn)

                    # Obtener estado del usuario
                    estado_usuario = obtener_estado_usuario(from_id, conn=req_conn)

                    # Guardar platform si es diferente
                    if estado_usuario.get('platform') != platform:
                        estado_usuario['platform'] = platform
                        actualizar_estado_usuario(from_id, estado_usuario, conn=req_conn)
                        log(f"📱 Platform guardado en DB para {from_id}: {platform}")

                    # ✅ FIX: Si el bot ya capturó el nombre, hacer upsert y vincular
                    nombre_cliente = estado_usuario.get('nombre_cliente')
                    if 'data' not in estado_usuario or not isinstance(estado_usuario['data'], dict):
                        estado_usuario['data'] = {}

                    # ============================================================
                    # FIX: Para IG/FB, garantizar persona_id desde el 1er mensaje
                    # ============================================================
                    if platform in ('instagram', 'messenger', 'facebook'):
                        if not estado_usuario['data'].get('persona_id'):
                            nombre_para_persona = nombre_cliente
                            if (not nombre_para_persona 
                                or nombre_para_persona.lower().strip() in ('ninguno', '')):
                                sufijo = str(from_id)[-6:] if from_id else 'unknown'
                                nombre_para_persona = f"Usuario {platform.capitalize()} #{sufijo}"

                            persona_id = upsert_persona(nombre_para_persona, from_id, platform, conn=req_conn)
                            if persona_id:
                                vincular_persona_a_conversacion_y_leads(conversacion_id, persona_id, from_id, conn=req_conn)
                                estado_usuario['data']['_persona_creada'] = True
                                estado_usuario['data']['persona_id'] = persona_id
                                actualizar_estado_usuario(from_id, estado_usuario, conn=req_conn)
                                log(f"✅ Persona {persona_id} creada/vinculada para {platform}:{from_id} (nombre='{nombre_para_persona}')")
                            else:
                                log(f"❌ upsert_persona FALLÓ para {platform}:{from_id} — persona_id NO seteado", "WARNING")

                    # WhatsApp: comportamiento original
                    elif (nombre_cliente 
                        and nombre_cliente.lower().strip() not in ('ninguno', '')
                        and not estado_usuario['data'].get('_persona_creada')):
                        
                        persona_id = upsert_persona(nombre_cliente, from_id, platform, conn=req_conn)
                        if persona_id:
                            vincular_persona_a_conversacion_y_leads(conversacion_id, persona_id, from_id, conn=req_conn)
                            estado_usuario['data']['_persona_creada'] = True
                            estado_usuario['data']['persona_id'] = persona_id
                            actualizar_estado_usuario(from_id, estado_usuario, conn=req_conn)
                            log(f"✅ Persona {persona_id} vinculada a conv {conversacion_id} (origen={platform})")
                
                # ============================================================
                # A PARTIR DE ACÁ: código para TODAS las plataformas
                # (normalización, bot, dispatch)
                # ============================================================
                processed_text = message_text.strip().lower()
                emoji_digit_map = {
                    "0️⃣": "0", "1️⃣": "1", "2️⃣": "2", "3️⃣": "3", "4️⃣": "4",
                    "5️⃣": "5", "6️⃣": "6", "7️⃣": "7", "8️⃣": "8", "9️⃣": "9", "🔟": "10"
                }
                processed_text = emoji_digit_map.get(processed_text, processed_text)
                
                boton_a_numero = {
                    "opcion_1": "1", "opcion_2": "2", "opcion_3": "3", "opcion_4": "4",
                    "opcion_5": "5", "opcion_6": "6", "opcion_7": "7", "opcion_tasacion": "10",
                    "opcion_salir": "s", "volver_menu": "9", "salir_chat": "0",
                    "venta": "1", "alquiler": "2", "comprar": "1", "asesor": "5",
                    "c_menu": "m", "c_salir": "s",
                    "7": "7", "opcion_7": "7"
                }
                
                if processed_text in boton_a_numero:
                    message_text = boton_a_numero[processed_text]
                else:
                    texto_normalizado = processed_text.replace('🏠', '').replace('🔑', '').replace('🏢', '').replace('📋', '').replace('❓', '').replace('👤', '').replace('🌐', '').replace('📈', '').strip()
                    message_text = boton_a_numero.get(texto_normalizado, message_text.strip())
                
                log(f"👤 [{platform}] Usuario: {from_id}, Input: '{message_text}'")
                
                # Obtener respuesta del bot según TIPO_MENU
                if TIPO_MENU == 1:
                    from campana_handlers import get_bot_response_campana
                    response_text = get_bot_response_campana(message_text, from_id)
                else:
                    response_text = get_bot_response(message_text, from_id)
                    
                # Registrar IG/FB en dante.consultas_chat
                if platform in ('instagram', 'messenger', 'facebook'):
                    pid = estado_usuario.get('data', {}).get('persona_id')
                    _registrar_consulta_chat_crm(pid, message_text, response_text, platform)
                
                # Despacho de respuesta
                base_url = request.host_url.rstrip('/')
                
                def dispatch_single(resp):
                    if not resp:
                        return
                    
                    if resp == "WELCOME_FLOW_TRIGGER":
                        if platform == "whatsapp":
                            from whatsapp_api import send_welcome_flow
                            return send_welcome_flow(from_id)
                        else:
                            resp = "🏠🗝️ *DANTE PROPIEDADES*\n\n¡Hola! Soy el asistente inmobiliario de Dante Propiedades.\n*¿Cómo podemos ayudarte hoy?*\n\n👉 Envía '1' para ver Inmuebles\n👉 Envía '2' para Tasación Virtual\n👉 Envía '3' para Mis Citas\n👉 Envía '4' para Hablar con un asesor\n👉 Envía '5' para Visitar nuestra web"
                    
                    elif isinstance(resp, str) and resp.startswith("OFFER_MEETING_TRIGGER|"):
                        prop_titulo = resp.split("|")[1]
                        text_body = f"✅ *¡Perfecto!*\n\nHemos registrado tu interés en:\n🏠 *{prop_titulo}*\n\n📅 *¿Te gustaría agendar una cita para visitar la propiedad?*"
                        botones = [
                            {"id": "agendar", "title": "📅 SÍ, AGENDAR CITA"},
                            {"id": "solo info", "title": "📋 Solo información"},
                            {"id": "ofertar", "title": "💰 Quiero ofertar"}
                        ]
                        from whatsapp_api import send_whatsapp_interactive_buttons
                        return send_whatsapp_interactive_buttons(from_id, text_body, botones)
                    
                    elif isinstance(resp, str) and resp.startswith("PHOTOS_TRIGGER|"):
                        prop_id = resp.split("|")[1]
                        clean_base_url = base_url
                        if "onrender.com" in clean_base_url and not clean_base_url.startswith("https"):
                            clean_base_url = clean_base_url.replace("http://", "https://")
                        
                        log(f"🚀 Iniciando hilo de fotos para propiedad {prop_id}")
                        from whatsapp_api import send_photos_async, send_whatsapp_message
                        thread = threading.Thread(target=send_photos_async, args=(from_id, prop_id, clean_base_url))
                        thread.start()
                        
                        confirmacion = "📸 *Enviando fotos...* Esto puede tardar unos segundos.\n\nEnvía 'Hola' para volver al menú."
                        return send_whatsapp_message(from_id, confirmacion)
                    
                    from whatsapp_api import send_message
                    return send_message(from_id, resp, platform=platform)
                
                if isinstance(response_text, list):
                    for r in response_text:
                        dispatch_single(r)
                else:
                    dispatch_single(response_text)
                return True
            
            # ============================================================
            # FIN DE LA FUNCIÓN procesar_mensaje_unificado
            # ============================================================
            
            # Contador de mensajes procesados
            mensajes_procesados = 0
            
            for entry in data.get("entry", []):
                # Flujo para Messenger e Instagram (messaging)
                if "messaging" in entry:
                    for messaging_event in entry.get("messaging", []):
                        if "message" in messaging_event:
                            message = messaging_event["message"]
                            sender_id = messaging_event["sender"]["id"]
                            text = message.get("text", "")
                            mid = message.get("mid")
                            
                            if message.get("is_echo"):
                                continue
                            
                            if mid in processed_message_ids:
                                continue
                            processed_message_ids.append(mid)
                            
                            from database import registrar_mensaje_procesado
                            if not registrar_mensaje_procesado(mid):
                                continue
                            
                            if procesar_mensaje_unificado(sender_id, text, platform, mid):
                                mensajes_procesados += 1
                    continue
                
                # Flujo para WhatsApp (changes -> value -> messages)
                for change in entry.get("changes", []):
                    value = change.get("value", {})
                    if "messages" in value:
                        for message in value["messages"]:
                            m_id = message.get("id")
                            
                            if m_id == "ABGGFlA5Fpa":
                                log(f"ℹ️ Test de Meta recibido (ID {m_id}) — ignorado silenciosamente")
                                continue
                            
                            if m_id in processed_message_ids:
                                log(f"ℹ️ Mensaje {m_id} ya procesado (duplicado)", "DEBUG")
                                continue
                            processed_message_ids.append(m_id)
                            
                            from database import registrar_mensaje_procesado
                            if not registrar_mensaje_procesado(m_id):
                                log(f"⚠️ Mensaje {m_id} IGNORADO por registrar_mensaje_procesado=False", "WARNING")
                                continue
                            
                            from_num = message.get("from")
                            m_text = ""
                            
                            if message.get("type") == "text":
                                m_text = message.get("text", {}).get("body", "")
                            elif message.get("type") == "interactive":
                                interactive = message.get("interactive", {})
                                int_type = interactive.get("type")
                                if int_type == "button_reply":
                                    m_text = interactive.get("button_reply", {}).get("id", "")
                                elif int_type == "list_reply":
                                    m_text = interactive.get("list_reply", {}).get("id", "")
                                elif int_type == "nfm_reply":
                                    m_text = "FLOW_RESPONSE_TRIGGER"
                                    flow_response = interactive.get("nfm_reply", {}).get("response_json")
                                    if flow_response:
                                        try:
                                            from database import obtener_estado_usuario, actualizar_estado_usuario
                                            est = obtener_estado_usuario(from_num)
                                            est['last_flow_response'] = json.loads(flow_response)
                                            actualizar_estado_usuario(from_num, est)
                                            log(f"📥 Respuesta de Meta Flow recibida y guardada para {from_num}")
                                        except Exception as fe:
                                            log(f"⚠️ Error parseando Flow response: {fe}")
                            
                            if procesar_mensaje_unificado(from_num, m_text, "whatsapp", m_id):
                                mensajes_procesados += 1
                    
                    elif "statuses" in value:
                        for status in value["statuses"]:
                            log(f"📊 Estado: {status.get('status')} - ID: {status.get('id')}")
            
            return jsonify({"status": "processed", "count": mensajes_procesados}), 200
        
        except Exception as e:
            import traceback
            log(f"❌ Error procesando webhook: {str(e)}")
            log(f"❌ Traceback: {traceback.format_exc()}")
            return jsonify({"status": "error", "error": str(e)}), 500


# ========== GESTIÓN DE CITAS ==========

def manejar_confirmacion_recordatorio(text, estado_usuario, user_id):
    """Maneja la respuesta del usuario al recordatorio de cita"""
    text = text.strip()
    
    # Intentar extraer ID de la cita del mensaje
    import re
    match = re.search(r'(CONFIRMAR|CANCELAR|REPROGRAMAR)[-\s]*(\d+)', text.upper())
    
    if match:
        comando = match.group(1)
        cita_id = int(match.group(2))
        log(f"🔍 Respuesta con ID específico: {comando} para cita {cita_id}")
        cita = buscar_cita_por_id(cita_id)
    else:
        # Tipeo simple: CONFIRMAR, CANCELAR, REPROGRAMAR
        text_upper = text.upper()
        if text_upper in ["CONFIRMAR", "CANCELAR", "REPROGRAMAR"]:
            comando = text_upper
            # Prioridad: usar el ID guardado en DATA al enviar el recordatorio
            data_obj = estado_usuario.get('data', {})
            if isinstance(data_obj, str):
                try: data_obj = json.loads(data_obj)
                except: data_obj = {}
                
            cita_id = data_obj.get('ultimo_recordatorio_cita_id')
            if cita_id:
                log(f"🔍 Tipeo simple '{comando}', usando ID del estado guardado: {cita_id}")
                cita = buscar_cita_por_id(cita_id)
            else:
                log(f"⚠️ Tipeo simple '{comando}' sin ID en data, buscando cita activa...")
                cita = buscar_cita_activa_usuario(user_id)
        else:
            # Fallback total: palabras clave sueltas
            log("⚠️ Respuesta no estructurada, buscando cita activa por keywords...")
            cita = buscar_cita_activa_usuario(user_id)
            if cita:
                if any(word in text.lower() for word in ["confirm", "si", "sí", "voy", "dale", "ok"]):
                    comando = "CONFIRMAR"
                elif any(word in text.lower() for word in ["cancel", "no voy", "baja"]):
                    comando = "CANCELAR"
                elif any(word in text.lower() for word in ["reprogramar", "cambiar", "otro dia"]):
                    comando = "REPROGRAMAR"
                else:
                    comando = "DESCONOCIDO"
            else:
                comando = "DESCONOCIDO"
    
    if cita:
        cita_id = cita['id']
    
    if not cita:
        estado_usuario['paso'] = 'menu_principal'
        actualizar_estado_usuario(user_id, estado_usuario)
        return "No encontré una cita pendiente para vos. ¿En qué puedo ayudarte? Envía 'Hola' para ver el menú."

    # Procesar según el comando
    if comando == "CONFIRMAR":
        actualizar_cita_db(cita_id, nuevo_estado='confirmada', nuevas_notas="Usuario confirmó la visita")
        estado_usuario['paso'] = 'menu_principal'
        actualizar_estado_usuario(user_id, estado_usuario)
        
        notificar_agente(f"✅ *CITA CONFIRMADA*\n👤 {cita['nombre']}\n📅 {cita['fecha']} {cita['hora']}")
        
        return f"✅ ¡Muchas gracias, *{cita['nombre']}*! Hemos registrado tu confirmación. Nos vemos el {datetime.strptime(cita['fecha'], '%Y-%m-%d').strftime('%d/%m')} a las {cita['hora']} hs. 👋"

    elif comando == "CANCELAR":
        actualizar_cita_db(cita_id, nuevo_estado='cancelada', nuevas_notas="Usuario canceló la visita")
        estado_usuario['paso'] = 'menu_principal'
        actualizar_estado_usuario(user_id, estado_usuario)
        
        notificar_agente(f"❌ *CITA CANCELADA*\n👤 {cita['nombre']}\n📅 {cita['fecha']} {cita['hora']}")
        
        return "Entiendo. Hemos cancelado la visita. Si en otro momento deseas agendar nuevamente, no dudes en avisarnos. ¡Que tengas un buen día! 🏠"

    elif comando == "REPROGRAMAR":
        estado_usuario['paso'] = 'solicitar_fecha_cita'
        estado_usuario['cita_reprogramando_id'] = cita_id  # Guardar qué cita se reprograma
        props = cargar_propiedades_cached()
        for i, p in enumerate(props, 1):
            if p.get('id_temporal') == cita['propiedad_id']:
                estado_usuario['ultimo_indice_preguntado'] = i
                estado_usuario['propiedades_filtradas'] = props
                break
        
        actualizar_cita_db(cita_id, nuevas_notas=f"Usuario solicitó reprogramar")
        actualizar_estado_usuario(user_id, estado_usuario)
        
        notificar_agente(f"🔄 *SOLICITUD DE REPROGRAMACIÓN*\n👤 {cita['nombre']}\n📅 Original: {cita['fecha']} {cita['hora']}")
        
        return "No hay problema, podemos reprogramarla. 😊 ¿Para qué día y horario te quedaría mejor? (ej: 'El jueves a las 11')"

    else:
        return "Por favor, respondé con *CONFIRMAR*, *CANCELAR* o *REPROGRAMAR* para gestionar tu cita."








# ========== RUTAS API ==========

@app.route("/api/enviar-recordatorios-manual", methods=["POST"])
def enviar_recordatorios_manual():
    """Endpoint para activar manualmente el envío de recordatorios"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        # Ejecutar script de recordatorios en segundo plano para evitar timeout
        import subprocess
        subprocess.Popen(['python', 'recordatorio_citas.py'])
        
        return jsonify({
            "status": "success",
            "message": "Proceso de recordatorios iniciado en segundo plano."
        })
        
    except Exception as e:
        log(f"❌ Error: {e}")
        return jsonify({"error": str(e)}), 500
    
    
def actualizar_ids_json():  # ← ELIMINADO 'async'
    """Actualiza el archivo JSON con los IDs reales de PostgreSQL"""
    try:
        conn = get_db_connection()
        if not conn:
            log("⚠️ No se pudo conectar a PostgreSQL")
            return
            
        cursor = conn.cursor()
        
        # Obtener todas las citas de PostgreSQL
        cursor.execute("SELECT id, telefono, fecha_cita, hora_cita FROM crm.citas")
        citas_db = cursor.fetchall()
        
        # Cargar JSON actual
        if not os.path.exists('citas.json'):
            log("⚠️ citas.json no encontrado")
            cursor.close()
            conn.close()
            return
            
        with open('citas.json', 'r', encoding='utf-8') as f:
            citas_json = json.load(f)
        
        # Actualizar IDs
        actualizadas = 0
        for cita_json in citas_json:
            for cita_db in citas_db:
                if (cita_json.get('telefono') == cita_db[1] and 
                    cita_json.get('fecha') == cita_db[2].strftime('%Y-%m-%d') and 
                    cita_json.get('hora') == cita_db[3]):
                    cita_json['id'] = f"pg_{cita_db[0]}"
                    actualizadas += 1
                    break
        
        # Guardar JSON actualizado
        with open('citas.json', 'w', encoding='utf-8') as f:
            json.dump(citas_json, f, indent=4, ensure_ascii=False)
            
        cursor.close()
        conn.close()
        log(f"✅ IDs de PostgreSQL actualizados en citas.json ({actualizadas} citas)")
        
    except Exception as e:
        log(f"⚠️ Error actualizando IDs en JSON: {e}")

@app.route("/api/sincronizar/citas", methods=["POST"])
def sincronizar_citas_manual():
    """Sincroniza citas entre JSON y PostgreSQL"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "No se pudo conectar a PostgreSQL"}), 500
        
        cursor = conn.cursor()
        
        # Verificar si existe citas.json
        if not os.path.exists('citas.json'):
            return jsonify({"error": "Archivo citas.json no encontrado"}), 404
            
        with open('citas.json', 'r', encoding='utf-8') as f:
            citas_json = json.load(f)
        
        if not citas_json:
            return jsonify({"message": "No hay citas en JSON", "creadas": 0, "actualizadas": 0})
        
        sincronizadas = 0
        creadas = 0
        errores = []
        
        for cita in citas_json:
            try:
                # Verificar si ya existe
                cursor.execute("""
                    SELECT id FROM crm.citas 
                    WHERE telefono = %s AND fecha_cita = %s AND hora_cita = %s
                """, (
                    cita.get('telefono'), 
                    cita.get('fecha'), 
                    cita.get('hora')
                ))
                
                if not cursor.fetchone():
                    # Insertar nueva
                    cursor.execute("""
                        INSERT INTO crm.citas (
                            nombre, telefono, email, fecha_cita, hora_cita,
                            propiedad_id, estado, notas, fecha_creacion
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        cita.get('nombre', 'Cliente'),
                        cita.get('telefono'),
                        cita.get('email', ''),
                        cita.get('fecha'),
                        cita.get('hora'),
                        cita.get('propiedad_id', ''),
                        cita.get('estado', 'pendiente'),
                        cita.get('notas', ''),
                        cita.get('creacion', datetime.now().isoformat())
                    ))
                    creadas += 1
                else:
                    # Actualizar existente
                    cursor.execute("""
                        UPDATE crm.citas SET 
                            estado = %s, 
                            notas = %s,
                            email = %s
                        WHERE telefono = %s AND fecha_cita = %s AND hora_cita = %s
                    """, (
                        cita.get('estado', 'pendiente'),
                        cita.get('notas', ''),
                        cita.get('email', ''),
                        cita.get('telefono'),
                        cita.get('fecha'),
                        cita.get('hora')
                    ))
                    sincronizadas += 1
                    
            except Exception as e:
                errores.append(f"Error con cita {cita.get('id', 'desconocida')}: {str(e)}")
                continue
        
        conn.commit()
        cursor.close()
        conn.close()
        
        return jsonify({
            "status": "success",
            "message": "Sincronización completada",
            "creadas": creadas,
            "actualizadas": sincronizadas,
            "errores": errores if errores else None
        })
        
    except Exception as e:
        log(f"❌ Error en sincronización: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500
    

@app.route("/api/citas/<int:cita_id>", methods=["DELETE"])
def eliminar_cita(cita_id):
    """Elimina una cita permanentemente"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Error conectando a la base de datos"}), 500
        
        cursor = conn.cursor()
        
        cursor.execute("DELETE FROM crm.citas WHERE id = %s RETURNING id", (cita_id,))
        deleted = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()
        
        if not deleted:
            return jsonify({"error": "Cita no encontrada"}), 404
        
        # También eliminar de JSON
        try:
            if os.path.exists('citas.json'):
                with open('citas.json', 'r', encoding='utf-8') as f:
                    citas_json = json.load(f)
                
                citas_json = [c for c in citas_json 
                             if c.get('id') != cita_id 
                             and c.get('id') != f"cita_{cita_id:04d}"
                             and c.get('id') != f"pg_{cita_id}"]
                
                with open('citas.json', 'w', encoding='utf-8') as f:
                    json.dump(citas_json, f, indent=4, ensure_ascii=False)
        except Exception as json_e:
            log(f"⚠️ Error eliminando de JSON: {json_e}")
        
        log(f"✅ Cita {cita_id} eliminada")
        return jsonify({"status": "success", "message": "Cita eliminada"})
        
    except Exception as e:
        log(f"❌ Error eliminando cita {cita_id}: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500



@app.route("/api/citas/<int:cita_id>", methods=["GET"])
def obtener_cita_por_id(cita_id):
    """Obtiene los datos de una cita específica por su ID"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Error conectando a la base de datos"}), 500
        
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT 
                id, nombre, telefono, email, fecha_cita, hora_cita,
                propiedad_id, estado, notas
            FROM crm.citas 
            WHERE id = %s
        """, (cita_id,))
        
        cita = cursor.fetchone()
        cursor.close()
        conn.close()
        
        if not cita:
            return jsonify({"error": "Cita no encontrada"}), 404
        
        # Formatear respuesta
        return jsonify({
            "id": cita[0],
            "nombre": cita[1],
            "telefono": cita[2],
            "email": cita[3] or "",
            "fecha": cita[4].strftime('%Y-%m-%d') if cita[4] else None,
            "hora": cita[5],
            "propiedad_id": cita[6] or "",
            "estado": cita[7] or "pendiente",
            "notas": cita[8] or ""
        })
        
    except Exception as e:
        log(f"❌ Error obteniendo cita {cita_id}: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route("/api/citas/<int:cita_id>", methods=["PUT"])
def actualizar_cita(cita_id):
    """Actualiza los datos de una cita"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    data = request.json
    if not data:
        return jsonify({"error": "No data provided"}), 400
    
    log(f"📝 Solicitud de edición para cita {cita_id}")
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Error conectando a la base de datos"}), 500
        
        cursor = conn.cursor()
        
        # Validar fecha para evitar errores de tipo DATE en PG
        fecha_valida = data.get('fecha')
        if not fecha_valida or fecha_valida == "" or fecha_valida == "null":
            fecha_valida = None

        cursor.execute("""
            UPDATE crm.citas 
            SET nombre = %s, email = %s, fecha_cita = %s, 
                hora_cita = %s, notas = %s, estado = %s,
                propiedad_id = %s
            WHERE id = %s
        """, (
            data.get('nombre'),
            data.get('email'),
            fecha_valida,
            data.get('hora'),
            data.get('notas'),
            data.get('estado', 'pendiente'),
            data.get('propiedad_id'),
            cita_id
        ))
        
        filas = cursor.rowcount
        conn.commit()
        cursor.close()
        conn.close()
        
        if filas == 0:
            return jsonify({"error": "Cita no encontrada"}), 404
            
        log(f"✅ Cita {cita_id} actualizada correctamente")
        return jsonify({"status": "success", "message": "Cita actualizada"})
        
    except Exception as e:
        import traceback
        error_msg = str(e)
        log(f"❌ Error actualizando cita {cita_id}: {error_msg}", "ERROR")
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": error_msg, "traceback": traceback.format_exc()}), 500


@app.route("/api/citas/<int:cita_id>/estado", methods=["PUT"])
def cambiar_estado_cita(cita_id):
    """Cambia el estado de una cita (pendiente, confirmada, cancelada, completada)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    nuevo_estado = request.args.get('estado')
    if not nuevo_estado or nuevo_estado not in ['pendiente', 'confirmada', 'completada', 'cancelada']:
        return jsonify({"error": "Estado inválido"}), 400
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "Error conectando a la base de datos"}), 500
        
        cursor = conn.cursor()
        
        cursor.execute("""
            UPDATE crm.citas 
            SET estado = %s
            WHERE id = %s
            RETURNING id, nombre, estado
        """, (nuevo_estado, cita_id))
        
        updated = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()
        
        if not updated:
            return jsonify({"error": "Cita no encontrada"}), 404
        
        # También actualizar en JSON si existe
        try:
            if os.path.exists('citas.json'):
                with open('citas.json', 'r', encoding='utf-8') as f:
                    citas_json = json.load(f)
                
                for c in citas_json:
                    if c.get('id') == cita_id or c.get('id') == f"cita_{cita_id:04d}" or c.get('id') == f"pg_{cita_id}":
                        c['estado'] = nuevo_estado
                        c['ultima_actualizacion'] = datetime.now().isoformat()
                        break
                
                with open('citas.json', 'w', encoding='utf-8') as f:
                    json.dump(citas_json, f, indent=4, ensure_ascii=False)
        except Exception as json_e:
            log(f"⚠️ Error actualizando JSON: {json_e}")
        
        log(f"✅ Estado de cita {cita_id} cambiado a {nuevo_estado}")
        
        return jsonify({
            "status": "success",
            "message": f"Estado cambiado a {nuevo_estado}",
            "cita": {
                "id": updated[0],
                "nombre": updated[1],
                "estado": updated[2]
            }
        })
        
    except Exception as e:
        log(f"❌ Error cambiando estado de cita {cita_id}: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/run-daily-tasks', methods=['POST'])
def run_daily_tasks():
    """Ejecutar las tareas diarias manualmente"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        import subprocess
        log("👨‍💻 Administrador inició ejecución manual de tareas diarias")
        
        if os.name == 'nt':
            subprocess.Popen(['python', 'cron_diario.py'], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            subprocess.Popen(['python', 'cron_diario.py'], preexec_fn=os.setpgrp)
            
        return jsonify({
            "status": "success", 
            "message": "Las tareas diarias (recordatorios y seguimientos) han comenzado a ejecutarse en segundo plano."
        })
    except Exception as e:
        log(f"Error ejecutando tareas diarias: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route('/api/admin/sync-calendar-all', methods=['POST'])
def sync_calendar_all():
    """Ejecutar la sincronización masiva de citas con Google Calendar"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    try:
        import subprocess
        import sys

        # Directorio del propio archivo (donde vive sincronizar_calendar.py)
        base_dir = os.path.dirname(os.path.abspath(__file__))
        script_path = os.path.join(base_dir, 'sincronizar_calendar.py')

        if not os.path.exists(script_path):
            log(f"❌ No se encontró {script_path}", "ERROR")
            return jsonify({"error": f"Script no encontrado en {script_path}"}), 500

        log("👨‍💻 Administrador inició sincronización masiva con Google Calendar")

        # Heredamos stdout/stderr del padre para que los print() del script
        # aparezcan en los logs de Render.
        # NO usar stdout=PIPE porque nadie lee el pipe y los logs se pierden.
        subprocess.Popen(
            [sys.executable, script_path],
            cwd=base_dir,
            # stdout/stderr por defecto → heredan del padre
            # Sin preexec_fn → los FDs se heredan correctamente en Linux
        )

        return jsonify({
            "status": "success",
            "message": "La sincronización masiva con Google Calendar ha comenzado en segundo plano."
        })

    except Exception as e:
        log(f"Error ejecutando sincronización de calendario: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route("/admin")
def admin_panel():
    """Sirve el panel de administración con mejor manejo de errores"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return "⚠️ Acceso No Autorizado. Por favor usa el enlace seguro.", 403
    
    # Intentar diferentes rutas posibles
    possible_paths = [
        'admin.html',
        './admin.html',
        '/opt/render/project/src/admin.html',
        os.path.join(os.getcwd(), 'admin.html')
    ]
    
    for path in possible_paths:
        if os.path.exists(path):
            try:
                return send_file(path)
            except Exception as e:
                log(f"❌ Error enviando archivo {path}: {e}")
                continue
    
    # Si no se encuentra, mostrar información de debug
    import glob
    all_html = glob.glob('*.html')
    
    return jsonify({
        "error": "Archivo admin.html no encontrado",
        "current_directory": os.getcwd(),
        "files_in_directory": os.listdir('.'),
        "html_files_found": all_html,
        "possible_paths_tried": possible_paths
    }), 404

@app.route("/api/leads", methods=["GET"])
def api_leads():
    """Retorna todos los leads desde PostgreSQL (esquema crm)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            log("❌ No hay conexión a la base de datos", "ERROR")
            return jsonify({"error": "Base de datos no disponible", "leads": []}), 500
        
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT 
                l.id, 
                l.fecha, 
                l.telefono, 
                l.nombre, 
                l.propiedad_id, 
                l.propiedad_titulo, 
                l.accion, 
                l.detalles,
                l.persona_id,
                p.nombre AS persona_nombre
            FROM crm.leads l
            LEFT JOIN core.personas p ON p.id = l.persona_id
            ORDER BY l.fecha DESC
            LIMIT 1000
        """)
        
        leads = cursor.fetchall()
        
        leads_formateados = []
        for lead in leads:
            
            # Prioridad del nombre: persona_nombre (JOIN) > nombre del lead > "Anónimo"
            persona_nombre = lead[9] if len(lead) > 9 else None
            nombre_lead = lead[3]
            if persona_nombre:
                nombre_final = persona_nombre
            elif nombre_lead and not nombre_lead.startswith('Cliente ') and not nombre_lead.startswith('Cliente:'):
                nombre_final = nombre_lead
            else:
                nombre_final = 'Anónimo'

            leads_formateados.append({
                "id": lead[0],
                "timestamp": lead[1].isoformat() if lead[1] else None,
                "user_id": lead[2],
                "nombre": nombre_final,
                "nombre_original": nombre_lead,     # por si querés ver el original
                "persona_id": lead[8] if len(lead) > 8 else None,
                "persona_nombre": persona_nombre,   # el nombre desde core.personas
                "propiedad_id": lead[4],
                "propiedad_titulo": lead[5],
                "accion": lead[6],
                "detalle": lead[7]
            })
        
        cursor.close()
        conn.close()
        
        return jsonify({"leads": leads_formateados})
        
    except Exception as e:
        log(f"❌ Error en api_leads: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "leads": []}), 500

@app.route('/api/leads/<string:lead_id>', methods=['DELETE'])
def eliminar_lead(lead_id):
    """Eliminar un lead"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        # Manejar prefijo pg_
        if lead_id.startswith('pg_'):
            internal_id = lead_id[3:]
        else:
            internal_id = lead_id

        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "No db connection"}), 500
            
        cursor = conn.cursor()
        cursor.execute("DELETE FROM crm.leads WHERE id = %s", (internal_id,))
        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({"status": "success", "message": f"Lead #{lead_id} eliminado"})
    except Exception as e:
        log(f"Error eliminando lead: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500

@app.route('/api/leads/<string:lead_id>', methods=['PUT'])
def actualizar_lead(lead_id):
    """Actualizar datos de un lead"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        # Manejar prefijo pg_
        if lead_id.startswith('pg_'):
            internal_id = lead_id[3:]
        else:
            internal_id = lead_id

        data = request.json
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "No db connection"}), 500
            
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE crm.leads 
            SET nombre = %s, detalles = %s
            WHERE id = %s
        """, (data.get('nombre'), data.get('detalles'), internal_id))
        conn.commit()
        cursor.close()
        conn.close()
        return jsonify({"status": "success", "message": f"Lead #{lead_id} actualizado"})
    except Exception as e:
        log(f"Error actualizando lead: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500





# ========== RUTAS DE PRUEBA ==========
@app.route("/test", methods=["GET"])
def test_send():
    """Endpoint de prueba manual"""
    test_number = "5491151511579"
    test_message = "✅ ¡Hola! Este es un mensaje de prueba desde el bot inmobiliario."
    
    result = send_whatsapp_message(test_number, test_message)
    
    return jsonify({
        "test": "completed",
        "timestamp": datetime.now().isoformat(),
        "number": test_number,
        "message": test_message,
        "result": result
    })

@app.route("/test-propiedades", methods=["GET"])
def test_propiedades():
    """Prueba la carga de propiedades"""
    propiedades = cargar_propiedades_cached()
    
    venta_count = len([p for p in propiedades if p.get('operacion') == 'venta'])
    alquiler_count = len([p for p in propiedades if p.get('operacion') == 'alquiler'])
    
    return jsonify({
        "test": "propiedades_loaded",
        "total_propiedades": len(propiedades),
        "venta_count": venta_count,
        "alquiler_count": alquiler_count,
        "archivo": PROPIEDADES_FILE,
        "timestamp": datetime.now().isoformat()
    })

@app.route("/health", methods=["GET"])
def health_check():
    """Endpoint de salud"""
    token_valid, _ = check_token_validity()
    propiedades = cargar_propiedades_cached()
    
    return jsonify({
        "status": "healthy" if token_valid else "unhealthy_token",
        "service": "whatsapp-bot-inmobiliario",
        "version": "2.2",
        "timestamp": datetime.now().isoformat(),
        "token_valid": token_valid,
        "propiedades_cargadas": len(propiedades),
        "venta_count": len([p for p in propiedades if p.get('operacion') == 'venta']),
        "alquiler_count": len([p for p in propiedades if p.get('operacion') == 'alquiler'])
    })


# ========== RUTAS DE API PARA ADMIN ==========
@app.route('/api/barrios-disponibles', methods=['GET'])
def get_barrios_disponibles():
    """Devuelve la lista de barrios válidos para el selector de scraping"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        from logic.constants import BARRIOS_DISPLAY
        
        barrios = [
            {"valor": k, "display": v}
            for k, v in BARRIOS_DISPLAY.items()
        ]
        # Ordenar alfabéticamente por display
        barrios.sort(key=lambda x: x['display'])
        
        return jsonify({
            "success": True,
            "barrios": barrios,
            "total": len(barrios)
        })
    except Exception as e:
        log(f"❌ Error en /api/barrios-disponibles: {e}", "ERROR")
        return jsonify({"success": False, "error": str(e), "barrios": []}), 500



@app.route('/api/barrios', methods=['GET'])
def obtener_barrios():
    """Obtener datos de barrios desde core.barrios_datos (fallback: entorno.json / GASTRONOMY_DATA)."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    try:
        from database import obtener_barrios_datos
        barrios_list = []
        fuente = 'postgresql'

        rows = obtener_barrios_datos('entorno')
        if rows:
            for barrio_key, _clave, payload, updated_at in rows:
                datos = payload if isinstance(payload, dict) else {}
                barrios_list.append({
                    "nombre": barrio_key,
                    "display": datos.get("nombre") or barrio_key.title(),
                    "fecha_actualizacion": updated_at.isoformat() if updated_at else datos.get("fecha_actualizacion"),
                    "actualizado_por": "ia" if datos.get("generado_por_ia") else "admin",
                    "datos": datos
                })
        else:
            entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
            if os.path.exists(entorno_path):
                fuente = 'entorno.json'
                with open(entorno_path, 'r', encoding='utf-8') as f:
                    entorno = json.load(f)
                for barrio_key, datos in entorno.items():
                    if isinstance(datos, dict):
                        barrios_list.append({
                            "nombre": barrio_key,
                            "display": datos.get("nombre") or barrio_key.title(),
                            "fecha_actualizacion": datos.get("fecha_actualizacion"),
                            "actualizado_por": "ia" if datos.get("generado_por_ia") else "admin",
                            "datos": datos
                        })
            else:
                fuente = 'memoria'
                barrios = {}
                for barrio, data in GASTRONOMY_DATA.items():
                    barrios.setdefault(barrio, {})['gastronomy'] = data
                for barrio, data in FINANCIAL_DATA.items():
                    barrios.setdefault(barrio, {})['financial'] = data
                for barrio, data in barrios.items():
                    barrios_list.append({
                        "nombre": barrio,
                        "display": barrio.title(),
                        "fecha_actualizacion": None,
                        "actualizado_por": "sistema",
                        "datos": data
                    })

        barrios_list.sort(key=lambda b: b['nombre'])
        return jsonify({
            "success": True,
            "fuente": fuente,
            "barrios": barrios_list,
            "total": len(barrios_list),
            "timestamp": datetime.now().isoformat()
        })
    except Exception as e:
        logger.error(f"Error obteniendo barrios: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/barrios', methods=['POST'])
def crear_barrio():
    """Crea o actualiza un barrio en core.barrios_datos (tipo_dato='entorno')."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import asegurar_tabla_barrios_datos, upsert_barrio_dato
        data = request.json or {}
        nombre = str(data.get('nombre') or '').strip().lower()
        if not nombre:
            return jsonify({"success": False, "error": "El nombre del barrio es obligatorio"}), 400
        if data.get('generar_ia'):
            ia_payload, ia_err = _generar_entorno_barrio_ia(nombre)
            if ia_err or not ia_payload:
                return jsonify({"success": False, "error": ia_err or "No se pudo generar el barrio con IA"}), 502
            payload = ia_payload
        else:
            payload = data.get('datos') if isinstance(data.get('datos'), dict) else (data.get('data') if isinstance(data.get('data'), dict) else dict(data))
            payload.setdefault('nombre', data.get('nombre') or nombre.title())
            payload['fecha_actualizacion'] = datetime.now().strftime('%Y-%m-%d')
        asegurar_tabla_barrios_datos()
        ok = upsert_barrio_dato(nombre, 'entorno', 'general', payload)
        if not ok:
            return jsonify({"success": False, "error": "No se pudo guardar en PostgreSQL"}), 500
        return jsonify({"success": True, "nombre": nombre, "datos": payload}), 201
    except Exception as e:
        logger.error(f"Error creando barrio: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/public/barrios', methods=['GET'])
def api_public_barrios():
    """Endpoint público de solo lectura: lista de barrios con resumen y precios m² desde core.barrios_datos."""
    try:
        from database import obtener_barrios_datos
        rows_entorno = obtener_barrios_datos('entorno') or []
        rows_precios = obtener_barrios_datos('precios') or []

        precios_map = {}
        for barrio_key, clave, payload, _upd in rows_precios:
            precios_map.setdefault(barrio_key, {})[clave] = payload

        barrios = {}
        if rows_entorno:
            for barrio_key, _clave, payload, updated_at in rows_entorno:
                datos = payload if isinstance(payload, dict) else {}
                barrios[barrio_key] = {
                    "nombre": datos.get("nombre") or barrio_key.title(),
                    "descripcion_general": datos.get("descripcion_general") or datos.get("resumen_general") or "",
                    "puntuacion_general": datos.get("puntuacion_general"),
                    "fecha_actualizacion": updated_at.isoformat() if updated_at else datos.get("fecha_actualizacion"),
                    "precios": precios_map.get(barrio_key, {})
                }
        else:
            entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
            if os.path.exists(entorno_path):
                with open(entorno_path, 'r', encoding='utf-8') as f:
                    entorno = json.load(f)
                for barrio_key, datos in entorno.items():
                    if isinstance(datos, dict):
                        barrios[barrio_key] = {
                            "nombre": datos.get("nombre") or barrio_key.title(),
                            "descripcion_general": datos.get("descripcion_general") or "",
                            "puntuacion_general": datos.get("puntuacion_general"),
                            "fecha_actualizacion": datos.get("fecha_actualizacion"),
                            "precios": precios_map.get(barrio_key, {})
                        }

        resp = jsonify({
            "success": True,
            "total": len(barrios),
            "barrios": barrios
        })
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp
    except Exception as e:
        logger.error(f"Error en /api/public/barrios: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/public/barrios/<string:nombre>', methods=['GET'])
def api_public_barrio_detalle(nombre):
    """Endpoint público de solo lectura: entorno + precios m² de un barrio para dantepropiedades.com.ar."""
    try:
        from database import obtener_barrios_datos
        nombre_norm = nombre.strip().lower()
        rows_entorno = obtener_barrios_datos('entorno', barrio=nombre_norm, clave='general')
        rows_precios = obtener_barrios_datos('precios', barrio=nombre_norm) or []

        entorno = None
        fecha_upd = None
        if rows_entorno:
            _b, _c, payload, updated_at = rows_entorno[0]
            entorno = payload if isinstance(payload, dict) else {}
            fecha_upd = updated_at.isoformat() if updated_at else entorno.get("fecha_actualizacion")
        else:
            entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
            if os.path.exists(entorno_path):
                with open(entorno_path, 'r', encoding='utf-8') as f:
                    data_entorno = json.load(f)
                if nombre_norm in data_entorno:
                    entorno = data_entorno[nombre_norm]
                    fecha_upd = entorno.get("fecha_actualizacion")

        precios = {clave: payload for _b, clave, payload, _upd in rows_precios if isinstance(payload, dict)}

        if not entorno and not precios:
            resp = jsonify({"success": False, "error": "Barrio no encontrado"})
            resp.headers['Access-Control-Allow-Origin'] = '*'
            return resp, 404

        resp = jsonify({
            "success": True,
            "barrio": nombre_norm,
            "nombre": (entorno or {}).get("nombre") or nombre_norm.title(),
            "fecha_actualizacion": fecha_upd,
            "entorno": entorno or {},
            "precios": precios
        })
        resp.headers['Access-Control-Allow-Origin'] = '*'
        return resp
    except Exception as e:
        logger.error(f"Error en /api/public/barrios/{nombre}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/barrios/generate-json', methods=['GET'])
def generar_entorno_json_endpoint():
    """Exporta entorno.json desde core.barrios_datos (fallback: entorno.json local)."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import obtener_barrios_datos
        rows = obtener_barrios_datos('entorno')
        if rows:
            entorno = {barrio_key: payload for barrio_key, _clave, payload, _upd in rows}
            return jsonify({"success": True, "total": len(entorno), "data": entorno})
        entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
        if os.path.exists(entorno_path):
            with open(entorno_path, 'r', encoding='utf-8') as f:
                entorno = json.load(f)
            return jsonify({"success": True, "total": len(entorno), "data": entorno})
        return jsonify({"success": False, "error": "No hay datos de barrios disponibles"}), 404
    except Exception as e:
        logger.error(f"Error generando entorno.json: {e}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/barrios/<string:nombre>', methods=['GET'])
def obtener_barrio_detalle(nombre):
    """Obtiene los datos de entorno de un barrio específico."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import obtener_barrios_datos
        nombre_norm = nombre.strip().lower()
        rows = obtener_barrios_datos('entorno', barrio=nombre_norm, clave='general')
        if rows:
            b_key, _clave, payload, updated_at = rows[0]
            return jsonify({
                "success": True,
                "nombre": b_key,
                "data": payload,
                "datos": payload,
                "fecha_actualizacion": updated_at.isoformat() if updated_at else None
            })
        entorno_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "entorno.json")
        if os.path.exists(entorno_path):
            with open(entorno_path, 'r', encoding='utf-8') as f:
                entorno = json.load(f)
            if nombre_norm in entorno:
                return jsonify({"success": True, "nombre": nombre_norm, "data": entorno[nombre_norm], "datos": entorno[nombre_norm]})
        return jsonify({"success": False, "error": "Barrio no encontrado"}), 404
    except Exception as e:
        logger.error(f"Error obteniendo barrio {nombre}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/barrios/<string:nombre>', methods=['PUT'])
def actualizar_barrio(nombre):
    """Actualiza los datos de entorno de un barrio en core.barrios_datos."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import asegurar_tabla_barrios_datos, upsert_barrio_dato
        nombre_norm = nombre.strip().lower()
        data = request.json or {}
        payload = data.get('datos') if isinstance(data.get('datos'), dict) else (data.get('data') if isinstance(data.get('data'), dict) else dict(data))
        payload.setdefault('nombre', nombre.title())
        payload['fecha_actualizacion'] = datetime.now().strftime('%Y-%m-%d')
        asegurar_tabla_barrios_datos()
        ok = upsert_barrio_dato(nombre_norm, 'entorno', 'general', payload)
        if not ok:
            return jsonify({"success": False, "error": "No se pudo actualizar en PostgreSQL"}), 500
        return jsonify({"success": True, "nombre": nombre_norm, "data": payload, "datos": payload})
    except Exception as e:
        logger.error(f"Error actualizando barrio {nombre}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/barrios/<string:nombre>', methods=['DELETE'])
def eliminar_barrio(nombre):
    """Elimina un barrio de core.barrios_datos (tipo_dato='entorno')."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import eliminar_barrio_dato
        deleted = eliminar_barrio_dato(nombre.strip().lower(), 'entorno', 'general')
        if not deleted:
            return jsonify({"success": False, "error": "Barrio no encontrado en PostgreSQL"}), 404
        return jsonify({"success": True, "message": f"Barrio '{nombre}' eliminado"})
    except Exception as e:
        logger.error(f"Error eliminando barrio {nombre}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


def _generar_entorno_barrio_ia(nombre_barrio):
    """Genera la ficha de entorno de un barrio usando Gemini REST API con rotación de claves y modelos."""
    barrio_display = nombre_barrio.strip().title()
    prompt = f"""Sos un experto inmobiliario de Buenos Aires y GBA, Argentina.
Generá una ficha de entorno REAL, precisa y específica (no genérica) para el barrio/localidad "{barrio_display}".
Devolvé ÚNICAMENTE un JSON válido (sin markdown, sin ```json, sin explicaciones extra) con exactamente esta estructura:
{{
  "nombre": "{barrio_display}",
  "descripcion_general": "Resumen realista de 2-3 oraciones sobre el barrio.",
  "conclusion": "Conclusión práctica para vivir e invertir.",
  "puntuacion_general": 75,
  "gastronomia": ["item 1", "item 2", "item 3"],
  "servicios_financieros": ["item 1", "item 2", "item 3"],
  "transporte": ["item 1 (líneas reales si aplican)", "item 2", "item 3"],
  "comercio": ["item 1", "item 2", "item 3"],
  "seguridad": ["item 1", "item 2", "item 3"],
  "educacion": ["item 1", "item 2", "item 3"],
  "salud": ["item 1", "item 2", "item 3"],
  "espacios_verdes": ["item 1", "item 2", "item 3"],
  "contaminacion": ["item 1", "item 2", "item 3"],
  "vida_barrio": ["item 1", "item 2", "item 3"]
}}"""

    keys = [k.strip() for k in (GEMINI_KEYS or []) if k and str(k).strip()]
    if not keys:
        return None, "No hay GEMINI_KEY configuradas en Render"

    modelos = []
    for m in ["gemini-3.8-flash", "gemini-3.5-flash-lite", WORKING_MODEL]:
        if m and m not in modelos:
            modelos.append(m)

    errores = []
    raw = None
    for modelo in modelos:
        for idx, api_key in enumerate(keys, start=1):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
                headers = {
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key
                }
                body = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.6,
                        "maxOutputTokens": 2048,
                        "responseMimeType": "application/json"
                    }
                }
                resp = requests.post(url, headers=headers, json=body, timeout=30)
                if resp.status_code != 200:
                    err_txt = resp.text[:200]
                    errores.append(f"{modelo}/key{idx}: HTTP {resp.status_code} {err_txt}")
                    log(f"⚠️ Gemini {modelo} key{idx} HTTP {resp.status_code}: {err_txt}", "WARNING")
                    continue
                data_json = resp.json()
                candidates = data_json.get("candidates") or []
                if not candidates:
                    errores.append(f"{modelo}/key{idx}: sin candidates")
                    continue
                parts = (candidates[0].get("content") or {}).get("parts") or []
                if not parts:
                    errores.append(f"{modelo}/key{idx}: respuesta vacía")
                    continue
                raw = parts[0].get("text", "").strip()
                if raw:
                    log(f"✅ Gemini entorno generado con {modelo} (key{idx}) para {barrio_display}")
                    break
            except Exception as call_err:
                errores.append(f"{modelo}/key{idx}: {call_err}")
                log(f"⚠️ Gemini {modelo} key{idx} excepción: {call_err}", "WARNING")
        if raw:
            break

    if not raw:
        resumen_err = " | ".join(errores[:3]) if errores else "Sin respuesta de Gemini"
        return None, f"Gemini no disponible ({resumen_err})"

    texto = raw.strip()
    if texto.startswith("```"):
        texto = re.sub(r"^```(?:json)?\s*", "", texto)
        texto = re.sub(r"\s*```$", "", texto)
    match = re.search(r"\{[\s\S]*\}", texto)
    if match:
        texto = match.group(0)

    try:
        parsed = json.loads(texto)
    except Exception as parse_err:
        return None, f"La IA no devolvió JSON válido: {parse_err}"

    if not isinstance(parsed, dict) or (not parsed.get('descripcion_general') and not parsed.get('gastronomia') and not parsed.get('transporte')):
        return None, "La IA devolvió una ficha vacía o incompleta"

    parsed['nombre'] = parsed.get('nombre') or barrio_display
    parsed['fecha_actualizacion'] = datetime.now().strftime('%Y-%m-%d')
    parsed['generado_por_ia'] = True
    return parsed, None


@app.route('/api/barrios/<string:nombre>/regenerate', methods=['POST'])
def regenerar_barrio(nombre):
    """Regenera la ficha de entorno de un barrio usando Gemini IA y la persiste en core.barrios_datos."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    try:
        from database import asegurar_tabla_barrios_datos, upsert_barrio_dato
        nombre_norm = nombre.strip().lower()
        payload, err = _generar_entorno_barrio_ia(nombre_norm)
        if err or not payload:
            return jsonify({"success": False, "error": err or "No se pudo regenerar con IA"}), 502

        asegurar_tabla_barrios_datos()
        ok = upsert_barrio_dato(nombre_norm, 'entorno', 'general', payload)
        if not ok:
            return jsonify({"success": False, "error": "La IA respondió pero no se pudo guardar en PostgreSQL"}), 500
        return jsonify({
            "success": True,
            "nombre": nombre_norm,
            "data": payload,
            "datos": payload,
            "message": f"Barrio '{nombre}' regenerado con IA"
        })
    except Exception as e:
        logger.error(f"Error regenerando barrio {nombre}: {e}")
        return jsonify({"success": False, "error": str(e)}), 500


@app.route('/api/market/status', methods=['GET'])
def obtener_market_status():
    """Obtener estado y metadatos del último scraping (DB primero, fallback scraping.json)."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    zona = (request.args.get('zona') or '').strip().lower() or None
    operacion = (request.args.get('operacion') or '').strip().lower()
    tipo = (request.args.get('tipo') or '').strip().lower()
    clave = f"{operacion}_{tipo}" if operacion and tipo else None

    try:
        from database import obtener_barrios_datos
        rows = obtener_barrios_datos('scraping', barrio=zona, clave=clave)
        if rows:
            barrio_key, clave_row, payload, updated_at = rows[0]
            data_block = payload.get('data', {}) if isinstance(payload, dict) else {}
            return jsonify({
                "exists": True,
                "fuente": "postgresql",
                "zone": barrio_key,
                "clave": clave_row,
                "sample_size": data_block.get('sample_size', 0),
                "last_update": updated_at.isoformat() if updated_at else payload.get('scraping_timestamp'),
                "size_kb": round(len(json.dumps(payload)) / 1024, 2)
            })
    except Exception as e:
        logger.error(f"Error obteniendo estado market de DB: {e}")

    file_path = "scraping.json"
    exists = os.path.exists(file_path)
    status = {
        "exists": exists,
        "fuente": "scraping.json",
        "last_update": None,
        "size_kb": 0
    }
    if exists:
        try:
            mtime = os.path.getmtime(file_path)
            status["last_update"] = datetime.fromtimestamp(mtime).isoformat()
            status["size_kb"] = round(os.path.getsize(file_path) / 1024, 2)
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                status['zone'] = data.get('zone', data.get('metadata', {}).get('zone', 'Desconocida'))
                status['sample_size'] = data.get('data', {}).get('sample_size', data.get('metadata', {}).get('sample_size', 0))
        except Exception as e:
            logger.error(f"Error obteniendo estado de market: {e}")
    return jsonify(status)


@app.route('/api/market/stats', methods=['GET'])
def obtener_market_stats():
    """Obtener estadísticas de mercado desde core.barrios_datos (fallback: scraping.json)."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    zona = (request.args.get('zona') or '').strip().lower() or None
    operacion = (request.args.get('operacion') or '').strip().lower()
    tipo = (request.args.get('tipo') or '').strip().lower()
    clave = f"{operacion}_{tipo}" if operacion and tipo else None

    try:
        from database import obtener_barrios_datos
        rows = obtener_barrios_datos('scraping', barrio=zona, clave=clave)
        if rows:
            data = rows[0][2] if isinstance(rows[0][2], dict) else {}
            data['success'] = True
            data['fuente'] = 'postgresql'
            return jsonify(data)
    except Exception as e:
        logger.error(f"Error leyendo market stats de DB: {e}")

    file_path = "scraping.json"
    if not os.path.exists(file_path):
        return jsonify({
            "success": False,
            "error": "No hay datos de mercado disponibles. Ejecuta el scraping primero."
        }), 404

    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            data['success'] = True
            data['fuente'] = 'scraping.json'
        return jsonify(data)
    except Exception as e:
        logger.error(f"Error leyendo datos de mercado: {e}")
        return jsonify({"error": str(e)}), 500





@app.route('/api/market/run-scrape', methods=['GET', 'POST'])
def run_market_scrape_endpoint():
    """Ejecuta el scraper de mercado en segundo plano."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        # Leer parámetros (GET o POST JSON)
        if request.method == 'POST':
            data = request.json or {}
        else:
            data = request.args.to_dict()
        
        zona = data.get('zona', 'palermo').strip().lower()
        operacion = data.get('operacion', 'venta').strip().lower()
        tipo = data.get('tipo', 'departamento').strip().lower()
        
        log(f"🕷️ Iniciando scraping: {zona} | {operacion} | {tipo}")
        
        # Ejecutar el scraper en un hilo separado (para no bloquear)
        import subprocess
        import sys
        
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scrape_market.py")
        output_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scraping.json")
        
        if not os.path.exists(script_path):
            return jsonify({
                "success": False,
                "error": f"Script no encontrado: {script_path}"
            }), 500
        
        # Ejecutar el script
        cmd = [sys.executable, script_path, "--zona", zona, "--operacion", operacion, "--tipo", tipo, "--output", output_path]
        
        log(f"🔧 Ejecutando: {' '.join(cmd)}")
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=280  # 4:40 minutos
        )
        
        if result.returncode == 0:
            log(f"✅ Scraper terminó OK para {zona}")
        else:
            log(f"⚠️ Scraper terminó con código {result.returncode} (puede ser 0 props)", "WARNING")
            if result.stderr:
                log(f"   stderr: {result.stderr[:300]}", "WARNING")
        
        # Leer el scraping.json (exista o no haya encontrado props)
        if not os.path.exists(output_path):
            return jsonify({
                "success": False,
                "error": "El scraping.json no se generó. Revisá los logs."
            }), 500
        
        with open(output_path, 'r', encoding='utf-8') as f:
            scraped_data = json.load(f)

        # Deduplicar propiedades por URL y persistir en core.barrios_datos
        from database import asegurar_tabla_barrios_datos, upsert_barrio_dato, deduplicar_propiedades_scraping
        scraped_data = deduplicar_propiedades_scraping(scraped_data)
        sample_size = scraped_data.get('data', {}).get('sample_size', 0)

        try:
            clave_scraping = f"{operacion}_{tipo}"
            if sample_size > 0:
                asegurar_tabla_barrios_datos()
                upsert_barrio_dato(zona, 'scraping', clave_scraping, scraped_data)
                stats = scraped_data.get('data', {}).get('statistics', {})
                avg_m2 = stats.get('average_price_per_m2')
                if avg_m2:
                    upsert_barrio_dato(zona, 'precios', clave_scraping, {
                        "zona": zona,
                        "operacion": operacion,
                        "tipo": tipo,
                        "fecha": scraped_data.get('scraping_timestamp') or datetime.now().isoformat(),
                        "precio_usado_m2": avg_m2,
                        "precio_nuevo_m2": stats.get('max_price_per_m2') or avg_m2,
                        "cantidad_usados": sample_size,
                        "cantidad_nuevos": 0
                    })
                log(f"✅ Scraping persistido en core.barrios_datos: {zona} ({clave_scraping})")
            else:
                log(f"⏭️ Scraping con 0 props para {zona} ({clave_scraping}) — no se pisa el último válido", "WARNING")
        except Exception as db_err:
            log(f"⚠️ No se pudo persistir scraping en DB: {db_err}", "WARNING")
        
        if sample_size > 0:
            log(f"✅ Scraping exitoso: {sample_size} propiedades")
            return jsonify({
                "success": True,
                "message": f"Scraping completado: {sample_size} propiedades analizadas",
                "zone": zona,
                "sample_size": sample_size,
                "data": scraped_data
            })
        
        log(f"⚠️ Scraping terminó con 0 propiedades", "WARNING")
        return jsonify({
            "success": True,
            "message": "⚠️ Los sitios bloquearon el scraping (0 propiedades). Revisá los logs.",
            "zone": zona,
            "sample_size": 0,
            "data": scraped_data
        })
        
        
    except subprocess.TimeoutExpired:
        log("⏰ Timeout en scraping")
        return jsonify({"success": False, "error": "Timeout: el scraping tardó más de 4 minutos"}), 500
    except Exception as e:
        log(f"❌ Excepción en scraping: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"success": False, "error": str(e)}), 500


def debug_postgresql():
    """Debug detallado de PostgreSQL"""
    try:
        conn = get_db_connection()
        if not conn:
            return False
            
        log("🔍 DEBUG: Conectado a PostgreSQL...")
        cursor = conn.cursor()
        
        # Verificar tablas
        cursor.execute("""
            SELECT table_name 
            FROM information_schema.tables 
            WHERE table_schema = 'public'
        """)
        
        tablas = cursor.fetchall()
        log(f"📊 DEBUG: Tablas en PostgreSQL: {[t[0] for t in tablas]}")
        
        # Verificar estructura de tabla leads
        cursor.execute("""
            SELECT column_name, data_type 
            FROM information_schema.columns 
            WHERE table_name = 'leads'
        """)
        
        columnas = cursor.fetchall()
        log(f"📊 DEBUG: Columnas en tabla 'leads': {columnas}")
        
        # Contar registros
        cursor.execute("SELECT COUNT(*) FROM crm.leads")
        total = cursor.fetchone()[0]
        log(f"📊 DEBUG: Total leads en PostgreSQL: {total}")
        
        cursor.close()
        conn.close()
        return True
        
    except Exception as e:
        log(f"❌ DEBUG ERROR PostgreSQL: {e}")
        import traceback
        log(f"🔍 DEBUG TRACEBACK: {traceback.format_exc()}")
        return False





def probar_conexion_postgresql():
    """Probar conexión a PostgreSQL"""
    try:
        conn = get_db_connection()
        if not conn:
            return False
            
        # Asegurar esquema al inicio
        init_db(conn)
        
        cursor = conn.cursor()
        
        # Verificar si la tabla leads existe
        cursor.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_schema = 'public' 
                AND table_name = 'leads'
            )
        """)
        
        tabla_existe = cursor.fetchone()[0]
        
        if tabla_existe:
            cursor.execute("SELECT COUNT(*) FROM crm.leads")
            total_leads = cursor.fetchone()[0]
            log(f"✅ PostgreSQL: Tabla 'leads' existe con {total_leads} registros")
        else:
            log("⚠️ PostgreSQL: Tabla 'leads' NO existe")
        
        cursor.close()
        conn.close()
        return True
        
    except Exception as e:
        log(f"❌ Error conectando a PostgreSQL: {e}")
        return False


@app.route("/test-pg-now", methods=["GET"])
def test_pg_now():
    """Probar PostgreSQL inmediatamente"""
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"status": "error", "message": "No se pudo conectar"}), 500
            
        cursor = conn.cursor()
        
        # Insertar registro de prueba
        cursor.execute("""
            INSERT INTO crm.leads (telefono, nombre, accion, detalles)
            VALUES ('test_5491151511579', 'TEST INMEDIATO', 'test_inmediato', 'Prueba desde endpoint /test-pg-now')
            RETURNING id, fecha
        """)
        
        result = cursor.fetchone()
        lead_id = result[0]
        fecha = result[1]
        
        conn.commit()
        
        # Contar total
        cursor.execute("SELECT COUNT(*) FROM crm.leads")
        total = cursor.fetchone()[0]
        
        cursor.close()
        conn.close()
        
        return jsonify({
            "status": "success",
            "message": "✅ PostgreSQL funcionando correctamente",
            "lead_id": lead_id,
            "fecha": fecha.isoformat(),
            "total_leads": total,
            "timestamp": datetime.now().isoformat()
        })
        
    except Exception as e:
        return jsonify({
            "status": "error",
            "message": f"❌ PostgreSQL error: {str(e)}",
            "timestamp": datetime.now().isoformat()
        }), 500


@app.route("/debug/leads", methods=["GET"])
def debug_leads():
    """Depurar leads"""
    leads_json = []
    if os.path.exists(LEADS_FILE):
        with open(LEADS_FILE, 'r', encoding='utf-8') as f:
            leads_json = json.load(f)
    
    # Probar conexión PostgreSQL
    try:
        conn = get_db_connection()
        if not conn:
            total_pg = "Error de conexión"
        else:
            cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM crm.leads")
        total_pg = cursor.fetchone()[0]
        cursor.close()
        conn.close()
    except Exception as e:
        total_pg = f"Error: {str(e)}"
    
    return jsonify({
        "leads_json": len(leads_json),
        "leads_postgresql": total_pg,
        "ultimo_lead": leads_json[-1] if leads_json else None,
        "archivo": os.path.exists(LEADS_FILE)
    })


@app.route("/api/internal/send-feedback", methods=["POST"])
def send_appointment_feedback():
    """
    Endpoint interno para enviar mensajes de feedback post-visita.
    Invocado por el script de seguimiento automático.
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No data received"}), 400
            
        user_id = data.get("user_id")
        nombre = data.get("nombre", "Cliente")
        propiedad = data.get("propiedad", "la propiedad")
        cita_id = data.get("cita_id")
        
        if not user_id:
            return jsonify({"error": "user_id is required"}), 400
            
        log(f"✉️ Preparando mensaje de feedback para {nombre} ({user_id})")
        
        # Mensaje de feedback amigable
        mensaje = f"¡Hola *{nombre}*! 👋 Soy el asistente de *Dante Propiedades*.\n\n"
        mensaje += f"¿Qué te pareció la visita a la propiedad *{propiedad}*? 🏠\n\n"
        mensaje += "¿Te gustaría hacer una oferta, te interesaría verla de nuevo o prefieres que busquemos algo más para vos? 😊"
        
        # Enviar vía WhatsApp
        resultado = send_whatsapp_message(user_id, mensaje)
        
        if resultado.get("status") == "success":
            log(f"✅ Feedback enviado correctamente a {user_id}")
            
            # Actualizar estado del usuario a 'esperando_feedback'
            try:
                estado = obtener_estado_usuario(user_id)
                estado['paso'] = 'esperando_feedback'
                
                # Asegurar que 'data' sea un diccionario
                if 'data' not in estado or not isinstance(estado['data'], dict):
                    estado['data'] = {}
                
                estado['data']['propiedad_feedback'] = propiedad
                actualizar_estado_usuario(user_id, estado)
                log(f"🔄 Estado de {user_id} cambiado a 'esperando_feedback'")
            except Exception as e:
                log(f"⚠️ No se pudo actualizar el estado del usuario: {e}", "WARNING")

            # Registrar en DB si viene cita_id
            if cita_id:
                conn = get_db_connection()
                if conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        UPDATE crm.citas 
                        SET feedback_enviado = TRUE, 
                            feedback_enviado_en = NOW() 
                        WHERE id = %s
                    """, (cita_id,))
                    conn.commit()
                    cursor.close()
                    conn.close()
            
            return jsonify({
                "status": "success",
                "message": f"Feedback enviado a {user_id}",
                "whatsapp_id": resultado.get("message_id")
            })
        else:
            error_msg = resultado.get("error") or resultado.get("error_message") or "Error desconocido"
            log(f"❌ Error enviando feedback a {user_id}: {error_msg}", "ERROR")
            return jsonify({
                "status": "error",
                "message": "Error enviando WhatsApp",
                "details": error_msg
            }), 500
            
    except Exception as e:
        log(f"❌ Error en endpoint de feedback: {e}", "ERROR")
        import traceback
        log(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

@app.route("/api/internal/send-reminder", methods=["POST"])
def send_appointment_reminder():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No JSON data provided"}), 400
        
        user_id = data.get('user_id')
        nombre = data.get('nombre', 'Cliente')
        fecha = data.get('fecha')
        hora = data.get('hora')
        propiedad = data.get('propiedad', 'la propiedad')
        cita_id = data.get('cita_id')  # ← NUEVO: recibir el ID de la cita
        
        # Validar campos
        missing = []
        if not user_id:
            missing.append('user_id')
        if not fecha:
            missing.append('fecha')
        if not hora:
            missing.append('hora')
        if not cita_id:
            missing.append('cita_id')  # ← NUEVO: validar ID
            
        if missing:
            return jsonify({"error": "Missing fields", "missing": missing}), 400
        
        # Formatear mensaje con el ID de la cita
        mensaje = f"""🔔 *RECORDATORIO DANTE PROPIEDADES*

Hola *{nombre}*! 😊

Te escribo para recordarte tu cita de mañana:

📅 *Fecha:* {fecha}
⏰ *Hora:* {hora} hs
🏠 *Propiedad:* {propiedad}

📍 Te esperamos. Para responder, escribí:

✅ *CONFIRMAR* o *CONFIRMAR-{cita_id}* para confirmar
❌ *CANCELAR* o *CANCELAR-{cita_id}* si no podrás asistir
🔄 *REPROGRAMAR* para cambiar fecha/hora

¡Gracias por confiar en Dante Propiedades! 🏠🗝️"""
        
        # Enviar mensaje
        result = send_whatsapp_message(user_id, mensaje)
        
        # Setear estado
        estado = obtener_estado_usuario(user_id)
        estado['paso'] = 'esperando_confirmacion_recordatorio'
        
        # Guardar el ID dentro de 'data' para que se persista en DB
        if 'data' not in estado or not isinstance(estado['data'], dict):
            estado['data'] = {}
        
        estado['data']['ultimo_recordatorio_cita_id'] = cita_id
        actualizar_estado_usuario(user_id, estado)
        
        log(f"🔔 Recordatorio enviado a {user_id} ({nombre}) para cita {cita_id}")
        return jsonify({
            "status": "success",
            "whatsapp_id": result.get('message_id')
        }), 200
        
    except Exception as e:
        log(f"❌ Error inesperado: {e}")
        return jsonify({"error": str(e)}), 500
    
    

# 🔥 NUEVOS ENDPOINTS PARA DIAGNÓSTICO
@app.route("/version-actual", methods=["GET"])
def version_actual():
    """Muestra la versión actual del bot"""
    return """
    <h1>✅ VERSIÓN CORRECTA - BOT INMOBILIARIO COMPLETO</h1>
    <p>Este es el código completo con sistema de citas, propiedades y PostgreSQL</p>
    <p><a href="/">Volver al inicio</a></p>
    <p><a href="/token-status">Verificar token</a></p>
    <p><a href="/debug-token-env">Debug variables</a></p>
    """

@app.route("/token-status", methods=["GET"])
def token_status():
    """Verifica el estado del token"""
    token_valid, token_info = check_token_validity()
    
    if token_valid:
        return jsonify({
            "valid": True,
            "status": 200,
            "name": token_info.get('verified_name', 'N/A'),
            "number": token_info.get('display_phone_number', 'N/A')
        })
    else:
        return jsonify({
            "valid": False,
            "error": "Token inválido o expirado",
            "details": token_info
        }), 401

@app.route("/debug-token-env", methods=["GET"])
def debug_token_env():
    """Muestra información de la variable de entorno del token"""
    token_from_env = os.environ.get("WHATSAPP_TOKEN", "NO_ENV_VAR")
    token_from_code = ACCESS_TOKEN
    
    return jsonify({
        "env_var_exists": "WHATSAPP_TOKEN" in os.environ,
        "token_from_env_preview": token_from_env[:20] + "..." if len(token_from_env) > 20 else token_from_env,
        "token_from_code_preview": token_from_code[:20] + "...",
        "tokens_match": token_from_env == token_from_code if token_from_env != "NO_ENV_VAR" else False,
        "environment_keys": list(os.environ.keys())
    })

@app.route("/check-code", methods=["GET"])
def check_code():
    """Verifica que el código es la versión correcta"""
    return "✅ CÓDIGO CORRECTO - Versión completa con sistema de citas"

@app.route("/test-envio", methods=["GET"])
def test_envio_simple():
    """Endpoint ultra simple para probar envío directo"""
    try:
        numero = "5411515151579"  # Formato directo sin 9
        mensaje = "🔔 PRUEBA DIRECTA - BOT INMOBILIARIO COMPLETO"
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        payload = {
            "messaging_product": "whatsapp",
            "to": numero,
            "type": "text",
            "text": {"body": mensaje}
        }
        
        response = requests.post(url, json=payload, headers=headers)
        
        return jsonify({
            "status_code": response.status_code,
            "respuesta": response.json(),
            "token_usado": ACCESS_TOKEN[:30] + "..."
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# MAIN

@app.route("/debug-version", methods=["GET"])
def debug_version():
    """Muestra información de la versión del código"""
    import hashlib
    import os
    
    # Hash del archivo actual
    with open(__file__, 'rb') as f:
        file_hash = hashlib.md5(f.read()).hexdigest()[:8]
    
    # Verificar si existen los endpoints
    endpoints = {
        "version-actual": "version_actual" in dir(),
        "token-status": "token_status" in dir(),
        "debug-token-env": "debug_token_env" in dir(),
        "test-envio": "test_envio_simple" in dir()
    }
    
    # Última modificación del archivo
    mod_time = os.path.getmtime(__file__)
    mod_date = datetime.fromtimestamp(mod_time).strftime('%Y-%m-%d %H:%M:%S')
    
    return jsonify({
        "status": "debug",
        "file_hash": file_hash,
        "last_modified": mod_date,
        "endpoints_presentes": endpoints,
        "python_version": os.environ.get('PYTHON_VERSION', 'unknown'),
        "render_deploy": os.environ.get('RENDER_DEPLOY', 'unknown')
    })

@app.route("/debug-python", methods=["GET"])
def debug_python():
    """Muestra la versión de Python que está usando Render"""
    import sys
    import platform
    
    return jsonify({
        "python_version": sys.version,
        "python_implementation": platform.python_implementation(),
        "python_compiler": platform.python_compiler(),
        "runtime_txt_content": open('runtime.txt').read().strip() if os.path.exists('runtime.txt') else 'No existe',
        "timestamp": datetime.now().isoformat()
    })

@app.route("/debug-db", methods=["GET"])
def debug_db():
    """Diagnóstico detallado de la conexión a PostgreSQL"""
    import psycopg2
    import os
    
    resultados = {
        "variable_db_url": "NO CONFIGURADA",
        "intento_conexion": False,
        "error_detalle": None,
        "timestamp": datetime.now().isoformat()
    }
    
    # 1. Verificar variable de entorno
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        resultados["variable_db_url"] = "CONFIGURADA (oculta)"
        # Mostrar solo los primeros caracteres por seguridad
        resultados["db_url_preview"] = db_url[:30] + "..." + db_url[-10:]
    else:
        resultados["variable_db_url"] = "NO EXISTE"
        return jsonify(resultados)
    
    # 2. Intentar conexión
    try:
        conn = psycopg2.connect(db_url)
        cursor = conn.cursor()
        
        # Probar consulta simple
        cursor.execute("SELECT 1")
        resultado = cursor.fetchone()
        
        cursor.close()
        conn.close()
        
        resultados["intento_conexion"] = True
        resultados["consulta_prueba"] = resultado[0] == 1
        resultados["mensaje"] = "✅ Conexión exitosa"
        
    except Exception as e:
        resultados["intento_conexion"] = False
        resultados["error_detalle"] = str(e)
        resultados["tipo_error"] = type(e).__name__
    
    return jsonify(resultados)




@app.route("/api/citas", methods=["GET"])
def api_citas():
    """Retorna todas las citas desde PostgreSQL"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            log("⚠️ Fallback a JSON para citas (DB no disponible)", "WARNING")
            try:
                citas_fallback = cargar_citas()
                citas_formateadas = []
                for c in citas_fallback:
                    citas_formateadas.append({
                        "id": c.get("id", ""),
                        "nombre": c.get("nombre", "Sin nombre"),
                        "telefono": c.get("telefono", c.get("user_id", "")),
                        "fecha_cita": c.get("fecha", ""),
                        "hora_cita": c.get("hora", ""),
                        "propiedad_id": c.get("propiedad_id", ""),
                        "estado": c.get("estado", "pendiente"),
                        "notas": c.get("notas", ""),
                        "fecha_creacion": c.get("creacion", ""),
                        "email": c.get("email", "")
                    })
                return jsonify({"error": "No DB, usando fallback local", "citas": citas_formateadas}), 200
            except Exception as e:
                return jsonify({"error": "No se pudo conectar a la base de datos y falló el JSON fallback", "citas": []}), 200
        
        cursor = conn.cursor()
        
        # Verificar si la tabla citas existe
        cursor.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_name = 'citas'
            )
        """)
        tabla_existe = cursor.fetchone()[0]
        
        if not tabla_existe:
            cursor.close()
            conn.close()
            return jsonify({"error": "La tabla 'citas' no existe", "citas": []}), 200
        
        cursor.execute("""
            SELECT 
                id, nombre, telefono, fecha_cita, hora_cita,
                propiedad_id, estado, notas, fecha_creacion, email
            FROM crm.citas 
            ORDER BY fecha_cita DESC, hora_cita DESC
        """)
        
        citas = cursor.fetchall()
        
        citas_formateadas = []
        for cita in citas:
            try:
                # Extraer campos con cuidado
                c_id = cita[0]
                nombre = cita[1] or "Sin nombre"
                telefono = cita[2] or ""
                f_cita = cita[3]
                hora = cita[4] or ""
                p_id = cita[5] or ""
                estado = cita[6] or "pendiente"
                notas = cita[7] or ""
                f_creacion = cita[8]
                email = cita[9] or ""
                
                # Formatear fechas de forma segura
                try:
                    fecha_str = f_cita.strftime('%Y-%m-%d') if hasattr(f_cita, 'strftime') else str(f_cita) if f_cita else None
                except:
                    fecha_str = str(f_cita) if f_cita else None
                
                try:
                    creacion_str = f_creacion.isoformat() if hasattr(f_creacion, 'isoformat') else str(f_creacion) if f_creacion else None
                except:
                    creacion_str = str(f_creacion) if f_creacion else None
                    
                citas_formateadas.append({
                    "id": c_id,
                    "nombre": nombre,
                    "telefono": telefono,
                    "fecha": fecha_str,
                    "hora": hora,
                    "propiedad_id": p_id,
                    "propiedad_titulo": "Propiedad",
                    "estado": estado,
                    "notas": notas,
                    "fecha_creacion": creacion_str,
                    "email": email
                })
            except Exception as item_e:
                log(f"⚠️ Error procesando cita individual: {item_e}")
                continue
        
        cursor.close()
        conn.close()
        return jsonify(citas_formateadas)
        
    except Exception as e:
        log(f"❌ Error en api_citas: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "trace": traceback.format_exc()}), 500
    


@app.route("/api/panel/citas/nueva", methods=["POST"])
def api_panel_nueva_cita():
    """Crea una cita desde el panel admin (delegando a citas.crear_cita)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"status": "error", "error": "Unauthorized"}), 403
    
    try:
        data = request.get_json() or {}
        
        # El frontend manda 'propiedad' (no 'propiedad_id')
        propiedad_id = (data.get('propiedad') or '').strip()
        propiedad_titulo = (data.get('propiedad_titulo') or '').strip()
        nombre = (data.get('nombre') or '').strip()
        telefono = (data.get('telefono') or '').strip()
        fecha = data.get('fecha')
        hora = data.get('hora')
        email = (data.get('email') or '').strip() or None
        notas = (data.get('notas') or '').strip() or 'Agendado vía Panel Admin'
        
        # Validación mínima
        if not (nombre and telefono and fecha and hora and propiedad_id):
            return jsonify({
                "status": "error",
                "error": "Faltan campos: nombre, telefono, fecha, hora y propiedad son obligatorios"
            }), 400
        
        # Normalizar teléfono para usar como user_id (mismo formato que el bot)
        user_id = telefono.lstrip('+').replace(' ', '').replace('-', '')
        
        log(f"📅 [PANEL] Creando cita para {nombre} ({telefono}) - {fecha} {hora}")
        
        # Llamar a crear_cita (ya importado desde citas.py con `from citas import *`)
        cita = crear_cita(
            user_id=user_id,
            nombre=nombre,
            telefono=telefono,
            fecha=fecha,
            hora=hora,
            propiedad_id=propiedad_id,
            email=email,
            notas=notas
        )
        
        if not cita:
            return jsonify({"status": "error", "error": "No se pudo crear la cita"}), 500
        
        # La propiedad_titulo no se guarda en crear_cita(), pero la podemos incluir
        # en la respuesta para que el frontend la muestre
        cita['propiedad_titulo'] = propiedad_titulo
        
        log(f"✅ [PANEL] Cita creada: {cita.get('id')}")
        
        return jsonify({
            "status": "success",
            "cita": cita,
            "message": f"Cita agendada para {nombre}"
        }), 200
    
    except Exception as e:
        import traceback
        log(f"❌ Error creando cita desde panel: {e}", "ERROR")
        log(traceback.format_exc(), "ERROR")
        return jsonify({"status": "error", "error": str(e)}), 500
    
    
    
@app.route("/api/db-status", methods=["GET"])
def db_status():
    """Verifica el estado de la conexión a PostgreSQL"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    status = {
        "database_url_configured": bool(os.getenv("DATABASE_URL")),
        "connection_test": False,
        "tables": {},
        "timestamp": datetime.now().isoformat()
    }
    
    try:
        conn = get_db_connection()
        if conn:
            status["connection_test"] = True
            cursor = conn.cursor()
            
            # Verificar tablas
            cursor.execute("""
                SELECT table_name, 
                       (SELECT COUNT(*) FROM information_schema.columns WHERE table_name = t.table_name) as column_count
                FROM information_schema.tables t
                WHERE table_schema = 'public'
                ORDER BY table_name
            """)
            
            for table in cursor.fetchall():
                # Contar registros
                cursor.execute(f"SELECT COUNT(*) FROM {table[0]}")
                count = cursor.fetchone()[0]
                status["tables"][table[0]] = {
                    "columns": table[1],
                    "rows": count
                }
            
            cursor.close()
            conn.close()
            status["message"] = "✅ Conexión exitosa"
        else:
            status["message"] = "❌ No se pudo conectar"
            
    except Exception as e:
        status["error"] = str(e)
        status["message"] = "❌ Error en la conexión"
    
    return jsonify(status)


@app.route("/api/propiedades", methods=["GET"])
def api_propiedades():
    """Retorna la lista de propiedades para el buscador del panel admin"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        if os.path.exists("propiedades.json"):
            with open("propiedades.json", 'r', encoding='utf-8') as f:
                propiedades = json.load(f)
            
            # Solo enviar los campos necesarios para el buscador
            propiedades_simplificadas = []
            for p in propiedades:
                propiedades_simplificadas.append({
                    "id": p.get("id_temporal"),
                    "titulo": p.get("titulo"),
                    "direccion": p.get("direccion"),
                    "barrio": p.get("barrio"),
                    "tipo": p.get("tipo"),
                    "operacion": p.get("operacion"),
                    "precio": p.get("precio"),
                    "moneda": p.get("moneda_precio"),
                    "m2": p.get("metros_cuadrados"),
                    "ambientes": p.get("ambientes")
                })
            
            return jsonify(propiedades_simplificadas)
        else:
            return jsonify([])
            
    except Exception as e:
        log(f"❌ Error en api_propiedades: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500

@app.route("/send-message", methods=["POST"])
def api_send_manual_message_main():
    """Endpoint para enviar mensajes manuales vía WhatsApp"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    data = request.json
    if not data or 'to' not in data or 'message' not in data:
        return jsonify({"error": "Datos incompletos"}), 400
    
    # send_whatsapp_message ya está disponible por el import global
    to_number = data['to']
    message_text = data['message']
    
    log(f"📝 Envío manual solicitado para {to_number}")
    resultado = send_whatsapp_message(to_number, message_text)
    
    if resultado.get("status") == "success":
        return jsonify(resultado), 200
    else:
        return jsonify(resultado), 500

@app.route("/api/config/horarios", methods=["GET", "POST"])
def api_config_horarios():
    """Obtiene o guarda la configuración de horarios de visita"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    if request.method == "POST":
        try:
            data = request.json
            if not data:
                return jsonify({"error": "Datos inválidos"}), 400
                
            with open("dias-horarios-visitas.json", 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
                
            log("✅ Configuración de horarios actualizada desde Admin")
            return jsonify({"status": "success", "message": "Horarios actualizados correctamente"})
        except Exception as e:
            log(f"❌ Error guardando horarios: {e}", "ERROR")
            return jsonify({"error": str(e)}), 500

    # Método GET (Existente)
    try:
        if os.path.exists("dias-horarios-visitas.json"):
            with open("dias-horarios-visitas.json", 'r', encoding='utf-8') as f:
                config = json.load(f)
            return jsonify(config)
        else:
            default_config = {
                "configuracion_global": {
                    "dias_habiles": [0, 1, 2, 3, 4],
                    "horarios": ["09:00", "10:00", "11:00", "15:00", "16:00", "17:00"]
                },
                "propiedades": {}
            }
            return jsonify(default_config)
    except Exception as e:
        log(f"❌ Error en api_config_horarios: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route("/api/diagnostico-citas", methods=["GET"])
def diagnostico_citas():
    """Endpoint para diagnosticar citas para mañana"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        manana = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')
        
        cursor.execute("""
            SELECT 
                id, nombre, telefono, fecha_cita, hora_cita,
                estado, recordatorio_enviado, recordatorio_enviado_en
            FROM crm.citas 
            WHERE fecha_cita = %s
            ORDER BY id
        """, (manana,))
        
        citas = cursor.fetchall()
        cursor.close()
        conn.close()
        
        return jsonify({
            "fecha": manana,
            "total_citas": len(citas),
            "citas": [{
                "id": c[0],
                "nombre": c[1],
                "telefono": c[2],
                "fecha": str(c[3]),
                "hora": c[4],
                "estado": c[5],
                "recordatorio_enviado": c[6],
                "recordatorio_enviado_en": str(c[7]) if c[7] else None
            } for c in citas]
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/db-check", methods=["GET"])
def db_check():
    """Verificación rápida de la base de datos"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    results = {}
    
    # Verificar variables de entorno
    results["database_url_exists"] = bool(os.getenv("DATABASE_URL"))
    
    # Intentar conexión
    try:
        conn = get_db_connection()
        results["connection_success"] = conn is not None
        
        if conn:
            cursor = conn.cursor()
            
            # Listar tablas
            cursor.execute("""
                SELECT table_name FROM information_schema.tables 
                WHERE table_schema = 'public'
            """)
            tables = [t[0] for t in cursor.fetchall()]
            results["tables"] = tables
            
            # Contar registros en citas
            if 'citas' in tables:
                cursor.execute("SELECT COUNT(*) FROM crm.citas")
                results["citas_count"] = cursor.fetchone()[0]
            
            # Contar registros en leads
            if 'leads' in tables:
                cursor.execute("SELECT COUNT(*) FROM crm.leads")
                results["leads_count"] = cursor.fetchone()[0]
            
            cursor.close()
            conn.close()
            results["message"] = "✅ Conexión exitosa"
        else:
            results["message"] = "❌ No se pudo conectar"
            
    except Exception as e:
        results["error"] = str(e)
        results["message"] = "❌ Error"
    
    return jsonify(results)

@app.route("/debug-files", methods=["GET"])
def debug_files():
    """Muestra los archivos disponibles en el servidor"""
    import os
    files = os.listdir('.')
    html_files = [f for f in files if f.endswith('.html')]
    return jsonify({
        "current_directory": os.getcwd(),
        "all_files": files[:20],  # Primeros 20 archivos
        "html_files": html_files,
        "admin_html_exists": os.path.exists('admin.html'),
        "admin_html_size": os.path.getsize('admin.html') if os.path.exists('admin.html') else 0,
        "cwd": os.getcwd()
    })




@app.route('/api/enviar-seguimiento-manual', methods=['POST'])
def enviar_seguimiento_manual():
    """Endpoint para activar manualmente el envío de seguimientos post-visita"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        import subprocess
        log("👨‍💻 Iniciando seguimiento post-visita manualmente")
        
        if os.name == 'nt':
            subprocess.Popen(['python', 'seguimiento_citas.py'], 
                           creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            subprocess.Popen(['python', 'seguimiento_citas.py'], 
                           preexec_fn=os.setpgrp)
        
        return jsonify({
            "status": "success",
            "message": "Proceso de seguimiento post-visita iniciado en segundo plano."
        })
        
    except Exception as e:
        log(f"❌ Error: {e}")
        return jsonify({"error": str(e)}), 500

# ✅ CORRECCIÓN: El decorador debe estar al mismo nivel que la función
@app.route('/api/ejecutar-cron-diario', methods=['POST'])
def ejecutar_cron_diario():
    """Ejecuta el proceso diario completo (recordatorios + seguimiento)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        import subprocess
        import os
        log("📅 Ejecutando CRON DIARIO completo (recordatorios + seguimiento)")
        
        if os.name == 'nt':
            subprocess.Popen(['python', 'cron_diario.py'], 
                           creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            subprocess.Popen(['python', 'cron_diario.py'], 
                           preexec_fn=os.setpgrp)
        
        return jsonify({
            "status": "success",
            "message": "Cron diario iniciado (recordatorios + seguimiento)"
        })
        
    except Exception as e:
        log(f"❌ Error ejecutando cron diario: {e}")
        return jsonify({"error": str(e)}), 500

# ========== RUTAS DE EXPORTACIÓN Y CALENDARIO ADICIONALES ==========

@app.route('/api/exportar/leads', methods=['GET'])
def export_leads_main():
    key = request.args.get('key')
    if not _is_admin_authorized(): return jsonify({"error": "Unauthorized"}), 403
    try:
        desde = request.args.get('desde')
        hasta = request.args.get('hasta')
        conn = get_db_connection()
        query = "SELECT fecha, telefono, nombre, propiedad_id, propiedad_titulo, accion, detalles FROM crm.leads WHERE telefono IS NOT NULL"
        params = []
        if desde:
            query += " AND fecha >= %s"; params.append(desde)
        if hasta:
            query += " AND fecha <= %s"; params.append(f"{hasta} 23:59:59")
        query += " ORDER BY fecha DESC"
        df = pd.read_sql_query(query, conn, params=params)
        conn.close()
        output = BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Leads', index=False)
        output.seek(0)
        return send_file(output, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', as_attachment=True, download_name=f'leads_dante_{datetime.now().strftime("%Y%m%d")}.xlsx')
    except Exception as e: return jsonify({"error": str(e)}), 500

@app.route('/api/exportar/citas', methods=['GET'])
def export_citas_main():
    key = request.args.get('key')
    if not _is_admin_authorized(): return jsonify({"error": "Unauthorized"}), 403
    try:
        desde = request.args.get('desde')
        hasta = request.args.get('hasta')
        conn = get_db_connection()
        query = "SELECT id, nombre, email, telefono, fecha_cita as fecha, hora_cita as hora, propiedad_id, propiedad_titulo, estado, notas FROM crm.citas WHERE 1=1"
        params = []
        if desde:
            query += " AND fecha_cita >= %s"; params.append(desde)
        if hasta:
            query += " AND fecha_cita <= %s"; params.append(hasta)
        query += " ORDER BY fecha_cita DESC, hora_cita DESC"
        df = pd.read_sql_query(query, conn, params=params)
        conn.close()
        output = BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            df.to_excel(writer, sheet_name='Citas', index=False)
        output.seek(0)
        return send_file(output, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', as_attachment=True, download_name=f'citas_dante_{datetime.now().strftime("%Y%m%d")}.xlsx')
    except Exception as e: return jsonify({"error": str(e)}), 500

@app.route('/api/calendar/sync/<string:cita_id>', methods=['POST'])
def sync_calendar_main(cita_id):
    key = request.args.get('key')
    if not _is_admin_authorized(): return jsonify({"error": "Unauthorized"}), 403
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, nombre, email, telefono, fecha_cita, hora_cita, propiedad_titulo, notas FROM crm.citas WHERE id = %s", (cita_id,))
        cita = cursor.fetchone()
        cursor.close(); conn.close()
        if not cita: return jsonify({"error": "No encontrada"}), 404
        service = get_calendar_service()
        if not service: return jsonify({"error": "Configura google_calendar_key.json"}), 500
        start_time = f"{cita[4]}T{cita[5]}:00"
        dt_start = datetime.strptime(start_time, "%Y-%m-%dT%H:%M:%S")
        end_time = (dt_start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        event = {
            'summary': f'Cita Inmobiliaria: {cita[1]}',
            'location': cita[6],
            'description': f'Tel: {cita[3]}\nEmail: {cita[2]}\nNotas: {cita[7]}',
            'start': {'dateTime': start_time, 'timeZone': 'America/Argentina/Buenos_Aires'},
            'end': {'dateTime': end_time, 'timeZone': 'America/Argentina/Buenos_Aires'},
        }
        event = service.events().insert(calendarId='primary', body=event).execute()
        return jsonify({"status": "success", "link": event.get('htmlLink')})
    except Exception as e: return jsonify({"error": str(e)}), 500

@app.route("/debug/calendar-key-status", methods=["GET"])
def debug_calendar_key_status():
    """Verifica el estado de la clave de Google Calendar"""
    import base64, json
    
    result = {
        "env_var_exists": False,
        "valid_base64": False,
        "valid_json": False,
        "has_private_key": False,
        "details": {}
    }
    
    b64_data = os.environ.get("GOOGLE_CALENDAR_KEY_B64")
    if b64_data:
        result["env_var_exists"] = True
        result["raw_length"] = len(b64_data)
        result["padding"] = len(b64_data) % 4
        
        try:
            # Intentar decodificar tal cual
            decoded = base64.b64decode(b64_data).decode('utf-8')
            creds = json.loads(decoded)
            result["valid_base64"] = True
            result["valid_json"] = True
            result["has_private_key"] = "private_key" in creds
            result["details"]["client_email"] = creds.get("client_email")
        except Exception as e:
            result["error"] = str(e)
            
            # Intentar con corrección de padding
            try:
                b64_fixed = b64_data.strip()
                missing = len(b64_fixed) % 4
                if missing:
                    b64_fixed += '=' * (4 - missing)
                decoded = base64.b64decode(b64_fixed).decode('utf-8')
                creds = json.loads(decoded)
                result["fixed_works"] = True
                result["fixed_padding_added"] = 4 - missing if missing else 0
            except:
                result["fixed_works"] = False
    
    return jsonify(result)

@app.route('/fix-db-direct', methods=['GET'])
def fix_db_direct():
    """Agrega la columna platform a la base de datos REAL que Render está usando"""
    try:
        import psycopg2
        import os
        
        # Usar la misma conexión que usa la aplicación
        database_url = os.environ.get("DATABASE_URL")
        
        if not database_url:
            return {"error": "DATABASE_URL no encontrada"}, 500
        
        # Limpiar la URL
        if database_url.upper().startswith("DATABASE_URL"):
            database_url = database_url[len("DATABASE_URL"):].lstrip().lstrip("=").lstrip()
        
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)
        
        # Conectar y ejecutar
        conn = psycopg2.connect(database_url)
        conn.autocommit = True
        cursor = conn.cursor()
        
        # Verificar si la columna existe
        cursor.execute("""
            SELECT column_name 
            FROM information_schema.columns 
            WHERE table_name = 'user_states' AND column_name = 'platform'
        """)
        
        exists = cursor.fetchone()
        
        if exists:
            result = "La columna platform YA EXISTE"
        else:
            cursor.execute("ALTER TABLE user_states ADD COLUMN platform VARCHAR(50)")
            result = "Columna platform AGREGADA exitosamente"
        
        cursor.close()
        conn.close()
        
        return {"message": result, "database_url_prefix": database_url[:50] + "..."}
        
    except Exception as e:
        return {"error": str(e)}, 500


# ============================================================
# ENDPOINTS DE PANEL UNIFICADO (Contactos Web + Consultas Chat)
# ============================================================

@app.route("/api/contactos-web", methods=["GET"])
def get_contactos_web():
    """Lee contactos web de core.personas + dante.formularios"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible", "contactos": []}), 500
        
        cursor = conn.cursor()
        
        # ✅ 1. Verificar si las tablas existen
        cursor.execute("""
            SELECT 
                EXISTS (SELECT FROM information_schema.tables 
                        WHERE table_schema = 'core' AND table_name = 'personas')
                AND
                EXISTS (SELECT FROM information_schema.tables 
                        WHERE table_schema = 'dante' AND table_name = 'formularios')
        """)
        
        
        tablas_existen = cursor.fetchone()[0]
        
        if not tablas_existen:
            cursor.close()
            conn.close()
            log("⚠️ core.personas o dante.formularios no existen → lista vacía", "WARNING")
            return jsonify({
                "contactos": [],
                "total": 0,
                "message": "Tablas core.personas / dante.formularios no creadas aún"
            }), 200
        
        # ✅ 2. Consulta optimizada con LEFT JOINs agregados (sin subqueries por fila)
        cursor.execute("""
            WITH ultimo_form AS (
                SELECT DISTINCT ON (persona_id)
                    persona_id, interes, presupuesto, mensaje, pagina_origen, user_agent, ip_address
                FROM dante.formularios
                WHERE persona_id IS NOT NULL
                ORDER BY persona_id, created_at DESC
            ),
            cnt_form AS (
                SELECT persona_id, COUNT(*) AS total
                FROM dante.formularios
                WHERE persona_id IS NOT NULL
                GROUP BY persona_id
            ),
            cnt_chat AS (
                SELECT persona_id, COUNT(*) AS total
                FROM dante.consultas_chat
                WHERE persona_id IS NOT NULL
                GROUP BY persona_id
            ),
            cnt_leads AS (
                SELECT persona_id, COUNT(*) AS total
                FROM crm.leads
                WHERE persona_id IS NOT NULL
                GROUP BY persona_id
            ),
            cnt_conv AS (
                SELECT persona_id, COUNT(*) AS total
                FROM crm.conversaciones
                WHERE persona_id IS NOT NULL
                GROUP BY persona_id
            ),
            cnt_citas AS (
                SELECT persona_id, COUNT(*) AS total
                FROM crm.citas
                WHERE persona_id IS NOT NULL
                GROUP BY persona_id
            )
            SELECT
                p.id, p.nombre, p.email, p.telefono, p.telefono_alt,
                p.documento, p.origen, p.notas, p.created_at, p.updated_at,
                f.interes, f.presupuesto, f.mensaje, f.pagina_origen, f.user_agent, f.ip_address,
                COALESCE(cf.total, 0) AS total_formularios,
                COALESCE(cc.total, 0) AS total_consultas,
                COALESCE(cl.total, 0) AS total_leads_wa,
                COALESCE(cv.total, 0) AS total_conversaciones,
                COALESCE(ci.total, 0) AS total_citas
            FROM core.personas p
            LEFT JOIN ultimo_form f ON f.persona_id = p.id
            LEFT JOIN cnt_form cf ON cf.persona_id = p.id
            LEFT JOIN cnt_chat cc ON cc.persona_id = p.id
            LEFT JOIN cnt_leads cl ON cl.persona_id = p.id
            LEFT JOIN cnt_conv cv ON cv.persona_id = p.id
            LEFT JOIN cnt_citas ci ON ci.persona_id = p.id
            ORDER BY p.id DESC
        """)
        
        contactos = []
        for row in cursor.fetchall():
            # Calcular canales donde apareció
            canales = []
            if (row[16] or 0) > 0: canales.append('web_form')   # antes 15
            if (row[17] or 0) > 0: canales.append('web_ia')     # antes 16
            if (row[18] or 0) > 0 or (row[19] or 0) > 0: canales.append('whatsapp')  # antes 17, 18
            
            contactos.append({
                'id': row[0],
                'nombre': row[1] or '',
                'email': row[2] or '',
                'telefono': row[3] or '',
                'telefono_alt': row[4] or '',
                'documento': row[5] or '',
                'origen': row[6] or '',
                'notas': row[7] or '',
                'created_at': row[8].isoformat() if row[8] else None,
                'updated_at': row[9].isoformat() if row[9] else None,
                'interes': row[10] or '',
                'presupuesto': row[11] or '',
                'mensaje_form': row[12] or '',      # ✅ NUEVO
                'pagina_origen': row[13] or '',      # antes row[12]
                'user_agent': row[14] or '',          # antes row[13]
                'ip_address': row[15] or '',          # antes row[14]
                'total_formularios': row[16] or 0,    # antes row[15]
                'total_consultas': row[17] or 0,      # antes row[16]
                'total_leads_wa': row[18] or 0,       # antes row[17]
                'total_conversaciones': row[19] or 0, # antes row[18]
                'total_citas': row[20] or 0,          # antes row[19]
                'canales': canales
            })
        
        cursor.close()
        conn.close()
        return jsonify({"contactos": contactos, "total": len(contactos)})
    except Exception as e:
        log(f"❌ Error en /api/contactos-web: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "contactos": []}), 500


@app.route("/api/contactos-web/<int:persona_id>", methods=["PUT"])
def update_contacto_web(persona_id):
    """Actualiza un contacto web (persona + último formulario)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        data = request.json
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible"}), 500
        
        cursor = conn.cursor()
        
        # 1. Actualizar core.personas
        cursor.execute("""
            UPDATE core.personas 
            SET nombre = %s, email = %s, telefono = %s, telefono_alt = %s,
                documento = %s, notas = %s, updated_at = NOW()
            WHERE id = %s
        """, (
            data.get('nombre'),
            data.get('email'),
            data.get('telefono'),
            data.get('telefono_alt'),
            data.get('documento'),
            data.get('notas'),
            persona_id
        ))
        
        # 2. Actualizar el último formulario (si existe y si vienen datos)
        interes = data.get('interes')
        presupuesto = data.get('presupuesto')
        
        if interes or presupuesto:
            # Intentar actualizar el más reciente
            cursor.execute("""
                UPDATE dante.formularios
                SET interes = COALESCE(%s, interes),
                    presupuesto = COALESCE(%s, presupuesto)
                WHERE id = (
                    SELECT id FROM dante.formularios 
                    WHERE persona_id = %s 
                    ORDER BY created_at DESC 
                    LIMIT 1
                )
            """, (interes or None, presupuesto or None, persona_id))
            
            # Si no existía formulario previo, crearlo
            if cursor.rowcount == 0:
                cursor.execute("""
                    INSERT INTO dante.formularios 
                    (persona_id, interes, presupuesto, pagina_origen, created_at)
                    VALUES (%s, %s, %s, %s, NOW())
                """, (
                    persona_id,
                    interes or None,
                    presupuesto or None,
                    '(cargado desde admin)'
                ))
                log(f"✅ Formulario creado para persona {persona_id}")
        
        conn.commit()
        cursor.close()
        conn.close()
        log(f"✅ Contacto web {persona_id} actualizado (persona + formulario)")
        return jsonify({"status": "success", "message": "Contacto actualizado"})
    except Exception as e:
        log(f"❌ Error en update contacto web: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route("/api/contactos-web/<int:persona_id>", methods=["DELETE"])
def delete_contacto_web(persona_id):
    """Elimina un contacto web y sus datos relacionados"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible"}), 500
        
        cursor = conn.cursor()
        cursor.execute("DELETE FROM dante.formularios WHERE persona_id = %s", (persona_id,))
        cursor.execute("DELETE FROM dante.consultas_chat WHERE persona_id = %s", (persona_id,))
        cursor.execute("DELETE FROM core.personas WHERE id = %s", (persona_id,))
        conn.commit()
        cursor.close()
        conn.close()
        log(f"✅ Contacto web {persona_id} eliminado")
        return jsonify({"status": "success", "message": "Contacto eliminado"})
    except Exception as e:
        log(f"❌ Error en delete contacto web: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500

@app.route("/api/personas/<int:persona_id>/historial", methods=["GET"])
def get_persona_historial(persona_id):
    """Historial unificado de una persona usando la vista core.interacciones."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible", "interacciones": []}), 500

        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, nombre, email, telefono, origen, notas, created_at, updated_at
            FROM core.personas
            WHERE id = %s
        """, (persona_id,))
        p_row = cursor.fetchone()
        if not p_row:
            cursor.close()
            conn.close()
            return jsonify({"error": "Persona no encontrada"}), 404

        persona = {
            'id': p_row[0],
            'nombre': p_row[1] or '',
            'email': p_row[2] or '',
            'telefono': p_row[3] or '',
            'origen': p_row[4] or '',
            'notas': p_row[5] or '',
            'created_at': p_row[6].isoformat() if p_row[6] else None,
            'updated_at': p_row[7].isoformat() if p_row[7] else None
        }

        cursor.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.views
                WHERE table_schema = 'core' AND table_name = 'interacciones'
            )
        """)
        vista_existe = cursor.fetchone()[0]
        if not vista_existe:
            cursor.close()
            conn.close()
            return jsonify({
                "persona": persona,
                "interacciones": [],
                "total": 0,
                "message": "Vista core.interacciones no creada aún"
            }), 200

        cursor.execute("""
            SELECT tipo, canal, referencia_id, fecha, propiedad_id,
                   contexto_1, contexto_2, detalle
            FROM core.interacciones
            WHERE persona_id = %s
            ORDER BY fecha DESC
            LIMIT 200
        """, (persona_id,))

        interacciones = []
        for row in cursor.fetchall():
            interacciones.append({
                'tipo': row[0],
                'canal': row[1],
                'referencia_id': row[2],
                'fecha': row[3].isoformat() if row[3] else None,
                'propiedad_id': row[4],
                'contexto_1': row[5],
                'contexto_2': row[6],
                'detalle': row[7]
            })

        cursor.close()
        conn.close()
        return jsonify({
            "persona": persona,
            "interacciones": interacciones,
            "total": len(interacciones)
        })
    except Exception as e:
        log(f"❌ Error en /api/personas/{persona_id}/historial: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "interacciones": []}), 500


@app.route("/api/consultas-chat", methods=["GET"])
def get_consultas_chat():
    """Lee las consultas del chat IA desde dante.consultas_chat (con notas internas)"""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible", "consultas": []}), 500
        
        cursor = conn.cursor()
        
        # ✅ 1. Verificar si la tabla existe antes de consultarla
        cursor.execute("""
            SELECT EXISTS (
                SELECT FROM information_schema.tables 
                WHERE table_schema = 'dante' AND table_name = 'consultas_chat'
            )
        """)
        tabla_existe = cursor.fetchone()[0]
        
        if not tabla_existe:
            cursor.close()
            conn.close()
            log("⚠️ dante.consultas_chat no existe → devolviendo lista vacía", "WARNING")
            return jsonify({
                "consultas": [],
                "total": 0,
                "message": "Tabla dante.consultas_chat no creada aún"
            }), 200
        
        # ✅ 2. Tabla existe → consultar normal
        cursor.execute("""
            SELECT c.id, c.persona_id, p.nombre, p.email,
                   c.mensaje, c.respuesta_ia, c.canal,
                   c.search_performed, c.results_count, c.created_at,
                   c.notas_admin, c.notas_actualizadas_en
            FROM dante.consultas_chat c
            LEFT JOIN core.personas p ON p.id = c.persona_id
            ORDER BY c.created_at DESC
            LIMIT 500
        """)
        
        consultas = []
        emails_faltantes = set()
        for row in cursor.fetchall():
            nombre = row[2] or 'Anónimo'
            email = row[3] or ''
            mensaje = row[4] or ''
            if (not row[1] or nombre == 'Anónimo') and '@' in mensaje:
                match = re.search(r'[\w.+-]+@[\w-]+\.[\w.-]+', mensaje)
                if match:
                    emails_faltantes.add(match.group(0).lower())
            consultas.append({
                'id': row[0],
                'persona_id': row[1],
                'nombre': nombre,
                'email': email,
                'mensaje': mensaje,
                'respuesta_ia': row[5] or '',
                'canal': row[6] or '',
                'search_performed': row[7],
                'results_count': row[8] or 0,
                'created_at': row[9].isoformat() if row[9] else None,
                'notas_admin': row[10] or '',
                'notas_actualizadas_en': row[11].isoformat() if row[11] else None
            })

        # Fallback: resolver nombre/email desde core.personas si consultas_chat quedó con persona_id=NULL
        if emails_faltantes:
            cursor.execute("""
                SELECT id, nombre, email
                FROM core.personas
                WHERE LOWER(email) = ANY(%s)
            """, (list(emails_faltantes),))
            personas_por_email = {}
            for pid, pnombre, pemail in cursor.fetchall():
                if pemail:
                    personas_por_email[pemail.lower()] = (pid, pnombre, pemail)
            for item in consultas:
                if (not item['persona_id'] or item['nombre'] == 'Anónimo') and '@' in item['mensaje']:
                    match = re.search(r'[\w.+-]+@[\w-]+\.[\w.-]+', item['mensaje'])
                    if match:
                        info = personas_por_email.get(match.group(0).lower())
                        if info:
                            pid, pnombre, pemail = info
                            if not item['persona_id']:
                                item['persona_id'] = pid
                            if pnombre:
                                item['nombre'] = pnombre
                            if not item['email']:
                                item['email'] = pemail
        
        cursor.close()
        conn.close()
        return jsonify({"consultas": consultas, "total": len(consultas)})
    except Exception as e:
        log(f"❌ Error en /api/consultas-chat: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "consultas": []}), 500


@app.route("/api/consultas-chat/<int:consulta_id>/nota", methods=["PUT"])
def guardar_nota_consulta(consulta_id):
    """Guarda o actualiza una nota interna en una consulta del chat."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        data = request.json or {}
        nota = str(data.get('nota', '')).strip()
        
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible"}), 500
        
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE dante.consultas_chat 
            SET notas_admin = %s, notas_actualizadas_en = NOW()
            WHERE id = %s
            RETURNING id
        """, (nota, consulta_id))
        
        updated = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()
        
        if not updated:
            return jsonify({"error": "Consulta no encontrada"}), 404
        
        log(f"✅ Nota guardada en consulta {consulta_id}")
        return jsonify({"status": "success", "message": "Nota guardada correctamente"})
    except Exception as e:
        log(f"❌ Error guardando nota: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500


@app.route("/api/consultas-chat/<int:consulta_id>", methods=["DELETE"])
def eliminar_consulta_chat(consulta_id):
    """Elimina una consulta del chat permanentemente."""
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible"}), 500
        
        cursor = conn.cursor()
        cursor.execute("DELETE FROM dante.consultas_chat WHERE id = %s RETURNING id", (consulta_id,))
        deleted = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()
        
        if not deleted:
            return jsonify({"error": "Consulta no encontrada"}), 404
        
        log(f"✅ Consulta {consulta_id} eliminada")
        return jsonify({"status": "success", "message": "Consulta eliminada"})
    except Exception as e:
        log(f"❌ Error eliminando consulta: {e}", "ERROR")
        return jsonify({"error": str(e)}), 500

@app.route('/api/exportar/unificado', methods=['GET'])
def exportar_unificado_multihoja():
    """
    Genera un Excel con múltiples hojas:
    - Citas, Leads, Contactos Web, Consultas Chat, Propiedades
    """
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403
    
    try:
        conn = get_db_connection()
        if not conn:
            return jsonify({"error": "DB no disponible"}), 500
        
        # Preparar todos los DataFrames primero
        dfs = {}
        
        # 1. CITAS
        try:
            dfs['Citas'] = pd.read_sql_query("""
                SELECT id, fecha_creacion, user_id, nombre, email, telefono,
                       fecha_cita, hora_cita, propiedad_id, estado, notas,
                       recordatorio_enviado, feedback_enviado, modificacion
                FROM crm.citas
                ORDER BY fecha_cita DESC, hora_cita DESC
            """, conn)
        except Exception as e:
            dfs['Citas'] = pd.DataFrame({'Error': [str(e)]})
        
        # 2. LEADS
        try:
            dfs['Leads WhatsApp'] = pd.read_sql_query("""
                SELECT id, fecha, telefono, nombre, propiedad_id, propiedad_titulo, accion, detalles
                FROM crm.leads
                ORDER BY fecha DESC
            """, conn)
        except Exception as e:
            dfs['Leads WhatsApp'] = pd.DataFrame({'Error': [str(e)]})
        
        # 3. CONTACTOS WEB
        try:
            dfs['Contactos Web'] = pd.read_sql_query("""
                SELECT DISTINCT ON (p.id)
                    p.id, p.nombre, p.email, p.telefono, p.telefono_alt,
                    p.documento, p.origen, p.notas, p.created_at, p.updated_at,
                    f.interes, f.presupuesto, f.mensaje, f.pagina_origen, f.user_agent, f.ip_address,
                    (SELECT COUNT(*) FROM dante.formularios WHERE persona_id = p.id) AS total_formularios,
                    (SELECT COUNT(*) FROM dante.consultas_chat WHERE persona_id = p.id) AS total_consultas
                FROM core.personas p
                LEFT JOIN dante.formularios f ON f.persona_id = p.id
                ORDER BY p.id, f.created_at DESC
            """, conn)
        except Exception as e:
            dfs['Contactos Web'] = pd.DataFrame({'Error': [str(e)]})
        
        # 4. CONSULTAS CHAT
        try:
            dfs['Consultas Chat'] = pd.read_sql_query("""
                SELECT c.id, c.persona_id, p.nombre AS nombre_persona, p.email AS email_persona,
                       c.mensaje, c.respuesta_ia, c.canal, c.search_performed, 
                       c.results_count, c.created_at, c.notas_admin, c.notas_actualizadas_en
                FROM dante.consultas_chat c
                LEFT JOIN core.personas p ON p.id = c.persona_id
                ORDER BY c.created_at DESC
            """, conn)
        except Exception as e:
            dfs['Consultas Chat'] = pd.DataFrame({'Error': [str(e)]})
        
        conn.close()
        
        # 5. PROPIEDADES (desde JSON)
        try:
            if os.path.exists("propiedades.json"):
                with open("propiedades.json", "r", encoding="utf-8") as f:
                    propiedades = json.load(f)
                if propiedades:
                    df_props = pd.DataFrame(propiedades)
                    cols_deseadas = [
                        "id_temporal", "titulo", "tipo", "operacion", "direccion", "barrio",
                        "precio", "moneda_precio", "metros_cuadrados", "ambientes",
                        "descripcion", "estado"
                    ]
                    cols_existentes = [c for c in cols_deseadas if c in df_props.columns]
                    dfs['Propiedades'] = df_props[cols_existentes] if cols_existentes else df_props
                else:
                    dfs['Propiedades'] = pd.DataFrame()
            else:
                dfs['Propiedades'] = pd.DataFrame()
        except Exception as e:
            dfs['Propiedades'] = pd.DataFrame({'Error': [str(e)]})
        
        # ============ GENERAR EXCEL ============
        output = BytesIO()
        with pd.ExcelWriter(output, engine='openpyxl') as writer:
            for sheet_name, df in dfs.items():
                # Limitar nombre de hoja a 31 caracteres (límite Excel)
                df.to_excel(writer, sheet_name=sheet_name[:31], index=False)
                
                # Auto-ajustar ancho de columnas
                worksheet = writer.sheets[sheet_name[:31]]
                for column in worksheet.columns:
                    max_length = 0
                    column_letter = column[0].column_letter
                    for cell in column:
                        try:
                            if cell.value is not None:
                                max_length = max(max_length, len(str(cell.value)))
                        except:
                            pass
                    adjusted_width = min(max_length + 2, 50)
                    worksheet.column_dimensions[column_letter].width = adjusted_width
        
        output.seek(0)
        fecha = datetime.now().strftime("%Y%m%d_%H%M")
        
        return send_file(
            output,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=f'dante_unificado_{fecha}.xlsx'
        )
        
    except Exception as e:
        log(f"❌ Error en exportar unificado: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e)}), 500

# ============================================================
# ENDPOINT: PRECIOS DE BARRIOS (precios_barrios.json)
# ============================================================

@app.route("/api/market/precios-barrios", methods=["GET"])
def get_precios_barrios():
    """
    Devuelve precios por barrio desde core.barrios_datos (tipo_dato='precios'),
    con fallback automático a precios_barrios.json.
    """
    key = request.args.get('key')
    if not _is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 403

    try:
        from database import obtener_barrios_datos
        data = {}
        fuente = 'postgresql'

        rows = obtener_barrios_datos('precios')
        if rows:
            for barrio_key, clave, payload, _upd in rows:
                if isinstance(payload, dict):
                    data[f"{barrio_key}_{clave}"] = payload
        else:
            fuente = 'precios_barrios.json'
            file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "precios_barrios.json")
            if not os.path.exists(file_path):
                log(f"⚠️ precios_barrios.json no encontrado en {file_path}", "WARNING")
                return jsonify({"success": False, "error": "Archivo no encontrado", "data": {}}), 404
            with open(file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

        total_registros = len(data)
        zonas = set()
        operaciones = set()
        tipos = set()
        for _k, item in data.items():
            if isinstance(item, dict):
                zonas.add(item.get('zona', ''))
                operaciones.add(item.get('operacion', ''))
                tipos.add(item.get('tipo', ''))

        log(f"✅ Precios barrios ({fuente}): {total_registros} registros | {len(zonas)} zonas")

        return jsonify({
            "success": True,
            "fuente": fuente,
            "total_registros": total_registros,
            "total_zonas": len(zonas),
            "total_operaciones": len(operaciones),
            "total_tipos": len(tipos),
            "data": data,
            "timestamp": datetime.now().isoformat()
        })
    except Exception as e:
        log(f"❌ Error leyendo precios de barrios: {e}", "ERROR")
        import traceback
        log(traceback.format_exc(), "ERROR")
        return jsonify({"success": False, "error": str(e), "data": {}}), 500



@app.route("/debug/upsert-persona", methods=["GET"])
def debug_upsert_persona():
    """Muestra el código fuente de upsert_persona que está corriendo AHORA."""
    import inspect
    from database import upsert_persona as up
    source = inspect.getsource(up)
    return jsonify({
        "module": up.__module__,              # ¿es 'database'?
        "tiene_left": "LEFT(EXCLUDED.nombre" in source,
        "tiene_like": "LIKE 'Usuario" in source,
        "tiene_check_row": "if not row" in source,
        "tiene_check_len": "len(row)" in source,
        "source": source,
    })


@app.route("/debug-db-verbose", methods=["GET"])
def debug_db_verbose():
    """Muestra el host y DB sin ocultar (para verificar que apunta al proyecto correcto)"""
    import os, re
    url = os.environ.get("DATABASE_URL", "")
    # Extraer partes sin contraseña
    match = re.match(r'postgresql://([^:]+):([^@]+)@([^/]+)/([^?]+)', url)
    if match:
        user, pwd, host, dbname = match.groups()
        return {
            "user": user,
            "password_length": len(pwd),
            "password_preview": pwd[:4] + "..." + pwd[-4:] if len(pwd) > 8 else "corto",
            "host": host,       # ← ESTO es lo que necesito ver
            "db_name": dbname,
            "host_contiene_aged_meadow": "aged-meadow" in host,
            "host_contiene_plain_dawn": "plain-dawn" in host,
        }
    return {"error": "No se pudo parsear DATABASE_URL", "url_prefix": url[:50]}

# ============================================================
# ENDPOINT DE TEST: Ejecuta el bot SIN enviar a Meta
# ============================================================
@app.route("/test/bot-response", methods=["GET"])
def test_bot_response():
    """
    Ejecuta get_bot_response() y guarda todo en DB, pero NO envía
    nada a Meta. Ideal para probar mientras WhatsApp está en review.
    
    Uso: /test/bot-response?user_id=5491151511579&text=hola
    """
    user_id = request.args.get("user_id")
    text = request.args.get("text", "hola")
    
    if not user_id:
        return jsonify({"error": "Falta parámetro user_id"}), 400
    
    try:
        # ✅ Importar acá para evitar circular imports al arrancar
        from database import crear_conversacion, guardar_mensaje
        from utils import log
        
        # 1. Asegurar conversación
        conversacion_id = crear_conversacion(user_id, persona_id=None, plataforma='whatsapp')
        
        # 2. Guardar mensaje entrante
        mensaje_in_id = None
        if conversacion_id:
            mensaje_in_id = guardar_mensaje(conversacion_id, 'in', text, 'texto')
        
        # 3. Ejecutar el bot
        respuesta = get_bot_response(text, user_id)
        
        # 4. Normalizar la respuesta para saber si es texto o trigger
        tipo_respuesta = "texto"
        texto_respuesta = None
        
        if respuesta == "WELCOME_FLOW_TRIGGER":
            tipo_respuesta = "welcome_flow"
            texto_respuesta = "[Menú de bienvenida interactivo]"
        elif isinstance(respuesta, str) and respuesta.startswith("PHOTOS_TRIGGER|"):
            tipo_respuesta = "photos_trigger"
            texto_respuesta = respuesta
        elif isinstance(respuesta, str) and respuesta.startswith("OFFER_MEETING_TRIGGER|"):
            tipo_respuesta = "offer_meeting"
            texto_respuesta = respuesta
        elif isinstance(respuesta, list):
            tipo_respuesta = "lista_respuestas"
            texto_respuesta = f"[{len(respuesta)} mensajes]"
        elif isinstance(respuesta, dict):
            tipo_respuesta = "interactive"
            texto_respuesta = respuesta.get("body", str(respuesta))
        else:
            texto_respuesta = str(respuesta)
        
        # 5. Guardar mensaje saliente (simulado)
        mensaje_out_id = None
        if conversacion_id and texto_respuesta:
            mensaje_out_id = guardar_mensaje(
                conversacion_id, 'out', texto_respuesta[:2000], 'texto'
            )
        
        return jsonify({
            "ok": True,
            "user_id": user_id,
            "input": text,
            "conversacion_id": conversacion_id,
            "mensaje_in_id": mensaje_in_id,
            "mensaje_out_id": mensaje_out_id,
            "tipo_respuesta": tipo_respuesta,
            "respuesta_preview": texto_respuesta[:200] if texto_respuesta else None
        })
        
    except Exception as e:
        import traceback
        log(f"❌ Error en test_bot_response: {e}", "ERROR")
        log(traceback.format_exc(), "ERROR")
        return jsonify({"error": str(e), "traceback": traceback.format_exc()}), 500



if __name__ == "__main__":

    print("\n" + "=" * 60)
    print("🏠 🏠 🏠 WHATSAPP BOT INMOBILIARIO - VERSIÓN 2.1")
    print("=" * 60)
    
    # DEBUG: Probar PostgreSQL
    print("🔍 DEBUG: Probando PostgreSQL...")
    debug_postgresql()
    
    propiedades = cargar_propiedades()
    print(f"📊 Propiedades cargadas: {len(propiedades)}")

    
    # Probar conexión a PostgreSQL
    print("🔍 Probando conexión a PostgreSQL...")
    conexion_pg = probar_conexion_postgresql()
    
    
    if propiedades:
        ventas = len([p for p in propiedades if p.get('operacion') == 'venta'])
        alquileres = len([p for p in propiedades if p.get('operacion') == 'alquiler'])
        print(f"💰 En venta: {ventas} propiedades")
        print(f"🔑 En alquiler: {alquileres} propiedades")
    
    token_valid, token_info = check_token_validity()
    if token_valid:
        print(f"✅ TOKEN VÁLIDO")
        print(f"   📞 Número: {token_info.get('display_phone_number', 'N/A')}")
        print(f"   📛 Nombre: {token_info.get('verified_name', 'N/A')}")
    else:
        print(f"❌❌❌ TOKEN INVÁLIDO O EXPIRADO ❌❌❌")
        print(f"   ⚠️  El bot NO PODRÁ ENVIAR MENSAJES")
    
    print(f"🌐 URL: https://meta-rjpb.onrender.com")
    print(f"📁 Propiedades: {PROPIEDADES_FILE}")
    print(f"📅 Inicio: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    
    if conexion_pg:
        print("✅ PostgreSQL: Conectado correctamente")
    else:
        print("⚠️ PostgreSQL: No se pudo conectar (leads solo en JSON)")
    
    print("=" * 60 + "\n")
    
    
    # if __name__ == "__main__":
    #   app.run(debug=False)
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False)