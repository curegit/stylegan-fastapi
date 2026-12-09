import os as _os

daemon = False
preload_app = True
workers = (_os.process_cpu_count() or _os.cpu_count() or 1) + 1
worker_class = "asgi"
worker_connections = 4
timeout = 120

max_requests = 1024
max_requests_jitter = 128
graceful_timeout = 60

limit_request_line = 2048
limit_request_fields = 64
limit_request_field_size = 1024
