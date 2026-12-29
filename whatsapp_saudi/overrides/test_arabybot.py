import json
from unittest.mock import patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase

from whatsapp_saudi.overrides import arabybot
from whatsapp_saudi.overrides.whtatsapp_notification import ERPGulfNotification

CONFIG = {"url": arabybot.SEND_URL, "key": "abk_test", "send_from": ""}


def answer(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return response


SENT = {"success": True, "id": 7, "message_id": "wamid.test", "status": "accepted", "to": "966551234567"}


class TestArabyBot(FrappeTestCase):
    def send(self, *answers, **options):
        """Send with these answers in turn; returns (result, the request bodies that went out)."""
        options = {
            "phone": "0551234567",
            "template_name": "invoice_ready",
            "language": "ar",
            "config": CONFIG,
            **options,
        }
        with patch.object(arabybot.requests, "post", side_effect=list(answers)) as post:
            result = arabybot.send_arabybot_template(**options)
        return result, [call.kwargs["json"] for call in post.call_args_list]

    def test_full_template(self):
        result, sent = self.send(
            answer(200, SENT),
            variables=["Ahmed", "150.00"],
            buttons=["ACC-SINV-0001"],
            document_url="https://example.com/files/a.pdf",
            filename="ACC-SINV-0001.pdf",
        )
        self.assertEqual(result["status"], "success")
        reference = sent[0].pop("reference")
        self.assertTrue(reference.startswith("erpnext-"))
        self.assertEqual(
            sent[0],
            {
                "to": "966551234567",
                "template": "invoice_ready",
                "language": "ar",
                "variables": ["Ahmed", "150.00"],
                "buttons": ["ACC-SINV-0001"],
                "header": {"link": "https://example.com/files/a.pdf", "filename": "ACC-SINV-0001.pdf"},
            },
        )
        self.assertTrue(frappe.db.exists("whatsapp saudi success log", {"message": "wamid.test"}))

    def test_send_from(self):
        _result, sent = self.send(answer(200, SENT), config={**CONFIG, "send_from": "966500000000"})
        self.assertEqual(sent[0]["from"], "966500000000")
        self.assertNotIn("header", sent[0])
        self.assertNotIn("variables", sent[0])

    def test_cut_connection_repeats_the_same_reference(self):
        result, sent = self.send(requests.exceptions.ReadTimeout(), answer(200, SENT))
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["reference"], sent[1]["reference"])

    def test_no_answer_twice(self):
        result, sent = self.send(requests.exceptions.ConnectionError(), requests.exceptions.ConnectionError())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(sent), 2)

    def test_refusal_is_not_repeated(self):
        refused = {"success": False, "error_code": "OPTED_OUT", "message_en": "The customer opted out."}
        result, sent = self.send(answer(409, refused))
        self.assertEqual((result["status"], result["code"]), ("failed", "OPTED_OUT"))
        self.assertEqual(result["error"], "The customer opted out.")
        self.assertEqual(len(sent), 1)

    def test_uncertain_is_not_a_success(self):
        result, sent = self.send(answer(202, {"success": False, "error_code": "UNCERTAIN", "id": 8}))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(sent), 1)

    def test_answer_that_is_not_json(self):
        result, _sent = self.send(answer(502, b"<html>Bad gateway</html>"))
        self.assertEqual((result["status"], result["error"]), ("failed", "HTTP 502"))

    def test_nothing_goes_out_without_a_phone_or_template(self):
        for options in ({"phone": ""}, {"phone": None}, {"template_name": ""}, {"language": None}):
            result, sent = self.send(**options)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(sent, [])

    def test_missing_key(self):
        settings = frappe.get_single("Whatsapp Saudi")
        settings.arabybot_api_key = ""
        settings.save()
        result, sent = self.send(config=None)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(sent, [])

    def test_values_in_numeric_order(self):
        parsed = ERPGulfNotification.parse_message_block(
            None, 'var10="j"\nvar2="b"\nvar1="a"\nbutton1="x"\ntemplate_name="t"\nvariable="no"'
        )
        self.assertEqual(arabybot.numbered_values(parsed, "var"), ["a", "b", "j"])
        self.assertEqual(arabybot.numbered_values(parsed, "button"), ["x"])

    def test_notification(self):
        notification = frappe.new_doc("Notification")
        notification.update({
            "name": "ArabyBot test",
            "channel": "Whatsapp Saudi",
            "document_type": "ToDo",
            "message": 'template_name="task"\nlanguage="ar"\nvar1="{{ doc.description }}"',
        })
        todo = frappe.get_doc({"doctype": "ToDo", "description": "Call Ahmed"})
        settings = frappe.get_single("Whatsapp Saudi")
        settings.arabybot_api_key = "abk_test"
        settings.save()
        with (
            patch.object(ERPGulfNotification, "get_receiver_list", return_value=["0551234567", "", "0557654321"]),
            patch.object(arabybot.requests, "post", side_effect=lambda *a, **k: answer(200, SENT)) as post,
        ):
            results = notification.send_arabybot_message(todo, {"doc": todo})
        self.assertEqual([r["status"] for r in results], ["success", "success"])
        self.assertEqual([c.kwargs["json"]["to"] for c in post.call_args_list], ["966551234567", "966557654321"])
        self.assertEqual(post.call_args.kwargs["json"]["variables"], ["Call Ahmed"])
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer abk_test")
