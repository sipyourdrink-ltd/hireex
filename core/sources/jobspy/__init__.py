"""JobSpy-backed job source adapters (six public boards).

Importing this package does nothing on its own; the six concrete
adapter classes live in :mod:`core.sources.jobspy.adapter` and self
register via :func:`core.sources.registry.register_source` when that
module is imported from :mod:`core.sources.__init__`.
"""
