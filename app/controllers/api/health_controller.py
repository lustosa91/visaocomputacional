"""Endpoint de saúde sem autenticação (§10.2)."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["saude"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
