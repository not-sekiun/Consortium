import base64
import io
import struct
import tarfile
import zipfile
from types import SimpleNamespace

import httpx2
import pytest
from pydantic import SecretStr

from consortium.api.models.enums import UserPermissions
from consortium.extensions.plugins.repository_webui.plugin import (
    API_MOUNT_PATH,
    UI_MOUNT_PATH,
    Plugin,
)
from consortium.extensions.plugins.repository_webui.previews import (
    ArchiveInspectionError,
    InvalidSubpathError,
    detect_file_info,
    list_archive_entries,
    list_directory_entries,
    read_archive_entry_bytes,
    read_hex_preview,
    read_text_preview,
    resolve_subpath,
    sniff_magic,
)
from consortium.server.api import login_api
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services

pytestmark = pytest.mark.anyio


def _make_minimal_png(width: int = 2, height: int = 3) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
    )


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_targz_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Unit tests for preview & inspection helpers
# ---------------------------------------------------------------------------


def test_resolve_subpath_blocks_traversal_and_escapes(tmp_path):
    root = tmp_path / "repo_dir"
    nested = root / "sub" / "hello.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("hi", encoding="utf-8")

    assert resolve_subpath(root, "") == root.resolve()
    assert resolve_subpath(root, "sub/hello.txt") == nested.resolve()
    assert resolve_subpath(root, "sub\\hello.txt") == nested.resolve()

    for bad in ("../outside", "sub/../../outside", "a\x00b", "C:/Windows"):
        with pytest.raises(InvalidSubpathError):
            resolve_subpath(root, bad)


def test_sniff_magic_and_detect_file_info(tmp_path):
    png_path = tmp_path / "img.png"
    png_path.write_bytes(_make_minimal_png(64, 32))
    png_info = detect_file_info(png_path, "screenshot.png")
    assert png_info["preview_kind"] == "image"
    assert png_info["category"] == "image"
    assert png_info["mime_type"] == "image/png"
    assert "64x32" in png_info["signature"]

    pdf_path = tmp_path / "doc"
    pdf_path.write_bytes(b"%PDF-1.7\n%...")
    pdf_info = detect_file_info(pdf_path, "report.pdf")
    assert pdf_info["preview_kind"] == "pdf"
    assert "1.7" in pdf_info["signature"]

    # ELF 64-bit little-endian x86_64 executable
    elf_header = bytearray(64)
    elf_header[0:4] = b"\x7fELF"
    elf_header[4] = 2
    elf_header[5] = 1
    struct.pack_into("<HH", elf_header, 16, 2, 0x3E)
    elf_path = tmp_path / "implant"
    elf_path.write_bytes(bytes(elf_header))
    elf_info = detect_file_info(elf_path, "implant.bin")
    assert elf_info["preview_kind"] == "binary"
    assert "ELF 64-bit executable (x86_64)" == elf_info["signature"]

    # Windows PE x64 DLL
    pe_header = bytearray(128)
    pe_header[0:2] = b"MZ"
    struct.pack_into("<I", pe_header, 0x3C, 64)
    pe_header[64:68] = b"PE\x00\x00"
    struct.pack_into("<HH", pe_header, 68, 0x8664, 4)
    struct.pack_into("<H", pe_header, 86, 0x2000)
    sig, _ = sniff_magic(bytes(pe_header))
    assert sig == "Windows PE DLL (x86_64 (AMD64), 4 sections)"

    py_path = tmp_path / "script"
    py_path.write_text("def main():\n    return 42\n", encoding="utf-8")
    py_info = detect_file_info(py_path, "helper.py")
    assert py_info["preview_kind"] == "code"
    assert py_info["language"] == "python"

    md_path = tmp_path / "notes"
    md_path.write_text("# Heading\n", encoding="utf-8")
    assert detect_file_info(md_path, "README.md")["preview_kind"] == "markdown"

    csv_path = tmp_path / "table"
    csv_path.write_text("a,b\n1,2\n", encoding="utf-8")
    assert detect_file_info(csv_path, "data.csv")["preview_kind"] == "csv"


