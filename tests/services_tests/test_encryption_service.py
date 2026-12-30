import asyncio
import base64
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from consortium.api.models.enums import (
    EncryptionKeyAlgorithm,
    EncryptionKeyKind,
    EventType,
)
from consortium.framework.crypto import (
    PipelineSpecModel,
    generate_rsa_keypair,
    generate_self_signed_tls_certificate,
    generate_signed_tls_certificate,
    generate_symmetric_key,
)
from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    DecryptionError,
    InvalidCryptoParameterError,
    SignatureVerificationError,
)
from consortium.framework.objects.encryption_objects import EncryptionKeySecret
from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.framework.service_exceptions.encryption_service_exceptions import (
    EncryptionDatabaseError,
    EncryptionKeyAlgorithmMismatchError,
    EncryptionKeyInUseError,
    EncryptionKeyNameAlreadyExistsError,
    EncryptionKeyNotFoundError,
    EncryptionProfileNameAlreadyExistsError,
    EncryptionProfileNotFoundError,
    InvalidEncryptionKeyMaterialError,
    InvalidEncryptionKeyNameError,
    InvalidEncryptionMetadataError,
    InvalidEncryptionProfileNameError,
)
from consortium.server.database.encryption_database import EncryptionDatabase
from consortium.server.database.engine import create_session_factory
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.services.encryption_service import EncryptionService
from tests.database_helpers import create_in_memory_test_engine
from tests.services_tests.conftest import RecordingEventsService, flush_background_tasks

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class _Services:
    service: EncryptionService
    events: RecordingEventsService
    database: EncryptionDatabase


@pytest.fixture
async def services() -> AsyncIterator[_Services]:
    engine = await create_in_memory_test_engine()
    try:
        events = RecordingEventsService()
        database = EncryptionDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        service = EncryptionService(events_service=events, encryption_database=database)
        yield _Services(service=service, events=events, database=database)
    finally:
        await engine.dispose()


# --- key creation and import ---------------------------------------------------


