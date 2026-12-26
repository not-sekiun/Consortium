from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import OAuth2PasswordRequestForm
from slowapi import Limiter
from slowapi.util import get_remote_address

from consortium.api.models.user_models import JSONWebTokenModel
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    BadRequestError,
    InternalServerError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    UserAccountAuthenticationError,
    UserAccountsDatabaseError,
)
from consortium.server.server_dependencies import (
    Services,
    is_rate_limiting_disabled,
)

router = APIRouter(
    prefix="/api/login",
    responses={
        401: {"description": "Unauthorized"},
    },
    tags=["Login"],
)
limiter = Limiter(key_func=get_remote_address)


@router.post(
    "",
    responses={
        200: {"model": JSONWebTokenModel},
        400: {"model": BadRequestError().to_pydantic_model()},
    },
    # This allows us to use the type annotations in the function signature because
    # Response is not a valid Pydantic model.
    response_model=None,
    summary="Log In",
    description="Authenticate with a username and password and return a session token.",
)
@limiter.limit("5/minute", exempt_when=is_rate_limiting_disabled)
async def login_to_server(
    request: Request,  # Declaring request here is necessary for the rate limiter
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    services: Services,
) -> JSONWebTokenModel | Response:
    try:
        user_account = (
            await services.user_accounts_service.authenticate_user_account_credentials(
                username=form_data.username,
                password=form_data.password,
            )
        )
        user = services.users_service.create_user(
            user_account=user_account,
        )
        # Note: That if an already logged in user attempts to login again we return
        # another new JWT
        return JSONWebTokenModel(**user.json_web_token.to_json())
    except UserAccountsDatabaseError:
        raise InternalServerError() from None
    except UserAccountAuthenticationError:
        # This is the only api endpoint that does not require a value and hence will
        # not by default automatically return an empty 401 to unauthenticated requests.
        # Therefore, we need to manually return an empty 401 on unsuccessful login to
        # prevent C2 server fingerprinting.
        return Response(status_code=401)
