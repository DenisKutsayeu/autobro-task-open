import logging


class WebhookAccessLogFilter(logging.Filter):
    """Исключает параметры URL вебхука из журнала доступа Uvicorn."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path

    def filter(self, record: logging.LogRecord) -> bool:
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return True
        client, method, target, version, status_code = record.args
        if isinstance(target, str):
            path, separator, _ = target.partition("?")
            if separator and path.rstrip("/").endswith(self.path):
                record.args = (client, method, path, version, status_code)
        return True
