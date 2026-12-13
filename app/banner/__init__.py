from flask import Blueprint

banner_bp = Blueprint("banner", __name__)

from . import routes  # noqa: E402, F401  # imported at the bottom to register routes, avoiding circular imports
