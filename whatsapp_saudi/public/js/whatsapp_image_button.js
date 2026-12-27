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
		const is_new = frm.is_new();
		const docname = frm.docname;

		// An unsaved document has no real name yet, so the file is uploaded
		// unattached and linked to the document on the server after insert
		// (see link_pending_whatsapp_image).
		new frappe.ui.FileUploader({
			doctype: is_new ? undefined : frm.doctype,
			docname: is_new ? undefined : docname,
			folder: "Home/Attachments",
			allow_multiple: false,
			restrictions: {
				allowed_file_types: [".jpg", ".jpeg", ".png", ".webp"],
			},
			on_success(file_doc) {
				const call = is_new
					? frappe.xcall(METHOD_BASE + "mark_pending_whatsapp_image", {
						file_name: file_doc.name,
						doctype: frm.doctype,
					})
					: frappe.xcall(METHOD_BASE + "mark_whatsapp_image", { file_name: file_doc.name });

				call.then(() => {
					if (is_new) {
						// form may have moved on to another doc during the upload
						if (frm.docname !== docname) return;
						frm.doc.__whatsapp_image = file_doc.name;
						frm.dirty();
						frappe.show_alert({
							message: __("Image {0} will be attached and sent with the WhatsApp message on save", [
								file_doc.file_name,
							]),
							indicator: "green",
						});
					} else {
						frappe.show_alert({
							message: __("Image will be sent with the WhatsApp message"),
							indicator: "green",
						});
						frm.reload_doc();
					}
				});
			},
		});
	}

	function can_attach(frm) {
		return frm.is_new() ? frappe.model.can_create(frm.doctype) : !!frm.perm?.[0]?.write;
	}

	$(document).on("form-refresh", function (e, frm) {
		if (!frm || !frm.doctype) return;
		if (frm.meta && frm.meta.istable) return;
		if (frappe.boot.whatsapp_saudi_disabled) return;

		const docname = frm.docname;
		has_image_notification(frm.doctype).then((enabled) => {
			// form may have switched to another doc while waiting
			if (!enabled || frm.docname !== docname || !can_attach(frm)) return;
			frm.add_custom_button(__("Attach WhatsApp Image"), () => open_uploader(frm));
		});
	});
})();
