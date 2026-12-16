"""Dependencias (DI) de la API."""

import secrets
from functools import lru_cache
from typing import Annotated

from fastapi import Header, HTTPException, status

from app.core.config import settings
from app.services.corregido_service import CorregidoService
from app.services.pipeline_service import DocumentPipeline
from app.services.planilla_service import PlanillaService


@lru_cache
def get_pipeline() -> DocumentPipeline:
    return DocumentPipeline()


@lru_cache
def get_planilla_service() -> PlanillaService:
    return PlanillaService()


@lru_cache
def get_corregido_service() -> CorregidoService:
    return CorregidoService()


def exigir_admin(x_admin_token: Annotated[str, Header()] = "") -> None:
    """Sin ADMIN_TOKEN configurado el endpoint queda cerrado, no abierto."""
    if not settings.admin_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "ADMIN_TOKEN no está configurado.")
    if not secrets.compare_digest(x_admin_token.encode(), settings.admin_token.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token inválido.")
