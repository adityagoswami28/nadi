"""Start Nadi: `python3 -m nadi` from the backend folder.

What to listen on and what to watch come from the settings file named by NADI_CONFIG
(see config.py and nadi.example.toml). Without one, Nadi starts with safe defaults.
"""

import os
import signal
import sys
import time

from . import VERSION
from .app import App
from .config import ConfigError, ensure_data_dir, load
from .server import Listener
from .store import open_store
from .util import Root, log, safe


def main():
    os.umask(0o077)            # whatever Nadi writes is for its own user only
    if sys.version_info < (3, 11):
        # The settings file is TOML, and Python can read that by itself from 3.11 on.
        log("can't start: Nadi needs Python 3.11 or newer, and this is Python %d.%d"
            % (sys.version_info[0], sys.version_info[1]))
        return 2
    try:
        settings, watch = load()
    except ConfigError as exc:
        log("can't start: %s" % exc)
        return 2
    # A data folder that can't be used does not stop Nadi: the live readings matter most.
    try:
        ensure_data_dir(settings.data)
    except OSError as exc:
        log("the data folder %s can't be made (%s)" % (settings.data, exc))
    store, problem = open_store(os.path.join(settings.data, "nadi.db"))
    if problem:
        log("%s. %s" % problem)
        safe("event", lambda: store.add_event(time.time(), "watch", "nadi", problem[0], problem[1]))
    app = App(settings, watch, store, Root(settings.root))

    def on_signal(_signum, _frame):
        app.stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    log("Nadi %s starting (web folder %s, data folder %s)" % (VERSION, settings.web, settings.data))
    log("using %s" % settings.source)
    log("watching %d services, %d doors, %d shares and %d jobs"
        % (len(watch["services"]), len(watch["doors"]), len(watch["shares"]), len(watch["jobs"])))
    if not os.path.isfile(os.path.join(settings.web, "index.html")):
        log("note: no index.html in %s yet; the API works, the page will not" % settings.web)
    app.start()
    listener = Listener(app, settings)
    listener.start()

    while not app.stop.is_set():
        app.stop.wait(3600)

    log("stopping")
    app.shutdown()             # first what must not be lost: the minute in progress, the event state
    listener.stop()
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
