class ProviderError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 502,
        retryable: bool = False,
        fallback: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.fallback = fallback


class SchemaRepairError(ProviderError):
    def __init__(
        self,
        usage_records: list[tuple[str, int, int]],
        provider: str,
        fallback: bool,
    ) -> None:
        super().__init__(
            "Model output failed JSON Schema validation after one repair retry.",
            502,
            fallback=fallback,
        )
        self.usage_records = usage_records
        self.provider = provider
        self.fallback = fallback
