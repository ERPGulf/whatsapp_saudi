import frappe


def extend_bootinfo(bootinfo):
	"""Tell the desk whether WhatsApp is switched off, so the WhatsApp options are not shown.
	Off = no WhatsApp Provider selected. The settings document is readable by System Managers
	only; this passes just the one flag."""
	provider = frappe.db.get_single_value("Whatsapp Saudi", "whatsapp_provider")
	bootinfo.whatsapp_saudi_disabled = 0 if (provider or "").strip() else 1