def test_text_hex_and_archive_previews(tmp_path):
    txt = tmp_path / "sample.txt"
    txt.write_bytes(b"line1\nline2\nline3")
    preview = read_text_preview(txt, max_bytes=10)
    assert preview["truncated"] is True
    assert preview["preview_size"] == 10
    assert preview["total_size"] == len(b"line1\nline2\nline3")

    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x00\x01HelloWorld\x00\xffConsortiumTest\x00")
    hex_data = read_hex_preview(binary, offset=2, length=10, include_strings=True)
    assert hex_data["offset"] == 2
    assert base64.b64decode(hex_data["data_b64"]) == b"HelloWorld"
    assert "HelloWorld" in hex_data["strings"]
    assert "ConsortiumTest" in hex_data["strings"]

    zip_path = tmp_path / "bundle.zip"
    zip_path.write_bytes(_make_zip_bytes({"docs/readme.txt": b"hello zip"}))
    zip_toc = list_archive_entries(zip_path, "bundle.zip")
    assert zip_toc["archive_format"] == "zip"
    assert zip_toc["total_entries"] == 1
    data, fname = read_archive_entry_bytes(zip_path, "bundle.zip", "docs/readme.txt")
    assert data == b"hello zip"
    assert fname == "readme.txt"

    tgz_path = tmp_path / "bundle.tar.gz"
    tgz_path.write_bytes(_make_targz_bytes({"inner/file.txt": b"hello tar"}))
    tar_toc = list_archive_entries(tgz_path, "bundle.tar.gz")
    assert tar_toc["archive_format"] == "gztar"
    t_data, t_name = read_archive_entry_bytes(
        tgz_path, "bundle.tar.gz", "inner/file.txt"
    )
    assert t_data == b"hello tar"
    assert t_name == "file.txt"

    not_archive = tmp_path / "plain.txt"
    not_archive.write_text("not an archive", encoding="utf-8")
    with pytest.raises(ArchiveInspectionError):
        list_archive_entries(not_archive, "plain.txt")


def test_list_directory_entries(tmp_path):
    root = tmp_path / "dir_res"
    (root / "nested").mkdir(parents=True)
    (root / "nested" / "deep.txt").write_text("deep", encoding="utf-8")
    (root / "alpha.json").write_text('{"ok": true}', encoding="utf-8")

    listing = list_directory_entries(root)
    assert listing["subpath"] == ""
    assert [e["name"] for e in listing["entries"]] == ["nested", "alpha.json"]
    assert listing["entries"][0]["is_directory"] is True
    assert listing["entries"][0]["item_count"] == 1
    assert listing["entries"][1]["preview_kind"] == "json"


# ---------------------------------------------------------------------------
# Full integration tests with Consortium Server, Middleware, Auth & RBAC
# ---------------------------------------------------------------------------


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def webui_env(tmp_path):
    previous_limiter_enabled = login_api.limiter.enabled
    login_api.limiter.enabled = False
    server_config = ServerConfigModel(
        local_host="127.0.0.1",
        local_port=0,
        remote_host_whitelist=[],
        remote_host_blacklist=[],
        server_header=None,
    )
    services = build_server_services(
        server_config=server_config,
        logging_config=LoggingConfigModel(
            level="WARNING",
            log_file=None,
            rotation=None,
            retention=1,
            colorize=False,
        ),
        server_data_directory=tmp_path / "server_data",
    )
    server = Server(
        services=services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("adminpass"),
    )
    app = server._prepare_app()

    plugin = Plugin()
    try:
        await services.database_service.start()
        await services.authorization_service.load_roles()
        await server._prepare_user_accounts()
        await services.assets_service.load_repository_metadata()
        await services.artifacts_service.load_repository_metadata()
        await services.payloads_service.load_repository_metadata()

        await services.extensions_service.load_extension(
            loaded=plugin, kind=services.plugin_kind
        )
        await plugin.wait_until_started()

        services.app_service.freeze()

        # Log in as admin to obtain a real Consortium JWT
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app), base_url="http://test"
        ) as client:
            login_resp = await client.post(
                "/api/login",
                data={"username": "admin", "password": "adminpass"},
            )
            assert login_resp.status_code == 200
            admin_token = login_resp.json()["access_token"]

            yield SimpleNamespace(
                app=app,
                client=client,
                services=services,
                plugin=plugin,
                admin_headers={"Authorization": f"Bearer {admin_token}"},
            )
    finally:
        if plugin.status.state.value == "RUNNING":
            await services.plugins_service.stop_plugin_by_plugin_id(
                plugin_id=plugin.plugin_id,
                blocking=True,
            )
        await services.database_service.stop()
        login_api.limiter.enabled = previous_limiter_enabled


