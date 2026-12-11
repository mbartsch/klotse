"""Preferences > Disable selector: the node selector that "Disable…" puts on a Deployment or DaemonSet."""
from PySide6.QtCore import QSettings

from ..k8s.disable import DEFAULT_KEY, DEFAULT_VALUE, check_selector
from .settings_store import default_store


class DisableSelector:
    def __init__(self, settings=None):
        self.store = settings if settings is not None else default_store()

    @property
    def key(self):
        return str(self.store.value("disable/key", DEFAULT_KEY))

    @property
    def value(self):
        return str(self.store.value("disable/value", DEFAULT_VALUE))

    def set(self, key, value):
        key, value = key.strip(), value.strip()
        check_selector(key, value)
        self.store.setValue("disable/key", key)
        self.store.setValue("disable/value", value)
        self.store.sync()
        if self.store.status() != QSettings.NoError:
            raise OSError(f"Could not save preferences to {self.store.fileName()}")
