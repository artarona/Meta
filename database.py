import os
import json
import time
import psycopg2
from datetime import datetime
from functools import lru_cache
from contextlib import contextmanager
from config import *
from utils import log, _strip_media_fields, save_json_atomic

estados_usuarios = {}

def get_db_connection(max_retries=5):
    """Obtiene conexión a PostgreSQL con reintentos y setea search_path"""
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        log("❌ DATABASE_URL no encontrada", "ERROR")
        return None

    database_url = database_url.strip()
    if database_url.upper().startswith("DATABASE_URL"):
        database_url = database_url[len("DATABASE_URL"):].lstrip().lstrip("=").lstrip()
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    
    log(f"🔗 DSN formato: {database_url[:30]}...")

    connect_params = {
        "dsn": database_url,
        "connect_timeout": 15,
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
        # "options" eliminado: PgBouncer de Neon no soporta statement_timeout como startup parameter
    }
    
    if "sslmode=" not in database_url.lower():
        connect_params["sslmode"] = "require"

    for i in range(max_retries):
        try:
            conn = psycopg2.connect(**connect_params)
            
            # ✅ SET search_path: buscar primero en crm, luego core, luego public
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.commit()
            
            if i > 0:
                log(f"✅ Conexión establecida tras {i} reintentos")
            else:
                log("✅ Conexión a PostgreSQL exitosa (search_path: crm, public, core, dante)")
            return conn
            
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            error_str = str(e)
            if "SSL connection has been closed unexpectedly" in error_str or "connection to server at" in error_str or "Name or service not known" in error_str:
                if "Name or service not known" in error_str:
                     log(f"⚠️ Error de DNS: Host no alcanzable", "WARNING")
                     break
                
                log(f"⚠️ Error de conexión (Intento {i+1}/{max_retries}): {error_str}", "WARNING")
                if i < max_retries - 1:
                    time.sleep(2)
                    continue
            log(f"❌ Error fatal conectando a PostgreSQL: {e}", "ERROR")
            break
        except Exception as e:
            log(f"❌ Error inesperado conectando a PostgreSQL: {e}", "ERROR")
            break
            
    return None


@contextmanager
def db_session():
    """Context manager for PostgreSQL sessions. Ensures connections are closed."""
    conn = None
    try:
        conn = get_db_connection()
        if conn:
            yield conn
        else:
            yield None
    except Exception as e:
        log(f"❌ Database session error: {e}", "ERROR")
        if conn:
            conn.rollback()
        yield None
    finally:
        if conn:
            conn.close()


