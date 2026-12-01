import sys
import logging
import json
import time
from datetime import datetime, timezone
from flask import g, has_request_context, request

class InfoFilter(logging.Filter):
    def filter(self, record):
        return record.levelno == logging.INFO

class ErrorFilter(logging.Filter):
    def filter(self, record):
        return record.levelno >= logging.ERROR

class RequestJSONFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", "application"),
            "message": record.getMessage(),
        }
        if has_request_context():
            started = getattr(g, "request_started", None)
            data.update({
                "request_id": getattr(g, "request_id", None),
                "visitor_id": getattr(g, "visitor_id", None),
                "ip": request.remote_addr,
                "method": request.method,
                "path": request.path,
                "route": request.url_rule.rule if request.url_rule else None,
                "path_params": request.view_args or {},
                "query_params": request.args.to_dict(flat=False),
                "duration_ms": round((time.perf_counter() - started) * 1000, 3) if started is not None else None,
            })
        if hasattr(record, "status"):
            data["status"] = record.status
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)

def get_logger(name):
    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)

    # Хендлер для INFO
    info_handler = logging.StreamHandler(sys.stdout)
    info_handler.setLevel(logging.INFO)
    info_handler.addFilter(InfoFilter())
    formatter = logging.Formatter('[%(name)s] %(asctime)s %(levelname)-8s %(message)s')
    info_handler.setFormatter(formatter)

    # Хендлер для EXCEPTION / ERROR
    error_handler = logging.StreamHandler(sys.stdout)
    error_handler.setLevel(logging.ERROR)
    error_handler.addFilter(ErrorFilter())
    error_handler.setFormatter(logging.Formatter('%(asctime)s - ERROR - %(message)s'))

    # Добавляем хендлеры к логгеру
    logger.addHandler(info_handler)
    logger.addHandler(error_handler)
    return logger
