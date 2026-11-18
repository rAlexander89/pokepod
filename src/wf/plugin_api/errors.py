"""The one error a provider raises across the contract."""


class ContractError(Exception):
    """A provider could not do what was asked. `retryable` says whether the same call may succeed later."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
