import pytest

from app.agents import get_router, register_router, registered_router_names


def test_register_and_get_router_roundtrip():
    def router(state):
        return "next" if state["step_count"] < 1 else None

    register_router("roundtrip-router", router)

    assert get_router("roundtrip-router") is router
    assert "roundtrip-router" in registered_router_names()


def test_get_router_unregistered_name_raises_key_error():
    with pytest.raises(KeyError):
        get_router("no-such-router-name")
