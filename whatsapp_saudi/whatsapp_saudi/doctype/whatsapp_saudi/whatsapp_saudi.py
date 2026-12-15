from pathlib import Path
from frappe.model.document import Document
from whatsapp_saudi.overrides.whtatsapp_notification import normalize_phone
import requests
import frappe
import logging
import json
import io
import base64
from frappe.utils import now
import time
from frappe import _
import firebase_admin
from firebase_admin import credentials,exceptions,messaging
from werkzeug.wrappers import Response

ERROR_MESSAGE="Invalid JSON"

class WhatsappSaudi(Document):
    pass


def create_pdf_base64():
    file = frappe.get_print("Global Defaults", "default_company", as_pdf=True)
    pdf_bytes = io.BytesIO(file)
    pdf_base64 = base64.b64encode(pdf_bytes.getvalue()).decode()
    return f"data:application/pdf;base64,{pdf_base64}"



# API – Create PDF


@frappe.whitelist()
def create_pdf():
    return create_pdf_base64()


# API – Send Message


@frappe.whitelist()
def send_message(phone: str, url: str, instance: str, token: str):
    frappe.only_for("System Manager")
    memory_url = create_pdf()
    phone_number = get_receiver_phone_number(number=phone)

    payload = {
        'instanceid': instance,
        'token': token,
        'body': memory_url,
        'filename': 'Company',
        'caption': "this is a test message",
        'phone': phone_number
    }

    headers = {
        'content-type': 'application/x-www-form-urlencoded'
    }

    try:
        response = requests.post(url, headers=headers, data=payload)

        if response.status_code == 200:
            try:
                response_dict = response.json()
            except Exception:
                frappe.msgprint(_("Invalid JSON response"))
                return

            if response_dict.get("sent") and response_dict.get("id"):
                frappe.get_doc({
                    "doctype": "whatsapp saudi success log",
                    "title": "success",
                    "message": "testing",
                    "time": now()
                }).insert(ignore_permissions=True)
                frappe.msgprint(_("Sent successfully"))

            elif response_dict.get("success") is False:
                frappe.msgprint(_("API access prohibited or incorrect token"))
                frappe.log_error("API access issue", frappe.get_traceback())

            else:
                frappe.msgprint(_("Invalid phone number format"))
                frappe.log_error("Invalid phone format", frappe.get_traceback())

        else:
            frappe.log_error(f"HTTP Error: {response.status_code}", frappe.get_traceback())

        return response

    except Exception:
        frappe.log_error(title='Failed to send notification', message=frappe.get_traceback())


# API – Phone Formatter (Original Kept)


def get_receiver_phone_number(number):
    return normalize_phone(number)


@frappe.whitelist()
def send_wawp_test_message(phone: str):
    frappe.only_for("System Manager")
    whatsapp_conf = frappe.get_doc("Whatsapp Saudi")

    instance_id = (whatsapp_conf.wawp_instance_id or "").strip()
    access_token = whatsapp_conf.get_password("wawp_access_token")

    if not instance_id:
        frappe.throw(_("WAWP Instance ID is missing."))

    if not access_token:
        frappe.throw(_("WAWP Access Token is missing."))

    phone_number = get_receiver_phone_number(phone)
    phone_number = "".join(
        ch for ch in str(phone_number or "") if ch.isdigit()
    )

    if not phone_number:
        frappe.throw(_("Invalid test phone number."))

    payload = {
        "instance_id": instance_id,
        "access_token": access_token,
        "chatId": f"{phone_number}@c.us",
        "message": "اختبار ربط WAWP مع ERPNext - مركبات إكس"
    }

    try:
        response = requests.post(
            "https://api.wawp.net/v2/send/text",
            json=payload,
            timeout=30
        )

        try:
            response_data = response.json()
        except Exception:
            response_data = {
                "raw": response.text[:1000]
            }

        if response.ok:
            frappe.msgprint(
                _("WAWP test message sent successfully.")
            )

            return {
                "status": "success",
                "http_status": response.status_code,
                "response": response_data
            }

        frappe.log_error(
            title=f"WAWP Test Failed - HTTP {response.status_code}",
            message=json.dumps(
                response_data,
                ensure_ascii=False,
                indent=2
            )
        )

        frappe.throw(
            _("WAWP send failed (HTTP {0}). Check Error Log.")
            .format(response.status_code)
        )

    except requests.RequestException as e:
        frappe.log_error(
            title="WAWP Connection Error",
            message=str(e)
        )

        frappe.throw(
            _("Could not connect to WAWP API.")
        )





