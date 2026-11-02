"""Fixed diagnostic codes; exception messages must never contain source data."""


class BridgeError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
