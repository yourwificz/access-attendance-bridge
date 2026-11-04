"""Fixed diagnostic codes; exception messages must never contain source data."""


class BridgeError(Exception):
    def __init__(self, code):
        self.code = code
        self.failure_recording_error = None
        self.failure_context = None
        super().__init__(code)
