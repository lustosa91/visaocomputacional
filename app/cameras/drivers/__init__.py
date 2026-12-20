"""Registro central de drivers de câmera (§4.2)."""

from __future__ import annotations

from app.cameras.drivers.base import CameraDriver
from app.cameras.drivers.custom import CustomRtspDriver, MjpegHttpDriver
from app.cameras.drivers.local import FileVideoDriver, WebcamDriver
from app.cameras.drivers.onvif import OnvifDriver
from app.cameras.drivers.rtsp_template import RTSP_TEMPLATE_SPECS, RtspTemplateDriver

DRIVERS: dict[str, CameraDriver] = {
    spec.id: RtspTemplateDriver(spec) for spec in RTSP_TEMPLATE_SPECS
}
DRIVERS["onvif"] = OnvifDriver()
DRIVERS["rtsp_personalizado"] = CustomRtspDriver()
DRIVERS["mjpeg_http"] = MjpegHttpDriver()
DRIVERS["webcam"] = WebcamDriver()
DRIVERS["arquivo"] = FileVideoDriver()


def get_driver(driver_id: str) -> CameraDriver:
    if driver_id not in DRIVERS:
        raise ValueError(f"Driver de câmera desconhecido: '{driver_id}'.")
    return DRIVERS[driver_id]


def list_visible_drivers(debug: bool = False) -> list[dict]:
    items = []
    for drv in DRIVERS.values():
        spec = drv.spec
        if not spec.visivel and not debug:
            continue
        items.append(
            {
                "id": spec.id,
                "nome": spec.nome,
                "porta_rtsp_padrao": spec.porta_rtsp_padrao,
                "porta_onvif_padrao": spec.porta_onvif_padrao,
                "usuario_padrao": spec.usuario_padrao,
                "transporte_padrao": spec.transporte_padrao,
                "suporta_canal": spec.suporta_canal,
                "caminhos_principal": spec.caminhos_principal,
                "caminhos_secundario": spec.caminhos_secundario,
                "campos": spec.campos,
                "rotulo_senha": spec.rotulo_senha,
                "instrucoes": spec.instrucoes,
            }
        )
    return items
