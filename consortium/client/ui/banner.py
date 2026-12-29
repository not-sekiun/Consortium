import random
from collections.abc import Awaitable

from rich.text import Text

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.enums import State
from consortium.api.rest import RestAPI
from consortium.client.client_config import get_client_release
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_role_str_with_color

_ASCII_LOGO_BANNER = Text.from_ansi(
    """
\x1b[2;90m    CONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTIU\x1b[0m                      \x1b[2;90mONSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m    \x1b[31mM@@@@@@@@@@@@@@@@@\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@p\x1b[0m  \x1b[31mM@@@@@@@@@@@@@@@\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@p\x1b[0m  \x1b[31m?@@@@@@@@@@@@@\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@m\x1b[0m \x1b[31ma[\x1b[0m        \x1b[31m`QL\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@@b\x1b[0m \x1b[31mMWL\x1b[0m     \x1b[31ma@f\x1b[0m   \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@@b\x1b[0m   \x1b[31mO@MMM@\x1b[0m      \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@@b\x1b[0m    \x1b[31mb\x1b[0m   \x1b[31m@\x1b[0m      \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@@b\x1b[0m   \x1b[31mo&mmm@\x1b[0m      \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@@b\x1b[0m \x1b[31mp@^\x1b[0m     \x1b[31mM@\x1b[0m    \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@@@B\x1b[0m \x1b[31mM[\x1b[0m        \x1b[31m;O^\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@@@M\x1b[0m  \x1b[31ma@@@@@@@@@@@@&\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m  \x1b[31m@M\x1b[0m  \x1b[31ma@@@@@@@@@@@@@@@\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTI\x1b[0m    \x1b[31ma@@@@@@@@@@@@@@@@@\x1b[0m  \x1b[2;90mNSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTIU\x1b[0m                      \x1b[2;90mONSORTIUMCONSORTIUM    \x1b[0m
\x1b[2;90m    CONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUM    \x1b[0m
"""
)
_LOGO_BANNER = Text.from_ansi(
    """
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTIU\x1b[0m                      \x1b[2;38;2;146;131;116mONSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⡀⠈⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣦⡀⠈⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣦⣀⠈⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣷⣄⣼⣍⠉⠉⠉⠉⠉⠉⠉⠉⢉⣽⣄\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣿⡇⠈⠻⣷⣄⣀⣀⣀⣀⣀⣴⣿⠟⠁\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣿⡇\x1b[0m  \x1b[38;2;204;36;29m⠈⣿⡿⠿⠿⠿⣿⡟⠁\x1b[0m    \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣿⡇\x1b[0m   \x1b[38;2;204;36;29m⣿⡇\x1b[0m   \x1b[38;2;204;36;29m⣿⡇\x1b[0m     \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣿⡇\x1b[0m  \x1b[38;2;204;36;29m⢀⣿⣷⣶⣶⣶⣿⣧⡀\x1b[0m    \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⣿⡇⢀⣴⡿⠋⠉⠉⠉⠉⠉⠻⣿⣦⡀\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⣿⣿⡿⠋⢻⣋⣀⣀⣀⣀⣀⣀⣀⣀⣈⣻⠋\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⣿⣿⠟⠉⢀⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⣿⠟⠁⢀⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTI\x1b[0m  \x1b[38;2;204;36;29m⠁⢀⣴⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿\x1b[0m  \x1b[2;38;2;146;131;116mNSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTIU\x1b[0m                      \x1b[2;38;2;146;131;116mONSORTIUMCONSORTIUM\x1b[0m
    \x1b[2;38;2;146;131;116mCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUMCONSORTIUM\x1b[0m
"""
)
# One frame of the harness's banner (consortium/harness/ui/banner.py), whose stars twinkle.
_AD_ASTRA_ART = """\
 \x1b[1m+\x1b[0m·   \x1b[2;34m.\x1b[0m\x1b[34m·\x1b[0m     ·    \x1b[34m·\x1b[0m   ·  •\x1b[34m•\x1b[0m        \x1b[1m*\x1b[0m  · •\x1b[33m·\x1b[0m         ·           \x1b[2;34m·\x1b[0m\x1b[1;94m✦\x1b[0m\x1b[2;34m·\x1b[0m
         \x1b[34m·\x1b[0m                 ·\x1b[1;94m✦\x1b[0m                        • \x1b[34m·\x1b[0m          \x1b[1;94m*\x1b[0m \x1b[34m*\x1b[0m\x1b[2m.\x1b[0m
     \x1b[1;94m+\x1b[0m          \x1b[1;94m*\x1b[0m•   \x1b[34m•\x1b[0m \x1b[2m.\x1b[0m\x1b[2;33m.\x1b[0m   \x1b[2;34m.\x1b[0m            \x1b[1;94m•\x1b[0m  \x1b[2;34m·\x1b[0m\x1b[1;93m✦\x1b[0m        \x1b[34m·\x1b[0m   ·         \x1b[2;34m·\x1b[0m
                            \x1b[1;94m+\x1b[0m  •   \x1b[33m•\x1b[0m    \x1b[2;34m·\x1b[0m\x1b[34m·\x1b[0m    \x1b[1;94m*\x1b[0m\x1b[2m·\x1b[0m      \x1b[2m.\x1b[0m \x1b[2;34m·\x1b[0m      \x1b[1m•\x1b[0m
    \x1b[34m•\x1b[0m  \x1b[1;31m__________  _   _______ ____  ____  ____________  ____  ___\x1b[0m
      \x1b[1;31m/ ____/ __ \\/ | / / ___// __ \\/ __ \\/_  __/  _/ / / /  |/  /\x1b[0m   \x1b[2m·\x1b[0m
     \x1b[1;31m/ /   / / / /  |/ /\\__ \\/ / / / /_/ / / /  / // / / / /|_/ /\x1b[0m  \x1b[1m+\x1b[0m \x1b[1;94m✦\x1b[0m
    \x1b[1;31m/ /___/ /_/ / /|  /___/ / /_/ / _, _/ / / _/ // /_/ / /  / /\x1b[0m    \x1b[34m·\x1b[0m
    \x1b[1;31m\\____/\\____/_/ |_//____/\\____/_/ |_| /_/ /___/\\____/_/  /_/\x1b[0m  \x1b[1;94m*\x1b[0m   \x1b[34m•\x1b[0m
    \x1b[2;34m·\x1b[0m\x1b[1;94m✦\x1b[0m\x1b[2;34m·\x1b[0m         ·            \x1b[1m*\x1b[0m \x1b[2m·\x1b[0m\x1b[1m✦\x1b[0m\x1b[2m·\x1b[0m       ·        \x1b[34m*\x1b[0m        ·   \x1b[1m+\x1b[0m
   \x1b[1;93m*\x1b[0m\x1b[1m+\x1b[0m \x1b[2;34m·\x1b[0m *   \x1b[2m·\x1b[0m      \x1b[2;34m·\x1b[0m\x1b[1;94m✦\x1b[0m\x1b[2;34m·\x1b[0m  *  *    \x1b[2;34m·\x1b[0m      \x1b[33m·\x1b[0m           \x1b[1;94m*\x1b[0m \x1b[34m+\x1b[0m     \x1b[2m·\x1b[0m  *·\x1b[34m*\x1b[0m \x1b[2m·\x1b[0m \x1b[1m*\x1b[0m
         ·            \x1b[34m·\x1b[0m              \x1b[33m·\x1b[0m   \x1b[1m+\x1b[0m \x1b[2m·\x1b[0m  ·       ·   \x1b[1;94m✦\x1b[0m
     \x1b[1;94m+\x1b[0m       \x1b[1;93m✦\x1b[0m    \x1b[1;93m+\x1b[0m     \x1b[1;93m✦\x1b[0m                                  \x1b[1;36m[Ad astra!]\x1b[0m

"""
_AD_ASTRA_BANNER = Text.from_ansi(_AD_ASTRA_ART)
_ASCII_AD_ASTRA_BANNER = Text.from_ansi(
    _AD_ASTRA_ART.translate(str.maketrans({"·": ".", "•": "+", "✦": "*"}))
)
_UNICODE_BANNERS = (_AD_ASTRA_BANNER, _LOGO_BANNER)
_ASCII_BANNERS = (_ASCII_AD_ASTRA_BANNER, _ASCII_LOGO_BANNER)