async def test_create_symmetric_key_generates_material_of_the_right_size(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    assert key.kind == EncryptionKeyKind.SYMMETRIC
    secret = await services.service.get_key_secret(key_id=key.key_id)
    assert len(secret.secret_bytes) == 32


@pytest.mark.parametrize(
    ("algorithm", "expected_default"),
    [
        (EncryptionKeyAlgorithm.HMAC_SHA256, 32),
        (EncryptionKeyAlgorithm.XOR, 32),
    ],
)
async def test_create_variable_length_symmetric_key_defaults(
    services: _Services, algorithm: EncryptionKeyAlgorithm, expected_default: int
):
    key = await services.service.create_symmetric_key(name="v", algorithm=algorithm)

    secret = await services.service.get_key_secret(key_id=key.key_id)
    assert len(secret.secret_bytes) == expected_default


async def test_create_symmetric_key_rejects_mismatched_fixed_length(
    services: _Services,
):
    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.create_symmetric_key(
            name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM, length=16
        )


async def test_create_symmetric_key_rejects_asymmetric_algorithm(
    services: _Services,
):
    with pytest.raises(EncryptionKeyAlgorithmMismatchError):
        await services.service.create_symmetric_key(
            name="x", algorithm=EncryptionKeyAlgorithm.X25519
        )


async def test_import_symmetric_key_validates_length(services: _Services):
    key = await services.service.import_symmetric_key(
        name="aes",
        algorithm=EncryptionKeyAlgorithm.AES_128_GCM,
        secret_bytes=generate_symmetric_key(length=16),
    )
    assert key.algorithm == EncryptionKeyAlgorithm.AES_128_GCM

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_symmetric_key(
            name="bad",
            algorithm=EncryptionKeyAlgorithm.AES_128_GCM,
            secret_bytes=b"too-short",
        )


@pytest.mark.parametrize(
    "algorithm",
    [
        EncryptionKeyAlgorithm.X25519,
        EncryptionKeyAlgorithm.ED25519,
        EncryptionKeyAlgorithm.RSA_2048,
    ],
)
async def test_create_keypair_stores_public_material(
    services: _Services, algorithm: EncryptionKeyAlgorithm
):
    key = await services.service.create_keypair(name="kp", algorithm=algorithm)

    assert key.kind == EncryptionKeyKind.ASYMMETRIC
    assert key.public_material is not None


async def test_import_keypair_rejects_mismatched_public_key(services: _Services):
    first = generate_rsa_keypair(key_size=2048)
    other = generate_rsa_keypair(key_size=2048)

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_keypair(
            name="rsa",
            algorithm=EncryptionKeyAlgorithm.RSA_2048,
            private_key=first.private_key,
            public_key=other.public_key,
        )


async def test_import_keypair_rejects_wrong_modulus_size(services: _Services):
    keypair = generate_rsa_keypair(key_size=2048)

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_keypair(
            name="rsa",
            algorithm=EncryptionKeyAlgorithm.RSA_4096,
            private_key=keypair.private_key,
        )


async def test_create_self_signed_and_ca_signed_certificates(services: _Services):
    ca = await services.service.create_tls_certificate(
        name="ca", common_name="Test CA", is_ca=True
    )
    assert ca.certificate_info is not None and ca.certificate_info.is_ca

    leaf = await services.service.create_tls_certificate(
        name="leaf",
        common_name="host.example",
        san_dns_names=("host.example",),
        issuer_key_id=ca.key_id,
    )
    assert leaf.issuer_key_id == ca.key_id
    assert leaf.certificate_info is not None
    assert "host.example" in leaf.certificate_info.san_dns_names


async def test_create_ca_signed_certificate_cannot_itself_be_a_ca(
    services: _Services,
):
    ca = await services.service.create_tls_certificate(
        name="ca", common_name="Test CA", is_ca=True
    )

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.create_tls_certificate(
            name="leaf",
            common_name="host",
            is_ca=True,
            issuer_key_id=ca.key_id,
        )


async def test_create_certificate_rejects_a_non_ca_issuer(services: _Services):
    leaf = await services.service.create_tls_certificate(
        name="leaf", common_name="host.example"
    )

    with pytest.raises(EncryptionKeyAlgorithmMismatchError):
        await services.service.create_tls_certificate(
            name="child",
            common_name="child.example",
            issuer_key_id=leaf.key_id,
        )


async def test_import_tls_certificate_rejects_mismatched_key(services: _Services):
    bundle = generate_self_signed_tls_certificate(common_name="host.example")
    other = generate_self_signed_tls_certificate(common_name="other.example")

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_tls_certificate(
            name="cert",
            certificate_pem=bundle.certificate_pem,
            private_key_pem=other.private_key_pem,
        )


@pytest.mark.parametrize("name", ["", " padded", "a" * 129, "half\ud800", "c1\x85name"])
async def test_invalid_key_names_are_rejected(services: _Services, name: str):
    with pytest.raises(InvalidEncryptionKeyNameError):
        await services.service.create_symmetric_key(
            name=name, algorithm=EncryptionKeyAlgorithm.AES_256_GCM
        )


async def test_a_uuid_is_not_a_valid_key_name(services: _Services):
    with pytest.raises(InvalidEncryptionKeyNameError):
        await services.service.create_symmetric_key(
            name=str(uuid.uuid4()), algorithm=EncryptionKeyAlgorithm.AES_256_GCM
        )


async def test_finding_an_invalid_name_finds_nothing(services: _Services):
    assert await services.service.find_key_by_name(name="half\ud800") is None
    assert await services.service.find_profile_by_name(name="half\ud800") is None


@pytest.mark.parametrize("parameters", [{"validity_days": 0}, {"common_name": ""}])
async def test_create_certificate_rejects_invalid_parameters(
    services: _Services, parameters: dict
):
    with pytest.raises(InvalidCryptoParameterError):
        await services.service.create_tls_certificate(
            **{"name": "cert", "common_name": "host.example", **parameters}
        )
    assert await services.service.get_all_keys() == []


async def test_import_tls_certificate_rejects_an_unsupported_version(
    services: _Services,
):
    bundle = generate_self_signed_tls_certificate(common_name="host.example")
    der = x509.load_pem_x509_certificate(bundle.certificate_pem).public_bytes(
        serialization.Encoding.DER
    )
    # The version field of an X.509 v3 certificate, rewritten to v2.
    v2_der = der.replace(bytes.fromhex("a003020102"), bytes.fromhex("a003020101"), 1)
    v2_pem = (
        b"-----BEGIN CERTIFICATE-----\n"
        + base64.encodebytes(v2_der)
        + b"-----END CERTIFICATE-----\n"
    )

    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_tls_certificate(
            name="cert", certificate_pem=v2_pem, private_key_pem=bundle.private_key_pem
        )


async def test_import_tls_certificate_keeps_the_whole_chain(services: _Services):
    ca = generate_self_signed_tls_certificate(common_name="Test CA", is_ca=True)
    leaf = generate_signed_tls_certificate(
        common_name="host.example",
        ca_certificate_pem=ca.certificate_pem,
        ca_private_key_pem=ca.private_key_pem,
    )
    chain = leaf.certificate_pem + ca.certificate_pem

    key = await services.service.import_tls_certificate(
        name="cert", certificate_pem=chain, private_key_pem=leaf.private_key_pem
    )

    assert key.public_material == chain
    assert key.certificate_info is not None
    assert key.certificate_info.subject == "CN=host.example"


def _to_traditional_pem(private_key_pem: bytes) -> bytes:
    return serialization.load_pem_private_key(
        private_key_pem, password=None
    ).private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )


