"""Steps in a reply that say to click something: finding them, matching the controls they name, and the
"Show where" links Sidelight adds after them."""

import pytest
from PySide6.QtCore import QUrl

from sidelight.actions.steps import click_steps, control_score, looks_like_instruction
from sidelight.ui.chat_view import MessageWidget
from sidelight.ui.markdown_render import action_href, parse_action, render_markdown


def test_steps_that_say_to_click_are_found():
    reply = (
        "1. Click the blue **Create collection** button at the top.\n"
        "2. Paste the JSON below into the editor.\n"
        "- Then select `Save`.\n"
        "Open the Settings page. It has a Timeout box."
    )
    assert click_steps(reply) == [
        "Click the blue Create collection button at the top.",
        "select Save.",
        "Open the Settings page.",
    ]
    assert click_steps("SELECT id FROM items") == []  # SQL, not an instruction
    assert click_steps("Clicking around is fine.") == []
    assert click_steps("Run this:\n\n```sh\nopen index.html\n```\n\nThen click Reload.") == ["click Reload."]


@pytest.mark.parametrize(
    "text",
    [
        "Click Save",
        "Set the timeout to 30 seconds.",
        "Paste the JSON into the Collection editor",
        "Then choose Public.",
        "Select Public from the Visibility drop-down.",
        "Click Save (the blue button).",
    ],
)
def test_instructions(text):
    assert looks_like_instruction(text)


@pytest.mark.parametrize(
    "text",
    [
        "Use this",
        "set -e",
        '{"id": "landsat"}',
        "landsat-c2-l2",
        "type: Collection",
        "SELECT * FROM items",
        "select count(*) from users;",
        "insert into users (id, name) values (1, 'x');",
        "open ./build/index.html",
        "tick += 1",
    ],
)
def test_text_to_paste_is_not_an_instruction(text):
    assert not looks_like_instruction(text)


def test_controls_named_in_a_step_score_highest():
    steps = ["Click the blue Create collection button at the top."]
    score = {name: control_score(name, steps) for name in ("Create collection", "Create", "Delete collection", "Collections", "Help", "")}
    assert score["Create collection"] > score["Create"] > score["Delete collection"] > 0
    assert score["Collections"] == score["Help"] == score[""] == 0
    assert control_score("Open", ["Open the Settings page"]) == 0  # the step's verb isn't a name
    assert control_score("Settings", ["Open the Settings page"]) > 100
    assert control_score("Next", ["Click Next"]) > 100


def test_steps_to_click_get_a_show_where_link():
    reply = "1. Click the blue **Create collection** button at the top.\n2. Paste the JSON below.\n\nSELECT id FROM t"
    rendered = render_markdown(reply, placeable=True)
    assert rendered.steps == ["Click the blue Create collection button at the top."]
    href = action_href(rendered.action_key, "step", 0)
    assert href in rendered.html and parse_action(href, rendered.action_key) == ("step", 0)
    assert render_markdown(reply).steps == []  # still streaming: no links yet
    loose = render_markdown("- Click **Create**.\n\n- Then paste it.", placeable=True)
    assert loose.steps == ["Click Create."] and loose.html.count("Show where") == 1


def test_a_step_link_and_a_selected_instruction_let_the_model_pick(qtbot):
    message = MessageWidget("assistant", "model", placeable=True)
    qtbot.addWidget(message)
    message.set_markdown("1. Click the blue **Create collection** button at the top.", done=True)
    with qtbot.waitSignal(message.place_requested) as place:
        message.body._on_anchor(QUrl(action_href(message.body.action_key, "step", 0)))
    assert place.args == ["Click the blue Create collection button at the top.", False]
    message.body._on_anchor(QUrl(action_href("forged", "step", 0)))  # a link in the model's own text: nothing
    for selected, exact in (("Set the timeout to 30 seconds.", False), ("landsat-c2-l2", True)):
        message.selection_bar.text = selected
        with qtbot.waitSignal(message.place_requested) as place:
            message.selection_bar.place_clicked.emit()
        assert place.args == [selected, exact]
