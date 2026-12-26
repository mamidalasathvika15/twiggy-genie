class TwiggyError(Exception):
    """A rule said no. The code is stable for programs; the message is written for people."""

    def __init__(self, code: str, message: str, status: int = 409, **details):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def as_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message, **self.details}}
