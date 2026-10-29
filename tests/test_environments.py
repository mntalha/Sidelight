"""Environments: named sets of values for the user's work; secrets in Windows Credential Manager, never to the model."""

import json

import pytest
from PySide6.QtWidgets import QInputDialog, QMessageBox

from sidelight.actions.agent import agent_request
from sidelight.actions.fill import fill_request
from sidelight.config import Environment, EnvVariable, MemorySecretStore, Settings
from sidelight.environments import facts, parse_dotenv, secret_key, secret_values, values
from sidelight.platform.input import NO_HISTORY_FORMAT
from sidelight.platform.uia import FieldInfo
from sidelight.redact import redact, redactor
from sidelight.ui.agent_overlay import TaskBox
from sidelight.ui.environments_editor import DOTS, SECRET_COLUMN, VALUE_COLUMN, EnvironmentsEditor
from sidelight.ui.settings_dialog import SettingsDialog


@pytest.fixture(autouse=True)
def fresh_redactor():
    yield
    redactor.enabled = True
    redactor.set_known({})


def prod() -> Environment:
    return Environment(
        "Prod",
        [EnvVariable("RESOURCE_GROUP", "rg-prod"), EnvVariable("API_KEY", "", secret=True)],
    )


# ---- settings and helpers -----------------------------------------------------------------------------------------


def test_environments_round_trip_without_secret_values(tmp_path):
    settings = Settings(environments=[prod()], environment="Prod")
    settings.environments[0].variables[1].value = "leaked?"  # a secret's value never goes into the file
    path = tmp_path / "settings.json"
    Settings.from_dict(settings.to_dict()).save(path)
    loaded = Settings.load(path)
    assert loaded.environment == "Prod" and loaded.active_environment().name == "Prod"
    assert [(v.name, v.value, v.secret) for v in loaded.environments[0].variables] == [
        ("RESOURCE_GROUP", "rg-prod", False),
        ("API_KEY", "", True),
    ]
    assert "leaked?" not in path.read_text(encoding="utf-8")


def test_bad_environments_in_settings_json_are_left_out():
    data = {
        "environment": "Gone",
        "environments": [
            {"name": "Dev", "variables": [{"name": "OK_NAME", "value": "1"}, {"name": "1BAD", "value": "x"},
                                          {"name": "OK_NAME", "value": "again"}, "junk"]},
            {"name": " dev ", "variables": []},  # the same name again
            {"name": "", "variables": []},
            {"name": "Line\nbreak", "variables": []},
            "junk",
        ],
    }
    settings = Settings.from_dict(data)
    assert [e.name for e in settings.environments] == ["Dev", "Line break"]
    assert [v.name for v in settings.environments[0].variables] == ["OK_NAME"]
    assert settings.environment == ""  # the one in use is gone


def test_a_dotenv_file_becomes_values_and_names_that_sound_secret_become_secrets():
    text = """
# comment
export SUBSCRIPTION_ID=1234-abcd
RESOURCE_GROUP = "rg-prod" # the group
GITHUB_TOKEN='ghp_x'
MESSAGE="line one\\nline two"
EMPTY=
not a line
RESOURCE_GROUP=rg-prod-2
"""
    found = {v.name: (v.value, v.secret) for v in parse_dotenv(text)}
    assert found == {
        "SUBSCRIPTION_ID": ("1234-abcd", False),
        "RESOURCE_GROUP": ("rg-prod-2", False),
        "GITHUB_TOKEN": ("ghp_x", True),
        "MESSAGE": ("line one\nline two", False),
        "EMPTY": ("", False),
    }


def test_the_model_learns_values_and_only_the_names_of_secrets():
    environment = prod()
    environment.variables.append(EnvVariable("DB", "Server=x;Password=Summer2026!"))  # a secret saved as a value
    told = facts(environment)
    assert 'Environment "Prod":' in told and "- RESOURCE_GROUP = rg-prod" in told
    assert "- API_KEY = (secret: kept from you)" in told
    assert "Summer2026!" not in told and "[hidden: password]" in told
    assert facts(None) == "" and facts(Environment("Empty")) == ""


def test_commands_get_every_value_and_the_screen_hides_the_secret_ones():
    secrets = MemorySecretStore({secret_key("Prod", "API_KEY"): "s3cr3t-value-123"})
    assert values(prod(), secrets) == {"RESOURCE_GROUP": "rg-prod", "API_KEY": "s3cr3t-value-123"}
    redactor.set_known(secret_values([prod()], secrets))
    assert redact("key s3cr3t-value-123") == "key [hidden: secret API_KEY]"


