import requests
import json
import time
from config import *
from utils import log, normalizar_numero_argentina
from io import BytesIO
from database import registrar_lead, cargar_propiedades_cached, crear_conversacion, guardar_mensaje
from config import ADMIN_NUMBER
from logic.response_builder import WhatsAppResponse


processed_message_ids = set()

def _registrar_mensaje_saliente(user_id, contenido, tipo='texto', plataforma='whatsapp'):
    """
    Registra un mensaje saliente (del bot al usuario) en crm.mensajes.
    Es defensivo: nunca interrumpe el envío si falla.
    """
    try:
        if not user_id or not contenido:
            return
        conv_id = crear_conversacion(user_id, persona_id=None, plataforma=plataforma)
        if conv_id:
            # Truncar contenido a algo razonable para no reventar la DB
            contenido_str = str(contenido)[:4000]
            guardar_mensaje(conv_id, 'out', contenido_str, tipo)
    except Exception as e:
        log(f"⚠️ No se pudo registrar mensaje saliente: {e}", "WARNING")


def send_whatsapp_message(to_number, message_text):
    """Envía un mensaje de WhatsApp usando texto directo"""
    try:
        token_valid, token_info = check_token_validity()
        if not token_valid:
            log("❌ Token inválido - No se puede enviar mensaje", "ERROR")
            return {"status": "error", "error_message": "Token inválido"}
        
        transformed_number = normalizar_numero_argentina(to_number)
        log(f"📤 Enviando mensaje a: {transformed_number}")
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": transformed_number,
            "type": "text",
            "text": {"preview_url": False, "body": message_text}
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            message_id = result.get('messages', [{}])[0].get('id', 'N/A')
            log(f"✅ Mensaje enviado exitosamente - ID: {message_id}")
            
            # ✅ NUEVO: Registrar mensaje saliente
            _registrar_mensaje_saliente(to_number, message_text, 'texto')
            
            return {"status": "success", "message_id": message_id}
        else:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get('error', {}).get('message', 'Error desconocido')
            log(f"❌ Error API WhatsApp: {error_msg}", "ERROR")
            return {"status": "error", "error_message": error_msg}
            
    except Exception as e:
        log(f"🔥 Error inesperado enviando WhatsApp: {str(e)}", "ERROR")
        return {"status": "error", "error": str(e)}


