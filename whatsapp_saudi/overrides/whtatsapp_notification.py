import frappe
from frappe import _
from frappe.email.doctype.notification.notification import Notification
import json
import requests
from werkzeug.wrappers import Response
import io
import re
import base64
from frappe.utils import now, get_url
import os
import time
from whatsapp_saudi.overrides.pdf_a3 import (
    embed_file_in_pdf,
    send_whatsapp_with_pdf_a3,
    embed_public_file_in_pdf,
    bevatel_create_pdf,
    _send_bevatel_whatsapp,
    normalize_phone_bavatel,
    get_invoice_whatsapp_number,
)
from whatsapp_saudi.overrides.arabybot import (
    ARABYBOT_PROVIDER,
    send_arabybot_invoice,
    send_arabybot_notification,
)
from frappe.core.doctype.role.role import get_info_based_on_role, get_user_info
from frappe.utils.jinja import render_template
import firebase_admin
from firebase_admin import messaging
from firebase_admin import credentials, messaging
FIREBASE_CHANNEL = "Firebase Notification"
CORBIT_SMS_CHANNEL = "Corbit SMS"
ERROR_MESSAGE = "success: false, reason: API access prohibited or incorrect instanceid or token"
ERROR_MESSAGE1 = "Failed to close conversation"
ERROR_MESSAGE2 = "Failed to generate PDF/A-3 file!"
ERROR_MESSAGE3 = "WhatsApp File Message sent successfully"
ERROR_MESSAGE4 = "Bevatel Configuration Error"
ERROR_MESSAGE5 = "Document is cancelled"
ERROR_MESSAGE6 = "Configuration error occurred"
ERROR_MESSAGE7 = "application/x-www-form-urlencoded"
ERROR_MESSAGE8 = "Failed to send notification"
DOCNAME = "Whatsapp Saudi"
Tittle1 = "Message successfully sent"
file_upload_error = "File upload error"
Doctype_success_log = "whatsapp saudi success log"
Type = "application/json"
Type_pdf = "application/pdf"


# ─────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────

def log_whatsapp_success(message, phone_number):
    """Insert a success record into the WhatsApp Saudi success log doctype."""
    frappe.get_doc({
        "doctype": Doctype_success_log,
        "title": Tittle1,
        "message": message,
        "to_number": phone_number,
        "time": now(),
    }).insert(ignore_permissions=True)




def log_bevatel_response(response, response_data, phone_number, results):
    """Log Bevatel WhatsApp API response and append result status."""
    if response.status_code in [200, 201]:
        log_whatsapp_success(json.dumps(response_data), phone_number)
        results.append({"status": "success", "phone": phone_number})
    else:
        frappe.log_error(
            title="Bevatel WhatsApp API Error",
            message=json.dumps(response_data),
        )
        results.append({"status": "failed", "phone": phone_number, "error": response_data})


def normalize_phone(number):
    phone_number = (number or "").replace("+", "").replace("-", "").replace(" ", "")
    if phone_number.startswith("00"):
        phone_number = phone_number[2:]
    elif phone_number.startswith("0"):
        if len(phone_number) == 10:
            phone_number = "966" + phone_number[1:]
        else:
            phone_number = "966" + phone_number
    if phone_number.startswith("0"):
        phone_number = phone_number[1:]
    return phone_number


def get_receiver_phone_number1(number):
    return normalize_phone(number)


def generate_pdf_base64_from_bytes(pdf_bytes: bytes) -> str:
    return f"data:application/pdf;base64,{base64.b64encode(pdf_bytes).decode()}"


def generate_pdf_base64(doctype, docname, print_format):
    file = frappe.get_print(doctype, docname, print_format, as_pdf=True)
    pdf_bytes = file if isinstance(file, (bytes, bytearray)) else io.BytesIO(file).getvalue()
    return generate_pdf_base64_from_bytes(pdf_bytes)


def decode_memory_url(memory_url):
    try:
        header, encoded = memory_url.split(",", 1)
        return base64.b64decode(encoded)
    except Exception:
        return None


def upload_file_common(url, token, memory_url, filename):
    if not memory_url:
        return {"error": "No file to upload"}
    file_content = decode_memory_url(memory_url)
    if file_content is None:
        return {"error": "Invalid memory_url/base64"}
    headers = {"Authorization": token}
    files = {"file": (filename, file_content, Type_pdf)}
    try:
        response = requests.post(url, headers=headers, files=files)
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "File upload request failed")
        return {"error": str(e)}
    try:
        return response.json()
    except Exception:
        return {"error": "Invalid JSON response", "raw": response.text}


def send_graphql(url, token, query, variables):
    headers = {"Authorization": token, "Content-Type": Type}
    payload = {"query": query, "variables": variables}
    try:
        resp = requests.post(url, headers=headers, json=payload)
        return resp
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "GraphQL request failed")
        raise


def safe_close_conversation(conversation_id):
    try:
        close_conversation(conversation_id)
    except Exception:
        frappe.log_error(frappe.get_traceback(), ERROR_MESSAGE1)


def close_conversation(conversation_id):
    try:
        ws_doc = frappe.get_doc(DOCNAME)
        query = """
            mutation ConversationSetState($input: ConversationSetStateInput!) {
                response: conversationSetState(input: $input) {
                    message { id }
                }
            }
        """
        variables = {"input": {"conversationId": conversation_id, "state": "CLOSED"}}
        send_graphql(ws_doc.raseyel_file_api, ws_doc.raseyel_authorization_token, query, variables)
    except Exception:
        frappe.log_error(frappe.get_traceback(), ERROR_MESSAGE1)

def generate_pdf_base64_rasayel(docname, print_format):
    pdf_a3_path = embed_file_in_pdf(
        docname, print_format, letterhead=None, language="en"
    )

    if not pdf_a3_path:
        frappe.throw(_(ERROR_MESSAGE2))

    if isinstance(pdf_a3_path, dict):
        file_url = (
            pdf_a3_path.get("file_url")
            or pdf_a3_path.get("message", {}).get("file_url")
        )
    else:
        file_url = pdf_a3_path

    if not file_url:
        frappe.throw("File URL not found in PDF response")

    file_path = file_url.replace(get_url(), frappe.local.site)

    try:
        with open(file_path, "rb") as pdf_file:
            pdf_base64 = base64.b64encode(pdf_file.read()).decode()
    except Exception:
        frappe.log_error(frappe.get_traceback(), "PDF File Read Error")
        return None

    return f"data:application/pdf;base64,{pdf_base64}"

def _upload_file_to_rasayel(memory_url, docname, token, url):
    """Shared upload logic used by both upload_file_pdf and upload_file_pdfa3."""
    if not memory_url:
        return {"error": "PDF not generated"}
    try:
        header, encoded = memory_url.split(",", 1)
        file_content = base64.b64decode(encoded)
    except Exception:
        return {"error": "PDF base64 decode failed"}
    file_name = f"{docname}.pdf"
    headers = {"Authorization": token}
    files = {"file": (file_name, file_content, Type_pdf)}
    try:
        response = requests.post(url, headers=headers, files=files)
        try:
            return response.json()
        except Exception:
            return {"error": "Invalid JSON response", "raw": response.text}
    except Exception as e:
        frappe.log_error(title=file_upload_error, message=frappe.get_traceback())
        return {"error": str(e)}


def _rasayel_send_file_message(
    blob_id, channel_id, file_template_id, token, url, phone_number, docname, extra_components=None
):
    """
    Shared GraphQL send logic for both PDF and PDF/A-3 Rasayel flows.
    Builds the mutation payload, posts it, extracts conversation_id,
    logs success and closes the conversation.
    extra_components (BODY / BUTTONS) are sent after the document header.
    """
    payload = json.dumps({
        "query": """
            mutation TemplateProactiveMessageCreate($input: MessageProactiveTemplateCreateInput!) {
                data: templateProactiveMessageCreate(input: $input) {
                    message { conversation { id } }
                }
            }
        """,
        "variables": {
            "input": {
                "channelId": channel_id,
                "receiver": phone_number,
                "components": [
                    {
                        "type": "HEADER",
                        "parameters": [{"type": "DOCUMENT", "blobOrAttachmentId": blob_id}],
                    },
                    *(extra_components or []),
                ],
                "messageTemplateId": file_template_id,
            }
        },
    })
    headers = {"Authorization": token, "Content-Type": Type}
    response = requests.post(url, headers=headers, data=payload)
    response_text = response.text

    if response.status_code != 200:
        frappe.log_error(title="Rasayel API Error", message=response_text)
        return {"error": "WhatsApp API error", "status_code": response.status_code, "raw": response_text}

    try:
        response_dict = response.json()
    except Exception:
        frappe.log_error(title="Invalid JSON from Rasayel", message=response_text)
        return {"error": "Invalid JSON response", "raw": response_text}

    conversation_id = (
        response_dict.get("data", {})
        .get("data", {})
        .get("message", {})
        .get("conversation", {})
        .get("id")
    )
    if not conversation_id:
        frappe.log_error(
            title="No conversation ID in Rasayel response",
            message=json.dumps(response_dict, indent=2),
        )
        return {"error": "Failed to get conversation ID", "raw": response_dict}

    log_whatsapp_success(conversation_id, phone_number)
    safe_close_conversation(conversation_id)
    return {"status": "success", "conversation_id": conversation_id, "message": ERROR_MESSAGE3}


