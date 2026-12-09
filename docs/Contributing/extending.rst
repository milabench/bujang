Extending the UI
================

A package of your own can change how bujang looks and add to its pages, without forking it. One object
describes what it adds:

.. code-block:: tsx

   import { defineBujangExtension } from '@milabench/bujang';

   export default defineBujangExtension({
       name: 'mylab',
       blocks: [{ kind: 'note', label: 'Note', render: Note, editor: NoteEditor }],          // Overview blocks
       pages: [{ id: 'lab', path: '/lab', element: <Lab />, nav: { label: 'Lab', icon: LuFlaskConical } }],
       jobTabs: [{ id: 'profile', label: 'Profile', render: ProfileTab }],                    // job page, ?tab=profile
       cards: [{ id: 'quota', slot: 'submit.left', render: QuotaCard }],                     // jobs.top, job.top, submit.left, submit.right
       theme: {
           brand: { name: 'MyLab', logo: '/logo.svg' },
           colors: { light: { '--color-primary': '#7c3aed' }, dark: { '--color-primary': '#a78bfa' } },
           css: '...',
           chakra: { theme: { tokens: { fonts: { body: { value: 'Inter' } } } } },
       },
   });

The components get their data from the bujang API functions (``getJobData``, ``getJobDataRows``, ...) and use
Chakra, react-query and react-router like the built-in pages. An extension that throws shows its error in
its place; the rest of the page keeps working.

.. list-table::
   :header-rows: 1

   * - Point
     - Props
     - Notes
   * - ``blocks``
     - ``jobId``, ``files``, ``block``, ``editing``, ``onChange``
     - ``render`` draws it, ``editor`` (gear button) edits it; ``create(files)`` is the block the Add button inserts. The block is saved in the layout as JSON.
   * - ``pages``
     -
     - react-router ``path`` under the base path; ``nav`` adds a side panel entry.
   * - ``jobTabs``
     - ``jobId``, ``slurmJobId``, ``status``
     - after Overview and Logs.
   * - ``cards``
     - ``slot``, ``jobId``, ``slurmJobId``, ``cluster``
     - ``order`` sorts the cards of a slot.
   * - ``theme``
     -
     - ``colors`` sets the ``--color-*`` variables of ``theme.css``; ``chakra`` is merged into the Chakra system by ``BujangApp``.

The server side: a Python plugin
--------------------------------

A block kind that is not built in must be declared by a plugin, otherwise the server refuses the layouts
that use it (:ref:`plugins <plugins>`):

.. code-block:: python

   from bujang.plugin import Plugin, plugin_dir

   class MyLab(Plugin):
       name = "mylab"
       ui_extension = plugin_dir(__file__, "ui", "index.js")   # the built module, for the run-time way

       def overview_blocks(self):
           return {"note": ["text"]}   # its fields besides kind and title; None: any JSON fields

Two ways to ship it
-------------------

**Run time** (no UI to build or host): the plugin's ``ui_extension`` is a module built with the Vite helper.
``bujang serve`` lists it (``GET /api/slurm/ui/extensions``), serves its folder and the app imports it at start up.

.. code-block:: ts

   // vite.config.ts
   import react from '@vitejs/plugin-react';
   import { bujangExtensionVite } from '@milabench/bujang/vite';

   export default defineConfig({
       plugins: [react(), bujangExtensionVite({ entry: 'src/extension.tsx', outDir: '../mylab/ui' })],
   });

The helper leaves ``react``, ``react-dom``, ``react/jsx-runtime``, ``@chakra-ui/react``, ``@tanstack/react-query``,
``react-router-dom`` and ``@milabench/bujang`` out of the bundle: the module uses the app's copies (same
hooks, theme, router and query cache). Anything else it imports (``react-icons``, a chart library) is bundled.
Ship the built folder in the wheel (``package-data``). A module that fails to load is skipped with a warning
in the browser console.

**Build time** (your own app, any host): depend on ``@milabench/bujang`` and render the standalone app with
your extensions, or put ``extensions`` on ``BujangProvider`` in an app of your own:

.. code-block:: tsx

   import '@milabench/bujang/theme.css';
   import { BujangApp } from '@milabench/bujang';
   import mylab from './extension';

   createRoot(document.getElementById('root')!).render(<BujangApp extensions={[mylab]} />);

``BujangApp`` also loads the server's extensions (``serverExtensions={false}`` to not). A host with its own
layout uses ``<BujangProvider extensions={[mylab]}>`` and puts ``extensionRouteElements(useBujangExtensions())``
next to ``bujangRouteElements()`` and ``extensionNavItems(...)`` in its menu.

A complete example, one of each extension point: ``contrib/bujang-example-ui``.
