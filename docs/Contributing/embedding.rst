Embedding bujang in an app
==========================

Include it in a FastAPI app
---------------------------

.. code-block:: python

   from fastapi import Depends, FastAPI
   from bujang import Bujang, BujangConfig
   from bujang.fastapi import create_router

   bujang = Bujang(BujangConfig(config_paths=["config/clusters.yaml"], database=engine))
   app = FastAPI(lifespan=...)  # call bujang.start() / bujang.stop() in the lifespan
   app.include_router(create_router(bujang, prefix="/api/slurm", dependencies=[Depends(auth)]))

Flask
-----

.. code-block:: python

   from bujang.flask import register_flask

   bujang = Bujang(BujangConfig(database=session_factory, scheduler=app_scheduler, cache=flask_cache))
   register_flask(protected_blueprint, bujang)  # routes under /api/slurm, auth is the blueprint's
   bujang.start()  # book keeping + scheduled-job checker

Both adapters answer with the same status codes and the same JSON bytes.

Database (scheduled jobs)
-------------------------

``database`` is an Engine, a sessionmaker, or a callable returning a session context manager.
The standalone server uses sqlite in the local cache (``create_tables=True``). A host with
alembic adds bujang's metadata and autogenerates the migration:

.. code-block:: python

   # alembic/env.py
   import bujang.models

   target_metadata = [Base.metadata, bujang.models.Base.metadata]

Logging
-------

bujang logs to the ``bujang`` logger and adds no handler to it: the host decides where it goes,
e.g. ``logging.getLogger("bujang").addHandler(...)`` or ``logging.basicConfig(level=logging.INFO)``.
``bujang serve`` uses uvicorn's logging.

A writer of ``bujang.instrumentation`` sends ``logging`` to JSON lines with the standard library, in the
format the job pages plot (:ref:`Writing JSONL data <writing-jsonl-data>`): one JSON object per
record (``time`` in epoch seconds, ``type`` "log", ``level``, ``logger``, ``message``, the ``extra=`` fields in
``data``, the traceback in ``exception``). ``files={}`` keeps the records in that one file.

.. code-block:: python

   import logging
   import os

   from bujang.instrumentation import event_writer
   from bujang.instrumentation.reader.jsonl import JSONL

   bujang_log = event_writer(path="~/logs/bujang.jsonl", files={}, attach_logging="bujang")  # INFO and above
   all_log = event_writer(path="~/logs/all.jsonl", files={}, attach_logging=True, level="DEBUG")  # every logger
   logging.getLogger("bujang").info("submitted", extra={"job_id": 4242})
   records = list(JSONL.records(os.path.expanduser("~/logs/bujang.jsonl")))  # list of dicts
   bujang_log.close()  # detaches the handler
