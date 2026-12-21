"""Central logging setup."""

import logging

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(level=level.upper(), format=_FORMAT, force=False)
    logging.getLogger().setLevel(level.upper())
    # Never log SQL parameters or request bodies at INFO.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
