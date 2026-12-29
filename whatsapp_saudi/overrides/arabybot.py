"""ArabyBot WhatsApp provider (https://arabybot.com) — POST /api/v1/messages/template.

Sends approved WhatsApp templates from the company's own number, through Meta's official
WhatsApp Business API. Settings live on the "Whatsapp Saudi" single doctype, "ArabyBot" tab.
API description: https://arabybot.com/openapi-send.json
"""

import json
import re

import frappe
import requests
from frappe import _

from whatsapp_saudi.overrides.pdf_a3 import (
    bevatel_create_pdf,
    embed_public_file_in_pdf,
    get_invoice_whatsapp_number,
)

ARABYBOT_PROVIDER = "ArabyBot"
SETTINGS_DOCTYPE = "Whatsapp Saudi"
SEND_URL = "https://app.arabybot.com/api/v1/messages/template"
TIMEOUT = (5, 30)


class ArabyBotConfigError(Exception):
    pass


def get_arabybot_config():
    settings = frappe.get_single(SETTINGS_DOCTYPE)
    key = (settings.get_password("arabybot_api_key", raise_exception=False) or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    if not key:
        raise ArabyBotConfigError(_("ArabyBot API Key is required in Whatsapp Saudi settings"))
    return {
        # Only site_config.json can change the address (used by the tests).
        "url": frappe.conf.get("arabybot_send_url") or SEND_URL,
        "key": key,
        "send_from": re.sub(r"\D", "", settings.get("arabybot_send_from") or ""),
    }


def numbered_values(parsed, prefix):
    """var1, var2 ... var10 (or button1, button2 ...) -> their values in numeric order."""
    keys = [k for k in parsed if re.fullmatch(prefix + r"\d+", k)]
    return [parsed[k] for k in sorted(keys, key=lambda k: int(k[len(prefix):]))]


def send_arabybot_template(
    phone, template_name, language, variables=None, buttons=None,
    document_url=None, filename=None, config=None,
):
    """
    Send one approved template. Returns {"status": "success"|"failed", "phone", ...}.

    Every message carries its own reference, and ArabyBot never sends the same reference
    twice. So when the connection is cut before the answer arrives, the request is repeated
    once without any risk of a second message.
    """
    from whatsapp_saudi.overrides.whtatsapp_notification import log_whatsapp_success, normalize_phone

    phone = "".join(ch for ch in normalize_phone(str(phone or "")) if ch.isdigit())
    if not phone:
        return {"status": "failed", "phone": phone, "error": _("Phone number is required")}
    if not template_name or not language:
        return {"status": "failed", "phone": phone, "error": _("Template name and language are required")}

    try:
        config = config or get_arabybot_config()
    except ArabyBotConfigError as e:
        frappe.log_error(title="ArabyBot configuration error", message=str(e))
        return {"status": "failed", "phone": phone, "error": str(e)}

    payload = {
        "to": phone,
        "template": template_name,
        "language": language,
        "reference": f"erpnext-{frappe.generate_hash(length=24)}",
    }
    if config["send_from"]:
        payload["from"] = config["send_from"]
    if variables:
        payload["variables"] = variables
    if buttons:
        payload["buttons"] = buttons
    if document_url:
        payload["header"] = {"link": document_url, "filename": filename or "document.pdf"}

    headers = {"Accept": "application/json", "Authorization": f"Bearer {config['key']}"}
    response = None
    for attempt in range(2):
        try:
            response = requests.post(
                config["url"], json=payload, headers=headers, timeout=TIMEOUT, allow_redirects=False
            )
            break
        except requests.exceptions.RequestException:
            if attempt == 1:
                frappe.log_error(title="ArabyBot Request Failed", message=frappe.get_traceback())
                return {"status": "failed", "phone": phone, "error": _("ArabyBot did not answer")}

    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    # 202 means WhatsApp stopped answering: the message may have arrived, so it is not a success.
    if response.status_code == 200 and data.get("success"):
        log_whatsapp_success(data.get("message_id") or f"ArabyBot {data.get('id')}", phone)
        return {"status": "success", "phone": phone, "response": data}

    error = data.get("message_en") or data.get("error_code") or f"HTTP {response.status_code}"
    frappe.log_error(
        title="ArabyBot API Error",
        message=json.dumps(
            {
                "phone": f"+{phone}",
                "status_code": response.status_code,
                "request": payload,
                "response": data or response.text[:2000],
            },
            indent=2,
            ensure_ascii=False,
        ),
    )
    return {
        "status": "failed",
        "phone": phone,
        "status_code": response.status_code,
        "code": data.get("error_code"),
        "error": error,
    }


def send_arabybot_notification(notification, doc, context, with_pdf=False):
    """
    Notification channel. Message format, one per line:
        template_name="invoice_ready"
        language="ar"
        var1="{{ doc.customer_name }}"      (body {{1}}; omit if the body has no variables)
        button1="{{ doc.name }}"            (value of the first variable button)
    With with_pdf, the print is sent as the template's document header.
    """
    # Audited: notification.message is admin-controlled Notification configuration.
    # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
    parsed = notification.parse_message_block(frappe.render_template(notification.message or "", context))
    template_name = parsed.get("template_name") or parsed.get("message_template_id")
    language = parsed.get("language") or parsed.get("language_code")
    if not template_name or not language:
        frappe.log_error(
            title="ArabyBot Notification Config Error",
            message=f'Notification "{notification.name}" must set template_name="..." and language="..." in its message.',
        )
        return {"status": "error", "message": "template_name and language are required"}

    try:
        config = get_arabybot_config()
    except ArabyBotConfigError as e:
        frappe.log_error(title="ArabyBot configuration error", message=str(e))
        return {"status": "error", "message": str(e)}

    document_url = None
    if with_pdf:
        if doc.doctype == "Sales Invoice":
            document_url = embed_public_file_in_pdf(
                doc.name, notification.print_format, letterhead=None, language="en"
            )
        else:
            document_url = bevatel_create_pdf(doc.doctype, doc.name, notification.print_format)
        if not isinstance(document_url, str):
            frappe.throw(_("Failed to generate PDF/A-3 file!"))

    return [
        send_arabybot_template(
            recipient, template_name, language,
            variables=numbered_values(parsed, "var"),
            buttons=numbered_values(parsed, "button"),
            document_url=document_url,
            filename=f"{doc.name}.pdf",
            config=config,
        )
        for recipient in notification.get_receiver_list(doc, context)
        if recipient
    ]


def send_arabybot_invoice(docname, print_format, letterhead=None, language="en", phone=None, pdf_a3=True):
    """
    Sales Invoice "Send Invoice to WhatsApp" buttons, with the Invoice Template fields of the
    ArabyBot tab. The PDF (PDF/A-3 with the ZATCA XML when pdf_a3) is the document header.
    Without phone, the customer's WhatsApp number (or the contact's mobile) is used.
    """
    from whatsapp_saudi.overrides.whtatsapp_notification import ERPGulfNotification

    invoice = frappe.get_doc("Sales Invoice", docname)
    invoice.check_permission("read")
    if invoice.docstatus == 2:
        return {"status": "error", "message": _("Document is cancelled")}

    settings = frappe.get_single(SETTINGS_DOCTYPE)
    template_name = (settings.get("arabybot_invoice_template_name") or "").strip()
    template_language = (settings.get("arabybot_invoice_language") or "").strip()
    if not template_name or not template_language:
        return {
            "status": "error",
            "message": _(
                "Set Invoice Template and Invoice Template Language on the ArabyBot tab of Whatsapp Saudi"
            ),
        }

    phone = phone or get_invoice_whatsapp_number(invoice)
    if not phone:
        return {"status": "error", "message": _("No WhatsApp number found for the customer")}

    # Audited: the variables field is System Manager-only settings.
    # nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
    rendered = frappe.render_template(settings.get("arabybot_invoice_variables") or "", {"doc": invoice})
    parsed = ERPGulfNotification.parse_message_block(None, rendered)

    if pdf_a3:
        document_url = embed_public_file_in_pdf(docname, print_format, letterhead=letterhead, language=language)
    else:
        document_url = bevatel_create_pdf("Sales Invoice", docname, print_format)
    if not document_url or not isinstance(document_url, str):
        return {"status": "error", "message": _("Failed to generate PDF/A-3 file!")}

    result = send_arabybot_template(
        phone, template_name, template_language,
        variables=numbered_values(parsed, "var"),
        buttons=numbered_values(parsed, "button"),
        document_url=document_url,
        filename=f"{docname}.pdf",
    )
    if result["status"] == "success":
        return {"status": "success", "message": _("WhatsApp message sent successfully!")}
    return {"status": "error", "message": result["error"]}


@frappe.whitelist()
def test_arabybot_message(phone: str):
    """
    "Send Test Message" button: sends the Invoice Template of the ArabyBot tab, with its
    variables and the PDF of the latest submitted Sales Invoice, to the test number.
    """
    frappe.only_for("System Manager")
    if not (phone or "").strip():
        return {"status": "error", "message": _("Set To Number (for testing) first")}
    docname = frappe.db.get_value("Sales Invoice", {"docstatus": 1}, "name", order_by="creation desc")
    if not docname:
        return {"status": "error", "message": _("Submit at least one Sales Invoice to send a test")}
    print_format = frappe.get_meta("Sales Invoice").default_print_format or "Standard"
    result = send_arabybot_invoice(docname, print_format, phone=phone.strip(), pdf_a3=False)
    if result.get("status") == "success":
        result["message"] = _("Test sent using Sales Invoice {0}").format(docname)
    return result
