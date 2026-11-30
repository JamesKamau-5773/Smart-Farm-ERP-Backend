"""Alias kept only for app/services/demo_seed_service.py, which Phase 1 leaves untouched.

All time logic is in app/utils/clock.py; import from there. tests/test_clock.py fails if any
other module imports this one.
"""
from app.utils.clock import farm_timezone, farm_today  # noqa: F401