# API – WAWP Send Sales Invoice PDF
@frappe.whitelist()
def send_wawp_invoice_pdf(
    docname: str,
    phone: str = None,
    print_format: str = "Simple Tax Invoice - AR"
):
    whatsapp_conf = frappe.get_doc("Whatsapp Saudi")

    instance_id = (whatsapp_conf.wawp_instance_id or "").strip()
    access_token = whatsapp_conf.get_password("wawp_access_token")

    if not instance_id:
        frappe.throw(_("WAWP Instance ID is missing."))

    if not access_token:
        frappe.throw(_("WAWP Access Token is missing."))

    if not frappe.db.exists("Sales Invoice", docname):
        frappe.throw(
            _("Sales Invoice {0} does not exist.").format(docname)
        )

    invoice_doc = frappe.get_doc("Sales Invoice", docname)
    invoice_doc.check_permission("read")

    if not phone:
        phone = (
            invoice_doc.contact_mobile
            or frappe.db.get_value(
                "Customer",
                invoice_doc.customer,
                "mobile_no"
            )
        )

    if not phone:
        frappe.throw(
            _("No WhatsApp/mobile number found for this customer.")
        )

    phone_number = get_receiver_phone_number(phone)

    phone_number = "".join(
        ch for ch in str(phone_number or "") if ch.isdigit()
    )

    if not phone_number:
        frappe.throw(_("Invalid WhatsApp phone number."))

    # Reuse existing public PDF generator
    from whatsapp_saudi.overrides.pdf_a3 import bevatel_create_pdf

    pdf = frappe.get_print(
        "Sales Invoice",
        docname,
        print_format,
        as_pdf=True
    )

    temp_filename = (
        f"wawp_{docname}_{int(time.time())}.pdf"
    )

    temp_path = frappe.get_site_path(
        "public",
        "files",
        temp_filename
    )

    with open(temp_path, "wb") as temp_pdf:
        temp_pdf.write(pdf)

    pdf_url = frappe.utils.get_url(
        f"/files/{temp_filename}"
    )

    if not pdf_url or not str(pdf_url).startswith("http"):
        frappe.throw(_("Could not generate public PDF URL."))

    params = {
        "instance_id": instance_id,
        "access_token": access_token
    }

    customer_name = (
        invoice_doc.customer_name
        or invoice_doc.customer
        or ""
    )

    total_amount = "{:,.2f}".format(
        invoice_doc.grand_total or 0
    )

    currency_text = (
        "ريال"
        if (invoice_doc.currency or "").upper() == "SAR"
        else (invoice_doc.currency or "")
    )

    caption = (
        f"عزيزنا العميل {customer_name}،\n\n"
        f"نرفق لكم فاتورتكم الإلكترونية من مركبات إكس.\n\n"
        f"رقم الفاتورة: {docname}\n"
        f"الإجمالي: {total_amount} {currency_text}\n\n"
        f"نشكر لكم ثقتكم واختياركم مركبات إكس، "
        f"ويسعدنا خدمتكم دائمًا.\n\n"
        f"مركبات إكس"
    )

    payload = {
        "chatId": f"{phone_number}@c.us",
        "file[url]": pdf_url,
        "file[filename]": f"{docname}.pdf",
        "file[mimetype]": "application/pdf",
        "caption": caption
    }

    try:
        response = requests.post(
            "https://api.wawp.net/v2/send/pdf",
            params=params,
            json=payload,
            timeout=60
        )

        try:
            response_data = response.json()
        except Exception:
            response_data = {
                "raw": response.text[:1500]
            }

        if response.ok:

            try:
                if temp_path and Path(temp_path).exists():
                    Path(temp_path).unlink()
            except Exception:
                frappe.log_error(
                    title=f"WAWP Temp PDF Cleanup Failed - {docname}",
                    message=frappe.get_traceback()
                )

            frappe.msgprint(
                _("Invoice PDF sent successfully via WAWP.")
            )

            return {
                "status": "success",
                "invoice": docname,
                "phone": phone_number,
                "http_status": response.status_code,
                "response": response_data
            }

        frappe.log_error(
            title=f"WAWP PDF Failed - {docname} - HTTP {response.status_code}",
            message=json.dumps(
                response_data,
                ensure_ascii=False,
                indent=2
            )
        )

        frappe.throw(
            _("WAWP PDF send failed (HTTP {0}). Check Error Log.")
            .format(response.status_code)
        )

    except requests.RequestException as e:

        frappe.log_error(
            title=f"WAWP PDF Connection Error - {docname}",
            message=str(e)
        )

        frappe.throw(
            _("Could not connect to WAWP API.")
        )



