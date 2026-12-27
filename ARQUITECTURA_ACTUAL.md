# Arquitectura Actual del Sistema — Dante Propiedades (`API_Meta`)

> **Última actualización:** 2026-12-27  
> **Propósito:** Fuente única de verdad para cualquier agente o desarrollador que trabaje en este repositorio.

---

## 1. Visión general

Ecosistema inmobiliario omnicanal que converge en una única base de datos **PostgreSQL (Neon, `neondb`)**:

- **Bot omnicanal (este repo, desplegado en Render `meta-rjpb.onrender.com`):** WhatsApp Business, Facebook Messenger e Instagram Direct vía `POST /webhook` ([main.py](main.py)).
- **Sitio web e IA (`dantepropiedades.com.ar`, repo separado):** formularios web y chat IA que escriben en `core.personas`, `dante.formularios` y `dante.consultas_chat`. Consume la info barrial del CRM vía `GET /api/public/barrios` y `GET /api/public/barrios/<nombre>`.
- **Panel CRM ([admin.html](admin.html)):** gestión de citas, leads, contactos web, consultas chat, precios por barrio, análisis de mercado, entorno/barrios con IA y fichas PDF.

---

## 2. Base de datos PostgreSQL (Neon)

El schema `public` está **eliminado**. **Calificar siempre** las consultas con `core.`, `crm.` o `dante.` (no depender del `search_path`, ya que PgBouncer en Neon no soporta `options` de startup).

| Schema | Tablas / Vistas activas | Uso |
| :--- | :--- | :--- |
| **`core`** | `core.personas`, `core.propiedades`, `core.ubicaciones`, **`core.barrios_datos`**, vista `core.interacciones` | Datos maestros, info barrial/mercado unificada en JSONB e historial unificado multicanal |
| **`crm`** | `crm.conversaciones`, `crm.mensajes`, `crm.leads`, `crm.citas`, `crm.busquedas`, `crm.user_states`, `crm.processed_messages`, `crm.recordatorios_log` | Operación del bot omnicanal y CRM |
| **`dante`** | `dante.formularios`, `dante.consultas_chat`, vista `dante.contactos` | Formularios web, consultas IA y vista de contactos |

### `core.barrios_datos` (unificación de barrios y mercado)
Reemplaza la escritura efímera en Render de `entorno.json`, `precios_barrios.json` y `scraping.json`:
```sql
CREATE TABLE IF NOT EXISTS core.barrios_datos (
    id SERIAL PRIMARY KEY,
    barrio VARCHAR(100) NOT NULL,
    tipo_dato VARCHAR(30) NOT NULL,   -- 'entorno' | 'precios' | 'scraping'
    clave VARCHAR(120) NOT NULL,      -- 'general' | '{operacion}_{tipo}'
    payload JSONB NOT NULL,
    updated_at TIMESTAMP DEFAULT NOW(),
    UNIQUE (barrio, tipo_dato, clave)
);
```
- `entorno` / `general`: ficha cualitativa del barrio (editable y regenerable con Gemini IA desde el CRM).
- `precios` / `{operacion}_{tipo}`: resumen m² usado/nuevo.
- `scraping` / `{operacion}_{tipo}`: último scraping válido (`sample_size > 0`), con propiedades deduplicadas por URL. **Nunca se pisa con un scraping de 0 resultados.**

---

## 3. Archivos principales del repositorio

