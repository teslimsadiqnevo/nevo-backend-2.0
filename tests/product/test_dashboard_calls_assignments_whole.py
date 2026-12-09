"""S121: the school child's dashboard calls the assignments route as a function.

FastAPI fills a route's dependencies only on a real request, so a direct call
must pass every one itself. When assignments() gained assignment_service the
dashboard kept calling it with two, and every school child's Home returned 500.
The test that would have caught it needs a disposable database, which CI
doesn't have, so this checks the call's shape instead.
"""

import inspect

from nevo.api import product_learning


def test_the_dashboard_passes_assignments_every_dependency_it_needs():
    required = [
        name
        for name, p in inspect.signature(product_learning.assignments).parameters.items()
        if p.default is inspect.Parameter.empty
    ]
    dashboard = inspect.signature(product_learning.student_dashboard).parameters
    assert set(required) <= set(dashboard), required
    source = inspect.getsource(product_learning.student_dashboard)
    assert f"await assignments({', '.join(required)})" in source