# API – Receive Message


@frappe.whitelist()
def receive_whatsapp_message():
    data = frappe.request.get_data(as_text=True)

    try:
        json_data = json.loads(data)
    except Exception:
        frappe.log_error(ERROR_MESSAGE, data)
        return {"status": "error", "message": ERROR_MESSAGE}

    try:
        instance_id = json_data.get("instanceId", "Unknown Instance")

        doc = frappe.get_doc({
            "doctype": "Whatsapp responses",
            "title": "Message Received",
            "response": json.dumps(json_data, indent=2),
            "instance_id": instance_id
        })
        doc.insert(ignore_permissions=True)

        frappe.log_error("Message Received", json.dumps(json_data, indent=2))

        return {"status": "success", "message": "Message received", "docname": doc.name}

    except Exception as e:
        frappe.log_error(title="Failed", message=str(e))
        return {"status": "error", "message": str(e)}




@frappe.whitelist()
def upload_file_pdf(docname: str):
    try:
        memory_url = create_pdf()
    except Exception as e:
        frappe.log_error("PDF generation failed", str(e))
        return {"status": "error", "message": "PDF generation failed"}

    whatsapp_conf = frappe.get_doc("Whatsapp Saudi")
    url = whatsapp_conf.file_upload

    if not memory_url:
        frappe.log_error("MEMORY URL EMPTY", str(memory_url))
        return {"error": "PDF not generated"}


    try:
        _, encoded = memory_url.split(",", 1)
        file_content = base64.b64decode(encoded)
    except Exception:
        frappe.log_error("PDF DECODE FAILED", memory_url)
        return {"error": "PDF decode failed"}


    file_size = len(file_content)
    frappe.log_error("FILE SIZE CHECK", f"{file_size} bytes")

    if file_size == 0:
        return {"error": "Generated PDF is empty"}


    files = {
        'file': (f"{docname}.pdf", file_content, "application/pdf")
    }

    try:
        whatsapp_conf = frappe.get_doc("Whatsapp Saudi")
        url = whatsapp_conf.file_upload
        token = whatsapp_conf.raseyel_authorization_token
        token = token.split("\n")[0].strip()
        if token.startswith("Basic "):
            token = token.replace("Basic ", "").strip()

        headers = {
            "Authorization": f"Basic {token}"
        }
        response = requests.post(url, headers=headers, files=files)
        try:
            return response.json()
        except:
            return {"error": "Invalid JSON response", "raw": response.text}
    except Exception:
        frappe.log_error("File upload failed", frappe.get_traceback())
        return {"error": "Upload failed"}


# API – Send Rasayel File Message

@frappe.whitelist()
def rasayel_whatsapp_file_message_pdf(docname: str):
    try:
        upload_response = upload_file_pdf(docname)
        if not upload_response or "error" in upload_response:
            frappe.log_error("no upload",upload_response)
            return upload_response

        blob_id = upload_response.get("attachment", {}).get("id")
        frappe.log_error("blob_id",blob_id)
        if not blob_id:
            return {"error": "Blob ID not found", "upload_response": upload_response}

        doc = frappe.get_doc('Whatsapp Saudi')
        url = doc.raseyel_file_api
        channel_id = int(doc.channel_id)
        file_template_id = int(doc.message_template_id)
        token = doc.raseyel_authorization_token

        phone_number = get_receiver_phone_number(doc.to_number)

        payload = {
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
                    "messageTemplateId": file_template_id,
                    "components": [
                        {
                            "type": "HEADER",
                            "parameters": [
                                {
                                    "type": "DOCUMENT",
                                    "blobOrAttachmentId": blob_id
                                }
                            ]
                        }
                    ]
                }
            }
        }

        response = requests.post(
            url,
            headers={
                "Authorization": token,
                "Content-Type": "application/json"
            },
            data=json.dumps(payload)
        )
        if response.status_code != 200:
            frappe.log_error("Rasayel error", response.text)
            return {"error": "API error", "raw": response.text}

        try:
            response_dict = response.json()
        except Exception:
            return {"error": ERROR_MESSAGE, "raw": response.text}

        conversation_id = (
            response_dict.get("data", {})
                .get("data", {})
                .get("message", {})
                .get("conversation", {})
                .get("id")
        )

        if not conversation_id:
            frappe.log_error("Conversation ID missing", json.dumps(response_dict, indent=2))
            return {"error": "Conversation ID missing", "raw": response_dict}

        frappe.get_doc({
            "doctype": "whatsapp saudi success log",
            "title": "Message successfully sent",
            "message": conversation_id,
            "to_number": phone_number,
            "time": now()
        }).insert(ignore_permissions=True)

        return {
            "success": True,
            "conversation_id": conversation_id,
            "message": "WhatsApp File Message sent successfully"
        }

    except Exception as e:
        frappe.log_error("Rasayel send failed", frappe.get_traceback())
        return {"error": str(e)}




