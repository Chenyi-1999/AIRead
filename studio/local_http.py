"""Local HTTP listener shared by the editor and its browser fixtures."""
from http.server import ThreadingHTTPServer


class LocalHTTPServer(ThreadingHTTPServer):
    # A cold WebView opens connections for CSS, ES modules and the book in
    # parallel. The historical five-slot queue can fill before accept() runs
    # on a busy Windows machine. This changes only the pending socket backlog.
    request_queue_size = 32