def send_messenger_message(recipient_id, message_text):
    """Envía un mensaje a Facebook Messenger"""
    try:
        log(f"📤 Enviando Messenger a: {recipient_id}")
        url = f"https://graph.facebook.com/v19.0/me/messages"
        headers = {"Content-Type": "application/json"}
        params = {"access_token": FB_PAGE_ACCESS_TOKEN}
        
        payload = {
            "recipient": {"id": recipient_id},
            "message": {"text": message_text}
        }
        
        response = requests.post(url, json=payload, params=params, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            log(f"✅ Mensaje Messenger enviado - ID: {result.get('message_id')}")
            _registrar_mensaje_saliente(recipient_id, message_text, 'texto', plataforma='messenger')
            return {"status": "success", "message_id": result.get('message_id')}
        else:
            error_msg = response.json().get('error', {}).get('message', 'Error desconocido')
            log(f"❌ Error API Messenger: {error_msg}", "ERROR")
            return {"status": "error", "error_message": error_msg}
    except Exception as e:
        log(f"🔥 Error enviando Messenger: {e}", "ERROR")
        return {"status": "error", "error": str(e)}


def send_instagram_message(recipient_id, message_text):
    """Envía un mensaje a Instagram Direct"""
    try:
        log(f"📤 Enviando Instagram a: {recipient_id}")
        url = f"https://graph.facebook.com/v19.0/me/messages"
        headers = {"Content-Type": "application/json"}
        params = {"access_token": IG_ACCESS_TOKEN}
        
        payload = {
            "recipient": {"id": recipient_id},
            "message": {"text": message_text}
        }
        
        response = requests.post(url, json=payload, params=params, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            log(f"✅ Mensaje Instagram enviado - ID: {result.get('message_id')}")
            _registrar_mensaje_saliente(recipient_id, message_text, 'texto', plataforma='instagram')
            return {"status": "success", "message_id": result.get('message_id')}
        else:
            error_msg = response.json().get('error', {}).get('message', 'Error desconocido')
            log(f"❌ Error API Instagram: {error_msg}", "ERROR")
            return {"status": "error", "error_message": error_msg}
    except Exception as e:
        log(f"🔥 Error enviando Instagram: {e}", "ERROR")
        return {"status": "error", "error": str(e)}


def send_message(recipient_id, message_content, platform="whatsapp"):
    """
    Despachador unificado de mensajes.
    Soporta fallback de elementos interactivos para Messenger/Instagram.
    """
    if platform != "whatsapp" and isinstance(message_content, dict):
        text_fallback = ""
        
        if message_content.get("type") == "interactive_buttons":
            text_fallback = f"{message_content.get('header', '')}\n\n{message_content.get('body', '')}\n\n"
            for btn in message_content.get("buttons", []):
                text_fallback += f"• {btn.get('title')}\n"
            text_fallback += f"\n{message_content.get('footer', '')}"
            message_content = text_fallback.strip()
            
        elif message_content.get("type") == "interactive_list":
            text_fallback = f"{message_content.get('body', '')}\n\n"
            for section in message_content.get("sections", []):
                text_fallback += f"*{section.get('title', '')}*\n"
                for row in section.get("rows", []):
                    text_fallback += f"- {row.get('title')}: {row.get('description', '')}\n"
            text_fallback += f"\n{message_content.get('footer', '')}"
            message_content = text_fallback.strip()
            
        elif message_content.get("type") == "text":
            # ✅ PARA MENSAJES DE TIPO TEXTO: extraer solo el body
            message_content = message_content.get("body", "")
    
    if platform == "whatsapp":
        if isinstance(message_content, dict):
            if message_content.get("type") == "interactive_buttons":
                return send_whatsapp_interactive_buttons(
                    recipient_id, message_content["body"], message_content["buttons"],
                    header_text=message_content.get("header"), footer_text=message_content.get("footer")
                )
            elif message_content.get("type") == "interactive_list":
                return send_whatsapp_list_menu(
                    recipient_id, message_content["body"], message_content["button_text"],
                    message_content["sections"], footer_text=message_content.get("footer")
                )
        return send_whatsapp_message(recipient_id, str(message_content))
    
    elif platform == "messenger":
        # ✅ Asegurar que message_content sea solo texto, no un dict
        if isinstance(message_content, dict):
            text_to_send = message_content.get("body", str(message_content))
        else:
            text_to_send = str(message_content)
        return send_messenger_message(recipient_id, text_to_send)
    
    elif platform == "instagram":
        if isinstance(message_content, dict):
            text_to_send = message_content.get("body", str(message_content))
        else:
            text_to_send = str(message_content)
        return send_instagram_message(recipient_id, text_to_send)
    
    return {"status": "error", "error": f"Plataforma {platform} no soportada"}

def send_photos_async(user_id, propiedad_id, base_url):
    """Tarea ejecutada en hilo secundario para enviar fotos"""
    try:
        propiedades = cargar_propiedades_cached()
        propiedad = next((p for p in propiedades if p.get('id_temporal') == propiedad_id), None)
        
        if not propiedad:
            log(f"❌ No se encontró propiedad {propiedad_id}")
            return

        fotos = propiedad.get('fotos', [])
        if not fotos:
            send_whatsapp_message(user_id, "⚠️ No hay fotos disponibles para esta propiedad.")
            return

        send_whatsapp_message(user_id, f"📸 *Enviando {len(fotos)} fotos...*")

        for foto_path in fotos:
            img_url = f"{base_url}/{foto_path.lstrip('/')}"
            send_whatsapp_image(user_id, img_url)
            
        notificar_agente(f"👤 Cliente {user_id} está viendo fotos de: {propiedad.get('titulo')}")
        registrar_lead(user_id, propiedad.get('id_temporal', 'N/A'), "ver_fotos")
        
        # Ahora el mensaje con botones
        response_buttons = WhatsAppResponse.buttons(
            body="✅ *¡Fotos enviadas!*",
            buttons=[
                {"id": "m", "title": "📋 Volver al menú"},
                {"id": "s", "title": "❌ Salir"}
            ]
        )
        send_message(user_id, response_buttons, platform="whatsapp")
        log(f"✅ Envío de fotos completado para {user_id}")
    except Exception as e:
        log(f"🔥 Error en hilo de fotos: {e}")


def send_whatsapp_image(to_number, image_url, caption=""):
    """Envía una imagen por WhatsApp"""
    try:
        token_valid, _ = check_token_validity()
        if not token_valid:
            return False
        
        def transform_number(number):
            return ''.join(filter(str.isdigit, str(number)))

        transformed_number = transform_number(to_number)
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": transformed_number,
            "type": "image",
            "image": {
                "link": image_url,
                "caption": caption[:1024]
            }
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        
        if response.status_code == 200:
            log(f"✅ Imagen enviada: {image_url}")
            # ✅ NUEVO: Registrar como mensaje de tipo imagen
            _registrar_mensaje_saliente(to_number, f"[Imagen] {caption or image_url}", 'imagen')
            return True
        else:
            log(f"❌ Error enviando imagen")
            return False
            
    except Exception as e:
        log(f"🔥 Error enviando imagen: {str(e)}")
        return False


def send_whatsapp_interactive_buttons(to_number, text_body, buttons, header_text=None, footer_text=None):
    """Envía un mensaje con botones interactivos (máximo 3 botones)."""
    try:
        if not buttons:
            return {"status": "error", "error_message": "No buttons provided"}
            
        if len(buttons) > 3:
            buttons = buttons[:3]

        token_valid, _ = check_token_validity()
        if not token_valid:
            return {"status": "error", "error_message": "Token inválido"}

        transformed_number = normalizar_numero_argentina(to_number)
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        
        interactive_content = {
            "type": "button",
            "body": {"text": text_body[:1024]},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {
                            "id": str(btn.get("id"))[:256],
                            "title": str(btn.get("title"))[:20]
                        }
                    } for btn in buttons
                ]
            }
        }
        
        if header_text:
            interactive_content["header"] = {"type": "text", "text": header_text[:60]}
        if footer_text:
            interactive_content["footer"] = {"text": footer_text[:60]}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": transformed_number,
            "type": "interactive",
            "interactive": interactive_content
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            message_id = result.get('messages', [{}])[0].get('id', 'N/A')
            
            # ✅ NUEVO: Registrar mensaje saliente (botones se guardan como texto plano)
            botones_txt = ' | '.join([b.get('title', '') for b in buttons if b.get('title')])
            contenido = f"{header_text or ''}\n{text_body}\n[Botones: {botones_txt}]".strip()
            _registrar_mensaje_saliente(to_number, contenido, 'botones')
            
            return {"status": "success", "message_id": message_id}
        else:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get('error', {}).get('message', 'Error desconocido')
            return {"status": "error", "error_message": error_msg}
            
    except Exception as e:
        return {"status": "error", "error": str(e)}


