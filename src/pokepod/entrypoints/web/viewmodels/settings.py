"""The Settings page: one box for each box a plugin registered, with its fields, its current non-secret values and its
one-line status. A secret is never read back to the page."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class SettingsViewModel(ViewModel):
    template = "settings.html"
    active = "settings"
    boxes: list = field(default_factory=list)
    message: str = ""
    failed: bool = False

    @classmethod
    def load(cls, container, message: str = "", failed: bool = False) -> "SettingsViewModel":
        boxes = []
        for box in container.plugins.registry.settings_boxes:
            try:
                values = dict(box.values()) if box.values else {}
            except Exception:  # a plugin that cannot read its values must not break the page
                values = {}
            try:
                status = box.status() if box.status else ""
            except Exception as e:
                status = f"could not read the status: {e}"
            boxes.append({"key": box.key, "plugin": box.plugin, "title": box.title, "help": box.help, "status": status,
                          "fields": [{"name": f.name, "label": f.label, "kind": f.kind, "placeholder": f.placeholder,
                                      "help": f.help, "readonly": f.readonly,
                                      "value": "yes" if f.kind == "checkbox" and f.readonly
                                      else "" if f.kind == "password" else values.get(f.name, "")}
                                     for f in box.fields]})
        return cls(boxes=boxes, message=message, failed=failed)