| Archivo | Responsabilidad |
| :--- | :--- |
| [main.py](main.py) | App Flask, webhook omnicanal, APIs CRM, endpoints de barrios/mercado/públicos, generación/servicio de fichas PDF y `@app.before_request` de seguridad. |
| [database.py](database.py) | Conexión PostgreSQL, `db_session()`, helpers con `conn=None` reutilizable, `core.barrios_datos`, `crm.leads` (con `propiedad_id`/`propiedad_titulo`), `crm.processed_messages`. **`init_db()` NO debe ejecutarse en el camino caliente.** |
| [whatsapp_api.py](whatsapp_api.py) | Envío de mensajes a WhatsApp, Messenger e Instagram. Registra mensajes salientes (`'out'`) en `crm.mensajes` con la **plataforma real** (`whatsapp` / `messenger` / `instagram`). |
| [citas.py](citas.py) | Agendamiento y gestión de citas en `crm.citas` (vincula `persona_id`, `conversacion_id`, `propiedad_id` entero) + Google Calendar. |
| [campana_handlers.py](campana_handlers.py) | Flujo de campaña (`TIPO_MENU=1`). `guardar_lead_campana()` y `guardar_lead_vender()` escriben primero en `crm.leads` y usan `leads.json` **solo como fallback**. |
| [logic/gemini_client.py](logic/gemini_client.py) | Cliente Gemini con rotación de claves. Acepta tanto claves **`AQ.`** (nuevo formato de Google AI Studio) como `AIza`. |
| [config.py](config.py) | Configuración y env vars. Modelo default: `WORKING_MODEL = "gemini-3.8-flash"`. |
| [ficha_pdf_service.py](ficha_pdf_service.py) | Generador de fichas PDF con paleta institucional (`#232deb`, `#1a23b9`, `#10b981`, `#1e293b`), logo `llave.png`, acentos `latin-1`, valor/m², **compresión automática con Pillow** (~399 KB) y **mapa estático** (Google -> Geoapify -> tiles oficiales OSM armados con Pillow + link Google Maps). |
| [generar_fichas_estaticas.py](generar_fichas_estaticas.py) | Script **independiente** (sin `config.py` ni `GEMINI_KEY`) para generar `fichas/FICHA_<ID>.pdf` en local tomando datos de Neon (o fallback JSON). |
| [migrar_barrios_datos.py](migrar_barrios_datos.py) | Script **independiente** idempotente para crear y poblar `core.barrios_datos` desde `entorno.json`, `precios_barrios.json` y `scraping.json`. |
| [admin.html](admin.html) | Panel unificado. Envía la clave por header `X-Admin-Key` (no en la URL de cada `fetch`). |

> **Nota:** Módulos como `dante_admin.py`, `app_dante.py`, `portal_ia.py`, `tasaciones.py`, `sincronizar_calendar.py`, `recordatorio_citas.py` y `seguimiento_citas.py` se conservan intactos aunque algunos flujos no se usen actualmente.

---

## 4. Seguridad y autenticación

- **`_is_admin_authorized()`** en [main.py](main.py) valida la clave (`ADMIN_KEY`) en tiempo constante (`hmac.compare_digest`) aceptando en orden:
  1. Header `X-Admin-Key: <key>` *(usado por `admin.html`)*
  2. Header `Authorization: Bearer <key>`
  3. Query string `?key=<key>` *(retrocompatible con cron jobs / enlaces)*
- **`@app.before_request` (`proteger_rutas_debug`)** bloquea con `403` cualquier acceso sin clave a `/debug*`, `/test*`, `/fix-db-direct`, `/check-code` y `/token-status`.

---

## 5. Endpoints clave

### Públicos (sin clave)
- `GET /health` — estado del servicio.
- `GET/POST /webhook` — recepción omnicanal Meta (WA / Messenger / IG).
- `GET /fichas/<prop_id>` — sirve el PDF estático `fichas/FICHA_<ID>.pdf`.
- `GET /api/catalog/feed` — feed de catálogo Meta.
- `GET /api/public/barrios` y `GET /api/public/barrios/<nombre>` — CORS abierto, devuelve entorno + precios m² desde `core.barrios_datos` para `dantepropiedades.com.ar`.