def _rasayel_resolve_and_send(upload_fn, doctype, docname, print_format, phone: str | None = None):
    """
    Shared setup for rasayel_whatsapp_file_message_pdf and rasayel_whatsapp_file_message_pdfa3:
    upload PDF → extract blob_id → resolve customer phone → send via _rasayel_send_file_message.
    """
    upload_response = upload_fn(doctype, docname, print_format)
    if not upload_response or "error" in upload_response:
        return upload_response

    blob_id = upload_response.get("attachment", {}).get("id")
    if not blob_id:
        return {"error": "Failed to extract blob ID", "upload_response": upload_response}

    doc = frappe.get_doc(DOCNAME)
    sales_invoice = frappe.get_doc("Sales Invoice", docname)
    if sales_invoice.docstatus == 2:
        frappe.throw(_(ERROR_MESSAGE5))

    if not phone:
        phone = get_invoice_whatsapp_number(sales_invoice)
    if not phone:
        return {"status": "error", "message": "No WhatsApp number found for the customer"}

    # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
    # Audited: rasayel_invoice_variables is a System Manager-only settings field.
    rendered = frappe.render_template(doc.get("rasayel_invoice_variables") or "", {"doc": sales_invoice})
    extra_components = rasayel_extra_components(ERPGulfNotification.parse_message_block(None, rendered))

    return _rasayel_send_file_message(
        blob_id=blob_id,
        channel_id=int(doc.channel_id),
        file_template_id=int(doc.message_template_id),
        token=doc.raseyel_authorization_token,
        url=doc.raseyel_file_api,
        phone_number=normalize_phone(phone),
        docname=docname,
        extra_components=extra_components,
    )


def _resolve_xml_and_upload(docname, memory_url):
    """
    Shared: validate XML attachment exists, check invoice docstatus,
    then upload to Rasayel. Used by both upload_file_pdf and upload_file_pdfa3.
    """
    cleared_xml = f"Cleared xml file {docname}.xml"
    reported_xml = f"Reported xml file {docname}.xml"
    xml_file = None
    for att in frappe.get_all("File", filters={"attached_to_name": docname}, fields=["file_name"]):
        if att.file_name in [cleared_xml, reported_xml]:
            xml_file = os.path.join(frappe.local.site_path, "private", "files", att.file_name)
            break
    if not xml_file:
        frappe.throw(_("No XML file found for {0}").format(docname))

    if frappe.get_doc("Sales Invoice", docname).docstatus == 2:
        frappe.throw(_(ERROR_MESSAGE5))

    conf = frappe.get_doc(DOCNAME)
    return _upload_file_to_rasayel(
        memory_url=memory_url,
        docname=docname,
        token=conf.raseyel_authorization_token,
        url=conf.file_upload,
    )


def _send_bevatel_pdf_message(doctype: str, docname: str, print_format: str, pdf_url_fn, phone: str | None = None):
    """
    Shared Bevatel PDF dispatch. pdf_url_fn is a callable that receives (docname, print_format)
    and returns the PDF URL. Used by both send_bevatel_file_template_message_pdf and
    send_bevatel_file_template_message_pdf_a3.
    """
    try:
        doc = frappe.get_doc(doctype, docname)
        pdf_url = pdf_url_fn(docname, print_format)
        return _send_bevatel_whatsapp(doc, doctype, pdf_url, phone=phone)
    except Exception:
        frappe.log_error(title=ERROR_MESSAGE4, message=frappe.get_traceback())
        return {"status": "error", "message": ERROR_MESSAGE6}


def parse_notification_message(message):
    """Parse key="value" pairs from Notification Message field."""
    config = {}
    if not message:
        return config
    for line in message.split("\n"):
        match = re.match(r'(\w+)\s*=\s*"(.*)"', line.strip())
        if match:
            key, value = match.groups()
            config[key] = value
    return config


# ─────────────────────────────────────────────
# Respond.io
# ─────────────────────────────────────────────

RESPOND_IO_PROVIDER = "Respond.io"
RESPOND_IO_DEFAULT_URL = "https://api.respond.io/v2"
# respond.io answers 449 ("in the queue, try again in a few minutes") while it is still
# processing a contact, typically one just created. A 449 means nothing was sent, so a
# re-send cannot duplicate the message.
RESPOND_IO_CONTACT_SETTLE_SECONDS = 5  # wait after creating a contact, before sending
RESPOND_IO_449_RETRY_DELAYS = (10,)  # in-request re-sends on 449 (seconds before each)
RESPOND_IO_449_BACKGROUND_DELAYS = (60, 120, 180)  # then a background job: ~1, 3, 6 min


