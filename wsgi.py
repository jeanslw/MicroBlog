"""WSGI entry point exposing both application and app."""

from app import create_app

application = create_app()
app = application