def test_two_environments_with_the_same_secret_name_both_stay_hidden():
    dev = Environment("Dev", [EnvVariable("API_KEY", "", secret=True)])
    secrets = MemorySecretStore(
        {secret_key("Dev", "API_KEY"): "dev-secret-value-1", secret_key("Prod", "API_KEY"): "prod-secret-value-2"}
    )
    redactor.set_known(secret_values([dev, prod()], secrets))
    assert redact("dev-secret-value-1 and prod-secret-value-2") == (
        "[hidden: secret API_KEY] and [hidden: secret API_KEY]"
    )


def test_fill_and_tasks_get_the_values_of_the_environment_in_use():
    told = facts(prod())
    request = fill_request(
        FieldInfo((1, 1), name="Resource group", control_type="Edit"), app="msedge.exe", window_title="Portal",
        page=None, instructions="", history="", facts=told,
    )
    assert "Values the user saved in Sidelight" in request and "rg-prod" in request
    task = agent_request("Create the group", app="msedge.exe", title="Portal", step=1, max_steps=30, history=[],
                         notes=[], elements=[], facts=told)
    assert task.index("rg-prod") < task.index("Step 1 of at most 30") and "never type those" in task


# ---- Settings → Environments ----------------------------------------------------------------------------------------


@pytest.fixture
def named(monkeypatch):
    names = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: (names.pop(0), True))
    return names


def test_the_editor_saves_values_and_puts_secrets_in_the_credential_store(qtbot, named):
    secrets = MemorySecretStore()
    editor = EnvironmentsEditor([], "", secrets)
    qtbot.addWidget(editor)
    named.append("Prod")
    editor.new_button.click()
    assert editor.combo.currentText() == "Prod" and editor.in_use.isChecked()  # the first one is in use
    editor.table.removeRow(0)  # the empty row New adds
    assert editor.import_text("RESOURCE_GROUP=rg-prod\nAPI_KEY=s3cr3t-value-123\n") == 2
    secret_cell = editor.table.item(1, VALUE_COLUMN)
    assert editor.table.item(1, SECRET_COLUMN).checkState().name == "Checked" and secret_cell.text() == DOTS
    assert editor.problem() is None
    environments, active, write, delete = editor.result()
    assert active == "Prod" and delete == set()
    assert [(v.name, v.value, v.secret) for v in environments[0].variables] == [
        ("RESOURCE_GROUP", "rg-prod", False),
        ("API_KEY", "", True),
    ]
    assert write == {secret_key("Prod", "API_KEY"): "s3cr3t-value-123"}


