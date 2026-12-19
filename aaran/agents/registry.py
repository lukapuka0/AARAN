"""Independent registry and extension loader for agent adapters."""

from importlib import metadata
import re

from .contracts import AgentRegistrationError


_AGENT_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_REQUIRED_OPERATIONS = frozenset({"submit", "progress", "result", "artifacts"})
_STANDARD_OPERATIONS = _REQUIRED_OPERATIONS | frozenset({"cancel", "resume"})


class AgentAdapterRegistry:
    """Register, instantiate, and select adapters independently of models."""

    ENTRY_POINT_GROUP = "aaran.agents"

    def __init__(self):
        self._factories = {}
        self._disabled_ids = set()
        self._selected_id = None

    @property
    def agent_ids(self):
        return tuple(sorted(self._factories))

    @property
    def selected_id(self):
        return self._selected_id

    def register(self, agent_id, factory):
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise AgentRegistrationError("Agent id must use lowercase letters, digits, '_' or '-'.")
        if agent_id in self._factories:
            raise AgentRegistrationError(f"Agent {agent_id!r} is already registered.")
        if not callable(factory):
            raise AgentRegistrationError("Agent adapter factory must be callable.")
        self._factories[agent_id] = factory

    def unregister(self, agent_id):
        if agent_id not in self._factories:
            raise AgentRegistrationError(f"Unknown agent {agent_id!r}.")
        self._factories.pop(agent_id)
        self._disabled_ids.discard(agent_id)
        if self._selected_id == agent_id:
            self._selected_id = None

    def set_enabled(self, agent_id, enabled):
        if agent_id not in self._factories:
            raise AgentRegistrationError(f"Unknown agent {agent_id!r}.")
        if not isinstance(enabled, bool):
            raise ValueError("Agent enabled state must be a boolean.")
        if enabled:
            self._disabled_ids.discard(agent_id)
        else:
            self._disabled_ids.add(agent_id)
            if self._selected_id == agent_id:
                self._selected_id = None
        return enabled

    def is_enabled(self, agent_id):
        return agent_id in self._factories and agent_id not in self._disabled_ids

    def load_entry_points(self, entry_points=None):
        """Load installed trusted Python adapters from the standard entry-point group."""
        if entry_points is None:
            discovered = metadata.entry_points()
            entry_points = (
                discovered.select(group=self.ENTRY_POINT_GROUP)
                if hasattr(discovered, "select")
                else discovered.get(self.ENTRY_POINT_GROUP, ())
            )
        loaded = []
        for entry_point in entry_points:
            self.register(entry_point.name, entry_point.load())
            loaded.append(entry_point.name)
        return tuple(loaded)

    def create(self, agent_id, **dependencies):
        if agent_id in self._disabled_ids:
            raise AgentRegistrationError(f"Agent {agent_id!r} is disabled.")
        factory = self._factories.get(agent_id)
        if factory is None:
            raise AgentRegistrationError(f"Unknown agent {agent_id!r}.")
        try:
            adapter = factory(**dependencies)
            self._validate_instance(agent_id, adapter)
            return adapter
        except AgentRegistrationError:
            raise
        except Exception as error:
            raise AgentRegistrationError(
                f"Agent {agent_id!r} could not be initialized ({type(error).__name__})."
            ) from error

    def select(self, agent_id):
        if agent_id not in self._factories:
            raise AgentRegistrationError(f"Unknown agent {agent_id!r}.")
        if agent_id in self._disabled_ids:
            raise AgentRegistrationError(f"Agent {agent_id!r} is disabled.")
        self._selected_id = agent_id
        return agent_id

    def create_selected(self, **dependencies):
        if self._selected_id is None:
            raise AgentRegistrationError("No agent is selected.")
        return self.create(self._selected_id, **dependencies)

    def describe_agents(self):
        """Return current registration, capability, availability, and rejection details."""
        output = []
        for agent_id in self.agent_ids:
            base = {"agent_id": agent_id, "enabled": self.is_enabled(agent_id)}
            if not base["enabled"]:
                base.update({"available": False, "reason": "disabled"})
                output.append(base)
                continue
            try:
                adapter = self.create(agent_id)
                capabilities = adapter.report_capabilities()
                availability_reason = getattr(adapter, "availability_reason", None)
                is_available = getattr(adapter, "is_available", None)
                if callable(availability_reason):
                    reason = availability_reason()
                    available = reason is None
                else:
                    available = bool(is_available()) if callable(is_available) else True
                    reason = None if available else "adapter reports unavailable"
                base.update({
                    "available": available,
                    "reason": reason,
                    "operations": sorted(capabilities.operations),
                    "task_capabilities": sorted(getattr(capabilities, "task_capabilities", ())),
                    "data_boundary": capabilities.data_boundary,
                    "extensions": dict(capabilities.extensions),
                })
            except Exception as error:
                base.update({"available": False, "reason": f"initialization failed ({type(error).__name__})"})
            output.append(base)
        return output

    @staticmethod
    def _validate_instance(agent_id, adapter):
        if getattr(adapter, "agent_id", None) != agent_id:
            raise AgentRegistrationError("Agent adapter id does not match its registration id.")
        capabilities = getattr(adapter, "capabilities", None)
        if not hasattr(capabilities, "operations") or not hasattr(capabilities, "supports"):
            raise AgentRegistrationError("Agent adapter must report valid capabilities.")
        missing = _REQUIRED_OPERATIONS - capabilities.operations
        if missing:
            raise AgentRegistrationError(
                "Agent adapter is missing required operations: " + ", ".join(sorted(missing))
            )
        unknown = capabilities.operations - _STANDARD_OPERATIONS
        if unknown:
            raise AgentRegistrationError(
                "Agent adapter declared unsupported operation names: " + ", ".join(sorted(unknown))
            )
        for method in ("submit_task", "get_result", "get_artifacts", "cancel", "resume"):
            if not callable(getattr(adapter, method, None)):
                raise AgentRegistrationError(f"Agent adapter is missing {method}().")