### CRM / Admin (protegidos con `X-Admin-Key` / `Bearer` / `?key=`)
- `GET/PUT/DELETE /api/leads`, `GET/POST/PUT/DELETE /api/citas`
- `GET/PUT/DELETE /api/contactos-web` *(optimizado con CTEs + `LEFT JOIN`)*
- `GET /api/personas/<persona_id>/historial` *(lee vista `core.interacciones`)*
- `GET /api/consultas-chat`, `PUT /api/consultas-chat/<id>/nota`, `DELETE /api/consultas-chat/<id>` *(incluye fallback por email si `consultas_chat.persona_id` es `NULL`)*
- `GET/POST /api/barrios`, `GET/PUT/DELETE /api/barrios/<nombre>`, `POST /api/barrios/<nombre>/regenerate` *(Gemini IA REST con header `x-goog-api-key` y modelos `gemini-3.8-flash` -> `gemini-3.5-flash-lite`)*, `GET /api/barrios/generate-json`
- `GET /api/market/precios-barrios`, `GET /api/market/status`, `GET /api/market/stats`, `POST/GET /api/market/run-scrape`
- `GET /api/propiedades/<prop_id>/ficha-pdf?entorno=1&mapa=1&regenerar=0&download=0`
- `GET /api/exportar/unificado`, `GET /api/exportar/leads`, `GET /api/exportar/citas`

---

## 6. Flujo de Entorno/Barrios y Fichas PDF

1. **Entorno / Barrios** edita o regenera con Gemini IA → guarda **en Neon (`core.barrios_datos`)**.
2. **Propiedades → `📄 Ficha PDF`** → sirve rápido `fichas/FICHA_<ID>.pdf` si ya existe (o lo genera al vuelo).
3. **Propiedades → `🔄 Regenerar`** → llama con `?regenerar=1`, lee los datos actuales de **Neon**, sobrescribe `fichas/FICHA_<ID>.pdf` en el servidor (con `Cache-Control: no-store`) y **muestra un banner amarillo de advertencia** recordando bajarla/regenerarla localmente y subirla a GitHub (`API_Meta` y `dantepropiedades.com.ar`, Opción 2).
4. Los archivos estáticos van **siempre en `fichas/`** (nunca en `imgs/`, reservado para fotos).

---

## 7. Convenciones críticas y notas para futuros agentes

- **Pruebas multi-cliente con un mismo número:** durante las pruebas se usa un solo teléfono para varios clientes ficticios. **No activar fusión/normalización automática destructiva por teléfono en `core.personas`** hasta pasar a producción.
- **Claves Gemini:** Google AI Studio emite actualmente claves con prefijo **`AQ.`**. Enviar siempre por header **`x-goog-api-key`** (no solo `?key=`) y usar modelos vigentes (`gemini-3.8-flash`, `gemini-3.5-flash-lite`).
- **Rendimiento `/webhook`:** `procesar_mensaje_unificado()` abre una sola conexión con `db_session()` y la pasa por parámetro `conn=req_conn`. Mantener ese patrón.
- **JSON efímeros en Render:** `leads.json` se usa **solo como fallback** si falla PostgreSQL. No agregar nuevas escrituras obligatorias en disco.
- **En el repo web (`dantepropiedades.com.ar`):** cuando el chat IA captura los datos del usuario y obtiene `persona_id`, debe ejecutar `UPDATE dante.consultas_chat SET persona_id = %s WHERE id = ANY(%s) AND persona_id IS NULL`.

---

## 8. Comandos útiles (Windows PowerShell)

```powershell
# Verificar sintaxis Python (usar py -3 si python apunta a Microsoft Store)
py -3 -m py_compile main.py database.py whatsapp_api.py citas.py campana_handlers.py ficha_pdf_service.py generar_fichas_estaticas.py migrar_barrios_datos.py

# Migrar / resincronizar JSONs hacia core.barrios_datos (Neon)
py -3 migrar_barrios_datos.py

# Generar una ficha estática o todas
py -3 generar_fichas_estaticas.py --prop UF002
py -3 generar_fichas_estaticas.py --actualizar-json
```