def _respond_io_conf():
    """Connection settings (URL, token, channel) shared by Notifications and the test button."""
    ws = frappe.get_single(DOCNAME)
    token = (ws.get_password("respond_io_api_token", raise_exception=False) or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    channel_id = (ws.respond_io_channel_id or "").strip()
    if not token or not channel_id:
        frappe.throw(_("Respond.io API Token and Channel Id are required in Whatsapp Saudi settings"))
    if not channel_id.isdigit():
        frappe.throw(_("Respond.io Channel Id must be a number, for example 584748"))
    return {
        "url": ((ws.respond_io_api_url or "").strip() or RESPOND_IO_DEFAULT_URL).rstrip("/"),
        "token": token,
        "channel_id": int(channel_id),
    }


def _respond_io_contact_name(doc, phone):
    """
    Name for a new respond.io contact: the customer name only when phone is the
    customer's own number. For anyone else (staff by role or owner, or a number
    typed in the dialog) return None, so the contact is named by its phone number.
    """
    customer = doc.get("customer")
    if not customer:
        return None
    own_number = get_invoice_whatsapp_number(doc)
    if own_number and normalize_phone(phone) == normalize_phone(own_number):
        return doc.get("customer_name") or customer
    return None


def _respond_io_var_params(parsed):
    """var1, var2 ... var10 (numeric order) -> body parameters."""
    keys = [k for k in parsed if re.fullmatch(r"var\d+", k)]
    keys.sort(key=lambda k: int(k[3:]))
    return [{"type": "text", "text": parsed[k]} for k in keys]


def _respond_io_button_params(parsed):
    """
    button1, button2 ... -> one respond.io "buttons" component with a URL button each,
    in template order (button1 = first button).
    e.g. button1="{{ doc.name }}" fills https://marinastore.sa/voc/new?invoice={{1}}
    Format verified against Meta via respond.io on 2026-12-13.
    """
    keys = [k for k in parsed if re.fullmatch(r"button\d+", k)]
    if not keys:
        return []
    keys.sort(key=lambda k: int(k[6:]))
    return [{
        "type": "buttons",
        "buttons": [
            {"type": "url", "parameters": [{"type": "text", "text": parsed[k]}]}
            for k in keys
        ],
    }]


def _rasayel_var_params(parsed):
    """var1, var2 ... (numeric order) -> Rasayel BODY parameters."""
    keys = [k for k in parsed if re.fullmatch(r"var\d+", k)]
    keys.sort(key=lambda k: int(k[3:]))
    return [{"type": "TEXT", "text": parsed[k]} for k in keys]


def _rasayel_url_buttons(values):
    """Values in template button order -> Rasayel BUTTONS components (URL subtype)."""
    return [
        {
            "type": "BUTTONS",
            "subtype": "URL",
            "buttonIndex": index,
            "parameters": [{"type": "TEXT", "text": value}],
        }
        for index, value in enumerate(values)
    ]


def rasayel_extra_components(parsed):
    """
    BODY and BUTTONS components for a Rasayel template from a parsed message block:
    var1, var2 ... fill the body {{1}}, {{2}} ...; button1, button2 ... fill the
    dynamic part of the template's URL buttons in order
    (e.g. button1="{{ doc.name }}" for https://marinastore.sa/voc/new?invoice={{1}}).
    """
    components = []
    body_params = _rasayel_var_params(parsed)
    if body_params:
        components.append({"type": "BODY", "parameters": body_params})
    keys = sorted((k for k in parsed if re.fullmatch(r"button\d+", k)), key=lambda k: int(k[6:]))
    components.extend(_rasayel_url_buttons([parsed[k] for k in keys]))
    return components


def build_respond_io_components(
    body_text=None, body_params=None, document_url=None, filename=None, button_components=None
):
    components = []
    if document_url:
        components.append({
            "type": "header",
            "parameters": [{
                "type": "document",
                "document": {"link": document_url, "filename": filename or "document.pdf"},
            }],
        })
    if body_text or body_params:
        body = {"type": "body"}
        if body_text:
            # Notification lines are single-line; allow "\n" for line breaks.
            body["text"] = body_text.replace("\\n", "\n")
        if body_params:
            body["parameters"] = body_params
        components.append(body)
    components.extend(button_components or [])
    return components


def _respond_io_headers(conf):
    return {
        "Accept": Type,
        "Authorization": f"Bearer {conf['token']}",
        "Content-Type": Type,
    }


def _respond_io_create_contact(conf, identifier, phone_number, contact_name=None):
    """Create the contact in respond.io (POST /contact/{identifier}). Returns True on success."""
    first_name = (contact_name or "").strip() or f"+{phone_number}"
    try:
        response = requests.post(
            f"{conf['url']}/contact/{identifier}",
            headers=_respond_io_headers(conf),
            json={"firstName": first_name[:100], "phone": f"+{phone_number}"},
            timeout=30,
        )
    except requests.exceptions.RequestException:
        frappe.log_error(title="Respond.io Create Contact Failed", message=frappe.get_traceback())
        return False
    if response.status_code in (200, 201):
        return True
    frappe.log_error(
        title="Respond.io Create Contact Failed",
        message=f"phone: +{phone_number}\nstatus: {response.status_code}\nresponse: {response.text}",
    )
    return False


def send_respond_io_template(
    phone_number, template_name, language, components, conf=None, contact_name=None,
    retry_delays=RESPOND_IO_449_RETRY_DELAYS, background_retry=True,
    reference_doctype=None, reference_name=None,
):
    """
    Send a WhatsApp template through respond.io:
    POST {url}/contact/phone:+<number>/message
    If respond.io answers 404 (contact does not exist), the contact is created
    with contact_name and, after RESPOND_IO_CONTACT_SETTLE_SECONDS, sent once more.
    On 449 it is re-sent after each of retry_delays; if still 449 and background_retry,
    a background job retries after RESPOND_IO_449_BACKGROUND_DELAYS, then gives up.
    reference_doctype / reference_name: the document being sent; if the background
    retries also fail, a comment is added on it.
    Returns {"status": "success"|"queued"|"failed", "phone", ...}.
    """
    conf = conf or _respond_io_conf()
    phone_number = normalize_phone(phone_number)
    if not phone_number:
        return {"status": "failed", "phone": phone_number, "error": "Phone number is required"}
    if not template_name:
        return {"status": "failed", "phone": phone_number, "error": "Template name is required"}
    if not language:
        return {"status": "failed", "phone": phone_number, "error": "Language code is required"}

    identifier = requests.utils.quote(f"phone:+{phone_number}", safe="")
    url = f"{conf['url']}/contact/{identifier}/message"
    payload = {
        "channelId": conf["channel_id"],
        "message": {
            "type": "whatsapp_template",
            "template": {
                "name": template_name,
                "languageCode": language,
                "components": components or [],
            },
        },
    }

    def post_message():
        response = requests.post(url, headers=_respond_io_headers(conf), json=payload, timeout=30)
        try:
            data = response.json()
        except ValueError:
            data = {"raw": response.text}
        return response, data

    try:
        response, response_data = post_message()
        if response.status_code == 404 and _respond_io_create_contact(
            conf, identifier, phone_number, contact_name
        ):
            time.sleep(RESPOND_IO_CONTACT_SETTLE_SECONDS)
            response, response_data = post_message()
        for delay in retry_delays:
            if response.status_code != 449:
                break
            time.sleep(delay)
            response, response_data = post_message()
    except requests.exceptions.RequestException:
        frappe.log_error(title="Respond.io Request Failed", message=frappe.get_traceback())
        return {"status": "failed", "phone": phone_number, "error": "request exception"}

    if response.status_code in (200, 201):
        log_whatsapp_success(
            response_data.get("messageId") or json.dumps(response_data), phone_number
        )
        return {"status": "success", "phone": phone_number, "response": response_data}

    if response.status_code == 449 and background_retry:
        frappe.enqueue(
            "whatsapp_saudi.overrides.whtatsapp_notification.retry_respond_io_template_449",
            queue="long",
            timeout=900,
            enqueue_after_commit=True,
            phone_number=phone_number,
            template_name=template_name,
            language=language,
            components=components,
            reference_doctype=reference_doctype,
            reference_name=reference_name,
        )
        return {
            "status": "queued",
            "phone": phone_number,
            "status_code": 449,
            "message": _(
                "Respond.io is still preparing this contact. The message will be sent "
                "automatically within a few minutes."
            ),
        }

    frappe.log_error(
        title="Respond.io API Error",
        message=json.dumps(
            {
                "phone": f"+{phone_number}",
                "status_code": response.status_code,
                "request": payload,
                "response": response_data,
            },
            indent=2,
            ensure_ascii=False,
        ),
    )
    return {
        "status": "failed",
        "phone": phone_number,
        "status_code": response.status_code,
        "error": response_data.get("message") or response_data,
    }


def retry_respond_io_template_449(
    phone_number, template_name, language, components, reference_doctype=None, reference_name=None
):
    """
    Background job for a send that respond.io kept answering 449: wait, then re-send
    after each of RESPOND_IO_449_BACKGROUND_DELAYS while it still answers 449.
    A final failure is logged as "Respond.io API Error" by send_respond_io_template,
    and a comment is added on the reference document so staff can see it was not sent.
    """
    first, *rest = RESPOND_IO_449_BACKGROUND_DELAYS
    time.sleep(first)
    result = send_respond_io_template(
        phone_number, template_name, language, components,
        retry_delays=rest, background_retry=False,
    )
    if result.get("status") != "success" and reference_doctype and reference_name:
        try:
            frappe.get_doc(reference_doctype, reference_name).add_comment(
                "Comment",
                _("WhatsApp not sent to +{0}: Respond.io kept returning {1} (template {2}).").format(
                    phone_number, result.get("status_code") or result.get("error"), template_name
                ),
            )
        except Exception:
            frappe.log_error(title="Respond.io Retry Comment Failed", message=frappe.get_traceback())
    frappe.db.commit()


class ERPGulfNotification(Notification):
    def get_receiver_list(self, doc, context):
        """Return receiver list based on the doc field and role specified."""
        receiver_list = []
        for recipient in self.recipients:
            if recipient.condition and not frappe.safe_eval(recipient.condition, None, context):
                continue
            if recipient.receiver_by_document_field == "owner":
                receiver_list += get_user_info([dict(user_name=doc.get("owner"))], "mobile_no")
            elif recipient.receiver_by_document_field:
                receiver_list.append(doc.get(recipient.receiver_by_document_field))
            if recipient.receiver_by_role:
                receiver_list += get_info_based_on_role(recipient.receiver_by_role, "mobile_no")
        return receiver_list

    def get_receiver_phone_number(self, number):
        return normalize_phone(number)

    def bavatel_phone(self, number):
        return normalize_phone_bavatel(number)

    def parse_message_block(self, text):
        result = {}
        lines = (text or "").split("\n")
        for line in lines:
            line = line.strip().rstrip(",")
            if "=" in line:
                key, value = line.split("=", 1)
                result[key.strip()] = value.strip().strip('"')
        return result

    def create_pdf(self, doc):
        file = frappe.get_print(doc.doctype, doc.name, self.print_format, as_pdf=True)
        pdf_bytes = file if isinstance(file, (bytes, bytearray)) else io.BytesIO(file).getvalue()
        return generate_pdf_base64_from_bytes(pdf_bytes)

    def upload_file(self, doc, context):
        # PDF/A-3 (with embedded ZATCA XML) only applies to Sales Invoice;
        # other doctypes (e.g. Salary Slip) get a normal print PDF.
        if doc.doctype == "Sales Invoice":
            memory_url = generate_pdf_base64_rasayel(doc.name, self.print_format)
        else:
            memory_url = self.create_pdf(doc)

        if not memory_url:
            return {"error": "Failed to generate PDF"}

        try:
            doc1 = frappe.get_doc(DOCNAME)
            url = doc1.get("file_upload")
            token = doc1.get("raseyel_authorization_token")

            return upload_file_common(url, token, memory_url, f"{doc.name}.pdf")

        except Exception:
            frappe.log_error(frappe.get_traceback(), file_upload_error)

    def rasayel_whatsapp_file_message(self, doc, context):
        recipients = self.get_receiver_list(doc, context)
        for receipt in recipients:
            phoneNumber = self.get_receiver_phone_number(receipt)
            try:
                upload_response = self.upload_file(doc, context)
                if not upload_response or "error" in upload_response:
                    return upload_response

                blob_id = upload_response.get("attachment", {}).get("id")
                if not blob_id:
                    return {"error": "Failed to extract blob ID", "raw": upload_response}

                ws_doc = frappe.get_doc(DOCNAME)
                url = ws_doc.raseyel_file_api
                channel_id = int(ws_doc.channel_id)
                token = ws_doc.raseyel_authorization_token

                # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
                # Audited: self.message is the Notification document's message field,
                # which is admin-controlled configuration, not direct user input.
                msg_block = frappe.render_template(self.message, context)
                parsed = self.parse_message_block(msg_block)
                file_template_id = int(parsed.get("message_template_id"))
                body_params = _rasayel_var_params(parsed)
                has_buttons = any(re.fullmatch(r"button\d+", k) for k in parsed)

                headers = {"Authorization": token, "Content-Type": Type}
                components_normal = [
                    {
                        "type": "HEADER",
                        "parameters": [{"type": "DOCUMENT", "blobOrAttachmentId": blob_id}],
                    },
                    *rasayel_extra_components(parsed),
                ]

                payload_normal = json.dumps({
                    "query": """
                        mutation TemplateProactiveMessageCreate($input: MessageProactiveTemplateCreateInput!) {
                            response: templateProactiveMessageCreate(input: $input) {
                                message { conversation { id } }
                            }
                        }
                    """,
                    "variables": {
                        "input": {
                            "channelId": channel_id,
                            "receiver": phoneNumber,
                            "messageTemplateId": int(file_template_id),
                            "components": components_normal,
                        }
                    },
                })
                response = requests.post(url, headers=headers, data=payload_normal)

                response_json = response.text

                try:
                    response_dict = json.loads(response_json)
                except Exception:
                    frappe.log_error("Invalid JSON", response_json)
                    return {"error": "Invalid JSON response", "raw": response_json}

                validation_error = any(
                    "Wrong Template Parameters" in err.get("message", "")
                    for err in response_dict.get("errors", [])
                )

                # Older notifications put the URL button value in var1: when the template
                # has no body variables, retry with the vars as URL button values.
                if validation_error and body_params and not has_buttons:
                    components_buttons = [
                        {
                            "type": "HEADER",
                            "parameters": [{"type": "DOCUMENT", "blobOrAttachmentId": blob_id}],
                        },
                        *_rasayel_url_buttons([p["text"] for p in body_params]),
                    ]
                    payload_buttons = json.dumps({
                        "query": """
                            mutation TemplateProactiveMessageCreate($input: MessageProactiveTemplateCreateInput!) {
                                response: templateProactiveMessageCreate(input: $input) {
                                    message { conversation { id } }
                                }
                            }
                        """,
                        "variables": {
                            "input": {
                                "channelId": channel_id,
                                "receiver": phoneNumber,
                                "messageTemplateId": int(file_template_id),
                                "components": components_buttons,
                            }
                        },
                    })
                    response = requests.post(url, headers=headers, data=payload_buttons)
                    response_json = response.text
                    response_dict = json.loads(response_json)

                conversation_id = (
                    response_dict.get("data", {})
                    .get("response", {})
                    .get("message", {})
                    .get("conversation", {})
                    .get("id")
                )
                if conversation_id:
                    log_whatsapp_success(conversation_id, phoneNumber)
                    safe_close_conversation(conversation_id)
                    return {"success": True, "conversation_id": conversation_id, "message": ERROR_MESSAGE3}

                return {"error": "Send failed", "raw": response_json}

            except Exception:
                frappe.log_error(
                    title="Rasayel API Error",
                    message=json.dumps({
                        "invoice": doc.name,
                        "response":response_json if 'response_json' in locals() else "No response",
                        "text": frappe.get_traceback(),
                    }, indent=2),
                )
                return {"error": "Exception while sending file message"}

    def rasayel_whatsapp_message(self, doc, context):
        try:
            ws_doc = frappe.get_doc(DOCNAME)
            url = ws_doc.raseyel_message_api
            channel_id = int(ws_doc.channel_id)
            token = ws_doc.raseyel_authorization_token
            recipients = self.get_receiver_list(doc, context)
            results = []
            for recipient in recipients:
                phone_number = self.get_receiver_phone_number(recipient)
                # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
                msg_block = frappe.render_template(self.message, context)
                parsed = self.parse_message_block(msg_block)
                message_template_id = parsed.get("message_template_id")
                body_params = [
                    {"type": "TEXT", "text": parsed[key]}
                    for key in sorted(parsed.keys()) if key.startswith("var")
                ]
                payload = json.dumps({
                    "phone": phone_number,
                    "channel_id": channel_id,
                    "type": "TEMPLATE",
                    "template": {
                        "message_template_id": int(message_template_id),
                        "components": [{"type": "BODY", "parameters": body_params}],
                    },
                })
                headers = {"Authorization": token, "Content-Type": Type}
                response = requests.post(url, headers=headers, data=payload)
                response_json = response.text

                if response.status_code in (200, 201):
                    try:
                        response_dict = json.loads(response_json)
                    except Exception:
                        frappe.log_error("Invalid JSON response", response_json)
                        results.append({"phone": phone_number, "success": False, "error": "Invalid JSON", "raw": response_json})
                        continue

                    message_id = response_dict.get("id") or response_dict.get("message", {}).get("id")
                    conversation_id = (
                        response_dict.get("conversation_id")
                        or response_dict.get("conversation", {}).get("id")
                        or response_dict.get("data", {}).get("conversation_id")
                    )
                    if message_id and conversation_id:
                        log_whatsapp_success(message_id, phone_number)
                        safe_close_conversation(conversation_id)
                        results.append({"phone": phone_number, "success": True, "message_id": message_id, "conversation_id": conversation_id})
                    else:
                        frappe.log_error("Message send failed (missing IDs)", response_json)
                        results.append({"phone": phone_number, "success": False, "error": "Incomplete success response", "raw": response_json})
                else:
                    frappe.log_error(
                        title="Rasayel API Error",
                        message=json.dumps({"invoice": doc.name, "response": response_json}, indent=2),
                    )
                    results.append({"phone": phone_number, "success": False, "status_code": response.status_code, "raw": response_json})
            return results
        except Exception:
            frappe.log_error(title="Failed to send Rasayel Notification", message=frappe.get_traceback())
            return {"error": "Failed to send message"}

    def _send_bevatel_message(self, doc, context, pdf_a3_url=None):
        """
        Merged send_bevatel_file_template_message and send_bevatel_template_message.
        pdf_a3_url=None means no file attachment (text-only template).
        """
        try:
            ws_doc = frappe.get_single(DOCNAME)
            url = ws_doc.bavatel_file_url
            api_account_id = ws_doc.account_id
            api_access_token = ws_doc.access_token
            inbox_id = ws_doc.inbox_id
            default_template_name = ws_doc.template_name
            default_language = ws_doc.language or "en"
            recipients = self.get_receiver_list(doc, context)
            results = []
            message_content = self.message or ""
            template_id_match = re.search(r'message_template_id\s*=\s*"([^"]+)"', message_content)
            template_name = template_id_match.group(1) if template_id_match else default_template_name
            language_match = re.search(r'language\s*=\s*"([^"]+)"', message_content)
            language = language_match.group(1) if language_match else default_language
            var_matches = re.findall(r'var\d+\s*=\s*"([^"]*)"', message_content)
            # nosemgrep: frappe-ssti
            variables = [frappe.render_template(var.strip(), {"doc": doc}) for var in var_matches]

            for recipient in recipients:
                try:
                    phone_number = self.bavatel_phone(recipient)
                    parameters = {"body": variables if variables else []}
                    if pdf_a3_url:
                        parameters["media"] = {
                            "link": pdf_a3_url,
                            "type": "DOCUMENT",
                            "filename": f"{doc.name}.pdf",
                        }
                    payload = {
                        "inbox_id": inbox_id,
                        "contact": {"phone_number": phone_number},
                        "message": {
                            "template": {
                                "name": template_name,
                                "language": language,
                                "parameters": parameters,
                            }
                        },
                    }
                    headers = {
                        "api_account_id": api_account_id,
                        "api_access_token": api_access_token,
                        "Content-Type": "application/json",
                    }
                    response = requests.post(url, headers=headers, json=payload, timeout=30)
                    response_data = response.json()
                    log_bevatel_response(response=response, response_data=response_data, phone_number=phone_number, results=results)
                except Exception:
                    frappe.log_error(title="Bevatel WhatsApp Send Failed", message=frappe.get_traceback())

            frappe.db.commit()
            return results
        except Exception:
            frappe.log_error(title=ERROR_MESSAGE4, message=frappe.get_traceback())
            return {"status": "error", "message": ERROR_MESSAGE6}

    def send_bevatel_file_template_message(self, doc, context):
        try:
            if doc.doctype == "Sales Invoice":
                pdf_a3_url = embed_public_file_in_pdf(doc.name, self.print_format, letterhead=None, language="en")
            else:
                pdf_a3_url = bevatel_create_pdf(doc.doctype, doc.name, self.print_format)
            if not pdf_a3_url:
                frappe.throw(_(ERROR_MESSAGE2))
            return self._send_bevatel_message(doc, context, pdf_a3_url=pdf_a3_url)
        except Exception:
            frappe.log_error(title=ERROR_MESSAGE4, message=frappe.get_traceback())
            return {"status": "error", "message": ERROR_MESSAGE6}

    def send_bevatel_template_message(self, doc, context):
        return self._send_bevatel_message(doc, context, pdf_a3_url=None)

    def send_respond_io_message(self, doc, context, with_pdf=False):
        """
        Respond.io template message. Notification message format (one per line):
            template_name="feedback_invoice"
            language="ar"
            body_text="optional body text, \\n for new line"
            var1="{{ doc.customer_name }}"      (body {{1}}; omit if the body has no variables)
            button1="{{ doc.name }}"            (URL button {{1}}, first button)
            var2="{{ doc.grand_total }}"
        template_name and language come from this Notification; the API URL, token
        and channel id come from the Respond.io tab of Whatsapp Saudi.
        With with_pdf, the print is sent as the template's document header.
        """
        try:
            conf = _respond_io_conf()
            # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
            # Audited: self.message is admin-controlled Notification configuration.
            parsed = self.parse_message_block(frappe.render_template(self.message or "", context))
            template_name = parsed.get("template_name") or parsed.get("message_template_id")
            language = parsed.get("language") or parsed.get("language_code")
            if not template_name or not language:
                frappe.log_error(
                    title="Respond.io Notification Config Error",
                    message=f'Notification "{self.name}" must set template_name="..." and language="..." in its message.',
                )
                return {"status": "error", "message": "template_name and language are required"}

            document_url = None
            if with_pdf:
                if doc.doctype == "Sales Invoice":
                    document_url = embed_public_file_in_pdf(
                        doc.name, self.print_format, letterhead=None, language="en"
                    )
                else:
                    document_url = bevatel_create_pdf(doc.doctype, doc.name, self.print_format)
                if not document_url:
                    frappe.throw(_(ERROR_MESSAGE2))

            components = build_respond_io_components(
                body_text=parsed.get("body_text"),
                body_params=_respond_io_var_params(parsed),
                document_url=document_url,
                filename=f"{doc.name}.pdf",
                button_components=_respond_io_button_params(parsed),
            )

            results = []
            for recipient in self.get_receiver_list(doc, context):
                if not recipient:
                    continue
                results.append(
                    send_respond_io_template(
                        recipient, template_name, language, components, conf=conf,
                        contact_name=_respond_io_contact_name(doc, recipient),
                        reference_doctype=doc.doctype, reference_name=doc.name,
                    )
                )
            frappe.db.commit()
            return results
        except Exception:
            frappe.log_error(title="Failed to send Respond.io Notification", message=frappe.get_traceback())
            return {"status": "error", "message": ERROR_MESSAGE6}

    def send_respond_io_file_message(self, doc, context):
        return self.send_respond_io_message(doc, context, with_pdf=True)

    def send_arabybot_message(self, doc, context, with_pdf=False):
        """ArabyBot template message; same Notification format as Respond.io."""
        try:
            results = send_arabybot_notification(self, doc, context, with_pdf=with_pdf)
            frappe.db.commit()
            return results
        except Exception:
            frappe.log_error(title="Failed to send ArabyBot Notification", message=frappe.get_traceback())
            return {"status": "error", "message": ERROR_MESSAGE6}

    def send_arabybot_file_message(self, doc, context):
        return self.send_arabybot_message(doc, context, with_pdf=True)

    @frappe.whitelist()
    def send_whatsapp_with_pdf(self, doc: object, context: dict):
        if doc.doctype == "Sales Invoice":
            pdf_info = embed_file_in_pdf(doc.name, self.print_format, letterhead=None, language="en")

            if not pdf_info:
                frappe.throw(_(ERROR_MESSAGE2))

            file_path = pdf_info.get("file_path")
            #nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
            with open(file_path, "rb") as pdf_file:
                pdf_base64 = base64.b64encode(pdf_file.read()).decode()
            memory_url = f"data:application/pdf;base64,{pdf_base64}"
        else:
            memory_url = self.create_pdf(doc)
        recipients = self.get_receiver_list(doc, context)
        for receipt in recipients:
            phoneNumber = self.get_receiver_phone_number(receipt)
            doc_conf = frappe.get_doc(DOCNAME)
            url = doc_conf.get("file_url")
            instance = doc_conf.get("instance_id")
            # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
            msg1 = frappe.render_template(self.message, context)
            token = doc_conf.get("token")
            payload = {
                "instanceid": instance,
                "token": token,
                "body": memory_url,
                "filename": f"{doc.name}.pdf",
                "caption": msg1,
                "phone": phoneNumber,
            }
            headers = {"content-type": ERROR_MESSAGE7}
            try:
                response = requests.post(url, headers=headers, data=payload, timeout=30)
                response_json = response.text
                if response.status_code == 200:
                    response_dict = json.loads(response_json)
                    if response_dict.get("sent") and response_dict.get("id"):
                        log_whatsapp_success(msg1, phoneNumber)
                    else:
                        frappe.log_error(
                            title="API Error",
                            message=json.dumps({"invoice": doc.name, "response": response_json}, indent=2),
                        )
                else:
                    frappe.log_error(
                        title="API Error",
                        message=json.dumps({"invoice": doc.name, "response": response_json}, indent=2),
                    )
                return response
            except requests.exceptions.RequestException:
                frappe.log_error(title=ERROR_MESSAGE8, message=frappe.get_traceback())

    def send_whatsapp_without_pdf(self, doc, context):
        doc_conf = frappe.get_doc(DOCNAME)
        url = doc_conf.get("message_url")
        instance = doc_conf.get("instance_id")
        # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
        msg1 = frappe.render_template(self.message, context)
        token = doc_conf.get("token")
        recipients = self.get_receiver_list(doc, context)
        results = []
        for receipt in recipients:
            phoneNumber = self.get_receiver_phone_number(receipt)
            querystring = {
                "instanceid": instance,
                "token": token,
                "phone": phoneNumber,
                "body": msg1,
            }
            try:
                response = requests.get(url, params=querystring)
                response_json = response.text
                if response.status_code == 200:
                    response_dict = json.loads(response_json)
                    if response_dict.get("sent") and response_dict.get("id"):
                        log_whatsapp_success(msg1, phoneNumber)
                        results.append({"phone": phoneNumber, "success": True})
                    else:
                        frappe.log_error(
                            title=ERROR_MESSAGE8,
                            message=json.dumps({"invoice": doc.name, "response": response_json}, indent=2),
                        )
                        results.append({"phone": phoneNumber, "success": False, "raw": response_json})
                else:
                    frappe.log_error("status code is not 200", frappe.get_traceback())
                    results.append({"phone": phoneNumber, "success": False, "status_code": response.status_code})
            except requests.exceptions.RequestException:
                frappe.log_error(
                    title=ERROR_MESSAGE8,
                    message=json.dumps({"invoice": doc.name, "response": response_json}, indent=2),
                )
                results.append({"phone": phoneNumber, "success": False, "error": "request exception"})
        return results

    def get_latest_image_attachment(self, doc):
        """
        Return (file_name, content) of the image to send, or None.

        1. The latest image attached to this Notification record (sidebar Attach):
           a fixed image sent to every recipient whenever the notification fires.
        2. Otherwise the latest image added to doc through the
           "Attach WhatsApp Image" button. Other doc attachments are ignored.
        """
        files = get_notification_images(self.name) or frappe.get_all(
            "File",
            filters={
                "attached_to_doctype": doc.doctype,
                "attached_to_name": doc.name,
                "is_folder": 0,
                "custom_whatsapp_image": 1,
            },
            fields=["name", "file_name"],
            order_by="creation desc",
        )
        for f in files:
            if os.path.splitext(f.file_name or "")[1].lower() not in IMAGE_MIME_TYPES:
                continue
            content = frappe.get_doc("File", f.name).get_content()
            if isinstance(content, str):
                content = content.encode()
            if not content:
                continue
            if len(content) > MAX_IMAGE_SIZE:
                frappe.log_error(
                    title="WhatsApp Image Too Large",
                    message=f"{f.file_name} on {doc.doctype} {doc.name} is larger than 5 MB, sending text only.",
                )
                return None
            return f.file_name, content
        return None

    def send_whatsapp_with_image(self, doc, context, caption=True):
        """
        Send the latest image attached to doc via 4Whats.net sendFile, with the
        rendered message as caption. If no image is attached, fall back to a
        text-only message. With caption=False, only the image is sent (used
        alongside the PDF flow) and nothing is sent when there is no image.
        """
        image = self.get_latest_image_attachment(doc)
        if not image:
            return self.send_whatsapp_without_pdf(doc, context) if caption else []

        file_name, content = image
        mime = IMAGE_MIME_TYPES[os.path.splitext(file_name)[1].lower()]
        # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
        msg = frappe.render_template(self.message, context) if caption else ""
        doc_conf = frappe.get_doc(DOCNAME)
        body = f"data:{mime};base64,{base64.b64encode(content).decode()}"

        results = []
        for receipt in self.get_receiver_list(doc, context):
            phone = self.get_receiver_phone_number(receipt)
            if not phone:
                continue
            payload = {
                "instanceid": doc_conf.get("instance_id"),
                "token": doc_conf.get("token"),
                "phone": phone,
                "body": body,
                "filename": file_name,
                "caption": msg,
            }
            try:
                response = requests.post(
                    doc_conf.get("file_url"), headers={"content-type": ERROR_MESSAGE7}, data=payload, timeout=60
                )
                try:
                    response_dict = response.json()
                except ValueError:
                    response_dict = {}
                if response.status_code == 200 and response_dict.get("sent") and response_dict.get("id"):
                    log_whatsapp_success(msg or file_name, phone)
                    results.append({"phone": phone, "success": True})
                else:
                    frappe.log_error(
                        title="WhatsApp Image Send Error",
                        message=json.dumps(
                            {"doc": f"{doc.doctype} {doc.name}", "status_code": response.status_code, "response": response.text},
                            indent=2,
                        ),
                    )
                    results.append({"phone": phone, "success": False})
            except requests.exceptions.RequestException:
                frappe.log_error(title=ERROR_MESSAGE8, message=frappe.get_traceback())
                results.append({"phone": phone, "success": False, "error": "request exception"})
        return results


    def send_corbit_sms_message(self, doc, context):
        from whatsapp_saudi.overrides.corbit_sms import render_sms_text, send_corbit_sms_bulk

        message = render_sms_text(self.message, context)
        recipients = self.get_receiver_list(doc, context)
        return send_corbit_sms_bulk(recipients, message)

    def initialize_firebase(self):
        """Initialize Firebase only once."""
        try:
            firebase_admin.get_app()
        except ValueError:
            ws = frappe.get_single("Whatsapp Saudi")

            if not ws.firebase_notification:
                frappe.throw("Firebase Notification is disabled in Whatsapp Saudi settings")

            firebase_config = {
                "type": ws.type,
                "project_id": ws.project_id,
                "private_key_id": ws.private_key_id,
                "private_key": ws.private_key.replace("\\n", "\n") if ws.private_key else "",
                "client_email": ws.client_email,
                "client_id": ws.client_id,
                "auth_uri": ws.auth_uri,
                "token_uri": ws.token_uri,
                "auth_provider_x509_cert_url": ws.auth_provider_x509_cert_url,
                "client_x509_cert_url": ws.client_x509_cert_url,
            }

            cred = credentials.Certificate(firebase_config)
            firebase_admin.initialize_app(cred)

    def send_firebase_message(self, doc, context):
        try:
            import json
            import re
            import frappe
            from firebase_admin import messaging

            self.initialize_firebase()

            # Render template
            msg_block = frappe.render_template(self.message, context)

            # Parse JSON safely
            try:

                def escape_body_newlines(match):
                    content = match.group(1)
                    content = content.replace("\n", "\\n").replace("\r", "")
                    return f'"body":"{content}"'

                fixed_msg_block = re.sub(
                    r'"body"\s*:\s*"(.*?)"',
                    escape_body_newlines,
                    msg_block,
                    flags=re.DOTALL
                )

                payload = json.loads(fixed_msg_block)

            except Exception:
                frappe.log_error(
                    title="Firebase Notification JSON Parse Error",
                    message=f"""
                Failed to parse Notification Message as JSON

                Message Content:
                {msg_block}

                Traceback:
                {frappe.get_traceback()}
                """
                    )

                return {
                    "success": False,
                    "error": "Notification Message must be valid JSON"
                }


            try:

                def escape_body_newlines(match):
                    content = match.group(1)
                    content = content.replace("\n", "\\n").replace("\r", "")
                    return f'"body":"{content}"'

                fixed_msg_block = re.sub(
                    r'"body"\s*:\s*"(.*?)"',
                    escape_body_newlines,
                    msg_block,
                    flags=re.DOTALL
                )

                payload = json.loads(fixed_msg_block)

            except Exception:
                frappe.log_error(
                    title="Firebase Notification JSON Parse Error",
                    message=f"""
    Failed to parse Notification Message as JSON

    Message Content:
    {msg_block}

    Traceback:
    {frappe.get_traceback()}
    """
                )

                return {
                    "success": False,
                    "error": "Notification Message must be valid JSON"
                }

            # Extract message block
            message_data = payload.get("message", {})

            client_token = message_data.get("token")
            topic = message_data.get("topic")

            if not client_token and not topic:
                return {
                    "success": False,
                    "error": "Either token or topic is required inside message"
                }

            # Notification content
            notification_block = message_data.get("notification", {})

            title = notification_block.get("title", "")
            body = notification_block.get("body", "")


            raw_data = message_data.get("data", {})
            firebase_data = {}

            if isinstance(raw_data, dict):
                firebase_data = {
                    str(k): str(v)
                    for k, v in raw_data.items()
                }


            if topic:
                firebase_data.setdefault("type", "announcement")
                firebase_data.setdefault("screen", "Announcement")
                firebase_data.setdefault("type", "announcement")
                firebase_data.setdefault("screen", "Announcement")

            elif client_token:
                firebase_data.setdefault("type", "notification")
                firebase_data.setdefault("screen", "Notification")
                firebase_data.setdefault("type", "notification")
                firebase_data.setdefault("screen", "Notification")


            message_args = {}

            if client_token:
                message_args["token"] = client_token

            if topic:
                message_args["topic"] = topic


            if title or body:
                message_args["notification"] = messaging.Notification(
                    title=title,
                    body=body
                )


            if firebase_data:
                message_args["data"] = firebase_data


            message_args["android"] = messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(
                    sound="default",
                    channel_id="default",
                    priority="high"
                )
            )


            message_args["apns"] = messaging.APNSConfig(
                headers={
                    "apns-priority": "10"
                },
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(
                        alert=messaging.ApsAlert(
                            title=title,
                            body=body
                        ),
                        sound="default",
                        badge=1,
                        content_available=True
                    )
                )
            )
            message_args["android"] = messaging.AndroidConfig(
                priority="high",
                notification=messaging.AndroidNotification(
                    sound="default",
                    channel_id="default",
                    priority="high"
                )
            )


            message_args["apns"] = messaging.APNSConfig(
                headers={
                    "apns-priority": "10"
                },
                payload=messaging.APNSPayload(
                    aps=messaging.Aps(
                        alert=messaging.ApsAlert(
                            title=title,
                            body=body
                        ),
                        sound="default",
                        badge=1,
                        content_available=True
                    )
                )
            )


            message = messaging.Message(**message_args)


            response = messaging.send(message)


            frappe.log_error(
                title="Firebase Notification Success",
                message=f"""
            Firebase notification sent successfully

                Document:
                {doc.doctype} - {doc.name}

                Title:
                {title}

                Body:
                {body}

                Client Token:
                {client_token or "N/A"}

                Topic:
                {topic or "N/A"}

                Data:
                {json.dumps(firebase_data, indent=2)}

                Firebase Message ID:
                {response}
                """
                        )

            frappe.get_doc({
                "doctype": "whatsapp saudi success log",
                "title": title,
                "message": body,
                "to_number": client_token or topic or "",
                "time": frappe.utils.now_datetime()
            }).insert(ignore_permissions=True)
            frappe.msgprint('Message sent successfully')


            return {
                "success": True,
                "message_id": response
            }

        except Exception:


            frappe.log_error(
                title="Firebase Notification Failed",
                message=frappe.get_traceback()
            )
            frappe.msgprint('Failed to send message. Please check the logs for more details.')

            return {
                "success": False,
                "error": frappe.get_traceback()
            }
    def send(self, doc):
        context = {"doc": doc, "alert": self, "comments": None}

        if doc.get("_comments"):
            context["comments"] = json.loads(doc.get("_comments"))

        if self.is_standard:
            self.load_standard_properties(context)

        if self.channel == FIREBASE_CHANNEL:
            try:
                frappe.enqueue(
                    self.send_firebase_message,
                    queue="long",
                    timeout=600,
                    doc=doc,
                    context=context
                )
            except Exception:
                frappe.log_error(
                    title="Failed to send Firebase notification",
                    message=frappe.get_traceback()
                )

        elif self.channel == CORBIT_SMS_CHANNEL:
            try:
                frappe.enqueue(
                    self.send_corbit_sms_message,
                    queue="long",
                    timeout=600,
                    doc=doc,
                    context=context
                )
            except Exception:
                frappe.log_error(
                    title="Failed to send Corbit SMS notification",
                    message=frappe.get_traceback()
                )

        elif self.channel == DOCNAME:

            rasayel_api = frappe.get_doc(DOCNAME).whatsapp_provider

            try:
                if self.attach_print and self.print_format:
                    fn = {
                        "Rasayel": self.rasayel_whatsapp_file_message,
                        "Bevatel": self.send_bevatel_file_template_message,
                        RESPOND_IO_PROVIDER: self.send_respond_io_file_message,
                        ARABYBOT_PROVIDER: self.send_arabybot_file_message,
                    }.get(rasayel_api, self.send_whatsapp_with_pdf)
                else:
                    fn = {
                        "Rasayel": self.rasayel_whatsapp_message,
                        "Bevatel": self.send_bevatel_template_message,
                        RESPOND_IO_PROVIDER: self.send_respond_io_message,
                        ARABYBOT_PROVIDER: self.send_arabybot_message,
                    }.get(rasayel_api, self.send_whatsapp_without_pdf)

                # "Attach Image": send the latest image added with the "Attach WhatsApp Image"
                # button on the doc (4Whats.net only).
                # Without attach_print the image carries the message as caption (falls back
                # to text when no image); with attach_print the image is sent after the PDF.
                send_image = self.get("custom_attach_image") and rasayel_api not in (
                    "Rasayel", "Bevatel", RESPOND_IO_PROVIDER, ARABYBOT_PROVIDER
                )
                if send_image and not (self.attach_print and self.print_format):
                    fn = self.send_whatsapp_with_image

                frappe.enqueue(fn, queue="long", timeout=600, doc=doc, context=context)

                if send_image and self.attach_print and self.print_format:
                    frappe.enqueue(
                        self.send_whatsapp_with_image, queue="long", timeout=600,
                        doc=doc, context=context, caption=False,
                    )

            except Exception:
                frappe.log_error(
                    title="Failed to send WhatsApp notification",
                    message=frappe.get_traceback()
                )

        else:
            try:
                super(ERPGulfNotification, self).send(doc)
            except Exception:
                frappe.log_error(
                    title="Failed to send standard notification",
                    message=frappe.get_traceback()
                )

