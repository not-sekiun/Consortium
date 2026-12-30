from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from rich.segment import Segment, Segments
from rich.table import Table

from consortium.api.models.credential_models import CredentialSort
from consortium.api.models.enums import CredentialStatus, CredentialType
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
)
from consortium.client.ui.messages import print_error, print_success, print_warning
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.resource_ids import resolve_id
from consortium.terminal.text import escape_text

_TYPE_CHOICES = [secret_type.value for secret_type in CredentialType]
_STATUS_CHOICES = [status.value for status in CredentialStatus]


class CredentialCommand(BaseConnectedCommand):
    name = "credential"
    description = "Inspect and manage harvested credentials through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          credential list
          credential list --realm CORP --type PASSWORD --status VALID
          credential info 123e4567-e89b-12d3-a456-426614174000
          credential secret 123e4567-e89b-12d3-a456-426614174000
          credential sightings 123e4567-e89b-12d3-a456-426614174000
          credential update 123e4567 --status VALID --tag reused  # The start of an ID is enough
          credential delete 123e4567-e89b-12d3-a456-426614174000

        Notes:
          `secret` reveals a plaintext secret and needs the REVEAL_CREDENTIAL_SECRET
          permission. Every sub-command carries its own help, for example:
            credential update --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": None,
        "secret": None,
        "sightings": None,
        "update": None,
        "delete": None,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List harvested credentials, optionally filtered.",
        )
        parser_list.add_argument("--realm", help="Only credentials in this realm.")
        parser_list.add_argument(
            "--username", help="Only credentials for this username."
        )
        parser_list.add_argument(
            "--type",
            dest="secret_type",
            choices=_TYPE_CHOICES,
            help="Only credentials of this secret type.",
        )
        parser_list.add_argument(
            "--status",
            choices=_STATUS_CHOICES,
            help="Only credentials in this status.",
        )
        parser_list.add_argument("--tag", help="Only credentials carrying this tag.")
        add_full_id_argument(parser=parser_list)
        add_search_argument(
            parser=parser_list, searched_fields="realm, username or description"
        )
        add_sort_arguments(parser=parser_list, sort_type=CredentialSort)
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help="Show a credential's metadata.",
        )
        parser_info.add_argument("credential_id", help="ID of the credential.")

        parser_secret = subparsers.add_parser(
            "secret",
            help="Reveal a credential's plaintext secret.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Notes:
                  Needs the REVEAL_CREDENTIAL_SECRET permission, which is more
                  privileged than reading a credential's metadata.
                """,
            ),
        )
        parser_secret.add_argument("credential_id", help="ID of the credential.")

        parser_sightings = subparsers.add_parser(
            "sightings",
            help="List every recorded sighting of a credential.",
        )
        parser_sightings.add_argument("credential_id", help="ID of the credential.")

        parser_update = subparsers.add_parser(
            "update",
            help="Update a credential's status, description or tags.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  credential update <id> --status VALID
                  credential update <id> --tag reused --tag domain-admin
                  credential update <id> --clear-tags

                Notes:
                  --tag replaces all of the credential's tags and --clear-tags removes
                  them all.
                """,
            ),
        )
        parser_update.add_argument(
            "credential_id", help="ID of the credential to update."
        )
        parser_update.add_argument(
            "--status", choices=_STATUS_CHOICES, help="New verification status."
        )
        parser_update.add_argument(
            "-d", "--description", default=None, help="New description."
        )
        tags = parser_update.add_mutually_exclusive_group()
        tags.add_argument(
            "--tag",
            dest="tags",
            action="append",
            default=None,
            help="A tag to set; repeat for more. Replaces the current tags.",
        )
        tags.add_argument(
            "--clear-tags",
            action="store_true",
            help="Remove every tag from the credential.",
        )

        parser_delete = subparsers.add_parser(
            "delete",
            help="Delete a credential and all of its sightings.",
        )
        parser_delete.add_argument(
            "credential_id", help="ID of the credential to delete."
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        credentials = await context.client_session.rest_api.get_all_credentials(
            realm=parsed_args.realm,
            username=parsed_args.username,
            secret_type=CredentialType(parsed_args.secret_type)
            if parsed_args.secret_type is not None
            else None,
            status=CredentialStatus(parsed_args.status)
            if parsed_args.status is not None
            else None,
            tag=parsed_args.tag,
            search=parsed_args.search,
            sort=get_sort_value(parsed_args=parsed_args, sort_type=CredentialSort),
            limit=parsed_args.limit,
        )
        table = Table(title="Credentials", highlight=True)
        add_id_column(table=table)
        table.add_column("Realm")
        table.add_column("Username")
        table.add_column("Type")
        table.add_column("Status")
        table.add_column("Tags")
        table.add_column("Sightings")
        table.add_column("Last Seen")
        for credential in credentials:
            add_table_row(
                table,
                create_id_cell(
                    resource_id=credential.credential_id,
                    full_id=parsed_args.full_id,
                ),
                credential.realm or "-",
                credential.username or "-",
                credential.secret_type.value,
                credential.status.value,
                ", ".join(credential.tags) or "-",
                str(credential.sighting_count),
                format_datetime_as_human_readable_str(credential.datetime_last_seen),
            )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_info_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        credential = await context.client_session.rest_api.get_credential(
            credential_id=parsed_args.credential_id
        )
        table = Table(title="Credential Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Credential ID", credential.credential_id)
        add_table_row(table, "Realm", credential.realm or "-")
        add_table_row(table, "Username", credential.username or "-")
        add_table_row(table, "Type", credential.secret_type.value)
        add_table_row(table, "Status", credential.status.value)
        add_table_row(table, "Tags", ", ".join(credential.tags) or "-")
        add_table_row(table, "Description", credential.description or "-")
        add_table_row(table, "Sightings", str(credential.sighting_count))
        add_table_row(
            table,
            "First seen",
            format_datetime_as_human_readable_str(credential.datetime_first_seen),
        )
        add_table_row(
            table,
            "Last seen",
            format_datetime_as_human_readable_str(credential.datetime_last_seen),
        )
        if credential.credential_data:
            add_table_row(
                table,
                "Data",
                "\n".join(
                    f"{key}: {value}"
                    for key, value in credential.credential_data.items()
                ),
            )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_secret_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        secret = await context.client_session.rest_api.get_credential_secret(
            credential_id=parsed_args.credential_id
        )
        table = Table(title="Credential Secret", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Realm", secret.realm or "-")
        add_table_row(table, "Username", secret.username or "-")
        add_table_row(table, "Type", secret.secret_type.value)
        add_table_row(table, "Secret hash", secret.secret_hash)
        add_table_row(table, "Secret length", str(secret.secret_length))
        console.print(table, "")
        print_warning("Revealing a plaintext secret:")
        # Printed as it is and outside the table, which would cut off long lines, turn
        # tabs into spaces and drop trailing spaces.
        console.print(
            Segments([Segment(secret.secret), Segment.line()]), soft_wrap=True
        )
        if escape_text(secret.secret) != secret.secret:
            print_warning("Control characters in the secret are shown escaped.")

        return ContinueSignal()

    @staticmethod
    async def _handle_sightings_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        sightings = await context.client_session.rest_api.get_credential_sightings(
            credential_id=parsed_args.credential_id
        )
        table = Table(title="Credential Sightings", highlight=True)
        table.add_column("Agent")
        table.add_column("Task")
        table.add_column("Artifact")
        table.add_column("Host")
        table.add_column("Origin")
        table.add_column("Last Seen")
        for sighting in sightings:
            add_table_row(
                table,
                sighting.agent.name if sighting.agent else "-",
                str(sighting.task_id) if sighting.task_id else "-",
                str(sighting.artifact_id) if sighting.artifact_id else "-",
                sighting.host or "-",
                sighting.origin or "-",
                format_datetime_as_human_readable_str(sighting.datetime_last_seen),
            )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_update_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        tags = [] if parsed_args.clear_tags else parsed_args.tags
        if (
            parsed_args.status is None
            and parsed_args.description is None
            and tags is None
        ):
            print_error(
                "At least one field to update must be specified "
                "(--status, --description, --tag, or --clear-tags)."
            )
            return ContinueSignal()
        credential = await context.client_session.rest_api.update_credential(
            credential_id=parsed_args.credential_id,
            status=CredentialStatus(parsed_args.status)
            if parsed_args.status is not None
            else None,
            description=parsed_args.description,
            tags=tags,
        )
        print_success(
            f"Updated credential {credential.credential_id} "
            f"(status {credential.status.value})"
        )

        return ContinueSignal()

    @staticmethod
    async def _handle_delete_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await context.client_session.rest_api.delete_credential(
            credential_id=parsed_args.credential_id
        )
        print_success(f"Deleted credential {parsed_args.credential_id}")

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        # Every other sub-command acts on one credential.
        if parsed_args.sub_command != "list":
            credential_id = await resolve_id(
                typed_id=parsed_args.credential_id,
                list_method=context.client_session.rest_api.get_all_credentials,
                id_field="credential_id",
                kind="credential",
            )
            if credential_id is None:
                return ContinueSignal()
            parsed_args.credential_id = credential_id

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "secret":
                return await self._handle_secret_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "sightings":
                return await self._handle_sightings_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "update":
                return await self._handle_update_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case "delete":
                return await self._handle_delete_sub_command(
                    parsed_args=parsed_args, context=context
                )
            case _:
                raise AssertionError(
                    f"Unknown credential sub-command '{parsed_args.sub_command}'"
                )
