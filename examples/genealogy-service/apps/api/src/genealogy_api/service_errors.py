class ServiceError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


class ResultStorageUnavailable(ServiceError):
    def __init__(self):
        super().__init__(503, "Result storage unavailable")


class ResultIntegrityError(ServiceError):
    def __init__(self, message="Result integrity check failed"):
        super().__init__(503, message)