@frappe.whitelist()
def create_pdf1(doctype: str, docname: str, print_format: str):
    try:
        file = frappe.get_print(doctype, docname, print_format)
        if isinstance(file, str) and "Uncaught Server Exception" in file:
            return Response(
                json.dumps({"error": "Uncaught Server Exception detected."}),
                status=500,
                mimetype=Type,
            )
        file = frappe.get_print(doctype, docname, print_format, as_pdf=True)
        pdf_bytes = file if isinstance(file, (bytes, bytearray)) else io.BytesIO(file).getvalue()
        pdf_base64 = base64.b64encode(pdf_bytes).decode()
        return f"data:application/pdf;base64,{pdf_base64}"
    except frappe.PrintFormatError:
        frappe.local.response["http_status_code"] = 500
        return {"error": "An issue occurred while generating the PDF."}
    except (frappe.DoesNotExistError, frappe.PermissionError, frappe.ValidationError) as e:
        frappe.local.response["http_status_code"] = 500
        frappe.log_error(f"Error in create_pdf1: {str(e)}", "Custom Function Error")
        return {"error": "Something went wrong. Please try again later."}


@frappe.whitelist()
def send_whatsapp_with_pdf1(message: str, docname: str, doctype: str, print_format: str):
    try:
        memory_url = create_pdf1(doctype, docname, print_format)
    except (frappe.DoesNotExistError, frappe.PermissionError, frappe.ValidationError, frappe.PrintFormatError) as e:
        frappe.log_error(
            title="Error creating PDF",
            message=f"Error generating PDF for {docname} with format {print_format}. Error: {str(e)}",
        )
        return {
            "status": "error",
            "message": f"Error generating PDF for {docname} with format {print_format}. Please check the print format and try again.",
        }

    xml_file = None
    cleared_xml_file_name = f"Cleared xml file {docname}.xml"
    reported_xml_file_name = f"Reported xml file {docname}.xml"
    for attachment in frappe.get_all("File", filters={"attached_to_name": docname}, fields=["file_name"]):
        if attachment.get("file_name") in [cleared_xml_file_name, reported_xml_file_name]:
            xml_file = os.path.join(frappe.local.site, "private", "files", attachment["file_name"])
            break

    if not xml_file:
        frappe.throw(
            _("No XML file found for the invoice {0}. Please ensure the XML file is attached.").format(docname)
        )

    whatsapp_config = frappe.get_doc(DOCNAME)
    sales_invoice = frappe.get_doc("Sales Invoice", docname)
    if sales_invoice.get("docstatus") == 2:
        frappe.throw(_(ERROR_MESSAGE5))
        return {"status": "error", "message": ERROR_MESSAGE5}

    phone = get_invoice_whatsapp_number(sales_invoice)
    if not phone:
        return {"status": "error", "message": "No WhatsApp number found for the customer"}

    phonenumber = normalize_phone(phone)
    payload = {
        "instanceid": whatsapp_config.get("instance_id"),
        "token": whatsapp_config.get("token"),
        "body": memory_url,
        "filename": docname,
        "caption": message,
        "phone": phonenumber,
    }
    headers = {"content-type": ERROR_MESSAGE7}
    try:
        response = requests.post(whatsapp_config.get("file_url"), headers=headers, data=payload, files=[], timeout=30)
        response_json = response.text
        if response.status_code == 200:
            response_dict = json.loads(response_json)
            if response_dict.get("sent") and response_dict.get("id"):
                log_whatsapp_success(message, phonenumber)
                response_dict["success"] = True
                response_dict["message"] = Tittle1
            else:
                frappe.log_error(ERROR_MESSAGE, frappe.get_traceback())
                return {"status": "error", "message": "Failed to send message, check API access."}
        else:
            frappe.log_error("Status code is not 200", frappe.get_traceback())
            return {"status": "error", "message": "Failed to send message, non-200 response."}
    except requests.exceptions.RequestException:
        frappe.log_error(title=ERROR_MESSAGE8, message=frappe.get_traceback())
        return {"status": "error", "message": "Error in sending WhatsApp message."}
    return {"status": "success", "message": "Message sent successfully."}


