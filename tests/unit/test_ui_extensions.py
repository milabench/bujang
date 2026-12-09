"""UI extensions of the plugins: the Overview block kinds they declare (accepted in the layouts) and their
built JS module (listed and served for the UI to import)."""

import logging

import pytest
from conftest import make_bujang

from bujang.plugin import Plugin, overview_blocks, ui_extensions
from bujang.server import overview
from bujang.server.service import StaticFile


class Notes(Plugin):
    name = "notes"

    def __init__(self, ui_extension=None):
        self.ui_extension = ui_extension
        self.version = "1.2.3"

    def overview_blocks(self):
        return {"note": ["text"], "anything": None, "logs": [], 3: [], "bad": "text"}


class Broken(Plugin):
    name = "broken"

    def overview_blocks(self):
        raise RuntimeError("no")


@pytest.fixture
def kinds():
    """The plugin kinds registered by a test are forgotten after it"""
    yield
    overview._PLUGIN_KINDS.clear()


def test_overview_blocks(caplog):
    with caplog.at_level(logging.WARNING, logger="bujang"):
        found = overview_blocks([Notes(), Broken()])
    assert found == {"note": frozenset({"text"}), "anything": None, "logs": frozenset()}
    assert (
        "not a name" in caplog.text
        and "list of names or None" in caplog.text
        and "overview_blocks() failed" in caplog.text
    )


def test_layouts_accept_plugin_kinds(kinds, caplog):
    layout = {"panels": [{"kind": "note", "title": "Read me", "text": "hello"}]}
    with pytest.raises(ValueError, match="expected an object with kind"):
        overview.validate(layout)

    with caplog.at_level(logging.WARNING, logger="bujang"):
        overview.register_block_kinds(overview_blocks([Notes()]))
    # a built-in kind keeps its own checks
    assert "logs is built in" in caplog.text
    assert overview.block_kinds()[-2:] == ("note", "anything")

    assert overview.validate(layout) == layout
    # in columns too
    assert overview.validate({"panels": [{"kind": "columns", "columns": [layout["panels"], []]}]})
    # its fields are checked, those of a kind without a list are not
    with pytest.raises(ValueError, match=r"unknown keys \['color'\]"):
        overview.validate({"panels": [{"kind": "note", "color": "red"}]})
    assert overview.validate({"panels": [{"kind": "anything", "x": {"y": [1]}}]})
    with pytest.raises(ValueError, match="title must be a string"):
        overview.validate({"panels": [{"kind": "anything", "title": 1}]})


def test_ui_extension_routes(tmp_path, kinds):
    folder = tmp_path / "plugin_ui"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.js").write_text("export default { name: 'notes' };")
    (folder / "assets" / "style.css").write_text("body {}")
    (tmp_path / "secret.txt").write_text("no")

    bujang = make_bujang(tmp_path)
    bujang.config_sources.plugins = [Notes(str(folder / "index.js")), Notes(str(folder / "missing.js")), Broken()]
    bujang.config_sources.plugins[1].name = "unbuilt"

    assert [(p.name, path.name) for p, path in ui_extensions(bujang.config_sources.plugins)] == [("notes", "index.js")]
    assert bujang.ui_extensions_list() == {
        "extensions": [
            {
                "name": "notes",
                "version": "1.2.3",
                "url": "/ui/extensions/notes/index.js?v=1.2.3",
                "block_kinds": ["anything", "logs", "note"],
            }
        ]
    }

    entry = bujang.ui_extension_file("notes", "index.js")
    assert isinstance(entry, StaticFile) and entry.media_type == "text/javascript; charset=utf-8"
    css = bujang.ui_extension_file("notes", "assets/style.css")
    assert css.media_type.startswith("text/css")
    # nothing out of its folder, nothing of another plugin
    assert bujang.ui_extension_file("notes", "../secret.txt")[1] in (400, 404)
    assert bujang.ui_extension_file("notes", "nope.js")[1] == 404
    assert bujang.ui_extension_file("unbuilt", "missing.js")[1] == 404
