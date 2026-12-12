"""Async job subsystem for the Filmer web service.

* :mod:`api.jobs.registry` — thread-safe job store with on-disk persistence
  (``<projects_root>/<project>/jobs.json``) and automatic retry.
* :mod:`api.jobs.pipeline_jobs` — the 0→100% pipeline job implementations
  (transcribe / index / search / timeline / render).
"""
