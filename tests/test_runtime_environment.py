"""The app refuses to start on Render unless APP_ENV is 'production' (config.assert_safe_runtime_environment)."""
import os
import unittest
from unittest import mock

import pytest

from config import TestConfig, assert_safe_runtime_environment


class RuntimeEnvironmentTestCase(unittest.TestCase):

    def test_render_without_production_is_refused(self):
        for app_env in (None, '', 'development', 'testing', 'Prod'):
            environ = {'RENDER': 'true'}
            if app_env is not None:
                environ['APP_ENV'] = app_env
            with pytest.raises(RuntimeError, match='APP_ENV'):
                assert_safe_runtime_environment(environ)

    def test_render_with_production_is_allowed(self):
        assert_safe_runtime_environment({'RENDER': 'true', 'APP_ENV': 'production'})
        assert_safe_runtime_environment({'RENDER': 'true', 'APP_ENV': ' Production '})

    def test_outside_render_any_app_env_is_allowed(self):
        assert_safe_runtime_environment({'APP_ENV': 'development'})
        assert_safe_runtime_environment({})

    def test_create_app_refuses_to_start(self):
        from app import create_app

        with mock.patch.dict(os.environ, {'RENDER': 'true', 'APP_ENV': 'development'}):
            with pytest.raises(RuntimeError, match='Render'):
                create_app(TestConfig)