async def test_static_mount_is_public_and_api_mount_requires_auth(webui_env):
    client = webui_env.client

    # Public static SPA assets load without auth
    html_resp = await client.get(f"{UI_MOUNT_PATH}/")
    assert html_resp.status_code == 200
    assert "Consortium" in html_resp.text

    js_resp = await client.get(f"{UI_MOUNT_PATH}/app.js")
    assert js_resp.status_code == 200
    assert "API_BASE" in js_resp.text

    css_resp = await client.get(f"{UI_MOUNT_PATH}/styles.css")
    assert css_resp.status_code == 200

    # Authenticated API mount rejects unauthenticated requests
    assert (await client.get(f"{API_MOUNT_PATH}/session")).status_code == 401
    assert (await client.get(f"{API_MOUNT_PATH}/resources/assets")).status_code == 401

    # Mounted plugin sub-app does NOT pollute parent OpenAPI schema
    openapi_paths = webui_env.app.openapi()["paths"]
    assert not any(path.startswith(UI_MOUNT_PATH) for path in openapi_paths)

    # Authenticated session returns user + full repository permissions
    sess_resp = await client.get(
        f"{API_MOUNT_PATH}/session", headers=webui_env.admin_headers
    )
    assert sess_resp.status_code == 200
    sess = sess_resp.json()
    assert sess["user"]["username"] == "admin"
    assert sess["permissions"]["repositories"]["assets"]["upload"] is True
    assert sess["permissions"]["repositories"]["artifacts"]["download"] is True
    assert sess["permissions"]["repositories"]["payloads"]["read_all"] is True


async def test_stopped_plugin_returns_503(webui_env):
    await webui_env.services.plugins_service.stop_plugin_by_plugin_id(
        plugin_id=webui_env.plugin.plugin_id,
        blocking=True,
    )
    assert (await webui_env.client.get(f"{UI_MOUNT_PATH}/")).status_code == 503
    assert (
        await webui_env.client.get(
            f"{API_MOUNT_PATH}/session", headers=webui_env.admin_headers
        )
    ).status_code == 503


