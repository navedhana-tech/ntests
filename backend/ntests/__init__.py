"""The ntests backend, shared by the desktop app and the CLI (the Python port of backend/core, see docs/desktop/PYTHON-PORT.md).

It drives the Python agents through their command line and reads what they store. It never changes the agents' memory.
"""

__version__ = '0.1.0'


class Error(Exception):
    """An error a person can read, with a code the screens can act on: invalid, not_found, conflict, not_ready or internal."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message

    def wire(self) -> dict:
        return {'code': self.code, 'message': self.message}