# None if the user's role may not read it, which the banner shows as N/A.
async def _unless_forbidden[T](response: Awaitable[T]) -> T | None:
    try:
        return await response
    except RestAPIOperationError as exc:
        if exc.status_code != 403:
            raise
        return None


async def display_banner(
    rest_api: RestAPI | None = None,
) -> None:
    if rest_api is None:
        number_of_active_listeners = "N/A"
        number_of_online_agents = "N/A"
        server_version_banner = Text("    Server Release     : N/A", style="bold white")
        connection_status_banner = Text("    Connection Status  : ", style="bold white")
        connection_status_banner.append("Disconnected", style="bold red")
    else:
        server_release = await _unless_forbidden(rest_api.get_server_release())
        listeners = await _unless_forbidden(rest_api.get_all_listeners())
        own_user = await _unless_forbidden(rest_api.get_own_user())
        agents = await _unless_forbidden(rest_api.get_all_agents())

        number_of_active_listeners = (
            "N/A"
            if listeners is None
            else str(
                sum(listener.status.state == State.RUNNING for listener in listeners)
            )
        )
        number_of_online_agents = "N/A" if agents is None else str(len(agents))
        server_version_banner = Text("    Server Release     : ", style="bold white")
        if server_release is None:
            server_version_banner.append("N/A")
        else:
            server_version_banner.append(
                f"v{server_release.version} ", style="bold cyan"
            )
            server_version_banner.append(
                f"({server_release.codename})", style="bold white"
            )

        connection_status_banner = Text("    Connection Status  : ")
        connection_status_banner.append("Connected", style="bold green")
        connection_status_banner.append(
            f" as '{rest_api.username}' (", style="bold white"
        )
        if own_user is None:
            connection_status_banner.append("N/A", style="bold white")
        else:
            connection_status_banner.append_text(
                Text.from_markup(
                    format_role_str_with_color(role=own_user.role.name),
                    emoji=False,
                )
            )
        connection_status_banner.append(")", style="bold white")

    client_release = get_client_release()
    random_banner_art = random.choice(
        _UNICODE_BANNERS if console.unicode else _ASCII_BANNERS
    )
    author_banner = (
        "[bold white]    Author             : Sekiun (https://github.com/not-sekiun)"
    )
    client_version_banner = Text("    Client Release     : ", style="bold white")
    client_version_banner.append(f"v{client_release.version} ", style="bold cyan")
    client_version_banner.append(f"({client_release.codename})", style="bold white")
    info_banner = (
        "[bold white]    Server Information : "
        f"[bold cyan]{number_of_active_listeners} [bold white]active [bold magenta]listener[bold white](s) | "
        f"[bold cyan]{number_of_online_agents} [bold white]online [bold magenta]agent[bold white](s)"
    )

    console.print(random_banner_art)
    console.print(author_banner)
    console.print(client_version_banner)
    console.print(server_version_banner)
    console.print(connection_status_banner)
    console.print(info_banner)
    console.print()