@frappe.whitelist()
def rasayel_whatsapp_message1(phone: str, message: str):
    """API: send a Rasayel template message. System Manager only."""
    frappe.only_for("System Manager")
    return _rasayel_whatsapp_message1(phone, message)


def _rasayel_whatsapp_message1(phone, message):
    """Internal: no permission check. Also used by send_otp before login."""
    try:
        doc = frappe.get_doc(DOCNAME)
        url = doc.get("raseyel_message_api")
        channel_id = int(doc.get("channel_id"))
        message_template_id = int(doc.get("message_template_id"))
        token = doc.get("raseyel_authorization_token")
        payload = json.dumps({
            "phone": phone,
            "channel_id": channel_id,
            "type": "TEMPLATE",
            "template": {
                "message_template_id": message_template_id,
                "components": [{"type": "BODY", "parameters": [{"type": "TEXT", "text": message}]}],
            },
        })
        headers = {"Authorization": token, "Content-Type": Type}
        response = requests.post(url, headers=headers, data=payload)
        if response.status_code != 200:
            frappe.log_error(
                title="Rasayel WhatsApp API Error",
                message=f"Status: {response.status_code}\nResponse: {response.text}",
            )
            return frappe.Response(
                json.dumps({"status": "error", "message": "Failed to send WhatsApp message", "response": response.text}),
                status=500,
                mimetype=Type,
            )
        return frappe.Response(
            json.dumps({"status": "success", "response": json.loads(response.text)}),
            status=200,
            mimetype=Type,
        )
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Rasayel WhatsApp Message Exception")
        return frappe.Response(
            json.dumps({"status": "error", "message": str(e)}),
            status=500,
            mimetype=Type,
        )