async def test_imported_private_keys_are_stored_as_pkcs8(services: _Services):
    keypair = generate_rsa_keypair(key_size=2048)
    bundle = generate_self_signed_tls_certificate(common_name="host.example")

    rsa_key = await services.service.import_keypair(
        name="rsa",
        algorithm=EncryptionKeyAlgorithm.RSA_2048,
        private_key=_to_traditional_pem(keypair.private_key),
    )
    certificate = await services.service.import_tls_certificate(
        name="cert",
        certificate_pem=bundle.certificate_pem,
        private_key_pem=_to_traditional_pem(bundle.private_key_pem),
    )

    rsa_secret = await services.service.get_key_secret(key_id=rsa_key.key_id)
    assert rsa_secret.secret_bytes == keypair.private_key
    tls_secret = await services.service.get_key_secret(key_id=certificate.key_id)
    assert tls_secret.secret_bytes == bundle.private_key_pem


# --- secret separation ---------------------------------------------------------


@pytest.mark.parametrize("key_first", [True, False])
async def test_a_private_key_beside_the_certificate_is_never_made_public(
    services: _Services, key_first: bool
):
    bundle = generate_self_signed_tls_certificate(common_name="host.example")
    parts = [bundle.certificate_pem, bundle.private_key_pem]
    combined = b"".join(reversed(parts) if key_first else parts)

    key = await services.service.import_tls_certificate(
        name="cert", certificate_pem=combined, private_key_pem=combined
    )

    assert key.public_material == bundle.certificate_pem
    secret = await services.service.get_key_secret(key_id=key.key_id)
    assert secret.secret_bytes == bundle.private_key_pem
    await flush_background_tasks()
    created = services.events.events_of_type(EventType.ENCRYPTION_KEY_CREATED)
    assert [event.data for event in created] == [{"key": key.to_json()}]


async def test_key_metadata_and_events_never_carry_secret_bytes(services: _Services):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    secret = await services.service.get_key_secret(key_id=key.key_id)

    assert "secret" not in str(key.to_json()).lower()
    # The secret's own repr redacts the key material.
    assert "redacted" in repr(secret)
    assert secret.secret_bytes.hex() not in repr(secret)

    await flush_background_tasks()
    created = services.events.events_of_type(EventType.ENCRYPTION_KEY_CREATED)
    assert len(created) == 1
    assert secret.secret_bytes.hex() not in str(created[0].data)


