import io
import tarfile
import uuid
import zipfile
from unittest.mock import AsyncMock

import pytest

from consortium.api.models.repository_models import AssetModel
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from tests.api_tests.conftest import login_as
from tests.api_tests.utils import validate_response
from tests.archive_helpers import zip_bytes

pytestmark = pytest.mark.anyio


async def test_upload_asset_requires_admin_or_operator(spectator_client):
    """POST /api/assets returns 403 for spectators."""
    validate_response(
        test_response=await spectator_client.post(
            "/api/assets",
            files={"file": ("test.txt", io.BytesIO(b"test"), "text/plain")},
        ),
        expected_error_code="FORBIDDEN_ERROR",
        expected_status_code=403,
    )


async def test_upload_file_asset_returns_200_and_preserves_filename(admin_client):
    response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false"},
        files={"file": ("report.tar.gz", io.BytesIO(b"hello world"), "text/plain")},
    )
    validate_response(
        test_response=response,
        expected_model=AssetModel,
        expected_status_code=201,
    )
    body = response.json()
    assert body["name"] == "report.tar.gz"
    await admin_client.delete(f"/api/assets/{body['resource_id']}")


async def test_download_file_asset_is_served_under_its_name(admin_client):
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false"},
        files={"file": ("report.txt", io.BytesIO(b"hello world"), "text/plain")},
    )
    asset_id = upload_response.json()["resource_id"]

    response = await admin_client.get(f"/api/assets/{asset_id}/download")
    assert response.status_code == 200
    assert response.content == b"hello world"
    assert 'filename="report.txt"' in response.headers["content-disposition"]

    await admin_client.delete(f"/api/assets/{asset_id}")


async def test_download_directory_asset_is_served_as_a_named_archive(admin_client):
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "true", "name": "collection.v2"},
        files={
            "file": (
                "collection.zip",
                io.BytesIO(zip_bytes({"inner.txt": b"inner"})),
                "application/zip",
            )
        },
    )
    asset_id = upload_response.json()["resource_id"]

    response = await admin_client.get(f"/api/assets/{asset_id}/download")
    assert response.status_code == 200
    assert 'filename="collection.v2.zip"' in response.headers["content-disposition"]

    await admin_client.delete(f"/api/assets/{asset_id}")


async def test_download_directory_asset_holding_files_dated_before_1980(admin_client):
    # A tar archive can hold any date, and a zip archive only those from 1980 on.
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar_file:
        directory = tarfile.TarInfo("empty")
        directory.type = tarfile.DIRTYPE
        tar_file.addfile(directory)
        file = tarfile.TarInfo("nested/inner.txt")
        file.size = len(b"inner")
        tar_file.addfile(file, io.BytesIO(b"inner"))
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "true"},
        files={"file": ("build.tar.gz", archive.getvalue(), "application/gzip")},
    )
    asset_id = upload_response.json()["resource_id"]

    response = await admin_client.get(f"/api/assets/{asset_id}/download")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as zip_file:
        assert set(zip_file.namelist()) == {"empty/", "nested/", "nested/inner.txt"}
        assert zip_file.read("nested/inner.txt") == b"inner"

    await admin_client.delete(f"/api/assets/{asset_id}")


async def test_download_file_asset_sanitizes_a_name_carrying_path_separators(
    admin_client,
):
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false", "name": "../../escaped.txt"},
        files={"file": ("report.txt", io.BytesIO(b"hello world"), "text/plain")},
    )
    asset_id = upload_response.json()["resource_id"]
    assert upload_response.json()["name"] == "../../escaped.txt"

    response = await admin_client.get(f"/api/assets/{asset_id}/download")
    assert response.status_code == 200
    assert 'filename="escaped.txt"' in response.headers["content-disposition"]

    await admin_client.delete(f"/api/assets/{asset_id}")


