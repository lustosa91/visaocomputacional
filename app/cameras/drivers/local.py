"""Drivers locais: webcam USB e arquivo de vídeo (DEBUG=true) (§4.3)."""

from __future__ import annotations

from app.cameras.drivers.base import CameraConfig, DriverSpec, StreamUrls


class WebcamDriver:
    spec = DriverSpec(
        id="webcam",
        nome="Webcam USB",
        porta_rtsp_padrao=None,
        porta_onvif_padrao=None,
        usuario_padrao=None,
        transporte_padrao="",
        suporta_canal=False,
        caminhos_principal=["0"],
        caminhos_secundario=[],
        campos=["caminho_personalizado"],
        rotulo_senha="",
        instrucoes="Informe o índice numérico da webcam USB (ex.: `0` para a primeira câmera).",
    )

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        idx = (caminho_principal or cam.caminho_personalizado or "0").strip()
        return StreamUrls(principal=idx, mascarada_principal=f"webcam://{idx}")

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        return self.montar_urls(cam)


class FileVideoDriver:
    spec = DriverSpec(
        id="arquivo",
        nome="Arquivo de vídeo (dev)",
        porta_rtsp_padrao=None,
        porta_onvif_padrao=None,
        usuario_padrao=None,
        transporte_padrao="",
        suporta_canal=False,
        caminhos_principal=[],
        caminhos_secundario=[],
        campos=["caminho_personalizado"],
        rotulo_senha="",
        instrucoes=(
            "Disponível apenas com `DEBUG=true`. Repete o vídeo em loop. "
            "No Windows, prefira arquivos dentro de `DATA_DIR` (caminho sem acento)."
        ),
        visivel=False,
    )

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        path = (caminho_principal or cam.caminho_personalizado or "").strip()
        return StreamUrls(principal=path, mascarada_principal=path)

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        return self.montar_urls(cam)
