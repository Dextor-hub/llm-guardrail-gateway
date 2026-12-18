"""uvicorn entry point: uvicorn gateway.main:app --port 8060"""
from .app import create_app

app = create_app()