def test_renaming_or_deleting_an_environment_moves_or_removes_its_secrets(qtbot, named, monkeypatch):
    secrets = MemorySecretStore({secret_key("Prod", "API_KEY"): "s3cr3t-value-123"})
    editor = EnvironmentsEditor([prod()], "Prod", secrets)
    qtbot.addWidget(editor)
    assert editor.table.item(1, VALUE_COLUMN).text() == DOTS  # loaded, shown as dots
    named.append("Production")
    editor.rename_button.click()
    environments, active, write, delete = editor.result()
    assert active == "Production" and environments[0].name == "Production"
    assert write == {secret_key("Production", "API_KEY"): "s3cr3t-value-123"}
    assert delete == {secret_key("Prod", "API_KEY")}
    monkeypatch.setattr("sidelight.ui.environments_editor.QMessageBox.question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    editor.delete_button.click()
    environments, active, write, delete = editor.result()
    assert environments == [] and active == "" and write == {} and delete == {secret_key("Prod", "API_KEY")}


def test_a_name_that_cant_be_a_variable_stops_the_save(qtbot):
    dialog = SettingsDialog(Settings(environments=[Environment("Dev", [EnvVariable("OK", "1")])]), MemorySecretStore())
    qtbot.addWidget(dialog)
    dialog.environments.table.item(0, 0).setText("has space")
    assert "can't be a variable's name" in dialog.environments.problem()


def test_saving_settings_writes_and_removes_secrets(qtbot):
    secrets = MemorySecretStore({secret_key("Prod", "API_KEY"): "old-secret-value", secret_key("Old", "X"): "gone!"})
    settings = Settings(environments=[prod(), Environment("Old", [EnvVariable("X", "", True)])], environment="Prod")
    dialog = SettingsDialog(settings, secrets)
    qtbot.addWidget(dialog)
    editor = dialog.environments
    editor._drafts[0].variables[1].value = "new-secret-value"
    editor._current = -1  # what the table shows isn't stored back over the change
    del editor._drafts[1]
    dialog._on_save()
    assert secrets.get(secret_key("Prod", "API_KEY")) == "new-secret-value"
    assert secrets.get(secret_key("Old", "X")) is None
    result = dialog.result_settings()
    assert [e.name for e in result.environments] == ["Prod"] and result.environment == "Prod"
    assert "new-secret-value" not in json.dumps(result.to_dict())


# ---- the panel and Do it ----------------------------------------------------------------------------------------------


@pytest.fixture
def sidelight(qtbot):
    from sidelight.app import SidelightApp

    settings = Settings(environments=[prod(), Environment("Dev", [EnvVariable("RESOURCE_GROUP", "rg-dev")])])
    settings.panel.auto_hide = False
    secrets = MemorySecretStore({secret_key("Prod", "API_KEY"): "s3cr3t-value-123"})
    app = SidelightApp(settings, secrets, enable_hotkeys=False, enable_tray=False, persist=False)
    qtbot.addWidget(app.panel)
    app.start()
    yield app
    app.streamer.reset()
    app.pointer.shutdown()


def test_picking_an_environment_shows_on_the_panel_and_goes_with_the_chat(sidelight):
    composer = sidelight.panel.composer
    assert composer.env_button.accessibleName() == "Environment: none" and "rg-prod" not in sidelight._chat_prompt()
    assert redact("s3cr3t-value-123") == "[hidden: secret API_KEY]"  # its secrets are hidden on the screen anyway
    sidelight.use_environment("Prod")
    assert sidelight.settings.environment == "Prod" and composer.env_button.text() == "Prod"
    prompt = sidelight._chat_prompt()
    assert "- RESOURCE_GROUP = rg-prod" in prompt and "API_KEY = (secret" in prompt
    assert "s3cr3t-value-123" not in prompt
    sidelight.use_environment("Nope")  # unknown: nothing changes
    assert sidelight.settings.environment == "Prod"


def test_the_environment_menu_picks_one_and_offers_its_values(sidelight, qtbot):
    sidelight.use_environment("Prod", quiet=True)
    sidelight._build_environment_menu()
    menu = sidelight.panel.composer.env_menu
    texts = [action.text() for action in menu.actions()]
    assert texts[:4] == ["Environment in use", "None", "Prod", "Dev"] and "Manage environments…" in texts
    assert next(a for a in menu.actions() if a.text() == "Prod").isChecked()
    assert "API_KEY  (secret)" in texts and "RESOURCE_GROUP" in texts
    next(a for a in menu.actions() if a.text() == "Dev").trigger()
    assert sidelight.settings.environment == "Dev"


def test_a_copied_secret_stays_out_of_clipboard_history(sidelight):
    from PySide6.QtGui import QGuiApplication

    sidelight.use_environment("Prod", quiet=True)
    sidelight._copy_value("Prod", "API_KEY")
    data = QGuiApplication.clipboard().mimeData()
    assert data.text() == "s3cr3t-value-123" and data.hasFormat(NO_HISTORY_FORMAT)
    assert "clipboard history" in sidelight.panel.content.status.text()
    sidelight._copy_value("Prod", "RESOURCE_GROUP")
    assert QGuiApplication.clipboard().text() == "rg-prod"


def test_the_task_box_picks_the_environment_for_the_task(sidelight, qtbot, monkeypatch):
    box = TaskBox()
    qtbot.addWidget(box)
    box.open_for_task(None, "Notepad", ["Prod", "Dev"], "Dev")
    assert box.environment() == "Dev"
    box.env_combo.setCurrentIndex(box.env_combo.findData("Prod"))
    box.edit.setText("Fill it in")
    box._submit()  # hides the box first: the choice is still there
    assert box.environment() == "Prod"
    box.open_for_question(None, "Which one?")
    assert box.environment() == ""
    starts = []
    monkeypatch.setattr(sidelight, "_start_task", lambda task, hwnd, **kwargs: starts.append((task, hwnd)))
    monkeypatch.setattr(sidelight.task_box, "environment", lambda: "Prod")
    sidelight._task_window = 42
    sidelight._on_task_typed("Do the thing")
    assert sidelight.settings.environment == "Prod" and starts == [("Do the thing", 42)]
