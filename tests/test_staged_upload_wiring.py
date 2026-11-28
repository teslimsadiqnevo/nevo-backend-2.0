"""The staged upload routes hand on everything the ingest helper requires.

Both /api/v1/uploads and /api/v1/uploads/batch delegate to _ingest_one_file,
which once needed a session factory because the parse outlived the request.
Neither route declared one, so neither could supply it, and every call raised
a TypeError before any work happened - a 500 in under a second on a route the
teacher console posts every lesson through.

Nothing caught it because the tests around these routes read the OpenAPI
document, and a handler that raises still has a perfectly good schema.

FastAPI resolves dependencies from the route handler's own signature and
nowhere else, so a helper's requirement has to be restated on every route
that calls it. That is the thing these tests hold.
"""

from __future__ import annotations

import inspect

from nevo.api.product_learning import (
    _ingest_one_file,
    staged_batch_upload,
    staged_file_upload,
    staged_upload,
)

#: What the helper works out per file; everything else it requires is
#: something the route has to be handed by FastAPI.
PER_FILE = {"file", "filename", "scope", "subject"}

ROUTES = (staged_file_upload, staged_batch_upload, staged_upload)


def required_of(function) -> set[str]:
    return {
        name
        for name, parameter in inspect.signature(function).parameters.items()
        if parameter.default is inspect.Parameter.empty
    }


def injected() -> set[str]:
    """What the routes must declare, read from the helper as it is now.

    The parse used to run in the request and needed a session factory; since
    it moved to the worker queue (_queue_upload) the helper needs only the
    request's own session. Derived rather than listed, so the next change to
    the helper is checked without anyone remembering to edit this file.
    """

    return required_of(_ingest_one_file) - PER_FILE


def test_the_helper_needs_the_principal_and_a_session() -> None:
    # If this stops being true the tests below are guarding nothing.
    assert {"principal", "session"} <= injected()


def test_every_upload_route_declares_what_it_must_hand_on() -> None:
    missing = {
        route.__name__: sorted(injected() - set(inspect.signature(route).parameters))
        for route in ROUTES
    }

    assert missing == {route.__name__: [] for route in ROUTES}


def test_both_delegating_routes_pass_each_one_through() -> None:
    # Declaring it and forgetting to forward it fails exactly the same way.
    for route in (staged_file_upload, staged_batch_upload):
        source = inspect.getsource(route)
        for name in injected():
            assert f"{name}={name}" in source, (route.__name__, name)


def test_the_call_sites_satisfy_the_helper_signature() -> None:
    """Every required parameter of the helper is one the route can supply."""

    signature = inspect.signature(_ingest_one_file)
    for route in (staged_file_upload, staged_batch_upload):
        available = set(inspect.signature(route).parameters) | {"file", "filename", "subject"}
        unsatisfiable = required_of(_ingest_one_file) - available
        assert unsatisfiable == set(), (route.__name__, sorted(unsatisfiable))
    # Nothing is forwarded that the helper does not accept.
    assert "scope" in signature.parameters