@frappe.whitelist()
def upload_file_pdf(doctype: str, docname: str, print_format: str):
    try:
        memory_url = create_pdf1(doctype, docname, print_format)
    except Exception as e:
        frappe.log_error(title="Error creating PDF", message=f"Error generating PDF for {docname} - {str(e)}")
        return {"status": "error", "message": "PDF generation failed."}
    return _resolve_xml_and_upload(docname, memory_url)


def upload_file_pdfa3(doctype, docname, print_format):
    memory_url = generate_pdf_base64_rasayel(docname, print_format)

    if not memory_url:
        return {"error": "Failed to generate PDF"}

    return _resolve_xml_and_upload(docname, memory_url)

@frappe.whitelist()
def rasayel_whatsapp_file_message_pdf(doctype: str, docname: str, print_format: str):
    try:
        return _rasayel_resolve_and_send(upload_file_pdf, doctype, docname, print_format)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Rasayel File Message Error")
        return {"error": "Exception while sending file message"}


@frappe.whitelist()
def rasayel_whatsapp_file_message_pdfa3(doctype: str, docname: str, print_format: str, phone: str | None = None):
    try:
        return _rasayel_resolve_and_send(upload_file_pdfa3, doctype, docname, print_format, phone)
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Rasayel File Message Error")
        return {"error": "Exception while sending file message"}