async def test_list_inspect_preview_and_content_security_headers(webui_env):
    client = webui_env.client
    headers = webui_env.admin_headers

    # Create a text asset, a binary PNG artifact, and a ZIP asset
    txt_asset = await webui_env.services.assets_service.create_asset_file(
        content=b'{"key": "value"}\n',
        name="config.json",
        description="Test JSON config",
    )
    png_artifact = await webui_env.services.artifacts_service.create_artifact_file(
        content=_make_minimal_png(16, 16),
        name="capture.png",
        description="Screenshot",
    )
    zip_asset = await webui_env.services.assets_service.create_asset_file(
        content=_make_zip_bytes({"notes/hello.txt": b"inside zip"}),
        name="pack.zip",
    )

    assets_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets", headers=headers
    )
    assert assets_resp.status_code == 200
    assets_list = assets_resp.json()
    by_id = {a["resource_id"]: a for a in assets_list}
    assert by_id[str(txt_asset.resource_id)]["file_info"]["preview_kind"] == "json"
    assert by_id[str(zip_asset.resource_id)]["file_info"]["preview_kind"] == "archive"

    # On-demand MD5 checksum inspection
    inspect_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{txt_asset.resource_id}/inspect?include_checksum=true",
        headers=headers,
    )
    assert inspect_resp.status_code == 200
    assert len(inspect_resp.json()["md5_checksum"]) == 32

    # Text preview
    text_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{txt_asset.resource_id}/preview/text",
        headers=headers,
    )
    assert text_resp.status_code == 200
    assert text_resp.json()["text"] == '{"key": "value"}\n'

    # Hex + strings preview
    hex_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/artifacts/{png_artifact.resource_id}/preview/hex?include_strings=true",
        headers=headers,
    )
    assert hex_resp.status_code == 200
    assert hex_resp.json()["file_info"]["preview_kind"] == "image"
    assert "IHDR" in hex_resp.json()["strings"]

    # Content endpoint includes security headers
    content_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/artifacts/{png_artifact.resource_id}/content",
        headers=headers,
    )
    assert content_resp.status_code == 200
    assert content_resp.headers["x-content-type-options"] == "nosniff"
    assert content_resp.headers["content-security-policy"] == "sandbox"
    assert content_resp.content.startswith(b"\x89PNG")

    # Archive preview + member fetch
    arch_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{zip_asset.resource_id}/preview/archive",
        headers=headers,
    )
    assert arch_resp.status_code == 200
    assert arch_resp.json()["entries"][0]["name"] == "notes/hello.txt"

    member_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{zip_asset.resource_id}/preview/archive-member",
        params={"member": "notes/hello.txt", "download": "true"},
        headers=headers,
    )
    assert member_resp.status_code == 200
    assert member_resp.content == b"inside zip"
    assert "attachment" in member_resp.headers["content-disposition"]
    assert member_resp.headers["content-security-policy"] == "sandbox"


async def test_folder_upload_tree_browsing_and_batch_download(webui_env):
    client = webui_env.client
    headers = webui_env.admin_headers

    # Upload an entire nested folder via multipart form
    upload_resp = await client.post(
        f"{API_MOUNT_PATH}/assets/upload-folder",
        headers=headers,
        data={
            "name": "",
            "description": "Uploaded toolkit",
            "relative_paths": ["toolkit/readme.md", "toolkit/bin/tool.py"],
        },
        files=[
            ("files", ("readme.md", io.BytesIO(b"# Toolkit\n"), "text/markdown")),
            ("files", ("tool.py", io.BytesIO(b"print('ok')\n"), "text/x-python")),
        ],
    )
    assert upload_resp.status_code == 200, upload_resp.text
    folder_asset = upload_resp.json()
    assert folder_asset["name"] == "toolkit"
    assert folder_asset["is_directory"] is True
    assert folder_asset["data"]["user_account"]["username"] == "admin"

    res_id = folder_asset["resource_id"]

    # Verify folder metadata is persisted in SQL (not `.repository.json`) and survives reload
    assert not (
        webui_env.services.assets_service.repository_directory_path / ".repository.json"
    ).exists()
    await webui_env.services.assets_service.load_repository_metadata()
    reloaded_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{res_id}/inspect", headers=headers
    )
    assert reloaded_resp.status_code == 200
    assert reloaded_resp.json()["name"] == "toolkit"
    assert reloaded_resp.json()["data"]["user_account"]["username"] == "admin"

    # Browse root tree of uploaded directory asset
    tree_resp = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{res_id}/tree", headers=headers
    )
    assert tree_resp.status_code == 200
    names = [e["name"] for e in tree_resp.json()["entries"]]
    assert names == ["bin", "readme.md"]

    # Preview nested file inside directory asset
    nested_text = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{res_id}/preview/text",
        params={"subpath": "bin/tool.py"},
        headers=headers,
    )
    assert nested_text.status_code == 200
    assert nested_text.json()["text"] == "print('ok')\n"

    # Path traversal is rejected with 400
    bad_tree = await client.get(
        f"{API_MOUNT_PATH}/resources/assets/{res_id}/tree",
        params={"subpath": "../outside"},
        headers=headers,
    )
    assert bad_tree.status_code == 400

    # Unsafe folder upload path is rejected with 400
    bad_upload = await client.post(
        f"{API_MOUNT_PATH}/assets/upload-folder",
        headers=headers,
        data={"relative_paths": ["../escape.txt"]},
        files=[("files", ("escape.txt", io.BytesIO(b"nope"), "text/plain"))],
    )
    assert bad_upload.status_code == 400

    # Batch download combining a file asset and the directory asset
    single_asset = await webui_env.services.assets_service.create_asset_file(
        content=b"standalone",
        name="notes.txt",
    )
    batch_resp = await client.post(
        f"{API_MOUNT_PATH}/resources/assets/batch-download",
        headers=headers,
        json={"resource_ids": [res_id, str(single_asset.resource_id)]},
    )
    assert batch_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(batch_resp.content)) as zf:
        archived = set(zf.namelist())
        assert "notes.txt" in archived
        assert "toolkit/readme.md" in archived
        assert "toolkit/bin/tool.py" in archived
        assert zf.read("notes.txt") == b"standalone"


