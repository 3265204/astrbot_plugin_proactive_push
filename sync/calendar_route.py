"""Serve the existing calendar callback on AstrBot's Dashboard origin."""

from starlette.routing import Match, Route

from .calendar import CALLBACK


def _position(routes):
    # FastAPI 0.168 includes routers as a group. Older versions flatten them.
    # Only precede AstrBot's static fallback. Never shadow someone else's route.
    from astrbot.dashboard.api import static_files

    probe = {
        "type": "http",
        "method": "GET",
        "path": CALLBACK,
        "root_path": "",
        "headers": [],
        "query_string": b"",
    }
    index = len(routes)
    for i, route in enumerate(routes):
        match, child = route.matches(probe)
        if match != Match.FULL:
            continue
        if (
            getattr(route, "original_router", None) is static_files.router
            or child.get("endpoint") is static_files.serve_static_file
        ):
            index = min(index, i)
        else:
            return None
    return index


class DashboardCalendarRoute:
    """An exact GET route owned by one plugin instance, never a general proxy."""

    def __init__(self, calendar):
        self.calendar = calendar
        self.gateway = None
        self._routes = None
        self._route = Route(
            CALLBACK, self, methods=["GET"], name="personal_sync_calendar", include_in_schema=False
        )
        # Starlette adds HEAD for GET. A HEAD request must not consume OAuth state.
        self._route.methods.discard("HEAD")

    def attach(self, request):
        # PluginRequest wraps the ASGI request on AstrBot 4.30.4. If the host
        # changes its adapter, keep the standalone receiver callback working.
        try:
            routes = request._request.app.router.routes
            if self._routes is routes and any(r is self._route for r in routes):
                return True
            index = _position(routes)
            if index is None:
                return False
            self.detach()
            routes.insert(index, self._route)
            self._routes = routes
            return True
        except Exception:  # noqa: BLE001 - optional compatibility with the host's router
            return False

    def detach(self):
        if self._routes is not None:
            for i, route in enumerate(self._routes):
                if route is self._route:
                    self._routes.pop(i)
                    break
            self._routes = None

    async def __call__(self, scope, receive, send):
        # Share the one-use state, PKCE verifier and admin approval with the
        # receiver. No cookies, Dashboard credentials or forwarded hosts needed.
        public = {"type": "http", "path": CALLBACK, "query_string": scope["query_string"]}
        if self.gateway:
            return await self.gateway.calendar_callback(public, receive, send)
        await self.calendar.callback(public, receive, send)
