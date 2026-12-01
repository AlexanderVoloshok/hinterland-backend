import time
from functools import wraps
from src.config import CONFIG


def timeit(func):
    """Декоратор для замера времени выполнения функции."""
    @wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.perf_counter()
        result = func(*args, **kwargs)
        end_time = time.perf_counter()
        elapsed_time = end_time - start_time
        print(f"Функция {func.__name__} выполнена за {elapsed_time:.4f} сек.")
        return result
    return wrapper


def valid_city(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        city = kwargs.get('city', '')
        if city not in CONFIG.ALLOWED_CITIES:
            return "city not available", 403
        res = function(*args, **kwargs)
        return res
    return wrapped