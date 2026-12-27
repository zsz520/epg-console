class PathConfigMiddleware:
    """Refresh URL routes before resolution when path settings change."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .path_config import ensure_configured
        ensure_configured()
        return self.get_response(request)