# --- reads, update, delete -----------------------------------------------------


async def test_get_key_and_profile_raise_when_absent(services: _Services):
    with pytest.raises(EncryptionKeyNotFoundError):
        await services.service.get_key(key_id=uuid.uuid4())
    with pytest.raises(EncryptionKeyNotFoundError):
        await services.service.get_key_by_name(name="absent")
    with pytest.raises(EncryptionProfileNotFoundError):
        await services.service.get_profile(profile_id=uuid.uuid4())
    assert await services.service.find_key(key_id=uuid.uuid4()) is None
    assert await services.service.find_profile(profile_id="not-a-uuid") is None


async def test_lists_take_ids_as_text_and_leave_out_the_invalid_ones(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    await services.service.create_symmetric_key(
        name="other", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="prof", spec=PipelineSpecModel.model_validate({"steps": [{"type": "hex"}]})
    )

    assert await services.service.get_all_keys(
        ids=[str(key.key_id).upper(), "not-a-uuid", uuid.uuid4()]
    ) == [key]
    assert await services.service.get_all_profiles(
        ids=[str(profile.profile_id), "not-a-uuid"]
    ) == [profile]
    assert await services.service.get_all_profiles(ids=["not-a-uuid"]) == []


@pytest.mark.parametrize("page", [{"limit": 0}, {"offset": -1}])
async def test_lists_refuse_an_invalid_page(services: _Services, page):
    with pytest.raises(InvalidPageError):
        await services.service.get_all_keys(**page)
    with pytest.raises(InvalidPageError):
        await services.service.get_all_profiles(**page)


def _nested(levels: int) -> dict:
    data = {}
    for _ in range(levels - 1):
        data = {"a": data}
    return data


@pytest.mark.parametrize(
    ("description", "data"),
    [
        ("half\ud800", {}),
        ("nul\x00", {}),
        ("", {"note": "half\ud800"}),
        ("", {"note": float("nan")}),
        ("", {"note": object()}),
        ("", _nested(levels=65)),
    ],
)
async def test_metadata_that_cannot_be_stored_is_refused(
    services: _Services, description: str, data
):
    spec = PipelineSpecModel.model_validate({"steps": [{"type": "hex"}]})
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(name="prof", spec=spec)

    with pytest.raises(InvalidEncryptionMetadataError):
        await services.service.create_symmetric_key(
            name="new",
            algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
            description=description,
            key_data=data,
        )
    with pytest.raises(InvalidEncryptionMetadataError):
        await services.service.update_key(
            key_id=key.key_id, description=description, key_data=data
        )
    with pytest.raises(InvalidEncryptionMetadataError):
        await services.service.create_profile(
            name="new", spec=spec, description=description, profile_data=data
        )
    with pytest.raises(InvalidEncryptionMetadataError):
        await services.service.update_profile(
            profile_id=profile.profile_id, description=description, profile_data=data
        )

    assert await services.service.get_all_keys() == [key]
    assert await services.service.get_all_profiles() == [profile]


async def test_the_deepest_metadata_that_is_accepted_fits_in_an_event(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="aes",
        algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
        key_data=_nested(levels=64),
    )

    await flush_background_tasks()
    created = services.events.events_of_type(EventType.ENCRYPTION_KEY_CREATED)
    assert [event.data for event in created] == [{"key": key.to_json()}]


async def test_update_key_rejects_a_duplicate_name(services: _Services):
    await services.service.create_symmetric_key(
        name="taken", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    other = await services.service.create_symmetric_key(
        name="other", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    with pytest.raises(EncryptionKeyNameAlreadyExistsError):
        await services.service.update_key(key_id=other.key_id, name="taken")


async def test_delete_key_raises_when_absent(services: _Services):
    with pytest.raises(EncryptionKeyNotFoundError):
        await services.service.delete_key(key_id=uuid.uuid4())


async def test_delete_key_in_use_is_refused(services: _Services):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {"steps": [{"type": "aes_gcm", "key_ref": "aes"}]}
        ),
    )

    with pytest.raises(EncryptionKeyInUseError):
        await services.service.delete_key(key_id=key.key_id)


# --- profiles ------------------------------------------------------------------


async def test_create_profile_normalizes_key_references_by_id_and_name(
    services: _Services,
):
    by_name = await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    by_id = await services.service.create_symmetric_key(
        name="chacha", algorithm=EncryptionKeyAlgorithm.CHACHA20_POLY1305
    )

    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {
                "steps": [
                    {"type": "aes_gcm", "key_ref": "gcm"},
                    {"type": "chacha20_poly1305", "key_ref": str(by_id.key_id)},
                ]
            }
        ),
    )

    assert profile.spec.steps[0].key_ref == str(by_name.key_id)
    assert profile.spec.steps[1].key_ref == str(by_id.key_id)
    assert profile.key_ids == tuple(sorted((by_name.key_id, by_id.key_id)))


