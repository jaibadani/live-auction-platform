class ServiceError(Exception):
    code = "service_error"


class NotFound(ServiceError):
    code = "not_found"

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} not found")


class Forbidden(ServiceError):
    code = "forbidden"


class Conflict(ServiceError):
    code = "conflict"


class InvalidCredentials(ServiceError):
    code = "invalid_credentials"

    def __init__(self) -> None:
        super().__init__("wrong email or password")
