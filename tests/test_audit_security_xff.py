"""Regressão AUD-002: X-Forwarded-For forjado não pode burlar o limite de tentativas por IP."""

from __future__ import annotations

from types import SimpleNamespace

from app.security.deps import get_client_ip


def _req(client_host: str, xff: str | None, trusted: str = ""):
    headers = {"X-Forwarded-For": xff} if xff else {}

    class _Headers(dict):
        def get(self, key, default=None):  # cabeçalhos HTTP não diferenciam maiúsculas
            for k, v in self.items():
                if k.lower() == key.lower():
                    return v
            return default

    return SimpleNamespace(
        headers=_Headers(headers),
        client=SimpleNamespace(host=client_host),
        app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(trusted_proxies=trusted))),
    )


def test_xff_ignorado_quando_origem_nao_e_proxy_confiavel():
    assert get_client_ip(_req("192.168.1.50", "9.9.9.9")) == "192.168.1.50"


def test_xff_aceito_somente_de_proxy_confiavel():
    assert get_client_ip(_req("127.0.0.1", "203.0.113.7, 10.0.0.1", trusted="127.0.0.1")) == "203.0.113.7"
    assert get_client_ip(_req("192.168.1.50", "203.0.113.7", trusted="127.0.0.1")) == "192.168.1.50"


def test_limite_por_ip_nao_e_burlado_com_xff_forjado(app_client):
    client, settings, _engine = app_client
    settings.login_max_fails_ip = 3
    settings.login_max_fails_account = 1000  # isola o limite por IP
    codes = []
    for i in range(6):
        r = client.post(
            "/api/auth/login",
            json={"email": f"alvo{i}@casa.local", "senha": "errada-errada", "lembrar": False},
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
        )
        codes.append(r.status_code)
    assert 429 in codes, f"o bloqueio por IP deveria disparar apesar do XFF forjado: {codes}"
