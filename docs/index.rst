Welcome to bujang's documentation!
==================================

bujang is Slurm job management that runs on your laptop. It drives your clusters over SSH, the way
you already do by hand: your account, your ``~/.ssh/config``. You don't deploy anything, install
anything on the cluster, run a database server or need admin rights.

.. code-block:: bash

   uv tool install bujang
   bujang init && bujang serve      # http://127.0.0.1:8765: UI + API + MCP endpoint


.. toctree::
   :caption: News
   :maxdepth: 1

   Welcome/Features
   Welcome/Roadmap
   Welcome/Changelog


.. toctree::
   :caption: Getting Started
   :maxdepth: 2

   GettingStarted/quickstart
   GettingStarted/install
   GettingStarted/usage
   GettingStarted/agents


.. toctree::
   :caption: User Guide
   :maxdepth: 2

   UserGuide/configuration
   UserGuide/scripts
   UserGuide/examples
   UserGuide/job_folder
   UserGuide/reports
   UserGuide/instrumentation
   UserGuide/ui
   UserGuide/fakeslurm


.. toctree::
   :caption: Contributing
   :maxdepth: 1

   Contributing/design
   Contributing/submission
   Contributing/sync
   Contributing/lifecycle
   Contributing/embedding
   Contributing/extending
   Contributing/development


.. toctree::
   :caption: API
   :maxdepth: 1

   ref-cli
   ref-config
   ref-plugin
   ref-organizer
   ref-instrumentation


Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