def send_whatsapp_list_menu(to_number, text_body, button_text, sections, header_text=None, footer_text=None):
    """Envía un menú de lista desplegable."""
    try:
        if not sections:
            return {"status": "error", "error_message": "No sections provided"}

        token_valid, _ = check_token_validity()
        if not token_valid:
            return {"status": "error", "error_message": "Token inválido"}

        transformed_number = normalizar_numero_argentina(to_number)
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        
        interactive_content = {
            "type": "list",
            "body": {"text": text_body[:1024]},
            "action": {
                "button": button_text[:20],
                "sections": []
            }
        }
        
        total_rows = 0
        for idx, sec in enumerate(sections[:10]):
            section_data = {
                "title": sec.get("title", f"Sección {idx+1}")[:24],
                "rows": []
            }
            for row in sec.get("rows", []):
                if total_rows >= 10: break
                row_data = {
                    "id": str(row.get("id"))[:200],
                    "title": str(row.get("title"))[:24]
                }
                if "description" in row and row["description"]:
                    row_data["description"] = str(row["description"])[:72]
                section_data["rows"].append(row_data)
                total_rows += 1
            
            if section_data["rows"]:
                interactive_content["action"]["sections"].append(section_data)
            
            if total_rows >= 10: break

        if header_text:
            interactive_content["header"] = {"type": "text", "text": header_text[:60]}
        if footer_text:
            interactive_content["footer"] = {"text": footer_text[:60]}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": transformed_number,
            "type": "interactive",
            "interactive": interactive_content
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            message_id = result.get('messages', [{}])[0].get('id', 'N/A')
            
            # ✅ NUEVO: Registrar mensaje saliente (lista)
            opciones_txt = []
            for sec in sections:
                for row in sec.get('rows', []):
                    opciones_txt.append(row.get('title', ''))
            contenido = f"{header_text or ''}\n{text_body}\n[Opciones: {', '.join(opciones_txt)}]".strip()
            _registrar_mensaje_saliente(to_number, contenido, 'lista')
            
            return {"status": "success", "message_id": message_id}
        else:
            error_data = response.json() if response.content else {}
            error_msg = error_data.get('error', {}).get('message', 'Error desconocido')
            return {"status": "error", "error_message": error_msg}
            
    except Exception as e:
        return {"status": "error", "error": str(e)}


