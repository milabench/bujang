Roadmap
=======

* Parse the logs of a running job while an agent waits for it (MCP), to detect early failures.
  This must not use the LLM: the job writes JSONL, so the records can be filtered by error and
  checked by scripts (see :ref:`validation`).
* A skill to migrate existing code and job scripts to bujang.
* Make the server use the tail JSONL reader to update the graphs.
