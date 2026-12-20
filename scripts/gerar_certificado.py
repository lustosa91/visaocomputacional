"""Gera o certificado TLS para servir o sistema em HTTPS na rede local.

Uso:
    python scripts\\gerar_certificado.py --ip 192.168.1.70 [--ip 10.0.0.5] [--dias 825]

Cria uma autoridade certificadora (CA) local de uso único e, com ela, o certificado do
servidor. Grava em DATA_DIR/secrets/tls/ (fora do projeto):

- cert.pem / key.pem: certificado e chave do servidor (SSL_CERTFILE / SSL_KEYFILE);
- ca.crt: certificado público da CA, para instalar como confiável no iPhone/PC e
  acabar com o aviso de "site não seguro" (servido em /certificado-ca.crt).

Segurança: a chave privada da CA é descartada logo após assinar o certificado do servidor
(nunca vai para o disco) e a CA tem NameConstraints limitando-a aos IPs/nomes informados.
Assim, quem instalar ca.crt confia apenas neste servidor. Para renovar, rode de novo e
reinstale ca.crt nos aparelhos.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID  # noqa: E402

from app.config import get_settings  # noqa: E402

CA_FILENAME = "ca.crt"


def _nome(cn: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Visao Casa"),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )


def gerar(destino: Path, ips: list[str], nomes: list[str], dias: int) -> tuple[Path, Path, Path]:
    destino.mkdir(parents=True, exist_ok=True)
    agora = dt.datetime.now(dt.timezone.utc)
    inicio = agora - dt.timedelta(minutes=5)
    fim = agora + dt.timedelta(days=dias)
    ips_obj = [ipaddress.ip_address(i) for i in ips]

    # CA de uso único: a chave só existe em memória neste processo.
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca_nome = _nome(f"Visao Casa - CA local ({agora:%Y-%m-%d})")
    permitidos = [x509.DNSName(n) for n in nomes] + [
        x509.IPAddress(ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}")) for ip in ips_obj
    ]
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_nome)
        .issuer_name(ca_nome)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(inicio)
        .not_valid_after(fim)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.NameConstraints(permitted_subtrees=permitidos, excluded_subtrees=None),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA384())
    )

    chave = ec.generate_private_key(ec.SECP384R1())
    san = [x509.DNSName(n) for n in nomes] + [x509.IPAddress(i) for i in ips_obj]
    cert = (
        x509.CertificateBuilder()
        .subject_name(_nome("Visao Casa (rede local)"))
        .issuer_name(ca_nome)
        .public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(inicio)
        .not_valid_after(fim)
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA384())
    )
    del ca_key  # descartada: ninguém mais consegue emitir certificados com esta CA

    cert_path = destino / "cert.pem"
    key_path = destino / "key.pem"
    ca_path = destino / CA_FILENAME
    # cadeia completa: servidor + CA
    cert_path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM)
    )
    key_path.write_bytes(
        chave.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    if os.name != "nt":
        os.chmod(key_path, 0o600)
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path, ca_path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--ip", action="append", default=[], help="IP do PC na rede (repetível)")
    ap.add_argument("--dias", type=int, default=825, help="validade (iOS aceita até 825 dias)")
    ap.add_argument("--destino", default="", help="pasta de saída (padrão: DATA_DIR/secrets/tls)")
    args = ap.parse_args()

    ips = {"127.0.0.1", *args.ip}
    if not args.ip:
        try:
            ips.add(socket.gethostbyname(socket.gethostname()))
        except OSError:
            pass
    destino = Path(args.destino) if args.destino else get_settings().secrets_dir / "tls"
    nomes = sorted({"localhost", socket.gethostname().lower()})
    cert, key, ca = gerar(destino, sorted(ips), nomes, args.dias)
    print(f"Certificado para: {', '.join(sorted(ips))} e {', '.join(nomes)}")
    print(f"CA para instalar nos aparelhos: {ca} (também em /certificado-ca.crt)")
    print("No .env (e no launch.json, se usar o F5 do VS Code), depois reinicie o sistema:")
    print(f"SSL_CERTFILE={cert}")
    print(f"SSL_KEYFILE={key}")


if __name__ == "__main__":
    main()