@frappe.whitelist()
def send_bevatel_file_template_message_pdf(doctype: str, docname: str, print_format: str):
    return _send_bevatel_pdf_message(
        doctype, docname, print_format,
        lambda name, fmt: bevatel_create_pdf(doctype, name, fmt),
    )


@frappe.whitelist()
def send_bevatel_file_template_message_pdf_a3(doctype: str, docname: str, print_format: str, phone: str | None = None):
    return _send_bevatel_pdf_message(
        doctype, docname, print_format,
        lambda name, fmt: embed_public_file_in_pdf(name, fmt, letterhead=None, language="en"),
        phone=phone,
    )


def send_respond_io_invoice(docname, print_format, letterhead=None, language="en", phone=None, pdf_a3=True):
    """
    Sales Invoice "Send Invoice to WhatsApp" buttons via respond.io.
    The template, language and optional varN / buttonN lines come from the Invoice
    Template fields on the Respond.io tab of Whatsapp Saudi, rendered for this invoice.
    The invoice PDF (PDF/A-3 with ZATCA XML when pdf_a3) is sent as the document header.
    Without phone, the customer's WhatsApp number (or the contact's mobile) is used.
    """
    invoice = frappe.get_doc("Sales Invoice", docname)
    invoice.check_permission("read")
    if invoice.docstatus == 2:
        return {"status": "error", "message": _(ERROR_MESSAGE5)}

    ws = frappe.get_single(DOCNAME)
    template_name = (ws.get("respond_io_invoice_template_name") or "").strip()
    template_language = (ws.get("respond_io_invoice_language") or "").strip()
    if not template_name or not template_language:
        return {
            "status": "error",
            "message": _(
                "Set Invoice Template and Invoice Template Language on the Respond.io tab of Whatsapp Saudi"
            ),
        }
    # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
    # Audited: the variables field is System Manager-only settings.
    rendered = frappe.render_template(ws.get("respond_io_invoice_variables") or "", {"doc": invoice})
    parsed = ERPGulfNotification.parse_message_block(None, rendered)

    if not phone:
        phone = get_invoice_whatsapp_number(invoice)
    if not phone:
        return {"status": "error", "message": _("No WhatsApp number found for the customer")}

    if pdf_a3:
        document_url = embed_public_file_in_pdf(docname, print_format, letterhead=letterhead, language=language)
    else:
        document_url = bevatel_create_pdf("Sales Invoice", docname, print_format)
    if not document_url or not isinstance(document_url, str):
        return {"status": "error", "message": _(ERROR_MESSAGE2)}

    components = build_respond_io_components(
        body_params=_respond_io_var_params(parsed),
        document_url=document_url,
        filename=f"{docname}.pdf",
        button_components=_respond_io_button_params(parsed),
    )
    result = send_respond_io_template(
        phone, template_name, template_language, components,
        contact_name=_respond_io_contact_name(invoice, phone), retry_delays=(),
        reference_doctype="Sales Invoice", reference_name=invoice.name,
    )
    frappe.db.commit()

    if result.get("status") == "success":
        return {"status": "success", "message": _("WhatsApp message sent successfully!")}
    if result.get("status") == "queued":
        # Shown as a (green) success popup: the send is scheduled, not failed.
        return {"status": "success", "message": result.get("message")}
    error = result.get("error")
    return {
        "status": "error",
        "message": error if isinstance(error, str) else _("Failed to send WhatsApp message via Respond.io"),
    }


def _normalize_whatsapp_result(result):
    """Normalize any Rasayel/Bevatel/WhatsApp response to {status, message} for frontend popups."""
    if not isinstance(result, dict):
        return {"status": "error", "message": _("Unexpected response from API")}
    # Already normalized
    if result.get("status") in ("success", "error"):
        msg = result.get("message") or (
            _("WhatsApp message sent successfully!") if result["status"] == "success"
            else _("Failed to send WhatsApp message")
        )
        return {"status": result["status"], "message": msg}
    # success key (rasayel_whatsapp_file_message returns {"success": True, ...})
    if result.get("success") is True:
        return {"status": "success", "message": result.get("message", _("WhatsApp message sent successfully!"))}
    # error key
    if "error" in result:
        raw = result.get("raw", "")
        detail = ""
        if raw:
            try:
                raw_dict = json.loads(raw) if isinstance(raw, str) else raw
                errors = raw_dict.get("errors", [])
                if errors:
                    detail = "; ".join(e.get("message", "") for e in errors if e.get("message"))
            except Exception:
                pass
        msg = detail or result.get("error") or _("Failed to send WhatsApp message")
        return {"status": "error", "message": msg}
    return {"status": "error", "message": _("Failed to send WhatsApp message")}


@frappe.whitelist()
def get_whatsapp_pdf(message: str, docname: str, doctype: str, print_format: str):
    try:
        provider = frappe.get_doc(DOCNAME).whatsapp_provider
        if provider == "Rasayel":
            result = rasayel_whatsapp_file_message_pdf(doctype, docname, print_format)
        elif provider == "Bevatel":
            frappe.log_error(title="log1", message="entered")
            result = send_bevatel_file_template_message_pdf(doctype, docname, print_format)
        elif provider == RESPOND_IO_PROVIDER:
            result = send_respond_io_invoice(docname, print_format, pdf_a3=False)
        elif provider == ARABYBOT_PROVIDER:
            result = send_arabybot_invoice(docname, print_format, pdf_a3=False)
        else:
            result = send_whatsapp_with_pdf1(message, docname, doctype, print_format)
        return _normalize_whatsapp_result(result)
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Rasayel File Message Error")
        return {"status": "error", "message": str(e)}


@frappe.whitelist()
def get_whatsapp_pdf_a3(
    message: str,
    docname: str,
    doctype: str,
    print_format: str,
    letterhead: str | None = None,
    phone: str | None = None,
    language: str | None = None,
):
    try:
        provider = frappe.get_doc(DOCNAME).whatsapp_provider

        if provider == "Rasayel":
            return rasayel_whatsapp_file_message_pdfa3(
                doctype,
                docname,
                print_format,
                phone
            )

        elif provider == "Bevatel":
            return send_bevatel_file_template_message_pdf_a3(doctype, docname, print_format, phone)
        elif provider == "WAWP":
            from whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi import (
                send_wawp_invoice_pdf
            )

            return send_wawp_invoice_pdf(
                docname=docname,
                phone=phone,
                print_format=print_format
            )
        elif provider == RESPOND_IO_PROVIDER:
            return send_respond_io_invoice(
                docname, print_format, letterhead=letterhead, language=language or "en", phone=phone
            )
        elif provider == ARABYBOT_PROVIDER:
            return send_arabybot_invoice(
                docname, print_format, letterhead=letterhead, language=language or "en", phone=phone
            )
        else:
            return send_whatsapp_with_pdf_a3(
                message,
                docname,
                doctype,
                print_format,
                letterhead,
                phone=phone
            )
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Rasayel File Message Error")
        return {"status": "error", "message": str(e)}


@frappe.whitelist()
def send_whatsapp_text(message: str, phone: str):
    """API: send a plain WhatsApp text (4Whats.net). System Manager only."""
    frappe.only_for("System Manager")
    return _send_whatsapp_text(message, phone)


