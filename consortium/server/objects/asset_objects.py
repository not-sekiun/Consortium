from collections.abc import Generator
from typing import TYPE_CHECKING

from pydantic import JsonValue

from consortium.framework.objects.repository_objects import AssetProtocol
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.service_exceptions.user_accounts_service_exceptions import (
    UserAccountIDNotFoundError,
)
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)

if TYPE_CHECKING:
    from consortium.server.services.user_accounts_service import UserAccountsService


class Asset(AssetProtocol):
    """A view over a repository resource that adds live uploading-account resolution.

    An asset wraps a "dumb" repository file or directory together with the user accounts
    service so that, on demand, the account that uploaded the asset can be resolved to
    its current live representation. The wrapped resource stores only an immutable
    point-in-time reference to the uploading account (its ID, and its username and role
    at the moment of upload); the referenced account may later be renamed or deleted.
    Resolution is therefore always optional and additive: it never mutates the stored
    reference and a missing account never invalidates the asset.

    Attribute access that is not defined on the asset itself is delegated to the wrapped
    repository resource, so an asset can be treated like the file or directory it wraps.
    """

    def __init__(
        self,
        resource: RepositoryFile | RepositoryDirectory,
        user_accounts_service: UserAccountsService,
    ):
        self._resource = resource
        # Held so the uploading account reference recorded on the wrapped resource can be
        # resolved to a live account on demand via the `resolve_user_account` method.
        self._user_accounts_service = user_accounts_service

    def __getattr__(self, name: str):
        # Only invoked when normal attribute lookup on the asset fails. Delegates to the
        # wrapped resource so callers and the REST API can reach resource attributes
        # (path, name, is_directory, resource_id, read, etc.) directly on the asset.
        # Guard `_resource` so a lookup before it is set cannot recurse infinitely.
        if name == "_resource":
            raise AttributeError(name)
        return getattr(self._resource, name)

    # Defined here and not left to `__getattr__`, which the method of the protocol would
    # come before.
    def read(
        self,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        return self._resource.read(
            binary=binary, encoding=encoding, chunk_size=chunk_size
        )

    def __str__(self) -> str:
        return f"Asset({self._resource})"

    def __repr__(self) -> str:
        return (
            f"Asset("
            f"resource={self._resource!r}, "
            f"user_accounts_service={self._user_accounts_service!r}"
            f")"
        )

    async def resolve_user_account(self) -> UserAccount | None:
        """The live account that uploaded this asset, or `None` if it cannot be resolved.

        Resolves the uploading account reference stored on the asset to its current
        representation by querying the user accounts service with the recorded account
        ID. Returns `None` when the asset records no uploading account, or when the
        referenced account no longer exists (for example it was deleted after the asset
        was created). This is a live, additive lookup: it never mutates the stored
        reference.
        """
        user_account_reference = self._resource.data.get("user_account")
        if not user_account_reference:
            return None
        try:
            return await self._user_accounts_service.get(
                user_account_id=user_account_reference["user_account_id"],
            )
        except UserAccountIDNotFoundError:
            return None

    async def to_json(
        self, include_checksum: bool = False, force_checksum_refresh: bool = False
    ) -> dict[str, JsonValue]:
        """Serializes the asset, augmenting `data` with the resolved uploading account.

        Produces the wrapped resource's JSON representation and, within its `data` field,
        adds a `resolved_user_account` key holding the live uploading account (or `None`
        when it cannot be resolved). The stored `data` is copied rather than mutated, so
        the resolved view never leaks into what the repository persists to disk.
        """
        return self.to_json_with_user_account(
            resolved_user_account=await self.resolve_user_account(),
            include_checksum=include_checksum,
            force_checksum_refresh=force_checksum_refresh,
        )

    # As `to_json`, for a caller that has already looked up the uploading account.
    def to_json_with_user_account(
        self,
        resolved_user_account: UserAccount | None,
        include_checksum: bool = False,
        force_checksum_refresh: bool = False,
    ) -> dict[str, JsonValue]:
        resource_json = self._resource.to_json(
            include_checksum=include_checksum,
            force_checksum_refresh=force_checksum_refresh,
        )
        resource_json["data"] = {
            **resource_json["data"],
            "resolved_user_account": {
                "user_account_id": str(resolved_user_account.user_account_id),
                "username": resolved_user_account.username,
                "role": resolved_user_account.role.to_json(),
            }
            if resolved_user_account is not None
            else None,
        }
        return resource_json