async def test_create_profile_rejects_a_duplicate_name(services: _Services):
    await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    spec = PipelineSpecModel.model_validate(
        {"steps": [{"type": "aes_gcm", "key_ref": "gcm"}]}
    )
    await services.service.create_profile(name="prof", spec=spec)

    with pytest.raises(EncryptionProfileNameAlreadyExistsError):
        await services.service.create_profile(name="prof", spec=spec)


async def test_create_profile_rejects_a_missing_key(services: _Services):
    with pytest.raises(EncryptionKeyNotFoundError):
        await services.service.create_profile(
            name="prof",
            spec=PipelineSpecModel.model_validate(
                {"steps": [{"type": "aes_gcm", "key_ref": "absent"}]}
            ),
        )


async def test_create_profile_rejects_an_algorithm_mismatch(services: _Services):
    await services.service.create_symmetric_key(
        name="chacha", algorithm=EncryptionKeyAlgorithm.CHACHA20_POLY1305
    )

    with pytest.raises(EncryptionKeyAlgorithmMismatchError):
        await services.service.create_profile(
            name="prof",
            spec=PipelineSpecModel.model_validate(
                {"steps": [{"type": "aes_gcm", "key_ref": "chacha"}]}
            ),
        )


async def test_invalid_profile_name_is_rejected(services: _Services):
    with pytest.raises(InvalidEncryptionProfileNameError):
        await services.service.create_profile(
            name=" bad",
            spec=PipelineSpecModel.model_validate({"steps": []}),
        )


async def test_renaming_a_key_does_not_break_a_profile(services: _Services):
    key = await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {"steps": [{"type": "aes_gcm", "key_ref": "gcm"}]}
        ),
    )

    await services.service.update_key(key_id=key.key_id, name="renamed")

    pipeline = await services.service.resolve_pipeline(profile_id=profile.profile_id)
    packed = pipeline.pack(data=b"payload")
    assert pipeline.unpack(data=packed) == b"payload"


async def test_update_profile_rotates_the_referenced_key(services: _Services):
    old = await services.service.create_symmetric_key(
        name="old", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    new = await services.service.create_symmetric_key(
        name="new", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {"steps": [{"type": "aes_gcm", "key_ref": "old"}]}
        ),
    )

    await services.service.update_profile(
        profile_id=profile.profile_id,
        spec=PipelineSpecModel.model_validate(
            {"steps": [{"type": "aes_gcm", "key_ref": "new"}]}
        ),
    )

    # The rotated-out key is now free; the rotated-in key is referenced.
    await services.service.delete_key(key_id=old.key_id)
    with pytest.raises(EncryptionKeyInUseError):
        await services.service.delete_key(key_id=new.key_id)


# --- core operations -----------------------------------------------------------


