"""VintageX controls for a fresh, disposable API 33 emulator."""
from __future__ import annotations

import secrets
import time

from .shopping_device import EvidenceError, ShoppingDevice, unique


class VintageDevice(ShoppingDevice):
    package = "com.example.vintagehaven"
    activity = ".MainActivity"

    def register(self):
        # No form screenshot or account values in the report.
        nodes = self.observe(None, "Registration")
        fields = [n for n in nodes if n["label"] == "EditText"]
        if len(fields) != 3:
            raise EvidenceError("Expected three registration fields")
        for field, value in zip(fields, ("Sample", "2025550142", secrets.token_hex(8))):
            self.type_into(field, value)
        self.tap(unique(self.observe(None, "Registration"), "Registration"))

    def type_into(self, field, value):
        self.tap(field)
        # Cold keyboards can take seconds to attach on a busy emulator.
        for _ in range(12):
            if "mInputShown=true" in self.shell("dumpsys", "input_method"):
                break
            time.sleep(0.25)
        else:
            raise EvidenceError("Keyboard did not open for text input")
        self.shell("input", "text", value)
        if "mInputShown=true" in self.shell("dumpsys", "input_method"):
            self.shell("input", "keyevent", "BACK")
            time.sleep(0.4)

    def open_cart(self):
        self.tap(unique(self.observe(None, "Home"), "Cart"))

    def rotate(self, position: int):
        self.shell("wm", "user-rotation", "lock", str(position))
        for _ in range(10):
            if f"mCurrentRotation=ROTATION_{position * 90}" in self.shell("dumpsys", "window", "displays"):
                return
            time.sleep(0.3)
        raise EvidenceError("Rotation could not be confirmed")
