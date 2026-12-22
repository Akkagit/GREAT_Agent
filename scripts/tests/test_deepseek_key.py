"""Test the Windows setup dialog without opening a window or changing the user registry."""
from pathlib import Path
import runpy
from unittest.mock import MagicMock

import pytest

pytest.importorskip("winreg")
pytest.importorskip("tkinter")
SCRIPTS = Path(__file__).parents[1]
NAME = "GREAT_AGENT_DEEPSEEK_API_KEY"


@pytest.fixture
def dialog(monkeypatch):
    configure = runpy.run_path(str(SCRIPTS / "set_deepseek_key.py"))["configure"]
    mocks = MagicMock()
    for module in ("messagebox", "simpledialog", "winreg", "ctypes"):
        monkeypatch.setitem(configure.__globals__, module, getattr(mocks, module))
    return configure, mocks


def test_double_click_uses_project_python():
    launcher = (SCRIPTS / "set-deepseek-key.cmd").read_text(encoding="ascii").lower()
    assert "powershell" not in launcher and ".ps1" not in launcher
    assert r"%~dp0..\.venv\scripts\python.exe" in launcher
    assert r"%~dp0set_deepseek_key.py" in launcher


def test_masked_input_saves_only_shared_key(dialog):
    configure, mocks = dialog
    mocks.simpledialog.askstring.return_value = "  fixture-only  "
    configure(None, False)
    assert mocks.simpledialog.askstring.call_args.kwargs["show"] == "*"
    reg = mocks.winreg
    reg.CreateKeyEx.assert_called_once_with(reg.HKEY_CURRENT_USER, "Environment", 0, reg.KEY_SET_VALUE)
    reg.SetValueEx.assert_called_once_with(reg.CreateKeyEx.return_value.__enter__.return_value,
                                          NAME, 0, reg.REG_SZ, "fixture-only")
    reg.DeleteValue.assert_not_called()
    assert "fixture-only" not in str(mocks.messagebox.mock_calls + mocks.ctypes.mock_calls)


@pytest.mark.parametrize("value", [None, "", " ", "two words", "two\nlines", "非法字符"])
def test_cancellation_or_invalid_value_keeps_old_key(dialog, value):
    configure, mocks = dialog
    mocks.simpledialog.askstring.return_value = value
    configure(None, False)
    mocks.winreg.CreateKeyEx.assert_not_called()
    mocks.messagebox.showinfo.assert_not_called()


def test_remove_requires_confirmation(dialog):
    configure, mocks = dialog
    mocks.messagebox.askyesno.side_effect = [False, True]
    configure(None, True)
    mocks.winreg.CreateKeyEx.assert_not_called()
    configure(None, True)
    reg = mocks.winreg
    reg.DeleteValue.assert_called_once_with(reg.CreateKeyEx.return_value.__enter__.return_value, NAME)
    reg.SetValueEx.assert_not_called()


def test_storage_failure_has_no_key_in_message(dialog):
    configure, mocks = dialog
    mocks.simpledialog.askstring.return_value = "fixture-only"
    mocks.winreg.SetValueEx.side_effect = PermissionError("fixture-only")
    configure(None, False)
    mocks.messagebox.showerror.assert_called_once()
    mocks.messagebox.showinfo.assert_not_called()
    assert "fixture-only" not in str(mocks.messagebox.mock_calls)
