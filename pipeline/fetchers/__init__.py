class PartialFetch(Exception):
    """A source failed for the run, but some of its requests answered.

    fetch_detailed() raises it with what it did get (rows, extras), so the stages can use
    that part and the run record shows each request's outcome: gdacs.fetch_detailed()
    when its floods and cyclones query failed, the wildfire query having run anyway.
    pipeline._run_fetcher classifies the source on cause, the failure itself (a timeout
    stays a timeout). str() is the cause's.
    """

    def __init__(self, cause: Exception, *, rows: list, extras: dict):
        super().__init__(str(cause))
        self.cause, self.rows, self.extras = cause, rows, extras
