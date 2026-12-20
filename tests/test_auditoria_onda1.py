"""Testes de regressão da Onda 1 da auditoria (C-01, S-01, S-02, B-01, B-03, B-04)."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.cameras.drivers.base import CameraConfig
from app.cameras.drivers.onvif import OnvifDriver


@pytest.mark.asyncio
async def test_c01_onvif_keeps_session_open_for_get_stream_uri():
    state = {"closed": False}

    class _FakeMedia:
        async def GetProfiles(self):
            res = SimpleNamespace(Width=1920, Height=1080)
            return [SimpleNamespace(token="prof1", Name="Main", VideoEncoderConfiguration=SimpleNamespace(Resolution=res))]

        def create_type(self, name: str):
            return SimpleNamespace(ProfileToken=None, StreamSetup=None)

        async def GetStreamUri(self, req):
            if state["closed"]:
                raise RuntimeError("Session is closed!")
            return SimpleNamespace(Uri="rtsp://192.168.1.50:554/stream1")

    class _FakeONVIFCamera:
        def __init__(self, *args, **kwargs):
            pass

        async def update_xaddrs(self):
            return None

        async def create_media_service(self):
            return _FakeMedia()

        async def close(self):
            state["closed"] = True

    fake_mod = SimpleNamespace(ONVIFCamera=_FakeONVIFCamera)
    with patch.dict(sys.modules, {"onvif": fake_mod}):
        drv = OnvifDriver()
        urls = await drv.resolver(CameraConfig(driver="onvif", host="192.168.1.50", usuario="admin", senha="segredo"))

    assert state["closed"] is True
    assert urls.principal == "rtsp://admin:segredo@192.168.1.50:554/stream1"