async def test_aead_encrypt_decrypt_round_trip_binds_associated_data(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    ciphertext = await services.service.encrypt(
        key_id=key.key_id, plaintext=b"secret", aad=b"context"
    )
    assert (
        await services.service.decrypt(
            key_id=key.key_id, ciphertext=ciphertext, aad=b"context"
        )
        == b"secret"
    )
    with pytest.raises(DecryptionError):
        await services.service.decrypt(
            key_id=key.key_id, ciphertext=ciphertext, aad=b"wrong"
        )


async def test_rsa_encrypt_decrypt_round_trip(services: _Services):
    key = await services.service.create_keypair(
        name="rsa", algorithm=EncryptionKeyAlgorithm.RSA_2048
    )

    ciphertext = await services.service.encrypt(key_id=key.key_id, plaintext=b"hello")
    assert (
        await services.service.decrypt(key_id=key.key_id, ciphertext=ciphertext)
        == b"hello"
    )


@pytest.mark.parametrize(
    "algorithm",
    [EncryptionKeyAlgorithm.XOR, EncryptionKeyAlgorithm.RSA_2048],
)
async def test_encrypt_rejects_associated_data_on_non_aead_keys(
    services: _Services, algorithm: EncryptionKeyAlgorithm
):
    if algorithm == EncryptionKeyAlgorithm.XOR:
        key = await services.service.create_symmetric_key(name="k", algorithm=algorithm)
    else:
        key = await services.service.create_keypair(name="k", algorithm=algorithm)

    with pytest.raises(InvalidCryptoParameterError):
        await services.service.encrypt(
            key_id=key.key_id, plaintext=b"data", aad=b"nope"
        )


async def test_encrypt_rejects_algorithms_without_an_encrypt_operation(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="cbc", algorithm=EncryptionKeyAlgorithm.AES_256_CBC
    )

    with pytest.raises(EncryptionKeyAlgorithmMismatchError):
        await services.service.encrypt(key_id=key.key_id, plaintext=b"data")


async def test_sign_and_verify_with_ed25519(services: _Services):
    key = await services.service.create_keypair(
        name="sig", algorithm=EncryptionKeyAlgorithm.ED25519
    )

    signature = await services.service.sign(key_id=key.key_id, data=b"message")
    await services.service.verify(
        key_id=key.key_id, data=b"message", signature=signature
    )
    with pytest.raises(SignatureVerificationError):
        await services.service.verify(
            key_id=key.key_id, data=b"tampered", signature=signature
        )


async def test_sign_rejects_a_non_signing_key(services: _Services):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    with pytest.raises(EncryptionKeyAlgorithmMismatchError):
        await services.service.sign(key_id=key.key_id, data=b"message")


async def test_derive_session_key_agrees_between_two_parties(services: _Services):
    alice = await services.service.create_keypair(
        name="alice", algorithm=EncryptionKeyAlgorithm.X25519
    )
    bob = await services.service.create_keypair(
        name="bob", algorithm=EncryptionKeyAlgorithm.X25519
    )

    alice_secret = await services.service.derive_session_key(
        key_id=alice.key_id, peer_public_key=bob.public_material
    )
    bob_secret = await services.service.derive_session_key(
        key_id=bob.key_id, peer_public_key=alice.public_material
    )
    assert alice_secret == bob_secret


async def test_pack_and_unpack_through_a_named_profile(services: _Services):
    await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {
                "steps": [
                    {"type": "aes_gcm", "key_ref": "gcm"},
                    {"type": "base64"},
                ]
            }
        ),
    )

    packed = await services.service.pack(profile_id=profile.profile_id, data=b"wire")
    assert (
        await services.service.unpack(profile_id=profile.profile_id, data=packed)
        == b"wire"
    )


# --- events and error conversion ----------------------------------------------