def send_welcome_flow(user_id):
    """Envía el flujo completo de bienvenida usando un Menú de Lista Interactivo"""
    text_body = """🏠🗝️ *DANTE PROPIEDADES*

¡Hola! Soy el asistente inmobiliario de Dante Propiedades.
*¿Cómo podemos ayudarte hoy?*"""
    
    sections = [
        {
            "title": "Propiedades",
            "rows": [
                {"id": "opcion_7", "title": "🏢 Todos los Inmuebles", "description": "Ver catálogo completo de propiedades"},
                {"id": "opcion_tasacion", "title": "📈 Tasación Virtual", "description": "Valora tu propiedad con nuestra IA"}
            ]
        },
        {
            "title": "Gestión y Contacto",
            "rows": [
                {"id": "opcion_4", "title": "📋 Mis Citas", "description": "Ver mis visitas programadas"},
                {"id": "opcion_6", "title": "❓ Requisitos / FAQs", "description": "Dudas frecuentes al alquilar o comprar"},
                {"id": "opcion_5", "title": "👤 Hablar con asesor", "description": "Contacto directo con un humano"},
                {"id": "opcion_3", "title": "🌐 Sitio Web", "description": "Visitar dantepropiedades.com.ar"}
            ]
        },
        {
            "title": "Otras Opciones",
            "rows": [
                {"id": "opcion_salir", "title": "❌ Salir", "description": "Salir de la aplicación"}
            ]
        }
    ]
    
    return send_whatsapp_list_menu(
        to_number=user_id,
        text_body=text_body,
        button_text="Opciones",
        sections=sections,
        footer_text="Selecciona una opción del menú 👇"
    )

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
            return True, data

        else:
            error_data = response.json() if response.content else {}
            return False, error_data

    except Exception as e:
        return False, {"error": str(e)}


def send_whatsapp_contact_flow(to_number, body_text="¡Genial! Para brindarte una mejor atención, por favor completa tus datos en el siguiente formulario:"):
    """Envía un Meta Flow (WhatsApp Flow) para captura de contacto"""
    try:
        from config import FLOW_ID_CONTACTO
        token_valid, _ = check_token_validity()
        if not token_valid:
            return {"status": "error", "error_message": "Token inválido"}

        transformed_number = normalizar_numero_argentina(to_number)
        
        url = f"https://graph.facebook.com/v19.0/{PHONE_NUMBER_ID}/messages"
        headers = {
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json"
        }
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": transformed_number,
            "type": "interactive",
            "interactive": {
                "type": "flow",
                "header": {"type": "text", "text": "Dante Propiedades 🏠"},
                "body": {"text": body_text},
                "footer": {"text": "Toca el botón para empezar 👇"},
                "action": {
                    "name": "flow",
                    "parameters": {
                        "flow_message_version": "3",
                        "flow_token": f"token_{int(time.time())}",
                        "flow_id": FLOW_ID_CONTACTO,
                        "flow_cta": "Completar Datos",
                        "flow_action": "navigate",
                        "flow_action_payload": {
                            "screen": "CONTACT_FORM"
                        }
                    }
                }
            }
        }
        
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        
        if response.status_code == 200:
            log(f"✅ Flow enviado a {to_number}")
            return response.json()
        else:
            error_msg = response.json().get('error', {}).get('message', 'Error desconocido')
            log(f"❌ Error enviando Flow: {error_msg}", "ERROR")
            return {"status": "error", "error_message": error_msg}
            
    except Exception as e:
        log(f"🔥 Error inesperado enviando Flow: {e}", "ERROR")
        return {"status": "error", "error": str(e)}


def notificar_agente(mensaje):
    """Envía una notificación al número del agente (AGENT_NUMBER)"""
    from config import AGENT_NUMBER
    resultado = send_whatsapp_message(AGENT_NUMBER, f"🔔 *ALERTA DANTE*\n{mensaje}")
    return resultado