@frappe.whitelist()
def send_bevatel_message(phone: str):
    frappe.only_for("System Manager")
    import requests

    doc = frappe.get_doc("Whatsapp Saudi", frappe.form_dict.docname)

    url = "https://chat.bevatel.com/developer/api/v1/messages"

    payload = {
        "inbox_id": doc.inbox_id,
        "contact": {
            "phone_number": phone
        },
        "message": {
            "template": {
                "name": "opening_message",
                "language": "ar"
            }
        }
    }

    headers = {
        "api_account_id": doc.account_id,
        "api_access_token": doc.access_token,
        "Content-Type": "application/json"
    }

    try:
        response = requests.post(url, headers=headers, json=payload)

        response_data = response.json()
        if response.status_code == 201 and response_data.get("message") == "Message created successfully":

            frappe.get_doc({
                "doctype": "whatsapp saudi success log",
                "title": "Message successfully sent",
                "message": str(response_data),
                "to_number": phone,
                "time": now()
            }).insert(ignore_permissions=True)
            frappe.msgprint(_("Sent successfully"))

        else:
            frappe.log_error(
                title="Bevatel WhatsApp API Error",
                message=str(response_data)
            )

    except Exception as e:
        frappe.log_error(
            title="Bevatel Exception",
            message=frappe.get_traceback()
        )
        frappe.throw("Failed to send message via Bevatel.")



@frappe.whitelist(allow_guest=False)
def send_firebase_notification(body,client_token="",topic="",title=None):
    """API: send a Firebase push. System Manager only."""
    frappe.only_for("System Manager")
    return _send_firebase_notification(body, client_token=client_token, topic=topic, title=title)


def _send_firebase_notification(body,client_token="",topic="",title=None):
    """Internal: no permission check."""

    if client_token == "" and topic == "":
            return  Response(json.dumps({"message": "Please provide either client token or topic to send message to Firebase" , "message_sent": 0}), status=417, mimetype='application/json')
    try:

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


@frappe.whitelist(allow_guest=False)
def get_or_update_employee_token(token=None):
    try:
        user=frappe.session.user
        employee = frappe.db.get_value("Employee", {"user_id": user})

        if not employee:
            frappe.throw("Employee not found")


        employee_doc = frappe.get_doc("Employee", employee)

        topics = []

        if employee_doc.custom_topic_table:
            for row in employee_doc.custom_topic_table:
                if row.topic:
                    topics.append(row.topic)

        token_updated = False

        if token:
            new_token = token.strip()
            current_token = (employee_doc.custom_token or "").strip()


            if new_token != current_token:
                employee_doc.db_set("custom_token", new_token)
                token_updated = True

        data= {
            "employee": employee,
            "topics": topics,
            "token_updated": token_updated,

        }
        return Response(
                    json.dumps({
                    "data": data
                    }),
                    status=200,
                    mimetype="application/json"
                )
    except Exception as e:
        error_message = str(e)
        frappe.log_error(
            title="Get/Update Employee Topic Failed",
            message=f"Employee: {employee}\nError: {error_message}"
        )
        return Response(
            json.dumps({"error": error_message}),
            status=500,
            mimetype="application/json"
        )