async def test_profile_lifecycle_emits_metadata_events(services: _Services):
    await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate(
            {"steps": [{"type": "aes_gcm", "key_ref": "gcm"}]}
        ),
    )
    await services.service.delete_profile(profile_id=profile.profile_id)

    await flush_background_tasks()
    assert (
        len(services.events.events_of_type(EventType.ENCRYPTION_PROFILE_CREATED)) == 1
    )
    assert (
        len(services.events.events_of_type(EventType.ENCRYPTION_PROFILE_DELETED)) == 1
    )


async def test_database_failures_are_converted_to_the_service_error(
    services: _Services, monkeypatch: pytest.MonkeyPatch
):
    async def _fail(*_args, **_kwargs):
        raise BaseDatabaseError(message="db offline")

    monkeypatch.setattr(services.database, "find_key", _fail)

    with pytest.raises(EncryptionDatabaseError) as exc_info:
        await services.service.get_key(key_id=uuid.uuid4())
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)


async def test_get_key_secret_returns_a_redacting_bundle(services: _Services):
    key = await services.service.create_keypair(
        name="rsa", algorithm=EncryptionKeyAlgorithm.RSA_2048
    )

    secret = await services.service.get_key_secret(key_id=key.key_id)
    assert isinstance(secret, EncryptionKeySecret)
    assert secret.public_material == key.public_material


