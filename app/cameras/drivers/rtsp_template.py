"""Drivers baseados em templates RTSP da tabela 4.3."""

from __future__ import annotations

from app.cameras.drivers.base import (
    CameraConfig,
    DriverSpec,
    StreamUrls,
    build_masked_and_real,
    format_channel_path,
)


class RtspTemplateDriver:
    """Driver genérico orientado a DriverSpec para câmeras RTSP padrão."""

    def __init__(self, spec: DriverSpec) -> None:
        self.spec = spec

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        host = (cam.host or "").strip()
        port = cam.porta_rtsp or self.spec.porta_rtsp_padrao or 554
        user = cam.usuario if cam.usuario is not None else self.spec.usuario_padrao

        raw_main = (
            caminho_principal
            or cam.caminho_principal_override
            or self.spec.caminhos_principal[0]
        )
        raw_sub = (
            caminho_secundario
            or cam.caminho_secundario_override
            or (self.spec.caminhos_secundario[0] if self.spec.caminhos_secundario else None)
        )

        main_path = format_channel_path(raw_main, cam.canal)
        sub_path = format_channel_path(raw_sub, cam.canal) if raw_sub else None

        return build_masked_and_real(
            host=host,
            port=port,
            main_path=main_path,
            sub_path=sub_path,
            usuario=user,
            senha=cam.senha,
        )

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        return self.montar_urls(cam)


RTSP_TEMPLATE_SPECS: list[DriverSpec] = [
    DriverSpec(
        id="yoosee",
        nome="Yoosee (padrão)",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=5000,
        usuario_padrao="admin",
        transporte_padrao="udp",
        suporta_canal=False,
        caminhos_principal=["/onvif1", "/11"],
        caminhos_secundario=["/onvif2"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Ative **RTSP / NVR** nas configurações da câmera no app Yoosee e defina uma senha. "
            "O stream da Yoosee usa transporte **UDP** (em TCP a câmera costuma retornar erro)."
        ),
    ),
    DriverSpec(
        id="icsee",
        nome="iCSee / XMEye (Xiongmai)",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=8899,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        # Firmware Xiongmai lê as credenciais do próprio caminho ({usuario}/{senha} são
        # preenchidos e mascarados em build_rtsp_url).
        caminhos_principal=[
            "/user={usuario}&password={senha}&channel={canal}&stream=0.sdp?",
            "/user={usuario}_password={senha}_channel={canal}_stream=0.sdp?real_stream",
        ],
        caminhos_secundario=["/user={usuario}&password={senha}&channel={canal}&stream=1.sdp?"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Usuário **admin** e a senha definida no app **iCSee** (de fábrica vem em branco). "
            "Use o IP que o roteador deu à câmera: ela também responde no IP fixo de fábrica "
            "**192.168.1.10**, que pode mudar ou conflitar. Para câmera avulsa, mantenha o **canal 1**."
        ),
    ),
    DriverSpec(
        id="intelbras",
        nome="Intelbras",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=80,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        caminhos_principal=[
            "/cam/realmonitor?channel={canal}&subtype=0",
            "/h264/ch{canal}/main/av_stream",
        ],
        caminhos_secundario=["/cam/realmonitor?channel={canal}&subtype=1"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Usa o padrão Dahua. Para câmera avulsa, mantenha o **canal 1**; "
            "para DVR/NVR, informe o número do canal correspondente."
        ),
    ),
    DriverSpec(
        id="dahua",
        nome="Dahua / Imou",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=80,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        caminhos_principal=["/cam/realmonitor?channel={canal}&subtype=0"],
        caminhos_secundario=["/cam/realmonitor?channel={canal}&subtype=1"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Em câmeras **Imou**, a senha padrão costuma ser o **código de segurança** "
            "impresso na etiqueta da câmera."
        ),
    ),
    DriverSpec(
        id="hikvision",
        nome="Hikvision",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=80,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        caminhos_principal=[
            "/Streaming/Channels/{canal_hik_p}",
            "/h264/ch{canal}/main/av_stream",
        ],
        caminhos_secundario=["/Streaming/Channels/{canal_hik_s}"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Ative o protocolo RTSP na interface web da câmera. "
            "O canal 1 mapeia automaticamente para `101` (principal) e `102` (secundário)."
        ),
    ),
    DriverSpec(
        id="ezviz",
        nome="EZVIZ",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=80,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        caminhos_principal=[
            "/h264/ch{canal}/main/av_stream",
            "/Streaming/Channels/101",
            "/ch1/main",
        ],
        caminhos_secundario=["/h264/ch{canal}/sub/av_stream"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Código de verificação",
        instrucoes=(
            "No app EZVIZ, ative **Visualização em LAN / RTSP**. "
            "A senha padrão é o **Código de verificação** da etiqueta da câmera."
        ),
    ),
    DriverSpec(
        id="tapo",
        nome="TP-Link Tapo",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=2020,
        usuario_padrao=None,
        transporte_padrao="tcp",
        suporta_canal=False,
        caminhos_principal=["/stream1"],
        caminhos_secundario=["/stream2"],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "transporte"],
        rotulo_senha="Senha da conta da câmera",
        instrucoes=(
            "Crie uma **Conta da câmera** nas Configurações Avançadas do app Tapo. "
            "**Não** use a senha da sua conta TP-Link na nuvem."
        ),
    ),
    DriverSpec(
        id="reolink",
        nome="Reolink",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=8000,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=True,
        caminhos_principal=[
            "/h264Preview_{canal2d}_main",
            "/Preview_{canal2d}_main",
            "/h265Preview_{canal2d}_main",
        ],
        caminhos_secundario=[
            "/h264Preview_{canal2d}_sub",
            "/Preview_{canal2d}_sub",
        ],
        campos=["host", "porta_rtsp", "porta_onvif", "usuario", "senha", "canal", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Câmeras a bateria da Reolink não possuem RTSP. "
            "A Reolink recomenda evitar caracteres especiais complexos na senha."
        ),
    ),
]
