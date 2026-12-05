"""Explicit bench-only authenticated turn termination admission.

This capability changes ACK scheduling, never credit, authority or radio guards.
Its complete value is included in the admitted route and grant key context.
"""
from dataclasses import dataclass, field
from .burst_protocol import (
    FAST_TURN_REVERSE_LISTEN_US, policy_for_train32,
    policy_for_train32_fast_turn, validate_policy)
from .wire import require

CAPABILITY = {
    'schema': 'meshticulum.data-turn-end-capability.v1',
    'seal_rule': 'carrier-last-admission.v1',
    'maximum_train_frames': 32,
    'host_pending_limit': 3,
}
_ITEMS = tuple(CAPABILITY.items())
FAST_CAPABILITY = {
    'schema': 'meshticulum.data-turn-end-capability.v2',
    'seal_rule': 'carrier-last-admission.v1',
    'maximum_train_frames': 32,
    'host_pending_limit': 3,
    'reverse_listen_us': FAST_TURN_REVERSE_LISTEN_US,
}
_FAST_ITEMS = tuple(FAST_CAPABILITY.items())


def capability():
    return dict(_ITEMS)


def fast_capability():
    return dict(_FAST_ITEMS)


def admitted(plan):
    if 'turn_end_capability' not in plan:
        return False
    value = plan['turn_end_capability']
    policy = plan.get('data_burst')
    if policy == policy_for_train32():
        expected = dict(_ITEMS)
    elif policy == policy_for_train32_fast_turn():
        expected = dict(_FAST_ITEMS)
    else:
        require(False, 'turn_end_requires_explicit_train32_operation')
    require(type(value) is dict and set(value) == set(expected)
            and all(type(value[k]) is type(v) and value[k] == v
                    for k, v in expected.items()), 'invalid_turn_end_capability')
    require(plan.get('schema') == 'meshticulum.bench-run.v1'
            and 'operation_limits' in plan, 'turn_end_requires_explicit_train32_operation')
    validate_policy(policy)
    # Lazy import avoids authority's admission-module cycle; use its exact
    # existing operation validator rather than a weaker duplicated codec.
    from .authority import OperationLimits
    try:
        OperationLimits.from_plan(plan)
    except (KeyError, TypeError):
        require(False, 'invalid_turn_end_operation')
    return True


@dataclass(frozen=True, slots=True)
class FinalAdmission:
    """Retained references and original native identity, never a new deadline."""
    worker: object = field(repr=False)
    opened: object = field(repr=False)
    token: object = field(repr=False)
    generation: int
    deadline: int
    count: int
    logical_id: bytes = field(repr=False)
    owner_frame_id: int
    plaintext: bytes = field(repr=False)
