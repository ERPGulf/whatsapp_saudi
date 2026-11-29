// Adds an "Attach WhatsApp Image" button on any document type that has an
// enabled "Whatsapp Saudi" notification with "Attach Image" checked.
// Images uploaded with this button are flagged on the File record and are the
// only images sent with the WhatsApp notification.
(function () {
	const METHOD_BASE = "whatsapp_saudi.overrides.whtatsapp_notification.";
	const cache = {};

	function has_image_notification(doctype) {
		if (!(doctype in cache)) {
			cache[doctype] = frappe
				.xcall(METHOD_BASE + "has_whatsapp_image_notification", { doctype })
				.catch(() => false);
		}
		return cache[doctype];
	}

	function open_uploader(frm) {
		new frappe.ui.FileUploader({
			doctype: frm.doctype,
			docname: frm.docname,
			folder: "Home/Attachments",
			allow_multiple: false,
			restrictions: {
				allowed_file_types: [".jpg", ".jpeg", ".png", ".webp"],
			},
			on_success(file_doc) {
				frappe
					.xcall(METHOD_BASE + "mark_whatsapp_image", { file_name: file_doc.name })
					.then(() => {
						frappe.show_alert({
							message: __("Image will be sent with the WhatsApp message"),
							indicator: "green",
						});
						frm.reload_doc();
					});
			},
		});
	}

	$(document).on("form-refresh", function (e, frm) {
		if (!frm || !frm.doctype || frm.is_new()) return;
		if (frm.meta && frm.meta.istable) return;

		has_image_notification(frm.doctype).then((enabled) => {
			// form may have switched to another doc while waiting
			if (!enabled || frm.is_new() || !frm.perm?.[0]?.write) return;
			frm.add_custom_button(__("Attach WhatsApp Image"), () => open_uploader(frm));
		});
	});
})();
