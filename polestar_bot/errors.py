class BotError(Exception):
    """Only put safe, user-facing text in message, never a response body."""

    def __init__(self, code: str, message: str, *, transient: bool = False,
                 block_login: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.transient = transient
        self.block_login = block_login