async def test_download_file_asset_with_no_usable_name_is_served_under_its_id(
    admin_client,
):
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false", "name": ".."},
        files={"file": ("report.txt", io.BytesIO(b"hello world"), "text/plain")},
    )
    asset_id = upload_response.json()["resource_id"]

    response = await admin_client.get(f"/api/assets/{asset_id}/download")
    assert response.status_code == 200
    assert f'filename="{asset_id}"' in response.headers["content-disposition"]

    await admin_client.delete(f"/api/assets/{asset_id}")


async def test_download_asset_whose_file_is_missing_from_disk_reports_it_as_unsynced(
    admin_client, services
):
    upload_response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false"},
        files={"file": ("report.txt", io.BytesIO(b"hello world"), "text/plain")},
    )
    asset_id = upload_response.json()["resource_id"]
    services.assets.get(resource_id=asset_id).path.unlink()

    validate_response(
        test_response=await admin_client.get(f"/api/assets/{asset_id}/download"),
        expected_error_code="UNSYNCED_REPOSITORY_RESOURCE_ERROR",
        expected_status_code=500,
    )

    await admin_client.delete(f"/api/assets/{asset_id}")


@pytest.mark.parametrize(
    ("filename", "content_type", "expected_error_code"),
    [
        (
            "testfile",
            "application/octet-stream",
            "REPOSITORY_DIRECTORY_ARCHIVE_FILE_FORMAT_NOT_SPECIFIED_ERROR",
        ),
        (
            "testfile.txt",
            "text/plain",
            "REPOSITORY_DIRECTORY_FILE_NOT_ARCHIVE_FILE_ERROR",
        ),
    ],
)
async def test_upload_directory_asset_rejects_non_archive_filenames_with_415(
    admin_client, filename, content_type, expected_error_code
):
    validate_response(
        test_response=await admin_client.post(
            "/api/assets",
            data={"is_directory": "true"},
            files={"file": (filename, io.BytesIO(b"archive content"), content_type)},
        ),
        expected_error_code=expected_error_code,
        expected_status_code=415,
    )


async def test_upload_asset_with_malformed_multipart_returns_400_and_is_documented(
    app, admin_client
):
    responses = app.openapi()["paths"]["/api/assets"]["post"]["responses"]
    assert "400" in responses

    validate_response(
        test_response=await admin_client.post(
            "/api/assets",
            headers={"Content-Type": "multipart/form-data"},
            content=b"not-a-valid-multipart-body",
        ),
        expected_error_code="BAD_REQUEST_ERROR",
        expected_status_code=400,
    )


@pytest.mark.parametrize("extra_file_fields", [(), ("is_directory",)])
async def test_upload_asset_with_an_invalid_form_returns_422(
    admin_client, extra_file_fields
):
    """The rejected form holds a file, which the error body cannot contain."""
    response = await admin_client.post(
        "/api/assets",
        files={
            field: ("test.txt", io.BytesIO(b"file content"), "text/plain")
            for field in ("file", *extra_file_fields)
        },
    )
    validate_response(
        test_response=response,
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        expected_status_code=422,
    )
    (error,) = response.json()["error"]["detail"]["validation_errors"]
    assert error["loc"] == ["body", "is_directory"]
    assert "file content" not in response.text


async def test_upload_asset_whose_file_has_no_filename_returns_422(admin_client):
    response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false"},
        files={"file": (None, b"file content")},
    )
    validate_response(
        test_response=response,
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        expected_status_code=422,
    )
    (error,) = response.json()["error"]["detail"]["validation_errors"]
    assert error["loc"] == ["body", "file"]


