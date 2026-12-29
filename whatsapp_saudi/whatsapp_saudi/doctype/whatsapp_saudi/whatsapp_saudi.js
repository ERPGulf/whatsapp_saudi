frappe.ui.form.on("Whatsapp Saudi", {
    refresh(frm) {
        if (frm.doc.corbit_enabled) {
            frm.add_custom_button(__("Send Test SMS (Corbit)"), function () {
                if (frm.is_dirty()) {
                    frappe.msgprint(__("Please save the settings first."));
                    return;
                }
                frm.call({
                    method: "whatsapp_saudi.overrides.corbit_sms.test_corbit_sms",
                    freeze: true,
                    freeze_message: __("Sending test SMS via Corbit..."),
                    callback: function (r) {
                        const res = r.message || {};
                        frappe.msgprint({
                            title: res.success ? __("Corbit SMS Sent") : __("Corbit SMS Failed"),
                            indicator: res.success ? "green" : "red",
                            message: res.success
                                ? __("Message ID: {0}", [res.message_id])
                                : __("{0}: {1}", [res.code || "", res.error || ""])
                        });
                    }
                });
            });
        }
        frm.add_custom_button(__("Send Test Message"), function () {


            if (frm.doc.firebase_notification) {

                if (!frm.doc.client_token) {
                    frappe.msgprint(__("Please enter Client Token for Firebase Notification."));
                    return;
                }

                frm.call({
                    method: "whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi.test_firebase_push",
                    args: {
                        client_token: frm.doc.client_token
                    },
                    freeze: true,
                    freeze_message: __("Sending Firebase Test Notification..."),
                    callback: function (r) {
                        if (r.message) {
                            if (r.message.status === "success") {
                                frappe.msgprint({
                                    title: __("Firebase Success"),
                                    indicator: "green",
                                    message: __("Firebase test notification sent successfully.")
                                });
                            } else {
                                frappe.msgprint({
                                    title: __("Firebase Failed"),
                                    indicator: "red",
                                    message: __(r.message.error || "Firebase notification failed.")
                                });
                            }
                        }
                    }
                });

                return;
            }


            if (!frm.doc.whatsapp_provider) {
                frappe.msgprint(__("Please select a WhatsApp Provider."));
                return;
            }


            if (!areCredentialsValid(frm)) {
                frappe.msgprint(__("Please fill all required details correctly."));
                return;
            }


            if (frm.doc.whatsapp_provider === "Respond.io") {
                if (frm.is_dirty()) {
                    frappe.msgprint(__("Please save the settings first."));
                    return;
                }
                frappe.call({
                    method: "whatsapp_saudi.overrides.whtatsapp_notification.test_respond_io_message",
                    args: { phone: frm.doc.to_number },
                    freeze: true,
                    freeze_message: __("Sending via Respond.io..."),
                    callback: function (r) {
                        const res = r.message || {};
                        const ok = res.status === "success";
                        frappe.msgprint({
                            title: ok ? __("Respond.io Sent") : __("Respond.io Failed"),
                            indicator: ok ? "green" : "red",
                            message: res.message || JSON.stringify(res)
                        });
                    }
                });
                return;
            }


            if (frm.doc.whatsapp_provider === "ArabyBot") {
                if (frm.is_dirty()) {
                    frappe.msgprint(__("Please save the settings first."));
                    return;
                }
                frappe.call({
                    method: "whatsapp_saudi.overrides.arabybot.test_arabybot_message",
                    args: { phone: frm.doc.to_number },
                    freeze: true,
                    freeze_message: __("Sending via ArabyBot..."),
                    callback: function (r) {
                        const res = r.message || {};
                        const ok = res.status === "success";
                        frappe.msgprint({
                            title: ok ? __("ArabyBot Sent") : __("ArabyBot Failed"),
                            indicator: ok ? "green" : "red",
                            message: res.message || JSON.stringify(res)
                        });
                    }
                });
                return;
            }


            if (frm.doc.whatsapp_provider === "Rasayel") {

                frm.call({
                    method: "whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi.rasayel_whatsapp_file_message_pdf",
                    args: {
                        docname: frm.doc.name
                    },
                    freeze: true,
                    freeze_message: __("Sending via Rasayel...")
                });

            }


            else if (frm.doc.whatsapp_provider === "Whats.net") {

                frm.call({
                    method: "whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi.send_message",
                    args: {
                        provider: "whatsapp_net",
                        url: frm.doc.file_url,
                        instance: frm.doc.instance_id,
                        token: frm.doc.token,
                        phone: frm.doc.to_number
                    },
                    freeze: true,
                    freeze_message: __("Sending via WhatsApp.net...")
                });

            }


            else if (frm.doc.whatsapp_provider === "Bevatel") {

                frm.call({
                    method: "whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi.send_bevatel_message",
                    args: {
                        phone: frm.doc.to_number
                    },
                    freeze: true,
                    freeze_message: __("Sending via Bevatel...")
                });

            }

            else if (frm.doc.whatsapp_provider === "WAWP") {

                frm.call({
                    method: "whatsapp_saudi.whatsapp_saudi.doctype.whatsapp_saudi.whatsapp_saudi.send_wawp_test_message",
                    args: {
                        phone: frm.doc.to_number
                    },
                    freeze: true,
                    freeze_message: __("Sending via WAWP...")
                });

            }

        });
    }
});


function areCredentialsValid(frm) {


    if (frm.doc.firebase_notification) {
        return !!frm.doc.client_token;
    }


    if (frm.doc.whatsapp_provider === "Rasayel") {
        return !!(
            frm.doc.file_upload &&
            frm.doc.raseyel_file_api &&
            frm.doc.raseyel_authorization_token &&
            frm.doc.to_number
        );
    }


    if (frm.doc.whatsapp_provider === "Whats.net") {
        const expectedFormat = /^https:\/\/api\.4whats\.net\/sendFile$/;

        return !!(
            frm.doc.file_url &&
            expectedFormat.test(frm.doc.file_url) &&
            frm.doc.instance_id &&
            frm.doc.token &&
            frm.doc.to_number
        );
    }


    if (frm.doc.whatsapp_provider === "Bevatel") {
        return !!frm.doc.to_number;
    }

    if (frm.doc.whatsapp_provider === "WAWP") {
        return !!(
            frm.doc.wawp_instance_id &&
            frm.doc.wawp_access_token &&
            frm.doc.to_number
        );
    }


    if (frm.doc.whatsapp_provider === "Respond.io") {
        return !!(
            frm.doc.respond_io_api_token &&
            frm.doc.respond_io_channel_id &&
            frm.doc.respond_io_invoice_template_name &&
            frm.doc.respond_io_invoice_language &&
            frm.doc.to_number
        );
    }

    if (frm.doc.whatsapp_provider === "ArabyBot") {
        return !!(
            frm.doc.arabybot_api_key &&
            frm.doc.arabybot_invoice_template_name &&
            frm.doc.arabybot_invoice_language &&
            frm.doc.to_number
        );
    }

    return false;
}