def _send_whatsapp_text(message, phone):
    """Internal: no permission check. Also used by send_otp before login."""
    try:
        doc = frappe.get_doc(DOCNAME)
        phone = normalize_phone(phone)
        if not phone:
            return {"success": False, "message": "Phone number is required"}
        if not message:
            return {"success": False, "message": "Message is required"}
        payload = {
            "instanceid": doc.instance_id,
            "token": doc.token,
            "phone": phone,
            "body": message,
        }
        headers = {"Content-Type": ERROR_MESSAGE7}
        response = requests.post(doc.message_url, data=payload, headers=headers, timeout=30)
        if response.status_code == 200:
            response_dict = json.loads(response.text)
            if response_dict.get("sent"):
                log_whatsapp_success(message, phone)
                return {"status": "success"}
        return {"status": "error"}
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "WhatsApp Send Error")
        return {"success": False, "error": str(e)}


IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
MAX_IMAGE_SIZE = 5 * 1024 * 1024  # WhatsApp image limit: 5 MB


def get_notification_images(notification: str):
    """Image Files attached to a Notification record, newest first."""
    files = frappe.get_all(
        "File",
        filters={
            "attached_to_doctype": "Notification",
            "attached_to_name": notification,
            "is_folder": 0,
        },
        fields=["name", "file_name"],
        order_by="creation desc",
    )
    return [f for f in files if os.path.splitext(f.file_name or "")[1].lower() in IMAGE_MIME_TYPES]


@frappe.whitelist()
def has_whatsapp_image_notification(doctype: str):
    """
    True if an enabled Whatsapp Saudi notification with "Attach Image" exists for
    doctype that has no image attached to the Notification itself, i.e. one that
    needs the per-document "Attach WhatsApp Image" button.
    """
    notifications = frappe.get_all(
        "Notification",
        filters={
            "document_type": doctype,
            "channel": DOCNAME,
            "enabled": 1,
            "custom_attach_image": 1,
        },
        pluck="name",
    )
    return any(not get_notification_images(name) for name in notifications)


@frappe.whitelist()
def mark_whatsapp_image(file_name: str):
    """Flag an uploaded File as the image to send with WhatsApp notifications."""
    file_doc = frappe.get_doc("File", file_name)
    if not (file_doc.attached_to_doctype and file_doc.attached_to_name):
        frappe.throw(_("File is not attached to a document"))
    frappe.has_permission(
        file_doc.attached_to_doctype, "write", file_doc.attached_to_name, throw=True
    )

    _validate_whatsapp_image(file_doc)
    file_doc.db_set("custom_whatsapp_image", 1)
    return {"status": "success"}


def _validate_whatsapp_image(file_doc):
    if os.path.splitext(file_doc.file_name or "")[1].lower() not in IMAGE_MIME_TYPES:
        frappe.throw(_("Unsupported image type. Allowed: {0}").format(", ".join(IMAGE_MIME_TYPES)))
    if (file_doc.file_size or 0) > MAX_IMAGE_SIZE:
        frappe.throw(_("Image is larger than 5 MB"))


def _get_own_unattached_file(file_name):
    file_doc = frappe.get_doc("File", file_name)
    if file_doc.attached_to_doctype or file_doc.attached_to_name:
        frappe.throw(_("File is already attached to a document"))
    if file_doc.owner != frappe.session.user:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return file_doc


@frappe.whitelist()
def mark_pending_whatsapp_image(file_name: str, doctype: str):
    """
    Flag an unattached File uploaded from an unsaved document. It is linked to
    the document by link_pending_whatsapp_image once the document is inserted.
    """
    if not frappe.has_permission(doctype, "create"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    file_doc = _get_own_unattached_file(file_name)
    _validate_whatsapp_image(file_doc)
    file_doc.db_set("custom_whatsapp_image", 1)
    return {"status": "success"}


def link_pending_whatsapp_image(doc, method=None):
    """
    after_insert hook (all doctypes): attach the image picked with
    "Attach WhatsApp Image" before the first save to the new document.
    Runs before "New" notifications are evaluated, so the image is sent with them.
    """
    file_name = doc.get("__whatsapp_image")
    if not file_name or not isinstance(file_name, str):
        return
    try:
        file_doc = _get_own_unattached_file(file_name)
        if not file_doc.custom_whatsapp_image:
            return
        file_doc.db_set(
            {"attached_to_doctype": doc.doctype, "attached_to_name": doc.name},
            update_modified=False,
        )
    except Exception:
        frappe.log_error(
            title="WhatsApp Image Link Failed",
            message=f"Could not link {file_name} to {doc.doctype} {doc.name}\n{frappe.get_traceback()}",
        )
    finally:
        doc.delete_key("__whatsapp_image")


@frappe.whitelist()
def test_respond_io_message(phone: str):
    """
    "Send Test Message" button for Respond.io: sends the Invoice Template from the
    Respond.io tab, with its variables and PDF header, built from the latest
    submitted Sales Invoice, to the test number.
    """
    frappe.only_for("System Manager")
    if not (phone or "").strip():
        return {"status": "error", "message": _("Set To Number (for testing) first")}
    docname = frappe.db.get_value(
        "Sales Invoice", {"docstatus": 1}, "name", order_by="creation desc"
    )
    if not docname:
        return {"status": "error", "message": _("Submit at least one Sales Invoice to send a test")}
    print_format = frappe.get_meta("Sales Invoice").default_print_format or "Standard"
    result = send_respond_io_invoice(docname, print_format, phone=phone.strip(), pdf_a3=False)
    if result.get("status") == "success":
        result["message"] = _("Test sent using Sales Invoice {0}").format(docname)
    return result


def send_bevatel_otp_message(phone: str, otp_code: str):
    """Internal (not callable from the browser): used by send_otp before login."""
    try:
        doc = frappe.get_doc(DOCNAME)
        phone_number = normalize_phone_bavatel(phone)
        payload = {
            "inbox_id": doc.inbox_id,
            "contact": {"phone_number": phone_number},
            "message": {
                "template": {
                    "name": doc.template_name,
                    "language": doc.language or "en",
                    "parameters": {"body": [otp_code]},
                }
            },
        }
        headers = {
            "api_account_id": doc.account_id,
            "api_access_token": doc.access_token,
            "Content-Type": Type,
        }
        response = requests.post(doc.bavatel_file_url, headers=headers, json=payload, timeout=30)
        response_data = response.json()
        results = []
        log_bevatel_response(response=response, response_data=response_data, phone_number=phone_number, results=results)
        return results[0] if results else {"status": "error"}
    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Bevatel OTP Send Error")
        return {"status": "error", "error": str(e)}


def send_otp(phone: str, otp_code: str):
    """
    Send an OTP via WhatsApp, routing to whichever provider is configured on the Whatsapp Saudi settings.
    Not callable from the browser: employee_app and readymix call it server-side with frappe.call
    before the user is logged in, so it uses the internal senders without permission checks.
    """
    doc = frappe.get_doc(DOCNAME)
    if doc.get("corbit_enabled") and doc.get("corbit_use_for_otp"):
        from whatsapp_saudi.overrides.corbit_sms import send_corbit_sms
        return send_corbit_sms(phone, build_otp_message(otp_code), allow_duplicate=True)
    provider = doc.whatsapp_provider
    if provider == "Rasayel":
        return _rasayel_whatsapp_message1(phone, otp_code)
    elif provider == "Bevatel":
        return send_bevatel_otp_message(phone, otp_code)
    else:
        return _send_whatsapp_text(build_otp_message(otp_code), phone)


def build_otp_message(otp_code):
    return (
        f"رمز التحقق لتسجيل الدخول هو {otp_code}.\n"
        "هذا الرمز صالح لمدة 5 دقائق. يُرجى عدم مشاركته مع أي شخص.\n\n"
        f"Your login verification code is {otp_code}. This code is valid for 5 minutes. Please do not share it with anyone."
    )


@frappe.whitelist(allow_guest=False)
def send_firebase_notification(title,body,client_token="",topic=""):
    """API: send a Firebase push. System Manager only."""
    frappe.only_for("System Manager")
    return _send_firebase_notification(title, body, client_token=client_token, topic=topic)


def _send_firebase_notification(title,body,client_token="",topic=""):
    """Internal: no permission check."""

    if client_token == "" and topic == "":
            return  Response(json.dumps({"message": "Please provide either client token or topic to send message to Firebase" , "message_sent": 0}), status=417, mimetype='application/json')
    try:

        try:
            firebase_admin.get_app()
        except ValueError:
            firebase_path = frappe.get_site_path("private", "firebase.json")
            cred = credentials.Certificate(firebase_path)
            firebase_admin.initialize_app(cred)

        if client_token != "":
            message = messaging.Message(
            notification=messaging.Notification(
                title=title,
                body=body,
            ),
            token=client_token,
            )

        if topic != "":
            message = messaging.Message(
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                topic=topic,
            )
        return {'message': 'Successfully sent message', 'response': messaging.send(message)}
    except Exception as e:
        error_message = str(e)
        frappe.response['message'] = 'Failed to send firebase message'
        frappe.response['error'] = error_message
        frappe.response['http_status_code'] = 500
        return frappe.response


@frappe.whitelist()
def test_firebase_push(
    title="Test Notification",
    body="Firebase is working successfully",
    client_token="",
    topic=""
):
    frappe.only_for("System Manager")
    if not client_token and not topic:
        frappe.throw("Please provide either client_token or topic")

    try:
        response = _send_firebase_notification(
            title=title,
            body=body,
            client_token=client_token,
            topic=topic
        )

        frappe.log_error(
            title="Firebase Test Success",
            message=f"""
Firebase test notification sent successfully

Title: {title}
Body: {body}
Client Token: {client_token or "N/A"}
Topic: {topic or "N/A"}
Firebase Response: {response}
"""
        )

        return {
            "status": "success",
            "title": title,
            "body": body,
            "client_token": client_token,
            "topic": topic,
            "firebase_response": response
        }

    except Exception:
        error_trace = frappe.get_traceback()

        frappe.log_error(
            title="Firebase Test Failed",
            message=f"""
Firebase test notification failed

Title: {title}
Body: {body}
Client Token: {client_token or "N/A"}
Topic: {topic or "N/A"}

Error:
{error_trace}
"""
        )

        return {
            "status": "failed",
            "title": title,
            "body": body,
            "client_token": client_token,
            "topic": topic,
            "error": error_trace
        }

