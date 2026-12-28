import copy
import functools
import uuid
from collections.abc import Callable
from typing import Any

from loguru import logger

from consortium.api.models.enums import EventType, State
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework._core.runnables.runnable_status import RunnableStatusError
from consortium.framework.agents.base_agent_generator import BaseAgentGenerator
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorAlreadyRunningError,
)
from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError,
)
from consortium.framework.service_exceptions.agent_generators_service_exceptions import (
    AgentGeneratorAlreadyExistsError,
    AgentGeneratorNotFoundError,
    InvalidAgentGeneratorParameterNameError,
    InvalidAgentGeneratorParameterValueError,
)
from consortium.framework.services.agent_generators_service import (
    AgentGeneratorsServiceProtocol,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.remote.remote_agent_generator import RemoteAgentGenerator
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.runnable_utils import (
    cancel_within_time_limit,
    start_within_time_limit,
    stop_within_time_limit,
)
from consortium.server.utils.uuid_utils import normalize_uuid


class AgentGeneratorsService(AgentGeneratorsServiceProtocol):
    def __init__(
        self,
        agent_templates_service: AgentTemplatesService,
        events_service: EventsService,
        extension_timeouts: ExtensionTimeoutsConfigModel,
    ):
        self._agent_templates_service = agent_templates_service
        self._events_service = events_service
        self._extension_timeouts = extension_timeouts
        self._agent_generators = {}
        self._run_ended_callbacks: dict[
            str, Callable[[State, RunnableStatusError | None], None]
        ] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Agent Generators Service"

    def __repr__(self) -> str:
        return (
            f"AgentGeneratorsService("
            f"agent_templates_service={self._agent_templates_service!r}"
            f")"
        )

    def _handle_agent_generator_run_ended(
        self,
        agent_generator: BaseAgentGenerator | RemoteAgentGenerator,
        state: State,
        error: RunnableStatusError | None,
    ) -> None:
        if state is State.COMPLETED:
            event_type = EventType.AGENT_GENERATOR_COMPLETED
            message = f"Completed agent generator: {agent_generator}"
            self._logger.info("{}", message)
        else:
            event_type = (
                EventType.AGENT_GENERATOR_RUNTIME_ERRORED
                if state is State.ERRORED
                else EventType.AGENT_GENERATOR_FATAL
            )
            message = str(error)
            self._logger.error("{}", message)
        self._logger.debug("- {!r}", agent_generator)
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=event_type,
                message=message,
                data=agent_generator.to_json(),
            )
        )

    def _attach_run_ended_handler(
        self,
        agent_generator: BaseAgentGenerator | RemoteAgentGenerator,
    ) -> None:
        if not isinstance(agent_generator, RunnableLifeCycle):
            return
        callback = functools.partial(
            self._handle_agent_generator_run_ended,
            agent_generator,
        )
        self._run_ended_callbacks[str(agent_generator.agent_generator_id)] = callback
        agent_generator._add_on_run_ended_callback(callback)

    def _detach_run_ended_handler(
        self,
        agent_generator: BaseAgentGenerator | RemoteAgentGenerator,
    ) -> None:
        callback = self._run_ended_callbacks.pop(
            str(agent_generator.agent_generator_id),
            None,
        )
        if callback is not None and isinstance(agent_generator, RunnableLifeCycle):
            agent_generator._remove_on_run_ended_callback(callback)

    @log_and_propagate_error_on_service_method
    def get_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
    ) -> BaseAgentGenerator | RemoteAgentGenerator:
        agent_generator_id = normalize_uuid(agent_generator_id)

        try:
            agent_generator = self._agent_generators[agent_generator_id]
        except KeyError:
            raise AgentGeneratorNotFoundError(
                agent_generator_id=agent_generator_id
            ) from None

        self._logger.debug(
            "Retrieved agent generator: {!r}",
            agent_generator,
        )
        return agent_generator

    @log_and_propagate_error_on_service_method
    def get_all_agent_generators(
        self,
    ) -> list[BaseAgentGenerator | RemoteAgentGenerator]:
        all_agent_generators = list(self._agent_generators.values())
        self._logger.debug(
            "Retrieved all agent_generators ({} retrieved)",
            len(all_agent_generators),
        )
        return all_agent_generators

    @log_and_propagate_error_on_service_method
    def create_agent_generator_from_agent_template_by_agent_template_id(
        self,
        agent_template_id: str | uuid.UUID,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseAgentGenerator | RemoteAgentGenerator:
        agent_template = (
            self._agent_templates_service.get_agent_template_by_agent_template_id(
                agent_template_id=agent_template_id,
            )
        )

        agent_generator = agent_template.create_agent_generator(
            name=name,
            description=description,
            parameters=parameters,
        )
        # Same guard as add_agent_generator: a colliding ID must be rejected rather than
        # silently replacing a live generator that callers still hold a reference to.
        if str(agent_generator.agent_generator_id) in self._agent_generators:
            raise AgentGeneratorAlreadyExistsError(
                agent_generator_id=str(agent_generator.agent_generator_id),
            )

        self._agent_generators[str(agent_generator.agent_generator_id)] = (
            agent_generator
        )
        self._attach_run_ended_handler(agent_generator)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_CREATED,
                message=f"Created agent generator: {agent_generator}",
                data=agent_generator.to_json(),
            )
        )
        self._logger.info(
            "Created agent generator: {}",
            agent_generator,
        )
        self._logger.debug(
            "- {!r}",
            agent_generator,
        )
        return agent_generator

    @log_and_propagate_error_on_service_method
    def add_agent_generator(
        self, agent_generator: BaseAgentGenerator | RemoteAgentGenerator
    ) -> None:
        if str(agent_generator.agent_generator_id) in self._agent_generators:
            raise AgentGeneratorAlreadyExistsError(
                agent_generator_id=str(agent_generator.agent_generator_id),
            )

        self._agent_generators[str(agent_generator.agent_generator_id)] = (
            agent_generator
        )
        self._attach_run_ended_handler(agent_generator)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_ADDED,
                message=f"Added agent generator: {agent_generator}",
                data=agent_generator.to_json(),
            )
        )
        self._logger.info(
            "Added agent generator: {}",
            agent_generator,
        )
        self._logger.debug(
            "- {!r}",
            agent_generator,
        )

    @log_and_propagate_error_on_service_method
    def remove_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
    ) -> None:
        agent_generator = self.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )
        if agent_generator._is_in_use():
            raise AgentGeneratorAlreadyRunningError(
                runnable_str=str(agent_generator),
            )

        removed_agent_generator = self._agent_generators.pop(
            str(agent_generator.agent_generator_id)
        )
        self._detach_run_ended_handler(removed_agent_generator)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_REMOVED,
                message=f"Removed agent generator: {removed_agent_generator}",
                data=removed_agent_generator.to_json(),
            )
        )
        self._logger.info("Removed agent generator: {}", removed_agent_generator)
        self._logger.debug("- {!r}", removed_agent_generator)

    @log_and_propagate_error_on_service_method
    def update_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> BaseAgentGenerator | RemoteAgentGenerator:
        agent_generator = self.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id
        )

        # Changed dictionary is used to track what attributes were updated. This data
        # is sent as part of the `AGENT_GENERATOR_UPDATED` event.
        updated = {}

        # Update parameters first before updating name and description so that if
        # parameter validation raises an error it prevents any other updates from being
        # applied, maintaining atomicity. A parameter update never touches the name: the
        # name is display metadata set explicitly (or generated at creation).
        if parameters is not None:
            # Cannot update running agent generators because the parameters change wont be
            # reflected in the agent generator.
            if agent_generator._is_in_use():
                raise AgentGeneratorAlreadyRunningError(
                    runnable_str=str(agent_generator),
                )

            # Fill in any missing parameters with values from the existing set of
            # parameters. Resolved into a local dict: back-filling into the argument
            # would silently expand the caller's partial update into the full set.
            # `parameter_value` could be a list or a dict, so deep copy to prevent
            # reference sharing.
            resolved_parameters = dict(parameters)
            for parameter_name, parameter_value in agent_generator.parameters.items():
                if (
                    parameter_name not in resolved_parameters
                    and parameter_name
                    in agent_generator.creating_agent_template.options
                ):
                    resolved_parameters[parameter_name] = copy.deepcopy(parameter_value)

            # Perform validation of the resolved parameters if they are being updated.
            for parameter_name, parameter_value in resolved_parameters.items():
                if (
                    parameter_name
                    not in agent_generator.creating_agent_template.options
                ):
                    raise InvalidAgentGeneratorParameterNameError(
                        agent_generator_str=str(agent_generator),
                        parameter_name=parameter_name,
                    )
                option = agent_generator.creating_agent_template.options[parameter_name]
                # Allow `None` only for optional options without a concrete default, as
                # creation does.
                if (
                    parameter_value is None
                    and not option.required
                    and option.default_value is None
                ):
                    continue
                try:
                    option.validate_value(value=parameter_value)
                except OptionValueValidationError as exc:
                    raise InvalidAgentGeneratorParameterValueError(
                        agent_generator_str=str(agent_generator),
                        parameter_name=parameter_name,
                        parameter_value=str(parameter_value),
                        error_message=str(exc),
                        detail=exc.detail,
                    ) from None

            if resolved_parameters == agent_generator.parameters:
                # No parameter changes so skip updating.
                pass
            else:
                # Create a temporary agent generator to resolve the complete parameter
                # set (defaults filled in) and to run the creating agent template's
                # validating function over it, without inadvertently overwriting any
                # existing status within the existing agent generator. The temporary
                # generator's generated name is deliberately discarded: names are not
                # derived from parameters, so an update must leave the existing agent
                # generator's name alone.
                temp_agent_generator = (
                    agent_generator.creating_agent_template.create_agent_generator(
                        parameters=resolved_parameters,
                    )
                )
                old_parameters = copy.deepcopy(agent_generator.parameters)
                agent_generator.parameters = copy.deepcopy(
                    temp_agent_generator.parameters
                )
                updated["parameters"] = {
                    "old": old_parameters,  # `old_parameters` is already a deep copy
                    "new": copy.deepcopy(agent_generator.parameters),
                }
                self._logger.info(
                    "Updated parameters for agent generator {}",
                    agent_generator,
                )
                for parameter_name in old_parameters:
                    if parameter_name not in agent_generator.parameters:
                        self._logger.info(
                            "- Removed parameter '{}', which the template no longer has",
                            parameter_name,
                        )
                for (
                    parameter_name,
                    parameter_value,
                ) in agent_generator.parameters.items():
                    # Not there if the template got the option after the agent generator
                    # was created, which a remote one can.
                    old_value = old_parameters.get(parameter_name)
                    if parameter_value != old_value:
                        self._logger.info(
                            "- Updated parameter '{}' from {!r} to {!r}",
                            parameter_name,
                            old_value,
                            parameter_value,
                        )
                self._logger.debug("- {!r}", agent_generator)

        if name is not None and name != agent_generator.name:
            old_name = agent_generator.name
            agent_generator.name = name
            self._logger.info(
                "Updated name for agent generator {} from '{}' to '{}'",
                agent_generator,
                old_name,
                name,
            )
            self._logger.debug("- {!r}", agent_generator)
            updated["name"] = {
                "old": old_name,
                "new": name,
            }

        if description is not None and description != agent_generator.description:
            old_description = agent_generator.description
            agent_generator.description = description
            self._logger.info(
                "Updated description for agent generator {} from '{}' to '{}'",
                agent_generator,
                old_description,
                description,
            )
            self._logger.debug("- {!r}", agent_generator)
            updated["description"] = {
                "old": old_description,
                "new": description,
            }

        # Only fire events for meaningful changes, skip firing if a no-op update
        # occurred.
        if updated:
            run_async_background_task(
                coroutine=self._events_service.trigger_event(
                    event_type=EventType.AGENT_GENERATOR_UPDATED,
                    message=f"Updated agent generator: {agent_generator}",
                    data={
                        "agent_generator": agent_generator.to_json(),
                        "updated": updated,
                    },
                )
            )
        else:
            self._logger.debug(
                "No updates applied to agent generator {!r} as no changes were detected "
                "even though the update method was called",
                agent_generator,
            )

        return agent_generator

    @log_and_propagate_error_on_service_method
    async def start_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        agent_generator = self.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )

        await start_within_time_limit(
            runnable=agent_generator,
            blocking=blocking,
            timeout=self._extension_timeouts.start,
        )

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_STARTED,
                message=f"Started agent generator: {agent_generator}",
                data=agent_generator.to_json(),
            )
        )
        self._logger.info("Started agent generator: {}", agent_generator)
        self._logger.debug("- {!r}", agent_generator)

    @log_and_propagate_error_on_service_method
    async def stop_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        agent_generator = self.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )

        await stop_within_time_limit(
            runnable=agent_generator,
            blocking=blocking,
            timeout=self._extension_timeouts.stop,
        )

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_STOPPED,
                message=f"Stopped agent generator: {agent_generator}",
                data=agent_generator.to_json(),
            )
        )
        self._logger.info("Stopped agent generator: {}", agent_generator)
        self._logger.debug("- {!r}", agent_generator)

    @log_and_propagate_error_on_service_method
    async def cancel_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        agent_generator = self.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )

        await cancel_within_time_limit(
            runnable=agent_generator,
            blocking=blocking,
            timeout=self._extension_timeouts.cancel,
        )

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_GENERATOR_CANCELLED,
                message=f"Cancelled agent generator: {agent_generator}",
                data=agent_generator.to_json(),
            )
        )
        self._logger.info("Cancelled agent generator: {}", agent_generator)
        self._logger.debug("- {!r}", agent_generator)
