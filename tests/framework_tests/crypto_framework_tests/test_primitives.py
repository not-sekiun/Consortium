import datetime
import ipaddress
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from consortium.framework.crypto import (
    DecryptionError,
    HashAlgorithm,
    InvalidCryptoParameterError,
    SignatureVerificationError,
    TlsCertificateBundle,
    constant_time_compare,
    derive_key_hkdf,
    ed25519_sign,
    ed25519_verify,
    generate_ed25519_keypair,
    generate_rsa_keypair,
    generate_self_signed_tls_certificate,
    generate_signed_tls_certificate,
    generate_symmetric_key,
    generate_x25519_keypair,
    hash_bytes,
    hmac_digest,
    random_bytes,
    rsa_oaep_decrypt,
    rsa_oaep_encrypt,
    verify_hmac,
    x25519_derive_key,
    x25519_exchange,
)


def test_random_and_constant_time_compare():
    assert random_bytes(length=0) == b""
    assert len(random_bytes(length=24)) == 24
    assert len(generate_symmetric_key(length=32)) == 32
    assert constant_time_compare(left=b"same", right=b"same") is True
    assert constant_time_compare(left=b"same", right=b"diff") is False

    with pytest.raises(InvalidCryptoParameterError):
        random_bytes(length=-1)
    with pytest.raises(InvalidCryptoParameterError):
        generate_symmetric_key(length=0)
    with pytest.raises(InvalidCryptoParameterError):
        generate_symmetric_key(length=True)


@pytest.mark.parametrize(
    ("algorithm", "expected_len"),
    [
        (HashAlgorithm.SHA256, 32),
        (HashAlgorithm.SHA384, 48),
        (HashAlgorithm.SHA512, 64),
        (HashAlgorithm.BLAKE2B, 64),
    ],
)
def test_hashing_and_hmac(algorithm, expected_len):
    digest = hash_bytes(data=b"abc", algorithm=algorithm)
    assert len(digest) == expected_len
    if algorithm == HashAlgorithm.SHA256:
        # Standard NIST SHA-256("abc") test vector.
        assert (
            digest.hex()
            == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        )

    key = generate_symmetric_key(length=32)
    mac = hmac_digest(key=key, data=b"message", algorithm=algorithm)
    assert len(mac) == expected_len
    assert verify_hmac(key=key, data=b"message", expected_mac=mac, algorithm=algorithm)
    assert not verify_hmac(
        key=key,
        data=b"tampered",
        expected_mac=mac,
        algorithm=algorithm,
    )


def test_hmac_and_hkdf_validation():
    with pytest.raises(InvalidCryptoParameterError):
        hmac_digest(key=b"", data=b"msg")

    ikm = generate_symmetric_key(length=32)
    k1 = derive_key_hkdf(input_key_material=ikm, length=32, salt=b"s1", info=b"a")
    k2 = derive_key_hkdf(input_key_material=ikm, length=32, salt=b"s1", info=b"a")
    k3 = derive_key_hkdf(input_key_material=ikm, length=32, salt=b"s1", info=b"b")
    assert len(k1) == 32
    assert k1 == k2
    assert k1 != k3

    with pytest.raises(InvalidCryptoParameterError):
        derive_key_hkdf(input_key_material=b"", length=32)
    with pytest.raises(InvalidCryptoParameterError):
        derive_key_hkdf(input_key_material=ikm, length=0)
    # Exceeds HKDF-SHA256 maximum output length (255 * 32 = 8160).
    with pytest.raises(InvalidCryptoParameterError):
        derive_key_hkdf(input_key_material=ikm, length=9000)


def test_x25519_key_exchange_and_derivation():
    alice = generate_x25519_keypair()
    bob = generate_x25519_keypair()
    assert len(alice.private_key) == 32
    assert len(alice.public_key) == 32
    assert "redacted" in repr(alice)

    alice_shared = x25519_exchange(
        private_key=alice.private_key,
        peer_public_key=bob.public_key,
    )
    bob_shared = x25519_exchange(
        private_key=bob.private_key,
        peer_public_key=alice.public_key,
    )
    assert alice_shared == bob_shared
    assert len(alice_shared) == 32

    alice_key = x25519_derive_key(
        private_key=alice.private_key,
        peer_public_key=bob.public_key,
        length=32,
        salt=b"handshake",
        info=b"c2-session",
    )
    bob_key = x25519_derive_key(
        private_key=bob.private_key,
        peer_public_key=alice.public_key,
        length=32,
        salt=b"handshake",
        info=b"c2-session",
    )
    assert alice_key == bob_key

    # Low-order all-zero public key is rejected.
    with pytest.raises(InvalidCryptoParameterError):
        x25519_exchange(private_key=alice.private_key, peer_public_key=b"\x00" * 32)
    with pytest.raises(InvalidCryptoParameterError):
        x25519_exchange(private_key=b"short", peer_public_key=bob.public_key)