async def test_rbac_permissions_are_enforced(webui_env):
    services = webui_env.services
    client = webui_env.client

    # Create a read-only-assets role (no download, no upload, no artifacts)
    role = await services.authorization_service.create_role(
        name="ASSETS_META_ONLY",
        description="Can read asset metadata only",
        permissions={
            UserPermissions.READ_ALL_ASSETS,
            UserPermissions.READ_ASSET_BY_ASSET_ID,
        },
    )
    await services.user_accounts_service.create_user_account(
        username="viewer",
        password="viewerpass",
        role_id=role.role_id,
    )
    login_resp = await client.post(
        "/api/login",
        data={"username": "viewer", "password": "viewerpass"},
    )
    assert login_resp.status_code == 200
    viewer_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    asset = await services.assets_service.create_asset_file(
        content=b"secret data", name="secret.txt"
    )

    # Can list & inspect asset metadata
    assert (
        await client.get(f"{API_MOUNT_PATH}/resources/assets", headers=viewer_headers)
    ).status_code == 200
    assert (
        await client.get(
            f"{API_MOUNT_PATH}/resources/assets/{asset.resource_id}/inspect",
            headers=viewer_headers,
        )
    ).status_code == 200

    # Cannot read/preview bytes without DOWNLOAD_ASSETS
    assert (
        await client.get(
            f"{API_MOUNT_PATH}/resources/assets/{asset.resource_id}/preview/text",
            headers=viewer_headers,
        )
    ).status_code == 403
    assert (
        await client.get(
            f"{API_MOUNT_PATH}/resources/assets/{asset.resource_id}/content",
            headers=viewer_headers,
        )
    ).status_code == 403
    assert (
        await client.post(
            f"{API_MOUNT_PATH}/resources/assets/batch-download",
            headers=viewer_headers,
            json={"resource_ids": [str(asset.resource_id)]},
        )
    ).status_code == 403

    # Cannot upload folder without UPLOAD_ASSETS
    assert (
        await client.post(
            f"{API_MOUNT_PATH}/assets/upload-folder",
            headers=viewer_headers,
            data={"relative_paths": ["a/b.txt"]},
            files=[("files", ("b.txt", io.BytesIO(b"x"), "text/plain"))],
        )
    ).status_code == 403

    # Cannot list artifacts without READ_ALL_ARTIFACTS
    assert (
        await client.get(
            f"{API_MOUNT_PATH}/resources/artifacts", headers=viewer_headers
        )
    ).status_code == 403
