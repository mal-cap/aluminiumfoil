"""Requests, the console inventory and the wanted feed.

Everything a downloader needs to know about what the library should hold next, and
nothing about how to get it: this package never downloads. It keeps three things:

- requests users make for a game, an update or a DLC (`models.TitleRequest`);
- what each user's console reports as installed, read off the catalogue queries
  Sphaira already sends (`inventory`);
- the wanted list derived from both and the library (`wanted`), served to a
  downloader over `/api/acquisition/v1` (`api`).
"""

# Names the service in the acquisition API handshake, so a downloader can tell which
# implementation of the contract it is talking to.
SERVICE_NAME = 'aluminiumfoil'
API_VERSION = 1



def init_app(app):
    """Register the acquisition routes, task and realtime topic on an app.

    Imported here rather than at module level: `db` imports the models from this
    package, and the routes and tasks import `db` back.
    """
    from . import events, tasks  # noqa: F401 - register the realtime topic and the task
    from .api import api_blueprint
    from .views import views_blueprint

    app.register_blueprint(api_blueprint)
    app.register_blueprint(views_blueprint)