def test_ed25519_sign_and_verify():
    kp = generate_ed25519_keypair()
    other = generate_ed25519_keypair()
    assert len(kp.private_key) == 32
    assert len(kp.public_key) == 32

    sig = ed25519_sign(private_key=kp.private_key, data=b"stage-1-bytes")
    assert len(sig) == 64
    ed25519_verify(public_key=kp.public_key, data=b"stage-1-bytes", signature=sig)

    with pytest.raises(SignatureVerificationError):
        ed25519_verify(public_key=kp.public_key, data=b"tampered", signature=sig)
    with pytest.raises(SignatureVerificationError):
        ed25519_verify(
            public_key=other.public_key, data=b"stage-1-bytes", signature=sig
        )
    with pytest.raises(SignatureVerificationError):
        ed25519_verify(
            public_key=kp.public_key,
            data=b"stage-1-bytes",
            signature=bytes([sig[0] ^ 0xFF]) + sig[1:],
        )
    with pytest.raises(InvalidCryptoParameterError):
        ed25519_sign(private_key=b"bad", data=b"msg")
    with pytest.raises(InvalidCryptoParameterError):
        ed25519_verify(public_key=b"bad", data=b"msg", signature=sig)


def test_rsa_oaep_encrypt_and_decrypt():
    kp = generate_rsa_keypair(key_size=2048)
    other = generate_rsa_keypair(key_size=2048)
    assert b"BEGIN PRIVATE KEY" in kp.private_key
    assert b"BEGIN PUBLIC KEY" in kp.public_key
    assert "BEGIN PRIVATE KEY" not in repr(kp)

    session_key = generate_symmetric_key(length=32)
    ciphertext = rsa_oaep_encrypt(public_key_pem=kp.public_key, plaintext=session_key)
    assert (
        rsa_oaep_decrypt(private_key_pem=kp.private_key, ciphertext=ciphertext)
        == session_key
    )

    with pytest.raises(DecryptionError):
        rsa_oaep_decrypt(private_key_pem=other.private_key, ciphertext=ciphertext)
    with pytest.raises(DecryptionError):
        rsa_oaep_decrypt(private_key_pem=kp.private_key, ciphertext=b"\x00" * 256)
    with pytest.raises(InvalidCryptoParameterError):
        generate_rsa_keypair(key_size=1024)
    with pytest.raises(InvalidCryptoParameterError):
        rsa_oaep_encrypt(public_key_pem=kp.public_key, plaintext=b"x" * 1024)
    with pytest.raises(InvalidCryptoParameterError):
        rsa_oaep_encrypt(public_key_pem=b"not-a-pem", plaintext=b"hi")
    with pytest.raises(InvalidCryptoParameterError):
        rsa_oaep_decrypt(private_key_pem=b"not-a-pem", ciphertext=ciphertext)


def test_self_signed_tls_certificate_ecdsa_and_rsa():
    bundle = generate_self_signed_tls_certificate(
        common_name="c2.example.test",
        san_dns_names=["c2.example.test", "cdn.example.test"],
        san_ip_addresses=["127.0.0.1", "::1"],
        validity_days=30,
        key_type="ecdsa",
    )
    assert "BEGIN PRIVATE KEY" not in repr(bundle)

    cert = x509.load_pem_x509_certificate(bundle.certificate_pem)
    assert isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == (
        "c2.example.test"
    )
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == [
        "c2.example.test",
        "cdn.example.test",
    ]
    assert san.get_values_for_type(x509.IPAddress) == [
        ipaddress.ip_address("127.0.0.1"),
        ipaddress.ip_address("::1"),
    ]
    cert.verify_directly_issued_by(cert)

    # IP common_name automatically populates IP SAN when no SANs are given.
    ip_bundle = generate_self_signed_tls_certificate(
        common_name="10.0.0.5",
        key_type="rsa",
        rsa_key_size=2048,
    )
    ip_cert = x509.load_pem_x509_certificate(ip_bundle.certificate_pem)
    assert isinstance(ip_cert.public_key(), rsa.RSAPublicKey)
    ip_san = ip_cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    assert ip_san.get_values_for_type(x509.IPAddress) == [
        ipaddress.ip_address("10.0.0.5")
    ]


def test_ca_signed_tls_certificate_and_validation_errors():
    ca = generate_self_signed_tls_certificate(
        common_name="Consortium Test CA", is_ca=True
    )
    leaf = generate_signed_tls_certificate(
        common_name="listener.internal",
        ca_certificate_pem=ca.certificate_pem,
        ca_private_key_pem=ca.private_key_pem,
        san_dns_names=["listener.internal"],
    )

    ca_cert = x509.load_pem_x509_certificate(ca.certificate_pem)
    leaf_cert = x509.load_pem_x509_certificate(leaf.certificate_pem)
    assert ca_cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert not leaf_cert.extensions.get_extension_for_class(
        x509.BasicConstraints
    ).value.ca
    leaf_cert.verify_directly_issued_by(ca_cert)

    # Mismatched CA cert and CA private key is rejected.
    other_ca = generate_self_signed_tls_certificate(common_name="Other CA", is_ca=True)
    with pytest.raises(InvalidCryptoParameterError):
        generate_signed_tls_certificate(
            common_name="listener.internal",
            ca_certificate_pem=ca.certificate_pem,
            ca_private_key_pem=other_ca.private_key_pem,
        )

    with pytest.raises(InvalidCryptoParameterError):
        generate_self_signed_tls_certificate(common_name="   ")
    with pytest.raises(InvalidCryptoParameterError):
        generate_self_signed_tls_certificate(common_name="ok", validity_days=0)
    with pytest.raises(InvalidCryptoParameterError):
        generate_self_signed_tls_certificate(
            common_name="ok",
            san_ip_addresses=["not-an-ip"],
        )


