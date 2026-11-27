"""Keep native dialogs and filesystem state isolated during GUI regressions."""
import pytest
import tkinter as tk
from tkinter import messagebox


@pytest.fixture(autouse=True)
def isolate_native_dialogs(monkeypatch, tmp_path):
    import app
    monkeypatch.setattr(app, 'BASE', tmp_path)
    monkeypatch.setattr(messagebox, 'showinfo', lambda *args, **kwargs: None)

    def unexpected_error(title, message, **kwargs):
        pytest.fail(f'{title}: {message}')

    monkeypatch.setattr(messagebox, 'showerror', unexpected_error)

    yield
    if tk._default_root is not None:
        tk._default_root.destroy()