def _tar_bytes(mode: str, entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.mark.parametrize(
    ("archive_format", "tar_mode"),
    [
        (".tar.gz", "w:gz"),
        (".tar.bz2", "w:bz2"),
        (".tar.xz", "w:xz"),
    ],
)
async def test_upload_directory_asset_accepts_explicit_compound_archive_formats(
    admin_client, archive_format, tar_mode
):
    payload = _tar_bytes(tar_mode, {"hello.txt": b"from-tar"})
    response = await admin_client.post(
        "/api/assets",
        data={
            "is_directory": "true",
            "name": f"bundle-{tar_mode.split(':')[1]}",
            "directory_archive_file_format": archive_format,
        },
        # Extensionless filename forces the server to rely on directory_archive_file_format.
        files={
            "file": ("archive_blob", io.BytesIO(payload), "application/octet-stream")
        },
    )
    validate_response(
        test_response=response,
        expected_model=AssetModel,
        expected_status_code=201,
    )
    body = response.json()
    assert body["is_directory"] is True
    await admin_client.delete(f"/api/assets/{body['resource_id']}")


async def test_asset_resolves_its_uploader_after_a_rename_and_username_reuse(
    app, admin_client, role_ids
):
    async def create_account(username: str) -> str:
        response = await admin_client.post(
            "/api/user-accounts",
            json={
                "username": username,
                "password": "password",
                "role_id": role_ids["OPERATOR"],
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["user_account_id"]

    async def read_asset() -> AssetModel:
        response = await admin_client.get(f"/api/assets/{resource_id}")
        assert response.status_code == 200, response.text
        return AssetModel.model_validate(response.json())

    username = uuid.uuid4().hex
    uploader_id = await create_account(username=username)
    async with login_as(app, username, "password") as uploader:
        response = await uploader.post(
            "/api/assets",
            data={"is_directory": "false"},
            files={"file": ("test.txt", io.BytesIO(b"test"), "text/plain")},
        )
    assert response.status_code == 201, response.text
    resource_id = response.json()["resource_id"]

    response = await admin_client.patch(
        f"/api/user-accounts/{uploader_id}", json={"username": f"{username}-renamed"}
    )
    assert response.status_code == 200, response.text
    other_id = await create_account(username=username)

    data = (await read_asset()).data
    assert str(data.resolved_user_account.user_account_id) == uploader_id
    assert data.resolved_user_account.username == f"{username}-renamed"
    # What was recorded at upload does not follow the rename.
    assert data.user_account.user_account_id == uploader_id
    assert data.user_account.username == username

    # The account that now holds the username never stands in for a deleted uploader.
    await admin_client.delete(f"/api/user-accounts/{uploader_id}")
    data = (await read_asset()).data
    assert data.resolved_user_account is None
    assert data.user_account.username == username

    await admin_client.delete(f"/api/user-accounts/{other_id}")
    await admin_client.delete(f"/api/assets/{resource_id}")


async def test_listed_assets_match_those_read_one_by_one(admin_client, operator_client):
    # Two uploaders, so that giving an asset the account of another one would show.
    read = []
    for client in (admin_client, operator_client):
        response = await client.post(
            "/api/assets",
            data={"is_directory": "false"},
            files={"file": ("test.txt", io.BytesIO(b"test"), "text/plain")},
        )
        assert response.status_code == 201, response.text
        resource_id = response.json()["resource_id"]
        read.append((await admin_client.get(f"/api/assets/{resource_id}")).json())

    listed = (await admin_client.get("/api/assets")).json()

    assert all(asset in listed for asset in read)
    assert [asset["data"]["resolved_user_account"]["username"] for asset in read] == [
        "admin",
        "operator",
    ]
    for asset in read:
        await admin_client.delete(f"/api/assets/{asset['resource_id']}")


# The database is replaced by one that fails, which no request can provoke.
async def test_listing_assets_hides_a_failure_to_read_their_uploaders(
    admin_client, services, monkeypatch
):
    response = await admin_client.post(
        "/api/assets",
        data={"is_directory": "false"},
        files={"file": ("test.txt", io.BytesIO(b"test"), "text/plain")},
    )
    assert response.status_code == 201, response.text
    with monkeypatch.context() as patch:
        patch.setattr(
            services.user_accounts._user_accounts_database,
            "get_all",
            AsyncMock(
                side_effect=BaseDatabaseError(message="Internal database fault.")
            ),
        )
        listed = await admin_client.get("/api/assets")

    validate_response(
        test_response=listed,
        expected_error_code="INTERNAL_SERVER_ERROR",
        expected_status_code=500,
    )
    assert "Internal database fault" not in listed.text
    await admin_client.delete(f"/api/assets/{response.json()['resource_id']}")
