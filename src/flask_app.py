import os
import time
import traceback
from uuid import UUID, uuid4
from flask import Flask, g, request, send_from_directory, jsonify
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
from src.config import CONFIG
from src.cities.views import city_bp
from src.logging import get_logger, RequestJSONFormatter


app = Flask(__name__)
cors = CORS(app)

# Set only for a deployment behind the specified number of trusted proxies.
proxy_count = int(os.environ.get("TRUSTED_PROXY_COUNT", "0"))
if proxy_count < 0:
    raise ValueError("TRUSTED_PROXY_COUNT must be non-negative")
if proxy_count:
    app.wsgi_app = ProxyFix(
        app.wsgi_app, x_for=proxy_count, x_proto=0, x_host=0, x_port=0, x_prefix=0,
    )


logger = get_logger(__name__)
for handler in logger.handlers:
    handler.setFormatter(RequestJSONFormatter())
logger.propagate = False

app.register_blueprint(city_bp, url_prefix=f'{CONFIG.APP_ROOT}/cities')


@app.before_request
def reqbeg():
    request.beg = time.time()
    g.request_started = time.perf_counter()
    g.request_id = str(uuid4())
    visitor_id = request.headers.get("X-Visitor-ID", "")
    try:
        g.visitor_id = str(UUID(visitor_id))
    except (ValueError, AttributeError):
        g.visitor_id = None


@app.after_request
def reqend(response):
    logger.info(
        "Request completed",
        extra={"event": "http_request", "status": response.status_code},
    )
    return response


@app.teardown_request
def reqtear(error=None):
    if error is not None and not getattr(g, "error_logged", False):
        logger.error(
            "Request failed",
            extra={"event": "request_error"},
            exc_info=(type(error), error, error.__traceback__),
        )


@app.errorhandler(Exception)
def handle_error(e: Exception):
    """Handle errors and return a message to the client."""
    error_traceback = traceback.format_exc()
    response = {
        'status': 'bad',
        'error': error_traceback.split("\n")[-2]
    }
    logger.exception("Request failed", extra={"event": "request_error", "status": 500})
    g.error_logged = True
    return jsonify(response), 500


@app.route(CONFIG.APP_ROOT)
def hello():
    # do your things here
    return "It works!"

# По сути, просто файлообменник
@app.route(f"{CONFIG.APP_ROOT}/file/<file_name>", methods=['GET'])
def return_file(file_name: str):
    return send_from_directory(directory=CONFIG.UPLOAD_FOLDER, path=file_name, as_attachment=True)


if __name__ == "__main__":
    if not os.path.exists(CONFIG.UPLOAD_FOLDER):
        os.mkdir(CONFIG.UPLOAD_FOLDER)
    app.run()