async def test_update_key_with_identical_values_is_a_no_op(services: _Services):
    key = await services.service.create_symmetric_key(
        name="aes", description="d", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    updated = await services.service.update_key(
        key_id=key.key_id, name="aes", description="d"
    )

    assert updated.datetime_updated == key.datetime_updated
    await flush_background_tasks()
    assert services.events.events_of_type(EventType.ENCRYPTION_KEY_UPDATED) == []


async def test_update_key_emits_only_when_a_value_changes(services: _Services):
    key = await services.service.create_symmetric_key(
        name="aes", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    updated = await services.service.update_key(key_id=key.key_id, name="renamed")

    assert updated.name == "renamed"
    assert updated.datetime_updated >= key.datetime_updated
    await flush_background_tasks()
    assert len(services.events.events_of_type(EventType.ENCRYPTION_KEY_UPDATED)) == 1


async def test_update_profile_with_identical_values_is_a_no_op(services: _Services):
    await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    spec = PipelineSpecModel.model_validate(
        {"steps": [{"type": "aes_gcm", "key_ref": "gcm"}]}
    )
    profile = await services.service.create_profile(name="prof", spec=spec)

    updated = await services.service.update_profile(
        profile_id=profile.profile_id, name="prof", spec=spec
    )

    assert updated.datetime_updated == profile.datetime_updated
    await flush_background_tasks()
    assert services.events.events_of_type(EventType.ENCRYPTION_PROFILE_UPDATED) == []


async def test_changing_a_number_to_a_boolean_in_the_metadata_is_a_change(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="aes",
        algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
        key_data={"enabled": 1},
    )
    profile = await services.service.create_profile(
        name="prof",
        spec=PipelineSpecModel.model_validate({"steps": [{"type": "hex"}]}),
        profile_data={"enabled": 1},
    )

    await services.service.update_key(key_id=key.key_id, key_data={"enabled": True})
    await services.service.update_profile(
        profile_id=profile.profile_id, profile_data={"enabled": True}
    )

    # Python considers `True` and `1` equal, so compare identity.
    key = await services.service.get_key(key_id=key.key_id)
    assert key.key_data["enabled"] is True
    profile = await services.service.get_profile(profile_id=profile.profile_id)
    assert profile.profile_data["enabled"] is True


async def test_concurrent_updates_never_mix_what_each_caller_asked_for(
    services: _Services,
):
    key = await services.service.create_symmetric_key(
        name="first", description="old", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="first",
        description="old",
        spec=PipelineSpecModel.model_validate({"steps": [{"type": "hex"}]}),
    )
    requests = [("first", "new"), ("second", "old")]

    await asyncio.gather(
        *(
            services.service.update_key(
                key_id=key.key_id, name=name, description=description
            )
            for name, description in requests
        ),
        *(
            services.service.update_profile(
                profile_id=profile.profile_id, name=name, description=description
            )
            for name, description in requests
        ),
    )

    key = await services.service.get_key(key_id=key.key_id)
    assert (key.name, key.description) in requests
    profile = await services.service.get_profile(profile_id=profile.profile_id)
    assert (profile.name, profile.description) in requests


async def test_delete_events_describe_what_was_deleted(services: _Services):
    key = await services.service.create_symmetric_key(
        name="first", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )
    profile = await services.service.create_profile(
        name="first",
        spec=PipelineSpecModel.model_validate({"steps": [{"type": "hex"}]}),
    )

    renamed_key, _, renamed_profile, _ = await asyncio.gather(
        services.service.update_key(key_id=key.key_id, name="renamed"),
        services.service.delete_key(key_id=key.key_id),
        services.service.update_profile(profile_id=profile.profile_id, name="renamed"),
        services.service.delete_profile(profile_id=profile.profile_id),
        return_exceptions=True,
    )
    # Either call can come first. A rename that comes second finds nothing.
    if not isinstance(renamed_key, EncryptionKeyNotFoundError):
        key = renamed_key
    if not isinstance(renamed_profile, EncryptionProfileNotFoundError):
        profile = renamed_profile

    await flush_background_tasks()
    [key_deleted] = services.events.events_of_type(EventType.ENCRYPTION_KEY_DELETED)
    assert key_deleted.data == {"key": key.to_json()}
    [profile_deleted] = services.events.events_of_type(
        EventType.ENCRYPTION_PROFILE_DELETED
    )
    assert profile_deleted.data == {"profile": profile.to_json()}


async def test_import_keypair_accepts_a_matching_public_key_with_crlf(
    services: _Services,
):
    keypair = generate_rsa_keypair(key_size=2048)

    key = await services.service.import_keypair(
        name="rsa",
        algorithm=EncryptionKeyAlgorithm.RSA_2048,
        private_key=keypair.private_key,
        public_key=keypair.public_key.replace(b"\n", b"\r\n"),
    )

    assert key.kind == EncryptionKeyKind.ASYMMETRIC


async def test_import_tls_certificate_rejects_malformed_pem(services: _Services):
    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_tls_certificate(
            name="cert",
            certificate_pem=b"not a certificate",
            private_key_pem=b"not a key",
        )


async def test_errors_about_malformed_pem_do_not_repeat_it(services: _Services):
    bundle = generate_self_signed_tls_certificate(common_name="host.example")
    malformed = bundle.private_key_pem.replace(b"END PRIVATE", b"END MARKER")

    for certificate_pem in (bundle.certificate_pem, malformed):
        with pytest.raises(InvalidEncryptionKeyMaterialError) as exc_info:
            await services.service.import_tls_certificate(
                name="cert", certificate_pem=certificate_pem, private_key_pem=malformed
            )
        assert "MARKER" not in str(exc_info.value)


async def test_import_keypair_rejects_malformed_pem(services: _Services):
    with pytest.raises(InvalidEncryptionKeyMaterialError):
        await services.service.import_keypair(
            name="rsa",
            algorithm=EncryptionKeyAlgorithm.RSA_2048,
            private_key=b"not a private key",
        )


async def test_profile_write_database_failure_is_converted_with_its_cause(
    services: _Services, monkeypatch: pytest.MonkeyPatch
):
    await services.service.create_symmetric_key(
        name="gcm", algorithm=EncryptionKeyAlgorithm.AES_256_GCM
    )

    async def _fail(*_args, **_kwargs):
        raise BaseDatabaseError(message="db offline")

    monkeypatch.setattr(services.database, "create_profile", _fail)

    with pytest.raises(EncryptionDatabaseError) as exc_info:
        await services.service.create_profile(
            name="prof",
            spec=PipelineSpecModel.model_validate(
                {"steps": [{"type": "aes_gcm", "key_ref": "gcm"}]}
            ),
        )
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)