def init_db(conn):
    """Inicializa y migra el esquema de la base de datos"""
    try:
        cursor = conn.cursor()
        log("🔄 Verificando esquema de base de datos...")

        # 0. REPARACIÓN: Detectar tablas con IDs incompatibles (ej: id de tipo texto)
        cursor.execute("""
            DO $$ 
            DECLARE 
                id_type text;
            BEGIN 
                SELECT data_type INTO id_type FROM information_schema.columns 
                WHERE table_name = 'citas' AND column_name = 'id';
                IF id_type IS NOT NULL AND id_type != 'integer' THEN
                    EXECUTE 'ALTER TABLE citas RENAME TO citas_old_' || to_char(now(), 'YYYYMMDD_HH24MISS');
                END IF;

                SELECT data_type INTO id_type FROM information_schema.columns 
                WHERE table_name = 'leads' AND column_name = 'id';
                IF id_type IS NOT NULL AND id_type != 'integer' THEN
                    EXECUTE 'ALTER TABLE leads RENAME TO leads_old_' || to_char(now(), 'YYYYMMDD_HH24MISS');
                END IF;
            END $$;
        """)
        conn.commit()

        # 1. Crear tablas si no existen (con esquema correcto)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS leads (
                id SERIAL PRIMARY KEY,
                fecha TIMESTAMP DEFAULT NOW(),
                telefono VARCHAR(100),
                nombre VARCHAR(100),
                accion VARCHAR(50),
                detalles TEXT
            );
            
            CREATE TABLE IF NOT EXISTS citas (
                id SERIAL PRIMARY KEY,
                fecha_creacion TIMESTAMP DEFAULT NOW(),
                user_id VARCHAR(100),
                nombre VARCHAR(100),
                email VARCHAR(100),
                telefono VARCHAR(100),
                fecha_cita DATE,
                hora_cita VARCHAR(10),
                propiedad_id VARCHAR(50),
                estado VARCHAR(20) DEFAULT 'pendiente',
                notas TEXT,
                recordatorio_enviado BOOLEAN DEFAULT FALSE,
                recordatorio_enviado_en TIMESTAMP,
                recordatorio_horario VARCHAR(5) DEFAULT '09:00',
                recordatorio_respuesta TEXT,
                recordatorio_fecha_respuesta TIMESTAMP,
                feedback_enviado BOOLEAN DEFAULT FALSE,
                feedback_enviado_en TIMESTAMP,
                modificacion TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS user_states (
                user_id VARCHAR(100) PRIMARY KEY,
                paso VARCHAR(50),
                operacion_seleccionada VARCHAR(50),
                propiedades_filtradas TEXT,
                ultimo_indice_preguntado INTEGER,
                nombre_cliente VARCHAR(100),
                email_cliente VARCHAR(100),
                fecha_cita DATE,
                hora_cita VARCHAR(10),
                horarios_disponibles TEXT,
                tipo_seleccionado VARCHAR(50),
                ambientes_seleccionados INTEGER,
                ultima_accion VARCHAR(50),
                data TEXT,
                timestamp TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS recordatorios_log (
                id SERIAL PRIMARY KEY,
                fecha DATE,
                total INTEGER,
                exitosos INTEGER,
                fallidos INTEGER,
                detalles TEXT,
                tiempo_segundos FLOAT,
                timestamp TIMESTAMP DEFAULT NOW()
            );
            
            CREATE TABLE IF NOT EXISTS processed_messages (
                message_id VARCHAR(100) PRIMARY KEY,
                fecha TIMESTAMP DEFAULT NOW()
            );

            CREATE SCHEMA IF NOT EXISTS core;
            CREATE TABLE IF NOT EXISTS core.personas (
                id SERIAL PRIMARY KEY,
                nombre VARCHAR(100),
                email VARCHAR(100),
                telefono VARCHAR(100),
                telefono_alt VARCHAR(100),
                documento VARCHAR(50),
                origen VARCHAR(50),
                notas TEXT,
                created_at TIMESTAMP DEFAULT NOW(),
                updated_at TIMESTAMP DEFAULT NOW()
            );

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

            CREATE SCHEMA IF NOT EXISTS dante;
            CREATE TABLE IF NOT EXISTS dante.formularios (
                id SERIAL PRIMARY KEY,
                persona_id INTEGER REFERENCES core.personas(id) ON DELETE CASCADE,
                interes VARCHAR(255),
                presupuesto VARCHAR(100),
                pagina_origen VARCHAR(255),
                user_agent TEXT,
                ip_address VARCHAR(50),
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS dante.consultas_chat (
                id SERIAL PRIMARY KEY,
                persona_id INTEGER REFERENCES core.personas(id) ON DELETE CASCADE,
                mensaje TEXT,
                respuesta_ia TEXT,
                canal VARCHAR(50),
                search_performed BOOLEAN,
                results_count INTEGER,
                notas_admin TEXT,
                notas_actualizadas_en TIMESTAMP,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)

        # 2. Asegurar columnas adicionales (solo ADD COLUMN y cosas seguras)
        cursor.execute("""
            ALTER TABLE leads ADD COLUMN IF NOT EXISTS propiedad_id VARCHAR(50);
            ALTER TABLE leads ADD COLUMN IF NOT EXISTS propiedad_titulo VARCHAR(200);

            ALTER TABLE citas ADD COLUMN IF NOT EXISTS user_id VARCHAR(100);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS nombre VARCHAR(100);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS email VARCHAR(100);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS telefono VARCHAR(100);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS fecha_cita DATE;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS hora_cita VARCHAR(10);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS propiedad_id VARCHAR(50);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS estado VARCHAR(20);
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS notas TEXT;

            ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_enviado BOOLEAN DEFAULT FALSE;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_enviado_en TIMESTAMP;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_horario VARCHAR(5) DEFAULT '09:00';
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_respuesta TEXT;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS recordatorio_fecha_respuesta TIMESTAMP;

            ALTER TABLE citas ADD COLUMN IF NOT EXISTS feedback_enviado BOOLEAN DEFAULT FALSE;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS feedback_enviado_en TIMESTAMP;
            ALTER TABLE citas ADD COLUMN IF NOT EXISTS modificacion TIMESTAMP DEFAULT NOW();

            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS tipo_seleccionado VARCHAR(50);
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS ambientes_seleccionados INTEGER;
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS ultima_accion VARCHAR(50);
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS cita_seleccionada_modificar TEXT;
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS citas_para_modificar TEXT;
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS fecha_cita_actualizacion VARCHAR(20);
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS hora_cita_actualizacion VARCHAR(10);
            ALTER TABLE user_states ADD COLUMN IF NOT EXISTS cita_id_a_modificar VARCHAR(50);
        """)

        # 2b. ALTER COLUMN TYPE protegidos contra errores de vista
        #     Si una vista (ej: core.interacciones) depende de la columna,
        #     PostgreSQL bloquea el ALTER. Lo capturamos y seguimos.
        cursor.execute("""
            DO $$ BEGIN
                ALTER TABLE leads ALTER COLUMN telefono TYPE VARCHAR(100);
            EXCEPTION WHEN OTHERS THEN
                NULL;
            END $$;

            DO $$ BEGIN
                ALTER TABLE citas ALTER COLUMN user_id TYPE VARCHAR(100);
            EXCEPTION WHEN OTHERS THEN
                NULL;
            END $$;

            DO $$ BEGIN
                ALTER TABLE citas ALTER COLUMN telefono TYPE VARCHAR(100);
            EXCEPTION WHEN OTHERS THEN
                NULL;
            END $$;
        """)

        # 3. Asegurar secuencias para tablas existentes
        cursor.execute("""
            DO $$ 
            BEGIN 
                IF NOT EXISTS (SELECT 1 FROM pg_class WHERE relname = 'leads_id_seq') THEN
                    CREATE SEQUENCE leads_id_seq;
                    ALTER TABLE leads ALTER COLUMN id SET DEFAULT nextval('leads_id_seq');
                    ALTER SEQUENCE leads_id_seq OWNED BY leads.id;
                END IF;

                IF NOT EXISTS (SELECT 1 FROM pg_class WHERE relname = 'citas_id_seq') THEN
                    CREATE SEQUENCE citas_id_seq;
                    ALTER TABLE citas ALTER COLUMN id SET DEFAULT nextval('citas_id_seq');
                    ALTER SEQUENCE citas_id_seq OWNED BY citas.id;
                END IF;

                EXECUTE 'SELECT setval(''leads_id_seq'', COALESCE((SELECT MAX(id) FROM leads), 0) + 1, false)';
                EXECUTE 'SELECT setval(''citas_id_seq'', COALESCE((SELECT MAX(id) FROM citas), 0) + 1, false)';
            END $$;
        """)

        conn.commit()
        log("✅ Esquema de base de datos verificado y actualizado (incluye tabla user_states)")
        return True
    except Exception as e:
        log(f"❌ Error inicializando base de datos: {e}", "ERROR")
        if conn:
            conn.rollback()
        return False


def guardar_en_postgresql(telefono, nombre, accion, detalles="", persona_id=None, propiedad_id=None, propiedad_titulo=None):
    """Guardar lead en crm.leads. Si no viene persona_id, hace upsert por teléfono."""
    with db_session() as conn:
        if not conn:
            return None
        try:
            log(f"🔄 Iniciando guardado en DB: Tel: {telefono}, Acción: {accion}", user_id=telefono)
            cursor = conn.cursor()

            # ✅ Upsert persona dentro de la misma transacción (con CASE para no perder nombres reales)
            if persona_id is None and telefono:
                nombre_limpio = (nombre or '').strip() or f'Cliente {str(telefono)[-4:]}'
                cursor.execute("""
                    INSERT INTO core.personas (nombre, telefono, origen, created_at, updated_at)
                    VALUES (%s, %s, 'whatsapp', NOW(), NOW())
                    ON CONFLICT (telefono) DO UPDATE
                      SET nombre = CASE
                              WHEN LEFT(EXCLUDED.nombre, 8) = 'Usuario ' THEN core.personas.nombre
                              WHEN LEFT(EXCLUDED.nombre, 8) = 'Cliente ' THEN core.personas.nombre
                              ELSE EXCLUDED.nombre
                          END,
                          updated_at = NOW()
                    RETURNING id
                """, (nombre_limpio, telefono))
                row = cursor.fetchone()
                if not row:
                    log(f"⚠️ guardar_en_postgresql: RETURNING sin filas para tel={telefono}", "WARNING")
                    conn.rollback()
                    return None
                persona_id = row[0]
                log(f"✅ guardar_en_postgresql: persona_id={persona_id}, tel={telefono}, nombre={nombre_limpio}")

            # Validar FK opcional de crm.leads.propiedad_id -> core.propiedades(id_temporal)
            prop_id_fk = None
            if propiedad_id:
                cursor.execute(
                    "SELECT id_temporal FROM core.propiedades WHERE id_temporal = %s LIMIT 1",
                    (str(propiedad_id),)
                )
                prop_row = cursor.fetchone()
                if prop_row:
                    prop_id_fk = prop_row[0]
                else:
                    log(f"⚠️ Propiedad id_temporal='{propiedad_id}' no existe en core.propiedades; crm.leads.propiedad_id quedará NULL", "WARNING")

            # ✅ INSERT con persona_id, propiedad_id, propiedad_titulo y schema explícito
            cursor.execute("""
                INSERT INTO crm.leads (persona_id, telefono, nombre, propiedad_id, propiedad_titulo, accion, detalles, fuente, fecha)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'whatsapp', NOW())
                RETURNING id
            """, (persona_id, telefono, nombre, prop_id_fk, propiedad_titulo, accion, detalles))
            lead_id = cursor.fetchone()[0]
            conn.commit()
            log(f"✅ Lead guardado en crm.leads - ID: {lead_id}, persona_id: {persona_id}", user_id=telefono)
            return lead_id
        except Exception as e:
            log(f"❌ ERROR en guardar_en_postgresql: {e}", "ERROR", user_id=telefono)
            if conn:
                conn.rollback()
            return None


def obtener_estado_usuario(user_id, conn=None):
    """Obtiene o crea el estado de un usuario (PostgreSQL como fuente primaria)"""
    
    # 1. Intentar desde PostgreSQL (fuente primaria)
    def _fetch_from_conn(c):
        try:
            cursor = c.cursor()
            cursor.execute("""
                SELECT paso, operacion_seleccionada, propiedades_filtradas, 
                       ultimo_indice_preguntado, nombre_cliente, email_cliente, 
                       fecha_cita, hora_cita, horarios_disponibles, data, 
                       tipo_seleccionado, ambientes_seleccionados, timestamp, 
                       ultima_accion, cita_seleccionada_modificar, citas_para_modificar, 
                       fecha_cita_actualizacion, hora_cita_actualizacion, cita_id_a_modificar,
                       platform 
                FROM crm.user_states WHERE user_id = %s
            """, (user_id,))
            return cursor.fetchone()
        except Exception as e:
            log(f"⚠️ Error recuperando estado de DB: {e}", "WARNING", user_id=user_id)
            return None

    res = None
    if conn:
        res = _fetch_from_conn(conn)
    else:
        with db_session() as new_conn:
            if new_conn:
                res = _fetch_from_conn(new_conn)

    if res:
        def safe_json_loads(data, default):
            if not data: return default
            if isinstance(data, (dict, list)): return data
            try:
                trimmed = str(data).strip()
                if (trimmed.startswith('{') and trimmed.endswith('}')) or (trimmed.startswith('[') and trimmed.endswith(']')):
                    return json.loads(data)
            except:
                pass
            return default

        row_timestamp = res[12] if len(res) > 12 else None
        estado = {
            'paso': res[0],
            'operacion_seleccionada': res[1],
            'propiedades_filtradas': safe_json_loads(res[2], []),
            'ultimo_indice_preguntado': res[3],
            'nombre_cliente': res[4],
            'email_cliente': res[5],
            'fecha_cita': res[6],
            'hora_cita': res[7],
            'horarios_disponibles': safe_json_loads(res[8], []),
            'data': safe_json_loads(res[9], {}),
            'tipo_seleccionado': res[10],
            'ambientes_seleccionados': res[11],
            'timestamp': row_timestamp if row_timestamp else datetime.now().isoformat(),
            'ultima_accion': res[13] if len(res) > 13 else None,
            'cita_seleccionada_modificar': safe_json_loads(res[14], {}) if len(res) > 14 else {},
            'citas_para_modificar': safe_json_loads(res[15], []) if len(res) > 15 else [],
            'fecha_cita_actualizacion': res[16] if len(res) > 16 else None,
            'hora_cita_actualizacion': res[17] if len(res) > 17 else None,
            'cita_id_a_modificar': res[18] if len(res) > 18 else None,
            'platform': res[19] if len(res) > 19 else None
        }
        estados_usuarios[user_id] = estado
        if estado.get('platform'):
            log(f"📱 Platform recuperado de DB para {user_id}: {estado['platform']}")
        if not estado['propiedades_filtradas'] and estado['operacion_seleccionada'] == 'todas':
            log(f"🔄 [GLOBAL] Recargando propiedades desde cache", user_id=user_id)
            estado['propiedades_filtradas'] = cargar_propiedades_cached()
        return estado
    
    # 2. Fallback a caché en memoria solo si la DB falló
    cached_state = estados_usuarios.get(user_id)
    if cached_state:
        log(f"🔄 Usando estado desde caché (DB no disponible)", user_id=user_id)
        return cached_state
            
    # 3. Si no existe en ningún lado, crear nuevo
    estado_nuevo = {
        'paso': 'menu_principal',
        'operacion_seleccionada': None,
        'propiedades_filtradas': [],
        'ultimo_indice_preguntado': None,
        'tipo_seleccionado': None,
        'ambientes_seleccionados': None,
        'timestamp': datetime.now().isoformat(),
        'platform': None,
        'data': {
            'mensajes_recientes': []
        }
    }
    estados_usuarios[user_id] = estado_nuevo
    return estado_nuevo


def actualizar_estado_usuario(user_id, estado, conn=None):
    """Actualiza el estado de un usuario en PostgreSQL y en caché"""
    # Actualizar caché primero
    estados_usuarios[user_id] = estado

    def _upsert(c):
        try:
            cursor = c.cursor()
            propiedades_filtradas = json.dumps(estado.get('propiedades_filtradas', []))
            horarios_disponibles = json.dumps(estado.get('horarios_disponibles', []))
            data = json.dumps(estado.get('data', {}))
            cita_seleccionada_modificar = json.dumps(estado.get('cita_seleccionada_modificar', {}))
            citas_para_modificar = json.dumps(estado.get('citas_para_modificar', []))
            cursor.execute("""
                INSERT INTO crm.user_states (
                    user_id, paso, operacion_seleccionada, propiedades_filtradas,
                    ultimo_indice_preguntado, nombre_cliente, email_cliente,
                    fecha_cita, hora_cita, horarios_disponibles, data,
                    tipo_seleccionado, ambientes_seleccionados, timestamp,
                    ultima_accion, cita_seleccionada_modificar, citas_para_modificar,
                    fecha_cita_actualizacion, hora_cita_actualizacion, cita_id_a_modificar,
                    platform
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    paso = EXCLUDED.paso,
                    operacion_seleccionada = EXCLUDED.operacion_seleccionada,
                    propiedades_filtradas = EXCLUDED.propiedades_filtradas,
                    ultimo_indice_preguntado = EXCLUDED.ultimo_indice_preguntado,
                    nombre_cliente = EXCLUDED.nombre_cliente,
                    email_cliente = EXCLUDED.email_cliente,
                    fecha_cita = EXCLUDED.fecha_cita,
                    hora_cita = EXCLUDED.hora_cita,
                    horarios_disponibles = EXCLUDED.horarios_disponibles,
                    data = EXCLUDED.data,
                    tipo_seleccionado = EXCLUDED.tipo_seleccionado,
                    ambientes_seleccionados = EXCLUDED.ambientes_seleccionados,
                    timestamp = EXCLUDED.timestamp,
                    ultima_accion = EXCLUDED.ultima_accion,
                    cita_seleccionada_modificar = EXCLUDED.cita_seleccionada_modificar,
                    citas_para_modificar = EXCLUDED.citas_para_modificar,
                    fecha_cita_actualizacion = EXCLUDED.fecha_cita_actualizacion,
                    hora_cita_actualizacion = EXCLUDED.hora_cita_actualizacion,
                    cita_id_a_modificar = EXCLUDED.cita_id_a_modificar,
                    platform = EXCLUDED.platform
            """, (
                str(user_id),
                estado.get('paso', 'menu_principal'),
                estado.get('operacion_seleccionada'),
                propiedades_filtradas,
                estado.get('ultimo_indice_preguntado'),
                estado.get('nombre_cliente'),
                estado.get('email_cliente'),
                estado.get('fecha_cita'),
                estado.get('hora_cita'),
                horarios_disponibles,
                data,
                estado.get('tipo_seleccionado'),
                estado.get('ambientes_seleccionados'),
                estado.get('timestamp', datetime.now().isoformat()),
                estado.get('ultima_accion'),
                cita_seleccionada_modificar,
                citas_para_modificar,
                estado.get('fecha_cita_actualizacion'),
                estado.get('hora_cita_actualizacion'),
                estado.get('cita_id_a_modificar'),
                estado.get('platform')
            ))
            c.commit()
            log(f"✅ Estado persistido en DB (paso: {estado.get('paso')})", user_id=user_id)
        except Exception as e:
            log(f"⚠️ Error actualizando estado en DB: {e}", "WARNING", user_id=user_id)
            try:
                c.rollback()
            except Exception:
                pass

    if conn:
        _upsert(conn)
    else:
        with db_session() as new_conn:
            if new_conn:
                _upsert(new_conn)


def registrar_lead(user_id, propiedad_id, accion, detalle=""):
    from whatsapp_api import notificar_agente
    """Registra una interacción de lead en PostgreSQL (y solo usa leads.json como fallback si DB falla)."""
    try:
        log(f"📝 INICIANDO registrar_lead: {user_id}, {propiedad_id}, {accion}")
        
        # Obtener nombre de propiedad
        nombre_propiedad = "Propiedad desconocida"
        propiedades = cargar_propiedades_cached()
        propiedad = next((p for p in propiedades if p.get('id_temporal') == propiedad_id), None)
        if propiedad:
            nombre_propiedad = propiedad.get('titulo', 'Propiedad sin título')
        
        # 1. GUARDAR EN POSTGRESQL (fuente única de verdad)
        log("🔄 INICIANDO GUARDADO EN POSTGRESQL...")
        
        # Obtener el nombre del usuario desde su estado
        estado_usuario = obtener_estado_usuario(user_id)
        nombre_usuario_bd = estado_usuario.get('nombre_cliente', '')
        
        # Extraer nombre del cliente si está en el detalle (prioridad alta si viene específico para esta accion)
        nombre_cliente = "Cliente WhatsApp"
        
        if nombre_usuario_bd and nombre_usuario_bd.lower() != 'ninguno':
            nombre_cliente = nombre_usuario_bd
            
        if "Nombre:" in detalle:
            try:
                nombre_partes = detalle.split("Nombre:")[1].strip()
                if " - " in nombre_partes:
                    nombre_extraido = nombre_partes.split(" - ")[0]
                else:
                    nombre_extraido = nombre_partes
                if nombre_extraido and nombre_extraido.lower() != 'ninguno':
                    nombre_cliente = nombre_extraido
            except:
                pass
                

        # Si sigue siendo genérico, intentar usar el nombre real del estado
        if nombre_cliente in ("Cliente WhatsApp", "") and len(str(user_id)) >= 4:
            # Primero intentar recuperar el nombre real desde la DB
            try:
                conn_check = get_db_connection()
                if conn_check:
                    cur = conn_check.cursor()
                    cur.execute("SELECT nombre FROM core.personas WHERE telefono = %s", (str(user_id),))
                    row = cur.fetchone()
                    cur.close()
                    conn_check.close()
                    if row and row[0] and not row[0].startswith('Cliente ') and not row[0].startswith('Usuario '):
                        nombre_cliente = row[0]
                    else:
                        nombre_cliente = f"Cliente {str(user_id)[-4:]}"
                else:
                    nombre_cliente = f"Cliente {str(user_id)[-4:]}"
            except Exception as e:
                log(f"⚠️ Error recuperando nombre real para {user_id}: {e}", "WARNING")
                nombre_cliente = f"Cliente {str(user_id)[-4:]}"
        
        detalles_completos = f"{detalle} | Propiedad: {nombre_propiedad} (ID: {propiedad_id})"
        
        # Llamar a guardar_en_postgresql DIRECTAMENTE
        log(f"📤 Enviando a PostgreSQL: {user_id}, {nombre_cliente}, {accion}")
        
        lead_id_pg = guardar_en_postgresql(
            telefono=user_id,
            nombre=nombre_cliente,
            accion=accion,
            detalles=detalles_completos,
            propiedad_id=propiedad_id,
            propiedad_titulo=nombre_propiedad if nombre_propiedad != "Propiedad desconocida" else None
        )
        
        if lead_id_pg:
            log(f"✅ ✅ ✅ LEAD GUARDADO EN POSTGRESQL: ID {lead_id_pg}")
        else:
            log("⚠️ Lead NO guardado en PostgreSQL — guardando respaldo en leads.json", "WARNING")
            leads = []
            if os.path.exists(LEADS_FILE):
                try:
                    with open(LEADS_FILE, 'r', encoding='utf-8') as f:
                        leads = json.load(f)
                except Exception as e:
                    log(f"⚠️ Error cargando leads existentes: {e}. Se iniciará lista nueva para evitar pérdida de datos.")
            leads.append({
                'timestamp': datetime.now().isoformat(),
                'user_id': user_id,
                'propiedad_id': propiedad_id,
                'accion': accion,
                'detalle': detalle,
                'propiedad_nombre': nombre_propiedad
            })
            save_json_atomic(LEADS_FILE, leads)
            log(f"✅ Lead guardado en fallback JSON: {user_id} - {accion}")
            
    except Exception as e:
        log(f"🔥 ERROR CRÍTICO en registrar_lead: {e}")
        import traceback
        log(f"🔍 TRACEBACK COMPLETO:\n{traceback.format_exc()}")


def obtener_todas_citas_usuario(user_id):
    """Obtiene todas las citas activas de un usuario desde PostgreSQL"""
    conn = None
    try:
        conn = get_db_connection()
        if not conn: return []
        cursor = conn.cursor()
        
        # Buscar por user_id o telefono. Excluir canceladas.
        # Ordenar por fecha y hora ascendente.
        cursor.execute("""
            SELECT id, nombre, fecha_cita, hora_cita, propiedad_id, estado, notas, telefono
            FROM crm.citas
            WHERE (telefono = %s OR user_id = %s)
            AND estado != 'cancelada'
            AND (fecha_cita >= CURRENT_DATE OR estado = 'pendiente')
            ORDER BY fecha_cita ASC, hora_cita ASC
        """, (user_id, user_id))
        
        rows = cursor.fetchall()
        citas = []
        for res in rows:
            citas.append({
                'id': res[0],
                'nombre': res[1],
                'fecha': res[2].strftime("%Y-%m-%d") if res[2] and hasattr(res[2], 'strftime') else str(res[2] or ''),
                'hora': res[3],
                'propiedad_id': res[4],
                'estado': res[5],
                'notas': res[6],
                'telefono': res[7]
            })
        return citas
    except Exception as e:
        log(f"❌ Error obteniendo todas las citas de DB: {e}", "ERROR")
        return []
    finally:
        if conn: conn.close()


def buscar_cita_activa_usuario(user_id):
    """Busca la cita más próxima y activa de un usuario"""
    conn = None
    try:
        conn = get_db_connection()
        if not conn: return None
        cursor = conn.cursor()
        
        # Buscar cita pendiente para mañana o hoy
        cursor.execute("""
            SELECT id, nombre, fecha_cita, hora_cita, propiedad_id, estado, notas, telefono
            FROM crm.citas
            WHERE (telefono = %s OR user_id = %s)
            AND estado = 'pendiente'
            AND fecha_cita >= CURRENT_DATE
            ORDER BY fecha_cita ASC, hora_cita ASC
            LIMIT 1
        """, (user_id, user_id))
        
        res = cursor.fetchone()
        if res:
            return {
                'id': res[0],
                'nombre': res[1],
                'fecha': res[2].strftime("%Y-%m-%d"),
                'hora': res[3],
                'propiedad_id': res[4],
                'estado': res[5],
                'notas': res[6],
                'telefono': res[7]
            }
        return None
    except Exception as e:
        log(f"❌ Error buscando cita activa: {e}", "ERROR")
        return None
    finally:
        if conn: conn.close()


def buscar_cita_por_id(cita_id):
    """Busca una cita específica por su ID"""
    conn = None
    try:
        conn = get_db_connection()
        if not conn:
            return None
        
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id, nombre, fecha_cita, hora_cita, propiedad_id, estado, notas, telefono
            FROM crm.citas
            WHERE id = %s
        """, (cita_id,))
        
        res = cursor.fetchone()
        cursor.close()
        conn.close()
        
        if res:
            return {
                'id': res[0],
                'nombre': res[1],
                'fecha': res[2].strftime('%Y-%m-%d') if hasattr(res[2], 'strftime') else res[2],
                'hora': res[3],
                'propiedad_id': res[4],
                'estado': res[5],
                'notas': res[6],
                'telefono': res[7]
            }
        return None
        
    except Exception as e:
        log(f"❌ Error buscando cita por ID {cita_id}: {e}")
        return None


def cargar_citas():
    """Carga las citas existentes desde el archivo JSON"""
    try:
        if os.path.exists(CITAS_FILE):
            with open(CITAS_FILE, 'r', encoding='utf-8') as f:
                citas = json.load(f)
                if not isinstance(citas, list):
                    log(f"⚠️ Formato inválido en {CITAS_FILE}")
                    return []
                for cita in citas:
                    if 'telefono' not in cita and 'user_id' in cita:
                        cita['telefono'] = cita['user_id']
                    if 'notas' not in cita:
                        cita['notas'] = 'Sin notas'
                return citas
        return []
    except Exception as e:
        log(f"❌ Error cargando citas: {e}")
        return []  # Retorna lista vacía en caso de error


def guardar_citas(citas):
    """Guarda las citas en el archivo JSON"""
    if citas is None:
        log("⚠️ Intento de guardar citas siendo None, operación cancelada.")
        return False
    return save_json_atomic(CITAS_FILE, citas)


def actualizar_cita_db(cita_id, nuevo_estado=None, nuevas_notas=None, nueva_fecha=None, nueva_hora=None):
    """
    Actualiza una cita en PostgreSQL y JSON.
    Parámetros opcionales: estado, notas, fecha_cita, hora_cita
    """
    conn = None
    try:
        # 1. Actualizar PostgreSQL
        conn = get_db_connection()
        if conn:
            cursor = conn.cursor()
            
            # Construir dinámicamente el UPDATE con los campos que cambian
            campos = []
            valores = []
            
            if nuevo_estado:
                campos.append("estado = %s")
                valores.append(nuevo_estado)
            if nuevas_notas:
                campos.append("notas = %s")
                valores.append(nuevas_notas)
            if nueva_fecha:
                campos.append("fecha_cita = %s")
                valores.append(nueva_fecha)
            if nueva_hora:
                campos.append("hora_cita = %s")
                valores.append(nueva_hora)
            
            if campos:  # Solo ejecutar si hay algo que actualizar
                campos.append("modificacion = NOW()")
                
                # 🛑 IMPORTANTE: Solo intentar UPDATE en DB si el ID es numérico (SERIAL)
                if str(cita_id).isdigit():
                    try:
                        query = f"UPDATE crm.citas SET {', '.join(campos)} WHERE id = %s"
                        valores.append(int(cita_id))
                        
                        log(f"🛠️ Ejecutando SQL: {query} con valores {valores}")
                        cursor.execute(query, tuple(valores))
                        conn.commit()
                        log(f"✅ Cita {cita_id} actualizada en PostgreSQL")
                    except Exception as sql_err:
                        log(f"🔥 ERROR SQL en actualizar_cita_db: {sql_err}", "ERROR")
                        conn.rollback()
                        return False # Retornar False para que el bot avise al usuario
                else:
                    log(f"ℹ️ Cita {cita_id} tiene formato no numérico. Se actualizará solo en JSON.")
        
        # 2. Actualizar JSON (para mantener sincronía) y buscar datos para fallback en DB
        citas = cargar_citas()
        datos_cita_json = {}
        if citas is not None:
            for c in citas:
                # 🔍 COMPARACIÓN FLEXIBLE
                match_id = (str(c.get('id')) == str(cita_id) or c.get('id') == cita_id)
                
                if match_id:
                    # Guardamos los datos actuales para el fallback de DB si es necesario
                    datos_cita_json = {
                        'telefono': c.get('telefono'),
                        'fecha': c.get('fecha'),
                        'hora': c.get('hora')
                    }
                    
                    if nuevo_estado: 
                        c['estado'] = nuevo_estado
                    if nuevas_notas: 
                        c['notas'] = nuevas_notas
                    if nueva_fecha:
                        c['fecha'] = nueva_fecha
                    if nueva_hora:
                        c['hora'] = nueva_hora
                    c['ultima_actualizacion'] = datetime.now().isoformat()
                    break
            guardar_citas(citas)
        else:
            log(f"⚠️ No se pudo cargar JSON de citas para ID {cita_id}")

        # 3. FALLBACK DE DB: Si el ID no era numérico pero encontramos la cita en JSON,
        # intentamos actualizar la DB usando los datos de búsqueda (Teléfono + Fecha + Hora)
        if not str(cita_id).isdigit() and datos_cita_json and conn:
            try:
                cursor = conn.cursor()
                log(f"🔍 Sincronizando cambio a DB por búsqueda (Tel: {datos_cita_json['telefono']}, Fecha: {datos_cita_json['fecha']})")
                
                # Construir consulta de actualización por coincidencia de datos
                campos_fall = []
                valores_fall = []
                if nuevo_estado:
                    campos_fall.append("estado = %s")
                    valores_fall.append(nuevo_estado)
                if nuevas_notas:
                    campos_fall.append("notas = %s")
                    valores_fall.append(nuevas_notas)
                if nueva_fecha:
                    campos_fall.append("fecha_cita = %s")
                    valores_fall.append(nueva_fecha)
                if nueva_hora:
                    campos_fall.append("hora_cita = %s")
                    valores_fall.append(nueva_hora)
                
                if campos_fall:
                    campos_fall.append("modificacion = NOW()")
                    query_fall = f"UPDATE crm.citas SET {', '.join(campos_fall)} WHERE telefono LIKE %s AND fecha_cita = %s AND hora_cita = %s"
                    # Usar LIKE con % para ser flexibles con el formato del teléfono
                    tel_search = f"%{datos_cita_json['telefono'][-8:]}"
                    valores_fall.extend([tel_search, datos_cita_json['fecha'], datos_cita_json['hora']])
                    
                    cursor.execute(query_fall, tuple(valores_fall))
                    conn.commit()
                    if cursor.rowcount > 0:
                        log(f"✅ Sincronización exitosa en DB por búsqueda ({cursor.rowcount} filas)")
                    else:
                        log(f"⚠️ No se encontró registro coincidente en DB para sincronizar ID {cita_id}")
            except Exception as e_fall:
                log(f"⚠️ Error en fallback de sincronización DB: {e_fall}")

        return True
    except Exception as e:
        log(f"❌ Error actualizando cita: {e}", "ERROR")
        return False
    finally:
        if conn: conn.close()


@lru_cache(maxsize=128)
def cargar_propiedades_cached():
    """Carga propiedades con caché para mejor rendimiento"""
    return cargar_propiedades()


def cargar_propiedades():
    """Carga las propiedades desde el archivo JSON con validación"""
    try:
        if not os.path.exists(PROPIEDADES_FILE):
            log(f"❌ Archivo {PROPIEDADES_FILE} no encontrado")
            return []
            
        with open(PROPIEDADES_FILE, 'r', encoding='utf-8') as f:
            propiedades = json.load(f)
        
        # Validar estructura de propiedades
        propiedades_validadas = []
        for prop in propiedades:
            # Asegurar campos mínimos
            if 'id_temporal' not in prop:
                prop['id_temporal'] = f"prop_{len(propiedades_validadas)+1:04d}"
            if 'titulo' not in prop:
                prop['titulo'] = 'Propiedad sin título'
            if 'precio' not in prop:
                prop['precio'] = 0
            if 'moneda_precio' not in prop:
                prop['moneda_precio'] = 'USD'
            
            propiedades_validadas.append(prop)
        
        log(f"✅ Cargadas {len(propiedades_validadas)} propiedades desde {PROPIEDADES_FILE}")
        return propiedades_validadas
        
    except json.JSONDecodeError as e:
        log(f"❌ Error al leer JSON: {e}")
        return []
    except Exception as e:
        log(f"❌ Error inesperado cargando propiedades: {e}")
        return []


def registrar_mensaje_procesado(message_id):
    """Devuelve True si es nuevo (procesar), False si ya existía (ignorar)."""
    try:
        conn = get_db_connection()
        if not conn:
            log(f"⚠️ Sin DB, no puedo verificar duplicado {message_id}. Procesando igual.")
            return True   # ← IMPORTANTE: procesar aunque no haya DB
        
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO crm.processed_messages (message_id) 
            VALUES (%s)
            ON CONFLICT (message_id) DO NOTHING
            RETURNING message_id
        """, (message_id,))
        inserted = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()
        return inserted is not None   # True = nuevo, False = duplicado
    except Exception as e:
        log(f"❌ Error en registrar_mensaje_procesado({message_id}): {e}", "ERROR")
        return True   # ← Si falla la DB, mejor procesar que perder el mensaje
    
# ============================================================
# INTEGRACIÓN CON core / crm (personas, conversaciones, mensajes)
# ============================================================

def upsert_persona(nombre, telefono, origen='whatsapp', conn=None):
    """
    Crea o actualiza una persona en core.personas.
    Preserva el nombre real si el nuevo nombre es placeholder ('Usuario ...').
    Devuelve persona_id (int) o None si falla.
    """
    if not telefono:
        return None
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return None
        cursor = conn.cursor()
        nombre_limpio = (nombre or '').strip() or f'Cliente {str(telefono)[-4:]}'
        cursor.execute("""
            INSERT INTO core.personas (nombre, telefono, origen, created_at, updated_at)
            VALUES (%s, %s, %s, NOW(), NOW())
            ON CONFLICT (telefono) DO UPDATE
              SET nombre = CASE
                      WHEN LEFT(EXCLUDED.nombre, 8) = 'Usuario ' THEN core.personas.nombre
                      WHEN LEFT(EXCLUDED.nombre, 8) = 'Cliente ' THEN core.personas.nombre
                      ELSE EXCLUDED.nombre
                  END,
                  updated_at = NOW()
            RETURNING id
        """, (nombre_limpio, telefono, origen))
        row = cursor.fetchone()
        if not row:
            # No debería pasar con ON CONFLICT DO UPDATE, pero por las dudas
            log(f"⚠️ upsert_persona: RETURNING sin filas para tel={telefono}", "WARNING")
            conn.rollback()
            return None
        persona_id = row[0]
        conn.commit()
        log(f"✅ upsert_persona: id={persona_id}, tel={telefono}, nombre={nombre_limpio}")
        return persona_id
    except Exception as e:
        log(f"❌ Error en upsert_persona({telefono}): {e}", "ERROR")
        if conn: conn.rollback()
        return None
    finally:
        if owns_conn and conn: conn.close()


def crear_conversacion(user_id, persona_id=None, plataforma='whatsapp', conn=None):
    """
    Crea o recupera una conversación por user_id en crm.conversaciones.
    Requiere UNIQUE en crm.conversaciones.user_id.
    Devuelve conversacion_id (int) o None si falla.
    """
    if not user_id:
        return None
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return None
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO crm.conversaciones (user_id, persona_id, plataforma, estado, iniciada_en)
            VALUES (%s, %s, %s, 'activa', NOW())
            ON CONFLICT (user_id) DO UPDATE
              SET persona_id = COALESCE(EXCLUDED.persona_id, crm.conversaciones.persona_id),
                  estado = 'activa'
            RETURNING id
        """, (user_id, persona_id, plataforma))
        conv_id = cursor.fetchone()[0]
        conn.commit()
        log(f"✅ crear_conversacion: id={conv_id}, user_id={user_id}, persona_id={persona_id}")
        return conv_id
    except Exception as e:
        log(f"❌ Error en crear_conversacion({user_id}): {e}", "ERROR")
        if conn: conn.rollback()
        return None
    finally:
        if owns_conn and conn: conn.close()


def guardar_mensaje(conversacion_id, direccion, contenido, tipo='texto', metadata=None, conn=None):
    """
    Registra un mensaje individual en crm.mensajes.
    direccion: 'in' (del usuario) | 'out' (del bot)
    Devuelve message_id (int) o None si falla.
    """
    if not conversacion_id:
        return None
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return None
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO crm.mensajes (conversacion_id, direccion, contenido, tipo, enviado_en, metadata)
            VALUES (%s, %s, %s, %s, NOW(), %s)
            RETURNING id
        """, (conversacion_id, direccion, contenido, tipo, json.dumps(metadata or {})))
        msg_id = cursor.fetchone()[0]
        conn.commit()
        return msg_id
    except Exception as e:
        log(f"❌ Error en guardar_mensaje({conversacion_id}): {e}", "ERROR")
        if conn: conn.rollback()
        return None
    finally:
        if owns_conn and conn: conn.close()


def vincular_persona_a_conversacion_y_leads(conversacion_id, persona_id, telefono, conn=None):
    """
    Vincula la conversación y todos los leads huérfanos de ese teléfono a la persona.
    """
    if not persona_id or not telefono:
        return
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return
        cursor = conn.cursor()
        if conversacion_id:
            cursor.execute("""
                UPDATE crm.conversaciones
                SET persona_id = %s
                WHERE id = %s AND persona_id IS NULL
            """, (persona_id, conversacion_id))
        cursor.execute("""
            UPDATE crm.leads
            SET persona_id = %s
            WHERE telefono = %s AND persona_id IS NULL
        """, (persona_id, telefono))
        conn.commit()
        log(f"✅ Vínculo persona {persona_id} → conv {conversacion_id} + leads de {telefono}")
    except Exception as e:
        log(f"❌ Error vinculando: {e}", "ERROR")
        if conn: conn.rollback()
    finally:
        if owns_conn and conn: conn.close()


# ============================================================
# PERSISTENCIA UNIFICADA DE BARRIOS Y MERCADO (core.barrios_datos)
# ============================================================

def deduplicar_propiedades_scraping(scraped_data):
    """Elimina propiedades duplicadas (por url, o titulo+direccion+precio) dentro de un payload de scraping."""
    if not isinstance(scraped_data, dict):
        return scraped_data
    data_block = scraped_data.get('data')
    if not isinstance(data_block, dict):
        return scraped_data
    props = data_block.get('properties')
    if not isinstance(props, list):
        return scraped_data

    vistos = set()
    unicas = []
    for p in props:
        if not isinstance(p, dict):
            continue
        clave = (p.get('url') or '').strip().lower()
        if not clave:
            clave = f"{str(p.get('title', '')).strip().lower()}|{str(p.get('address', '')).strip().lower()}|{p.get('price')}"
        if clave in vistos:
            continue
        vistos.add(clave)
        unicas.append(p)

    data_block['properties'] = unicas
    data_block['sample_size'] = len(unicas)
    return scraped_data


def asegurar_tabla_barrios_datos(conn=None):
    """Crea la tabla core.barrios_datos si no existe (idempotente)."""
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return False
        cursor = conn.cursor()
        cursor.execute("""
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
        """)
        conn.commit()
        cursor.close()
        return True
    except Exception as e:
        log(f"❌ Error asegurando core.barrios_datos: {e}", "ERROR")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def upsert_barrio_dato(barrio, tipo_dato, clave, payload, conn=None):
    """Inserta o actualiza un registro en core.barrios_datos."""
    if not barrio or not tipo_dato or not clave:
        return False
    barrio_norm = str(barrio).strip().lower()
    tipo_norm = str(tipo_dato).strip().lower()
    clave_norm = str(clave).strip().lower()
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return False
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO core.barrios_datos (barrio, tipo_dato, clave, payload, updated_at)
            VALUES (%s, %s, %s, %s::jsonb, NOW())
            ON CONFLICT (barrio, tipo_dato, clave) DO UPDATE SET
                payload = EXCLUDED.payload,
                updated_at = NOW()
        """, (barrio_norm, tipo_norm, clave_norm, json.dumps(payload, ensure_ascii=False)))
        conn.commit()
        cursor.close()
        return True
    except Exception as e:
        log(f"❌ Error en upsert_barrio_dato({barrio_norm}, {tipo_norm}, {clave_norm}): {e}", "ERROR")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        return False
    finally:
        if owns_conn and conn:
            conn.close()


def obtener_barrios_datos(tipo_dato, barrio=None, clave=None, conn=None):
    """Devuelve filas [(barrio, clave, payload, updated_at), ...] desde core.barrios_datos."""
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return None
        cursor = conn.cursor()
        conditions = ["tipo_dato = %s"]
        params = [str(tipo_dato).strip().lower()]
        if barrio:
            conditions.append("barrio = %s")
            params.append(str(barrio).strip().lower())
        if clave:
            conditions.append("clave = %s")
            params.append(str(clave).strip().lower())
        sql = f"""
            SELECT barrio, clave, payload, updated_at
            FROM core.barrios_datos
            WHERE {' AND '.join(conditions)}
            ORDER BY updated_at DESC, barrio ASC
        """
        cursor.execute(sql, tuple(params))
        rows = cursor.fetchall()
        cursor.close()
        return rows
    except Exception as e:
        log(f"⚠️ Error leyendo core.barrios_datos ({tipo_dato}): {e}", "WARNING")
        return None
    finally:
        if owns_conn and conn:
            conn.close()


def eliminar_barrio_dato(barrio, tipo_dato='entorno', clave='general', conn=None):
    """Elimina un registro de core.barrios_datos. Devuelve True si borró fila."""
    if not barrio:
        return False
    owns_conn = conn is None
    try:
        if owns_conn:
            conn = get_db_connection()
        if not conn:
            return False
        cursor = conn.cursor()
        cursor.execute("""
            DELETE FROM core.barrios_datos
            WHERE barrio = %s AND tipo_dato = %s AND clave = %s
            RETURNING id
        """, (str(barrio).strip().lower(), str(tipo_dato).strip().lower(), str(clave).strip().lower()))
        deleted = cursor.fetchone() is not None
        conn.commit()
        cursor.close()
        return deleted
    except Exception as e:
        log(f"❌ Error eliminando core.barrios_datos ({barrio}): {e}", "ERROR")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        return False
    finally:
        if owns_conn and conn:
            conn.close()


