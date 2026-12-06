"""Settings shared by every test."""

import pytest

from adi import disc


@pytest.fixture(autouse=True)
def no_real_disc_layout(request, monkeypatch):
    """Tests never ask the real system about a CD (drutil, ioctls): it says "unknown".

    A test that sets its own layout patches disc.read_layout again; one marked
    `real_layout` gets the real function, with what it calls patched instead."""
    if "real_layout" not in request.keywords:
        monkeypatch.setattr(disc, "read_layout", lambda target: None)