def _handshake(server: TlsCertificateBundle, trusted_pem: bytes, tmp_path) -> None:
    (tmp_path / "certificate.pem").write_bytes(server.certificate_pem)
    (tmp_path / "key.pem").write_bytes(server.private_key_pem)
    server_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_context.load_cert_chain(
        certfile=tmp_path / "certificate.pem", keyfile=tmp_path / "key.pem"
    )
    client_context = ssl.create_default_context(cadata=trusted_pem.decode())
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_context.wrap_bio(
        to_client, to_server, server_hostname="listener.internal"
    )
    serving = server_context.wrap_bio(to_server, to_client, server_side=True)
    waiting = [client, serving]
    while waiting:
        for side in list(waiting):
            try:
                side.do_handshake()
            except ssl.SSLWantReadError:
                continue
            waiting.remove(side)


@pytest.mark.parametrize("key_type", ["ecdsa", "rsa"])
def test_default_tls_clients_accept_the_certificates(tmp_path, key_type):
    ca = generate_self_signed_tls_certificate(
        common_name="Consortium Test CA", key_type=key_type, is_ca=True
    )
    leaf = generate_signed_tls_certificate(
        common_name="listener.internal",
        ca_certificate_pem=ca.certificate_pem,
        ca_private_key_pem=ca.private_key_pem,
        key_type=key_type,
    )
    self_signed = generate_self_signed_tls_certificate(
        common_name="listener.internal", key_type=key_type
    )

    _handshake(server=leaf, trusted_pem=ca.certificate_pem, tmp_path=tmp_path)
    _handshake(
        server=self_signed, trusted_pem=self_signed.certificate_pem, tmp_path=tmp_path
    )


def test_a_certificate_that_is_not_a_ca_cannot_sign():
    leaf = generate_self_signed_tls_certificate(common_name="listener.internal")

    with pytest.raises(InvalidCryptoParameterError):
        generate_signed_tls_certificate(
            common_name="other.internal",
            ca_certificate_pem=leaf.certificate_pem,
            ca_private_key_pem=leaf.private_key_pem,
        )


@pytest.mark.parametrize(
    ("key_cert_sign", "starts_in_days", "ends_in_days"),
    [
        pytest.param(False, -1, 1, id="key usage forbids it"),
        pytest.param(True, -2, -1, id="expired"),
        pytest.param(True, 1, 2, id="not valid yet"),
    ],
)
def test_a_ca_that_may_not_sign_now_cannot_sign(
    key_cert_sign: bool, starts_in_days: int, ends_in_days: int
):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Other CA")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + datetime.timedelta(days=starts_in_days))
        .not_valid_after(now + datetime.timedelta(days=ends_in_days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=key_cert_sign,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )

    with pytest.raises(InvalidCryptoParameterError):
        generate_signed_tls_certificate(
            common_name="listener.internal",
            ca_certificate_pem=certificate.public_bytes(serialization.Encoding.PEM),
            ca_private_key_pem=key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ),
        )


def test_a_ca_certificate_has_only_the_alternative_names_it_was_given():
    named = x509.load_pem_x509_certificate(
        generate_self_signed_tls_certificate(
            common_name="Consortium Test CA",
            san_dns_names=["ca.internal"],
            is_ca=True,
        ).certificate_pem
    )
    unnamed = x509.load_pem_x509_certificate(
        generate_self_signed_tls_certificate(
            common_name="Consortium Test CA", is_ca=True
        ).certificate_pem
    )

    san = named.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["ca.internal"]
    with pytest.raises(x509.ExtensionNotFound):
        unnamed.extensions.get_extension_for_class(x509.SubjectAlternativeName)


@pytest.mark.parametrize(
    "parameters",
    [
        {"common_name": "a" * 65},
        {"common_name": "m\u00fcnchen.example"},
        {"common_name": "ok", "san_dns_names": ["caf\u00e9.example"]},
        {"common_name": "ok", "san_dns_names": "listener.internal"},
        {"common_name": "ok", "validity_days": 4_000_000},
        {"common_name": "ok", "validity_days": 10**12},
        {"common_name": "ok", "is_ca": True, "san_ip_addresses": ["not-an-ip"]},
    ],
)
def test_certificate_parameters_x509_cannot_hold_are_refused(parameters):
    with pytest.raises(InvalidCryptoParameterError):
        generate_self_signed_tls_certificate(**parameters)
