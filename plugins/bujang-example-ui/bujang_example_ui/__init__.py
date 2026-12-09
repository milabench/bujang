"""Example bujang plugin with a UI extension.

The Python side declares what the server must know: the `note` Overview block kind (so layouts using it are
accepted) and where the built UI module is. The UI side (``ui/src/extension.tsx``) draws it.
"""

from bujang.plugin import Plugin, plugin_dir


class ExampleUiPlugin(Plugin):
    name = "example-ui"
    # built by `cd ui && npm run build` (bujangExtensionVite writes it here)
    ui_extension = plugin_dir(__file__, "ui", "index.js")

    def overview_blocks(self):
        # a `note` block: its text, besides kind and title
        return {"note": ["text"]}
